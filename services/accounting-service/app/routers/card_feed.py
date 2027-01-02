"""Card feed review listing, ledger candidate search, reversible actions, and statement-credit booking."""
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.orm import Session

from ..auth import require
from ..database import get_db
from ..schemas.card_feed import (
    CardFeedBookCreditIn,
    CardFeedBulkLinkIn,
    CardFeedBulkLinkOut,
    CardFeedCandidateOut,
    CardFeedIgnoreIn,
    CardFeedLinkIn,
    CardFeedListState,
    CardFeedMatchSource,
    CardFeedReviewGroup,
    CardFeedReviewItemOut,
    CardFeedReviewPage,
    CardFeedReviewReason,
)
from ..schemas.ledger import EntryKind
from ..services.card_feed import actions as card_feed_actions
from ..services.card_feed import review as card_feed_review
from .errors import service_errors

router = APIRouter(prefix="/card-feed", tags=["Card feed"])


def _actor(request: Request) -> str:
    return getattr(request.state, "client_label", None) or "api"


@router.get("/review", response_model=CardFeedReviewPage, dependencies=[Depends(require("read"))])
def list_review(
    state: CardFeedListState = Query(
        default="review",
        description="Filter by state: review (default), ignored, or matched",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    include_all: bool = Query(default=False, description="Include items older than 90 days"),
    reason: CardFeedReviewReason | None = Query(default=None, description="Filter by review reason"),
    group: CardFeedReviewGroup | None = Query(default=None, description="Filter review items by UI reason group"),
    match_source: CardFeedMatchSource | None = Query(
        default=None, description="Filter matched items by source: auto or manual"
    ),
    connection_id: int | None = Query(default=None, ge=1),
    ledger_account_id: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
):
    return card_feed_review.list_review_items(
        db,
        state=state,
        limit=limit,
        offset=offset,
        include_all=include_all,
        reason=reason,
        group=group,
        match_source=match_source,
        connection_id=connection_id,
        ledger_account_id=ledger_account_id,
    )


@router.post("/review/bulk-link", response_model=CardFeedBulkLinkOut, dependencies=[Depends(require("write"))])
def bulk_link_review_items(
    payload: CardFeedBulkLinkIn,
    request: Request,
    db: Session = Depends(get_db),
):
    with service_errors():
        pairs = [(pair.row_id, pair.entry_id) for pair in payload.pairs]
        return card_feed_actions.bulk_link(db, pairs, actor=_actor(request))


@router.get(
    "/review/{row_id}/search",
    response_model=list[CardFeedCandidateOut],
    dependencies=[Depends(require("read"))],
)
def search_review_candidates(
    row_id: int = Path(..., ge=1),
    q: str | None = Query(default=None, max_length=100),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    all_dates: bool = Query(default=False, description="Search across all dates (ignores default window)"),
    amount_min: Decimal | None = Query(default=None),
    amount_max: Decimal | None = Query(default=None),
    kind: EntryKind | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=50),
    db: Session = Depends(get_db),
):
    with service_errors():
        return card_feed_review.search_review_candidates(
            db,
            row_id,
            q=q,
            date_from=date_from,
            date_to=date_to,
            all_dates=all_dates,
            amount_min=amount_min,
            amount_max=amount_max,
            kind=kind,
            limit=limit,
        )


@router.post("/review/{row_id}/link", response_model=CardFeedReviewItemOut, dependencies=[Depends(require("write"))])
def link_review_item(
    payload: CardFeedLinkIn,
    request: Request,
    row_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
):
    with service_errors():
        return card_feed_actions.link(db, row_id, payload.entry_id, actor=_actor(request))


@router.post(
    "/review/{row_id}/book-credit",
    response_model=CardFeedReviewItemOut,
    dependencies=[Depends(require("admin"))],
)
def book_credit_review_item(
    payload: CardFeedBookCreditIn,
    request: Request,
    row_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
):
    with service_errors():
        return card_feed_actions.book_credit(
            db,
            row_id,
            name=payload.name,
            entry_date=payload.entry_date,
            client_token=payload.client_token,
            actor=_actor(request),
        )


@router.post("/review/{row_id}/ignore", response_model=CardFeedReviewItemOut, dependencies=[Depends(require("write"))])
def ignore_review_item(
    payload: CardFeedIgnoreIn,
    request: Request,
    row_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
):
    with service_errors():
        return card_feed_actions.ignore(db, row_id, payload.reason, actor=_actor(request))


@router.post("/review/{row_id}/reopen", response_model=CardFeedReviewItemOut, dependencies=[Depends(require("write"))])
def reopen_review_item(
    request: Request,
    row_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
):
    with service_errors():
        return card_feed_actions.reopen(db, row_id, actor=_actor(request))
