"""No production code opens a database engine except through shared_lib (#653).

shared_lib.database.create_taipei_engine / create_db_engine set the Taipei session time zone on every PostgreSQL
connection. A bare `create_engine(...)` or `engine_from_config(...)` would open sessions in the server's time zone.
"""
import re
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parents[2]
PRODUCTION_DIRS = ("app", "alembic", "worker", "notify", "scripts")
# A call, an import (which would allow an alias), or a raw DBAPI connection.
BARE_ENGINE = re.compile(
    r"\b(create_engine|engine_from_config|create_async_engine)\b"
    r"|\b(psycopg2?|asyncpg|pg8000)\.connect\s*\("
    r"|^\s*from\s+(psycopg2?|asyncpg|pg8000)(\.\w+)*\s+import\s+.*\bconnect\b"
)


def test_every_engine_goes_through_the_taipei_session_helper():
    offenders = []
    for name in PRODUCTION_DIRS:
        for path in sorted((SERVICE_DIR / name).rglob("*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if BARE_ENGINE.search(line):
                    offenders.append(f"{path.relative_to(SERVICE_DIR)}:{number}")
    assert offenders == []


def test_the_scan_sees_the_engine_sites():
    # Guards the guard: the helper's call sites are inside the scanned directories.
    text = "\n".join(p.read_text(encoding="utf-8") for n in PRODUCTION_DIRS for p in (SERVICE_DIR / n).rglob("*.py"))
    assert text.count("create_db_engine(") >= 1 and text.count("create_taipei_engine(") >= 2
