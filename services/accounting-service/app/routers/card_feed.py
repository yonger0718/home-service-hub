"""Card feed review listing and reversible action routes (steps 2 & 3). Never writes to the ledger."""
from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.orm import Session

from ..auth import require
from ..database import get_db
from ..schemas.card_feed import (
    CardFeedIgnoreIn,
    CardFeedLinkIn,
    CardFeedListState,
    CardFeedReviewItemOut,
    CardFeedReviewPage,
    CardFeedReviewReason,
)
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
        description="Filter by state: review (default), ignored, or manually matched",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    include_all: bool = Query(default=False, description="Include items older than 90 days"),
    reason: CardFeedReviewReason | None = Query(default=None, description="Filter by review reason"),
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
        connection_id=connection_id,
        ledger_account_id=ledger_account_id,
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
