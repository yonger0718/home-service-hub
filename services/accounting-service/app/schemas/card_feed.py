from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from .ledger import EntryKind

CardFeedRowKind = Literal["purchase", "refund", "payment", "reward"]
CardFeedTransactionState = Literal["pending", "staged", "matched", "created", "review", "ignored", "out_of_scope"]
CardFeedListState = Literal["review", "ignored", "matched"]
CardFeedReviewGroup = Literal["date_close", "amount_close", "ambiguous", "unrecorded", "other"]
CardFeedMatchSource = Literal["auto", "manual"]
CardFeedAddAction = Literal["entry", "refund", "credit"]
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


class CardFeedBulkLinkPairIn(BaseModel):
    row_id: int = Field(..., ge=1)
    entry_id: int = Field(..., ge=1)


class CardFeedBulkLinkIn(BaseModel):
    pairs: list[CardFeedBulkLinkPairIn] = Field(..., min_length=2, max_length=50)


class CardFeedBookCreditIn(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    entry_date: date | None = None
    client_token: UUID

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None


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


class CardFeedCandidateOut(BaseModel):
    """One ledger entry candidate (or linked entry) in card currency."""

    entry_id: int
    entry_date: date
    posted_date: date | None
    name: str | None
    merchant: str | None
    amount: Decimal
    currency: str
    original_amount: Decimal | None
    original_currency: str | None
    kind: EntryKind
    refundable_amount: Decimal | None = None
    day_diff: int | None = None
    amount_diff: Decimal | None = None


class CardFeedChangeBeforeOut(BaseModel):
    """Bank values a linked row held before a provider change moved it to review."""

    amount: Decimal | None = None
    currency: str | None = None
    posted_date: date | None = None
    authorized_date: date | None = None


class CardFeedReviewGroupCountsOut(BaseModel):
    """Counts of review items per UI group across all pages matching the other filters."""

    date_close: int = 0
    amount_close: int = 0
    ambiguous: int = 0
    unrecorded: int = 0
    other: int = 0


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
    currency_mismatch: bool = False
    merchant: str | None
    description: str | None
    kind: CardFeedRowKind | None
    reason: str | None
    group: CardFeedReviewGroup | None = None
    hint_entry_id: int | None
    removed: bool
    ledger_entry_id: int | None = None
    matched_at: datetime | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None
    decision_note: str | None = None
    amount_differs: bool = False
    candidates: list[CardFeedCandidateOut] = Field(default_factory=list)
    linked_entry: CardFeedCandidateOut | None = None
    match_source: CardFeedMatchSource | None = None
    identical_key: str | None = None
    change_before: CardFeedChangeBeforeOut | None = None
    change_before_text: str | None = None
    add_actions: list[CardFeedAddAction] = Field(default_factory=list)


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
    group_counts: CardFeedReviewGroupCountsOut = Field(default_factory=CardFeedReviewGroupCountsOut)


class CardFeedBulkLinkOut(BaseModel):
    items: list[CardFeedReviewItemOut]
