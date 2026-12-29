from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from ..database import SessionLocal, get_db
from ..models import portfolio as portfolio_models
from ..models.broker_account import BrokerAccount, BrokerEnum
from ..models.cash_transaction import CashTxnType
from ..schemas import cash_account as cash_schemas
from ..schemas import portfolio as schemas
from ..services import (
    cash_account_service,
    cash_flow_service,
    portfolio_snapshot_service,
    post_import_orchestrator,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/portfolio", tags=["Portfolio Cash Flows"])


def _read_dividend_flows(db: Session) -> list[tuple[date, Decimal]] | None:
    try:
        return portfolio_snapshot_service.dividend_flows(db)
    except Exception:  # noqa: BLE001 — flow reading must never fail a write
        logger.exception("cash_flows.dividend_flows_read_failed")
        return None


def _with_dividend_flow_change(
    db: Session,
    recalc_from: date | None,
    flows_before: list[tuple[date, Decimal]] | None,
) -> date | None:
    if flows_before is None:
        return recalc_from
    flows_after = _read_dividend_flows(db)
    if flows_after is None:
        return recalc_from
    flow_from = portfolio_snapshot_service.first_dividend_flow_change(
        flows_before, flows_after
    )
    if flow_from is None:
        return recalc_from
    if recalc_from is None:
        return flow_from
    return min(recalc_from, flow_from)


_PHASE4_TO_TXN_TYPE: dict[schemas.BrokerCashFlowType, CashTxnType] = {
    schemas.BrokerCashFlowType.DEPOSIT: CashTxnType.DEPOSIT,
    schemas.BrokerCashFlowType.WITHDRAWAL: CashTxnType.WITHDRAW,
    schemas.BrokerCashFlowType.INTEREST: CashTxnType.INTEREST_IN,
    schemas.BrokerCashFlowType.DIVIDEND_CASH: CashTxnType.DIVIDEND_CASH,
    schemas.BrokerCashFlowType.FEE: CashTxnType.FEE,
}

_OUTFLOW_TYPES: set[schemas.BrokerCashFlowType] = {
    schemas.BrokerCashFlowType.WITHDRAWAL,
    schemas.BrokerCashFlowType.FEE,
}


def _normalize_outflow_sign(
    type_: schemas.BrokerCashFlowType, amount: Decimal
) -> Decimal:
    """Withdrawals and fees must reduce balance.

    list_balances() sums broker_cash_flows.amount directly, so an outflow
    entered as a positive number would inflate the balance. Mirror the
    cash_account_service.normalize_amount convention by forcing outflows
    negative regardless of how the user entered them.
    """
    if type_ in _OUTFLOW_TYPES:
        return -amount.copy_abs()
    return amount


@router.get("/broker-cash-flows", response_model=list[schemas.BrokerCashBalance])
def get_broker_cash_flows(
    as_of_date: date | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[dict[str, object]]:
    return cash_flow_service.list_balances(db, as_of_date=as_of_date)


@router.get("/broker-cash-flows/rows", response_model=schemas.BrokerCashFlowRowsPage)
def get_broker_cash_flow_rows(
    broker: schemas.Broker | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    type: schemas.BrokerCashFlowType | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """The stored ``broker_cash_flows`` rows, newest first (date, then id), so a caller can check an import row by
    row. Reads only. ``date_from`` / ``date_to`` are inclusive.

    ``TW_CATHAY`` answers an empty list: its cash is in the legacy ledger
    (``GET /accounts/{account_id}/cash-transactions``).
    """
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must be <= date_to")
    rows, total = cash_flow_service.list_rows(
        db,
        broker=broker.value if broker is not None else None,
        date_from=date_from,
        date_to=date_to,
        type_=type.value if type is not None else None,
        offset=offset,
        limit=limit,
    )
    return {"items": rows, "total": total, "offset": offset, "limit": limit}


@router.post(
    "/broker-cash-flows",
    response_model=schemas.BrokerCashBalance,
    status_code=201,
)
def create_broker_cash_flow(
    payload: schemas.BrokerCashFlowIn,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    """Manual per-broker cash entry.

    TW_CATHAY writes to the legacy ``cash_transaction`` ledger so the
    accounts page balance history and snapshots stay coherent. Foreign
    brokers write to ``broker_cash_flows``. Returns the resulting (broker,
    currency) balance so the caller can update its tile inline.
    """
    broker_value = (
        payload.broker.value
        if hasattr(payload.broker, "value")
        else str(payload.broker)
    )
    if (payload.symbol or "").strip():
        # A symbol is stored as given or not at all: it is never cut or changed to fit.
        if cash_flow_service.cash_flow_symbol(payload.symbol) is None:
            raise HTTPException(status_code=422, detail="symbol is not a plain symbol")
        if broker_value == portfolio_models.Broker.TW_CATHAY.value:
            raise HTTPException(status_code=422, detail="a symbol is stored with a foreign broker's cash row only")
    flows_before = _read_dividend_flows(db)
    wrote_row = False
    if broker_value == portfolio_models.Broker.TW_CATHAY.value:
        account_id = (
            db.query(BrokerAccount.id)
            .filter(
                BrokerAccount.broker == BrokerEnum.CATHAY,
                BrokerAccount.currency == payload.currency,
                BrokerAccount.is_active.is_(True),
            )
            .order_by(BrokerAccount.id.asc())
            .scalar()
        )
        if account_id is None:
            raise HTTPException(
                status_code=400,
                detail=f"No active Cathay {payload.currency} account",
            )
        txn_type = _PHASE4_TO_TXN_TYPE[payload.type]
        cash_account_service.create_manual_cash_transaction(
            db,
            account_id,
            cash_schemas.CashTransactionCreate(
                txn_date=payload.date,
                type=txn_type,
                amount=payload.amount,
                currency=payload.currency,
                note=payload.note,
            ),
        )
        wrote_row = True
    else:
        if payload.import_fingerprint:
            fingerprint = payload.import_fingerprint
        else:
            raw = (
                f"manual|{broker_value}|{payload.date.isoformat()}|"
                f"{payload.type.value}|{uuid.uuid4().hex}"
            )
            fingerprint = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        write_result = cash_flow_service.write_cash_flows(
            db,
            [
                cash_flow_service.CashFlowRow(
                    broker=broker_value,
                    date=payload.date,
                    type=payload.type.value,
                    amount=_normalize_outflow_sign(payload.type, payload.amount),
                    currency=payload.currency,
                    fx_rate_to_twd=payload.fx_rate_to_twd,
                    note=payload.note,
                    import_fingerprint=fingerprint,
                    symbol=payload.symbol,
                )
            ],
        )
        wrote_row = write_result.created > 0
    recalc_from = _with_dividend_flow_change(
        db,
        payload.date if wrote_row else None,
        flows_before,
    )
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols=set(),
    )
    balances = cash_flow_service.list_balances(db, as_of_date=payload.date)
    for row in balances:
        if row["broker"] == broker_value and row["currency"] == payload.currency:
            return row
    return {
        "broker": broker_value,
        "currency": payload.currency,
        "balance": Decimal("0"),
        "as_of_date": payload.date,
    }
