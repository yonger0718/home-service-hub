"""Keep a posted broker file with its preview, and the ledger rows its confirmation wrote."""

from alembic import op
import sqlalchemy as sa

revision = "n9importbatch"
down_revision = "m8declhold"
branch_labels = None
depends_on = None

BATCH = "broker_import_batch"
ITEM = "broker_import_batch_item"
_OPEN = "state IN ('waiting', 'confirmed')"


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    op.create_table(
        BATCH,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("broker", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=True),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("file_size", sa.Integer(), nullable=False),
        sa.Column("file_bytes", sa.LargeBinary(), nullable=True),
        sa.Column("held_from", sa.Date(), nullable=False),
        sa.Column("coverage_start", sa.Date(), nullable=True),
        sa.Column("coverage_end", sa.Date(), nullable=True),
        sa.Column("rows_new", sa.Integer(), nullable=False),
        sa.Column("rows_duplicate", sa.Integer(), nullable=False),
        sa.Column("rows_held", sa.Integer(), nullable=False),
        sa.Column("rows_flagged", sa.Integer(), nullable=False),
        sa.Column("rows_error", sa.Integer(), nullable=False),
        sa.Column("preview_rows", sa.JSON(), nullable=False),
        sa.Column("preview_digest", sa.String(length=64), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("previewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('waiting', 'confirmed', 'rejected', 'undone')", name="ck_broker_import_batch_state"
        ),
        sa.CheckConstraint(
            "state <> 'waiting' OR file_bytes IS NOT NULL", name="ck_broker_import_batch_waiting_file"
        ),
    )
    op.create_index(
        "uq_broker_import_batch_open_file", BATCH, ["broker", "file_sha256"], unique=True,
        postgresql_where=sa.text(_OPEN), sqlite_where=sa.text(_OPEN),
    )
    op.create_index("ix_broker_import_batch_state", BATCH, ["state"])
    op.create_table(
        ITEM,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey(f"{BATCH}.id"), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("ledger_transaction_id", sa.Integer(), nullable=True),
        sa.Column("ledger_cash_flow_id", sa.Integer(), nullable=True),
        sa.Column("row_digest", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "(ledger_transaction_id IS NULL) <> (ledger_cash_flow_id IS NULL)",
            name="ck_broker_import_batch_item_one_target",
        ),
        sa.UniqueConstraint("batch_id", "row_number", name="uq_broker_import_batch_item_row"),
    )


def downgrade():
    """Refused once a batch is recorded: it is the only place that says which ledger rows a file wrote."""
    conn = op.get_bind()
    _bound_lock_wait(conn)
    if conn.dialect.name == "postgresql":
        # Before the count, in this same transaction: a row added in between would be dropped unseen.
        conn.execute(sa.text(f"LOCK TABLE {BATCH}, {ITEM} IN ACCESS EXCLUSIVE MODE"))

    count = conn.execute(sa.text(f"SELECT count(*) FROM {BATCH}")).scalar_one()
    if count:
        raise RuntimeError(
            f"cannot downgrade n9importbatch: {BATCH} holds {count} row(s); the record of the imports would be lost"
        )
    op.drop_table(ITEM)
    op.drop_table(BATCH)
