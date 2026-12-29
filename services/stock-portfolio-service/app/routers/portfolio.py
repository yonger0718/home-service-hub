from datetime import date as date_type, datetime
from decimal import ROUND_HALF_UP, Decimal
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session
import logging
from typing import List, Literal, Optional
from ..database import SessionLocal, get_db
from ..schemas import portfolio as schemas
from ..services import (
    dividend_match_service,
    portfolio_service,
    portfolio_snapshot_service,
    post_import_orchestrator,
)
from ..services.dividend_receipt_service import confirm_receipt, ReceiptConflict
from ..services.dividend_deduction_service import DeductionError, DividendNotFound, update_deductions
from sqlalchemy.exc import IntegrityError, OperationalError
from ..models import portfolio as models

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/portfolio",
    tags=["Portfolio"]
)


def _read_dividend_flows(db: Session) -> Optional[list[tuple[date_type, Decimal]]]:
    try:
        return portfolio_snapshot_service.dividend_flows(db)
    except Exception:  # noqa: BLE001 — flow reading must never fail a write
        logger.exception("portfolio.dividend_flows_read_failed")
        return None


def _with_dividend_flow_change(
    db: Session,
    recalc_from: Optional[date_type],
    flows_before: Optional[list[tuple[date_type, Decimal]]],
) -> Optional[date_type]:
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


def _date_of(value: datetime | date_type) -> date_type:
    return value.date() if isinstance(value, datetime) else value


def _norm_dt(value: object) -> object:
    if isinstance(value, datetime):
        return portfolio_service._resolve_sort_trade_date(value)
    return value


def _norm_dec(value: object) -> Optional[Decimal]:
    if value is None:
        return None
    return Decimal(value)


def _transaction_snapshot_state(row: models.Transaction) -> tuple:
    """Fields of a Transaction read by snapshots, cash legs, or dividend matching."""
    return (
        portfolio_service._normalize_symbol_for_market(
            row.symbol, getattr(row, "market", "TW")
        ),
        (getattr(row, "market", "TW") or "TW").upper(),
        row.type,
        getattr(row, "position_side", models.PositionSide.LONG),
        _norm_dec(row.quantity),
        _norm_dec(row.price),
        (getattr(row, "currency", "TWD") or "TWD").strip(),
        _norm_dec(getattr(row, "fx_rate_to_twd", None)),
        _norm_dt(row.trade_date),
        _norm_dec(getattr(row, "fee", None) or Decimal("0")),
        _norm_dec(getattr(row, "tax", None) or Decimal("0")),
        getattr(row, "broker", None),
        bool(getattr(row, "paid_with_points", False)),
    )


def _dividend_effective_date(row: models.Dividend) -> date_type:
    if row.receipt_status == "confirmed" and row.receipt_date is not None:
        return row.receipt_date
    return _date_of(row.ex_dividend_date)


def _dividend_snapshot_state(row: models.Dividend) -> tuple:
    """Fields of a Dividend read by snapshots, cash legs, or dividend matching."""
    return (
        portfolio_service._normalize_symbol_for_market(
            row.symbol, getattr(row, "market", "TW")
        ),
        (getattr(row, "market", "TW") or "TW").upper(),
        _norm_dec(row.amount),
        (getattr(row, "currency", "TWD") or "TWD").strip(),
        _norm_dec(getattr(row, "fx_rate_to_twd", None)),
        _norm_dt(row.ex_dividend_date),
        _norm_dec(getattr(row, "fee", None) or Decimal("0")),
        _norm_dec(getattr(row, "tax", None) or Decimal("0")),
        int(getattr(row, "stock_dividend_shares", 0) or 0),
    )

@router.get("/summary", response_model=schemas.PortfolioSummary)
def get_summary(db: Session = Depends(get_db)):
    return portfolio_service.get_portfolio_summary(db)

@router.post("/transactions", response_model=schemas.Transaction)
def create_transaction(
    transaction: schemas.TransactionCreate,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    flows_before = _read_dividend_flows(db)
    try:
        created = portfolio_service.create_transaction(db, transaction)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    recalc_from = _with_dividend_flow_change(
        db, _date_of(created.trade_date), flows_before
    )
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols={created.symbol},
    )
    return created

@router.put("/transactions/{transaction_id}", response_model=schemas.Transaction)
def update_transaction(
    transaction_id: int,
    transaction: schemas.TransactionCreate,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    existing = db.get(models.Transaction, transaction_id)
    before = _transaction_snapshot_state(existing) if existing is not None else None
    old_date = _date_of(existing.trade_date) if existing is not None else None
    old_symbol = (
        portfolio_service._normalize_symbol_for_market(
            existing.symbol, getattr(existing, "market", "TW")
        )
        if existing is not None
        else None
    )
    flows_before = _read_dividend_flows(db) if existing is not None else None
    try:
        updated = portfolio_service.update_transaction(db, transaction_id, transaction)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not updated:
        raise HTTPException(status_code=404, detail="Transaction not found")

    if before is not None and before == _transaction_snapshot_state(updated):
        recalc_from = None
        touched_symbols: set[str] = set()
    else:
        new_date = _date_of(updated.trade_date)
        recalc_from = min(old_date, new_date) if old_date is not None else new_date
        touched_symbols = {s for s in (old_symbol, updated.symbol) if s}
    recalc_from = _with_dividend_flow_change(db, recalc_from, flows_before)
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols=touched_symbols,
    )
    return updated

@router.delete("/transactions/{transaction_id}")
def delete_transaction(
    transaction_id: int,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    existing = db.get(models.Transaction, transaction_id)
    old_date = _date_of(existing.trade_date) if existing is not None else None
    old_symbol = (
        portfolio_service._normalize_symbol_for_market(
            existing.symbol, getattr(existing, "market", "TW")
        )
        if existing is not None
        else None
    )
    flows_before = _read_dividend_flows(db) if existing is not None else None
    try:
        success = portfolio_service.delete_transaction(db, transaction_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not success:
        raise HTTPException(status_code=404, detail="Transaction not found")
    recalc_from = _with_dividend_flow_change(db, old_date, flows_before)
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols={old_symbol} if old_symbol else set(),
    )
    return {"message": "Transaction deleted"}

@router.get("/transactions/brokers", response_model=list[str])
def list_transaction_brokers(db: Session = Depends(get_db)):
    """Distinct non-null brokers present in transactions.

    Drives the broker filter chip row on the transaction list page so chips
    only appear for brokers the user actually has data for.
    """
    rows = (
        db.query(models.Transaction.broker)
        .filter(models.Transaction.broker.isnot(None))
        .distinct()
        .all()
    )
    return [row[0] for row in rows]


@router.get("/transactions", response_model=schemas.PagedTransactions)
def get_transactions(
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    symbol: Optional[str] = Query(default=None),
    date_from: Optional[date_type] = Query(default=None),
    date_to: Optional[date_type] = Query(default=None),
    side: Optional[Literal["BUY", "SELL"]] = Query(default=None),
    broker: Optional[str] = Query(default=None),
    sort: str = Query(default="trade_date:desc"),
    db: Session = Depends(get_db),
):
    try:
        sort_field, sort_dir = portfolio_service._parse_sort(
            sort, portfolio_service._TRANSACTION_SORT_FIELDS
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    items, total = portfolio_service.list_transactions(
        db,
        symbol=symbol,
        date_from=date_from,
        date_to=date_to,
        side=side,
        broker=broker,
        sort_field=sort_field,
        sort_dir=sort_dir,
        offset=offset,
        limit=limit,
    )
    return {"items": items, "total": total}

@router.post("/dividends", response_model=schemas.Dividend)
def create_dividend(
    dividend: schemas.DividendCreate,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    flows_before = _read_dividend_flows(db)
    try:
        created = portfolio_service.create_dividend(db, dividend)
    except (ReceiptConflict, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Dividend already exists or requires explicit resolution") from exc
    recalc_from = _with_dividend_flow_change(
        db, _dividend_effective_date(created), flows_before
    )
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols=set(),
    )
    return created

@router.put("/dividends/{dividend_id}", response_model=schemas.Dividend)
def update_dividend(
    dividend_id: int,
    dividend: schemas.DividendCreate,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    existing = db.get(models.Dividend, dividend_id)
    before = _dividend_snapshot_state(existing) if existing is not None else None
    old_date = _dividend_effective_date(existing) if existing is not None else None
    flows_before = _read_dividend_flows(db) if existing is not None else None
    try:
        updated = portfolio_service.update_dividend(db, dividend_id, dividend)
    except ReceiptConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Dividend not found")
    if before is not None and before == _dividend_snapshot_state(updated):
        recalc_from = None
    else:
        new_date = _dividend_effective_date(updated)
        recalc_from = min(old_date, new_date) if old_date is not None else new_date
    recalc_from = _with_dividend_flow_change(db, recalc_from, flows_before)
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols=set(),
    )
    return updated

@router.delete("/dividends/{dividend_id}")
def delete_dividend(
    dividend_id: int,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    existing = db.get(models.Dividend, dividend_id)
    old_date = _dividend_effective_date(existing) if existing is not None else None
    flows_before = _read_dividend_flows(db) if existing is not None else None
    try:
        success = portfolio_service.delete_dividend(db, dividend_id)
    except ReceiptConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not success:
        raise HTTPException(status_code=404, detail="Dividend not found")
    recalc_from = _with_dividend_flow_change(db, old_date, flows_before)
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols=set(),
    )
    return {"message": "Dividend deleted"}

_TWD_QUANTUM = Decimal("0.01")


def _match_line_out(line: dividend_match_service.Line) -> schemas.DividendMatchLine:
    """Build a ``DividendMatchLine`` from ``Line`` with ``amount_twd`` quantised to cents (matching other TWD
    amounts in ``schemas.portfolio``)."""
    amount_twd = (
        dividend_match_service.twd(line).quantize(_TWD_QUANTUM, rounding=ROUND_HALF_UP)
        if line.rate_source != dividend_match_service.RATE_NONE
        else None
    )
    return schemas.DividendMatchLine.model_validate(line).model_copy(
        update={"amount_twd": amount_twd}
    )


@router.get("/dividends", response_model=schemas.PagedDividends)
def get_dividends(
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    symbol: Optional[str] = Query(default=None),
    date_from: Optional[date_type] = Query(default=None),
    date_to: Optional[date_type] = Query(default=None),
    source: Optional[str] = Query(default=None),
    sort: str = Query(default="ex_dividend_date:desc"),
    db: Session = Depends(get_db),
):
    try:
        sort_field, sort_dir = portfolio_service._parse_sort(
            sort, portfolio_service._DIVIDEND_SORT_FIELDS
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    items, total = portfolio_service.list_dividends(
        db,
        symbol=symbol,
        date_from=date_from,
        date_to=date_to,
        source=source,
        sort_field=sort_field,
        sort_dir=sort_dir,
        offset=offset,
        limit=limit,
    )
    # Which money counts for each foreign row is not stored: it is worked out here, as every total works it out.
    lines = dividend_match_service.lines(db, as_of=date_type.today())
    shares: dict[int, list] = {}
    for line in lines:
        if line.estimate is not None:
            shares.setdefault(line.dividend_id, []).append(line)
    out = []
    for item in items:
        row = schemas.Dividend.model_validate(item)
        row.match_lines = [_match_line_out(line) for line in shares.get(item.id, [])]
        out.append(row)
    return {
        "items": out,
        "total": total,
        "broker_only_lines": [_match_line_out(line) for line in lines if line.estimate is None],
    }


@router.post("/dividends/{dividend_id}/confirm-receipt", response_model=schemas.Dividend)
def confirm_dividend_receipt(
    dividend_id: int,
    confirmation: schemas.ReceiptConfirmation,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    existing = db.get(models.Dividend, dividend_id)
    was_confirmed = existing is not None and existing.receipt_status == "confirmed"
    flows_before = _read_dividend_flows(db) if existing is not None else None
    try:
        confirmed = confirm_receipt(db, dividend_id, confirmation.receipt_date, confirmation.account_id, confirmation.revision)
    except (ReceiptConflict, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc) if isinstance(exc, ReceiptConflict) else "Receipt conflicts with existing ledger; reload") from exc
    except OperationalError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Concurrent receipt or database contention; reload before retry") from exc
    if was_confirmed:
        recalc_from = None
    else:
        recalc_from = confirmed.receipt_date or _date_of(confirmed.ex_dividend_date)
    recalc_from = _with_dividend_flow_change(db, recalc_from, flows_before)
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols=set(),
    )
    return confirmed


@router.patch("/dividends/{dividend_id}/deductions", response_model=schemas.Dividend)
def update_dividend_deductions(
    dividend_id: int,
    body: schemas.DeductionsUpdate,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session = Depends(get_db),
):
    existing = db.get(models.Dividend, dividend_id)
    before_deductions = (
        (
            _norm_dec(existing.amount),
            _norm_dec(getattr(existing, "fee", None) or Decimal("0")),
            _norm_dec(getattr(existing, "tax", None) or Decimal("0")),
        )
        if existing is not None
        else None
    )
    flows_before = _read_dividend_flows(db) if existing is not None else None
    try:
        updated = update_deductions(db, dividend_id, body.fee, body.tax, body.revision)
    except DividendNotFound as exc:
        raise HTTPException(status_code=404, detail="dividend not found") from exc
    except DeductionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ReceiptConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OperationalError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Concurrent edit or database contention; reload before retry") from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="deductions conflict with the ledger; reload") from exc
    after_deductions = (
        _norm_dec(updated.amount),
        _norm_dec(getattr(updated, "fee", None) or Decimal("0")),
        _norm_dec(getattr(updated, "tax", None) or Decimal("0")),
    )
    if updated.receipt_status != "confirmed" or (
        before_deductions is not None and before_deductions == after_deductions
    ):
        recalc_from = None
    else:
        recalc_from = updated.receipt_date or _date_of(updated.ex_dividend_date)
    recalc_from = _with_dividend_flow_change(db, recalc_from, flows_before)
    post_import_orchestrator.schedule_write_recalc(
        background_tasks,
        response,
        SessionLocal,
        recalc_from=recalc_from,
        touched_symbols=set(),
    )
    return updated
