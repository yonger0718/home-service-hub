"""The symbol a broker's cash row is about, where the broker's file states one.

Additive: a nullable column, no default, no backfill. Code that does not know the column keeps working on it.
"""

from alembic import op
import sqlalchemy as sa

revision = "n9cashsym"
down_revision = "m8declhold"
branch_labels = None
depends_on = None

TABLE = "broker_cash_flows"
COLUMN = "symbol"


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    op.add_column(TABLE, sa.Column(COLUMN, sa.String(length=32), nullable=True))


def downgrade():
    _bound_lock_wait(op.get_bind())
    op.drop_column(TABLE, COLUMN)
