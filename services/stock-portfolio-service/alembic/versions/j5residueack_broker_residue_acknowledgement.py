"""Record the owner's acknowledgement of a rounding residue that no single adjustment row can close."""

from alembic import op
import sqlalchemy as sa

revision = "j5residueack"
down_revision = "i4adjkind"
branch_labels = None
depends_on = None


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    op.create_table(
        "broker_residue_acknowledgement",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("broker_connection.id"), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("ledger_quantity", sa.Numeric(24, 8), nullable=False),
        sa.Column("ledger_digest", sa.String(length=64), nullable=False),
        sa.Column("holdings_run_id", sa.Integer(), sa.ForeignKey("broker_sync_run.id"), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("length(trim(reason)) > 0", name="ck_broker_residue_acknowledgement_reason"),
    )


def downgrade():
    conn = op.get_bind()
    _bound_lock_wait(conn)
    if conn.dialect.name == "postgresql":
        # Before the count, in this same transaction: a row added in between would be dropped unseen.
        conn.execute(sa.text("LOCK TABLE broker_residue_acknowledgement IN ACCESS EXCLUSIVE MODE"))

    count = conn.execute(sa.text("SELECT count(*) FROM broker_residue_acknowledgement")).scalar_one()
    if count:
        raise RuntimeError(
            f"cannot downgrade j5residueack: broker_residue_acknowledgement holds {count} row(s); "
            "the owner's decisions would be lost"
        )
    op.drop_table("broker_residue_acknowledgement")
