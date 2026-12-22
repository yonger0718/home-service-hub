"""Create broker sync connection and staging tables."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.sql import expression, func

revision = "h3brokersync"
down_revision = "g2qty8dp"
branch_labels = None
depends_on = None


def _bound_lock_wait(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    conn = op.get_bind()
    _bound_lock_wait(conn)

    op.create_table(
        "broker_connection",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("broker", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="plaid"),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("access_token_enc", sa.Text(), nullable=True),
        sa.Column("item_id_enc", sa.Text(), nullable=True),
        sa.Column("link_token_enc", sa.Text(), nullable=True),
        sa.Column("link_group", sa.Integer(), nullable=True),
        sa.Column("link_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("institution_id", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column(
            "automatic",
            sa.Boolean(),
            nullable=False,
            server_default=expression.false(),
        ),
        sa.Column("history_status", sa.String(length=16), nullable=False, server_default="partial"),
        sa.Column("history_ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("earliest_trade_date", sa.Date(), nullable=True),
        sa.Column("total_transactions", sa.Integer(), nullable=True),
        sa.Column("history_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("consent_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_reminder_days", sa.Integer(), nullable=True),
        sa.Column("consent_reminder_for", sa.DateTime(timezone=True), nullable=True),
        sa.Column("login_alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("link_unresolved", sa.Integer(), nullable=True),
        sa.Column("accounts_listed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("account_selection_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=func.now()),
        sa.CheckConstraint(
            "status IN ('pending', 'choice_pending', 'unverified', 'active', 'login_required', 'disabled')",
            name="ck_broker_connection_status",
        ),
        sa.CheckConstraint(
            "history_status IN ('partial', 'complete')",
            name="ck_broker_connection_history_status",
        ),
        sa.CheckConstraint(
            "purpose IN ('brokerage', 'credit_card')",
            name="ck_broker_connection_purpose",
        ),
        sa.CheckConstraint(
            "environment IN ('sandbox', 'production')",
            name="ck_broker_connection_environment",
        ),
        sa.CheckConstraint(
            "automatic = false OR environment = 'production'",
            name="ck_broker_connection_automatic_env",
        ),
    )

    op.create_index(
        "uq_broker_connection_automatic",
        "broker_connection",
        ["broker"],
        unique=True,
        postgresql_where=sa.text("automatic IS TRUE"),
        sqlite_where=sa.text("automatic = 1"),
    )

    if conn.dialect.name == "postgresql":
        conn.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION fn_broker_connection_environment_immutable()
                RETURNS trigger AS $$
                BEGIN
                    IF NEW.environment IS DISTINCT FROM OLD.environment THEN
                        RAISE EXCEPTION 'broker_connection.environment is immutable';
                    END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
                """
            )
        )
        conn.execute(
            sa.text(
                """
                CREATE TRIGGER trg_broker_connection_environment_immutable
                BEFORE UPDATE OF environment ON broker_connection
                FOR EACH ROW
                EXECUTE FUNCTION fn_broker_connection_environment_immutable()
                """
            )
        )
    elif conn.dialect.name == "sqlite":
        conn.execute(
            sa.text(
                """
                CREATE TRIGGER trg_broker_connection_environment_immutable
                BEFORE UPDATE OF environment ON broker_connection
                FOR EACH ROW
                WHEN OLD.environment <> NEW.environment
                BEGIN
                    SELECT RAISE(ABORT, 'broker_connection.environment is immutable');
                END
                """
            )
        )

    op.create_table(
        "broker_connection_account",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("broker_connection.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_account_id", sa.String(length=128), nullable=False),
        sa.Column("mask", sa.String(length=16), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("type", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("subtype", sa.String(length=64), nullable=True),
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=expression.false(),
        ),
        sa.Column("unshared_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=func.now()),
        sa.UniqueConstraint(
            "connection_id",
            "source_account_id",
            name="uq_broker_connection_account_source_id",
        ),
    )

    op.create_table(
        "broker_sync_run",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("broker_connection.id"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("window_start", sa.Date(), nullable=True),
        sa.Column("window_end", sa.Date(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", sa.String(length=16), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("rows_seen", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_new", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_changed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_error", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("requested_accounts", sa.Text(), nullable=True),
        sa.Column("gap_start", sa.Date(), nullable=True),
        sa.Column("gap_end", sa.Date(), nullable=True),
        sa.Column("earliest_date_seen", sa.Date(), nullable=True),
        sa.Column(
            "complete_fetch",
            sa.Boolean(),
            nullable=False,
            server_default=expression.false(),
        ),
        sa.CheckConstraint(
            "kind IN ('transactions', 'holdings')",
            name="ck_broker_sync_run_kind",
        ),
        sa.CheckConstraint(
            "result IS NULL OR result IN ('ok', 'not_ready', 'error')",
            name="ck_broker_sync_run_result",
        ),
    )

    op.create_table(
        "broker_sync_raw",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "run_id",
            sa.Integer(),
            sa.ForeignKey("broker_sync_run.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("endpoint", sa.String(length=64), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
        sa.UniqueConstraint("run_id", "seq", name="uq_broker_sync_raw_run_seq"),
    )

    op.create_table(
        "broker_source_transaction",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("broker_connection.id"),
            nullable=False,
        ),
        sa.Column("source_transaction_id", sa.String(length=128), nullable=False),
        sa.Column("source_account_id", sa.String(length=128), nullable=False),
        sa.Column("source_type", sa.String(length=64), nullable=False),
        sa.Column("source_subtype", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=True),
        sa.Column("security_name", sa.Text(), nullable=True),
        sa.Column("quantity", sa.Numeric(38, 18), nullable=True),
        sa.Column("price", sa.Numeric(38, 18), nullable=True),
        sa.Column("amount", sa.Numeric(38, 18), nullable=True),
        sa.Column("fees", sa.Numeric(38, 18), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("posting_date", sa.Date(), nullable=True),
        sa.Column("transaction_datetime", sa.String(length=40), nullable=True),
        sa.Column("trade_date", sa.Date(), nullable=True),
        sa.Column("trade_date_source", sa.String(length=24), nullable=True),
        sa.Column(
            "first_seen_run_id",
            sa.Integer(),
            sa.ForeignKey("broker_sync_run.id"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_run_id",
            sa.Integer(),
            sa.ForeignKey("broker_sync_run.id"),
            nullable=False,
        ),
        sa.Column("state", sa.String(length=24), nullable=False, server_default="staged"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("raw_json", sa.Text(), nullable=True),
        sa.Column("ledger_transaction_id", sa.Integer(), nullable=True),
        sa.Column("ledger_cash_flow_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=func.now()),
        sa.UniqueConstraint(
            "connection_id",
            "source_transaction_id",
            name="uq_broker_source_tx_conn_src_id",
        ),
        sa.CheckConstraint(
            "state IN ('staged', 'matched_existing', 'posted', 'ignored', 'review', 'error')",
            name="ck_broker_source_transaction_state",
        ),
        sa.CheckConstraint(
            "state = 'error' OR (amount IS NOT NULL AND currency IS NOT NULL AND posting_date IS NOT NULL)",
            name="ck_broker_source_transaction_complete",
        ),
    )

    op.create_table(
        "broker_source_holding",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "run_id",
            sa.Integer(),
            sa.ForeignKey("broker_sync_run.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("broker_connection.id"),
            nullable=False,
        ),
        sa.Column("source_account_id", sa.String(length=128), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=True),
        sa.Column("security_name", sa.Text(), nullable=True),
        sa.Column("quantity", sa.Numeric(38, 18), nullable=True),
        sa.Column("cost_basis", sa.Numeric(38, 18), nullable=True),
        sa.Column("institution_price", sa.Numeric(38, 18), nullable=True),
        sa.Column("institution_value", sa.Numeric(38, 18), nullable=True),
        sa.Column("institution_price_as_of", sa.Date(), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="staged"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("raw_json", sa.Text(), nullable=True),
        sa.CheckConstraint("state IN ('staged', 'error')", name="ck_broker_source_holding_state"),
        sa.CheckConstraint(
            "state = 'error' OR (quantity IS NOT NULL AND currency IS NOT NULL)",
            name="ck_broker_source_holding_complete",
        ),
    )


def downgrade():
    conn = op.get_bind()
    _bound_lock_wait(conn)
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("LOCK TABLE broker_connection IN ACCESS EXCLUSIVE MODE"))

    count = conn.execute(sa.text("SELECT count(*) FROM broker_connection")).scalar_one()
    if count:
        raise RuntimeError(
            f"cannot downgrade h3brokersync: broker_connection holds {count} row(s); "
            "the stored tokens would be lost"
        )

    if conn.dialect.name == "postgresql":
        conn.execute(
            sa.text(
                "DROP TRIGGER IF EXISTS trg_broker_connection_environment_immutable "
                "ON broker_connection"
            )
        )
        conn.execute(
            sa.text("DROP FUNCTION IF EXISTS fn_broker_connection_environment_immutable()")
        )
    elif conn.dialect.name == "sqlite":
        conn.execute(
            sa.text("DROP TRIGGER IF EXISTS trg_broker_connection_environment_immutable")
        )

    op.drop_table("broker_source_holding")
    op.drop_table("broker_source_transaction")
    op.drop_table("broker_sync_raw")
    op.drop_table("broker_sync_run")
    op.drop_table("broker_connection_account")
    op.drop_index("uq_broker_connection_automatic", table_name="broker_connection")
    op.drop_table("broker_connection")
