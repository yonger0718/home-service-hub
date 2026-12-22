"""Widen transactions.quantity and dividends.quantity_at_record_date to Numeric(24, 8)."""
from alembic import op
import sqlalchemy as sa

revision = 'g2qty8dp'
down_revision = 'f1futures'
branch_labels = None
depends_on = None


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == 'postgresql':
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    with op.batch_alter_table('transactions') as batch:
        batch.alter_column(
            'quantity',
            existing_type=sa.Numeric(18, 4),
            type_=sa.Numeric(24, 8),
            existing_nullable=False,
        )
    with op.batch_alter_table('dividends') as batch:
        batch.alter_column(
            'quantity_at_record_date',
            existing_type=sa.Numeric(18, 4),
            type_=sa.Numeric(24, 8),
            existing_nullable=True,
        )


def downgrade():
    conn = op.get_bind()
    _bound_lock_wait(conn)
    if conn.dialect.name == 'postgresql':
        # Take the locks the ALTERs need before the check, in this same transaction. Otherwise a
        # row with more than four decimals committed between the check and the ALTER would be
        # rounded without a word. Both tables in one statement, so the order is fixed.
        conn.execute(sa.text('LOCK TABLE dividends, transactions IN ACCESS EXCLUSIVE MODE'))
    for table, column in (
        ('transactions', 'quantity'),
        ('dividends', 'quantity_at_record_date'),
    ):
        count = conn.execute(
            sa.text(f'SELECT count(*) FROM {table} WHERE {column} IS NOT NULL AND {column} <> round({column}, 4)')
        ).scalar_one()
        if count:
            raise RuntimeError(
                f'cannot downgrade {table}.{column} to Numeric(18, 4): {count} row(s) have more than 4 decimal places'
            )
    with op.batch_alter_table('dividends') as batch:
        batch.alter_column(
            'quantity_at_record_date',
            existing_type=sa.Numeric(24, 8),
            type_=sa.Numeric(18, 4),
            existing_nullable=True,
        )
    with op.batch_alter_table('transactions') as batch:
        batch.alter_column(
            'quantity',
            existing_type=sa.Numeric(24, 8),
            type_=sa.Numeric(18, 4),
            existing_nullable=False,
        )
