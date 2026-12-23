"""Record each confirmed write of staged rows to the ledger, so that it can be undone as a whole."""

from alembic import op
import sqlalchemy as sa

revision = "l7postbatch"
down_revision = "k6sectype"
branch_labels = None
depends_on = None


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    op.create_table(
        "broker_posting_batch",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("broker_connection.id"), nullable=False),
        sa.Column("transactions_run_id", sa.Integer(), sa.ForeignKey("broker_sync_run.id"), nullable=False),
        sa.Column("holdings_run_id", sa.Integer(), sa.ForeignKey("broker_sync_run.id"), nullable=False),
        sa.Column("confirmation", sa.String(length=64), nullable=False),
        sa.Column("rows_posted", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Nullable and without a default: no row is rewritten.
    op.add_column("broker_source_transaction", sa.Column("posting_batch_id", sa.Integer(), nullable=True))
    op.add_column("broker_source_transaction", sa.Column("posted_digest", sa.String(length=64), nullable=True))


def downgrade():
    """Refused once a batch exists: without the table no batch could be undone, and nothing would say which
    ledger rows the source wrote."""
    conn = op.get_bind()
    _bound_lock_wait(conn)
    if conn.dialect.name == "postgresql":
        # Before the count, in this same transaction: a batch added in between would be dropped unseen.
        conn.execute(sa.text("LOCK TABLE broker_posting_batch IN ACCESS EXCLUSIVE MODE"))

    count = conn.execute(sa.text("SELECT count(*) FROM broker_posting_batch")).scalar_one()
    if count:
        raise RuntimeError(
            f"cannot downgrade l7postbatch: broker_posting_batch holds {count} batch(es); "
            "the record of what was posted would be lost"
        )
    op.drop_column("broker_source_transaction", "posted_digest")
    op.drop_column("broker_source_transaction", "posting_batch_id")
    op.drop_table("broker_posting_batch")
