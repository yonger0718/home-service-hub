"""Mark ledger rows the service writes to close a rounding residue (transactions.adjustment_kind)."""

from alembic import op
import sqlalchemy as sa

revision = "i4adjkind"
down_revision = "h3brokersync"
branch_labels = None
depends_on = None


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    with op.batch_alter_table("transactions") as batch:
        batch.add_column(sa.Column("adjustment_kind", sa.String(length=24), nullable=True))
        batch.create_check_constraint(
            "ck_transactions_adjustment_kind",
            "adjustment_kind IS NULL OR adjustment_kind = 'rounding_residue'",
        )


def downgrade():
    conn = op.get_bind()
    _bound_lock_wait(conn)
    if conn.dialect.name == "postgresql":
        # Before the check, in this same transaction: a row marked between the check and the
        # ALTER would lose its mark without a word.
        conn.execute(sa.text("LOCK TABLE transactions IN ACCESS EXCLUSIVE MODE"))

    count = conn.execute(
        sa.text("SELECT count(*) FROM transactions WHERE adjustment_kind IS NOT NULL")
    ).scalar_one()
    if count:
        raise RuntimeError(
            f"cannot downgrade i4adjkind: transactions holds {count} adjustment row(s); "
            "without the mark they would read as ordinary zero-price trades"
        )
    with op.batch_alter_table("transactions") as batch:
        batch.drop_constraint("ck_transactions_adjustment_kind", type_="check")
        batch.drop_column("adjustment_kind")
