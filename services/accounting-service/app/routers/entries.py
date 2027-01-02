import logging
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ..auth import holds_admin, method_scope, require_admin_to_confirm
from ..database import get_db
from ..schemas.ledger import (
    DailySummaryOut, EntryDeleteOut, EntryDetailOut, EntryKind, EntryPage, MonthSummaryOut, MozeRewardDeletePreviewOut,
)
from ..schemas.writes import (
    EntryIn, EntryUpdateIn, EntryWriteOut, RefundIn, RewardRepriceIn, RewardRepriceOut, RewardRulesIn, SettleIn, SplitIn,
    SplitOut,
)
from ..services import (
    einvoice_matcher, entry_write_service, ledger_service, reward_engine, reward_reprice, settlement_service, split_service,
)
from .errors import service_errors

router = APIRouter(prefix="/entries", tags=["Entries"], dependencies=[Depends(method_scope())])
logger = logging.getLogger(__name__)


@router.get("", response_model=EntryPage)
def list_entries(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    kind: EntryKind | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = Query(default=None, max_length=100),
    account_id: list[int] | None = Query(default=None),
    hide_rewards: bool = False,
    counterparty_id: int | None = None,
    open: bool = Query(default=False, description="Only unsettled receivables/payables (settlements excluded)"),
    tag: list[str] | None = Query(default=None, description="Rows carrying ANY of these tags"),
    category_id: list[int] | None = Query(default=None, description="Rows in any of these categories or their sub-categories"),
    project_id: int | None = None,
    no_project: bool = Query(default=False, description="Only rows without a project (#261); exclusive with project_id"),
    merchant: str | None = Query(default=None, max_length=100, description="Case-insensitive substring of the merchant"),
    amount_min: Decimal | None = Query(default=None, description="Signed lower bound (inclusive) on the entry's amount in its ACCOUNT's currency; no conversion"),
    amount_max: Decimal | None = Query(default=None, description="Signed upper bound (inclusive) on the entry's amount in its ACCOUNT's currency; no conversion"),
    include_invoice_items: bool = Query(default=False, description="Also match `q` against the item names of the invoice linked to the entry or its group"),
    db: Session = Depends(get_db),
):
    if amount_min is not None and amount_max is not None and amount_min > amount_max:
        raise HTTPException(status_code=422, detail="amount_min must not exceed amount_max")
    if no_project and project_id is not None:
        raise HTTPException(status_code=422, detail="no_project and project_id are mutually exclusive")
    total, items = ledger_service.list_all_entries(
        db, limit=limit, offset=offset, kind=kind, date_from=date_from, date_to=date_to, q=q,
        account_ids=account_id or None, hide_rewards=hide_rewards,
        counterparty_id=counterparty_id, open_only=open,
        tags=tag or None, category_ids=category_id or None, project_id=project_id, no_project=no_project, merchant=merchant,
        amount_min=amount_min, amount_max=amount_max, include_invoice_items=include_invoice_items,
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


# Declared before /{entry_id} so "summary" is never parsed as an entry id.
@router.get("/summary", response_model=MonthSummaryOut)
def month_summary(month: str = Query(pattern=MONTH_PATTERN), db: Session = Depends(get_db)):
    return ledger_service.month_summary(db, month)


@router.get("/summary/daily", response_model=DailySummaryOut)
def daily_summary(month: str = Query(pattern=MONTH_PATTERN), db: Session = Depends(get_db)):
    return ledger_service.daily_summary(db, month)


@router.get("/{entry_id}", response_model=EntryDetailOut)
def get_entry(entry_id: int, db: Session = Depends(get_db)):
    detail = ledger_service.get_entry_detail(db, entry_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="entry not found")
    return detail


@router.get("/{entry_id}/moze-reward-delete-preview", response_model=MozeRewardDeletePreviewOut)
def moze_reward_delete_preview(entry_id: int, db: Session = Depends(get_db)):
    """#509: what `DELETE /entries/{entry_id}?moze_reward=true` would remove (the rows with their amounts, the
    purchase, the rule link that goes with it). Read scope, plain reads, no lock, and it never deletes: a row that
    is not a deletable MOZE-era reward row answers a coded 409 (`not_moze_reward`, `reward_not_deletable`,
    `locked_until_cutover`, `reward_not_alone`). The app's delete dialog reads this before it offers 刪除."""
    with service_errors():
        return entry_write_service.moze_reward_delete_preview(db, entry_id)


def _written(db: Session, entry_id: int, *, default_rule_skipped: dict | None = None) -> dict:
    detail = ledger_service.get_entry_detail(db, entry_id)
    return {
        **detail,
        "proposed_fee": entry_write_service.proposed_fee_for_entry(db, entry_id),
        "default_rule_skipped": default_rule_skipped,
    }


@router.post("", response_model=EntryWriteOut, status_code=201)
def post_entry(payload: EntryIn, db: Session = Depends(get_db)):
    with service_errors():
        payload, inferred = entry_write_service.with_default_reward_rules(db, payload)
        with entry_write_service.default_rules_confirmed(db, inferred):
            entry_id = entry_write_service.create_entry(db, payload)
        if payload.invoice_number:
            einvoice_matcher.link_saved_entry(db, entry_id, payload.invoice_number)
        skipped = entry_write_service.skipped_entry_default(db, inferred)
    db.commit()
    return _written(db, entry_id, default_rule_skipped=skipped)


@router.put("/{entry_id}", response_model=EntryWriteOut)
def put_entry(entry_id: int, payload: EntryUpdateIn, request: Request, drop_children: bool = False,
              confirm_first_reward: bool = False, first_reward_token: str | None = None,
              db: Session = Depends(get_db)):
    """A stored fee / discount child the payload does not carry is dropped only with `?drop_children=true`
    (409 `children_unconfirmed`, #396); the parameter needs the admin scope.

    `?confirm_first_reward=true` (#585; admin scope): confirms creating the first engine accrual for a linked rule
    on a MOZE-era purchase (409 `first_reward_unconfirmed`); send the preview's `first_reward_token` too.

    Optional fields omitted from the body (`name`, `merchant`, `description`, `category_id`, `project_id`,
    `counterparty_id`, `entry_time`, `posted_date`, `invoice_number`, `invoice_random`, `reward_rule_ids`, `tags`,
    and the amount group `amount`/`original_amount`/`original_currency`/`fx_rate` when none of the four is sent)
    keep their stored value; `null` (and `[]` for lists) clears. A kept value that no longer fits the new body
    answers 422 naming that field and nothing is written."""
    require_admin_to_confirm(request, drop_children)
    require_admin_to_confirm(request, confirm_first_reward)
    with service_errors(), reward_engine.first_reward_confirmation(
        db, path=request.url.path, payload=payload.model_dump(mode="json", exclude_unset=True),
        confirmed=confirm_first_reward, first_reward_token=first_reward_token,
        drop_children=drop_children,
    ):
        entry_write_service.update_entry(db, entry_id, payload, drop_children=drop_children,
                                         confirm_first_reward=confirm_first_reward,
                                         keep=entry_write_service.omitted_keepable(payload))
    db.commit()
    return _written(db, entry_id)


@router.delete("/{entry_id}", response_model=EntryDeleteOut)
def remove_entry(entry_id: int, request: Request, cascade: bool = False, moze_reward: bool = False,
                 db: Session = Depends(get_db)):
    """Delete the entry with its fee / discount children and, for a transfer, the other leg; the answer lists every
    row removed. A child on another account than its parent needs `?cascade=true` (409 `cascade_unconfirmed`, #390);
    the parameter needs the admin scope (#396).

    #509: a MOZE-era reward row (booked by MOZE for a purchase under a rule, no accrual) needs `?moze_reward=true`,
    which also needs the admin scope. Without it the answer is 409 `moze_reward_unconfirmed: <JSON>`, the preview
    of what the confirmed call removes (the rows with their amounts, the purchase, the rule link that goes with
    it), and nothing is written. The delete cannot be undone through the API; one line with the ids (no amounts)
    goes to the log."""
    require_admin_to_confirm(request, cascade)
    require_admin_to_confirm(request, moze_reward)
    with service_errors():
        result = entry_write_service.delete_entry_result(db, entry_id, cascade=cascade, moze_reward=moze_reward)
    db.commit()
    unlinked = None
    if result.unlinked is not None:
        unlinked = {"entry_id": result.unlinked[0], "rule_id": result.unlinked[1]}
    if result.moze is not None:
        logger.info("moze reward deleted: reward=%s purchase=%s rule=%s unlinked=%s label=%s", entry_id,
                    result.moze[0], result.moze[1], unlinked is not None,
                    getattr(request.state, "client_label", None))
    return EntryDeleteOut(deleted=[vars(row) for row in result.rows], unlinked=unlinked)


@router.put("/{entry_id}/reward-rules", response_model=EntryDetailOut)
def put_entry_reward_rules(entry_id: int, payload: RewardRulesIn, request: Request,
                           confirm_first_reward: bool = False, first_reward_token: str | None = None,
                           db: Session = Depends(get_db)):
    """Replace only the entry's reward rule links: the row, its source and its fee / discount children (and their
    statement coverage) stay untouched (issue #293). `?confirm_first_reward=true` (#585; admin scope): confirms
    creating the first engine accrual for a linked rule on a MOZE-era purchase (409 `first_reward_unconfirmed`); send the preview's `first_reward_token` too."""
    require_admin_to_confirm(request, confirm_first_reward)
    with service_errors(), reward_engine.first_reward_confirmation(
        db, path=request.url.path, payload=payload.model_dump(mode="json", exclude_unset=True),
        confirmed=confirm_first_reward, first_reward_token=first_reward_token,
    ):
        entry_write_service.update_reward_rules(db, entry_id, payload.reward_rule_ids,
                                                confirm_first_reward=confirm_first_reward)
    db.commit()
    return ledger_service.get_entry_detail(db, entry_id)


def _reprice_out(plan: reward_reprice.Plan) -> RewardRepriceOut:
    return RewardRepriceOut(entry_id=plan.entry_id, flagged=plan.flagged, applied=plan.applied,
                            items=[vars(item) for item in plan.items])


@router.get("/{entry_id}/reward-reprice", response_model=RewardRepriceOut)
def get_reward_reprice(entry_id: int, db: Session = Depends(get_db)):
    """The purchase's posted rewards: booked amount vs. what they would be on its current figures (issue #306)."""
    with service_errors():
        return _reprice_out(reward_reprice.preview(db, entry_id))


@router.post("/{entry_id}/reward-reprice", response_model=RewardRepriceOut)
def post_reward_reprice(entry_id: int, payload: RewardRepriceIn, db: Session = Depends(get_db)):
    """Reprice the purchase's posted rewards on its current figures, or keep them (`keep`); clears `reward_posted`."""
    with service_errors():
        plan = reward_reprice.apply(db, entry_id, keep=payload.keep)
    db.commit()
    return _reprice_out(plan)


@router.put("/{entry_id}/split", response_model=SplitOut)
def put_entry_split(entry_id: int, payload: SplitIn, request: Request, drop_children: bool = False,
                    confirm_first_reward: bool = False, first_reward_token: str | None = None,
                    db: Session = Depends(get_db)):
    """Convert a single entry into a split; the entry keeps its id (split rework §1.6). `drop_children`: as on
    PUT /entries/{entry_id} (#396). `confirm_first_reward`: as on PUT /entries/{entry_id} (#585).
    The converted entry (the anchor) keeps all omitted optional fields (`entry_date`, `entry_time`, `posted_date`,
    `project_id`, `name`, `merchant`, `description`, `category_id`, `counterparty_id`, `invoice_number`,
    `invoice_random`, `reward_rule_ids`, `tags`, and its amount group when none of the four amount/FX fields is
    sent), as on PUT /splits/{group_id}; group-level dates, project and tags default new members only, and the new
    group's `name`, `merchant` and `description` come from the body."""
    require_admin_to_confirm(request, drop_children)
    require_admin_to_confirm(request, confirm_first_reward)
    with service_errors(), reward_engine.first_reward_confirmation(
        db, path=request.url.path, payload=payload.model_dump(mode="json", exclude_unset=True),
        confirmed=confirm_first_reward, first_reward_token=first_reward_token,
        drop_children=drop_children,
    ):
        payload, inferred = split_service.with_default_split_reward_rules(db, payload)
        with entry_write_service.default_rules_confirmed(db, inferred):
            result = split_service.convert_to_split(db, entry_id, payload, drop_children=drop_children,
                                                    confirm_first_reward=confirm_first_reward, keep_omitted=True)
        skipped = entry_write_service.skipped_split_defaults(db, inferred)
    db.commit()
    return {**result.out(), "default_rules_skipped": skipped}


@router.post("/{entry_id}/settle", response_model=EntryDetailOut, status_code=201)
def post_settlement(entry_id: int, payload: SettleIn, db: Session = Depends(get_db)):
    with service_errors():
        new_id = settlement_service.settle(db, entry_id, payload)
    db.commit()
    return ledger_service.get_entry_detail(db, new_id)


def _set_closed(request: Request, db: Session, entry_id: int, closed: bool) -> dict:
    """The change is recorded with the caller's label; a close by a caller without the owner's scope waits for the
    owner's confirmation when it leaves a remainder (#401)."""
    with service_errors():
        settlement_service.set_closed(
            db, entry_id, closed, actor=getattr(request.state, "client_label", None), by_owner=holds_admin(request))
    db.commit()
    return ledger_service.get_entry_detail(db, entry_id)


@router.post("/{entry_id}/reopen", response_model=EntryDetailOut)
def reopen_debt(entry_id: int, request: Request, db: Session = Depends(get_db)):
    """Clear `is_closed` on a receivable / payable original: its remainder follows from its settlements again (#391)."""
    return _set_closed(request, db, entry_id, False)


@router.post("/{entry_id}/close", response_model=EntryDetailOut)
def close_debt(entry_id: int, request: Request, db: Session = Depends(get_db)):
    """Set `is_closed` on a receivable / payable original: no remainder, whatever its settlements sum to (#391)."""
    return _set_closed(request, db, entry_id, True)


@router.post("/{entry_id}/refund", response_model=EntryDetailOut, status_code=201)
def post_refund(entry_id: int, payload: RefundIn, db: Session = Depends(get_db)):
    with service_errors():
        new_id = settlement_service.refund(db, entry_id, payload)
    db.commit()
    return ledger_service.get_entry_detail(db, new_id)
