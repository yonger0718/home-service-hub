"""Post-import recalc chain.

Runs after a successful CSV commit (or on demand via the manual endpoint).
Sequentially: symbol-name backfill → pending historical dividend recording for touched
symbols → networth backfill across the affected date range. Each step is
isolated so a single TWSE outage cannot block the rest of the chain.

State is kept in-process: a module-level ``_LATEST_RESULTS`` dict keyed
by start timestamp, plus a ``threading.Lock`` that serializes concurrent
invocations. This fits the single-instance deployment; a worker queue
would be overkill and adds an operational surface for one user.

The lock is a thread lock (not asyncio.Lock) because FastAPI ``BackgroundTasks``
runs sync callables in worker threads, each of which spins up its own event loop
via ``asyncio.run``. An asyncio.Lock bound to a different loop would raise
``RuntimeError`` under concurrent invocations.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import date as dt_date, datetime, timedelta, timezone
from typing import Any, Callable, ContextManager, Optional

from . import (
    dividend_reconciliation_service,
    networth_backfill_service,
    symbol_map_service,
)

logger = logging.getLogger(__name__)

_TW_OFFSET = timezone(timedelta(hours=8))
_RECALC_LOCK = threading.Lock()
_RESULTS_LOCK = threading.Lock()
_PENDING_LOCK = threading.Lock()
_CHAIN_RUNNING: bool = False
_PENDING_CHAIN: Optional["_PendingChain"] = None
_LATEST_RESULTS: dict[str, "ChainResult"] = {}
_FLAG_ENV = "POST_IMPORT_RECALC_ENABLED"


# ---------- Public types ----------


@dataclass
class _PendingChain:
    session_factory: Callable[[], ContextManager]
    recalc_from: dt_date
    recalc_to: dt_date
    symbol_from: dict[str, dt_date]


@dataclass(frozen=True)
class ScheduleOutcome:
    status: str  # "true" | "false" | "pending"
    recalc_from: Optional[dt_date] = None


@dataclass
class StepResult:
    name: str
    status: str  # "ok" | "failed" | "skipped" | "partial"
    detail: dict = field(default_factory=dict)
    error: Optional[str] = None


@dataclass
class ChainResult:
    state: str  # "running" | "completed" | "partial" | "failed"
    started_at: str
    finished_at: Optional[str] = None
    recalc_from: Optional[str] = None
    recalc_to: Optional[str] = None
    touched_symbols: list[str] = field(default_factory=list)
    steps: list[StepResult] = field(default_factory=list)
    current_step: Optional[str] = None
    kind: str = "import"


# ---------- Module helpers ----------


def is_enabled() -> bool:
    """Feature flag — `POST_IMPORT_RECALC_ENABLED=false` disables auto-scheduling."""
    return os.getenv(_FLAG_ENV, "true").strip().lower() not in {"false", "0", "no"}


def today_tw() -> dt_date:
    return datetime.now(_TW_OFFSET).date()


def _prune_results_locked() -> None:
    """Caller must hold _RESULTS_LOCK."""
    # Keep the newest result of each kind until superseded (or process restart).
    # A TTL must not turn unresolved import work into idle after quote activity.
    newest = {}
    for key, result in _LATEST_RESULTS.items():
        newest[result.kind] = max(key, newest.get(result.kind, key))
    for key, result in list(_LATEST_RESULTS.items()):
        if key != newest[result.kind]:
            _LATEST_RESULTS.pop(key, None)


def _store(result: ChainResult) -> None:
    with _RESULTS_LOCK:
        _LATEST_RESULTS[result.started_at] = result
        _prune_results_locked()


def latest_status() -> dict:
    """Return the latest import plus separate quote result; bounded in-process state."""
    with _RESULTS_LOCK:
        _prune_results_locked()
        if not _LATEST_RESULTS:
            return {"state": "idle"}
        imports = [r for r in _LATEST_RESULTS.values() if r.kind == "import"]
        quotes = [r for r in _LATEST_RESULTS.values() if r.kind == "quotes"]
        result = max(imports or quotes, key=lambda r: r.started_at)
        status = _serialize(result)
        status["quote_refresh"] = _serialize(max(quotes, key=lambda r: r.started_at)) if quotes else {"state": "idle"}
        return status


def _serialize(result: ChainResult) -> dict:
    return {
        "state": result.state,
        "kind": result.kind,
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "recalc_from": result.recalc_from,
        "recalc_to": result.recalc_to,
        "touched_symbols": result.touched_symbols,
        "current_step": result.current_step,
        "steps": [
            {
                "name": step.name,
                "status": step.status,
                "detail": step.detail,
                "error": step.error,
            }
            for step in result.steps
        ],
    }


def reset_state_for_tests() -> None:
    """Drop in-memory state. Tests only."""
    global _CHAIN_RUNNING, _PENDING_CHAIN
    with _RESULTS_LOCK:
        _LATEST_RESULTS.clear()
    with _PENDING_LOCK:
        _CHAIN_RUNNING = False
        _PENDING_CHAIN = None


# ---------- Chain steps ----------


def _step_symbol_map_backfill(session_factory: Callable[[], ContextManager]) -> StepResult:
    try:
        with session_factory() as db:
            outcome = symbol_map_service.backfill_transactions(db, dry_run=False)
        return StepResult(name="symbol_map_backfill", status="ok", detail=outcome)
    except Exception as exc:  # noqa: BLE001 — chain must continue
        logger.exception(
            "post_import.step_failed",
            extra={"step": "symbol_map_backfill", "error": str(exc)},
        )
        return StepResult(
            name="symbol_map_backfill", status="failed", error=str(exc)
        )


def _step_dividends(
    session_factory: Callable[[], ContextManager],
    touched_symbols: set[str],
    recalc_from: dt_date,
    recalc_to: dt_date,
) -> StepResult:
    if not touched_symbols:
        return StepResult(
            name="dividend_auto_record", status="skipped",
            detail={"reason": "no touched symbols"},
        )
    try:
        with session_factory() as db:
            detail = dividend_reconciliation_service.reconcile(db, touched_symbols, recalc_from, recalc_to)
            db.commit()
        errors = detail["source_errors"]
        deferred = detail["deferred_events"]
        status = "partial" if errors or deferred else "ok"
        if errors and not detail["sources_succeeded"]:
            status = "failed"
        return StepResult(
            name="dividend_auto_record", status=status, detail=detail,
            error="historical sources incomplete" if errors else (
                dividend_reconciliation_service.DEFERRED_REASON if deferred else None
            ),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "post_import.step_failed",
            extra={"step": "dividend_auto_record", "error": str(exc)},
        )
        return StepResult(
            name="dividend_auto_record", status="failed", error=str(exc)
        )


_STEP_SEVERITY: dict[str, int] = {
    "skipped": 0,
    "ok": 1,
    "partial": 2,
    "failed": 3,
}


def _run_dividend_step(
    session_factory: Callable[[], ContextManager],
    touched_symbols: set[str],
    recalc_from: dt_date,
    recalc_to: dt_date,
    symbol_from: Optional[dict[str, dt_date]] = None,
) -> StepResult:
    if (
        not touched_symbols
        or not symbol_from
        or all(
            symbol_from.get(sym, recalc_from) == recalc_from
            for sym in touched_symbols
        )
    ):
        return _step_dividends(session_factory, touched_symbols, recalc_from, recalc_to)

    groups: dict[dt_date, set[str]] = {}
    for sym in touched_symbols:
        start = symbol_from.get(sym, recalc_from)
        groups.setdefault(start, set()).add(sym)

    results = [
        _step_dividends(session_factory, group_symbols, start, recalc_to)
        for start, group_symbols in sorted(groups.items())
    ]
    if len(results) == 1:
        return results[0]

    merged_detail: dict[str, Any] = {}
    for step in results:
        for key, value in step.detail.items():
            if isinstance(value, bool):
                merged_detail[key] = merged_detail.get(key, False) or value
            elif isinstance(value, int):
                merged_detail[key] = merged_detail.get(key, 0) + value
            elif isinstance(value, list):
                merged_detail.setdefault(key, []).extend(value)
            elif key not in merged_detail:
                merged_detail[key] = value

    worst_status = max(
        (step.status for step in results),
        key=lambda s: _STEP_SEVERITY.get(s, 3),
    )
    first_error = next((step.error for step in results if step.error), None)
    return StepResult(
        name="dividend_auto_record",
        status=worst_status,
        detail=merged_detail,
        error=first_error,
    )


def _step_networth_backfill(
    session_factory: Callable[[], ContextManager],
    recalc_from: dt_date,
    recalc_to: dt_date,
) -> StepResult:
    try:
        with session_factory() as db:
            active_dates = networth_backfill_service.compute_active_dates(
                db, recalc_from, recalc_to
            )
            if not active_dates:
                inactive_weekdays = networth_backfill_service.count_trading_days(
                    recalc_from, recalc_to
                )
                return StepResult(
                    name="networth_backfill",
                    status="ok",
                    detail={
                        "dates_processed": 0,
                        "dates_skipped": 0,
                        "dates_inactive": inactive_weekdays,
                        "rows_written": 0,
                        "snapshots_written": 0,
                        "stale_rows_deleted": 0,
                        "errors": [],
                        **networth_backfill_service.valuation_notes(
                            networth_backfill_service.NetworthBackfillResult()
                        ),
                    },
                )
            outcome = networth_backfill_service.run_backfill(
                db,
                recalc_from,
                recalc_to,
                phase="both",
                active_dates=active_dates,
            )
        detail = {
            "dates_processed": outcome.dates_processed,
            "dates_skipped": outcome.dates_skipped,
            "dates_inactive": outcome.dates_inactive,
            "rows_written": outcome.rows_written,
            "snapshots_written": outcome.snapshots_written,
            "stale_rows_deleted": outcome.stale_rows_deleted,
            "errors": [
                {"date": err.date.isoformat(), "reason": err.reason}
                for err in outcome.errors
            ],
            # Carried closes, unpriced holdings, missing FX rates: informational, the step stays "ok".
            **networth_backfill_service.valuation_notes(outcome),
        }
        status = "ok" if not outcome.errors else "partial"
        return StepResult(name="networth_backfill", status=status, detail=detail)
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "post_import.step_failed",
            extra={"step": "networth_backfill", "error": str(exc)},
        )
        return StepResult(name="networth_backfill", status="failed", error=str(exc))


# ---------- Orchestrator ----------


def _final_state(steps: list[StepResult]) -> str:
    statuses = {step.status for step in steps}
    if statuses == {"ok"} or statuses <= {"ok", "skipped"}:
        return "completed"
    if "failed" in statuses and not (statuses & {"ok", "partial"}):
        return "failed"
    return "partial"


async def run_chain(
    session_factory: Callable[[], ContextManager],
    *,
    recalc_from: dt_date,
    recalc_to: dt_date,
    touched_symbols: set[str],
    symbol_from: Optional[dict[str, dt_date]] = None,
) -> ChainResult:
    """Run the full recalc chain. Caller (``schedule_chain_sync``) holds
    ``_RECALC_LOCK`` for the duration so this coroutine does not touch the lock
    itself — see module docstring for why the lock is ``threading.Lock``."""
    started = datetime.now(timezone.utc)
    result = ChainResult(
        state="running",
        started_at=started.isoformat(),
        recalc_from=recalc_from.isoformat(),
        recalc_to=recalc_to.isoformat(),
        touched_symbols=sorted(touched_symbols),
        current_step="awaiting_lock",
    )
    _store(result)

    loop = asyncio.get_running_loop()

    for step_name, runner in (
        ("symbol_map_backfill", lambda: _step_symbol_map_backfill(session_factory)),
        (
            "dividend_auto_record",
            lambda: _run_dividend_step(
                session_factory,
                touched_symbols,
                recalc_from,
                recalc_to,
                symbol_from,
            ),
        ),
        (
            "networth_backfill",
            lambda: _step_networth_backfill(session_factory, recalc_from, recalc_to),
        ),
    ):
        result.current_step = step_name
        _store(result)
        step_result = await loop.run_in_executor(None, runner)
        result.steps.append(step_result)
        _store(result)

    result.current_step = None
    result.finished_at = datetime.now(timezone.utc).isoformat()
    result.state = _final_state(result.steps)
    _store(result)
    logger.info(
        "post_import.chain_done",
        extra={
            "state": result.state,
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "touched_symbols": result.touched_symbols,
        },
    )
    return result


async def run_chain_quotes_only(
    session_factory: Callable[[], ContextManager],
    *,
    today: dt_date,
    touched_symbols: set[str],
) -> ChainResult:
    started = datetime.now(timezone.utc)
    result = ChainResult(
        state="running",
        kind="quotes",
        started_at=started.isoformat(),
        recalc_from=today.isoformat(),
        recalc_to=today.isoformat(),
        touched_symbols=sorted(touched_symbols),
        current_step="awaiting_lock",
    )
    _store(result)

    loop = asyncio.get_running_loop()
    result.current_step = "networth_backfill"
    _store(result)
    step_result = await loop.run_in_executor(
        None,
        lambda: _step_networth_backfill(session_factory, today, today),
    )
    result.steps.append(step_result)
    _store(result)

    result.current_step = None
    result.finished_at = datetime.now(timezone.utc).isoformat()
    result.state = _final_state(result.steps)
    _store(result)
    logger.info(
        "post_import.quotes_refresh_done",
        extra={
            "state": result.state,
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "touched_symbols": result.touched_symbols,
        },
    )
    return result


def _merge_pending_locked(
    session_factory: Callable[[], ContextManager],
    *,
    recalc_from: dt_date,
    recalc_to: dt_date,
    touched_symbols: set[str],
) -> _PendingChain:
    """Merge a follow-up request into the single pending slot. Caller holds ``_PENDING_LOCK``."""
    global _PENDING_CHAIN
    if _PENDING_CHAIN is None:
        _PENDING_CHAIN = _PendingChain(
            session_factory=session_factory,
            recalc_from=recalc_from,
            recalc_to=recalc_to,
            symbol_from={sym: recalc_from for sym in touched_symbols},
        )
    else:
        _PENDING_CHAIN.recalc_from = min(_PENDING_CHAIN.recalc_from, recalc_from)
        _PENDING_CHAIN.recalc_to = max(_PENDING_CHAIN.recalc_to, recalc_to)
        for sym in touched_symbols:
            prev = _PENDING_CHAIN.symbol_from.get(sym)
            _PENDING_CHAIN.symbol_from[sym] = (
                recalc_from if prev is None else min(prev, recalc_from)
            )
    return _PENDING_CHAIN


def schedule_chain_sync(
    session_factory: Callable[[], ContextManager],
    *,
    recalc_from: dt_date,
    recalc_to: dt_date,
    touched_symbols: set[str],
) -> Optional[ChainResult]:
    """Sync entrypoint for FastAPI ``BackgroundTasks`` (which calls regular callables).

    Serializes concurrent chain runs via ``_RECALC_LOCK`` and coalesces
    full-chain requests arriving while a chain is active into one pending slot
    (earliest ``recalc_from``, latest ``recalc_to``, per-symbol earliest start),
    running one follow-up chain after the active run completes.

    The lock is acquired here (sync, before spawning the event loop) so each
    ``asyncio.run`` below operates on its own loop without ever touching the
    shared lock primitive.
    """
    global _CHAIN_RUNNING, _PENDING_CHAIN
    cur_factory = session_factory
    cur_from = recalc_from
    cur_to = recalc_to
    cur_symbols = set(touched_symbols)
    cur_symbol_from: dict[str, dt_date] = {sym: cur_from for sym in cur_symbols}
    last: Optional[ChainResult] = None
    claimed = False
    try:
        with _PENDING_LOCK:
            if _CHAIN_RUNNING:
                _merge_pending_locked(
                    cur_factory,
                    recalc_from=cur_from,
                    recalc_to=cur_to,
                    touched_symbols=cur_symbols,
                )
                return None
            claimed = True
            _CHAIN_RUNNING = True
            if _PENDING_CHAIN is not None:
                cur_from = min(cur_from, _PENDING_CHAIN.recalc_from)
                cur_to = max(cur_to, _PENDING_CHAIN.recalc_to)
                for sym, start in _PENDING_CHAIN.symbol_from.items():
                    prev = cur_symbol_from.get(sym)
                    cur_symbol_from[sym] = start if prev is None else min(prev, start)
                cur_symbols = set(cur_symbol_from)
                _PENDING_CHAIN = None

        with _RECALC_LOCK:
            while True:
                run_kwargs: dict[str, Any] = {
                    "recalc_from": cur_from,
                    "recalc_to": cur_to,
                    "touched_symbols": cur_symbols,
                }
                if any(start != cur_from for start in cur_symbol_from.values()):
                    run_kwargs["symbol_from"] = dict(cur_symbol_from)
                try:
                    last = asyncio.run(run_chain(cur_factory, **run_kwargs))
                except Exception:  # noqa: BLE001 — drain any pending follow-up chain
                    logger.exception(
                        "post_import.chain_failed",
                        extra={
                            "recalc_from": cur_from.isoformat(),
                            "recalc_to": cur_to.isoformat(),
                            "touched_symbols": sorted(cur_symbols),
                        },
                    )
                    last = None
                with _PENDING_LOCK:
                    if _PENDING_CHAIN is None:
                        _CHAIN_RUNNING = False
                        claimed = False
                        return last
                    pending = _PENDING_CHAIN
                    _PENDING_CHAIN = None
                cur_factory = pending.session_factory
                cur_from = pending.recalc_from
                cur_to = pending.recalc_to
                cur_symbol_from = pending.symbol_from
                cur_symbols = set(cur_symbol_from)
    except BaseException:
        if claimed:
            left_pending: Optional[_PendingChain] = None
            with _PENDING_LOCK:
                _CHAIN_RUNNING = False
                left_pending = _PENDING_CHAIN
            claimed = False
            if left_pending is not None:
                logger.error(
                    "post_import.chain_aborted_with_pending",
                    extra={
                        "recalc_from": left_pending.recalc_from.isoformat(),
                        "recalc_to": left_pending.recalc_to.isoformat(),
                        "touched_symbols": sorted(left_pending.symbol_from),
                    },
                )
        raise
    finally:
        if claimed:
            with _PENDING_LOCK:
                _CHAIN_RUNNING = False


def request_chain(
    background_tasks: Any,
    session_factory: Callable[[], ContextManager],
    *,
    touched_symbols: set[str],
    recalc_from: Optional[dt_date],
    require_symbols: bool = False,
) -> ScheduleOutcome:
    """Schedule a post-import recalc chain or coalesce into the pending slot.

    Never raises: any scheduling failure is logged and reported as
    ``ScheduleOutcome(status="false", recalc_from=None)`` so a committed write
    still succeeds.
    """
    if recalc_from is None or (require_symbols and not touched_symbols):
        return ScheduleOutcome(status="false", recalc_from=None)
    try:
        if not is_enabled():
            return ScheduleOutcome(status="false", recalc_from=None)
        recalc_to = today_tw()
        effective_from = recalc_to if recalc_from > recalc_to else recalc_from
        with _PENDING_LOCK:
            if _CHAIN_RUNNING:
                pending = _merge_pending_locked(
                    session_factory,
                    recalc_from=effective_from,
                    recalc_to=recalc_to,
                    touched_symbols=touched_symbols,
                )
                return ScheduleOutcome(status="pending", recalc_from=pending.recalc_from)
        background_tasks.add_task(
            schedule_chain_sync,
            session_factory,
            recalc_from=effective_from,
            recalc_to=recalc_to,
            touched_symbols=set(touched_symbols),
        )
        return ScheduleOutcome(status="true", recalc_from=effective_from)
    except Exception:  # noqa: BLE001 — write already committed; never fail the request
        logger.exception(
            "post_import.schedule_failed",
            extra={
                "recalc_from": recalc_from.isoformat() if recalc_from else None,
                "touched_symbols": sorted(touched_symbols),
            },
        )
        return ScheduleOutcome(status="false", recalc_from=None)


def schedule_write_recalc(
    background_tasks: Any,
    response: Any,
    session_factory: Callable[[], ContextManager],
    *,
    recalc_from: Optional[dt_date],
    touched_symbols: set[str],
) -> ScheduleOutcome:
    """Schedule a post-write recalc chain and set ``X-Recalc-*`` response headers."""
    try:
        outcome = request_chain(
            background_tasks,
            session_factory,
            touched_symbols=touched_symbols,
            recalc_from=recalc_from,
            require_symbols=False,
        )
    except Exception:  # noqa: BLE001 — write already committed; never fail the request
        logger.exception(
            "post_import.schedule_failed",
            extra={
                "recalc_from": recalc_from.isoformat() if recalc_from else None,
                "touched_symbols": sorted(touched_symbols),
            },
        )
        outcome = ScheduleOutcome(status="false", recalc_from=None)
    response.headers["X-Recalc-Scheduled"] = outcome.status
    if outcome.recalc_from is not None:
        response.headers["X-Recalc-From"] = outcome.recalc_from.isoformat()
    return outcome


def schedule_quotes_refresh_sync(
    session_factory: Callable[[], ContextManager],
    *,
    touched_symbols: set[str],
) -> ChainResult:
    today = today_tw()
    with _RECALC_LOCK:
        return asyncio.run(
            run_chain_quotes_only(
                session_factory,
                today=today,
                touched_symbols=touched_symbols,
            )
        )
