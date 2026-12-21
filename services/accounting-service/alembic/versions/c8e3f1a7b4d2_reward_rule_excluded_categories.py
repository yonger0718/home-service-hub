"""reward_rule_excluded_categories: excluded_category_ids on reward_rule (#507)

Adds NOT NULL excluded_category_ids (INTEGER[], server default '{}') to reward_rule.

Revision ID: c8e3f1a7b4d2
Revises: a9d4e7c2b5f1
Create Date: 2026-12-21 08:15:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "c8e3f1a7b4d2"
down_revision: Union[str, Sequence[str], None] = "a9d4e7c2b5f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "reward_rule",
        sa.Column(
            "excluded_category_ids",
            postgresql.ARRAY(sa.Integer()),
            nullable=False,
            server_default=sa.text("'{}'::integer[]"),
        ),
    )


def downgrade() -> None:
    op.drop_column("reward_rule", "excluded_category_ids")
