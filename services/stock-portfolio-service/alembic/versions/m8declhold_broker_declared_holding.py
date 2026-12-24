"""Record the owner's statement of a holding at a broker without a connection, with the adjustment written on it."""

from alembic import op
import sqlalchemy as sa

revision = "m8declhold"
down_revision = "l7postbatch"
branch_labels = None
depends_on = None

TABLE = "broker_declared_holding"


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("broker", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("market", sa.String(length=8), nullable=False),
        sa.Column("declared_quantity", sa.Numeric(24, 8), nullable=False),
        sa.Column("confirmed_on", sa.Date(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("confirmed_by", sa.String(length=64), nullable=False),
        sa.Column("ledger_quantity", sa.Numeric(24, 8), nullable=False),
        sa.Column("ledger_digest", sa.String(length=64), nullable=False),
        sa.Column("confirmation", sa.String(length=64), nullable=False),
        sa.Column("adjustment_transaction_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("length(trim(reason)) > 0", name="ck_broker_declared_holding_reason"),
        sa.CheckConstraint("length(trim(confirmed_by)) > 0", name="ck_broker_declared_holding_confirmed_by"),
    )


def downgrade():
    """Refused once a statement is recorded: it is the only place that says why its adjustment row exists."""
    conn = op.get_bind()
    _bound_lock_wait(conn)
    if conn.dialect.name == "postgresql":
        # Before the count, in this same transaction: a row added in between would be dropped unseen.
        conn.execute(sa.text(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE"))

    count = conn.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one()
    if count:
        raise RuntimeError(
            f"cannot downgrade m8declhold: {TABLE} holds {count} row(s); the owner's statements would be lost"
        )
    op.drop_table(TABLE)
