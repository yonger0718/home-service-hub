"""Read-only card feed review routes (step 2). Requires ``read`` scope; never writes to the ledger."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..auth import require
from ..database import get_db
from ..schemas.card_feed import CardFeedReviewPage, CardFeedReviewReason
from ..services.card_feed import review as card_feed_review

router = APIRouter(prefix="/card-feed", tags=["Card feed"])


@router.get("/review", response_model=CardFeedReviewPage, dependencies=[Depends(require("read"))])
def list_review(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    include_all: bool = Query(default=False, description="Include review items older than 90 days"),
    reason: CardFeedReviewReason | None = Query(default=None, description="Filter by review reason"),
    connection_id: int | None = Query(default=None, ge=1),
    ledger_account_id: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
):
    return card_feed_review.list_review_items(
        db,
        limit=limit,
        offset=offset,
        include_all=include_all,
        reason=reason,
        connection_id=connection_id,
        ledger_account_id=ledger_account_id,
    )
