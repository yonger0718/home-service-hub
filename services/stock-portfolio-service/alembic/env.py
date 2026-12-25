from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.database import SQLALCHEMY_DATABASE_URL
from app.database import Base

# Import all models so Base.metadata knows about them
import app.models.broker_sync  # noqa: F401
import app.models.cathay_statement  # noqa: F401
import app.models.corporate_action  # noqa: F401
import app.models.import_batch  # noqa: F401
import app.models.portfolio  # noqa: F401
import app.models.portfolio_snapshot  # noqa: F401
import app.models.price_history  # noqa: F401
import app.models.sinopac_futures_statement  # noqa: F401
import app.models.symbol_map  # noqa: F401

config = context.config
config.set_main_option("sqlalchemy.url", SQLALCHEMY_DATABASE_URL)

if config.config_file_name is not None:
    # keep loggers that already exist: an in-process upgrade (the migration tests) must not silence the app.* loggers
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
