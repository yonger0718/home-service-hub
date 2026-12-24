"""card_feed_tables: connection and staging tables of the card transaction feed

Additive only: `feed_connection`, `feed_connection_account`, `feed_sync_run`, `feed_sync_raw`, `feed_transaction`
(design docs/superpowers/specs/2026-12-22-plaid-card-feed-design.md, delivery step 1). No ledger table changes and
nothing here is read by the ledger. `feed_connection.environment` cannot be changed once written (trigger).

The downgrade is refused once a connection exists: its row holds the only copy of the provider token, and the
provider gives history only once per login.

Revision ID: e6a2c9d4f1b8
Revises: c8e3f1a7b4d2
Create Date: 2026-12-24 07:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "e6a2c9d4f1b8"
down_revision: Union[str, Sequence[str], None] = "c8e3f1a7b4d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ENV_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION fn_feed_connection_environment_immutable()
RETURNS trigger AS $$
BEGIN
    IF NEW.environment IS DISTINCT FROM OLD.environment THEN
        RAISE EXCEPTION 'feed_connection.environment is immutable';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""
_ENV_IMMUTABLE_TRIGGER = """
CREATE TRIGGER trg_feed_connection_environment_immutable
BEFORE UPDATE OF environment ON feed_connection
FOR EACH ROW
EXECUTE FUNCTION fn_feed_connection_environment_immutable()
"""


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    ]


def upgrade() -> None:
    op.create_table(
        "feed_connection",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("purpose", sa.String(16), nullable=False, server_default=sa.text("'credit_card'")),
        sa.Column("label", sa.String(32), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default=sa.text("'plaid'")),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("access_token_enc", sa.Text(), nullable=True),
        sa.Column("item_id_enc", sa.Text(), nullable=True),
        sa.Column("link_token_enc", sa.Text(), nullable=True),
        sa.Column("link_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("link_group", sa.Integer(), nullable=True),
        sa.Column("link_unresolved", sa.Integer(), nullable=True),
        sa.Column("institution_id", sa.String(32), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("automatic", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("sync_cursor", sa.Text(), nullable=True),
        sa.Column("update_status", sa.String(40), nullable=True),
        sa.Column("history_status", sa.String(16), nullable=False, server_default=sa.text("'partial'")),
        sa.Column("history_ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("history_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(64), nullable=True),
        sa.Column("consent_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_reminder_days", sa.Integer(), nullable=True),
        sa.Column("consent_reminder_for", sa.DateTime(timezone=True), nullable=True),
        sa.Column("login_alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accounts_listed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("account_selection_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("purpose IN ('credit_card')", name="ck_feed_connection_purpose"),
        sa.CheckConstraint("environment IN ('sandbox', 'production')", name="ck_feed_connection_environment"),
        sa.CheckConstraint(
            "status IN ('pending', 'choice_pending', 'unverified', 'active', 'login_required', 'disabled')",
            name="ck_feed_connection_status",
        ),
        sa.CheckConstraint("history_status IN ('partial', 'complete')", name="ck_feed_connection_history_status"),
        sa.CheckConstraint("automatic = false OR environment = 'production'", name="ck_feed_connection_automatic_env"),
    )
    op.execute(_ENV_IMMUTABLE_FUNCTION)
    op.execute(_ENV_IMMUTABLE_TRIGGER)

    op.create_table(
        "feed_connection_account",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("feed_connection.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("source_account_id", sa.String(128), nullable=False),
        sa.Column("mask", sa.String(16), nullable=True),
        sa.Column("name", sa.String(255), nullable=False, server_default=sa.text("''")),
        sa.Column("type", sa.String(64), nullable=False, server_default=sa.text("''")),
        sa.Column("subtype", sa.String(64), nullable=True),
        sa.Column("ledger_account_id", sa.Integer(), sa.ForeignKey("account.id"), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("unshared_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("connection_id", "source_account_id", name="uq_feed_connection_account_source_id"),
        sa.CheckConstraint("enabled = false OR ledger_account_id IS NOT NULL",
                           name="ck_feed_connection_account_mapped"),
        sa.CheckConstraint("enabled = false OR unshared_at IS NULL", name="ck_feed_connection_account_shared"),
    )
    op.create_index(
        "uq_feed_connection_account_ledger_enabled", "feed_connection_account", ["ledger_account_id"], unique=True,
        postgresql_where=sa.text("enabled IS TRUE"),
    )

    op.create_table(
        "feed_sync_run",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("feed_connection.id"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("start_cursor", sa.Text(), nullable=True),
        sa.Column("end_cursor", sa.Text(), nullable=True),
        sa.Column("pages", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("restarts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rows_added", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rows_modified", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rows_removed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rows_skipped", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rows_unreadable", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("update_status", sa.String(40), nullable=True),
        sa.Column("result", sa.String(16), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("requested_accounts", sa.Text(), nullable=True),
        sa.CheckConstraint("result IS NULL OR result IN ('ok', 'not_ready', 'error')", name="ck_feed_sync_run_result"),
    )
    op.create_index("ix_feed_sync_run_connection", "feed_sync_run", ["connection_id", "id"])

    op.create_table(
        "feed_sync_raw",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("feed_sync_run.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("endpoint", sa.String(64), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("run_id", "seq", name="uq_feed_sync_raw_run_seq"),
    )

    op.create_table(
        "feed_transaction",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("feed_connection.id"), nullable=False),
        sa.Column("provider_transaction_id", sa.String(128), nullable=False),
        sa.Column("provider_account_id", sa.String(128), nullable=False),
        sa.Column("pending", sa.Boolean(), nullable=False),
        sa.Column("provider_pending", sa.Boolean(), nullable=False),
        sa.Column("pending_transaction_id", sa.String(128), nullable=True),
        sa.Column("authorized_date", sa.Date(), nullable=True),
        sa.Column("provider_date", sa.Date(), nullable=True),
        sa.Column("posted_date", sa.Date(), nullable=True),
        sa.Column("amount", sa.Numeric(20, 4), nullable=True),
        sa.Column("currency", sa.String(8), nullable=True),
        sa.Column("merchant", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("provider_category", sa.String(96), nullable=True),
        sa.Column("provider_category_detail", sa.String(128), nullable=True),
        sa.Column("first_seen_run_id", sa.Integer(), sa.ForeignKey("feed_sync_run.id"), nullable=False),
        sa.Column("last_seen_run_id", sa.Integer(), sa.ForeignKey("feed_sync_run.id"), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by", sa.Integer(), sa.ForeignKey("feed_transaction.id"), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("ledger_entry_id", sa.Integer(), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("connection_id", "provider_transaction_id", name="uq_feed_transaction_provider_id"),
        sa.CheckConstraint(
            "state IN ('pending', 'staged', 'matched', 'created', 'review', 'ignored', 'out_of_scope')",
            name="ck_feed_transaction_state",
        ),
        sa.CheckConstraint("pending = false OR ledger_entry_id IS NULL", name="ck_feed_transaction_pending_unlinked"),
        sa.CheckConstraint("pending = (state = 'pending')", name="ck_feed_transaction_pending_state"),
        sa.CheckConstraint(
            "pending = false OR provider_pending = true", name="ck_feed_transaction_provider_pending"
        ),
        sa.CheckConstraint(
            "superseded_by IS NULL OR provider_pending = true", name="ck_feed_transaction_superseded_pending"
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'review') "
            "OR (amount IS NOT NULL AND currency IS NOT NULL AND provider_date IS NOT NULL)",
            name="ck_feed_transaction_complete",
        ),
    )
    op.create_index("ix_feed_transaction_account_date", "feed_transaction", ["provider_account_id", "provider_date"])
    op.create_index("ix_feed_transaction_pending_link", "feed_transaction", ["connection_id", "pending_transaction_id"])
    op.create_index("ix_feed_transaction_ledger_entry", "feed_transaction", ["ledger_entry_id"])


def downgrade() -> None:
    conn = op.get_bind()
    # Before the count, in this same transaction: a connection added in between would be dropped unseen.
    op.execute("LOCK TABLE feed_connection IN ACCESS EXCLUSIVE MODE")
    count = conn.execute(sa.text("SELECT count(*) FROM feed_connection")).scalar_one()
    if count:
        raise RuntimeError(
            f"cannot downgrade e6a2c9d4f1b8: feed_connection holds {count} row(s); "
            "the stored provider tokens and the staged rows would be lost"
        )
    op.drop_table("feed_transaction")
    op.drop_table("feed_sync_raw")
    op.drop_table("feed_sync_run")
    op.drop_table("feed_connection_account")
    op.drop_table("feed_connection")
    op.execute("DROP FUNCTION IF EXISTS fn_feed_connection_environment_immutable()")
