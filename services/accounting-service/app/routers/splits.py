import logging
from dataclasses import asdict

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from ..auth import method_scope, require, require_admin_to_confirm
from ..database import get_db
from ..schemas.writes import (
    SplitIn, SplitMergeIn, SplitMergeOut, SplitOut, SplitReleaseOut, SplitReleasePreviewOut,
)
from ..services import entry_grouping, entry_write_service, split_service
from .errors import service_errors

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/splits", tags=["Splits"], dependencies=[Depends(method_scope())])

# Merge and release are the owner's in this first version: `admin` (or `legacy`, the app's token) on top of the
# router's `write`, checked as a route dependency, so a token without it is answered 403 before the body is read,
# before a session is opened and before any row is read or locked, with or without `?release_matches=true`.
# If these are ever opened to an agent token, open the plain merge / release that touches no statement match first.
OWNER = [Depends(require("admin"))]


@router.post("", response_model=SplitOut, status_code=201)
def post_split(payload: SplitIn, db: Session = Depends(get_db)):
    with service_errors():
        payload, inferred = split_service.with_default_split_reward_rules(db, payload)
        with entry_write_service.default_rules_confirmed(db, inferred):
            result = split_service.create_split_result(db, payload)
        skipped = entry_write_service.skipped_split_defaults(db, inferred)
    db.commit()
    return {**result.out(), "default_rules_skipped": skipped}


def _log_released(route: str, released: list[dict], request: Request) -> None:
    """One line per statement match a confirmed merge / release released, after the commit: ids and the caller's
    label only (the time is the log's own; no amount, no name)."""
    for match in released:
        logger.info("statement match released: by=%s entry=%s group=%s statement=%s line=%s label=%s", route,
                    match["entry_id"], match["group_id"], match["statement_id"], match["line_id"],
                    getattr(request.state, "client_label", None))


@router.post("/merge", response_model=SplitMergeOut, status_code=201, dependencies=OWNER)
def merge_entries(payload: SplitMergeIn, request: Request, release_matches: bool = False,
                  db: Session = Depends(get_db)):
    """Put existing entries into one new split group (`admin`, or the app's `legacy`; 403 otherwise, before
    anything is read). Only the group link is written: no amount, date, account, category, rule link, e-invoice
    link or child row changes. 409 `already_grouped`, `not_mergeable`, `statement_matched`, `settlement_matched`,
    `locked_until_cutover`, `retry`. An entry the reconciliation run matched by itself answers 409
    `matches_unconfirmed` with a preview of the matches that would be released; `?release_matches=true` is the
    owner's confirmation: those matches are released and the group written in one transaction."""
    with service_errors():
        fields = payload.model_dump(include=payload.model_fields_set & {"name", "merchant", "description"})
        merged = entry_grouping.merge_entries(db, payload.entry_ids, fields=fields, release_matches=release_matches)
    db.commit()
    _log_released("merge", merged.released_matches, request)
    return asdict(merged)


@router.get("/{group_id}/release-preview", response_model=SplitReleasePreviewOut)
def release_preview(group_id: int, db: Session = Depends(get_db)):
    """What `POST /splits/{group_id}/release` would do (`read`: any reader, also one the release itself
    refuses with 403), for the confirm dialog: no lock is taken and
    nothing is written. `would_fill` lists the members whose blank name / merchant the release would fill;
    `matches` is None, or the body the release's 409 `matches_unconfirmed` carries (the release then needs
    `?release_matches=true`). The release's other refusals answer here with the same codes: 404, 409
    `group_scheduled`, `not_releasable`, `invoice_linked`, `statement_matched`, `settlement_matched`,
    `locked_until_cutover`; 409 `retry` when the group changed while it was read."""
    with service_errors():
        return entry_grouping.preview_release(db, group_id)


@router.post("/{group_id}/release", response_model=SplitReleaseOut, dependencies=OWNER)
def release_split(group_id: int, request: Request, release_matches: bool = False, db: Session = Depends(get_db)):
    """Take every member out of a split group and delete the group row (`admin`, or the app's `legacy`; 403
    otherwise, before anything is read); no entry is deleted. On a member it writes `group_id`, and the group's
    name / merchant where the member's own is blank (`filled` lists those; `GET …/release-preview` lists them
    beforehand). The answer is what `POST /splits/merge` needs to undo it. 409 `group_scheduled`, `not_releasable`,
    `statement_matched`, `settlement_matched`, `invoice_linked`, `locked_until_cutover`, `retry`; 409
    `matches_unconfirmed` and `?release_matches=true` as on the merge."""
    with service_errors():
        released = entry_grouping.release_group(db, group_id, release_matches=release_matches)
    db.commit()
    _log_released("release", released.released_matches, request)
    return asdict(released)


@router.put("/{group_id}", response_model=SplitOut)
def put_split(group_id: int, payload: SplitIn, request: Request, drop_children: bool = False,
              db: Session = Depends(get_db)):
    """A rewritten member's stored fee / discount child the payload does not carry is dropped only with
    `?drop_children=true` (409 `children_unconfirmed`, #396; the parameter needs the admin scope); a member left
    out of the payload goes with its children as before."""
    require_admin_to_confirm(request, drop_children)
    with service_errors():
        payload, inferred = split_service.with_default_split_reward_rules(db, payload)
        with entry_write_service.default_rules_confirmed(db, inferred):
            result = split_service.update_split(db, group_id, payload, drop_children=drop_children)
        skipped = entry_write_service.skipped_split_defaults(db, inferred)
    db.commit()
    return {**result.out(), "default_rules_skipped": skipped}


@router.delete("/{group_id}", status_code=204)
def remove_split(group_id: int, db: Session = Depends(get_db)):
    with service_errors():
        split_service.delete_split(db, group_id)
    db.commit()
    return Response(status_code=204)
