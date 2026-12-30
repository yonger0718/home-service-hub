import logging

from shared_lib import create_app
from starlette.middleware import Middleware

from .auth import ApiTokenMiddleware, api_auth_status, docs_paths, validate_auth_config
from .database import engine, get_db
from .logging_setup import configure_logging
from .routers import (
    accounts, balance_adjustments, calendar, card_feed, debt_events, einvoices, entries, imports, reconciliation, reports, reward_accruals, reward_rules,
    schedules, settings, splits, statements, transfers,
)
from .services import auto_pay_job, reward_post_job, schedule_job

configure_logging()  # #190: app.* loggers (job run summaries) to stderr → journal, level from ACCOUNTING_LOG_LEVEL

app = create_app(
    title="Home Service Hub - Accounting API",
    description="記帳與財務管理微服務。",
    version="2.0.0",
    routers=[
        accounts.router, entries.router, imports.router, settings.router, settings.write_router,
        transfers.router, splits.router, balance_adjustments.router, schedules.router,
        statements.router, reconciliation.router, calendar.router, reports.router, reward_rules.router,
        reward_accruals.router, einvoices.router, debt_events.router, card_feed.router,
    ],
    get_db=get_db,
    engine=engine,
    otel_service_name_env="OTEL_SERVICE_NAME_ACCOUNTING",
    otel_strict=True,
)

# Innermost user middleware (appended, not add_middleware's insert-at-0): CORS stays outside it, so preflights are
# answered by CORS and a 401 still carries CORS headers. api_auth_status() also fails startup on a malformed list;
# it goes to uvicorn's logger because that one is configured (INFO) before uvicorn imports this module.
validate_auth_config()  # raises ValueError and stops the process on an unsafe configuration
app.user_middleware.append(Middleware(ApiTokenMiddleware, docs_paths=docs_paths(app)))
logging.getLogger("uvicorn.error").info(api_auth_status())


@app.on_event("startup")
def _start_schedule_job() -> None:
    schedule_job.start(engine)


@app.on_event("shutdown")
def _stop_schedule_job() -> None:
    schedule_job.stop()


@app.on_event("startup")
def _start_auto_pay_job() -> None:
    auto_pay_job.start(engine)


@app.on_event("shutdown")
def _stop_auto_pay_job() -> None:
    auto_pay_job.stop()


@app.on_event("startup")
def _start_reward_post_job() -> None:
    reward_post_job.start(engine)


@app.on_event("shutdown")
def _stop_reward_post_job() -> None:
    reward_post_job.stop()
