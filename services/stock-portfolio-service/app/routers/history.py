"""Price history + portfolio snapshot endpoints.

- GET  /api/portfolio/price-history?symbol=&from=&to= — OHLC range query.
- POST /api/portfolio/price-history/backfill?date=&market=  — manual OHLC backfill.
- GET  /api/portfolio/history?from=&to=                    — networth time-series.
- POST /api/portfolio/history/snapshot                     — manual snapshot trigger.
"""

from __future__ import annotations

import logging
from datetime import date as dt_date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..database import get_db
from ..services import (
    corporate_action_service,
    market_data_service,
    net_flow_service,
    networth_backfill_service,
    portfolio_snapshot_service,
    sinopac_futures_series,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/portfolio/price-history", tags=["Portfolio History"])
snapshot_router = APIRouter(prefix="/api/portfolio/history", tags=["Portfolio Snapshot"])
corp_router = APIRouter(prefix="/api/portfolio/corporate-actions", tags=["Portfolio Corporate Actions"])



@router.get("")
def get_price_history(
    symbol: str = Query(...),
    market: str = Query(default="TW", pattern="^(TW|US|LSE)$"),
    from_date: dt_date = Query(..., alias="from"),
    to_date: dt_date = Query(..., alias="to"),
    db: Session = Depends(get_db),
) -> list[dict]:
    rows = market_data_service.list_history(
        db, symbol=symbol, market=market, from_date=from_date, to_date=to_date
    )
    return [
        {
            "symbol": row.symbol,
            "date": row.date.isoformat(),
            "open": str(row.open) if row.open is not None else None,
            "high": str(row.high) if row.high is not None else None,
            "low": str(row.low) if row.low is not None else None,
            "close": str(row.close),
            "volume": row.volume,
            "turnover": str(row.turnover) if row.turnover is not None else None,
            "source": row.source,
        }
        for row in rows
    ]


@router.post("/backfill")
def backfill_price_history(
    date: dt_date = Query(...),
    market: str = Query(default="BOTH", pattern="^(TWSE|TPEX|BOTH)$"),
    db: Session = Depends(get_db),
) -> dict:
    return market_data_service.backfill_date(db, date, market=market)


def _serialize_snapshot(row) -> dict:
    return {
        "date": row.date.isoformat(),
        "total_market_value": str(row.total_market_value),
        "total_cash_twd": str(row.total_cash_twd),
        "futures_equity_twd": str(row.futures_equity_twd),
        "total_assets_twd": str(row.total_market_value + row.total_cash_twd + row.futures_equity_twd),
        "total_cost": str(row.total_cost),
        "total_unrealized_pnl": str(row.total_unrealized_pnl),
        "total_dividends": str(row.total_dividends),
        "total_realized_pnl": str(row.total_realized_pnl),
        "portfolio_xirr": str(row.portfolio_xirr) if row.portfolio_xirr is not None else None,
    }


def _add_valuation_flags(db: Session, days: list[dt_date], points: list[dict]) -> None:
    """Mark each point whose day had a held symbol with no price: its stored market value leaves that holding
    out, so a figure that starts or ends on it is not to be shown (#604). Computed here, never stored. An add-on
    like the net flow: when the lookup fails the points go out without the two fields.

    The lookup runs in a SAVEPOINT. Its failure must not end the caller's transaction: that transaction holds
    the shared futures lock, and the flows are read after this, under it."""
    try:
        with db.begin_nested():
            unpriced = networth_backfill_service.unpriced_holdings_on(db, days)
        extra = [
            {
                "valuation_incomplete": bool(unpriced[day]),
                "unpriced": [holding.as_dict() for holding in unpriced[day]],
            }
            for day in days
        ]
    except Exception:
        logger.exception("unpriced-holdings lookup failed; answering history without valuation fields")
        return
    for point, add in zip(points, extra):
        point.update(add)


def _serialize_with_flows(db: Session, rows: list) -> list[dict]:
    """Base points first; the valuation flags and the net flow are add-ons that must never break the history
    answer.

    Everything a row gives is read here, before either add-on: the flags' failure leaves the transaction and its
    lock in place (see ``_add_valuation_flags``), and the flows come last because their failure rolls the whole
    transaction back, after which nothing is read."""
    points = [_serialize_snapshot(row) for row in rows]
    if not rows:
        return points
    days = [row.date for row in rows]
    _add_valuation_flags(db, days, points)
    try:
        flows = net_flow_service.flows_at(db, days)
        extra = [
            {"net_flow_twd": f"{flows[day].amount:.4f}", "net_flow_known": flows[day].known} for day in days
        ]
    except Exception:
        db.rollback()
        logger.exception("net flow computation failed; answering history without net_flow fields")
        return points
    for point, add in zip(points, extra):
        point.update(add)
    return points


@snapshot_router.get("")
def get_networth_history(
    from_date: Optional[dt_date] = Query(default=None, alias="from"),
    to_date: Optional[dt_date] = Query(default=None, alias="to"),
    interval: str = Query(default="day", pattern="^(day|week|month)$"),
    db: Session = Depends(get_db),
) -> list[dict]:
    # Shared futures lock first: it is held to the end of this transaction, so the snapshots and the flows read
    # below cannot straddle a futures import commit.
    sinopac_futures_series.futures_lock(db, shared=True)
    rows = portfolio_snapshot_service.list_snapshots(
        db, from_date=from_date, to_date=to_date, interval=interval
    )
    return _serialize_with_flows(db, rows)


@snapshot_router.post("/snapshot")
def trigger_snapshot(db: Session = Depends(get_db)) -> dict:
    # Commits, releasing its own lock.
    row, gaps = portfolio_snapshot_service.write_today_snapshot_with_gaps(db)
    sinopac_futures_series.futures_lock(db, shared=True)
    db.refresh(row)
    point = _serialize_with_flows(db, [row])[0]
    # Holdings the row's market value leaves out, closes older than a week it counts, and TW holdings counted
    # at their last stored close for want of a quote (#604).
    point["not_valued"] = gaps.not_valued
    point["stale_prices"] = gaps.stale_prices
    point["carried_prices"] = gaps.carried_prices
    return point


class NetworthBackfillRequest(BaseModel):
    from_date: dt_date = Field(..., alias="from")
    to_date: dt_date = Field(..., alias="to")
    phase: str = Field(default="both", pattern="^(prices|snapshots|both)$")
    throttle_sec: float = Field(default=networth_backfill_service.DEFAULT_THROTTLE_SEC, ge=0)

    model_config = {"populate_by_name": True}


@snapshot_router.post("/backfill-networth")
def backfill_networth(
    body: NetworthBackfillRequest,
    db: Session = Depends(get_db),
) -> dict:
    if body.from_date > body.to_date:
        raise HTTPException(status_code=400, detail="from must be <= to")
    result = networth_backfill_service.run_backfill(
        db,
        body.from_date,
        body.to_date,
        phase=body.phase,
        throttle_sec=body.throttle_sec,
    )
    return {
        "phase": body.phase,
        "from": body.from_date.isoformat(),
        "to": body.to_date.isoformat(),
        "dates_processed": result.dates_processed,
        "dates_skipped": result.dates_skipped,
        "snapshots_written": result.snapshots_written,
        "rows_written": result.rows_written,
        "errors": [
            {"date": e.date.isoformat(), "reason": e.reason} for e in result.errors
        ],
        # What the replay could not value from a close of the day: carried_prices, market_closed_carries,
        # unpriced, missing_fx.
        **networth_backfill_service.valuation_notes(result),
    }


def _serialize_corp_action(row) -> dict:
    return {
        "id": row.id,
        "symbol": row.symbol,
        "effective_date": row.effective_date.isoformat(),
        "action_type": row.action_type,
        "ratio": str(row.ratio),
        "source": row.source,
        "source_event_key": row.source_event_key,
    }


@corp_router.get("")
def list_corporate_actions(
    symbol: Optional[str] = Query(default=None),
    from_date: Optional[dt_date] = Query(default=None, alias="from"),
    to_date: Optional[dt_date] = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
) -> list[dict]:
    rows = corporate_action_service.list_actions(
        db, symbol=symbol, from_date=from_date, to_date=to_date
    )
    return [_serialize_corp_action(row) for row in rows]


@corp_router.post("/backfill")
def backfill_corporate_actions(
    year: int = Query(..., ge=1900, le=2999),
    db: Session = Depends(get_db),
) -> dict:
    return corporate_action_service.backfill_year(db, year)
