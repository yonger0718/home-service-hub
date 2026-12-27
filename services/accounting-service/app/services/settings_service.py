"""Settings reads and writes. Task 5: preference; Task 16 adds accounts, groups, categories, projects, counterparties."""

import copy
import json
import logging
import re
from dataclasses import fields
from datetime import date
from hashlib import sha256
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, aliased

from ..models import (
    SYSTEM_KINDS,
    Account,
    AccountGroup,
    Category,
    Counterparty,
    LedgerEntry,
    Preference,
    STATEMENT_SOURCE_ROOTS,
    Project,
    RewardRule,
)
from ..models.statements import ReconciliationSettings, StatementAutoPay
from .statements import matching
from ..schemas.writes import (
    SOURCE_CURRENCIES, AccountGroupIn, AccountIn, CategoryIn, CounterpartyIn, PreferenceIn, ProjectIn,
)
from . import category_keys, reward_engine, schedule_entry_hooks
from .errors import CodedConflictError, ConflictError, NotFoundError, ValidationError  # noqa: F401  (re-exported)
from .ledger_service import open_debt_filter
from .settled_value import settled_value

PREFERENCE_FIELDS = (
    "expense_income_colors", "keypad_layout", "week_start", "main_currency", "hide_rewards_on_timeline",
    "abbreviate_totals",
)


def _preference_row(db: Session) -> Preference:
    """The single preference row; inserted with the column defaults (D27) when absent. Not committed."""
    db.execute(pg_insert(Preference).values(id=1).on_conflict_do_nothing(index_elements=["id"]))
    return db.get(Preference, 1, populate_existing=True)


def get_preference(db: Session) -> dict:
    preference = _preference_row(db)
    return {field: getattr(preference, field) for field in PREFERENCE_FIELDS}


def update_preference(db: Session, payload: PreferenceIn) -> dict:
    preference = _preference_row(db)
    for field in PREFERENCE_FIELDS:
        setattr(preference, field, getattr(payload, field))
    db.flush()
    return {field: getattr(preference, field) for field in PREFERENCE_FIELDS}


# --- reconciliation settings (single row, id = 1) -------------------------------


def _reconciliation_row(db: Session, *, lock: bool = False) -> ReconciliationSettings:
    """The single reconciliation settings row; inserted with the column defaults when absent. Not committed."""
    db.execute(pg_insert(ReconciliationSettings).values(id=1).on_conflict_do_nothing(index_elements=["id"]))
    return db.get(ReconciliationSettings, 1, populate_existing=True, with_for_update=lock)


RULES_VERSION = "r6a-1"
RULES_VERSION_PREFIX = "r6a"
STALE_RULE_PREFIX = "r1b"  # overrides of the score-scale keys written on the old scale are ignored (R6a.1)


def _rule_default(value):
    if isinstance(value, tuple):
        return list(value)
    return str(value) if isinstance(value, Decimal) else value


# matching.Rules defaults, JSON-serialised (Decimal → str, tuple → list); period_end is per statement, not a setting.
RULE_DEFAULTS = {f.name: _rule_default(f.default) for f in fields(matching.Rules) if f.name != "period_end"}


log = logging.getLogger(__name__)

SCALE_KEYS = ("accept", "margin", "ambiguous_floor")  # meaningless across the R6a rescale (spec R6a.1)
# the R1b defaults of the keys whose defaults changed in R6a: a stored copy of one is a merged default, not a choice
R1B_RULE_DEFAULTS = {"margin": "0.15", "near_tolerance_pct": "0.03"}


def normalise_stale_rules(stored: dict, version: str) -> tuple[dict, list[str]]:
    """The effective overrides of a stored rules dict. Under an r1b* `version`: a key equal to its R1b default is
    dropped silently (never an owner choice); a score-scale key differing from the dataclass default is dropped and
    returned in the warning list (R6a.1); a scale key equal to the default is dropped silently. Other versions and
    other keys pass through. Returns (overrides, keys dropped with a warning)."""
    if not str(version or "").startswith(STALE_RULE_PREFIX):
        return dict(stored), []
    out, warned = {}, []
    for key, value in stored.items():
        if key in R1B_RULE_DEFAULTS and Decimal(str(value)) == Decimal(R1B_RULE_DEFAULTS[key]):
            continue
        if key in SCALE_KEYS:
            if Decimal(str(value)) != Decimal(str(RULE_DEFAULTS[key])):
                warned.append(key)
            continue
        out[key] = value
    return out, warned


def _warn_stale_rules(stored: dict, version: str, warned: list[str]) -> None:
    """One warning per ignored stale score-scale override (same shape as reconciliation_service.rules_for)."""
    for key in warned:
        log.warning("ignored stale rule override %s=%r (rules_version %s predates the R6a score scale)",
                    key, stored[key], version)


POLICY_VERSION_PREFIX = "r6c"
POLICY_DEFAULTS = {
    "enabled": False, "accept_agent_proposals": False, "per_statement_count": 5, "per_statement_total": "5000",
    "monthly_total": "20000",
    "backfill_grace_days": 14,  # R6b.1: a line is backfilled only this many days after its statement's period end
    "backfill_accounts": [],  # R6b.1: account ids the policy may backfill; empty = every account
    "actions": {"create_system_entry": {"enabled": False, "max_amount": "2000"},
                "attach_fee": {"enabled": False, "max_amount": "500"},
                "match": {"enabled": False, "max_amount": "0"},
                "backfill_entry": {"enabled": False, "max_amount": "5000"},
                "anchor_opening": {"enabled": False, "max_amount": "200000"},
                "replace_stand_in": {"enabled": True, "max_amount": "0"},
                "pair_transfer": {"enabled": False, "max_amount": "50000"},
                # portfolio integration spec §4.4 (owner ruling Q4 (b)): on by default, zero-charged and cap-exempt
                # (`policy_service.cap_exempt_actions`): the bank already moved the money
                "book_settlement": {"enabled": True, "max_amount": "0"},
                # spec §4.6 / §8: on by default, zero-charged and cap-exempt (`policy_service.cap_exempt_actions`)
                "book_dividend": {"enabled": True, "max_amount": "0"}},
    "per_currency_enabled": ["TWD"],
}


def _effective_policy(stored) -> dict:
    """POLICY_DEFAULTS overlaid with the stored keys (`actions` merged per action)."""
    stored = stored if isinstance(stored, dict) else {}
    actions = stored.get("actions") if isinstance(stored.get("actions"), dict) else {}
    merged_actions = {name: {**default, **(actions.get(name) or {})} for name, default in POLICY_DEFAULTS["actions"].items()}
    return {**POLICY_DEFAULTS, **{k: v for k, v in stored.items() if k != "actions"}, "actions": merged_actions}


def _stored_rules_version(data: dict) -> str:
    """A row that carries rule overrides but no version was written before R6a: its scale overrides are stale."""
    return data.get("rules_version") or (f"{STALE_RULE_PREFIX}-1" if data.get("rules") else RULES_VERSION)


AUTO_PAY_DEFAULTS = {"enabled": False, "enabled_from": None, "max_amount": "200000", "monthly_total": "500000",
                     "twin_window_days": 7, "retry_days": 30, "extra_holidays": [], "extra_workdays": []}
# portfolio integration spec §8: the brokerage settlement block (stand-ins §4.7, targets §4.4, dividends §4.6)
SETTLEMENT_DEFAULTS = {"stand_in_enabled": False, "enabled_from": None, "target_accounts": {}, "twin_window_days": 3,
                       "dividend_category_id": None}
# e-invoice link (einvoice-link spec §8, §11): the feature switch, reminders and the date window
EINVOICE_DEFAULTS = {"enabled": False, "remind_unmatched": True, "date_window_days": 3, "mute_prompt_after": 3}


def _reconciliation_dict(row: ReconciliationSettings) -> dict:
    """Stored data plus defaults: `rules` = the matching.Rules defaults overlaid with the stored keys, and
    `rules_version` (bumped whenever the defaults change meaning)."""
    data = dict(row.data or {})
    version = _stored_rules_version(data)
    rules = {**RULE_DEFAULTS, **normalise_stale_rules(data.get("rules") or {}, version)[0]}
    return {**data, "account_map": data.get("account_map") or {},
            "composite_map": data.get("composite_map") or {}, "dirty_enabled": data.get("dirty_enabled") is True,
            "rules": rules, "rules_version": version, "version": row.version,
            "policy": _effective_policy(data.get("policy")),
            "auto_pay": {**AUTO_PAY_DEFAULTS, **(data.get("auto_pay") or {})},
            "settlement": copy.deepcopy({**SETTLEMENT_DEFAULTS, **(data.get("settlement") or {})}),
            "einvoice": {**EINVOICE_DEFAULTS, **(data.get("einvoice") or {})},
            "policy_version": data.get("policy_version") or f"{POLICY_VERSION_PREFIX}-1",
            "account_siblings": data.get("account_siblings") or {}}


def _check_folder_key(field: str, key) -> None:
    """Keys are `mail/<folder>/<subfolder>` or `manual/<folder>` (the shape the revision folder check builds)."""
    parts = key.split("/") if isinstance(key, str) else []
    shape_ok = (len(parts), parts[0] if parts else None) in ((3, "mail"), (2, "manual"))
    if not shape_ok or any(not part or part != part.strip() for part in parts):
        raise ValidationError(field, f"key {key!r} is not mail/<folder>/<subfolder> or manual/<folder>")


def _check_account_map(account_map) -> None:
    """Keys are folder keys (see `_check_folder_key`); values are account ids."""
    if not isinstance(account_map, dict):
        raise ValidationError("account_map", "must be an object")
    for key, value in account_map.items():
        _check_folder_key("account_map", key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError("account_map", f"value for {key!r} is not an account id")


SECTION_KEY = re.compile(r"^[0-9]{2,4}/[A-Z]{3}$")


def _check_composite_map(db: Session, composite_map, account_map: dict) -> dict:
    """`{folder: {"<suffix>/<CUR>": {"account_id", "anchor_only"}}}`: folder keys as in account_map and never in
    both maps; targets exist, are not archived, are deposit accounts in the key's currency; one account per folder."""
    if not isinstance(composite_map, dict):
        raise ValidationError("composite_map", "must be an object")
    out: dict = {}
    for folder, targets in composite_map.items():
        _check_folder_key("composite_map", folder)
        if folder in (account_map or {}):
            raise ValidationError("composite_map", f"folder {folder!r} is also in account_map")
        if not isinstance(targets, dict) or not targets:
            raise ValidationError("composite_map", f"folder {folder!r} needs at least one section key")
        seen: dict[int, str] = {}
        for key, target in targets.items():
            if not isinstance(key, str) or not SECTION_KEY.match(key):
                raise ValidationError("composite_map", f"section key {key!r} is not <suffix>/<CUR>")
            if not isinstance(target, dict):
                raise ValidationError("composite_map", f"target for {key!r} is not an object")
            account_id, anchor_only = target.get("account_id"), target.get("anchor_only", False)
            if isinstance(account_id, bool) or not isinstance(account_id, int):
                raise ValidationError("composite_map", f"{key!r}: account_id is not an account id")
            if not isinstance(anchor_only, bool):
                raise ValidationError("composite_map", f"{key!r}: anchor_only is not a boolean")
            account = db.get(Account, account_id)
            if account is None or account.is_archived:
                raise ValidationError("composite_map", f"{key!r}: account {account_id} is missing or archived")
            if account.is_credit:
                raise ValidationError("composite_map", f"{key!r}: account {account_id} is a card")
            if account.currency != key.split("/")[1]:
                raise ValidationError("composite_map", f"{key!r}: account {account_id} is not a {key.split('/')[1]} account")
            if account_id in seen:
                raise ValidationError("composite_map", f"account {account_id} appears under {seen[account_id]!r} and {key!r}")
            seen[account_id] = key
            out.setdefault(folder, {})[key] = {"account_id": account_id, "anchor_only": anchor_only}
    return out


RULE_UNIT_INTERVAL = {"accept", "margin", "ambiguous_floor", "near_tolerance_pct", "transfer_tolerance_pct"}  # scores / fractions: [0, 1]
RULE_NON_NEGATIVE = {"near_tolerance_abs"}


def _check_rules(rules) -> dict:
    """The matching.Rules overrides, validated against the dataclass defaults' types and normalised to the JSON the
    settings store (Decimal as a string, tuple as a list): unknown keys and `period_end` are refused."""
    if not isinstance(rules, dict):
        raise ValidationError("rules", "must be an object")
    kinds = {f.name: f.default for f in fields(matching.Rules) if f.name != "period_end"}
    out = {}
    for key, value in rules.items():
        if key not in kinds:
            raise ValidationError("rules", f"unknown rule {key!r}")
        default = kinds[key]
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, int):
            ok = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10000
            if ok and key == "transfer_pair_window_days":
                ok = value <= 60
        elif isinstance(default, Decimal):
            try:
                ok = isinstance(value, str) and Decimal(value).is_finite()
                if ok and key in RULE_UNIT_INTERVAL:
                    ok = 0 <= Decimal(value) <= 1
                elif ok and key in RULE_NON_NEGATIVE:
                    ok = Decimal(value) >= 0
            except ArithmeticError:
                ok = False
        else:
            ok = isinstance(value, list) and all(isinstance(item, str) and item for item in value)
        if not ok:
            raise ValidationError("rules", f"{key!r} has the wrong type or range")
        out[key] = value
    return out


def _check_amount(field: str, name: str, value) -> str:
    try:
        ok = isinstance(value, str) and Decimal(value).is_finite() and Decimal(value) >= 0
    except ArithmeticError:
        ok = False
    if not ok:
        raise ValidationError(field, f"{name!r} must be a non-negative decimal string")
    return value


def _check_policy(policy) -> dict:
    """The agent-autonomy policy overrides, validated and returned as given (defaults are overlaid on read): unknown
    keys are refused at every level, only the action names in POLICY_DEFAULTS are allowed."""
    if not isinstance(policy, dict):
        raise ValidationError("policy", "must be an object")
    out = {}
    for key, value in policy.items():
        if key not in POLICY_DEFAULTS:
            raise ValidationError("policy", f"unknown key {key!r}")
        if key in ("enabled", "accept_agent_proposals"):
            if not isinstance(value, bool):
                raise ValidationError("policy", f"{key!r} must be a boolean")
        elif key == "per_statement_count":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 1000:
                raise ValidationError("policy", f"{key!r} must be an integer in 0..1000")
        elif key in ("per_statement_total", "monthly_total"):
            _check_amount("policy", key, value)
        elif key == "backfill_grace_days":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 365:
                raise ValidationError("policy", f"{key!r} must be an integer in 0..365")
        elif key == "backfill_accounts":
            if not isinstance(value, list) or not all(isinstance(a, int) and not isinstance(a, bool) for a in value):
                raise ValidationError("policy", f"{key!r} must be a list of account ids")
        elif key == "per_currency_enabled":
            if not isinstance(value, list) or not all(
                    isinstance(c, str) and len(c) == 3 and c.isascii() and c.isalpha() and c.isupper() for c in value):
                raise ValidationError("policy", f"{key!r} must be a list of uppercase 3-letter currency codes")
        elif key == "actions":
            if not isinstance(value, dict):
                raise ValidationError("policy", "'actions' must be an object")
            value = dict(value)
            for name, action in value.items():
                if name not in POLICY_DEFAULTS["actions"]:
                    raise ValidationError("policy", f"unknown action {name!r}")
                if not isinstance(action, dict):
                    raise ValidationError("policy", f"action {name!r} must be an object")
                for akey, avalue in action.items():
                    if akey == "enabled":
                        if not isinstance(avalue, bool):
                            raise ValidationError("policy", f"{name}.enabled must be a boolean")
                    elif akey == "max_amount":
                        _check_amount("policy", f"{name}.max_amount", avalue)
                    else:
                        raise ValidationError("policy", f"unknown key {akey!r} in action {name!r}")
        out[key] = value
    return out


def _iso_date(value) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value) is not None
    except ValueError:
        return False


def _check_auto_pay(auto_pay) -> dict:
    """The card-statement auto-pay settings, validated and returned as given (defaults are overlaid on read):
    unknown keys are refused; dates are ISO strings because the settings row is JSONB."""
    if not isinstance(auto_pay, dict):
        raise ValidationError("auto_pay", "must be an object")
    out = {}
    for key, value in auto_pay.items():
        if key not in AUTO_PAY_DEFAULTS:
            raise ValidationError("auto_pay", f"unknown key {key!r}")
        if key == "enabled":
            if not isinstance(value, bool):
                raise ValidationError("auto_pay", f"{key!r} must be a boolean")
        elif key == "enabled_from":
            if value is not None and not _iso_date(value):
                raise ValidationError("auto_pay", f"{key!r} must be null or an ISO date")
        elif key in ("max_amount", "monthly_total"):
            _check_amount("auto_pay", key, value)
        elif key == "twin_window_days":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 30:
                raise ValidationError("auto_pay", f"{key!r} must be an integer in 0..30")
        elif key == "retry_days":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 365:
                raise ValidationError("auto_pay", f"{key!r} must be an integer in 0..365")
        elif not isinstance(value, list) or not all(_iso_date(d) for d in value):  # extra_holidays / extra_workdays
            raise ValidationError("auto_pay", f"{key!r} must be a list of ISO dates")
        out[key] = value
    effective = {**AUTO_PAY_DEFAULTS, **out}
    if effective["enabled"] and effective["enabled_from"] is None:
        raise ValidationError("auto_pay", "'enabled_from' is required when enabled")
    if set(effective["extra_holidays"]) & set(effective["extra_workdays"]):
        raise ValidationError("auto_pay", "a date cannot be in both 'extra_holidays' and 'extra_workdays'")
    return out


def _check_einvoice(einvoice) -> dict:
    """The e-invoice settings block, validated and returned as given (defaults are overlaid on read)."""
    if not isinstance(einvoice, dict):
        raise ValidationError("einvoice", "must be an object")
    bounds = {"date_window_days": (0, 7), "mute_prompt_after": (1, 10)}
    out = {}
    for key, value in einvoice.items():
        if key not in EINVOICE_DEFAULTS:
            raise ValidationError("einvoice", f"unknown key {key!r}")
        if key in bounds:
            low, high = bounds[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValidationError("einvoice", f"{key!r} must be an integer in {low}..{high}")
        elif not isinstance(value, bool):  # enabled / remind_unmatched
            raise ValidationError("einvoice", f"{key!r} must be a boolean")
        out[key] = value
    return out


def _account_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_settlement(db: Session, settlement) -> dict:
    """The brokerage settlement settings (spec §8), validated and returned with `target_accounts` keys normalised to
    int strings (defaults are overlaid on read): unknown keys are refused; `enabled_from` is an ISO date, required
    when `stand_in_enabled`; `target_accounts` maps a bank account id to another existing account of the same
    currency, one the bank's settlement source answers in (`SOURCE_CURRENCIES`); `twin_window_days` is an integer
    in 0..15; `dividend_category_id` null or an existing income category (the one `dividend_service.category_for`
    books into)."""
    if not isinstance(settlement, dict):
        raise ValidationError("settlement", "must be an object")
    out = {}
    for key, value in settlement.items():
        if key not in SETTLEMENT_DEFAULTS:
            raise ValidationError("settlement", f"unknown key {key!r}")
        if key == "stand_in_enabled":
            if not isinstance(value, bool):
                raise ValidationError("settlement", f"{key!r} must be a boolean")
        elif key == "enabled_from":
            if value is not None and not _iso_date(value):
                raise ValidationError("settlement", f"{key!r} must be null or an ISO date")
        elif key == "target_accounts":
            value = _check_targets(db, value)
        elif key == "twin_window_days":
            if not _account_id(value) or not 0 <= value <= 15:
                raise ValidationError("settlement", f"{key!r} must be an integer in 0..15")
        elif value is not None:  # dividend_category_id (#267: checked here, not first at booking time)
            category = db.get(Category, value) if _account_id(value) else None
            if category is None or category.kind != "income":
                raise ValidationError("settlement", f"{key!r} must be null or an existing income category id")
        out[key] = value
    effective = {**SETTLEMENT_DEFAULTS, **out}
    if effective["stand_in_enabled"] and effective["enabled_from"] is None:
        raise ValidationError("settlement", "'enabled_from' is required when stand_in_enabled")
    return out


def _check_targets(db: Session, targets) -> dict[str, int]:
    if not isinstance(targets, dict):
        raise ValidationError("settlement", "'target_accounts' must be an object")
    parsed: dict[int, int] = {}
    for key, value in targets.items():
        if not isinstance(key, str) or not key.isascii() or not key.isdigit():
            raise ValidationError("settlement", f"target_accounts key {key!r} is not an account id")
        if not _account_id(value):
            raise ValidationError("settlement", f"target_accounts value for {key!r} must be an account id")
        if int(key) == value:
            raise ValidationError("settlement", f"account {key} cannot be its own target")
        parsed[int(key)] = value
    ids = set(parsed) | set(parsed.values())
    accounts = {a.id: a for a in db.execute(select(Account).where(Account.id.in_(ids))).scalars()} if ids else {}
    for key, value in parsed.items():
        for account_id in (key, value):
            if account_id not in accounts:
                raise ValidationError("settlement", f"target_accounts: account {account_id} does not exist")
        if accounts[key].currency != accounts[value].currency:
            raise ValidationError("settlement", f"target_accounts: account {value} has a different currency than {key}")
        # PR #234 review finding 1: the bank's source (or, before the source is set, any known source) answers in
        # the pair's currency (`SOURCE_CURRENCIES`); Phase 1 is TWD only
        source = accounts[key].settlement_source
        supported = {SOURCE_CURRENCIES[source]} if source in SOURCE_CURRENCIES else set(SOURCE_CURRENCIES.values())
        if accounts[key].currency not in supported:
            raise ValidationError("settlement", f"target_accounts: account {key}'s currency {accounts[key].currency} "
                                                "is not one its settlement source answers in")
    return {str(key): value for key, value in parsed.items()}


def _check_siblings(db: Session, siblings) -> dict[str, list[int]]:
    """`{account id: [sibling account ids]}`: every account exists and is not archived; siblings share the key
    account's currency, are distinct and are not the key itself. Keys are normalised to int strings."""
    if not isinstance(siblings, dict):
        raise ValidationError("account_siblings", "must be an object")
    parsed: dict[int, list[int]] = {}
    for key, values in siblings.items():
        if not isinstance(key, str) or not key.isascii() or not key.isdigit():
            raise ValidationError("account_siblings", f"key {key!r} is not an account id")
        if not isinstance(values, list) or any(isinstance(v, bool) or not isinstance(v, int) for v in values):
            raise ValidationError("account_siblings", f"value for {key!r} must be a list of account ids")
        if len(set(values)) != len(values):
            raise ValidationError("account_siblings", f"siblings of {key} are not distinct")
        if int(key) in values:
            raise ValidationError("account_siblings", f"account {key} cannot be its own sibling")
        parsed[int(key)] = list(values)
    ids = set(parsed) | {v for values in parsed.values() for v in values}
    accounts = {a.id: a for a in db.execute(select(Account).where(Account.id.in_(ids))).scalars()} if ids else {}
    for key, values in parsed.items():
        for account_id in (key, *values):
            account = accounts.get(account_id)
            if account is None:
                raise ValidationError("account_siblings", f"account {account_id} does not exist")
            if account.is_archived:
                raise ValidationError("account_siblings", f"account {account_id} is archived")
        for sibling in values:
            if accounts[sibling].currency != accounts[key].currency:
                raise ValidationError("account_siblings", f"account {sibling} has a different currency than {key}")
    return {str(key): values for key, values in parsed.items()}


def reconciliation_policy(db: Session) -> dict:
    """The effective policy (defaults overlaid with the stored keys), SELECT only."""
    return read_reconciliation_settings(db)["policy"]


def account_siblings(db: Session, account_id: int) -> list[int]:
    """The sibling accounts configured for `account_id` (SELECT only)."""
    return list(read_reconciliation_settings(db)["account_siblings"].get(str(account_id)) or [])


def reconciliation_rules(db: Session) -> dict:
    """The matching rules (defaults overlaid with the stored keys), read without inserting the settings row: the
    reconcile transaction writes nothing outside its statement."""
    row = db.get(ReconciliationSettings, 1)
    data = (row.data or {}) if row is not None else {}
    version = _stored_rules_version(data)
    stored = data.get("rules") or {}
    effective, warned = normalise_stale_rules(stored, version)
    _warn_stale_rules(stored, version, warned)
    return {**RULE_DEFAULTS, **effective, "rules_version": version}


def get_reconciliation_settings(db: Session) -> dict:
    return _reconciliation_dict(_reconciliation_row(db))


def read_reconciliation_settings(db: Session) -> dict:
    """SELECT-only variant for read-only transactions (ruling 12): defaults (version 1, as the inserted row would have) when the row does not exist."""
    row = db.get(ReconciliationSettings, 1)
    return _reconciliation_dict(row if row is not None else ReconciliationSettings(id=1, data={}, version=1))


def read_auto_pay_settings(db: Session) -> dict:
    """The effective `auto_pay` block plus the settings `version` (SELECT-only)."""
    settings = read_reconciliation_settings(db)
    return {**settings["auto_pay"], "version": settings["version"]}


def read_settlement_settings(db: Session) -> dict:
    """The effective `settlement` block plus the settings `version` (SELECT-only)."""
    settings = read_reconciliation_settings(db)
    return {**settings["settlement"], "version": settings["version"]}


def read_einvoice_settings(db: Session) -> dict:
    """The effective `einvoice` block plus the settings `version` (SELECT-only)."""
    settings = read_reconciliation_settings(db)
    return {**settings["einvoice"], "version": settings["version"]}


EINVOICE_PREFERENCE_KEYS = frozenset({"remind_unmatched", "date_window_days", "mute_prompt_after"})


def merge_einvoice_preferences(db: Session, changes: dict) -> dict:
    """Set only the given owner preferences (`remind_unmatched`, `date_window_days`, `mute_prompt_after`) in the
    `einvoice` block, keeping every other key of the document, and bump `version`. The merged block goes through the
    PUT's `_check_einvoice`. Deliberately not `update_reconciliation_settings` (which replaces the whole document)."""
    if not changes or not set(changes) <= EINVOICE_PREFERENCE_KEYS:
        raise ValidationError("einvoice", f"preferences take only {sorted(EINVOICE_PREFERENCE_KEYS)}")
    row = _reconciliation_row(db, lock=True)
    data = dict(row.data or {})
    data["einvoice"] = _check_einvoice({**(data.get("einvoice") or {}), **changes})
    row.data = data
    row.version = row.version + 1
    db.flush()
    return read_einvoice_settings(db)


def merge_auto_pay_switch(db: Session, changes: dict) -> dict:
    """Set only `auto_pay.enabled` / `auto_pay.enabled_from` (the keys in `changes`), keeping every other key of the
    document, and bump `version` (the write-scope switch; `update_reconciliation_settings` is admin and replaces the
    whole document). The merged block passes `_check_auto_pay`, so on without a start date is refused."""
    unknown = set(changes) - {"enabled", "enabled_from"}
    if unknown or not changes:
        raise ValidationError("auto_pay", f"only 'enabled' and 'enabled_from' can be changed here, got {sorted(unknown)}")
    row = _reconciliation_row(db, lock=True)
    data = dict(row.data or {})
    data["auto_pay"] = _check_auto_pay({**(data.get("auto_pay") or {}), **changes})
    row.data = data
    row.version = row.version + 1
    db.flush()
    effective = {**AUTO_PAY_DEFAULTS, **data["auto_pay"]}
    return {"enabled": effective["enabled"], "enabled_from": effective["enabled_from"], "version": row.version}


def read_reconciliation_rules(db: Session) -> dict:
    settings = read_reconciliation_settings(db)
    row = db.get(ReconciliationSettings, 1)
    data = (row.data or {}) if row is not None else {}
    stored = data.get("rules") or {}
    _warn_stale_rules(stored, settings["rules_version"], normalise_stale_rules(stored, settings["rules_version"])[1])
    return {**settings["rules"], "rules_version": settings["rules_version"]}


def mapping_version(account_map: dict, composite_map: dict | None = None) -> str:
    """Stable 16-hex digest of both maps (the worker's `mapping_version` retry trigger). The envelope is hashed even
    when `composite_map` is empty, so the first deploy of this change re-tries every `mapping` failure once (spec §3)."""
    canonical = json.dumps({"account_map": account_map or {}, "composite_map": composite_map or {}}, sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()[:16]


def update_reconciliation_settings(db: Session, data: dict) -> dict:
    """Replace the settings data and bump `version`; the row is locked so concurrent saves bump it once each.
    `dirty_enabled` is the dirty-trigger kill switch the ledger triggers read (off unless true)."""
    _check_account_map(data.get("account_map", {}))
    composite = _check_composite_map(db, data.get("composite_map", {}), data.get("account_map", {}))
    if not isinstance(data.get("dirty_enabled", False), bool):
        raise ValidationError("dirty_enabled", "must be a boolean")
    rules = _check_rules(data.get("rules", {}))
    policy = _check_policy(data.get("policy", {}))
    auto_pay = _check_auto_pay(data.get("auto_pay", {}))
    settlement = _check_settlement(db, data.get("settlement", {}))
    einvoice = _check_einvoice(data.get("einvoice", {}))
    siblings = _check_siblings(db, data.get("account_siblings", {}))
    row = _reconciliation_row(db, lock=True)
    before = _reconciliation_dict(row)
    row.data = {**data, "composite_map": composite, "rules": rules, "policy": policy, "auto_pay": auto_pay,
                "settlement": settlement, "einvoice": einvoice, "account_siblings": siblings}
    row.version = row.version + 1
    if _effective_policy(policy) != before["policy"]:
        row.data = {**row.data, "policy_version": f"{POLICY_VERSION_PREFIX}-{row.version}"}
    else:
        row.data = {**row.data, "policy_version": before["policy_version"]}
    if {**RULE_DEFAULTS, **rules} != before["rules"]:
        row.data = {**row.data, "rules_version": f"{RULES_VERSION_PREFIX}-{row.version}"}
    else:
        row.data = {**row.data, "rules_version": before["rules_version"]}
    db.flush()
    return _reconciliation_dict(row)


# --- shared ---------------------------------------------------------------------

CREDIT_ONLY_FIELDS = (
    "due_rule", "due_value", "credit_limit", "combined_account_id", "credit_sharing_id", "auto_pay_account_id",
)


def _get(db: Session, model, row_id: int, label: str):
    row = db.get(model, row_id)
    if row is None:
        raise NotFoundError(f"{label} {row_id} not found")
    return row


def _unique_name(db: Session, model, name: str, own_id: int | None) -> None:
    other = db.scalar(select(model.id).where(model.name == name))
    if other is not None and other != own_id:
        raise ValidationError("name", f"{name!r} already exists")


def _count(db: Session, *criteria) -> int:
    return db.scalar(select(func.count()).select_from(LedgerEntry).where(*criteria))


def _reorder(db: Session, model, ids: list[int]) -> None:
    rows = {row.id: row for row in db.scalars(select(model).where(model.id.in_(ids)))}
    missing = [row_id for row_id in ids if row_id not in rows]
    if missing or len(set(ids)) != len(ids):
        raise ValidationError("ids", f"unknown or repeated ids: {missing or ids}")
    for position, row_id in enumerate(ids):
        rows[row_id].sort_order = position
    db.flush()


# --- accounts -------------------------------------------------------------------


def _check_combined(db: Session, self_id: int | None, combined_id: int) -> None:
    if combined_id == self_id:
        raise ValidationError("combined_account_id", "an account cannot be its own 主帳戶")
    target = db.get(Account, combined_id)
    if target is None or target.is_archived:
        raise ValidationError("combined_account_id", "must be an existing, non-archived account")
    seen: set[int] = set()
    current = target
    while current is not None and current.combined_account_id is not None:
        if current.combined_account_id == self_id or current.combined_account_id in seen:
            raise ValidationError("combined_account_id", "would form a 主帳戶 cycle")
        seen.add(current.id)
        current = db.get(Account, current.combined_account_id)


def _settlement_bound(db: Session, account: Account) -> bool:
    """PR #234 re-check finding 1, at the origin: the account carries a `settlement_source` or `valuation_source`, or
    is a key or a value of `settlement.target_accounts` — its currency is what the R7 writers re-check under their
    locks, so it is locked here (409 `currency_locked`) even while the account has no entries."""
    if account.settlement_source or account.valuation_source:
        return True
    targets = read_settlement_settings(db)["target_accounts"]
    return str(account.id) in targets or account.id in targets.values()


def _validate_account(db: Session, payload: AccountIn, account: Account | None) -> None:
    self_id = account.id if account is not None else None
    if not payload.is_credit:
        for field in CREDIT_ONLY_FIELDS:
            if getattr(payload, field) is not None:
                raise ValidationError(field, "only allowed when is_credit is true")
    if (payload.due_rule is None) != (payload.due_value is None):
        raise ValidationError("due_value", "due_rule and due_value are set together")
    _unique_name(db, Account, payload.name, self_id)
    if payload.group_id is not None and db.get(AccountGroup, payload.group_id) is None:
        raise ValidationError("group_id", f"account group {payload.group_id} not found")
    # The link targets are validated only when they change: an archived 主帳戶 or auto-pay account must not block
    # every later edit (a rename) of the accounts already linked to it.
    if payload.combined_account_id is not None and payload.combined_account_id != getattr(account, "combined_account_id", None):
        _check_combined(db, self_id, payload.combined_account_id)
    if payload.auto_pay_account_id is not None and payload.auto_pay_account_id != getattr(account, "auto_pay_account_id", None):
        target = db.get(Account, payload.auto_pay_account_id)
        if payload.auto_pay_account_id == self_id or target is None:
            raise ValidationError("auto_pay_account_id", "must be another existing, non-archived account")
        if target.is_credit or target.is_archived or target.currency != payload.currency:
            raise ValidationError("auto_pay_account_id", "must be a non-credit, non-archived account in the same currency")
    if account is not None and payload.currency != account.currency and _count(db, LedgerEntry.account_id == account.id):
        raise ValidationError("currency", "currency cannot change while the account has entries")
    if account is not None and payload.currency != account.currency and _settlement_bound(db, account):
        raise CodedConflictError("currency_locked", "currency cannot change while the account carries a portfolio "
                                                    "source or is in settlement.target_accounts")
    _check_sharing_members(db, payload, self_id)


# request-only / optional, written by hand
ACCOUNT_COLUMNS_EXCLUDE = {"credit_sharing_members", "cash_equivalent", "balance_alert_below"}


def _check_sharing_members(db: Session, payload: AccountIn, self_id: int | None) -> None:
    members = payload.credit_sharing_members
    if not members:
        return
    if not payload.is_credit:
        raise ValidationError("credit_sharing_members", "only allowed when is_credit is true")
    for member_id in members:
        if member_id == self_id:
            raise ValidationError("credit_sharing_members", "an account cannot share a limit with itself")
        member = db.get(Account, member_id)
        if member is None or not member.is_credit:
            raise ValidationError("credit_sharing_members", f"account {member_id} is not an existing credit account")


def _apply_sharing(db: Session, account: Account, previous: UUID | None, members: list[int]) -> None:
    """Give `{account} ∪ members` one credit_sharing_id and clear it from accounts that left the set.

    `members == []`: only this account leaves its set; the others keep sharing among themselves.
    `settings_locally_edited = True` is set on the account and on every member added or removed (their
    credit_sharing_id changed, so a re-import must keep it); members whose sharing is unchanged are not touched.
    Runs inside the request transaction, so the whole diff commits or none of it does.
    """
    if not members:
        account.credit_sharing_id = None
        account.settings_locally_edited = True
        db.flush()
        return
    sharing_id = previous or uuid4()
    keep = {account.id, *members}
    db.flush()
    current = set(db.scalars(select(Account.id).where(Account.credit_sharing_id == sharing_id)))
    removed, added = current - keep, keep - current
    if removed:
        db.execute(
            update(Account)
            .where(Account.id.in_(removed))
            .values(credit_sharing_id=None, settings_locally_edited=True)
            .execution_options(synchronize_session=False)
        )
    db.execute(
        update(Account)
        .where(Account.id.in_(keep))
        .values(credit_sharing_id=sharing_id)
        .execution_options(synchronize_session=False)
    )
    db.execute(
        update(Account)
        .where(Account.id.in_({account.id, *added}))
        .values(settings_locally_edited=True)
        .execution_options(synchronize_session=False)
    )
    db.flush()
    db.expire_all()


def create_account(db: Session, payload: AccountIn) -> int:
    _validate_account(db, payload, None)
    account = Account(**payload.model_dump(exclude=ACCOUNT_COLUMNS_EXCLUDE), settings_locally_edited=True,
                      cash_equivalent=bool(payload.cash_equivalent), balance_alert_below=payload.balance_alert_below)
    db.add(account)
    db.flush()
    if payload.credit_sharing_members is not None:
        _apply_sharing(db, account, account.credit_sharing_id, payload.credit_sharing_members)
    return account.id


def update_account(db: Session, account_id: int, payload: AccountIn) -> None:
    """Every column except moze_id; marks the settings as locally edited so a re-import keeps them (D19).

    With `credit_sharing_members` present, the sharing set is rebuilt from it (the sent `credit_sharing_id` is
    ignored); without it, `credit_sharing_id` is written as sent, as before.
    """
    # The account row first (FOR NO KEY UPDATE, the lock its own UPDATE takes; it does not conflict with an accrual
    # path's FOR KEY SHARE): its closing_day / parent are read stable, before this write holds any other lock.
    account = db.scalars(select(Account).where(Account.id == account_id).with_for_update(key_share=True)
                         .execution_options(populate_existing=True)).one_or_none()
    if account is None:
        raise NotFoundError(f"account {account_id} not found")
    _validate_account(db, payload, account)
    if payload.is_archived and not account.is_archived:
        schedule_entry_hooks.assert_not_referenced(db, account_id=account_id)
        # An archived account cannot be a link target: clear the links (and keep that across a re-import).
        db.execute(
            update(Account)
            .where(Account.auto_pay_account_id == account_id)
            .values(auto_pay_account_id=None, settings_locally_edited=True)
        )
    previous_sharing_id = account.credit_sharing_id
    _lock_rebucketed_rules(db, account, payload)
    before_own, before_closing = account.closing_day, reward_engine.card_closing_day(db, account)
    kind_changed = payload.is_credit != account.is_credit
    for field, value in payload.model_dump(exclude=ACCOUNT_COLUMNS_EXCLUDE).items():
        setattr(account, field, value)
    if payload.cash_equivalent is not None:  # omitted keeps the stored value (PR A2)
        account.cash_equivalent = payload.cash_equivalent
    # 提醒值 (add-balance-alerts D1): written when the request carries the key (null clears it); omitted, the stored
    # value stays, unless is_credit changed: the same number would then be compared with another figure.
    if "balance_alert_below" in payload.model_fields_set:
        account.balance_alert_below = payload.balance_alert_below
    elif kind_changed:
        account.balance_alert_below = None
    account.settings_locally_edited = True
    db.flush()
    if payload.credit_sharing_members is not None:
        _apply_sharing(db, account, previous_sharing_id, payload.credit_sharing_members)
    _rebucket_rewards(db, account, before_own, before_closing)


def _lock_rebucketed_rules(db: Session, account: Account, payload: AccountIn) -> None:
    """P12 card tier, then rule tier, of a write that changes what a card's reward windows resolve to (its own
    closing_day or its combined parent), before the account row changes and before any other engine lock:

    1. the card rows FOR UPDATE NOWAIT in id order (`lock_cards_for_write`): the card, its old and new parent (a
       re-parent is a card write on both parents, so a parent's set of children only changes under its lock), and,
       when its own closing_day changes, its combined children without their own closing_day (their effective
       closing_day changes). The children are listed again under the lock until the set is stable.
    2. the rules of every card whose windows move, FOR UPDATE NOWAIT (`lock_rules_for_write`).

    Then the rule-writer order (statement rows NOWAIT -> sources NOWAIT -> windows NOWAIT). This transaction holds
    no tier-1 row before step 1: only its own account row (FOR NO KEY UPDATE, `update_account`), the archive's
    auto-pay clear (an UPDATE of other account rows) and, NOWAIT, the account rows its credit-sharing rebuild will
    UPDATE. It takes no card or rule FOR KEY SHARE / FOR SHARE before step 1 (no upgrade), and from step 1 on it
    never waits on a card, rule, statement, source or window lock: a held row is the retryable 409 `retry`."""
    own = payload.closing_day != account.closing_day
    parent = payload.combined_account_id != account.combined_account_id
    if not own and not parent:
        return
    cards = {account.id}
    if parent:
        cards |= {account.combined_account_id, payload.combined_account_id} - {None}

    def children() -> set[int]:
        if not own:
            return set()
        return set(db.scalars(select(Account.id).where(
            Account.combined_account_id == account.id, Account.closing_day.is_(None), Account.id != account.id)))

    if payload.credit_sharing_members is not None:  # `_apply_sharing` UPDATEs these after the card lock
        sharing = set(payload.credit_sharing_members)
        if account.credit_sharing_id is not None:
            sharing |= set(db.scalars(select(Account.id).where(Account.credit_sharing_id == account.credit_sharing_id)))
        reward_engine.lock_other_accounts_nowait(db, sharing - {account.id})
    while True:
        reward_engine.lock_cards_for_write(db, cards)
        more = children() - cards
        if not more:
            break
        cards |= more
    moved = {account.id} | children()
    reward_engine.lock_rules_for_write(
        db, db.scalars(select(RewardRule.id).where(RewardRule.account_id.in_(sorted(moved)))))


def _rebucket_rewards(db: Session, account: Account, before_own: int | None, before_closing: int | None) -> None:
    """Reward engine spec 5.1: a card whose effective closing day changed re-buckets its estimated accruals, and so
    does every child card whose closing day resolves through it (combined_account_id, own closing_day null). P6
    first for each card: statement rows before accrual locks (P12); then every card's rules in ONE recompute, so the
    sources of all the cards are locked before any window (P12 tiers 1-2)."""
    cards = []
    if reward_engine.card_closing_day(db, account) != before_closing:
        cards.append(account.id)
    if account.closing_day != before_own:
        cards += list(db.scalars(
            select(Account.id)
            .where(Account.combined_account_id == account.id, Account.closing_day.is_(None), Account.id != account.id)
            .order_by(Account.id)
        ))
    for card_id in cards:
        reward_engine.mark_early_rechecks(db, card_id)
    reward_engine.recompute_accounts(db, cards)


def delete_account(db: Session, account_id: int) -> None:
    account = _get(db, Account, account_id, "account")
    # P12 card tier: deleting a parent re-parents its combined children (combined_account_id -> NULL), so the
    # children without their own closing_day get a new effective closing_day: a card write. The account and its
    # children FOR UPDATE NOWAIT first (before the reference counts, so no rule or entry appears on them meanwhile),
    # then the moved children's rules FOR UPDATE NOWAIT; their estimates are re-bucketed after the update.
    cards: set[int] = {account_id}
    while True:  # the children listed again under the lock until stable (a re-parent onto it commits meanwhile)
        reward_engine.lock_cards_for_write(db, cards)
        children = set(db.scalars(select(Account.id).where(Account.combined_account_id == account_id)))
        if children <= cards:
            break
        cards |= children
    moved = sorted(db.scalars(select(Account.id).where(
        Account.combined_account_id == account_id, Account.closing_day.is_(None))))
    reward_engine.lock_rules_for_write(db, db.scalars(select(RewardRule.id).where(RewardRule.account_id.in_(moved))))
    schedule_entry_hooks.assert_not_referenced(db, account_id=account_id)
    entries = _count(db, LedgerEntry.account_id == account_id)
    if entries:
        raise ConflictError(f"account has {entries} entries; set is_archived instead of deleting it")
    rule = db.scalar(
        select(RewardRule.id)
        .where(or_(RewardRule.account_id == account_id, RewardRule.reward_account_id == account_id))
        .limit(1)
    )
    if rule is not None:
        raise ConflictError("account is used by reward rules; set is_archived instead of deleting it")
    auto_pay = db.scalar(
        select(StatementAutoPay.id)
        .where(or_(StatementAutoPay.card_account_id == account_id, StatementAutoPay.pay_account_id == account_id))
        .limit(1)
    )
    if auto_pay is not None:  # the FK is RESTRICT: refuse with 409 instead of an IntegrityError
        raise ConflictError("account is used by card auto-pay records; set is_archived instead of deleting it")
    # Accounts whose links are cleared changed settings, so a re-import must keep that (settings_locally_edited).
    db.execute(
        update(Account)
        .where(Account.combined_account_id == account_id)
        .values(combined_account_id=None, settings_locally_edited=True)
    )
    db.execute(
        update(Account)
        .where(Account.auto_pay_account_id == account_id)
        .values(auto_pay_account_id=None, settings_locally_edited=True)
    )
    db.execute(update(Category).where(Category.default_account_id == account_id).values(default_account_id=None))
    db.delete(account)
    db.flush()
    for card_id in moved:  # P6 first (statement rows before accrual locks), then one recompute (P12)
        reward_engine.mark_early_rechecks(db, card_id)
    reward_engine.recompute_accounts(db, moved)


def _set_pinned(db: Session, model, row_id: int, label: str, pinned: bool) -> None:
    """Write `is_pinned` and nothing else. On a model with `updated_at` (`Account`, through `TimestampMixin`) a plain
    ORM assignment would also fire `onupdate=now()` and move the timestamp, so the statement names `updated_at`
    itself and hands it its own value back. The loaded row is then expired, so the read that answers the request
    comes from the database."""
    row = _get(db, model, row_id, label)
    values = {"is_pinned": pinned}
    if "updated_at" in model.__table__.c:
        values["updated_at"] = model.__table__.c.updated_at
    db.flush()
    db.execute(update(model).where(model.id == row_id).values(**values), execution_options={"synchronize_session": False})
    db.expire(row)


def set_account_pinned(db: Session, account_id: int, pinned: bool) -> None:
    """釘選 / 取消釘選. A display mark only: unlike `update_account` it leaves `settings_locally_edited` alone, so
    pinning an imported account does not stop the next MOZE backup import from refreshing its settings; `updated_at`
    stays as it was too."""
    _set_pinned(db, Account, account_id, "account", pinned)


def set_category_pinned(db: Session, category_id: int, pinned: bool) -> None:
    """釘選 / 取消釘選 of a main category or a sub-category; nothing else on the row changes (`category` has no
    timestamp column today; `_set_pinned` keeps one if it ever gets it)."""
    _set_pinned(db, Category, category_id, "category", pinned)


def reset_settings_flag(db: Session, account_id: int) -> None:
    """Let the next backup import overwrite this account's settings again (還原 MOZE 設定)."""
    _get(db, Account, account_id, "account").settings_locally_edited = False
    db.flush()


# --- account groups -------------------------------------------------------------


def _group_dict(group: AccountGroup) -> dict:
    return {"id": group.id, "name": group.name, "sort_order": group.sort_order, "moze_id": group.moze_id}


def list_groups(db: Session) -> list[dict]:
    return [_group_dict(g) for g in db.scalars(select(AccountGroup).order_by(AccountGroup.sort_order, AccountGroup.name))]


def create_group(db: Session, payload: AccountGroupIn) -> int:
    _unique_name(db, AccountGroup, payload.name, None)
    group = AccountGroup(name=payload.name, sort_order=payload.sort_order)
    db.add(group)
    db.flush()
    return group.id


def update_group(db: Session, group_id: int, payload: AccountGroupIn) -> None:
    group = _get(db, AccountGroup, group_id, "account group")
    _unique_name(db, AccountGroup, payload.name, group_id)
    group.name, group.sort_order = payload.name, payload.sort_order
    db.flush()


def delete_group(db: Session, group_id: int) -> None:
    group = _get(db, AccountGroup, group_id, "account group")
    accounts = db.scalar(select(func.count()).select_from(Account).where(Account.group_id == group_id))
    if accounts:
        raise ConflictError(f"account group has {accounts} accounts")
    db.delete(group)
    db.flush()


def reorder_groups(db: Session, ids: list[int]) -> None:
    _reorder(db, AccountGroup, ids)


# --- categories -----------------------------------------------------------------


def _category_dict(category: Category, parent: Category | None) -> dict:
    return {
        "id": category.id,
        "kind": category.kind,
        "parent_id": category.parent_id,
        "name": category.name,
        "icon": category.icon or (parent.icon if parent is not None else None),
        "color": category.color or (parent.color if parent is not None else None),
        "sort_order": category.sort_order,
        "is_hidden": category.is_hidden,
        "is_pinned": category.is_pinned,
        "default_account_id": category.default_account_id,
        "default_project_id": category.default_project_id,
        "moze_id": category.moze_id,
        "children": [],
    }


def list_categories(db: Session, kind: str) -> list[dict]:
    """Two-level tree ordered by sort_order then name; sub-categories inherit a missing icon or colour."""
    rows = list(
        db.scalars(select(Category).where(Category.kind == kind).order_by(Category.sort_order, Category.name, Category.id))
    )
    mains = {row.id: row for row in rows if row.parent_id is None}
    tree = {row_id: _category_dict(row, None) for row_id, row in mains.items()}
    for row in rows:
        if row.parent_id in tree:
            tree[row.parent_id]["children"].append(_category_dict(row, mains[row.parent_id]))
    return list(tree.values())


def get_category(db: Session, category_id: int) -> dict:
    category = _get(db, Category, category_id, "category")
    parent = db.get(Category, category.parent_id) if category.parent_id is not None else None
    node = _category_dict(category, parent)
    if parent is None:
        node["children"] = [
            _category_dict(child, category)
            for child in db.scalars(
                select(Category)
                .where(Category.parent_id == category.id)
                .order_by(Category.sort_order, Category.name, Category.id)
            )
        ]
    return node


def _validate_category(db: Session, payload: CategoryIn, category: Category | None) -> None:
    if payload.kind in SYSTEM_KINDS:
        raise ValidationError("kind", f"{payload.kind} uses a single fixed category")
    if category is not None and payload.kind != category.kind:
        raise ValidationError("kind", "a category cannot change kind")
    if payload.parent_id is not None:
        parent = db.get(Category, payload.parent_id)
        if (
            parent is None
            or parent.kind != payload.kind
            or parent.parent_id is not None
            or (category is not None and parent.id == category.id)
        ):
            raise ValidationError("parent_id", "parent must be another main category of the same kind")
        if category is not None and db.scalar(select(Category.id).where(Category.parent_id == category.id).limit(1)):
            raise ValidationError("parent_id", "a main category with sub-categories cannot become a sub-category")
    parent_filter = Category.parent_id.is_(None) if payload.parent_id is None else Category.parent_id == payload.parent_id
    # the key lock first (#291): the duplicate check then sees any concurrent creator's commit, and the INSERT or rename
    # never waits on another transaction's uncommitted row of this key
    category_keys.lock_category_key(db, payload.kind, payload.parent_id, payload.name)
    duplicate = db.scalar(
        select(Category.id).where(Category.kind == payload.kind, parent_filter, Category.name == payload.name)
    )
    if duplicate is not None and (category is None or duplicate != category.id):
        raise ValidationError("name", f"{payload.name!r} already exists here")


def create_category(db: Session, payload: CategoryIn) -> int:
    _validate_category(db, payload, None)
    category = Category(**payload.model_dump())
    db.add(category)
    db.flush()
    return category.id


def update_category(db: Session, category_id: int, payload: CategoryIn) -> None:
    category = _get(db, Category, category_id, "category")
    _validate_category(db, payload, category)
    if payload.is_hidden and not category.is_hidden:
        schedule_entry_hooks.assert_not_referenced(db, category_id=category_id)
    for field, value in payload.model_dump().items():
        setattr(category, field, value)
    db.flush()


def delete_category(db: Session, category_id: int) -> None:
    # The row lock first, the reference counts after it as statements of their own: a reward rule write that lists
    # this category holds it FOR KEY SHARE until its commit (`reward_rule_service._normalise_excluded_categories`),
    # so this waits for it and the count below then sees its list (the list has no foreign key to refuse the delete).
    db.execute(select(Category.id).where(Category.id == category_id).with_for_update())
    category = _get(db, Category, category_id, "category")
    schedule_entry_hooks.assert_not_referenced(db, category_id=category_id)
    entries = _count(db, LedgerEntry.category_id == category_id)
    if entries:
        raise ConflictError(f"category is used by {entries} entries; hide it instead")
    rules = db.scalar(
        select(func.count()).select_from(RewardRule).where(RewardRule.excluded_category_ids.any(category_id))
    )
    if rules:
        raise ConflictError(f"category is excluded by {rules} reward rules; remove it from them first")
    if db.scalar(select(Category.id).where(Category.parent_id == category_id).limit(1)) is not None:
        raise ConflictError("category has sub-categories")
    db.delete(category)
    db.flush()


def reorder_categories(db: Session, ids: list[int]) -> None:
    _reorder(db, Category, ids)


# --- projects -------------------------------------------------------------------


def _project_dict(project: Project) -> dict:
    return {
        "id": project.id, "name": project.name, "is_archived": project.is_archived,
        "sort_order": project.sort_order, "moze_id": project.moze_id,
        "exclude_from_reports": project.exclude_from_reports,
    }


def list_projects(db: Session) -> list[dict]:
    rows = db.scalars(select(Project).order_by(Project.is_archived, Project.sort_order, Project.name))
    return [_project_dict(project) for project in rows]


def create_project(db: Session, payload: ProjectIn) -> int:
    _unique_name(db, Project, payload.name, None)
    project = Project(**payload.model_dump())
    db.add(project)
    db.flush()
    return project.id


def update_project(db: Session, project_id: int, payload: ProjectIn) -> None:
    project = _get(db, Project, project_id, "project")
    _unique_name(db, Project, payload.name, project_id)
    if payload.is_archived and not project.is_archived:
        schedule_entry_hooks.assert_not_referenced(db, project_id=project_id)
    for field, value in payload.model_dump().items():
        setattr(project, field, value)
    db.flush()


def delete_project(db: Session, project_id: int) -> None:
    project = _get(db, Project, project_id, "project")
    schedule_entry_hooks.assert_not_referenced(db, project_id=project_id)
    entries = _count(db, LedgerEntry.project_id == project_id)
    if entries:
        raise ConflictError(f"project is used by {entries} entries; archive it instead")
    if db.scalar(select(RewardRule.id).where(RewardRule.reward_project_id == project_id).limit(1)) is not None:
        raise ConflictError("project is used by reward rules; archive it instead")
    db.execute(update(Category).where(Category.default_project_id == project_id).values(default_project_id=None))
    db.delete(project)
    db.flush()


# --- counterparties -------------------------------------------------------------


def _open_amounts(db: Session) -> dict[int, list[dict]]:
    """Per counterparty and currency: −Σ amount over its receivable and payable entries (settlements included).

    Closed debts (`is_closed`) and the settlements linked to them are left out: they count as settled. A
    settlement linked to an original in another currency counts in that original's currency at its settled value
    (its `original_amount` when that is in the original's currency, else nothing).
    """
    closed = select(LedgerEntry.id).where(LedgerEntry.is_closed).scalar_subquery()
    target = aliased(LedgerEntry)
    # A linked settlement in another currency counts in its target's currency, at its settled value (0 without an
    # original amount); every other row keeps its own currency and amount.
    cross = and_(target.id.is_not(None), target.currency != LedgerEntry.currency)
    bucket = case((cross, target.currency), else_=LedgerEntry.currency)
    value = case((cross, settled_value(LedgerEntry, target.currency)), else_=LedgerEntry.amount)
    rows = db.execute(
        select(LedgerEntry.counterparty_id, bucket, func.sum(value))
        .outerjoin(target, target.id == LedgerEntry.settles_entry_id)
        .where(
            LedgerEntry.counterparty_id.is_not(None),
            LedgerEntry.kind.in_(("receivable", "payable")),
            ~LedgerEntry.is_closed,
            or_(LedgerEntry.settles_entry_id.is_(None), LedgerEntry.settles_entry_id.not_in(closed)),
        )
        .group_by(LedgerEntry.counterparty_id, bucket)
        .order_by(bucket)
    )
    amounts: dict[int, list[dict]] = {}
    for counterparty_id, currency, total in rows:
        if total != 0:
            amounts.setdefault(counterparty_id, []).append({"currency": currency, "amount": -total})
    return amounts


def _open_counts(db: Session) -> dict[int, int]:
    """Per counterparty: its open receivable / payable originals (the `GET /entries?open=true` definition)."""
    rows = db.execute(
        select(LedgerEntry.counterparty_id, func.count())
        .where(LedgerEntry.counterparty_id.is_not(None), open_debt_filter())
        .group_by(LedgerEntry.counterparty_id)
    )
    return {counterparty_id: count for counterparty_id, count in rows}


def list_counterparties(db: Session) -> list[dict]:
    amounts = _open_amounts(db)
    counts = _open_counts(db)
    return [
        {
            "id": row.id, "name": row.name, "moze_id": row.moze_id, "open_amounts": amounts.get(row.id, []),
            "open_count": counts.get(row.id, 0),
        }
        for row in db.scalars(select(Counterparty).order_by(Counterparty.name))
    ]


def create_counterparty(db: Session, payload: CounterpartyIn) -> int:
    _unique_name(db, Counterparty, payload.name, None)
    counterparty = Counterparty(name=payload.name)
    db.add(counterparty)
    db.flush()
    return counterparty.id


def update_counterparty(db: Session, counterparty_id: int, payload: CounterpartyIn) -> None:
    """Rename; entries reference the row, so every listing shows the new name."""
    counterparty = _get(db, Counterparty, counterparty_id, "counterparty")
    _unique_name(db, Counterparty, payload.name, counterparty_id)
    counterparty.name = payload.name
    db.flush()


def delete_counterparty(db: Session, counterparty_id: int) -> None:
    counterparty = _get(db, Counterparty, counterparty_id, "counterparty")
    schedule_entry_hooks.assert_not_referenced(db, counterparty_id=counterparty_id)
    entries = _count(db, LedgerEntry.counterparty_id == counterparty_id)
    if entries:
        raise ConflictError(f"counterparty is used by {entries} entries")
    db.delete(counterparty)
    db.flush()
