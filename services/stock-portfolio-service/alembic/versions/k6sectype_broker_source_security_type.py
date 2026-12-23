"""Keep the source's security type next to each staged transaction and holding.

Cash is told from a position by that type together with the ticker. Rows stored before this migration keep NULL
until the next sync fills it; NULL means "not known" and nothing is concluded from it.
"""

from alembic import op
import sqlalchemy as sa

revision = "k6sectype"
down_revision = "j5residueack"
branch_labels = None
depends_on = None

TABLES = ("broker_source_transaction", "broker_source_holding")


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    for table in TABLES:
        # Nullable and without a default: no row is rewritten.
        op.add_column(table, sa.Column("security_type", sa.String(length=32), nullable=True))


def downgrade():
    """Drops the column only. The types are the source's own and come back with the next sync."""
    _bound_lock_wait(op.get_bind())
    for table in TABLES:
        op.drop_column(table, "security_type")
