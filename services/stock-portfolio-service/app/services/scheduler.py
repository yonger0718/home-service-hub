"""APScheduler scaffold for stock-portfolio-service.

Runs three cron jobs in a single in-process ``BackgroundScheduler`` tied
to ``Asia/Taipei``:

- ``tw_daily_prices`` — 17:00 Mon-Fri — backfills TWSE+TPEx EoD into
  ``price_history``.
- ``quote_refresh`` — every 15 min between 09:00 and 13:30 Mon-Fri —
  pre-warms TWSE quote cache for active-holding symbols. Gated by
  :func:`is_tw_market_session` so the 13:00-13:30 leg only fires inside
  the session.
- ``portfolio_snapshot`` — 15:30 daily — stub placeholder until the next
  change wires the snapshot table.
- ``foreign_price_refresh`` — 17:30 daily — refreshes foreign OHLC rows
  into ``price_history``.
- ``foreign_price_refresh_morning`` — 06:30 Tue-Sat — refreshes foreign
  OHLC rows after the US market close.

The scheduler is started from the FastAPI ``startup`` event when
``SCHEDULER_ENABLED`` is truthy (default ``true``) and stopped on
``shutdown``. Tests set ``SCHEDULER_ENABLED=false`` so the scheduler
never boots inside the test process.
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime, time, timezone, timedelta
from decimal import Decimal
from typing import Callable, ContextManager

import structlog
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from datetime import timedelta as _timedelta

from . import (
    dividend_auto_record_service,
    dividend_event_service,
    foreign_dividend_service,
    fx_rate_service,
    market_data_service,
    portfolio_service,
    portfolio_snapshot_service,
    symbol_map_service,
    twse_service,
)
from .dividend_history_service import HistoricalDividendEvent
from .quotes import dispatcher as quote_dispatcher
from .quotes import fx_rate_service as quote_fx_rate_service

logger = logging.getLogger(__name__)
# For a line whose fields must be readable in the log: the formatter drops the ``extra=`` of a stdlib line.
log = structlog.get_logger(__name__)

TW_TIMEZONE = "Asia/Taipei"
_TW_OFFSET = timezone(timedelta(hours=8))
SESSION_OPEN = time(9, 0)
SESSION_CLOSE = time(13, 30)


def is_tw_market_session(now: datetime) -> bool:
    """Return true on a TW weekday inside ``09:00 <= time < 13:30``.

    No holiday calendar — Mon-Fri + time-of-day window only.
    """
    if now.weekday() >= 5:
        return False
    current = now.time()
    return SESSION_OPEN <= current < SESSION_CLOSE


def _now_tw() -> datetime:
    return datetime.now(_TW_OFFSET)


def _today_tw() -> date:
    return _now_tw().date()


def _is_tw_trading_day(day: date) -> bool:
    """Return true on a TW weekday (Mon-Fri); no holiday calendar."""
    return day.weekday() < 5


def run_tw_daily_prices(session_factory: Callable[[], ContextManager]) -> dict:
    """Backfill TWSE+TPEx EoD for today (TW)."""
    today = _today_tw()
    with session_factory() as db:
        result = market_data_service.backfill_date(db, today, market="BOTH")
    logger.info(
        "scheduler.tw_daily_prices.done",
        extra={
            "date": result["date"],
            "twse_rows": result["twse_rows"],
            "tpex_rows": result["tpex_rows"],
            "written": result["written"],
        },
    )
    if _is_tw_trading_day(today):
        for exchange, row_count in (
            ("TWSE", result["twse_rows"]),
            ("TPEx", result["tpex_rows"]),
        ):
            if row_count == 0:
                log.warning(
                    "scheduler.tw_daily_prices.partial",
                    exchange=exchange,
                    date=result["date"],
                )
    return result


def run_quote_refresh(session_factory: Callable[[], ContextManager]) -> dict:
    """Pre-warm TWSE quote cache for active-holding symbols."""
    if not is_tw_market_session(_now_tw()):
        logger.debug("scheduler.quote_refresh.skipped_outside_session")
        return {"skipped": True, "reason": "outside_session"}
    with session_factory() as db:
        symbols = sorted(portfolio_service.get_active_holdings(db).keys())
    if not symbols:
        logger.debug("scheduler.quote_refresh.no_active_symbols")
        return {"skipped": True, "reason": "no_active_symbols"}
    quotes = twse_service.get_stock_quotes(symbols)
    logger.info(
        "scheduler.quote_refresh.done",
        extra={"requested": len(symbols), "received": len(quotes)},
    )
    return {"requested": len(symbols), "received": len(quotes)}


def run_portfolio_snapshot(session_factory: Callable[[], ContextManager]) -> dict:
    """Persist today's PortfolioSummary into ``portfolio_snapshot``.

    Swallows any exception raised by the underlying service so the
    scheduler thread keeps running; a missed day is preferable to a
    dead cron.
    """
    try:
        with session_factory() as db:
            snapshot, gaps = portfolio_snapshot_service.write_today_snapshot_with_gaps(db)
    except Exception as exc:  # noqa: BLE001 — scheduler must not die
        logger.exception("scheduler.portfolio_snapshot.failed", extra={"error": str(exc)})
        return {"status": "failed", "error": str(exc)}
    logger.info(
        "scheduler.portfolio_snapshot.done",
        extra={
            "date": snapshot.date.isoformat(),
            "total_market_value": str(snapshot.total_market_value),
            "total_cost": str(snapshot.total_cost),
        },
    )
    if gaps.not_valued or gaps.stale_prices or gaps.carried_prices:
        log.warning(
            "scheduler.portfolio_snapshot.gaps",
            date=snapshot.date.isoformat(),
            not_valued=gaps.not_valued,
            stale_prices=gaps.stale_prices,
            carried_prices=gaps.carried_prices,
        )
    return {
        "status": "ok",
        "date": snapshot.date.isoformat(),
        "not_valued": gaps.not_valued,
        "stale_prices": gaps.stale_prices,
        "carried_prices": gaps.carried_prices,
    }


def _event_row_to_historical(row, source: str) -> HistoricalDividendEvent:
    """Bridge DividendEventRow → HistoricalDividendEvent for the recorder."""
    return HistoricalDividendEvent(
        symbol=row.symbol,
        ex_date=row.ex_dividend_date,
        cash_dividend_per_share=row.cash_dividend,
        stock_dividend_per_thousand=(
            (row.stock_dividend * 1000) if row.stock_dividend is not None else None
        ),
        previous_close=None,
        reference_price=None,
        source=source,
    )


def run_dividend_auto_record(session_factory: Callable[[], ContextManager]) -> dict:
    """Record dividend events whose ex-date falls in the last 7 days.

    Pulls the merged upcoming-events feed for currently-held symbols,
    filters to events with `ex_date in [today-7, today]`, and feeds
    each to ``auto_record_for_event``. Exceptions are swallowed so the
    cron thread keeps running.
    """
    try:
        today = _today_tw()
        window_start = today - _timedelta(days=7)
        with session_factory() as db:
            holdings = portfolio_service.get_active_holdings(db)
            held_symbols = set(holdings.keys())
            name_for = {
                sym: (info.get("name") if isinstance(info, dict) else None)
                for sym, info in holdings.items()
            }
            events = dividend_event_service.fetch_upcoming_for_holdings(
                held_symbols, from_date=window_start
            )
            cash_inserted = 0
            stock_inserted = 0
            events_processed = 0
            for row in events:
                if row.ex_dividend_date > today:
                    continue
                historical = _event_row_to_historical(row, row.source)
                events_processed += 1
                result = dividend_auto_record_service.auto_record_for_event(
                    db, historical, name=name_for.get(row.symbol)
                )
                if result.cash_inserted:
                    cash_inserted += 1
                if result.stock_inserted:
                    stock_inserted += 1
            db.commit()
    except Exception as exc:  # noqa: BLE001 — scheduler must not die
        logger.exception(
            "scheduler.dividend_auto_record.failed", extra={"error": str(exc)}
        )
        return {"status": "failed", "error": str(exc)}
    logger.info(
        "scheduler.dividend_auto_record.done",
        extra={
            "events_processed": events_processed,
            "cash_inserted": cash_inserted,
            "stock_inserted": stock_inserted,
        },
    )
    return {
        "status": "ok",
        "events_processed": events_processed,
        "cash_inserted": cash_inserted,
        "stock_inserted": stock_inserted,
    }


def run_symbol_map_refresh(session_factory: Callable[[], ContextManager]) -> dict:
    """Refresh symbol_map from twstock; swallow upstream errors so the cron keeps running."""
    try:
        with session_factory() as db:
            result = symbol_map_service.refresh_all_from_twstock(db)
    except Exception as exc:  # noqa: BLE001 — scheduler must not die
        logger.exception("scheduler.symbol_map_refresh.failed", extra={"error": str(exc)})
        return {"status": "failed", "error": str(exc)}
    logger.info("scheduler.symbol_map_refresh.done", extra={"count": result["refreshed_count"]})
    return {"status": "ok", **result}


def run_fx_rate_daily(session_factory: Callable[[], ContextManager]) -> dict:
    """Refresh daily FX snapshots; swallow failures so the cron keeps running."""
    try:
        with session_factory() as session:
            result = fx_rate_service.fetch_and_store(session)
    except Exception as exc:  # noqa: BLE001 — scheduler must not die
        logger.exception("scheduler.fx_rate_daily.failed", extra={"error": str(exc)})
        return {"status": "failed", "error": str(exc)}
    logger.info(
        "scheduler.fx_rate_daily.done",
        extra={"success": result.success, "upserted_count": result.upserted_count},
    )
    return {
        "status": "ok" if result.success else "failed",
        "success": result.success,
        "upserted_count": result.upserted_count,
        "error": result.error,
    }


def run_fx_rate_refresh(session_factory: Callable[[], ContextManager]) -> dict:
    """Refresh yfinance USD/GBP → TWD snapshots; never crash scheduler."""
    logger.info("fx_rate_refresh.started")
    try:
        with session_factory() as db:
            result = quote_fx_rate_service.refresh_today(db)
    except Exception as exc:  # noqa: BLE001 — scheduler must not die
        logger.exception("fx_rate_refresh.failed", extra={"error": str(exc)})
        return {"status": "failed", "error": str(exc)}
    summary = {
        "status": "ok",
        "ok_count": result.ok_count,
        "skipped_count": result.skipped_count,
        "errors": result.errors,
    }
    logger.info("fx_rate_refresh.finished", extra=summary)
    return summary


def _open_foreign_positions(db) -> list[tuple[str, str]]:
    active_holdings = portfolio_service._aggregate_active_holdings(
        portfolio_service._load_adjusted_transactions(db),
        None,
    )
    return [
        (symbol, market)
        for (symbol, market), info in sorted(
            active_holdings.items(),
            key=lambda item: (item[0][1], item[0][0]),
        )
        if market != "TW" and Decimal(info["total_quantity"]) > 0
    ]


def run_foreign_price_refresh(session_factory: Callable[[], ContextManager]) -> dict:
    """Refresh yfinance OHLC rows for open non-TW positions."""
    logger.info("foreign_price_refresh.started")
    try:
        with session_factory() as db:
            items = _open_foreign_positions(db)
            if not items:
                summary = {
                    "status": "ok",
                    "requested": 0,
                    "ok_count": 0,
                    "skipped_count": 0,
                    "errors": [],
                }
                logger.info("foreign_price_refresh.finished", extra=summary)
                return summary
            result = quote_dispatcher.refresh_daily_ohlc(db, items)
    except Exception as exc:  # noqa: BLE001 — scheduler must not die
        logger.exception("foreign_price_refresh.failed", extra={"error": str(exc)})
        return {"status": "failed", "error": str(exc)}
    summary = {
        "status": "ok",
        "requested": len(items),
        "ok_count": result.ok_count,
        "skipped_count": result.skipped_count,
        "errors": result.errors,
    }
    logger.info("foreign_price_refresh.finished", extra=summary)
    return summary


def run_foreign_dividend_refresh(session_factory: Callable[[], ContextManager]) -> dict:
    """Refresh yfinance dividend rows for open foreign positions."""
    logger.info("foreign_dividend_refresh.started")
    try:
        with session_factory() as db:
            result = foreign_dividend_service.refresh_today(db)
    except Exception as exc:  # noqa: BLE001 — scheduler must not die
        logger.exception("foreign_dividends.failed", extra={"error": str(exc)})
        return {"status": "failed", "error": str(exc)}
    summary = {"status": "ok", **result}
    logger.info("foreign_dividend_refresh.finished", extra=summary)
    return summary


def _is_broker_sync_enabled() -> bool:
    raw = (os.getenv("BROKER_SYNC_ENABLED") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def run_broker_sync(session_factory: Callable[[], ContextManager]) -> dict:
    """Sync all automatic active broker connections into staging tables."""
    logger.info("broker_sync.started")
    try:
        from .broker_sync import notices
        from .broker_sync.plaid_source import PlaidSource
        from .broker_sync.settings import build_cipher, build_client
        from .broker_sync.sync import sync_all

        cipher = build_cipher()
        source = PlaidSource(build_client())
        with session_factory() as db:
            result = sync_all(db, source, cipher, today=_today_tw())
            # The alert rules read these lines; the values are in the text because `extra` is not printed.
            failures = notices.failure_lines(db, result.results)
            whole = notices.whole_count(result.results)
            waiting = notices.waiting_lines(db, result.results, environment=source.env)
    except Exception as exc:  # noqa: BLE001 — scheduler must not die
        err_name = type(exc).__name__
        logger.error("broker_sync.failed error=%s", err_name, extra={"error": err_name})
        return {"status": "failed", "error": err_name}
    for line in failures:
        logger.warning(line)
    for line in waiting:
        logger.info(line)
    summary = {
        "status": "ok",
        "total": result.total,
        "ok_count": result.ok_count,
        "not_ready_count": result.not_ready_count,
        "already_running_count": result.already_running_count,
        "error_count": result.error_count,
        "login_rechecked": len(result.login_rechecks),
        "login_restored": sum(1 for _id, outcome in result.login_rechecks if outcome == "restored"),
        "consent_reminders": result.reminders_sent,
    }
    logger.info(
        "broker_sync.finished total=%s ok=%s failed=%s waiting_lines=%s",
        result.total, whole, len(failures), len(waiting), extra=summary,
    )
    return summary


def build_scheduler(session_factory: Callable[[], ContextManager]) -> BackgroundScheduler:
    """Construct a configured ``BackgroundScheduler``; caller starts it."""
    scheduler = BackgroundScheduler(timezone=TW_TIMEZONE)
    scheduler.add_job(
        run_tw_daily_prices,
        CronTrigger(hour=17, minute=0, day_of_week="mon-fri", timezone=TW_TIMEZONE),
        id="tw_daily_prices",
        kwargs={"session_factory": session_factory},
        replace_existing=True,
    )
    scheduler.add_job(
        run_quote_refresh,
        CronTrigger(minute="*/15", hour="9-13", day_of_week="mon-fri", timezone=TW_TIMEZONE),
        id="quote_refresh",
        kwargs={"session_factory": session_factory},
        replace_existing=True,
    )
    scheduler.add_job(
        run_portfolio_snapshot,
        CronTrigger(hour=15, minute=30, timezone=TW_TIMEZONE),
        id="portfolio_snapshot",
        kwargs={"session_factory": session_factory},
        replace_existing=True,
    )
    scheduler.add_job(
        run_symbol_map_refresh,
        CronTrigger(day_of_week="mon", hour=6, minute=0, timezone=TW_TIMEZONE),
        id="symbol_map_refresh",
        kwargs={"session_factory": session_factory},
        replace_existing=True,
    )
    scheduler.add_job(
        run_dividend_auto_record,
        CronTrigger(hour=18, minute=0, day_of_week="mon-fri", timezone=TW_TIMEZONE),
        id="dividend_auto_record",
        kwargs={"session_factory": session_factory},
        replace_existing=True,
    )
    scheduler.add_job(
        run_fx_rate_daily,
        CronTrigger(hour=2, minute=0, timezone=TW_TIMEZONE),
        id="fx_rate_daily",
        kwargs={"session_factory": session_factory},
        replace_existing=True,
    )
    if is_enabled():
        scheduler.add_job(
            run_fx_rate_refresh,
            CronTrigger(hour=17, minute=0, timezone=TW_TIMEZONE),
            id="fx_rate_refresh",
            kwargs={"session_factory": session_factory},
            replace_existing=True,
        )
        scheduler.add_job(
            run_foreign_price_refresh,
            CronTrigger(hour=17, minute=30, timezone=TW_TIMEZONE),
            id="foreign_price_refresh",
            kwargs={"session_factory": session_factory},
            replace_existing=True,
        )
        scheduler.add_job(
            run_foreign_price_refresh,
            CronTrigger(hour=6, minute=30, day_of_week="tue-sat", timezone=TW_TIMEZONE),
            id="foreign_price_refresh_morning",
            kwargs={"session_factory": session_factory},
            replace_existing=True,
        )
        scheduler.add_job(
            run_foreign_dividend_refresh,
            CronTrigger(hour=17, minute=45, timezone=TW_TIMEZONE),
            id="foreign_dividend_refresh",
            kwargs={"session_factory": session_factory},
            replace_existing=True,
        )
        if _is_broker_sync_enabled():
            scheduler.add_job(
                run_broker_sync,
                CronTrigger(hour=18, minute=30, timezone=TW_TIMEZONE),
                id="broker_sync",
                kwargs={"session_factory": session_factory},
                replace_existing=True,
            )
    return scheduler


def is_enabled() -> bool:
    return os.getenv("SCHEDULER_ENABLED", "true").lower() not in {"false", "0", "no"}
