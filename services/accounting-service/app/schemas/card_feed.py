from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

CardFeedRowKind = Literal["purchase", "refund", "payment"]
CardFeedTransactionState = Literal[
    "pending",
    "staged",
    "matched",
    "created",
    "review",
    "ignored",
    "out_of_scope",
    "resent_from_previous",
]
CardFeedListState = Literal["review", "ignored", "matched"]
CardFeedReviewReason = Literal[
    "ambiguous",
    "near",
    "unrecorded",
    "unpaired_payment",
    "changed_after_link",
    "removed_after_link",
    "changed_after_decision",
    "ambiguous_successor",
    "unreadable",
]


class CardFeedLinkIn(BaseModel):
    entry_id: int = Field(..., ge=1)


class CardFeedIgnoreIn(BaseModel):
    reason: str

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("reason must not be empty")
        if len(trimmed) > 500:
            raise ValueError("reason must be at most 500 characters")
        return trimmed


class CardFeedReviewItemOut(BaseModel):
    """One ``feed_transaction`` row (review or decided). Never carries raw payloads, tokens, or provider ids."""

    id: int
    connection_id: int
    ledger_account_id: int | None
    account_label: str
    account_mask: str | None
    state: CardFeedTransactionState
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
    ledger_entry_id: int | None = None
    matched_at: datetime | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None
    decision_note: str | None = None
    amount_differs: bool = False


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
    resent_from_previous: int = 0


class CardFeedReviewPage(BaseModel):
    items: list[CardFeedReviewItemOut]
    total: int
    limit: int
    offset: int
    counts: CardFeedStateCountsOut
