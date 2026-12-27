"""pinned_accounts_and_categories: 釘選 flag on accounts and categories

`account.is_pinned` and `category.is_pinned` (BOOLEAN, NOT NULL, DEFAULT false): the owner's 常用 marks, shown first
in the entry form's account and category pickers. Every existing row gets false. Additive only, no backfill
(openspec add-pinned-accounts-categories D1).

Revision ID: a1c5e9d3b7f4
Revises: f7b3d1a9c2e5
Create Date: 2026-12-27 15:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a1c5e9d3b7f4"
down_revision: Union[str, Sequence[str], None] = "f7b3d1a9c2e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("account", sa.Column("is_pinned", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("category", sa.Column("is_pinned", sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    op.drop_column("category", "is_pinned")
    op.drop_column("account", "is_pinned")
