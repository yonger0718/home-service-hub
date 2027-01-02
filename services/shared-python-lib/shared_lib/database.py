from __future__ import annotations

import inspect
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Column, DateTime, create_engine
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.orm import declarative_base
from sqlalchemy.sql import func

Base = declarative_base()


class TimestampMixin:
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


def _default_env_path() -> str:
    frame = inspect.currentframe()
    caller = frame.f_back.f_back if frame and frame.f_back else None
    caller_file = caller.f_code.co_filename if caller else __file__
    return str((Path(caller_file).resolve().parent / "../../../.env").resolve())


def get_database_url(
    db_env_var: str,
    required_vars: list[str] | None = None,
    env_path: str | None = None,
) -> str:
    if required_vars is None:
        required_vars = ["POSTGRES_USER", "POSTGRES_PASSWORD"]

    load_dotenv(env_path or _default_env_path(), override=True)

    env_values = {name: os.getenv(name) for name in required_vars}
    missing_vars = [name for name, value in env_values.items() if not value]
    if missing_vars:
        raise ValueError(f"Missing required database environment variables: {', '.join(missing_vars)}")

    user = os.getenv("POSTGRES_USER")
    password = os.getenv("POSTGRES_PASSWORD")
    host = os.getenv("DB_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    db_name = os.getenv(db_env_var)
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


# Calendar days are Taipei days (#653). Every PostgreSQL connection sets its own session time zone, so CURRENT_DATE,
# now()::date and timestamptz -> date casts never depend on how the server (or a future replacement server) is
# configured. This is the one place that opens engines: the API, the worker, Alembic and scripts all come here.
DB_SESSION_TIME_ZONE = "Asia/Taipei"
_TIME_ZONE_OPTION = f"-c TimeZone={DB_SESSION_TIME_ZONE}"


def session_connect_args(database_url: str | URL, connect_args: dict | None = None) -> dict:
    """Return `connect_args` with the Taipei session time zone added (PostgreSQL only; other dialects unchanged).

    `connect_args["options"]` replaces the URL's `?options=` at connect time, so the URL's options are carried over
    when `connect_args` has none. The Taipei option is always the last one: libpq applies `-c` settings in order, so
    an earlier `TimeZone` (from the URL or the caller) cannot win. Applying this twice changes nothing.
    """
    args = dict(connect_args or {})
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        return args
    options = args.get("options")
    if options is None:
        options = url.query.get("options", "")
        if isinstance(options, tuple):  # a repeated query parameter
            options = " ".join(options)
    options = options.strip()
    if not options.endswith(_TIME_ZONE_OPTION):
        options = f"{options} {_TIME_ZONE_OPTION}".strip()
    args["options"] = options
    return args


def create_taipei_engine(database_url: str | URL, **kwargs) -> Engine:
    """`create_engine` whose PostgreSQL sessions run in Asia/Taipei, whatever the server's TimeZone setting."""
    kwargs["connect_args"] = session_connect_args(database_url, kwargs.get("connect_args"))
    return create_engine(database_url, **kwargs)


def create_db_engine(database_url: str, pool_config: dict | None = None) -> Engine:
    engine_kwargs = {"pool_pre_ping": True}
    if pool_config:
        engine_kwargs.update(pool_config)
    return create_taipei_engine(database_url, **engine_kwargs)


def get_db(SessionLocal):
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
