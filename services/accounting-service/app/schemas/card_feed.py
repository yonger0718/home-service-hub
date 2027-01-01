from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

CardFeedRowKind = Literal["purchase", "refund", "payment"]
CardFeedReviewReason = Literal[
    "ambiguous",
    "near",
    "unrecorded",
    "changed_after_link",
    "removed_after_link",
    "changed_after_decision",
    "ambiguous_successor",
    "unreadable",
]


class CardFeedReviewItemOut(BaseModel):
    """One ``feed_transaction`` row waiting for owner review. Never carries raw payloads, tokens, or provider ids."""

    id: int
    connection_id: int
    ledger_account_id: int | None
    account_label: str
    account_mask: str | None
    posted_date: date | None
    authorized_date: date | None
    amount: Decimal | None
    currency: str | None
    merchant: str | None
    description: str | None
    kind: CardFeedRowKind | None
    reason: str | None
    hint_entry_id: int | None
    removed: bool


class CardFeedStateCountsOut(BaseModel):
    """Row counts per staging state; payment rows left staged are counted separately under ``staged_payments``."""

    pending: int = 0
    staged: int = 0
    staged_payments: int = 0
    matched: int = 0
    created: int = 0
    review: int = 0
    ignored: int = 0
    out_of_scope: int = 0


class CardFeedReviewPage(BaseModel):
    items: list[CardFeedReviewItemOut]
    total: int
    limit: int
    offset: int
    counts: CardFeedStateCountsOut
