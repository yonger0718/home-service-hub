"""per_unit_reward_multiplier: unit_reward and spend_rounding on reward_rule (#310)

Adds nullable unit_reward (NUMERIC(20, 4); NULL means 1) and NOT NULL spend_rounding
(existing rounding_mode enum, server default 'keep') to reward_rule.

Revision ID: f4c2b9e8a1d3
Revises: d2f6a8c4e1b7
Create Date: 2026-12-18 03:15:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "f4c2b9e8a1d3"
down_revision: Union[str, Sequence[str], None] = "d2f6a8c4e1b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ROUNDING_MODE = postgresql.ENUM("keep", "round", "floor", "ceil", name="rounding_mode", create_type=False)


def upgrade() -> None:
    op.add_column("reward_rule", sa.Column("unit_reward", sa.Numeric(20, 4), nullable=True))
    op.add_column(
        "reward_rule",
        sa.Column("spend_rounding", _ROUNDING_MODE, nullable=False, server_default=sa.text("'keep'")),
    )


def downgrade() -> None:
    op.drop_column("reward_rule", "spend_rounding")
    op.drop_column("reward_rule", "unit_reward")
