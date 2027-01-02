"""card_feed_review_api_columns: add change_before, book_credit_token, and reward kind on feed_transaction

Additive only, all new columns nullable so earlier code continues to run untouched on the upgraded schema:
`change_before` (JSONB snapshot of pre-change bank values for `changed_after_link`), `book_credit_token`
(idempotency token for `POST /card-feed/review/{row_id}/book-credit`, unique when non-null), plus extending
`ck_feed_transaction_kind` with `reward`.

Downgrade precondition: `downgrade()` restores the narrower `ck_feed_transaction_kind` check (without `reward`)
and fails by design while any rows carry `kind = 'reward'`. Before downgrading to `c3e8a5f1d2b7`, clear or
reclassify those rows (for example `UPDATE feed_transaction SET kind = NULL WHERE kind = 'reward'`).
Dropping `change_before` and `book_credit_token` discards stored pre-change snapshots and booking tokens.

Revision ID: d4f9b2e6a8c1
Revises: c3e8a5f1d2b7
Create Date: 2027-01-02 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision: str = "d4f9b2e6a8c1"
down_revision: Union[str, Sequence[str], None] = "c3e8a5f1d2b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("feed_transaction", sa.Column("change_before", JSONB(), nullable=True))
    op.add_column("feed_transaction", sa.Column("book_credit_token", sa.String(64), nullable=True))
    op.create_index(
        "ux_feed_transaction_book_credit_token",
        "feed_transaction",
        ["book_credit_token"],
        unique=True,
        postgresql_where=sa.text("book_credit_token IS NOT NULL"),
    )
    op.drop_constraint("ck_feed_transaction_kind", "feed_transaction", type_="check")
    op.create_check_constraint(
        "ck_feed_transaction_kind",
        "feed_transaction",
        "kind IS NULL OR kind IN ('purchase', 'refund', 'payment', 'reward')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_feed_transaction_kind", "feed_transaction", type_="check")
    op.create_check_constraint(
        "ck_feed_transaction_kind",
        "feed_transaction",
        "kind IS NULL OR kind IN ('purchase', 'refund', 'payment')",
    )
    op.drop_index("ux_feed_transaction_book_credit_token", table_name="feed_transaction")
    op.drop_column("feed_transaction", "book_credit_token")
    op.drop_column("feed_transaction", "change_before")
