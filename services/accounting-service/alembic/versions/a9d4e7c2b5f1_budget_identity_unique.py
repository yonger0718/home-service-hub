"""budget_identity_unique: partial unique index on live budget rows (#252)

Enforces one non-archived budget row per (scope, category_id, project_id, effective_from) in the database so
concurrent creates or amends cannot insert duplicate identities. Keeps the existing non-unique ix_budget_identity.

Revision ID: a9d4e7c2b5f1
Revises: f4c2b9e8a1d3
Create Date: 2026-12-19 08:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a9d4e7c2b5f1"
down_revision: Union[str, Sequence[str], None] = "f4c2b9e8a1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "uq_budget_identity_live",
        "budget",
        [
            "scope",
            sa.text("coalesce(category_id, 0)"),
            sa.text("coalesce(project_id, 0)"),
            sa.text("coalesce(effective_from, '')"),
        ],
        unique=True,
        postgresql_where=sa.text("NOT archived"),
    )


def downgrade() -> None:
    op.drop_index("uq_budget_identity_live", table_name="budget")
