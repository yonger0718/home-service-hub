import logging
from dataclasses import asdict

from fastapi import APIRouter, Depends, Request, Response
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from ..auth import method_scope, require, require_admin_to_confirm
from ..database import get_db
from ..schemas.writes import (
    SplitIn, SplitMergeIn, SplitMergeOut, SplitOut, SplitReleaseOut, SplitReleasePreviewOut,
)
from ..services import entry_grouping, entry_write_service, reward_engine, split_service
from .errors import service_errors

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/splits", tags=["Splits"], dependencies=[Depends(method_scope())])

# Merge and release are the owner's in this first version: `admin` (or `legacy`, the app's token) on top of the
# router's `write`, with or without `?release_matches=true`. If these are ever opened to an agent token, open the
# plain merge / release that touches no statement match first.
OWNER = [Depends(require("admin"))]


class OwnerRoute(APIRoute):
    """A route whose scopes are checked before anything of the request is looked at. FastAPI reads and decodes the
    body before it runs a route's dependencies, so a dependency alone answers a truncated body with 422 where the
    token should get 403. Here the router's own scope (`method_scope`) and `admin` are checked first, on the
    headers only: a token without them is answered 403 whatever its body or content type is, before the body is
    read, before a session is opened and before any row is read or locked. The same dependencies stay on the route
    (`OWNER`, the router's), so the scopes still show in the route's signature and the inventory test."""

    def get_route_handler(self):
        handler = super().get_route_handler()
        checks = (method_scope(), require("admin"))

        async def scopes_first(request: Request) -> Response:
            for check in checks:
                check(request)
            return await handler(request)

        return scopes_first


def owner_post(path: str, **options):
    """`router.post` for an owner-only route: `OwnerRoute` and the `OWNER` dependency."""
    def register(endpoint):
        router.add_api_route(path, endpoint, methods=["POST"], dependencies=OWNER,
                             route_class_override=OwnerRoute, **options)
        return endpoint

    return register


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


@owner_post("/merge", response_model=SplitMergeOut, status_code=201)
def merge_entries(payload: SplitMergeIn, request: Request, release_matches: bool = False,
                  confirm_token: str | None = None, db: Session = Depends(get_db)):
    """Put existing entries into one new split group (`admin`, or the app's `legacy`; 403 otherwise, before
    the body or anything else is read). Only the group link is written: no amount, date, account, category, rule
    link, e-invoice link or child row changes. 409 `already_grouped`, `not_mergeable`, `statement_matched`,
    `settlement_matched`, `locked_until_cutover`, `retry`. An entry the reconciliation run matched by itself
    answers 409 `matches_unconfirmed` with a preview of the matches that would be released and its
    `confirm_token`. `?release_matches=true&confirm_token=<that code>` is the owner's confirmation: exactly those
    matches are released and the group written in one transaction. A confirmation whose code is missing or is not
    the code of what would be released now writes nothing and answers `matches_unconfirmed` again, with the list
    as it is now, its code and `changed` true."""
    with service_errors():
        fields = payload.model_dump(include=payload.model_fields_set & {"name", "merchant", "description"})
        merged = entry_grouping.merge_entries(db, payload.entry_ids, fields=fields, release_matches=release_matches,
                                              confirm_token=confirm_token)
    db.commit()
    _log_released("merge", merged.released_matches, request)
    return asdict(merged)


@router.get("/{group_id}/release-preview", response_model=SplitReleasePreviewOut)
def release_preview(group_id: int, db: Session = Depends(get_db)):
    """What `POST /splits/{group_id}/release` would do (`read`: any reader, also one the release itself
    refuses with 403), for the confirm dialog: no lock is taken and nothing is written. Read in one snapshot: the
    answer is the group, its members and their matches at one moment. `would_fill` lists the members whose blank
    name / merchant the release would fill; `matches` is None, or the body the release's 409 `matches_unconfirmed`
    carries, `confirm_token` included (the release then needs `?release_matches=true&confirm_token=<that code>`).
    The release's other refusals answer here with the same codes: 404, 409 `group_scheduled`, `not_releasable`,
    `invoice_linked`, `statement_matched`, `settlement_matched`, `locked_until_cutover`."""
    with service_errors():
        return entry_grouping.preview_release(db, group_id)


@owner_post("/{group_id}/release", response_model=SplitReleaseOut)
def release_split(group_id: int, request: Request, release_matches: bool = False,
                  confirm_token: str | None = None, db: Session = Depends(get_db)):
    """Take every member out of a split group and delete the group row (`admin`, or the app's `legacy`; 403
    otherwise, before anything is read); no entry is deleted. On a member it writes `group_id`, and the group's
    name / merchant where the member's own is blank (`filled` lists those; `GET …/release-preview` lists them
    beforehand). The answer is what `POST /splits/merge` needs to undo it. 409 `group_scheduled`, `not_releasable`,
    `statement_matched`, `settlement_matched`, `invoice_linked`, `locked_until_cutover`, `retry`; 409
    `matches_unconfirmed`, `?release_matches=true` and `confirm_token` as on the merge (the code of a release
    also covers the members it would fill)."""
    with service_errors():
        released = entry_grouping.release_group(db, group_id, release_matches=release_matches,
                                                confirm_token=confirm_token)
    db.commit()
    _log_released("release", released.released_matches, request)
    return asdict(released)


@router.put("/{group_id}", response_model=SplitOut)
def put_split(group_id: int, payload: SplitIn, request: Request, drop_children: bool = False,
              confirm_first_reward: bool = False, first_reward_token: str | None = None,
              confirm_token: str | None = None,
              db: Session = Depends(get_db)):
    """A rewritten member's stored fee / discount child the payload does not carry is dropped only with
    `?drop_children=true` (409 `children_unconfirmed`, #396; the parameter needs the admin scope).
    An omitted current member is refused before preparation, locks or writes with 409 `members_unconfirmed`:
    JSON detail lists each member's id, date, account, signed amount, name and fee / discount children, plus a
    `confirm_token`. Resend the identical body with `?confirm_token=<that code>` to delete exactly that list.
    A stale or wrong code returns the same 409 with the current list and writes nothing, even when it is empty.
    Confirmation requires `admin` or `legacy` (403 `scope` otherwise). Group lookup, `group_scheduled`, cardinality
    and `member_locked` precede the deletion preview; protected members cannot be confirmed away. The preview is
    checked again under the locks. This does not change `children_unconfirmed` for retained members.

    `?confirm_first_reward=true` (#585; admin scope): confirms creating the first engine accrual for a linked rule
    on a MOZE-era member (409 `first_reward_unconfirmed`); send the preview's `first_reward_token` too.
    Member deletion confirmation comes first, before preparation or locks; its `confirm_token` remains valid
    when adding `first_reward_token`. A reward 409 writes nothing; the final resend carries both tokens.

    An existing member sent in the full form keeps every omitted optional field (`entry_date`, `entry_time`,
    `posted_date`, `project_id`, `name`, `merchant`, `description`, `category_id`, `counterparty_id`,
    `invoice_number`, `invoice_random`, `reward_rule_ids`, `tags`, and the amount group when none of the four
    amount/FX fields is sent) from its stored row regardless of group-level values; `null` (and `[]` for lists)
    clears where allowed (`posted_date: null` resets to `entry_date`). Group-level `entry_date`, `entry_time`,
    `posted_date`, `project_id` and `tags` are defaults for new members only (a new member also gets the card's
    basic rule). Group `name`, `merchant` and `description` keep their stored group values when omitted, clear on
    `null` and replace on a sent value. A kept value a member no longer fits answers 422 `members.{i}.{field}`
    and nothing is written."""
    require_admin_to_confirm(request, drop_children or confirm_token is not None)
    require_admin_to_confirm(request, confirm_first_reward)
    with service_errors(), reward_engine.first_reward_confirmation(
        db, path=request.url.path, payload=payload.model_dump(mode="json", exclude_unset=True),
        confirmed=confirm_first_reward, first_reward_token=first_reward_token,
        drop_children=drop_children,
    ):
        payload, inferred = split_service.with_default_split_reward_rules(db, payload)
        with entry_write_service.default_rules_confirmed(db, inferred):
            result = split_service.update_split(db, group_id, payload, drop_children=drop_children,
                                                confirm_first_reward=confirm_first_reward, keep_omitted=True,
                                                confirm_token=confirm_token)
        skipped = entry_write_service.skipped_split_defaults(db, inferred)
    db.commit()
    return {**result.out(), "default_rules_skipped": skipped}


@router.delete("/{group_id}", status_code=204)
def remove_split(group_id: int, db: Session = Depends(get_db)):
    with service_errors():
        split_service.delete_split(db, group_id)
    db.commit()
    return Response(status_code=204)
