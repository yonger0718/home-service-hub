"""card_feed_matching_columns: add matching and review columns on feed_transaction

Additive only, all new columns nullable so the previous code continues to run untouched on the upgraded schema:
`kind` (purchase/refund/payment), `review_reason`, `hint_entry_id`, `matched_at`, plus indexes for review
listing and one-to-one ledger-entry claims per connection.

`ck_feed_transaction_complete` is relaxed only for `state = 'out_of_scope'` rows that carry a `provider_date` or
`authorized_date` (the `statement_live_from` cutoff itself is enforced by application code).

Downgrade precondition: `downgrade()` restores the stricter `ck_feed_transaction_complete` check and fails by design
while any dated incomplete `out_of_scope` rows exist (`state = 'out_of_scope'` with `amount IS NULL OR currency IS
NULL OR provider_date IS NULL`). Before downgrading to `a1c5e9d3b7f4`, clear those rows by either moving them to
`review` (`UPDATE feed_transaction SET state = 'review', review_reason = NULL WHERE state = 'out_of_scope' AND
(amount IS NULL OR currency IS NULL OR provider_date IS NULL)`) or deleting them when no pending row references them
via `superseded_by`.

Revision ID: b2d7f4e9c1a6
Revises: a1c5e9d3b7f4
Create Date: 2026-12-30 15:10:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b2d7f4e9c1a6"
down_revision: Union[str, Sequence[str], None] = "a1c5e9d3b7f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("feed_transaction", sa.Column("kind", sa.String(16), nullable=True))
    op.add_column("feed_transaction", sa.Column("review_reason", sa.String(32), nullable=True))
    op.add_column("feed_transaction", sa.Column("hint_entry_id", sa.Integer(), nullable=True))
    op.add_column("feed_transaction", sa.Column("matched_at", sa.DateTime(timezone=True), nullable=True))
    # Allow dated pre-live unreadable/malformed rows to be stored directly as out_of_scope before reaching review.
    op.drop_constraint("ck_feed_transaction_complete", "feed_transaction", type_="check")
    op.create_check_constraint(
        "ck_feed_transaction_complete",
        "feed_transaction",
        "state IN ('pending', 'review') "
        "OR (state = 'out_of_scope' AND COALESCE(provider_date, authorized_date) IS NOT NULL) "
        "OR (amount IS NOT NULL AND currency IS NOT NULL AND provider_date IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_feed_transaction_kind",
        "feed_transaction",
        "kind IS NULL OR kind IN ('purchase', 'refund', 'payment')",
    )
    op.create_check_constraint(
        "ck_feed_transaction_review_reason",
        "feed_transaction",
        "review_reason IS NULL OR review_reason IN ("
        "'ambiguous', 'near', 'unrecorded', 'changed_after_link', "
        "'removed_after_link', 'changed_after_decision', 'ambiguous_successor', 'unreadable')",
    )
    op.create_index("ix_feed_transaction_state_posted", "feed_transaction", ["state", "posted_date"])
    op.create_index(
        "ux_feed_transaction_connection_ledger_entry",
        "feed_transaction",
        ["connection_id", "ledger_entry_id"],
        unique=True,
        postgresql_where=sa.text("ledger_entry_id IS NOT NULL AND state IN ('matched', 'created')"),
    )


def downgrade() -> None:
    op.drop_index("ux_feed_transaction_connection_ledger_entry", table_name="feed_transaction")
    op.drop_index("ix_feed_transaction_state_posted", table_name="feed_transaction")
    op.drop_constraint("ck_feed_transaction_review_reason", "feed_transaction", type_="check")
    op.drop_constraint("ck_feed_transaction_kind", "feed_transaction", type_="check")
    op.drop_constraint("ck_feed_transaction_complete", "feed_transaction", type_="check")
    op.create_check_constraint(
        "ck_feed_transaction_complete",
        "feed_transaction",
        "state IN ('pending', 'review') "
        "OR (amount IS NOT NULL AND currency IS NOT NULL AND provider_date IS NOT NULL)",
    )
    op.drop_column("feed_transaction", "matched_at")
    op.drop_column("feed_transaction", "hint_entry_id")
    op.drop_column("feed_transaction", "review_reason")
    op.drop_column("feed_transaction", "kind")
