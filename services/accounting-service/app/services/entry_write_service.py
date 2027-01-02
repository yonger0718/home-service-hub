"""Manual entry writes: validation, FX resolution, fee/discount children and rule links (design D19–D21).

Services never commit; routers commit after a successful call. `prepare_entry` runs every check and the FX
lookup before anything is written, so a multi-entry write (split) inserts all of its rows or none.
"""

import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Collection, Iterable

from pydantic import BaseModel

from sqlalchemy import and_, delete, func, inspect, or_, select, update
from sqlalchemy.orm import Session

from ..models import (
    MOZE_SOURCES, Account, Category, Counterparty, EntryGroup, EntryRewardRule, LedgerEntry, Project, RewardRule,
)
from ..models.einvoice import Einvoice, EinvoiceLink
from ..models.statements import StatementCoverage
from ..schemas.writes import (
    EDITABLE_KINDS, MAX_ABS_AMOUNT, BalanceAdjustmentIn, ChildIn, EntryIn, EntryUpdateIn, SplitMemberIn, TransferIn,
)
from . import category_keys, coverage_service, fx_rate_service, ledger_service, reward_engine
from . import schedule_entry_hooks
from .edit_lock import assert_editable
from .errors import RETRY, CodedConflictError, ConflictError, NotFoundError, ValidationError  # noqa: F401  (ValidationError re-exported)
from .moze_import_service import SYSTEM_CATEGORY_NAMES

AMOUNT_QUANTUM = Decimal("0.0001")
RATE_QUANTUM = fx_rate_service.RATE_QUANTUM
SIGN_BY_KIND = {"expense": -1, "receivable": -1, "income": 1, "payable": 1}
assert set(EDITABLE_KINDS) == set(SIGN_BY_KIND), "every editable kind needs a sign rule"
COUNTERPARTY_KINDS = ("receivable", "payable")
CHILD_DEFAULT_NAMES = {"fee": "手續費", "discount": "折扣"}
FX_FEE_CHILD_NAME = "國外交易手續費"
WHOLE_UNIT_CURRENCIES = ("TWD", "JPY")
_ROUNDING = {"round": ROUND_HALF_UP, "floor": ROUND_FLOOR, "ceil": ROUND_CEILING}


@dataclass(frozen=True)
class FxResult:
    amount: Decimal
    original_amount: Decimal | None
    original_currency: str | None
    fx_rate: Decimal | None
    fx_source: str | None
    rate_date: date | None = None  # fx_api only: the release the rate comes from (may precede entry_date)


@dataclass(frozen=True)
class PreparedEntry:
    payload: EntryIn
    account: Account
    fx: FxResult
    posted_date: date


def signed(kind: str, unsigned: Decimal) -> Decimal:
    """expense/receivable → negative; income/payable → positive."""
    if kind not in SIGN_BY_KIND:
        raise ValueError(f"no sign rule for kind {kind!r}")
    return unsigned if SIGN_BY_KIND[kind] > 0 else -unsigned


def display_quantum(currency: str) -> Decimal:
    """Smallest displayed unit: whole units for TWD and JPY, cents otherwise."""
    return Decimal("1") if currency in WHOLE_UNIT_CURRENCIES else Decimal("0.01")


def _round_amount(value: Decimal) -> Decimal:
    return value.quantize(AMOUNT_QUANTUM, rounding=ROUND_HALF_UP)


def proposed_fx_fee(account, amount: Decimal) -> Decimal | None:
    """|amount| × fx_fee_pct / 100, rounded per fx_fee_rounding to the display unit; None without a pct."""
    if account.fx_fee_pct is None:
        return None
    raw = abs(Decimal(amount)) * Decimal(account.fx_fee_pct) / Decimal(100)
    rounding = account.fx_fee_rounding or "keep"
    if rounding == "keep":
        return _round_amount(raw)
    return raw.quantize(display_quantum(account.currency), rounding=_ROUNDING[rounding])


def resolve_fx(
    db: Session,
    account: Account,
    *,
    signed_amount: Decimal | None,
    original_amount: Decimal | None,
    original_currency: str | None,
    fx_rate: Decimal | None,
    entry_date: date,
    http_get=None,
) -> FxResult:
    """Amounts arrive signed. Rate precedence: request fx_rate, then amount / original, then the daily cache."""
    if original_currency is None or original_currency == account.currency:
        if signed_amount is None:
            raise ValidationError("amount", "amount is required")
        return FxResult(signed_amount, None, None, None, None)
    if original_amount is None:
        raise ValidationError("original_amount", "original_amount is required with original_currency")
    if fx_rate is not None:
        rate = Decimal(fx_rate).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
        result = FxResult(_round_amount(original_amount * rate), original_amount, original_currency, rate, "manual")
    elif signed_amount is not None:
        rate = (abs(signed_amount) / abs(original_amount)).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
        result = FxResult(signed_amount, original_amount, original_currency, rate, "manual")
    else:
        try:
            quote = fx_rate_service.get_rate(db, entry_date, original_currency, account.currency, http_get)
        except fx_rate_service.FxRateUnavailableError as exc:
            raise ValidationError("fx_rate", f"no rate for {original_currency}→{account.currency}: {exc}") from exc
        result = FxResult(
            _round_amount(original_amount * quote.rate), original_amount, original_currency, quote.rate, "fx_api",
            quote.rate_date,
        )
    if result.amount == 0:
        raise ValidationError("amount", "the converted amount rounds to zero")
    if abs(result.amount) >= MAX_ABS_AMOUNT:
        raise ValidationError("amount", "the converted amount is too large for NUMERIC(20,4)")
    return result


def _require(db: Session, model, row_id: int, field: str, label: str):
    row = db.get(model, row_id)
    if row is None:
        raise ValidationError(field, f"{label} {row_id} not found")
    return row


def check_category(db: Session, category_id: int | None, kind: str) -> Category | None:
    if category_id is None:
        return None
    category = _require(db, Category, category_id, "category_id", "category")
    if category.kind != kind:
        raise ValidationError("category_id", f"category {category_id} is a {category.kind} category, not {kind}")
    return category


def check_project(db: Session, project_id: int | None) -> None:
    if project_id is not None:
        _require(db, Project, project_id, "project_id", "project")


DEFAULT_BASIC_RULE_KINDS = ("expense", "receivable")
BASIC_RULE_AMBIGUOUS = "basic_rule_ambiguous"
DefaultKey = tuple[int, date, int | None]  # (account id, entry date, category id) of a new entry without `reward_rule_ids`


@dataclass(frozen=True)
class DefaultChoice:
    """What the default resolved to for one (account, day, category): either a rule to attach, or a basic rule
    skipped because the entry's category (or its parent) is in that rule's `excluded_category_ids`, or neither."""

    rule_id: int | None
    skipped_rule_id: int | None


DefaultRules = dict[DefaultKey, DefaultChoice]


@dataclass(frozen=True)
class InferredRules:
    """What one request had filled in for it: the default resolved for each (account, day, category), the error-field
    paths of the `reward_rule_ids` this server wrote (`reward_rule_ids`, or `members.{i}.reward_rule_ids` in a split),
    and the skipped paths (`path -> (rule_id, category_id)`). A validation error on one of `fields` is never about
    something the caller sent."""

    chosen: DefaultRules = field(default_factory=dict)
    fields: frozenset[str] = frozenset()
    skipped: dict[str, tuple[int, int]] = field(default_factory=dict)


def resolve_default_rules(db: Session, keys: Iterable[DefaultKey]) -> DefaultRules:
    """The basic rule active on each (account, date, category): `is_basic`, `is_enabled`, the date inside
    starts_on..ends_on, skipped when the entry's category or its parent is in `excluded_category_ids` (#507).
    ONE statement for the rules and ONE for the needed categories' `parent_id`, so all the new entries of one
    request are answered from the same view (two split members with the same card, day and category always get the
    same answer; different categories may differ). An unknown account or unknown category is not excluded here; the
    write path answers its usual 422 later. Two basic rules active on one day (only a race between two rule writes
    can leave that, `basic_rule_overlap` refuses it otherwise) is the 409 `basic_rule_ambiguous`, decided BEFORE
    exclusions are looked at: the caller names the rule itself."""
    wanted = sorted(set(keys), key=lambda k: (k[0], k[1], -1 if k[2] is None else k[2]))
    if not wanted:
        return {}
    rows = db.execute(
        select(
            RewardRule.id,
            RewardRule.account_id,
            RewardRule.starts_on,
            RewardRule.ends_on,
            RewardRule.excluded_category_ids,
        )
        .where(
            RewardRule.account_id.in_(sorted({account_id for account_id, _, _ in wanted})),
            RewardRule.is_basic.is_(True),
            RewardRule.is_enabled.is_(True),
        )
        .order_by(RewardRule.id)
    ).all()
    category_ids = sorted({category_id for _, _, category_id in wanted if category_id is not None})
    parents: dict[int, int | None] = (
        dict(db.execute(select(Category.id, Category.parent_id).where(Category.id.in_(category_ids))).all())
        if category_ids
        else {}
    )
    chosen: DefaultRules = {}
    for account_id, on, category_id in wanted:
        active = [
            row
            for row in rows
            if row.account_id == account_id
            and (row.starts_on is None or row.starts_on <= on)
            and (row.ends_on is None or on <= row.ends_on)
        ]
        if len(active) > 1:
            raise CodedConflictError(
                BASIC_RULE_AMBIGUOUS,
                f"rules {', '.join(str(row.id) for row in active)} are all basic on {on.isoformat()}; send reward_rule_ids",
            )
        if not active:
            chosen[(account_id, on, category_id)] = DefaultChoice(None, None)
            continue
        rule = active[0]
        excluded = set(rule.excluded_category_ids or ())
        is_excluded = (
            category_id is not None
            and category_id in parents
            and (category_id in excluded or (parents[category_id] is not None and parents[category_id] in excluded))
        )
        chosen[(account_id, on, category_id)] = (
            DefaultChoice(None, rule.id) if is_excluded else DefaultChoice(rule.id, None)
        )
    return chosen


def with_default_reward_rules(db: Session, payload: EntryIn) -> tuple[EntryIn, InferredRules]:
    """Fill `reward_rule_ids` with the account's active basic rule when the HTTP body omitted the field (#503) and
    the entry's category is not excluded by that rule (#507), and return what was inferred (or skipped) for
    `default_rules_confirmed` and the response. Called at the HTTP boundary only, so the `EntryIn(...)` built in
    code (schedules, reconciliation) keeps "no field = no rule"."""
    if "reward_rule_ids" in payload.model_fields_set or payload.kind not in DEFAULT_BASIC_RULE_KINDS:
        return payload, InferredRules()
    key = (payload.account_id, payload.entry_date, payload.category_id)
    chosen = resolve_default_rules(db, [key])
    choice = chosen[key]
    if choice.rule_id is None:
        skipped = (
            {"reward_rule_ids": (choice.skipped_rule_id, payload.category_id)}
            if choice.skipped_rule_id is not None and payload.category_id is not None
            else {}
        )
        return payload, InferredRules(chosen, skipped=skipped)
    return (
        payload.model_copy(update={"reward_rule_ids": [choice.rule_id]}),
        InferredRules(chosen, frozenset({"reward_rule_ids"})),
    )


def confirm_default_rules(db: Session, chosen: DefaultRules) -> None:
    """After the write and before the commit: the inferred rules are read before the write path takes any lock, so a
    rule write could have slipped in between (a basic rule demoted, ended, a new one added, or its excluded
    categories changed). Take every inferred rule and every skipped rule FOR SHARE (`reward_engine.share_rules`;
    the accrual path usually holds inferred ones already, and from here to the commit no rule write can change any
    of them), resolve the same keys again and refuse the write with the retryable 409 `retry` when anything moved
    (the chosen rule or the skipped rule of any key). Nothing inferred (every caller sent the field) is a no-op.

    A key that resolved to no rule at all has nothing to hold: a basic rule created or enabled for the card after
    this final read and before the commit is not attached. That read is the cutoff. The result is the one of this
    entry having been written just before that rule write, and a rule write never revisits existing entries."""
    if not chosen:
        return
    watched = sorted(
        {
            rule_id
            for choice in chosen.values()
            for rule_id in (choice.rule_id, choice.skipped_rule_id)
            if rule_id is not None
        }
    )
    if watched:
        reward_engine.share_rules(db, watched)
    if resolve_default_rules(db, chosen) != chosen:
        raise CodedConflictError(RETRY, "a reward rule of the card changed during the write; try again")


def skipped_entry_default(db: Session, inferred: InferredRules) -> dict | None:
    """The `default_rule_skipped` dict for POST /entries, or None when nothing was skipped."""
    hit = inferred.skipped.get("reward_rule_ids")
    if hit is None:
        return None
    rule_id, category_id = hit
    name = db.scalar(select(RewardRule.name).where(RewardRule.id == rule_id))
    return {
        "rule_id": rule_id,
        "rule_name": name,
        "category_id": category_id,
        "reason": "category_excluded",
    }


def skipped_split_defaults(db: Session, inferred: InferredRules) -> list[dict]:
    """The `default_rules_skipped` list for split writes, in request member index order."""
    if not inferred.skipped:
        return []
    items = sorted(
        (int(path.split(".")[1]), rule_id, category_id)
        for path, (rule_id, category_id) in inferred.skipped.items()
    )
    names = dict(
        db.execute(
            select(RewardRule.id, RewardRule.name).where(RewardRule.id.in_(sorted({r for _, r, _ in items})))
        ).all()
    )
    return [
        {
            "index": index,
            "rule_id": rule_id,
            "rule_name": names[rule_id],
            "category_id": category_id,
            "reason": "category_excluded",
        }
        for index, rule_id, category_id in items
    ]


@contextmanager
def default_rules_confirmed(db: Session, inferred: InferredRules):
    """Wrap the write of a request whose defaults were inferred (nothing inferred: this does nothing). The rules are
    read before the write path takes any lock, so a rule write can land in between:

    - before the write validates its links: `check_rules` then refuses the inferred id with a 422 on a
      `reward_rule_ids` field the caller never sent. A validation error on a field this server filled in
      (`inferred.fields`) can only come from such a change, whatever the rules look like by now, and becomes the
      retryable 409 `retry`; an error on any other field, a `reward_rule_ids` the caller did send included, is the
      caller's and passes unchanged.
    - after it: `confirm_default_rules` on the way out."""
    try:
        yield
    except ValidationError as exc:
        if exc.field in inferred.fields:
            raise CodedConflictError(RETRY, "a reward rule of the card changed during the write; try again") from exc
        raise
    confirm_default_rules(db, inferred.chosen)


def attached_rule_ids(db: Session, entry_id: int) -> set[int]:
    """The rule ids the entry is linked to right now."""
    return set(db.scalars(select(EntryRewardRule.rule_id).where(EntryRewardRule.entry_id == entry_id)))


def check_rules(
    db: Session, rule_ids: Iterable[int], account_id: int, on: date, attached: Collection[int] = ()
) -> list[int]:
    """Every rule must belong to the account; a rule not yet in `attached` (the entry's current links) must also
    be enabled on `on`. An existing link survives an edit after an import disabled or expired its rule.
    Returns the ids without duplicates."""
    unique = list(dict.fromkeys(rule_ids))
    if not unique:
        return []
    rules = {rule.id: rule for rule in db.scalars(select(RewardRule).where(RewardRule.id.in_(unique)))}
    for rule_id in unique:
        rule = rules.get(rule_id)
        if rule is None or rule.account_id != account_id:
            raise ValidationError("reward_rule_ids", f"rule {rule_id} does not belong to account {account_id}")
        if rule_id in attached:
            continue
        active = (
            rule.is_enabled
            and (rule.starts_on is None or rule.starts_on <= on)
            and (rule.ends_on is None or on <= rule.ends_on)
        )
        if not active:
            raise ValidationError("reward_rule_ids", f"rule {rule_id} is not enabled on {on.isoformat()}")
    return unique


AMOUNT_GROUP_FIELDS = frozenset({"amount", "original_amount", "original_currency", "fx_rate"})

KEEPABLE_FIELDS = frozenset({
    "reward_rule_ids", "tags",
    "name", "merchant", "description",
    "category_id", "project_id", "counterparty_id",
    "entry_time", "posted_date",
    "invoice_number", "invoice_random",
})

# Existing full split members keep every optional field including entry_date, entry_time, posted_date and project_id.
SPLIT_MEMBER_KEEPABLE_FIELDS = KEEPABLE_FIELDS | {"entry_date"}

# Transfers keep out_amount required and in_amount with its existing meaning (not keepable).
TRANSFER_KEEPABLE_FIELDS = frozenset({
    "reward_rule_ids", "tags",
    "name", "merchant", "description",
    "category_id", "project_id",
    "entry_time", "posted_date",
})


@dataclass(frozen=True)
class StoredFxSnapshot:
    """Stored amount and FX columns of one entry row: keeps the amount group intact when omitted and verifies
    nothing moved before the locks on split writes."""

    amount: Decimal
    currency: str
    original_amount: Decimal | None
    original_currency: str | None
    fx_rate: Decimal | None
    fx_source: str | None


def entry_fx_snapshot(entry: LedgerEntry) -> StoredFxSnapshot:
    return StoredFxSnapshot(
        amount=Decimal(entry.amount),
        currency=entry.currency,
        original_amount=None if entry.original_amount is None else Decimal(entry.original_amount),
        original_currency=entry.original_currency,
        fx_rate=None if entry.fx_rate is None else Decimal(entry.fx_rate),
        fx_source=entry.fx_source,
    )


def kept_fx_for_account(snapshot: StoredFxSnapshot, account: Account, kind: str) -> FxResult:
    """Keep the stored amount and FX triple (re-signed for `kind`). Refuses an account currency change because the
    stored amount / FX triple was priced in `snapshot.currency`."""
    if account.currency != snapshot.currency:
        if snapshot.original_currency is not None:
            raise ValidationError(
                "amount",
                f"stored FX ({snapshot.original_currency}→{snapshot.currency}) does not fit account currency {account.currency}",
            )
        raise ValidationError("amount", f"stored amount is in {snapshot.currency}, not {account.currency}")
    return FxResult(
        amount=signed(kind, abs(snapshot.amount)),
        original_amount=None if snapshot.original_amount is None else signed(kind, abs(snapshot.original_amount)),
        original_currency=snapshot.original_currency,
        fx_rate=snapshot.fx_rate,
        fx_source=snapshot.fx_source,
    )


def omitted_keepable(payload: BaseModel) -> frozenset[str]:
    """The optional fields an update's HTTP body did not send whose stored value stays. Sent, `null` and `[]`
    included, the value replaces the stored one.

    - Entry (`EntryUpdateIn`): `KEEPABLE_FIELDS`, plus all four of `AMOUNT_GROUP_FIELDS` when none of the four
      was sent (if any one was sent, none of the four is kept).
    - Existing split member (`SplitMemberIn`): `SPLIT_MEMBER_KEEPABLE_FIELDS` (`KEEPABLE_FIELDS` plus `entry_date`;
      omitted `entry_date`, `entry_time`, `posted_date` and `project_id` keep the member's stored values instead of
      inheriting from the group), plus `AMOUNT_GROUP_FIELDS` when none of the four was sent.
    - Transfer (`TransferIn`): `TRANSFER_KEEPABLE_FIELDS` (`out_amount` stays required; `in_amount` is not kept).

    Called at the HTTP boundary only. A payload built in code has set only what its constructor was given, and for
    such a caller a field left out keeps meaning its default."""
    sent = payload.model_fields_set
    if isinstance(payload, TransferIn):
        return TRANSFER_KEEPABLE_FIELDS - sent
    if isinstance(payload, SplitMemberIn):
        kept = SPLIT_MEMBER_KEEPABLE_FIELDS - sent
    else:
        kept = KEEPABLE_FIELDS - sent
    if sent.isdisjoint(AMOUNT_GROUP_FIELDS):
        kept = kept | AMOUNT_GROUP_FIELDS
    return kept


@contextmanager
def kept_fields_checked(kept: Collection[str]):
    """Around validation of an update that keeps omitted stored fields (`kept`): a kept value the update no longer
    fits (a rule link of another account, a category of another kind, a counterparty on a kind that forbids it, a
    kept amount / FX triple on an account of another currency) is the caller's to decide, never dropped silently.
    The 422 keeps its field and says the field was not sent so the stored value would be kept, and to send it
    (or `null` / `[]` to clear); nothing has been written."""
    try:
        yield
    except ValidationError as exc:
        if exc.field not in kept:
            raise
        if exc.field == "reward_rule_ids":
            raise ValidationError(
                exc.field,
                f"{exc.message}; reward_rule_ids was not sent, so the stored rule links would be kept: "
                "send reward_rule_ids with the links this entry should have ([] for none)",
            ) from exc
        if exc.field in AMOUNT_GROUP_FIELDS:
            raise ValidationError(
                exc.field,
                f"{exc.message}; amount and FX fields were not sent, so the stored values would be kept: "
                "send amount (and original_amount / original_currency / fx_rate if foreign, or null to clear)",
            ) from exc
        raise ValidationError(
            exc.field,
            f"{exc.message}; {exc.field} was not sent, so the stored value would be kept: "
            f"send {exc.field} with the value this entry should have (or null to clear)",
        ) from exc


@contextmanager
def kept_rules_checked(kept: Collection[str], field: str = "reward_rule_ids"):
    """Narrow wrapper for `reward_rule_ids` validation when kept links no longer fit the update."""
    try:
        yield
    except ValidationError as exc:
        if "reward_rule_ids" not in kept or exc.field != field:
            raise
        raise ValidationError(
            exc.field,
            f"{exc.message}; reward_rule_ids was not sent, so the stored rule links would be kept: "
            "send reward_rule_ids with the links this entry should have ([] for none)",
        ) from exc


def _kept_entry_updates(entry: LedgerEntry, keep: Collection[str], attached: Collection[int]) -> dict:
    """Stored values of `entry` for every individual field in `keep` (`AMOUNT_GROUP_FIELDS` handled separately)."""
    kept: dict = {}
    for attr in keep:
        if attr in AMOUNT_GROUP_FIELDS:
            continue
        if attr == "tags":
            kept["tags"] = list(entry.tags or [])
        elif attr == "reward_rule_ids":
            kept["reward_rule_ids"] = sorted(attached)
        else:
            kept[attr] = getattr(entry, attr)
    return kept


def with_kept_fields(
    db: Session,
    entry: LedgerEntry,
    payload: EntryIn,
    account: Account,
    fx: FxResult | None,
    keep: Collection[str],
) -> PreparedEntry:
    """Build `PreparedEntry` under `entry`'s FOR UPDATE lock, substituting the locked row's stored value for every
    field in `keep` (`omitted_keepable`). Checks linked-original immutability and validates every field against
    the effective payload: a kept value that no longer fits answers 422 on that field (via `kept_fields_checked`)
    before anything is written. When `fx` is None (the amount group was kept), keeps the locked row's amount and
    FX triple via `kept_fx_for_account`."""
    keep_set = frozenset(keep)
    attached = attached_rule_ids(db, entry.id)
    kept = _kept_entry_updates(entry, keep_set, attached)
    effective = payload.model_copy(update=kept) if kept else payload
    resolved_fx = _check_linked_original(db, entry, effective, account, fx)
    with kept_fields_checked(keep_set):
        if resolved_fx is None:
            resolved_fx = kept_fx_for_account(entry_fx_snapshot(entry), account, effective.kind)
        _check_counterparty(db, effective.kind, effective.counterparty_id)
        check_category(db, effective.category_id, effective.kind)
        check_project(db, effective.project_id)
        check_rules(db, effective.reward_rule_ids, account.id, effective.entry_date, attached)
    return PreparedEntry(effective, account, resolved_fx, effective.posted_date or effective.entry_date)


def _check_counterparty(db: Session, kind: str, counterparty_id: int | None) -> None:
    if kind in COUNTERPARTY_KINDS:
        if counterparty_id is None:
            raise ValidationError("counterparty_id", "required for receivable and payable entries")
        _require(db, Counterparty, counterparty_id, "counterparty_id", "counterparty")
    elif counterparty_id is not None:
        raise ValidationError("counterparty_id", "only receivable and payable entries have a counterparty")


def prepare_entry(
    db: Session,
    payload: EntryIn,
    *,
    http_get=None,
    attached_rules: Collection[int] = (),
    kept_fx: StoredFxSnapshot | None = None,
) -> PreparedEntry:
    """Validate one entry payload and resolve its FX without writing anything. `attached_rules`: the rule ids
    the edited entry already links (check_rules). `kept_fx`: when the amount group was omitted on an update, keep
    the stored amount and FX triple (re-signed for `payload.kind`, refusing a currency change) instead of calling
    `resolve_fx`."""
    account = _require(db, Account, payload.account_id, "account_id", "account")
    _check_counterparty(db, payload.kind, payload.counterparty_id)
    check_category(db, payload.category_id, payload.kind)
    check_project(db, payload.project_id)
    check_rules(db, payload.reward_rule_ids, account.id, payload.entry_date, attached_rules)
    if kept_fx is not None:
        fx = kept_fx_for_account(kept_fx, account, payload.kind)
    else:
        fx = resolve_fx(
            db,
            account,
            signed_amount=None if payload.amount is None else signed(payload.kind, payload.amount),
            original_amount=None if payload.original_amount is None else signed(payload.kind, payload.original_amount),
            original_currency=payload.original_currency,
            fx_rate=payload.fx_rate,
            entry_date=payload.entry_date,
            http_get=http_get,
        )
    return PreparedEntry(payload, account, fx, payload.posted_date or payload.entry_date)


def _apply(entry: LedgerEntry, prepared: PreparedEntry, source: str = "manual") -> None:
    payload, account, fx = prepared.payload, prepared.account, prepared.fx
    entry.account_id = account.id
    entry.currency = account.currency
    entry.kind = payload.kind
    entry.amount = fx.amount
    entry.original_amount = fx.original_amount
    entry.original_currency = fx.original_currency
    entry.fx_rate = fx.fx_rate
    entry.fx_source = fx.fx_source
    entry.entry_date = payload.entry_date
    entry.entry_time = payload.entry_time
    entry.posted_date = prepared.posted_date
    entry.category_id = payload.category_id
    entry.project_id = payload.project_id
    entry.name = payload.name
    entry.merchant = payload.merchant
    entry.counterparty_id = payload.counterparty_id
    entry.is_settlement = False  # manual receivable / payable rows carry the sign of their kind; only settle() sets it
    entry.description = payload.description
    entry.tags = list(payload.tags)
    entry.invoice_number = payload.invoice_number
    entry.invoice_random = payload.invoice_random
    entry.needs_review = False
    entry.review_reason = None  # reward_engine.after_write sets or restores `reward_posted` (spec 5.1)
    entry.source = source


def system_category_id(db: Session, kind: str) -> int:
    """The single fixed category of a system kind (fee, discount, reward, interest, balance_adjustment)."""
    return _fixed_category_id(db, kind, SYSTEM_CATEGORY_NAMES[kind])


def _fixed_category_id(db: Session, kind: str, name: str) -> int:
    """The top-level category (kind, name), created on demand under its key lock (`category_keys`, #291): a
    barrier holder never waits on another transaction creating it (409 `retry`)."""
    query = select(Category.id).where(Category.kind == kind, Category.parent_id.is_(None), Category.name == name)
    category_id = db.scalar(query)
    if category_id is None:
        category_keys.lock_category_key(db, kind, None, name)
        category_id = db.scalar(query)  # committed by the writer the lock waited for
    if category_id is None:
        category = Category(kind=kind, name=name)
        db.add(category)
        db.flush()
        category_id = category.id
    return category_id


STATEMENT_SOURCE = "statement"  # entries booked by a reconciliation action (stand-ins, system entries)
BACKFILL_CATEGORY_NAME = "對帳待分類"
BACKFILL_KINDS = ("expense", "income")


def backfill_category_id(db: Session, kind: str) -> int:
    """R6b.1: the fixed top-level category a backfilled stand-in is booked under, one per kind, created on demand."""
    if kind not in BACKFILL_KINDS:
        raise KeyError(kind)
    return _fixed_category_id(db, kind, BACKFILL_CATEGORY_NAME)


def write_children(
    db: Session, parent: LedgerEntry, fee: ChildIn | None, discount: ChildIn | None, *, source: str = "manual"
) -> None:
    """Fee stored negative, discount positive; same account, date, time, posting date and source as the parent."""
    for kind, child in (("fee", fee), ("discount", discount)):
        if child is None:
            continue
        db.add(
            LedgerEntry(
                account_id=parent.account_id,
                currency=parent.currency,
                kind=kind,
                amount=-child.amount if kind == "fee" else child.amount,
                entry_date=parent.entry_date,
                entry_time=parent.entry_time,
                posted_date=parent.posted_date,
                category_id=system_category_id(db, kind),
                name=child.name or CHILD_DEFAULT_NAMES[kind],
                parent_entry_id=parent.id,
                source=source,
            )
        )
    db.flush()


_CHILD_FOLLOWS_PARENT = ("account_id", "currency", "entry_date", "entry_time", "posted_date")


def child_name(kind: str, child: ChildIn, stored_name: str | None = None) -> str:
    """The name a payload child ends up with: its own, else the stored child's (a nameless edit keeps it — 國外交易手續費
    is how attach_fee and the fee proposal recognise the FX fee child), else the kind's default. `stored_name`: the
    lowest-id stored child of that kind, None when there is none."""
    return child.name or stored_name or CHILD_DEFAULT_NAMES[kind]


def stored_child_names(db: Session, parent_id: int) -> dict[str, str | None]:
    """kind → the name of the lowest-id child of that kind (`child_name`'s `stored_name`)."""
    names: dict[str, str | None] = {}
    for kind, name in db.execute(select(LedgerEntry.kind, LedgerEntry.name)
                                 .where(LedgerEntry.parent_entry_id == parent_id).order_by(LedgerEntry.id)):
        names.setdefault(kind, name)
    return names


def sync_children(
    db: Session, parent: LedgerEntry, fee: ChildIn | None, discount: ChildIn | None, *, source: str = "manual",
    drop_children: bool = False,
) -> None:
    """Reconcile the parent's fee / discount children with the payload by kind instead of delete + insert (issue
    #313), so a statement claim on an unchanged child survives an edit of the parent. Per kind: no payload → delete
    the stored children; none stored → `write_children`; one stored → update it in place (amount, name — a payload
    without a name keeps the stored one — and the parent's account / currency / dates); several stored (the SPA
    sends them back as one value: their total and the first one's name) → leave them alone when the total matches,
    renaming the first if the name differs, else replace them with one row. A child row is written, and takes
    `source`, only when a column changes; a structural change (amount, date, account) then releases its claim at the
    next sweep like any edited covered entry. Any other child kind is deleted, as before. Flushes, never commits.

    #396: a stored child whose kind the payload does not carry is a drop, and a drop needs `drop_children` (the
    caller's `?drop_children=true`); without it nothing is written and `children_unconfirmed` is raised. A kind the
    payload carries is never a drop, also when several stored rows become one."""
    stored = list(db.scalars(select(LedgerEntry).where(LedgerEntry.parent_entry_id == parent.id)
                             .order_by(LedgerEntry.id)))
    wanted = {"fee": fee, "discount": discount}
    dropped = [c for c in stored if wanted.get(c.kind) is None]
    if dropped and not drop_children:
        listed = ", ".join(f"entry {c.id} ({c.kind}) of entry {parent.id}" for c in dropped)
        raise CodedConflictError(
            CHILDREN_UNCONFIRMED,
            f"updating entry {parent.id} would delete {listed}; send the fee / discount back, or the owner "
            "confirms the drop in the app")
    doomed = [c.id for c in stored if c.kind not in wanted]
    new_fee = new_discount = None
    for kind, child in wanted.items():
        rows = [c for c in stored if c.kind == kind]
        if child is None:
            doomed += [c.id for c in rows]
            continue
        if not rows:
            new_fee, new_discount = (child, new_discount) if kind == "fee" else (new_fee, child)
            continue
        amount = -child.amount if kind == "fee" else child.amount
        name = child_name(kind, child, rows[0].name)
        if len(rows) > 1:
            if sum((c.amount for c in rows), Decimal(0)) != amount:
                doomed += [c.id for c in rows]
                named = child.model_copy(update={"name": name})
                new_fee, new_discount = (named, new_discount) if kind == "fee" else (new_fee, named)
                continue
            changes = {"name": name}
            targets = rows[:1]
        else:
            changes = {"amount": amount, "name": name}
            targets = rows
        for row in rows:
            for attr in _CHILD_FOLLOWS_PARENT:
                _set_if_changed(row, attr, getattr(parent, attr), source)
        for row in targets:
            for attr, value in changes.items():
                _set_if_changed(row, attr, value, source)
    if doomed:
        db.execute(delete(LedgerEntry).where(LedgerEntry.id.in_(doomed)))
    db.flush()
    if new_fee is not None or new_discount is not None:
        write_children(db, parent, new_fee, new_discount, source=source)


def _set_if_changed(row: LedgerEntry, attr: str, value, source: str) -> None:
    if getattr(row, attr) != value:
        setattr(row, attr, value)
        row.source = source


MOZE_REWARD_BOOKED = "moze_reward_booked"  # 409: the write would unlink a rule MOZE already booked a reward for (#509)
MOZE_REWARD_UNCONFIRMED = "moze_reward_unconfirmed"  # 409: the preview of a MOZE-era reward row's delete (#509)
REWARD_NOT_DELETABLE = "reward_not_deletable"  # 409: a reward row without an accrual that the delete never takes
REWARD_NOT_ALONE = "reward_not_alone"  # 409: the delete would take a reward row together with other rows (#509)
NOT_MOZE_REWARD = "not_moze_reward"  # 409: the delete preview was asked for a row that is no MOZE-era reward row


def write_rule_links(db: Session, entry_id: int, rule_ids: Iterable[int]) -> None:
    """Replace the entry's rule links: the one place a link is written (entry and split member updates, the
    link-only PUT, both transfer legs and every insert go through it).

    #509: a link that goes away is refused with 409 `moze_reward_booked` while the entry still has a MOZE-era
    reward row (no accrual) booked under that rule. The engine skips a rule only where such a row exists for the
    same (purchase, rule) (`reward_engine._has_moze_reward`); once the link moves to another rule the engine prices
    the purchase again under the new one and the reward is booked twice. The owner deletes the old reward row
    first (`DELETE /entries/{id}?moze_reward=true`). Unchanged links, an added rule and the removal of a rule
    without such a row pass. Raised before anything of the link set is written; the caller's request rolls back."""
    wanted = list(dict.fromkeys(rule_ids))
    removed = attached_rule_ids(db, entry_id) - set(wanted)
    booked = reward_engine.moze_rewards(db, entry_id, removed) if removed else []
    if booked:
        raise CodedConflictError(MOZE_REWARD_BOOKED, json.dumps(
            {"rewards": [{"entry_id": reward_id, "rule_id": rule_id} for reward_id, rule_id in booked]}))
    db.execute(delete(EntryRewardRule).where(EntryRewardRule.entry_id == entry_id))
    for rule_id in wanted:
        db.add(EntryRewardRule(entry_id=entry_id, rule_id=rule_id))
    db.flush()


def remember_defaults(db: Session, category_id: int | None, account_id: int, project_id: int | None) -> None:
    """The category keeps the account and project last used with it (entry form defaults)."""
    if category_id is None:
        return
    category = db.get(Category, category_id)
    if category is not None:
        category.default_account_id = account_id
        category.default_project_id = project_id


def remember_all_defaults(db: Session, prepared: Iterable[PreparedEntry]) -> None:
    """remember_defaults for several entries (a split), the last entry per category winning, applied and flushed
    in ascending category id order: two concurrent splits whose members use the same categories in opposite
    order then take the category row locks in the same order instead of deadlocking (final review finding 12)."""
    latest: dict[int, tuple[int, int | None]] = {}
    for item in prepared:
        if item.payload.category_id is not None:
            latest[item.payload.category_id] = (item.account.id, item.payload.project_id)
    for category_id in sorted(latest):
        remember_defaults(db, category_id, *latest[category_id])
        db.flush()


def insert_prepared(
    db: Session,
    prepared: PreparedEntry,
    *,
    group_id: int | None = None,
    remember: bool = True,
    source: str = "manual",
) -> int:
    """Insert one prepared entry with its children and rule links; `remember=False` leaves the category defaults
    alone (a split remembers them all at once; a schedule never moves them, D31). `source='schedule'` only from
    schedule_posting."""
    entry = LedgerEntry(group_id=group_id)
    _apply(entry, prepared, source)
    db.add(entry)
    db.flush()
    write_children(db, entry, prepared.payload.fee, prepared.payload.discount, source=source)
    write_rule_links(db, entry.id, prepared.payload.reward_rule_ids)
    reward_engine.after_write(db, entry, before_key=None, before_project_id=None, before_flag=(False, None))
    if remember:
        remember_defaults(db, prepared.payload.category_id, prepared.account.id, prepared.payload.project_id)
    return entry.id


def _stored_snapshot(entry: LedgerEntry) -> dict:
    """`coverage_service.snapshot_entry` of the row as loaded: a column the caller already changed in memory reads
    its loaded value (convert_to_split sets the anchor's group_id before it rewrites the anchor here)."""
    state = inspect(entry)
    stored = LedgerEntry()
    for attr in state.mapper.column_attrs:
        history = state.attrs[attr.key].history
        setattr(stored, attr.key, history.deleted[0] if history.deleted else getattr(entry, attr.key))
    return coverage_service.snapshot_entry(stored)


def apply_prepared_update(db: Session, entry: LedgerEntry, prepared: PreparedEntry, *,
                          drop_children: bool = False, confirm_first_reward: bool = False) -> None:
    """Rewrite an editable entry the caller holds FOR UPDATE: columns, fee / discount children (`sync_children`:
    unchanged children keep their row and statement claim, #313) and rule links.
    Reward ledger rows point at the entry through reward_source_entry_id, not parent_entry_id, so they stay. A
    posted period's entry stays a schedule row; any other edit makes the entry the owner's (`manual`), except a
    cosmetic edit of a statement-booked entry (a stand-in, R6b.0/R6b.5, PR #76 review M1): when the stored row and
    the update agree on every `coverage_service.STRUCTURAL_KEYS` key and the entry has no fee / discount child
    before or after, it keeps `source='statement'`, so a categorised stand-in stays replaceable. A structural edit
    still flips it to `manual` (the replacement then refuses `stand_in_changed`). `drop_children`: see
    `sync_children` (#396)."""
    payload = prepared.payload
    before_key = reward_engine.financial_key(entry, attached_rule_ids(db, entry.id))
    before_project_id, before_flag = entry.project_id, (entry.needs_review, entry.review_reason)
    statement_booked = entry.source == STATEMENT_SOURCE
    before = _stored_snapshot(entry) if statement_booked else None
    had_children = statement_booked and db.scalar(
        select(LedgerEntry.id).where(LedgerEntry.parent_entry_id == entry.id).limit(1)) is not None
    source = "schedule" if entry.source == "schedule" else "manual"
    _apply(entry, prepared, source)
    if statement_booked and not had_children and payload.fee is None and payload.discount is None \
            and not coverage_service.structurally_changed(before, entry):
        source = entry.source = STATEMENT_SOURCE
    sync_children(db, entry, payload.fee, payload.discount, source=source, drop_children=drop_children)
    write_rule_links(db, entry.id, payload.reward_rule_ids)
    reward_engine.after_write(db, entry, before_key=before_key, before_project_id=before_project_id,
                              before_flag=before_flag, confirm_first_reward=confirm_first_reward)


def create_entry(db: Session, payload: EntryIn, *, http_get=None) -> int:
    return insert_prepared(db, prepare_entry(db, payload, http_get=http_get))


def get_entry(db: Session, entry_id: int) -> LedgerEntry:
    entry = db.get(LedgerEntry, entry_id)
    if entry is None:
        raise NotFoundError(f"entry {entry_id} not found")
    return entry


def locked_entry(db: Session, entry_id: int) -> LedgerEntry:
    """Load the entry with SELECT … FOR UPDATE inside the request transaction (PUT, DELETE, settle, refund).

    A concurrent writer on the same entry blocks here until the first transaction commits, then reads the
    committed rows (READ COMMITTED takes a fresh snapshot per statement), so a settlement / refund check and the
    write it guards can never interleave with another request's. Never call anything that commits the session
    (fx_rate_service.get_rate does when it fetches) after this: the commit releases the lock.
    """
    entry = db.execute(
        select(LedgerEntry).where(LedgerEntry.id == entry_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if entry is None:
        raise NotFoundError(f"entry {entry_id} not found")
    return entry


# Lock order (design D32), every write path: the shared import advisory key (schedule paths:
# schedule_locks.take_import_key_shared) → the schedule_definition row (FOR SHARE when posting or acting on one
# instance, FOR UPDATE when editing the definition) → schedule_instance row(s) (FOR UPDATE, ascending id) → the
# entry_group row(s) (lock_group, ascending id) → the target entries together with their transfer legs, in ONE
# statement ordered by ascending id (locked_with_legs; locked_entry for a single target, e.g. a schedule's loan) →
# nothing else. No path that holds an entry or group lock ever locks a schedule row: delete_entry / delete_split read
# the posted instance listing the entry without a lock, then take the key, the definition and the instance
# (schedule_entry_hooks.lock_for_entry_delete), re-check, and only then lock groups and entries. The backup importer
# holds the import key exclusively and locks every schedule definition, then every instance (ascending id), before it
# deletes any entry. Taking the group last (after a member) deadlocks against a split PUT that holds the group and
# waits for that member (plan review round 5); locking the target first and its other leg in a second statement
# deadlocks two concurrent deletes of a transfer's two legs (Task 12 review).
# The account row is a separate lock class taken only by create_balance_adjustment (account FOR UPDATE, then the
# balance read and the insert of a new entry); it is taken before any entry lock and no path that holds an entry
# or group lock ever locks an account row, so it cannot invert the order above. Entry inserts do take implicit
# foreign-key share locks on the account row, which this exclusive lock serialises with; that is harmless because
# the adjustment path takes no entry lock afterwards.


def locked_with_legs(db: Session, entry_id: int, transfer_group_id, also_ids: Iterable[int] = ()) -> list[LedgerEntry]:
    """The entry plus, when transfer_group_id is set, every top-level leg of that transfer, plus `also_ids` (the
    other members of the split groups a delete may dissolve), locked with ONE SELECT … FOR UPDATE ordered by
    ascending id, so two writers on different legs of one transfer, or on members of one split, take the row locks
    in the same order. Rows deleted by a transaction this one waited on are skipped (READ COMMITTED)."""
    condition = LedgerEntry.id.in_([entry_id, *also_ids])
    if transfer_group_id is not None:
        condition = or_(
            condition,
            and_(LedgerEntry.transfer_group_id == transfer_group_id, LedgerEntry.parent_entry_id.is_(None)),
        )
    return list(
        db.scalars(
            select(LedgerEntry)
            .where(condition)
            .order_by(LedgerEntry.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def lock_group(db: Session, group_id: int, *, nowait: bool = False) -> EntryGroup | None:
    """The entry_group row, SELECT … FOR UPDATE; None when it is gone. Shared with split_service so both paths
    take the group lock through one function and in one order. `nowait`: FOR UPDATE NOWAIT (reconcile, which must
    never wait on a ledger row lock)."""
    return db.execute(
        select(EntryGroup)
        .where(EntryGroup.id == group_id)
        .with_for_update(nowait=nowait)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def assert_entry_editable(db: Session, entry: LedgerEntry) -> None:
    """The cutover lock on the entry itself and, for a group member, on its group and every member."""
    assert_editable(entry)
    if entry.group_id is not None:
        group = db.get(EntryGroup, entry.group_id)
        if group is not None:
            assert_editable(group)


def has_settlements_or_refunds(db: Session, entry_id: int) -> bool:
    """True while another entry settles or refunds this one (its settled_by / refunded_by is non-empty)."""
    dependant = db.scalar(
        select(LedgerEntry.id)
        .where((LedgerEntry.settles_entry_id == entry_id) | (LedgerEntry.refunds_entry_id == entry_id))
        .limit(1)
    )
    return dependant is not None


def _check_linked_original(
    db: Session, entry: LedgerEntry, payload: EntryIn, account: Account, fx: FxResult | None
) -> FxResult | None:
    """A settled or refunded original keeps kind, account, counterparty, currency and amount; other fields stay
    editable. Call it with `entry` loaded by `locked_entry`, so no settle / refund can commit in between.
    When `fx` is None (amount group kept), resolves it after kind/account/currency pass so a forbidden kind or
    account change reports that field first."""
    if not has_settlements_or_refunds(db, entry.id):
        return fx
    for field_name, old, new in (
        ("kind", entry.kind, payload.kind),
        ("account_id", entry.account_id, account.id),
        ("counterparty_id", entry.counterparty_id, payload.counterparty_id),
        ("currency", entry.currency, account.currency),
    ):
        if old != new:
            raise ValidationError(
                field_name,
                f"{field_name} cannot change while settlements or refunds point at this entry; delete them first",
            )
    resolved = kept_fx_for_account(entry_fx_snapshot(entry), account, payload.kind) if fx is None else fx
    if Decimal(entry.amount) != resolved.amount:
        raise ValidationError(
            "amount",
            "amount cannot change while settlements or refunds point at this entry; delete them first",
        )
    return resolved


def _assert_form_kind(entry: LedgerEntry) -> None:
    """The entry is one the entry form owns: not a refund, not a settlement, an editable kind, not a child."""
    if entry.kind == "refund":
        raise ValidationError("kind", "refund entries are edited by deleting and re-refunding")
    if entry.is_settlement:
        raise ValidationError("kind", "settlement entries are edited by deleting and re-settling")
    if entry.kind not in EDITABLE_KINDS or entry.parent_entry_id is not None:
        raise ValidationError("kind", f"{entry.kind} entries are not edited through this endpoint")


def update_entry(db: Session, entry_id: int, payload: EntryUpdateIn, *, http_get=None,
                 drop_children: bool = False, confirm_first_reward: bool = False, keep: Collection[str] = ()) -> None:
    """Settlement entries (`is_settlement`, with or without a settles_entry_id: the link is NULL after the
    original was deleted and imported collections may never have had one) and refund entries are never re-signed
    here: `signed(kind, amount)` would flip a +200 collection to −200. They are edited by deleting and
    re-settling / re-refunding.

    Order: when the caller sent any amount / FX field, `resolve_fx` runs before the lock because
    `fx_rate_service.get_rate` commits the session when it fetches and caches a daily rate, which would release a
    row lock taken before it. When all four amount / FX fields are kept, no rate lookup happens. The target is
    then loaded with SELECT … FOR UPDATE (`locked_entry`, the same lock settle / refund take), and every guard,
    kept-field merge and validation runs inside that lock: a concurrent settle / refund has either committed
    (`has_settlements_or_refunds` sees it) or waits until this transaction commits, and kept values come strictly
    from the locked row.

    `drop_children` (#396): a stored fee / discount child the payload does not carry is dropped only with it; else
    `children_unconfirmed`, raised by `sync_children` after the entry's own columns are rewritten (the caller's
    rollback takes that back).

    `keep` (`omitted_keepable`, the HTTP route's): the fields the body left out whose stored value stays. They are
    read from the locked row (`with_kept_fields`), validated against the new body, and applied before the first
    write.
    """
    keep_set = frozenset(keep)
    keep_amount = AMOUNT_GROUP_FIELDS <= keep_set
    account = _require(db, Account, payload.account_id, "account_id", "account")
    fx: FxResult | None = None
    if not keep_amount:
        fx = resolve_fx(
            db,
            account,
            signed_amount=None if payload.amount is None else signed(payload.kind, payload.amount),
            original_amount=None if payload.original_amount is None else signed(payload.kind, payload.original_amount),
            original_currency=payload.original_currency,
            fx_rate=payload.fx_rate,
            entry_date=payload.entry_date,
            http_get=http_get,
        )
    entry = locked_entry(db, entry_id)
    assert_entry_editable(db, entry)
    if entry.transfer_group_id is not None and (payload.kind != entry.kind or payload.account_id != entry.account_id):
        field = "kind" if payload.kind != entry.kind else "account_id"
        raise ValidationError(field, "transfer legs keep kind and account; edit them with PUT /transfers/{transfer_group_id}")
    _assert_form_kind(entry)
    account = _require(db, Account, payload.account_id, "account_id", "account")
    prepared = with_kept_fields(db, entry, payload, account, fx, keep_set)
    apply_prepared_update(db, entry, prepared, drop_children=drop_children,
                          confirm_first_reward=confirm_first_reward)
    remember_defaults(db, prepared.payload.category_id, prepared.account.id, prepared.payload.project_id)


def update_reward_rules(db: Session, entry_id: int, rule_ids: Iterable[int], *,
                        confirm_first_reward: bool = False) -> None:
    """Replace the entry's reward rule links and nothing else (issue #293). Unlike `update_entry` the row, its
    `source` and its fee / discount children stay as they are, so the children's statement coverage survives. Same
    edit lock, kind guards and rule checks as `update_entry`; the reward engine then re-syncs the entry's accruals
    and sets the `reward_posted` flag when a frozen accrual's link changed."""
    entry = locked_entry(db, entry_id)
    assert_entry_editable(db, entry)
    _assert_form_kind(entry)
    unique = check_rules(db, rule_ids, entry.account_id, entry.entry_date, attached_rule_ids(db, entry.id))
    before = reward_engine.capture(db, entry)
    write_rule_links(db, entry.id, unique)
    reward_engine.after_write_captured(db, entry, before, confirm_first_reward=confirm_first_reward)


def lock_cascade_nowait(db: Session, entry_ids: Iterable[int]) -> None:
    """Every row a later `delete_entries_cascade(entry_ids, nowait=True)` locks or writes, all NOWAIT (#296 M10),
    for a delete that runs inside reconcile (auto-pay, settlement and dividend retirement), which never waits. The
    caller holds the entries. In order: their fee / discount children (FOR UPDATE, deleted with them); the engine's
    rows (`reward_engine.lock_delete_nowait`: refunds, accrual windows, frozen accruals' reward rows); the rows whose
    `settles_entry_id` / `reward_source_entry_id` point at a doomed row (UPDATEd to NULL); the e-invoices linked to a
    doomed row and their link rows (the link CASCADE fires `trg_einvoice_link_deleted`, which UPDATEs the invoice).
    A held row raises the driver's LockNotAvailable for the caller's busy code. Once this returns the delete waits on
    nothing in these tables: a new child, refund, accrual, linked row or e-invoice link of a held row needs that row's
    lock first. The ON DELETE SET NULL rows of the statement tables (coverage, cases, the caller's own auto-pay /
    booking row) are reconcile's own documented order, not covered here."""
    ids = sorted(set(entry_ids))
    if not ids:
        return
    children = list(db.scalars(select(LedgerEntry.id).where(LedgerEntry.parent_entry_id.in_(ids))
                               .order_by(LedgerEntry.id).with_for_update(nowait=True)))
    doomed = sorted(set(ids) | set(children))
    reward_engine.lock_delete_nowait(db, doomed)
    db.execute(select(LedgerEntry.id).where(
        LedgerEntry.id.not_in(doomed),
        or_(LedgerEntry.settles_entry_id.in_(doomed), LedgerEntry.reward_source_entry_id.in_(doomed)),
    ).order_by(LedgerEntry.id).with_for_update(nowait=True)).all()
    linked = select(EinvoiceLink.invoice_id).where(EinvoiceLink.entry_id.in_(doomed))
    db.execute(select(Einvoice.id).where(Einvoice.id.in_(linked)).order_by(Einvoice.id)
               .with_for_update(nowait=True)).all()
    db.execute(select(EinvoiceLink.invoice_id).where(EinvoiceLink.entry_id.in_(doomed))
               .order_by(EinvoiceLink.invoice_id).with_for_update(nowait=True)).all()


def delete_entries_cascade(db: Session, entry_ids: Iterable[int], *, nowait: bool = False) -> None:
    """Delete entries and their fee/discount children; dependants keep existing with their links cleared.

    Reward engine (spec 5.4): the estimated accruals of the doomed rows and of their refunds go first (their windows
    locked after the caller's ledger locks, P12), the surviving frozen accruals' reward rows get `reward_posted`, and
    the windows are recomputed once the rows are gone. `nowait=True` (inside reconcile, after
    `pair_locks.lock_delete` → `lock_cascade_nowait` took every row it locks or writes NOWAIT in the caller's
    savepoint): the engine's refund and window locks raise LockNotAvailable instead of waiting, and the plain UPDATEs,
    DELETEs and the ledger / e-invoice FK actions find their rows held (#296 M10). Not covered: the ON DELETE SET NULL
    actions on the statement tables (`statement_coverage`, `reconciliation_case`, the caller's own auto-pay / booking
    row), which keep reconcile's documented order."""
    parents = list(dict.fromkeys(entry_ids))
    if not parents:
        return
    if reward_engine.barrier_held(db) and not nowait:
        # #291: a barrier holder (a reconciliation action's revert) never waits on a row: every row the delete locks
        # or writes is taken NOWAIT first (409 `retry`), since its holder may be waiting on the barrier
        with reward_engine.no_wait(db, "a row linked to a deleted entry is being written; try again"):
            lock_cascade_nowait(db, parents)
        nowait = True
    children = list(db.scalars(select(LedgerEntry.id).where(LedgerEntry.parent_entry_id.in_(parents))))
    doomed = parents + children
    windows = reward_engine.drop_for_delete(db, doomed, nowait=nowait)
    for column in (LedgerEntry.settles_entry_id, LedgerEntry.refunds_entry_id, LedgerEntry.reward_source_entry_id):
        db.execute(
            update(LedgerEntry)
            .where(column.in_(doomed), LedgerEntry.id.not_in(doomed))
            .values({column.key: None})
            .execution_options(synchronize_session=False)
        )
    if children:
        db.execute(delete(LedgerEntry).where(LedgerEntry.id.in_(children)).execution_options(synchronize_session=False))
    db.execute(delete(LedgerEntry).where(LedgerEntry.id.in_(parents)).execution_options(synchronize_session=False))
    db.expire_all()
    reward_engine.recompute_locked(db, windows)


def is_blank(value: str | None) -> bool:
    """Empty for the dissolve copy rule (split rework §1.6): None or whitespace only."""
    return value is None or not value.strip()


def dissolve_group(
    db: Session, group_id: int, survivor: LedgerEntry, *, name: str | None, merchant: str | None, description: str | None
) -> None:
    """Turn a split left with one member back into a plain entry (§1.6 dissolve, §1.7): each non-blank parent value
    fills the survivor's field only when that field is blank, field by field; then every row still carrying the
    group id is detached and the group row deleted, in the caller's transaction. The caller holds the group row
    and the survivor FOR UPDATE."""
    for field, value in (("name", name), ("merchant", merchant), ("description", description)):
        if not is_blank(value) and is_blank(getattr(survivor, field)):
            setattr(survivor, field, value)
    db.flush()
    db.execute(
        update(LedgerEntry)
        .where(LedgerEntry.group_id == group_id)
        .values(group_id=None)
        .execution_options(synchronize_session=False)
    )
    db.execute(delete(EntryGroup).where(EntryGroup.id == group_id))
    db.expire_all()


CHILDREN_UNCONFIRMED = "children_unconfirmed"  # 409: an update would drop a stored fee / discount child (#396)
CASCADE_UNCONFIRMED = "cascade_unconfirmed"  # 409: a delete would remove a child on another account (#390)


@dataclass(frozen=True)
class DeletedRow:
    """One row `delete_entry` removed (#390). `role`: `entry` (the row asked for, also when it is itself a child),
    `transfer_leg` (another top-level leg of its transfer) or `child` (a fee / discount child of either, deleted
    along with it)."""

    id: int
    role: str
    parent_entry_id: int | None
    kind: str
    name: str | None
    amount: Decimal
    currency: str
    account_id: int
    account_name: str
    entry_date: date


def _delete_report(db: Session, entry_id: int, targets: list[LedgerEntry]) -> list[DeletedRow]:
    """What the coming `delete_entries_cascade(targets)` removes: the entry, the other legs by id, then the children
    by id. Read under the target locks (a child is written under its parent's lock).

    The children themselves are read without a row lock (#399 ruling): a direct `DELETE` of a child takes only the
    child's lock, so one that commits between this read and the cascade is still listed here although the other
    request removed it. The row is gone either way and nothing else is over-stated; a lock on the children would
    add a tier to the delete lock order (targets by ascending id, then nothing) for no gain."""
    target_ids = {target.id for target in targets}
    children = list(db.scalars(select(LedgerEntry).where(LedgerEntry.parent_entry_id.in_(target_ids))
                               .order_by(LedgerEntry.id)))
    rows = sorted(targets, key=lambda row: (row.id != entry_id, row.id)) + children
    names = dict(db.execute(select(Account.id, Account.name).where(Account.id.in_({r.account_id for r in rows}))).all())
    return [
        DeletedRow(
            id=row.id,
            role="entry" if row.id == entry_id else "transfer_leg" if row.id in target_ids else "child",
            parent_entry_id=row.parent_entry_id, kind=row.kind, name=row.name, amount=row.amount,
            currency=row.currency, account_id=row.account_id, account_name=names[row.account_id],
            entry_date=row.entry_date,
        )
        for row in rows
    ]


@dataclass(frozen=True)
class AffectedSet:
    """What DELETE /entries/{id} touches (split rework §1.7), read before any group or entry lock and again under
    them: the targets (the entry and its transfer legs), every group of a target, and the top-level members of each
    split group among them (both legs' groups expanded up front, not leg by leg)."""

    target_ids: tuple[int, ...]
    transfer_group_id: object
    group_ids: tuple[int, ...]
    split_members: tuple[tuple[int, tuple[int, ...]], ...]

    def lock_ids(self) -> list[int]:
        ids = set(self.target_ids)
        for _, member_ids in self.split_members:
            ids.update(member_ids)
        return sorted(ids)


def affected_set(db: Session, entry: LedgerEntry) -> AffectedSet:
    targets = {entry.id: entry}
    if entry.transfer_group_id is not None:
        legs = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.transfer_group_id == entry.transfer_group_id, LedgerEntry.parent_entry_id.is_(None)
            )
        )
        targets.update({leg.id: leg for leg in legs})
    group_ids = sorted({target.group_id for target in targets.values() if target.group_id is not None})
    split_ids = (
        list(
            db.scalars(
                select(EntryGroup.id)
                .where(EntryGroup.id.in_(group_ids), EntryGroup.kind == "split")
                .order_by(EntryGroup.id)
            )
        )
        if group_ids
        else []
    )
    split_members = tuple(
        (
            group_id,
            tuple(
                db.scalars(
                    select(LedgerEntry.id)
                    .where(LedgerEntry.group_id == group_id, LedgerEntry.parent_entry_id.is_(None))
                    .order_by(LedgerEntry.id)
                )
            ),
        )
        for group_id in split_ids
    )
    return AffectedSet(tuple(sorted(targets)), entry.transfer_group_id, tuple(group_ids), split_members)


@dataclass(frozen=True)
class MozeRewardPlan:
    """What deleting one MOZE-era reward row does besides removing the row (#509): `unlink` is whether the
    purchase's link to the rule goes with it (the purchase is linked and no other MOZE-era reward row of the same
    purchase and rule is left); `others` counts those other rows."""

    purchase_id: int
    rule_id: int
    linked: bool
    others: int

    @property
    def unlink(self) -> bool:
        return self.linked and self.others == 0


@dataclass(frozen=True)
class DeleteResult:
    """`delete_entry_result`'s answer: every row removed and, for a MOZE-era reward row (#509), `moze` (the
    purchase id and rule id it was booked for) and `unlinked` (the same pair when the purchase's link to the rule
    was removed with it, else None)."""

    rows: list[DeletedRow]
    moze: tuple[int, int] | None = None
    unlinked: tuple[int, int] | None = None


def is_moze_era_reward(db: Session, entry: LedgerEntry) -> bool:
    """A reward row `DELETE /entries/{id}?moze_reward=true` takes (#509): MOZE-sourced, booked for a purchase
    under a rule, and no accrual points at it (an engine row has one and is deleted without the parameter). A
    reward row without a purchase or without a rule, and a statement-booked one, are not: no rule is skipped
    because of them, so they stay refused."""
    return (
        entry.kind == "reward" and entry.reward_source_entry_id is not None and entry.reward_rule_id is not None
        and (entry.moze_id is not None or entry.source in MOZE_SOURCES)
        and reward_engine.is_moze_reward(db, entry.id)
    )


def _moze_reward_plan(db: Session, entry: LedgerEntry) -> MozeRewardPlan:
    """The plan for a reward row without an accrual; 409 `reward_not_deletable` for a row the delete never takes
    (see `is_moze_era_reward`) or one a statement line is matched to (its own active coverage or its group's: the
    owner releases the match first, so no claim is left pointing at a deleted row). The delete calls it with the
    row held FOR UPDATE; the preview route holds no lock, so there the plan is a snapshot the delete recomputes."""
    if not is_moze_era_reward(db, entry):
        raise CodedConflictError(
            REWARD_NOT_DELETABLE,
            "a reward entry without an accrual is deleted only when MOZE booked it for a purchase under a rule")
    claimed = StatementCoverage.entry_id == entry.id
    if entry.group_id is not None:
        claimed = or_(claimed, StatementCoverage.group_id == entry.group_id)
    if db.scalar(select(StatementCoverage.id).where(StatementCoverage.status == "active", claimed).limit(1)):
        raise CodedConflictError(
            REWARD_NOT_DELETABLE, "a statement line is matched to this reward entry or its group; release the match first")
    purchase_id, rule_id = entry.reward_source_entry_id, entry.reward_rule_id
    others = sum(1 for reward_id, _ in reward_engine.moze_rewards(db, purchase_id, [rule_id]) if reward_id != entry.id)
    linked = rule_id in attached_rule_ids(db, purchase_id)
    return MozeRewardPlan(purchase_id=purchase_id, rule_id=rule_id, linked=linked, others=others)


def _moze_reward_preview(db: Session, entry: LedgerEntry, plan: MozeRewardPlan, report: list[DeletedRow],
                         cascade: bool) -> dict:
    """The body of 409 `moze_reward_unconfirmed` and of the preview route (#509): what the confirmed delete
    removes. `rows` are the report's rows (the reward row first, then any child deleted with it); `cascade` says
    the confirming call also needs `?cascade=true` (a child on another account, #390). The unconfirmed delete holds
    the reward row (not the purchase or the rule), the preview route holds nothing: a purchase or a rule another
    transaction removed since the plan was read is a 409 retry, never a body with a part missing."""
    purchase = db.get(LedgerEntry, plan.purchase_id)
    rule = db.get(RewardRule, plan.rule_id)
    if purchase is None or rule is None:
        raise CodedConflictError(RETRY, f"entry {entry.id} changed concurrently; read the preview again")
    group = db.get(EntryGroup, entry.group_id) if entry.group_id is not None else None
    members_left = None
    if group is not None:
        members_left = db.scalar(select(func.count()).select_from(LedgerEntry).where(
            LedgerEntry.group_id == group.id, LedgerEntry.parent_entry_id.is_(None), LedgerEntry.id != entry.id))
    return {
        "count": len(report),
        "rows": [
            {"id": row.id, "role": row.role, "kind": row.kind, "name": row.name, "amount": str(row.amount),
             "currency": row.currency, "account_id": row.account_id, "account_name": row.account_name,
             "entry_date": row.entry_date.isoformat()}
            for row in report
        ],
        "purchase": {"id": purchase.id, "name": purchase.name, "merchant": purchase.merchant,
                     "amount": str(purchase.amount), "currency": purchase.currency,
                     "entry_date": purchase.entry_date.isoformat()},
        "rule": {"id": rule.id, "name": rule.name},
        "unlink": plan.unlink,
        "linked": plan.linked,
        "others_remaining": plan.others,
        "group": None if group is None else {"id": group.id, "kind": group.kind, "members_left": members_left},
        "cascade": cascade,
    }


def _foreign_children(report: list[DeletedRow]) -> list[DeletedRow]:
    """The cascaded children on another account than their own parent (#390). `child` rows are the cascaded ones,
    so their parent is a target and in the report; the row asked for is never held, also when it is itself a child
    on another account than its parent (deleting it is the repair)."""
    accounts = {row.id: row.account_id for row in report}
    return [row for row in report if row.role == "child" and row.account_id != accounts[row.parent_entry_id]]


def _assert_reward_alone(entry_id: int, report: list[DeletedRow], *, no_accrual: bool) -> None:
    """A reward row is deleted only by its own id, and one without an accrual only alone with its own children
    (#509 review). `DELETE /entries/{id}` also takes the other top-level rows of the entry's `transfer_group_id`
    and every child of a target; the reward checks (the MOZE-era eligibility, the statement match, the preview and
    its confirmation, the rule link, an engine row's forfeit) look at the row named in the URL only. Nothing
    writes a reward row into a transfer or under a parent, but nothing forbids it either (the backup import pairs
    the two records of a MOZE transfer without looking at their kind), so both shapes are refused here, under the
    target locks and before anything is written, with 409 `reward_not_alone` naming the other rows:

    - the row asked for is a reward row without an accrual (`no_accrual`) and another top-level row would go with
      it: a preview would under-report and the second row would skip every check;
    - any other row of the delete (a transfer leg or a child) is a reward row, with or without an accrual: a
      MOZE-era one would go without its confirmation, an engine one without its accrual being forfeited."""
    others = [row for row in report if row.id != entry_id]
    legs = [row.id for row in others if row.role == "transfer_leg"]
    if no_accrual and legs:
        raise CodedConflictError(
            REWARD_NOT_ALONE,
            f"reward entry {entry_id} has no accrual and shares a transfer with {_entries(legs)}, which would be "
            "deleted with it; such a reward entry is deleted only alone")
    rewards = [row.id for row in others if row.kind == "reward"]
    if rewards:
        raise CodedConflictError(
            REWARD_NOT_ALONE,
            f"deleting entry {entry_id} would also delete reward {_entries(rewards)}; "
            "a reward entry is deleted only by its own id")


def _entries(ids: list[int]) -> str:
    return ("entry " if len(ids) == 1 else "entries ") + ", ".join(str(row_id) for row_id in ids)


def moze_reward_delete_preview(db: Session, entry_id: int) -> dict:
    """What `DELETE /entries/{id}?moze_reward=true` would remove, for `GET /entries/{id}/moze-reward-delete-preview`
    (#509 review): the same body as the 409 `moze_reward_unconfirmed` of the unconfirmed delete, from a route that
    cannot delete whatever the row is.

    Read-only: plain SELECTs, no row lock, nothing flushed. A lock would be released with the answer, long before
    the owner confirms, so it would not make the preview any truer; the confirmed delete repeats every check under
    its own locks and removes only the row in the URL with its children. 404 unknown id; 409 `not_moze_reward` for
    every row that is no reward row or has an accrual, whatever the delete of that row would answer (it has no
    preview); for a reward row without an accrual the delete's refusals in its order: 409 `reward_not_deletable`,
    `locked_until_cutover`, `reward_not_alone`.

    Without a lock the rows can change between the reads (each statement sees what is committed by then): the row
    deleted meanwhile is a 404 like an unknown id, a purchase or a rule gone meanwhile a 409 `retry`
    (`_moze_reward_preview`). The answer always holds the row itself first, never an empty list."""
    entry = get_entry(db, entry_id)
    if entry.kind != "reward" or not reward_engine.is_moze_reward(db, entry.id):
        raise CodedConflictError(
            NOT_MOZE_REWARD, f"entry {entry_id} is not a reward entry without an accrual; it has no delete preview")
    plan = _moze_reward_plan(db, entry)
    target_ids = affected_set(db, entry).target_ids
    targets = list(db.scalars(select(LedgerEntry).where(LedgerEntry.id.in_(target_ids)).order_by(LedgerEntry.id)))
    if entry_id not in {target.id for target in targets}:
        # deleted by another transaction since the first read; with the row among the targets the report below
        # is never empty and starts with it (`_delete_report` puts the entry first)
        raise NotFoundError(f"entry {entry_id} not found")
    for target in targets:
        assert_entry_editable(db, target)
    report = _delete_report(db, entry_id, targets)
    _assert_reward_alone(entry_id, report, no_accrual=True)
    return _moze_reward_preview(db, entry, plan, report, bool(_foreign_children(report)))


def delete_entry(db: Session, entry_id: int, *, cascade: bool = False) -> list[DeletedRow]:
    """`delete_entry_result` without the MOZE-era confirmation: the rows removed."""
    return delete_entry_result(db, entry_id, cascade=cascade).rows


def delete_entry_result(db: Session, entry_id: int, *, cascade: bool = False,
                        moze_reward: bool = False) -> DeleteResult:
    """Deleting needs no FX, so the locks are taken straight away, in the shared order (D32, split rework §1.7):
    the period's schedule rows (lock_for_entry_delete) → every affected entry_group row (lock_group, ascending id)
    → for an engine reward row, its source purchase FOR UPDATE and then its
    accrual window in ONE SELECT … ORDER BY id FOR UPDATE (reward_engine.prepare_reward_delete, P12) → the targets, their transfer legs, every member of an affected split
    group and the refunds of the targets in ONE statement by ascending id (locked_with_legs; the refunds are tier-1
    rows because the reward job locks a refund before its accrual window, and the cascade below nulls their
    `refunds_entry_id` after taking that window; `reward_engine.drop_for_delete` locks a refund that appeared after
    the read) → nothing else (delete_entries_cascade then nulls reward_source_entry_id / settles_entry_id on
    dependant rows outside this lock set; safe, as no path locks those rows before a group or member row). The affected set is read before the locks and again
    under them; any difference (a member added or dropped by a split PUT, a convert that grouped the entry, a group
    dissolved by a concurrent delete) is a 409 retry; a target already gone is a 404. Today's refusals stay
    (referenced loan, cutover lock); an engine reward row is deleted, its accrual
    forfeited and its window recomputed (spec 5.4, P1). After the delete every affected group of any kind left
    empty is removed, and a split group left with exactly one member is dissolved into it (installment / reward
    groups are not).

    #509: a reward row without an accrual is deleted only when it is a MOZE-era row (`is_moze_era_reward`) no
    statement line is matched to, and only with `moze_reward` (the owner's confirmation; the route asks for the
    admin scope). Without it the answer is 409 `moze_reward_unconfirmed` whose detail is the preview
    (`_moze_reward_preview`): nothing is written. With it, in the P12 order, the source purchase and the window of
    its date under the rule are locked before the reward row (`reward_engine.prepare_moze_reward_delete`); the row
    goes, the purchase's link to that rule goes with it when no other MOZE-era row of the same purchase and rule
    is left (the engine would otherwise price the purchase under that rule at its next write), and the window is
    recomputed (the row no longer uses its cap). Only the row named in the URL is deleted, whatever a preview
    showed earlier. Any other reward row without an accrual stays refused (409 `reward_not_deletable`). The
    unconfirmed call holds the schedule, group and target row locks while it reads the preview, not the purchase
    or the window (only the confirmed call takes those). A delete whose rows hold a reward row besides the one in
    the URL, or a no-accrual reward row together with a transfer leg, is refused (`_assert_reward_alone`).

    #390: returns every row removed (`DeletedRow`). A child on another account than its own parent is not the
    parent's own fee (only the MOZE imports write that shape): without `cascade` the delete is refused with
    `cascade_unconfirmed` after the refusals above and before anything is written."""
    # D29: a loan a live schedule repays cannot be deleted; D32/D33: the period's schedule rows are locked first.
    schedule_entry_hooks.assert_not_referenced(db, loan_entry_id=entry_id)
    instance = schedule_entry_hooks.lock_for_entry_delete(db, [entry_id])
    target = get_entry(db, entry_id)
    before = affected_set(db, target)
    for group_id in before.group_ids:
        lock_group(db, group_id)
    # P1 / P12: for an engine reward row, its purchase (tier 1) and then its accrual window (tier 2) are locked
    # here, after the groups and before the reward row's own ledger locks. Locks only: nothing is written before
    # the refusals below have passed (the purchase's flag is cleared with the forfeit).
    accrual = reward_engine.prepare_reward_delete(db, entry_id) if target.kind == "reward" else None
    # #509: the confirmed delete of a MOZE-era reward row takes its purchase (tier 1) and that window (tier 2) here
    moze_key = (target.reward_source_entry_id, target.reward_rule_id)
    moze_window = None
    if target.kind == "reward" and accrual is None and moze_reward and None not in moze_key:
        moze_window = reward_engine.prepare_moze_reward_delete(db, *moze_key)
    refund_ids = list(db.scalars(select(LedgerEntry.id).where(LedgerEntry.refunds_entry_id.in_(before.target_ids))))
    locked = locked_with_legs(db, entry_id, before.transfer_group_id, [*before.lock_ids(), *refund_ids])
    entry = next((row for row in locked if row.id == entry_id), None)
    if entry is None:
        raise NotFoundError(f"entry {entry_id} not found")
    if affected_set(db, entry) != before:
        raise CodedConflictError(RETRY, f"entry {entry_id} changed concurrently; retry the delete")
    plan = None
    if entry.kind == "reward" and accrual is None:  # P1: a reward row without an accrual; #509 takes MOZE-era ones
        plan = _moze_reward_plan(db, entry)
        if moze_reward and (moze_window is None or (plan.purchase_id, plan.rule_id) != moze_key):
            # the purchase or the rule went away, or the row changed, between the unlocked read and the locks
            raise CodedConflictError(RETRY, f"entry {entry_id} changed concurrently; retry the delete")
    by_id = {row.id: row for row in locked}
    for target_id in before.target_ids:
        assert_entry_editable(db, by_id[target_id])
    target_ids = list(before.target_ids)  # read before the cascade expires (and deletes) the rows
    report = _delete_report(db, entry_id, [by_id[target_id] for target_id in target_ids])
    # #509 review: no reward row rides along with another row's delete, and one without an accrual goes only alone
    _assert_reward_alone(entry_id, report, no_accrual=plan is not None)
    foreign = _foreign_children(report)
    if plan is not None and not moze_reward:
        raise CodedConflictError(
            MOZE_REWARD_UNCONFIRMED, json.dumps(_moze_reward_preview(db, entry, plan, report, bool(foreign)),
                                                ensure_ascii=False))
    if foreign and not cascade:
        listed = ", ".join(f"entry {row.id} ({row.kind}, account {row.account_id})" for row in foreign)
        raise CodedConflictError(
            CASCADE_UNCONFIRMED,
            f"deleting entry {entry_id} also deletes children on another account: {listed}; "
            "the owner confirms this delete in the app",
        )
    # every refusal has passed: the first write (an engine row: the purchase's flag cleared, the accrual forfeited)
    forfeited = reward_engine.forfeit_for_delete(db, accrual) if accrual is not None else None
    delete_entries_cascade(db, target_ids)
    if forfeited is not None:
        reward_engine.recompute_locked(db, [forfeited])
    unlinked = None
    if plan is not None:
        if plan.unlink:  # the purchase is held FOR UPDATE: no rule-link write of it can run beside this
            db.execute(delete(EntryRewardRule).where(
                EntryRewardRule.entry_id == plan.purchase_id, EntryRewardRule.rule_id == plan.rule_id))
            unlinked = (plan.purchase_id, plan.rule_id)
        db.flush()
        reward_engine.recompute_locked(db, [moze_window])  # the row no longer counts as external cap use
    for group_id in before.group_ids:  # every kind: an emptied group goes (unchanged)
        remaining = db.scalar(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.group_id == group_id))
        if remaining == 0:
            db.execute(delete(EntryGroup).where(EntryGroup.id == group_id))
    for group_id, _ in before.split_members:  # split only: one member left → dissolve into it
        left = list(
            db.scalars(
                select(LedgerEntry).where(LedgerEntry.group_id == group_id, LedgerEntry.parent_entry_id.is_(None))
            )
        )
        if len(left) == 1:
            group = db.get(EntryGroup, group_id)
            dissolve_group(db, group_id, left[0], name=group.name, merchant=group.merchant, description=group.description)
    if instance is not None:
        schedule_entry_hooks.after_entries_deleted(db, instance, set(target_ids))
    return DeleteResult(rows=report, moze=None if plan is None else (plan.purchase_id, plan.rule_id),
                        unlinked=unlinked)


def _plain(value: Decimal) -> str:
    return format(Decimal(value).normalize(), "f")


def create_balance_adjustment(db: Session, payload: BalanceAdjustmentIn) -> int:
    """Checkpoint at save time (D20): amount = target − the balance right now; zero delta refused.

    The account row is locked (SELECT … FOR UPDATE) before the balance is read, so a double submit queues:
    the second request reads the balance including the first's adjustment and is refused with a zero delta
    instead of applying the delta twice. See the lock-order note above `locked_with_legs`.
    """
    account = db.execute(
        select(Account).where(Account.id == payload.account_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if account is None:
        raise ValidationError("account_id", f"account {payload.account_id} not found")
    delta = payload.target_balance - ledger_service.account_balance(db, account.id)
    if delta == 0:
        raise ValidationError("target_balance", "the account already has this balance")
    note = f"調整後餘額 {_plain(payload.target_balance)}"
    entry = LedgerEntry(
        account_id=account.id,
        currency=account.currency,
        kind="balance_adjustment",
        amount=delta,
        entry_date=payload.entry_date,
        entry_time=payload.entry_time,
        posted_date=payload.entry_date,
        category_id=system_category_id(db, "balance_adjustment"),
        description=f"{payload.description}\n{note}" if payload.description else note,
        source="manual",
    )
    db.add(entry)
    db.flush()
    return entry.id


def proposed_fee_for_entry(db: Session, entry_id: int) -> Decimal | None:
    """The fee to propose after a write: foreign entry, account with fx_fee_pct, no 國外交易手續費 child yet."""
    entry = get_entry(db, entry_id)
    if entry.original_currency is None or entry.original_currency == entry.currency:
        return None
    existing = db.scalar(
        select(LedgerEntry.id)
        .where(
            LedgerEntry.parent_entry_id == entry.id,
            LedgerEntry.kind == "fee",
            LedgerEntry.name == FX_FEE_CHILD_NAME,
        )
        .limit(1)
    )
    if existing is not None:
        return None
    return proposed_fx_fee(db.get(Account, entry.account_id), entry.amount)
