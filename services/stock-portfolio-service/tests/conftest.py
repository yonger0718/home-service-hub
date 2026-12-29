import io
import json
import logging
import os

os.environ.setdefault("SCHEDULER_ENABLED", "false")

import pytest
import structlog
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app


def pytest_addoption(parser):
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="run tests marked live",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "live: tests that call live external services")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--live"):
        return
    skip_live = pytest.mark.skip(reason="need --live option to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture(autouse=True)
def _never_reach_the_configured_database(monkeypatch):
    """app.database loads the root .env with override=True at import, so the setdefault above loses to the file. The
    scheduler and the post-import chain open app.database.SessionLocal (the configured database, production on the
    host) instead of the test session; keep both off for every test. Tests that exercise either enable the flag
    themselves and fake the work."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("POST_IMPORT_RECALC_ENABLED", "false")


@pytest.fixture(autouse=True)
def _cash_legs_off_unless_a_test_opts_in(monkeypatch):
    """The same .env load turns on production's CASH_LEG_ENABLED=true, so on a host with a root .env every TWD write
    needed a Cathay TWD cash account the fixtures never create (#327: 69 failures that vanished without the file).
    Pin the code default (off); the cash-leg tests set it to true themselves."""
    monkeypatch.setenv("CASH_LEG_ENABLED", "false")


@pytest.fixture(autouse=True)
def _api_auth_off_unless_a_test_opts_in(monkeypatch):
    """The same .env load would carry PORTFOLIO_API_TOKENS onto every request of the suite (#117); keep auth off. The
    auth tests set the variables themselves."""
    for name in ("PORTFOLIO_API_TOKENS", "PORTFOLIO_TOKEN_SCOPES", "PORTFOLIO_DOCS_PUBLIC"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_fx_history_fetch_on_import(monkeypatch):
    """A broker import with missing FX rates fetches history from yfinance; keep every test off the network. Tests
    that exercise the backfill patch ``import_service._fetch_fx_history`` themselves."""
    from app.services import import_service
    from app.services.quotes.fx_rate_service import RefreshResult

    monkeypatch.setattr(
        import_service,
        "_fetch_fx_history",
        lambda db, period: RefreshResult(ok_count=0, skipped_count=0, errors=[]),
    )


@pytest.fixture(autouse=True)
def _no_close_history_fetch_after_post(monkeypatch):
    """A confirmed ``post`` asks yfinance for the closes its batch lacks; keep every test off the network. Tests
    that exercise the fill pass a source of their own."""
    from app.services.broker_sync import close_fill

    monkeypatch.setattr(close_fill, "_fetch_history", lambda items, period: ([], []))
    # The whole-ledger fill asks one symbol at a time; its stand-in answers "not known".
    monkeypatch.setattr(close_fill, "_fetch_symbol_history", lambda key, period: None)


@pytest.fixture(autouse=True)
def _fresh_post_import_results():
    """The post-import chain keeps its latest results in process (latest_status prefers the newest import); an import
    chain run by an earlier test must not answer a later test's status read (#211)."""
    from app.services import post_import_orchestrator as orch

    orch.reset_state_for_tests()
    yield
    orch.reset_state_for_tests()


@pytest.fixture()
def rendered_log_lines(monkeypatch):
    """What the service writes to its log, as it writes it: logging is configured as the app configures it
    (JSON), and the handler it installs writes to a buffer instead of stdout. Call the fixture for the lines so
    far, parsed, optionally those of one event.

    A field a line does not render is a field nobody reading the log sees, which a look at the log record
    (``caplog``) cannot tell: ``extra=`` of a stdlib logger call is not rendered at all.
    """
    from app import logging_config

    root = logging.getLogger()
    handlers_before, level_before = list(root.handlers), root.level
    structlog_before = structlog.get_config() if structlog.is_configured() else None
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    monkeypatch.setattr(logging_config, "_CONFIGURED", False)
    logging_config.configure_logging()
    (handler,) = [h for h in root.handlers if h not in handlers_before]
    buffer = io.StringIO()
    handler.setStream(buffer)

    def lines(event=None):
        parsed = [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]
        return [line for line in parsed if event is None or line.get("event") == event]

    yield lines

    root.handlers[:] = handlers_before
    root.setLevel(level_before)
    if structlog_before is None:
        structlog.reset_defaults()
    else:
        structlog.configure(**structlog_before)


@pytest.fixture()
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    # NOTE: Tests use create_all() instead of Alembic for speed.
    # Prod uses Alembic migrations only (see alembic/ directory).
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
    Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def client(db_session):
    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
