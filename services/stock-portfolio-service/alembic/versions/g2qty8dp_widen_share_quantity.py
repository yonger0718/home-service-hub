"""Widen transactions.quantity and dividends.quantity_at_record_date to Numeric(24, 8)."""
from alembic import op
import sqlalchemy as sa

revision = 'g2qty8dp'
down_revision = 'f1futures'
branch_labels = None
depends_on = None


def upgrade():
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
