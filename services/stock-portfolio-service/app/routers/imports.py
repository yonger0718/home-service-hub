"""CSV import endpoints for transactions + dividends.

POST a multipart ``file`` (the CSV) with optional ``?dry_run=true`` to
preview without writing. 國泰 broker CSVs (detected by preamble row) are
auto-routed to the rehash-capable parser — same upload UX, no extra
parameter. A Firstrade file is imported only with the ``confirmation`` of
its dry run (``firstrade_import_check``). The response is the structured ``ImportResult`` plus the
parsed rows (so the UI can render a preview table).

After a successful (non-dry-run) commit with ``created > 0`` the service
schedules ``post_import_orchestrator.run_chain`` in a ``BackgroundTasks``
slot so derived state (symbol_map, dividend events, networth snapshots)
refreshes without blocking the HTTP response. The chain can also be
triggered manually via ``POST /api/portfolio/imports/recalc``.
"""

from __future__ import annotations

import json
import logging
from contextlib import ExitStack
from dataclasses import asdict
from datetime import date as dt_date, datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Path, Query, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from ..database import SessionLocal, get_db
from ..models import portfolio as portfolio_models
from ..schemas.cathay_statement import StatementPayload
from ..schemas.sinopac_futures_statement import FuturesPayload
from ..services.broker_sync import locks as broker_locks, upload_guard
from ..services import broker_cathay_service, broker_cathay_statement_service, broker_ib_flex_service, firstrade_import_check, import_service, sinopac_futures_statement_service, per_date_verify, post_import_orchestrator

router = APIRouter(prefix="/api/portfolio/imports", tags=["Portfolio Imports"])
logger = logging.getLogger(__name__)

_MAX_CSV_BYTES = 5 * 1024 * 1024  # 5 MiB — manual upload, not bulk pipeline


def _read_upload(file: UploadFile) -> bytes:
    raw = file.file.read(_MAX_CSV_BYTES + 1)
    if len(raw) > _MAX_CSV_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"CSV exceeds {_MAX_CSV_BYTES} bytes",
        )
    return raw


# The ledger broker a detected file format books under; a file of no known broker is booked as a manual entry.
_FORMAT_BROKER = {"cathay": portfolio_models.Broker.TW_CATHAY.value, "generic": portfolio_models.Broker.TW_MANUAL.value}


class _WayIn(ExitStack):
    """The way-in locks one import request holds, released when the handler is done."""

    def __init__(self) -> None:
        super().__init__()
        self.brokers: set[str] = set()


def _refuse_synced_brokers(way_in: _WayIn, db: Session, brokers, *, route: str, dry_run: bool) -> None:
    """409 when broker sync feeds one of ``brokers`` (also for a dry run: its counts would promise an import).

    Before the check the request takes each broker's way-in lock (shared) into ``way_in`` and keeps it until the
    handler is done, so no connection of that broker can become automatic while the file is being imported.
    """
    names = sorted({upload_guard.name(broker) for broker in brokers} - {""})
    for broker in names:
        if broker in way_in.brokers:
            continue
        if not way_in.enter_context(broker_locks.broker_way_in_lock(db, broker, exclusive=False)):
            logger.warning("file upload refused: route=%s broker=%s cause=switching dry_run=%s", route, broker, dry_run)
            raise HTTPException(
                status_code=409,
                detail=f"{broker} is being switched to broker sync right now. No ledger entries were written; "
                "try again in a moment.",
            )
        way_in.brokers.add(broker)
    found = upload_guard.refusals(db, names)
    if not found:
        return
    for refusal in found:
        logger.warning(
            "file upload refused: route=%s broker=%s connection=%s cause=%s dry_run=%s",
            route, refusal.broker, refusal.connection_id, refusal.cause, dry_run,
        )
    raise HTTPException(status_code=409, detail=" ".join(refusal.message for refusal in found))


def _row_brokers(parsed: import_service.ParseResult) -> set:
    return {row.payload.get("broker") for row in parsed.rows} - {None}


def _serialize_parse(parsed: import_service.ParseResult) -> list[dict]:
    return [
        {
            "row_index": row.row_index,
            "fingerprint": row.fingerprint,
            "payload": {
                key: (value.isoformat() if hasattr(value, "isoformat") else str(value))
                if value is not None
                else None
                for key, value in row.payload.items()
            },
            "status": row.status,
            "fx_pending": row.fx_pending,
        }
        for row in parsed.rows
    ]


def _serialize_result(
    parsed: import_service.ParseResult,
    result: import_service.ImportResult,
    *,
    recalc_scheduled: bool = False,
    csv_format: str = "generic",
    import_check: dict | None = None,
) -> dict:
    serialized_rows = _serialize_parse(parsed)
    # Broker imports surface a separate UI that expects a ``counts`` /
    # ``transactions`` / ``cash_flows`` / ``detected_broker`` shape — derive
    # these from the same ParseResult so both UIs read the same response.
    transactions = [
        row for row in serialized_rows
        if row["payload"].get("_kind") == "transaction" or row["payload"].get("_kind") is None
    ]
    cash_flows = [
        row for row in serialized_rows
        if row["payload"].get("_kind") == "cash_flow"
    ]
    detected_broker = csv_format if csv_format != "generic" else None
    return {
        "parsed": result.parsed,
        "created": result.created,
        "skipped_duplicates": result.skipped_duplicates,
        "dry_run": result.dry_run,
        "errors": [
            {"row_index": error.row_index, "message": error.message, "reason": error.message, "code": error.code}
            for error in result.errors
        ],
        "created_ids": result.created_ids,
        "rehashed": result.rehashed,
        "skipped_unresolved": result.skipped_unresolved,
        "skipped_unverified": result.skipped_unverified,
        "unresolved_names": [asdict(name) for name in result.unresolved_names],
        "override_validations": [
            asdict(validation) for validation in result.override_validations
        ],
        "would_rehash": result.would_rehash,
        "would_insert": result.would_insert,
        "would_skip_duplicate": result.would_skip_duplicate,
        "covered": result.covered,
        "rows": serialized_rows,
        "recalc_scheduled": recalc_scheduled,
        "csv_format": csv_format,
        "detected_broker": detected_broker,
        "transactions": transactions,
        "cash_flows": cash_flows,
        "counts": {
            "created": result.created,
            "skipped": result.skipped_duplicates,
            "rejected": len(result.errors),
        },
        **({"import_check": import_check} if import_check is not None else {}),
    }


def _touched_symbols_and_min_trade_date(
    db: Session, created_ids: list[int]
) -> tuple[set[str], Optional[dt_date]]:
    if not created_ids:
        return set(), None
    rows = (
        db.query(portfolio_models.Transaction.symbol, portfolio_models.Transaction.trade_date)
        .filter(portfolio_models.Transaction.id.in_(created_ids))
        .all()
    )
    if not rows:
        return set(), None
    symbols = {symbol for symbol, _ in rows}
    min_trade = min(trade_date for _, trade_date in rows)
    return symbols, min_trade.date() if isinstance(min_trade, datetime) else min_trade


def _touched_symbols_and_min_ex_date(
    db: Session, created_ids: list[int]
) -> tuple[set[str], Optional[dt_date]]:
    if not created_ids:
        return set(), None
    rows = (
        db.query(portfolio_models.Dividend.symbol, portfolio_models.Dividend.ex_dividend_date)
        .filter(portfolio_models.Dividend.id.in_(created_ids))
        .all()
    )
    if not rows:
        return set(), None
    symbols = {symbol for symbol, _ in rows}
    min_ex = min(ex_date for _, ex_date in rows)
    return symbols, min_ex.date() if isinstance(min_ex, datetime) else min_ex


def _maybe_schedule_chain(
    background_tasks: BackgroundTasks,
    *,
    touched_symbols: set[str],
    recalc_from: Optional[dt_date],
) -> bool:
    if recalc_from is None or not touched_symbols:
        return False
    if not post_import_orchestrator.is_enabled():
        return False
    recalc_to = post_import_orchestrator.today_tw()
    if recalc_from > recalc_to:
        recalc_from = recalc_to
    background_tasks.add_task(
        post_import_orchestrator.schedule_chain_sync,
        SessionLocal,
        recalc_from=recalc_from,
        recalc_to=recalc_to,
        touched_symbols=touched_symbols,
    )
    return True


@router.post("/transactions", response_model=dict)
def import_transactions(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    name_overrides: str = Form(default=""),
    confirmed_overrides: str = Form(default=""),
    confirmation: str = Form(default=""),
    dry_run: bool = Query(default=False),
    has_header: bool = Query(default=True),
    db: Session = Depends(get_db),
) -> dict | JSONResponse:
    # The way-in locks taken by the checks are held until every commit of this import is done.
    with _WayIn() as way_in:
        return _import_transactions(
            way_in, background_tasks, file, name_overrides, confirmed_overrides, confirmation, dry_run, has_header, db
        )


def _import_transactions(
    way_in: _WayIn,
    background_tasks: BackgroundTasks,
    file: UploadFile,
    name_overrides: str,
    confirmed_overrides: str,
    confirmation: str,
    dry_run: bool,
    has_header: bool,
    db: Session,
) -> dict | JSONResponse:
    raw = _read_upload(file)
    csv_format = import_service.detect_csv_format(raw)
    _refuse_synced_brokers(
        way_in, db, {_FORMAT_BROKER.get(csv_format, csv_format)}, route="transactions", dry_run=dry_run
    )
    try:
        overrides_dict = json.loads(name_overrides) if name_overrides.strip() else None
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail="name_overrides must be a JSON object",
        ) from exc
    if overrides_dict is not None and not isinstance(overrides_dict, dict):
        raise HTTPException(
            status_code=400,
            detail="name_overrides must be a JSON object",
        )
    try:
        confirmed_list = (
            json.loads(confirmed_overrides) if confirmed_overrides.strip() else []
        )
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail="confirmed_overrides must be a JSON array of strings",
        ) from exc
    if not isinstance(confirmed_list, list) or not all(
        isinstance(name, str) for name in confirmed_list
    ):
        raise HTTPException(
            status_code=400,
            detail="confirmed_overrides must be a JSON array of strings",
        )
    confirmed_set = set(confirmed_list)
    import_check = None
    try:
        if csv_format == "cathay":
            parsed = broker_cathay_service.parse_cathay_rows(
                raw,
                name_overrides=overrides_dict,
            )
            result = broker_cathay_service.parse_cathay_transactions_csv(
                raw,
                dry_run=dry_run,
                db=db,
                name_overrides=overrides_dict,
                confirmed_overrides=confirmed_set,
                parsed=parsed,
            )
        else:
            parsed = import_service.parse_transactions_csv(raw, has_header=has_header)
            _refuse_synced_brokers(way_in, db, _row_brokers(parsed), route="transactions", dry_run=dry_run)
            if csv_format == firstrade_import_check.BROKER:
                checked = firstrade_import_check.run(
                    db, raw, dry_run=dry_run, confirmation=confirmation.strip()
                )
                parsed, result, import_check = checked.parsed, checked.result, checked.block
            else:
                result = import_service.commit_transactions(db, parsed, dry_run=dry_run)
    except firstrade_import_check.ImportRefused as exc:
        logger.warning("firstrade import refused: cause=%s", exc.code)
        return JSONResponse(
            {"code": exc.status, "message": str(exc), "detail": exc.code}, status_code=exc.status
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    recalc_scheduled = False
    if not result.dry_run and result.created > 0:
        symbols, min_trade = _touched_symbols_and_min_trade_date(db, result.created_ids)
        recalc_scheduled = _maybe_schedule_chain(
            background_tasks, touched_symbols=symbols, recalc_from=min_trade
        )
    return _serialize_result(
        parsed, result, recalc_scheduled=recalc_scheduled, csv_format=csv_format, import_check=import_check
    )


@router.post("/csv", response_model=dict)
def import_csv(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    name_overrides: str = Form(default=""),
    confirmed_overrides: str = Form(default=""),
    confirmation: str = Form(default=""),
    dry_run: bool = Query(default=False),
    has_header: bool = Query(default=True),
    db: Session = Depends(get_db),
) -> dict | JSONResponse:
    return import_transactions(
        background_tasks=background_tasks,
        file=file,
        name_overrides=name_overrides,
        confirmed_overrides=confirmed_overrides,
        confirmation=confirmation,
        dry_run=dry_run,
        has_header=has_header,
        db=db,
    )


@router.post("/dividends")
def import_dividends(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    dry_run: bool = Query(default=False),
    has_header: bool = Query(default=True),
    db: Session = Depends(get_db),
) -> dict:
    raw = _read_upload(file)
    try:
        parsed = import_service.parse_dividends_csv(raw, has_header=has_header)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    result = import_service.commit_dividends(db, parsed, dry_run=dry_run)
    recalc_scheduled = False
    if not result.dry_run and result.created > 0:
        symbols, min_ex = _touched_symbols_and_min_ex_date(db, result.created_ids)
        recalc_scheduled = _maybe_schedule_chain(
            background_tasks, touched_symbols=symbols, recalc_from=min_ex
        )
    return _serialize_result(parsed, result, recalc_scheduled=recalc_scheduled)


@router.post("/verify-symbol")
def verify_symbol(body: dict = Body(...)) -> dict:
    name = (body.get("name") or "").strip()
    code = (body.get("code") or "").strip()
    raw_date = (body.get("trade_date") or "").strip()
    if not name or not code or not raw_date:
        raise HTTPException(
            status_code=400,
            detail="name, code, and trade_date are required",
        )
    try:
        trade_date = dt_date.fromisoformat(raw_date)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="trade_date must be YYYY-MM-DD",
        ) from exc
    validation = per_date_verify.verify_single(name, code, trade_date)
    return asdict(validation)


@router.post("/recalc")
def trigger_recalc(
    background_tasks: BackgroundTasks,
    body: dict = Body(default_factory=dict),
    db: Session = Depends(get_db),
) -> dict:
    raw_start = body.get("start_date")
    raw_end = body.get("end_date")
    try:
        start_date = dt_date.fromisoformat(raw_start) if raw_start else None
        end_date = dt_date.fromisoformat(raw_end) if raw_end else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"invalid date: {exc}") from exc

    if start_date is None:
        min_trade = db.query(func.min(portfolio_models.Transaction.trade_date)).scalar()
        if min_trade is None:
            raise HTTPException(status_code=409, detail="no transactions to recalc")
        start_date = (
            min_trade.date() if isinstance(min_trade, datetime) else min_trade
        )
    if end_date is None:
        end_date = post_import_orchestrator.today_tw()

    if start_date > end_date:
        raise HTTPException(
            status_code=400, detail="start_date must be <= end_date"
        )

    # Touched symbols = all distinct symbols ever traded (manual recalc rebuilds the whole series)
    touched = {
        sym
        for (sym,) in db.query(portfolio_models.Transaction.symbol).distinct().all()
    }
    if not touched:
        raise HTTPException(status_code=409, detail="no transactions to recalc")

    background_tasks.add_task(
        post_import_orchestrator.schedule_chain_sync,
        SessionLocal,
        recalc_from=start_date,
        recalc_to=end_date,
        touched_symbols=touched,
    )
    return {
        "recalc_scheduled": True,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "touched_symbols": sorted(touched),
    }


@router.post("/refresh-quotes", status_code=202, response_model=None)
def refresh_quotes(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict | Response:
    """Schedule a background refresh of today's stored prices and snapshot.

    Writes today's Taiwan closes into ``price_history`` when they are not
    stored yet, and replays today's ``portfolio_snapshot`` row from the
    stored closes, ``portfolio_xirr`` included. The dashboard sends this
    request only on an explicit click (刷新行情, 重試, or the phone menu
    item), never on page open.
    """
    today = post_import_orchestrator.today_tw()
    today_utc_eod = datetime.combine(
        today,
        datetime.max.time(),
        tzinfo=timezone(timedelta(hours=8)),
    ).astimezone(timezone.utc)
    signed_qty = case(
        (
            portfolio_models.Transaction.type
            == portfolio_models.TransactionType.BUY,
            portfolio_models.Transaction.quantity,
        ),
        else_=-portfolio_models.Transaction.quantity,
    )
    net_qty = func.sum(signed_qty)
    touched = {
        symbol
        for symbol, _qty in (
            db.query(
                portfolio_models.Transaction.symbol,
                net_qty.label("qty"),
            )
            .filter(portfolio_models.Transaction.trade_date <= today_utc_eod)
            .group_by(portfolio_models.Transaction.symbol)
            .having(net_qty > 0)
            .all()
        )
    }
    if not touched:
        return Response(status_code=204)

    if not post_import_orchestrator._RECALC_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="recalc in progress")
    # The background task re-acquires the lock; this short gap avoids queueing behind a long recalc.
    post_import_orchestrator._RECALC_LOCK.release()

    background_tasks.add_task(
        post_import_orchestrator.schedule_quotes_refresh_sync,
        SessionLocal,
        touched_symbols=touched,
    )
    return {
        "refresh_scheduled": True,
        "date": today.isoformat(),
        "touched_symbols": sorted(touched),
    }


@router.get("/recalc/status")
def recalc_status() -> dict:
    return post_import_orchestrator.latest_status()


def _stale_fx_count(errors, today: dt_date) -> int:
    """Missing-FX rows dated more than 3 days ago: the rate will not appear on its own, so a rerun will not help."""
    prefix = "missing FX rate for "
    count = 0
    for e in errors:
        if not e.message.startswith(prefix):
            continue
        try:
            day = dt_date.fromisoformat(e.message[len(prefix):len(prefix) + 10])
        except ValueError:
            continue
        if (today - day).days > 3:
            count += 1
    return count


@router.post("/ib-flex")
def import_ib_flex(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    dry_run: bool = Query(default=False),
    legacy_until: dt_date | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict:
    with _WayIn() as way_in:
        return _import_ib_flex(way_in, background_tasks, file, dry_run, legacy_until, db)


def _import_ib_flex(
    way_in: _WayIn,
    background_tasks: BackgroundTasks,
    file: UploadFile,
    dry_run: bool,
    legacy_until: dt_date | None,
    db: Session,
) -> dict:
    raw = _read_upload(file)
    _refuse_synced_brokers(way_in, db, {portfolio_models.Broker.IB.value}, route="ib-flex", dry_run=dry_run)
    try:
        original = broker_ib_flex_service.parse(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _refuse_synced_brokers(way_in, db, _row_brokers(original), route="ib-flex", dry_run=dry_run)
    # Same market override + re-hash the commit applies, so the legacy pass and the commit see one fingerprint.
    import_service.apply_market_overrides(db, original)
    legacy = (
        broker_ib_flex_service.legacy_duplicates(db, original, until=legacy_until, dry_run=dry_run)
        if legacy_until
        else broker_ib_flex_service.LegacyResult(pending=original, pairs=[])
    )
    try:
        result = import_service.commit_transactions(db, legacy.pending, dry_run=dry_run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    recalc_scheduled = False
    if not result.dry_run and result.created > 0:
        symbols, min_trade = _touched_symbols_and_min_trade_date(db, result.created_ids)
        recalc_scheduled = _maybe_schedule_chain(
            background_tasks, touched_symbols=symbols, recalc_from=min_trade
        )
    body = _serialize_result(original, result, recalc_scheduled=recalc_scheduled, csv_format="ib-flex")
    commit_errors = len(result.errors) - len(legacy.pending.errors)
    body["parsed"] = len(original.rows)
    body["legacy_duplicates"] = len(legacy.pairs)
    body["legacy_pairs"] = [asdict(p) for p in legacy.pairs]
    body["error_counts"] = {
        "parse": len(original.errors),
        "ambiguous": len(legacy.pending.errors) - len(original.errors),
        "commit": commit_errors,
        "stale_fx": _stale_fx_count(result.errors, post_import_orchestrator.today_tw()),
    }
    body["candidates"] = len(legacy.pending.rows) - result.skipped_duplicates - commit_errors
    return body


# --- 國泰證券 daily statement (spec 6, 7.1) --------------------------------
# Static sub-paths are declared before anything parameterised so they never
# collide with the POST on ``/cathay-statement``.


class CathayRunReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_at: AwareDatetime
    result: Literal["ok", "latched", "failed"]
    code: Optional[str] = Field(default=None, max_length=64)
    files_seen: int = Field(ge=0)
    posted: int = Field(ge=0)


@router.post("/cathay-statement")
def import_cathay_statement(
    payload: StatementPayload,
    background_tasks: BackgroundTasks,
    response: Response,
    dry_run: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> dict:
    outcome = broker_cathay_statement_service.import_statement(db, payload, dry_run=dry_run)
    if outcome.errors:
        # A rolled-back attempt must read as transient to the worker (spec 6).
        response.status_code = 500
    elif outcome.created_ids:
        symbols, min_trade = _touched_symbols_and_min_trade_date(db, outcome.created_ids)
        _maybe_schedule_chain(background_tasks, touched_symbols=symbols, recalc_from=min_trade)
    return {
        "outcome": outcome.outcome,
        "trade_date": outcome.trade_date.isoformat(),
        "reason": outcome.reason,
        "counts": outcome.counts,
        "holdings_diff": outcome.holdings_diff,
        "errors": outcome.errors,
    }


@router.get("/cathay-statement/pending")
def cathay_statement_pending(db: Session = Depends(get_db)) -> dict:
    return broker_cathay_statement_service.pending_days(db)


@router.post("/cathay-statement/runs", status_code=204)
def cathay_statement_record_run(report: CathayRunReport, db: Session = Depends(get_db)) -> Response:
    broker_cathay_statement_service.record_run(db, report.model_dump())
    return Response(status_code=204)


@router.get("/cathay-statement/runs/latest")
def cathay_statement_latest_run(db: Session = Depends(get_db)) -> dict:
    return broker_cathay_statement_service.latest_runs(db)


class AckUndoBody(BaseModel):
    """The undo token an ack answered (#426); opaque to the client."""

    model_config = ConfigDict(extra="forbid")

    undo_token: str = Field(min_length=1, max_length=2048)


_UNDO_CHANGED = "changed"  # one answer for every refusal: the SPA shows 「這筆已經變動，沒有復原」


@router.post("/cathay-statement/days/{trade_date}/ack")
def cathay_statement_ack(trade_date: dt_date, db: Session = Depends(get_db)) -> dict:
    acked = broker_cathay_statement_service.acknowledge_day(db, trade_date)
    if acked is None:
        raise HTTPException(status_code=404, detail="no pending statement for this date")
    day, token = acked
    return {"trade_date": day.trade_date.isoformat(), "ack_status": day.ack_status, "undo_token": token}


@router.post("/cathay-statement/days/{trade_date}/ack/undo")
def cathay_statement_ack_undo(trade_date: dt_date, body: AckUndoBody, db: Session = Depends(get_db)) -> dict:
    if not broker_cathay_statement_service.undo_ack(db, trade_date, body.undo_token):
        raise HTTPException(status_code=409, detail=_UNDO_CHANGED)
    return {}


# --- 永豐期貨 statements (spec 8) -------------------------------------------


class FuturesValidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payloads: list[FuturesPayload] = Field(max_length=200)


@router.post("/sinopac-futures-statement")
def import_sinopac_futures_statement(
    payload: FuturesPayload,
    response: Response,
    dry_run: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> dict:
    outcome = sinopac_futures_statement_service.import_statement(db, payload, dry_run=dry_run)
    if outcome.errors:
        # A rolled-back attempt must read as transient to the worker.
        response.status_code = 500
    return {"outcome": outcome.outcome, "key": outcome.key, "findings": outcome.findings, "errors": outcome.errors}


@router.get("/sinopac-futures-statement/pending")
def sinopac_futures_pending(db: Session = Depends(get_db)) -> dict:
    return sinopac_futures_statement_service.pending(db)


@router.post("/sinopac-futures-statement/validate")
def sinopac_futures_validate(body: FuturesValidateBody, db: Session = Depends(get_db)) -> dict:
    return sinopac_futures_statement_service.validate_archive(db, body.payloads)


@router.post("/sinopac-futures-statement/runs", status_code=204)
def sinopac_futures_record_run(report: CathayRunReport, db: Session = Depends(get_db)) -> Response:
    sinopac_futures_statement_service.record_run(db, report.model_dump())
    return Response(status_code=204)


@router.get("/sinopac-futures-statement/runs/latest")
def sinopac_futures_latest_run(db: Session = Depends(get_db)) -> dict:
    return sinopac_futures_statement_service.latest_runs(db)


@router.post("/sinopac-futures-statement/days/{key}/ack")
def sinopac_futures_ack(
    key: str = Path(pattern=r"^\d{4}-\d{2}(-\d{2})?$"),
    status: Literal["conflict", "findings"] = Query(),
    db: Session = Depends(get_db),
) -> dict:
    try:
        token = sinopac_futures_statement_service.acknowledge(db, key, status)
    except ValueError:
        raise HTTPException(status_code=422, detail="bad key")
    if token is None:
        raise HTTPException(status_code=404, detail="nothing pending for this key")
    return {"undo_token": token}


@router.post("/sinopac-futures-statement/days/{key}/ack/undo")
def sinopac_futures_ack_undo(
    body: AckUndoBody,
    key: str = Path(pattern=r"^\d{4}-\d{2}(-\d{2})?$"),
    status: Literal["conflict", "findings"] = Query(),
    db: Session = Depends(get_db),
) -> dict:
    try:
        undone = sinopac_futures_statement_service.undo_ack(db, key, status, body.undo_token)
    except ValueError:
        raise HTTPException(status_code=422, detail="bad key")
    if not undone:
        raise HTTPException(status_code=409, detail=_UNDO_CHANGED)
    return {}
