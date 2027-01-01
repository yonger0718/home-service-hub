"""card_feed_action_columns: add review decision columns and unpaired_payment reason on feed_transaction

Additive only, all new columns nullable so step 2 code continues to run untouched on the upgraded schema:
`decided_at`, `decided_by`, `decision_note`, plus extending `ck_feed_transaction_review_reason` with
`unpaired_payment`.

Downgrade precondition: `downgrade()` restores the narrower `ck_feed_transaction_review_reason` check (without
`unpaired_payment`) and fails by design while any rows carry `review_reason = 'unpaired_payment'`. Before
downgrading to `b2d7f4e9c1a6`, clear or restage those rows (for example
`UPDATE feed_transaction SET state = 'staged', review_reason = NULL WHERE review_reason = 'unpaired_payment'`).
Dropping `decided_at`, `decided_by` and `decision_note` discards stored decision metadata.

Revision ID: c3e8a5f1d2b7
Revises: b2d7f4e9c1a6
Create Date: 2026-12-31 02:50:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "c3e8a5f1d2b7"
down_revision: Union[str, Sequence[str], None] = "b2d7f4e9c1a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("feed_transaction", sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("feed_transaction", sa.Column("decided_by", sa.String(64), nullable=True))
    op.add_column("feed_transaction", sa.Column("decision_note", sa.Text(), nullable=True))
    op.drop_constraint("ck_feed_transaction_review_reason", "feed_transaction", type_="check")
    op.create_check_constraint(
        "ck_feed_transaction_review_reason",
        "feed_transaction",
        "review_reason IS NULL OR review_reason IN ("
        "'ambiguous', 'near', 'unrecorded', 'unpaired_payment', 'changed_after_link', "
        "'removed_after_link', 'changed_after_decision', 'ambiguous_successor', 'unreadable')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_feed_transaction_review_reason", "feed_transaction", type_="check")
    op.create_check_constraint(
        "ck_feed_transaction_review_reason",
        "feed_transaction",
        "review_reason IS NULL OR review_reason IN ("
        "'ambiguous', 'near', 'unrecorded', 'changed_after_link', "
        "'removed_after_link', 'changed_after_decision', 'ambiguous_successor', 'unreadable')",
    )
    op.drop_column("feed_transaction", "decision_note")
    op.drop_column("feed_transaction", "decided_by")
    op.drop_column("feed_transaction", "decided_at")
