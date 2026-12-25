"""account_balance_alert: per-account 餘額 / 可用額度 alert threshold

`account.balance_alert_below` (NUMERIC(20,4), nullable, >= 0): an amount in the account's own currency; NULL means no
alert, which is what every existing account gets. Additive only, no backfill (openspec add-balance-alerts D1).

Revision ID: f7b3d1a9c2e5
Revises: e6a2c9d4f1b8
Create Date: 2026-12-25 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "f7b3d1a9c2e5"
down_revision: Union[str, Sequence[str], None] = "e6a2c9d4f1b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("account", sa.Column("balance_alert_below", sa.Numeric(20, 4), nullable=True))
    op.create_check_constraint("ck_account_balance_alert_nonneg", "account", "balance_alert_below >= 0")


def downgrade() -> None:
    op.drop_constraint("ck_account_balance_alert_nonneg", "account", type_="check")
    op.drop_column("account", "balance_alert_below")
