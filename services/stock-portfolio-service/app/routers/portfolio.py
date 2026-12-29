from datetime import date as date_type
from decimal import ROUND_HALF_UP, Decimal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from typing import List, Literal, Optional
from ..database import get_db
from ..schemas import portfolio as schemas
from ..services import dividend_match_service, portfolio_service
from ..services.dividend_receipt_service import confirm_receipt, ReceiptConflict
from ..services.dividend_deduction_service import DeductionError, DividendNotFound, update_deductions
from sqlalchemy.exc import IntegrityError, OperationalError
from ..models import portfolio as models

router = APIRouter(
    prefix="/api/portfolio",
    tags=["Portfolio"]
)

@router.get("/summary", response_model=schemas.PortfolioSummary)
def get_summary(db: Session = Depends(get_db)):
    return portfolio_service.get_portfolio_summary(db)

@router.post("/transactions", response_model=schemas.Transaction)
def create_transaction(transaction: schemas.TransactionCreate, db: Session = Depends(get_db)):
    try:
        return portfolio_service.create_transaction(db, transaction)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@router.put("/transactions/{transaction_id}", response_model=schemas.Transaction)
def update_transaction(transaction_id: int, transaction: schemas.TransactionCreate, db: Session = Depends(get_db)):
    try:
        updated = portfolio_service.update_transaction(db, transaction_id, transaction)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not updated:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return updated

@router.delete("/transactions/{transaction_id}")
def delete_transaction(transaction_id: int, db: Session = Depends(get_db)):
    try:
        success = portfolio_service.delete_transaction(db, transaction_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not success:
        raise HTTPException(status_code=404, detail="Transaction not found")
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
def create_dividend(dividend: schemas.DividendCreate, db: Session = Depends(get_db)):
    try:
        return portfolio_service.create_dividend(db, dividend)
    except (ReceiptConflict, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Dividend already exists or requires explicit resolution") from exc

@router.put("/dividends/{dividend_id}", response_model=schemas.Dividend)
def update_dividend(dividend_id: int, dividend: schemas.DividendCreate, db: Session = Depends(get_db)):
    try:
        updated = portfolio_service.update_dividend(db, dividend_id, dividend)
    except ReceiptConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Dividend not found")
    return updated

@router.delete("/dividends/{dividend_id}")
def delete_dividend(dividend_id: int, db: Session = Depends(get_db)):
    try:
        success = portfolio_service.delete_dividend(db, dividend_id)
    except ReceiptConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not success:
        raise HTTPException(status_code=404, detail="Dividend not found")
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
def confirm_dividend_receipt(dividend_id: int, confirmation: schemas.ReceiptConfirmation, db: Session = Depends(get_db)):
    try:
        return confirm_receipt(db, dividend_id, confirmation.receipt_date, confirmation.account_id, confirmation.revision)
    except (ReceiptConflict, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc) if isinstance(exc, ReceiptConflict) else "Receipt conflicts with existing ledger; reload") from exc
    except OperationalError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Concurrent receipt or database contention; reload before retry") from exc


@router.patch("/dividends/{dividend_id}/deductions", response_model=schemas.Dividend)
def update_dividend_deductions(dividend_id: int, body: schemas.DeductionsUpdate, db: Session = Depends(get_db)):
    try:
        return update_deductions(db, dividend_id, body.fee, body.tax, body.revision)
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
