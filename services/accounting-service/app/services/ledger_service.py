"""Read-only ledger queries (design D10, D14, D15, D17).

Balances count entries whose posted_date is not after the reference day (default today);
listings use the canonical order (entry_date, entry_time NULLS FIRST, seq) or its exact reverse.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Iterable
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from ..models import (
    MOZE_SOURCES,
    Account,
    AccountGroup,
    AccountLogoImage,
    AccountStatement,
    Category,
    Counterparty,
    EinvoiceItem,
    EinvoiceLink,
    EntryGroup,
    EntryRewardRule,
    FxRate,
    LedgerEntry,
    Preference,
    Project,
    RewardAccrual,
    RewardRule,
    StatementRevision,
)
from . import report_rules, valuation_service
from .account_logo_service import HASH_PREFIX
from .moze_import_service import import_locked
from .settled_value import settled_value
from .statements import retired

LEDGER_TZ = ZoneInfo("Asia/Taipei")  # ledger dates are naive Taipei dates (D8)
DEFAULT_MAIN_CURRENCY = "TWD"
AMOUNT_QUANTUM = report_rules.AMOUNT_QUANTUM
EXPENSE_KINDS = report_rules.EXPENSE_KINDS
INCOME_KINDS = report_rules.INCOME_KINDS
PERIOD_INCOME_KINDS = ("income", "interest", "discount")  # period_summary reports rewards separately
# A bank's closing date drifts a few days around the configured closing day (weekends, holidays): period_summary
# takes the statement that ends nearest to date_to within this many days. Statements are monthly, so the window
# never holds two cycles' statements for the same reason.
STATEMENT_MATCH_DAYS = 5

CANONICAL_ORDER = (LedgerEntry.entry_date, LedgerEntry.entry_time.asc().nulls_first(), LedgerEntry.seq)
NEWEST_FIRST = (LedgerEntry.entry_date.desc(), LedgerEntry.entry_time.desc().nulls_last(), LedgerEntry.seq.desc())

REWARD_RULE_FIELDS = (
    "id", "account_id", "name", "method", "rate", "fixed_amount", "unit_spend", "unit_reward", "spend_rounding",
    "window", "posting", "delay_days",
    "post_month_offset", "post_day", "txn_rounding", "total_rounding", "total_cap", "shared_cap_id", "is_basic",
    "excluded_category_ids", "reward_account_id", "reward_project_id", "starts_on", "ends_on", "is_enabled",
    "description", "sort_order", "moze_id",
)
ACCOUNT_FIELDS = (
    "id", "name", "currency", "opening_balance", "group_id", "icon", "logo", "color", "is_archived", "include_in_total",
    "is_credit", "closing_day", "due_rule", "due_value", "credit_limit", "combined_account_id", "credit_sharing_id",
    "auto_pay_account_id", "fx_fee_pct", "fx_fee_rounding", "fx_fee_refundable", "cash_equivalent", "sort_order",
    "settings_locally_edited", "moze_id", "settlement_source", "valuation_source", "balance_alert_below", "is_pinned",
)


def _today() -> date:
    """Today in the ledger time zone (Asia/Taipei), not the server's local date."""
    return datetime.now(LEDGER_TZ).date()


def _plain(value: Decimal) -> str:
    """Decimal without trailing zeros or exponent: 3.0000 → '3', 0.5000 → '0.5'."""
    return format(value.normalize(), "f")


def main_currency(db: Session) -> str:
    """The preference's main currency, without creating the preference row."""
    return db.scalar(select(Preference.main_currency).where(Preference.id == 1)) or DEFAULT_MAIN_CURRENCY


def latest_rates(db: Session, bases: Iterable[str], quote: str) -> dict[str, Decimal]:
    """Latest cached rate base→quote for each base (1 for quote itself); falls back to 1 / (quote→base)."""
    bases = set(bases)
    rates: dict[str, Decimal] = {}
    wanted = {base for base in bases if base != quote}
    if quote in bases:
        rates[quote] = Decimal(1)
    if not wanted:
        return rates
    direct = db.execute(
        select(FxRate.base, FxRate.rate)
        .where(FxRate.quote == quote, FxRate.base.in_(wanted))
        .distinct(FxRate.base)
        .order_by(FxRate.base, FxRate.date.desc())
    )
    rates.update({base: rate for base, rate in direct})
    missing = wanted - set(rates)
    if missing:
        inverse = db.execute(
            select(FxRate.quote, FxRate.rate)
            .where(FxRate.base == quote, FxRate.quote.in_(missing))
            .distinct(FxRate.quote)
            .order_by(FxRate.quote, FxRate.date.desc())
        )
        rates.update({base: Decimal(1) / rate for base, rate in inverse})
    return rates


_convert = report_rules.convert


def _posted_sum(as_of: date):
    return func.coalesce(func.sum(LedgerEntry.amount).filter(LedgerEntry.posted_date <= as_of), 0)


def account_balance(db: Session, account_id: int, as_of: date | None = None) -> Decimal:
    """opening_balance + Σ amount over entries posted on or before `as_of` (default today)."""
    as_of = as_of or _today()
    balance = db.scalar(
        select(Account.opening_balance + _posted_sum(as_of))
        .outerjoin(LedgerEntry, LedgerEntry.account_id == Account.id)
        .where(Account.id == account_id)
        .group_by(Account.id)
    )
    if balance is None:
        raise LookupError(f"account {account_id} not found")
    return balance


def _rule_summary(rule: RewardRule) -> str:
    if rule.method == "percent" and rule.rate is not None:
        return f"{rule.name} {_plain(rule.rate)}%"
    if rule.method == "fixed" and rule.fixed_amount is not None:
        return f"{rule.name} {_plain(rule.fixed_amount)}"
    return rule.name


def _rules_by_account(db: Session, account_ids: Iterable[int]) -> dict[int, list[RewardRule]]:
    rules: dict[int, list[RewardRule]] = defaultdict(list)
    for rule in db.scalars(
        select(RewardRule)
        .where(RewardRule.account_id.in_(list(account_ids)))
        .order_by(RewardRule.sort_order, RewardRule.id)
    ):
        rules[rule.account_id].append(rule)
    return rules


def rule_out(rule: RewardRule) -> dict:
    return {field: getattr(rule, field) for field in REWARD_RULE_FIELDS}


def _account_rows(
    db: Session, *, include_archived: bool, account_id: int | None = None, as_of: date | None = None
) -> list[dict]:
    """AccountOut dicts. Balances (posted on or before `as_of`, default today), available credit and
    conversions are computed over every account; entry_count counts every entry regardless of `as_of`."""
    as_of = as_of or _today()
    entry_count = func.count(LedgerEntry.id).label("entry_count")
    logo_hash_sq = (
        select(func.substr(AccountLogoImage.sha256, 1, HASH_PREFIX))
        .where(AccountLogoImage.account_id == Account.id)
        .correlate(Account)
        .scalar_subquery()
        .label("logo_hash")
    )
    rows = db.execute(
        select(
            Account,
            AccountGroup.name.label("group_name"),
            (Account.opening_balance + _posted_sum(as_of)).label("balance"),
            entry_count,
            logo_hash_sq,
        )
        .outerjoin(AccountGroup, AccountGroup.id == Account.group_id)
        .outerjoin(LedgerEntry, LedgerEntry.account_id == Account.id)
        .group_by(Account.id, AccountGroup.id)
        .order_by(
            AccountGroup.sort_order.asc().nulls_last(),
            AccountGroup.id.asc().nulls_last(),
            Account.sort_order,
            Account.name,
        )
    ).all()
    balances = {account.id: balance for account, _, balance, _, _ in rows}
    by_id = {account.id: account for account, _, _, _, _ in rows}
    shared_balances: dict = defaultdict(Decimal)
    for account, _, balance, _, _ in rows:
        if account.credit_sharing_id is not None:
            shared_balances[account.credit_sharing_id] += balance

    def _master_of(acc: Account) -> Account | None:
        cid = acc.combined_account_id
        if cid is None or cid == acc.id:
            return None
        return by_id.get(cid)

    family_children: dict[int, list[Account]] = defaultdict(list)
    for account, _, _, _, _ in rows:
        master = _master_of(account)
        if master is not None and _master_of(master) is None:
            family_children[master.id].append(account)

    family_balances: dict[int, Decimal] = {}
    for master_id, children in family_children.items():
        members = [by_id[master_id], *children]
        if len({m.currency for m in members}) == 1 and not any(m.valuation_source for m in members):
            total = sum((balances[m.id] for m in members), Decimal("0"))
            for member in members:
                family_balances[member.id] = total

    def _family_root(acc: Account) -> int:
        """Id at the end of the 主帳戶 chain; on a cycle (writes refuse one) its lowest id, so the walk ends."""
        path: list[int] = []
        while (master := _master_of(acc)) is not None:
            if acc.id in path:
                return min(path[path.index(acc.id):])
            path.append(acc.id)
            acc = master
        return acc.id

    # Payments are booked on the master and purchases on each card, so only one shared limit holding the whole family
    # gives a usable figure (#554). Nested chains and archived members count, unlike in family_balance.
    family_sharing: dict[int, list] = defaultdict(list)
    for account in by_id.values():
        family_sharing[_family_root(account)].append(account.credit_sharing_id)
    split_families = {
        root for root, sharing in family_sharing.items()
        if len(sharing) > 1 and (None in sharing or len(set(sharing)) > 1)
    }

    main = main_currency(db)
    rates = latest_rates(db, {account.currency for account, _, _, _, _ in rows}, main)
    visible = [
        row for row in rows
        if (include_archived or not row[0].is_archived) and (account_id is None or row[0].id == account_id)
    ]
    rules = _rules_by_account(db, [account.id for account, _, _, _, _ in visible])

    result = []
    for account, group_name, balance, count, logo_hash in visible:
        available = None
        if account.is_credit and account.credit_limit is not None and _family_root(account) not in split_families:
            used = shared_balances[account.credit_sharing_id] if account.credit_sharing_id else balances[account.id]
            available = account.credit_limit + used
        item = {field: getattr(account, field) for field in ACCOUNT_FIELDS}
        balance_kind, stale, valuation = "ledger", False, None
        if account.valuation_source:
            # Spec §5: display the portfolio's market total; the ledger figure stays in account_balance & co.
            balance_kind = "valuation"
            valuation = valuation_service.valuation_for(db, account, as_of)
            stale = valuation is None or valuation["stale"]
            balance = valuation["value"] if valuation is not None and valuation["complete"] else None
        item.update(
            {
                "group_name": group_name,
                "logo_hash": logo_hash,
                "balance": balance,
                "balance_main": None if balance is None else (
                    balance if account.currency == main else _convert(balance, rates.get(account.currency))
                ),
                "family_balance": family_balances.get(account.id),
                "combined_child_ids": sorted(child.id for child in family_children.get(account.id, ())),
                "balance_kind": balance_kind,
                "stale": stale,
                "valuation": valuation,
                "entry_count": count,
                "available_credit": available,
                "rule_summaries": [_rule_summary(rule) for rule in rules[account.id] if rule.is_enabled],
                "note": account.note,
                "reward_rules": [rule_out(rule) for rule in rules[account.id]],
            }
        )
        result.append(item)
    return result


def list_accounts(db: Session, *, include_archived: bool = False, as_of: date | None = None) -> list[dict]:
    return _account_rows(db, include_archived=include_archived, as_of=as_of)


def get_account(db: Session, account_id: int, *, as_of: date | None = None) -> dict | None:
    rows = _account_rows(db, include_archived=True, account_id=account_id, as_of=as_of)
    if not rows:
        return None
    account = rows[0]
    sharing_id = account["credit_sharing_id"]
    account["credit_sharing_members"] = (
        []
        if sharing_id is None
        else list(
            db.scalars(
                select(Account.id)
                .where(Account.credit_sharing_id == sharing_id, Account.id != account_id)
                .order_by(Account.id)
            )
        )
    )
    return account


def list_reward_rules(db: Session, account_id: int) -> list[dict]:
    return [rule_out(rule) for rule in _rules_by_account(db, [account_id])[account_id]]


def _running_subquery(account_ids: list[int] | None):
    """running_balance per entry: opening + Σ posted amounts up to and including it, in canonical order."""
    today = _today()
    posted_amount = case((LedgerEntry.posted_date <= today, LedgerEntry.amount), else_=0)
    stmt = (
        select(
            LedgerEntry.id.label("entry_id"),
            (
                Account.opening_balance
                + func.sum(posted_amount).over(
                    partition_by=LedgerEntry.account_id, order_by=CANONICAL_ORDER, rows=(None, 0)
                )
            ).label("running_balance"),
        )
        .join(Account, Account.id == LedgerEntry.account_id)
    )
    if account_ids is not None:
        stmt = stmt.where(LedgerEntry.account_id.in_(account_ids))
    return stmt.subquery()


def _text_filter(q: str, *, include_invoice_items: bool = False):
    pattern = _like_pattern(q)
    group_match = (
        select(EntryGroup.id)
        .where(
            EntryGroup.id == LedgerEntry.group_id,
            or_(
                EntryGroup.name.ilike(pattern, escape="\\"),
                EntryGroup.merchant.ilike(pattern, escape="\\"),
                EntryGroup.description.ilike(pattern, escape="\\"),
            ),
        )
        .correlate(LedgerEntry)
        .exists()
    )
    clauses = [
        LedgerEntry.name.ilike(pattern, escape="\\"),
        LedgerEntry.merchant.ilike(pattern, escape="\\"),
        LedgerEntry.description.ilike(pattern, escape="\\"),
        group_match,  # rows are titled by their group's name, so group-level fields are searchable too
    ]
    if include_invoice_items:  # linked invoices only (entry link or group link); an unlinked invoice never matches
        clauses.append(
            select(EinvoiceLink.invoice_id)
            .join(EinvoiceItem, EinvoiceItem.invoice_id == EinvoiceLink.invoice_id)
            .where(
                or_(EinvoiceLink.entry_id == LedgerEntry.id,
                    and_(LedgerEntry.group_id.is_not(None), EinvoiceLink.group_id == LedgerEntry.group_id)),
                EinvoiceItem.name.ilike(pattern, escape="\\"),
            )
            .correlate(LedgerEntry)
            .exists()
        )
    return or_(*clauses)


def _settled_sum():
    """Σ settled value of the settlements linked to the outer `LedgerEntry` row, in its currency (correlated scalar
    subquery): a same-currency settlement counts its amount, one in another currency its original amount when that
    is in this row's currency, else nothing."""
    settlement = aliased(LedgerEntry)
    return (
        select(func.coalesce(func.sum(settled_value(settlement, LedgerEntry.currency)), 0))
        .where(settlement.settles_entry_id == LedgerEntry.id)
        .correlate(LedgerEntry)
        .scalar_subquery()
    )


def _is_debt_original(entry: LedgerEntry) -> bool:
    return entry.kind in ("receivable", "payable") and not entry.is_settlement and entry.settles_entry_id is None


def open_debt_filter():
    """Unsettled receivable/payable originals: not a settlement, not closed (`is_closed`), and
    amount + Σ linked settlements != 0."""
    settled = _settled_sum()
    return and_(
        LedgerEntry.kind.in_(("receivable", "payable")),
        LedgerEntry.is_settlement.is_(False),
        LedgerEntry.settles_entry_id.is_(None),
        LedgerEntry.is_closed.is_(False),
        LedgerEntry.amount + settled != 0,
    )


def debts_summary(db: Session) -> dict:
    """Open receivable/payable originals totalled in the main currency (per-entry open amount, latest cached
    rate). A currency without a rate is summed per currency in `unconverted` and left out of `open_main`;
    `count` includes every open original."""
    from .settlement_service import open_amount

    main = main_currency(db)
    originals = db.scalars(select(LedgerEntry).where(open_debt_filter())).all()
    rates = latest_rates(db, {e.currency for e in originals}, main)
    result: dict = {"main_currency": main}
    for kind, key in (("payable", "payables"), ("receivable", "receivables")):
        total, count, unconverted = Decimal(0), 0, defaultdict(Decimal)
        for entry in (e for e in originals if e.kind == kind):
            count += 1
            amount = open_amount(db, entry)
            converted = _convert(amount, rates.get(entry.currency))
            if converted is None:
                unconverted[entry.currency] += amount
            else:
                total += converted
        result[key] = {
            "open_main": total.quantize(AMOUNT_QUANTUM),
            "count": count,
            "unconverted": [
                {"currency": c, "amount": a.quantize(AMOUNT_QUANTUM)} for c, a in sorted(unconverted.items())
            ],
        }
    return result


def _filters(kind, date_from, date_to, q, account_ids, hide_rewards, counterparty_id=None, open_only=False,
             include_invoice_items=False) -> list:
    filters = []
    if counterparty_id is not None:
        filters.append(LedgerEntry.counterparty_id == counterparty_id)
    if open_only:
        filters.append(open_debt_filter())
    if account_ids is not None:
        filters.append(LedgerEntry.account_id.in_(account_ids))
    if kind is not None:
        filters.append(LedgerEntry.kind == kind)
    if date_from is not None:
        filters.append(LedgerEntry.entry_date >= date_from)
    if date_to is not None:
        filters.append(LedgerEntry.entry_date <= date_to)
    if q:
        filters.append(_text_filter(q, include_invoice_items=include_invoice_items))
    if hide_rewards:
        filters.append(LedgerEntry.kind != "reward")
    return filters


def _like_pattern(text: str) -> str:
    """A case-insensitive substring pattern with the user's `%`, `_` and `\\` taken literally."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _category_closure(db: Session, category_ids: list[int]) -> set[int]:
    """The given categories plus every sub-category under them (the tree is two levels deep today, but the walk does
    not assume it)."""
    found, frontier = set(category_ids), set(category_ids)
    while frontier:
        children = set(db.scalars(select(Category.id).where(Category.parent_id.in_(frontier))))
        frontier = children - found
        found |= children
    return found


def _attribute_filters(db: Session, *, tags=None, category_ids=None, project_id=None, no_project=False, merchant=None,
                       amount_min=None, amount_max=None) -> list:
    """The attribute filters of GET /entries (2026-10-21): ANDed with the older ones; `tags` matches rows carrying ANY of
    the given tags, `category_ids` expands to sub-categories, `merchant` is a literal substring, the amount bounds are
    signed, inclusive and compared in each entry's ACCOUNT currency (`LedgerEntry.amount`; no conversion — owner's
    choice 2026-10-21, conversion comes with the reports work). `no_project` (#261) is the IS NULL counterpart of
    `project_id` — the rows the owner backfills project tags on; the router refuses both together."""
    filters = []
    if tags:
        filters.append(LedgerEntry.tags.overlap(tags))
    if category_ids:
        filters.append(LedgerEntry.category_id.in_(_category_closure(db, category_ids)))
    if project_id is not None:
        filters.append(LedgerEntry.project_id == project_id)
    if no_project:
        filters.append(LedgerEntry.project_id.is_(None))
    if merchant:
        pattern = _like_pattern(merchant)
        group_merchant = (
            select(EntryGroup.id)
            .where(EntryGroup.id == LedgerEntry.group_id, EntryGroup.merchant.ilike(pattern, escape="\\"))
            .correlate(LedgerEntry)
            .exists()
        )
        # rows of a split group are titled by the group, whose merchant may be the only one set (as in `_text_filter`)
        filters.append(or_(LedgerEntry.merchant.ilike(pattern, escape="\\"), group_merchant))
    if amount_min is not None:
        filters.append(LedgerEntry.amount >= amount_min)
    if amount_max is not None:
        filters.append(LedgerEntry.amount <= amount_max)
    return filters


def is_locked(source: str, moze_id: str | None) -> bool:
    """Imported rows are read-only until cutover (D19)."""
    return not import_locked() and (source in MOZE_SOURCES or moze_id is not None)


def _group_summaries(db: Session, group_ids: set[int]) -> dict[int, dict]:
    if not group_ids:
        return {}
    groups = {group.id: group for group in db.scalars(select(EntryGroup).where(EntryGroup.id.in_(group_ids)))}
    members: dict[int, list[tuple[Decimal, str]]] = defaultdict(list)
    for group_id, amount, currency in db.execute(
        select(LedgerEntry.group_id, LedgerEntry.amount, LedgerEntry.currency)
        .where(LedgerEntry.group_id.in_(group_ids))
        .order_by(LedgerEntry.group_id, *CANONICAL_ORDER)
    ):
        members[group_id].append((amount, currency))
    summaries = {}
    for group_id, group in groups.items():
        rows = members[group_id]
        currency = rows[0][1]
        rates = latest_rates(db, {c for _, c in rows}, currency)
        converted = [_convert(amount, rates.get(c)) if c != currency else amount for amount, c in rows]
        total = None if any(value is None for value in converted) else sum(converted, Decimal(0))
        summaries[group_id] = {
            "id": group.id, "kind": group.kind, "name": group.name, "merchant": group.merchant,
            "description": group.description, "count": len(rows), "total": total, "currency": currency,
        }
    return summaries


def _rule_names(db: Session, entry_ids: list[int]) -> dict[int, list[str]]:
    names: dict[int, list[str]] = defaultdict(list)
    if not entry_ids:
        return names
    for entry_id, name in db.execute(
        select(EntryRewardRule.entry_id, RewardRule.name)
        .join(RewardRule, RewardRule.id == EntryRewardRule.rule_id)
        .where(EntryRewardRule.entry_id.in_(entry_ids))
        .order_by(EntryRewardRule.entry_id, RewardRule.sort_order, RewardRule.id)
    ):
        names[entry_id].append(name)
    return names


def _accrual_rows(db: Session, entry_ids: list[int]) -> dict[int, list[dict]]:
    """Reward accruals of the source entries, one query for the page (spec 6). Each carries its reward row's amount
    (`ledger_amount`, the bank's figure once `bank_confirmed`; null without a row) and the rule's reward account
    (`reward_account_id` / `_name`, the rule's card when unset) so the SPA prints the right figure and unit (#294)."""
    out: dict[int, list[dict]] = defaultdict(list)
    if not entry_ids:
        return out
    reward_row, reward_account = aliased(LedgerEntry), aliased(Account)
    reward_account_id = func.coalesce(RewardRule.reward_account_id, RewardRule.account_id)
    for row, rule_name, ledger_amount, account_id, account_name in db.execute(
        select(RewardAccrual, RewardRule.name, reward_row.amount, reward_account.id, reward_account.name)
        .join(RewardRule, RewardRule.id == RewardAccrual.rule_id)
        .join(reward_account, reward_account.id == reward_account_id)
        .outerjoin(reward_row, reward_row.id == RewardAccrual.ledger_entry_id)
        .where(RewardAccrual.source_entry_id.in_(entry_ids))
        .order_by(RewardAccrual.source_entry_id, RewardRule.sort_order, RewardAccrual.id)
    ):
        out[row.source_entry_id].append({
            "id": row.id, "rule_id": row.rule_id, "rule_name": rule_name, "estimate": row.estimate,
            "amount": row.amount, "state": row.state, "post_on": row.post_on,
            "ledger_entry_id": row.ledger_entry_id, "ledger_amount": ledger_amount,
            "reward_account_id": account_id, "reward_account_name": account_name})
    return out


def _reward_batches(db: Session, entry_ids: list[int]) -> dict[int, dict]:
    """#304: the posting batch of each engine reward row on the page (a `reward_accrual` points at it): rows of the
    same rule, window and entry_date. `count` / `total` are over every row of the batch, loaded or not."""
    if not entry_ids:
        return {}
    keys = db.execute(
        select(RewardAccrual.ledger_entry_id, RewardAccrual.rule_id, RewardAccrual.window_start,
               RewardAccrual.window_end, LedgerEntry.entry_date)
        .join(LedgerEntry, LedgerEntry.id == RewardAccrual.ledger_entry_id)
        .where(RewardAccrual.ledger_entry_id.in_(entry_ids))
    ).all()
    if not keys:
        return {}
    wanted = {(k.rule_id, k.window_start, k.window_end, k.entry_date) for k in keys}
    totals = {}
    for rule_id, rule_name, start, end, day, count, total, currency in db.execute(
        select(RewardAccrual.rule_id, RewardRule.name, RewardAccrual.window_start, RewardAccrual.window_end,
               LedgerEntry.entry_date, func.count(), func.sum(LedgerEntry.amount), func.min(LedgerEntry.currency))
        .join(LedgerEntry, LedgerEntry.id == RewardAccrual.ledger_entry_id)
        .join(RewardRule, RewardRule.id == RewardAccrual.rule_id)
        .where(RewardAccrual.rule_id.in_({k[0] for k in wanted}),
               LedgerEntry.entry_date.in_({k[3] for k in wanted}))
        .group_by(RewardAccrual.rule_id, RewardRule.name, RewardAccrual.window_start, RewardAccrual.window_end,
                  LedgerEntry.entry_date)
    ):
        if (rule_id, start, end, day) in wanted:
            totals[(rule_id, start, end, day)] = {
                "rule_id": rule_id, "rule_name": rule_name, "window_start": start, "window_end": end,
                "entry_date": day, "count": count, "total": total, "currency": currency}
    return {k.ledger_entry_id: totals[(k.rule_id, k.window_start, k.window_end, k.entry_date)] for k in keys}


INVOICE_ITEM_HIT_CAP = 3


def _invoice_item_hits(db: Session, entries: list[LedgerEntry], q: str) -> dict[int, list[str]]:
    """Up to `INVOICE_ITEM_HIT_CAP` distinct item names matching `q` per entry, from the invoice linked to the entry
    (first) or to its group, in invoice id / `seq` order. One query for the whole page."""
    if not entries:
        return {}
    ids = [e.id for e in entries]
    group_ids = {e.group_id for e in entries if e.group_id is not None}
    link_match = EinvoiceLink.entry_id.in_(ids)
    if group_ids:
        link_match = or_(link_match, EinvoiceLink.group_id.in_(group_ids))
    rows = db.execute(
        select(EinvoiceLink.entry_id, EinvoiceLink.group_id, EinvoiceItem.name)
        .join(EinvoiceItem, EinvoiceItem.invoice_id == EinvoiceLink.invoice_id)
        .where(link_match, EinvoiceItem.name.ilike(_like_pattern(q), escape="\\"))
        .order_by(EinvoiceLink.invoice_id, EinvoiceItem.seq)
    ).all()
    by_entry: dict[int, list[str]] = defaultdict(list)
    by_group: dict[int, list[str]] = defaultdict(list)
    for entry_id, group_id, name in rows:
        (by_entry[entry_id] if entry_id is not None else by_group[group_id]).append(name)
    out = {}
    for e in entries:
        names = list(dict.fromkeys(by_entry.get(e.id, []) + by_group.get(e.group_id, [])))
        if names:
            out[e.id] = names[:INVOICE_ITEM_HIT_CAP]
    return out


def _entry_rows(db: Session, filters: list, *, running_accounts: list[int] | None, limit=None, offset=0,
                item_hits_q: str | None = None) -> list[dict]:
    """EntryOut dicts newest first for the entries matching `filters`."""
    running = _running_subquery(running_accounts)
    parent_category = aliased(Category)
    stmt = (
        select(
            LedgerEntry,
            running.c.running_balance,
            Account.name.label("account_name"),
            Category.name.label("category_name"),
            parent_category.name.label("parent_category_name"),
            func.coalesce(Category.icon, parent_category.icon).label("category_icon"),
            func.coalesce(Category.color, parent_category.color).label("category_color"),
            Project.name.label("project_name"),
            Counterparty.name.label("counterparty_name"),
            _settled_sum().label("settled_sum"),
        )
        .join(running, running.c.entry_id == LedgerEntry.id)
        .join(Account, Account.id == LedgerEntry.account_id)
        .outerjoin(Category, Category.id == LedgerEntry.category_id)
        .outerjoin(parent_category, parent_category.id == Category.parent_id)
        .outerjoin(Project, Project.id == LedgerEntry.project_id)
        .outerjoin(Counterparty, Counterparty.id == LedgerEntry.counterparty_id)
        .where(*filters)
        .order_by(*NEWEST_FIRST)
        .offset(offset)
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = db.execute(stmt).all()
    groups = _group_summaries(db, {row.LedgerEntry.group_id for row in rows if row.LedgerEntry.group_id})
    rule_names = _rule_names(db, [row.LedgerEntry.id for row in rows])
    accruals = _accrual_rows(db, [row.LedgerEntry.id for row in rows])
    reward_batches = _reward_batches(db, [row.LedgerEntry.id for row in rows])
    item_hits = _invoice_item_hits(db, [row.LedgerEntry for row in rows], item_hits_q) if item_hits_q else {}

    page = []
    for row in rows:
        entry = row.LedgerEntry
        if row.category_name is None:
            category = None
        elif row.parent_category_name is None:
            category = row.category_name
        else:
            category = f"{row.parent_category_name}/{row.category_name}"
        page.append(
            {
                "id": entry.id,
                "kind": entry.kind,
                "amount": entry.amount,
                "currency": entry.currency,
                "original_amount": entry.original_amount,
                "original_currency": entry.original_currency,
                "fx_rate": entry.fx_rate,
                "fx_source": entry.fx_source,
                "entry_date": entry.entry_date,
                "entry_time": entry.entry_time,
                "posted_date": entry.posted_date,
                "account_id": entry.account_id,
                "account_name": row.account_name,
                "category_id": entry.category_id,
                "category": category,
                "category_icon": row.category_icon,
                "category_color": row.category_color,
                "project_id": entry.project_id,
                "project": row.project_name,
                "name": entry.name,
                "merchant": entry.merchant,
                "counterparty_id": entry.counterparty_id,
                "counterparty": row.counterparty_name,
                "description": entry.description,
                "tags": entry.tags,
                "parent_entry_id": entry.parent_entry_id,
                "transfer_group_id": entry.transfer_group_id,
                "is_settlement": entry.is_settlement,
                "is_closed": entry.is_closed,
                "group": groups.get(entry.group_id),
                "rule_names": rule_names[entry.id],
                "invoice_number": entry.invoice_number,
                "invoice_random": entry.invoice_random,
                "needs_review": entry.needs_review,
                "review_reason": entry.review_reason,
                "accruals": accruals[entry.id],
                "reward_batch": reward_batches.get(entry.id),
                "invoice_item_hits": item_hits.get(entry.id, []),
                "source": entry.source,
                "moze_id": entry.moze_id,
                "locked": is_locked(entry.source, entry.moze_id),
                "running_balance": row.running_balance,
                "open_amount": (
                    (Decimal("0.0000") if entry.is_closed else abs(entry.amount + row.settled_sum))
                    if _is_debt_original(entry)
                    else None
                ),
            }
        )
    from .schedule_read import schedule_links  # schedule_read imports this module: no module-level import

    links = schedule_links(db, [item["id"] for item in page])
    for item in page:
        item["schedule"] = links.get(item["id"])
    return page


def list_entries(
    db: Session,
    account_id: int,
    *,
    limit: int,
    offset: int,
    kind: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
) -> tuple[int, list[dict]]:
    """Return (total, page) newest first; running_balance is computed over all entries before filtering."""
    return list_all_entries(
        db, limit=limit, offset=offset, kind=kind, date_from=date_from, date_to=date_to, q=q, account_ids=[account_id]
    )


def list_all_entries(
    db: Session,
    *,
    limit: int,
    offset: int,
    kind: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    account_ids: list[int] | None = None,
    hide_rewards: bool = False,
    counterparty_id: int | None = None,
    open_only: bool = False,
    tags: list[str] | None = None,
    category_ids: list[int] | None = None,
    project_id: int | None = None,
    no_project: bool = False,
    merchant: str | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    include_invoice_items: bool = False,
) -> tuple[int, list[dict]]:
    filters = _filters(kind, date_from, date_to, q, account_ids, hide_rewards, counterparty_id, open_only,
                       include_invoice_items)
    filters += _attribute_filters(db, tags=tags, category_ids=category_ids, project_id=project_id, no_project=no_project, merchant=merchant,
                                  amount_min=amount_min, amount_max=amount_max)
    total = db.scalar(select(func.count()).select_from(LedgerEntry).where(*filters))
    return total, _entry_rows(db, filters, running_accounts=account_ids, limit=limit, offset=offset,
                              item_hits_q=q if include_invoice_items and q else None)


_spend_filter = report_rules.spend_filter
_month_bounds = report_rules.period_bounds


def _converted_totals(
    db: Session, month: str, *, by_day: bool, hide_rewards: bool
) -> tuple[str, dict, list[str], dict[str, Decimal]]:
    """The month/calendar summary rules in one place: expense (Σ negative expense/fee amounts + Σ refunds), income
    (Σ positive income/reward/interest/discount amounts, rewards dropped when `hide_rewards`) and the count of those
    rows, for entries dated in `month`, converted to the main currency with the latest cached rate. Transfers,
    receivables/payables (settlements included) and balance adjustments are excluded. Returns (main currency,
    totals keyed by entry_date — or by None when not `by_day` — and the sorted currencies that have rows in the month
    but no rate; those rows are left out of the totals; and the resolved rates, covering every rated currency with
    an entry in the month, for callers that convert other slices of the same month)."""
    start, end = _month_bounds(month)
    spend_rows = _spend_filter()
    income_rows = report_rules.income_filter(hide_rewards)
    keys = (LedgerEntry.entry_date,) if by_day else ()
    rows = db.execute(
        select(
            *keys,
            LedgerEntry.currency,
            func.coalesce(func.sum(LedgerEntry.amount).filter(spend_rows), 0),
            func.coalesce(func.sum(LedgerEntry.amount).filter(income_rows), 0),
            func.count(LedgerEntry.id).filter(or_(spend_rows, income_rows)),
        )
        .where(LedgerEntry.entry_date >= start, LedgerEntry.entry_date < end)
        .group_by(*keys, LedgerEntry.currency)
    ).all()

    main = main_currency(db)
    rates = latest_rates(db, {row[-4] for row in rows}, main)
    totals: dict = defaultdict(lambda: {"expense": Decimal(0), "income": Decimal(0), "count": 0})
    missing = set()
    for row in rows:
        key = row[0] if by_day else None
        currency, expense, income, count = row[-4:]
        rate = rates.get(currency)
        if rate is None:
            missing.add(currency)
            continue
        # Every rated bucket is created (even with count 0) so its figures stay quantized to 4 dp. Each
        # (bucket, currency) sum is converted and rounded on its own, so at a non-unit rate the Σ of the daily
        # figures can differ from the month figure by rounding (at most 0.00005 per day and currency).
        bucket = totals[key]
        bucket["expense"] += _convert(expense, rate)
        bucket["income"] += _convert(income, rate)
        bucket["count"] += count
    return main, totals, sorted(missing), rates


UNCATEGORISED_NAME = "未分類"


def _category_expense(db: Session, month: str, rates: dict[str, Decimal]) -> list[dict]:
    """The month expense split by top-level category: the `_spend_filter()` rows dated in `month`, each rolled up
    to its root category (categories nest one level, so the root is the parent when there is one, else the
    category itself; uncategorised rows form one 未分類 item), converted per (root, currency) with `rates` (the
    latest cached rates `_converted_totals` resolved for the same month, so no second lookup). Currencies without a
    rate are left out, as in `_converted_totals` (which reports them). Roots
    whose converted sum is 0 are dropped; sorted by expense ascending (largest spend first), then name. At a
    non-unit rate the Σ can differ from the month expense by rounding (at most 0.00005 per extra bucket)."""
    start, end = _month_bounds(month)
    parent = aliased(Category)
    root_id = func.coalesce(parent.id, Category.id)
    rows = db.execute(
        select(
            root_id,
            # The root's own name / colour, never the row chip's child-first colour; not grouping keys.
            func.max(func.coalesce(parent.name, Category.name)),
            func.max(case((parent.id.is_not(None), parent.color), else_=Category.color)),
            LedgerEntry.currency,
            func.sum(LedgerEntry.amount),
        )
        .select_from(LedgerEntry)
        .outerjoin(Category, Category.id == LedgerEntry.category_id)
        .outerjoin(parent, parent.id == Category.parent_id)
        .where(LedgerEntry.entry_date >= start, LedgerEntry.entry_date < end, _spend_filter())
        .group_by(root_id, LedgerEntry.currency)
    ).all()

    roots: dict = {}
    for root, name, color, currency, amount in rows:
        rate = rates.get(currency)
        if rate is None:
            continue
        item = roots.setdefault(root, {
            "category_id": root,
            "name": UNCATEGORISED_NAME if root is None else name,
            "color": None if root is None else color,
            "expense": Decimal(0),
        })
        item["expense"] += _convert(amount, rate)
    return sorted((item for item in roots.values() if item["expense"] != 0),
                  key=lambda item: (item["expense"], item["name"]))


def month_summary(db: Session, month: str) -> dict:
    """Expense (refunds reduce it, as in MOZE's statistics), income and net (income + expense) for entries dated
    in `month` (YYYY-MM) in the main currency, plus the expense by top-level category (`_category_expense`); see
    `_converted_totals` for the inclusion rules."""
    main, totals, missing, rates = _converted_totals(db, month, by_day=False, hide_rewards=False)
    month_totals = totals.get(None, {"expense": Decimal(0), "income": Decimal(0)})
    return {
        "month": month,
        "currency": main,
        "expense": month_totals["expense"],
        "income": month_totals["income"],
        "net": month_totals["income"] + month_totals["expense"],
        "missing_rates": missing,
        "by_category": _category_expense(db, month, rates),
    }


def daily_summary(db: Session, month: str) -> dict:
    """Per-day expense, income and count for the calendar view: the month summary's rules bucketed by entry_date,
    rewards left out when the preference hides them on the timeline. Days without counted rows are omitted."""
    hide_rewards = bool(db.scalar(select(Preference.hide_rewards_on_timeline).where(Preference.id == 1)))
    main, totals, missing, _ = _converted_totals(db, month, by_day=True, hide_rewards=hide_rewards)
    return {
        "month": month,
        "currency": main,
        "days": [{"date": day, **totals[day]} for day in sorted(totals) if totals[day]["count"]],
        "missing_rates": missing,
    }


def period_summary(db: Session, account_id: int, date_from: date, date_to: date) -> dict:
    """Spend (refunds included, as in month_summary), income, rewards, net, charges (every entry except transfer_in),
    bank statement_total (for a credit account: its statement in the account's currency that ends nearest to date_to,
    within STATEMENT_MATCH_DAYS, left out when retired or when its current revision failed the guardrails)
    and count for one account's entries posted within [date_from, date_to],
    plus the balance as of date_to. Computed over the whole period, never over a listing page."""
    account = db.get(Account, account_id)
    if account is None:
        raise LookupError(f"account {account_id} not found")
    if date_from > date_to:
        raise ValueError("date_from is after date_to")
    amount = LedgerEntry.amount
    spend, income, rewards, net, charges, count = db.execute(
        select(
            func.coalesce(func.sum(amount).filter(_spend_filter()), 0),
            func.coalesce(func.sum(amount).filter(LedgerEntry.kind.in_(PERIOD_INCOME_KINDS), amount > 0), 0),
            func.coalesce(func.sum(amount).filter(LedgerEntry.kind == "reward"), 0),
            func.coalesce(func.sum(amount), 0),
            func.coalesce(func.sum(amount).filter(LedgerEntry.kind != "transfer_in"), 0),
            func.count(LedgerEntry.id),
        ).where(
            LedgerEntry.account_id == account_id,
            LedgerEntry.posted_date >= date_from,
            LedgerEntry.posted_date <= date_to,
        )
    ).one()
    statement_total = (
        db.scalar(
            select(AccountStatement.statement_total)
            .where(
                AccountStatement.account_id == account_id,
                AccountStatement.currency == account.currency,
                AccountStatement.period_end >= date_to - timedelta(days=STATEMENT_MATCH_DAYS),
                AccountStatement.period_end <= date_to + timedelta(days=STATEMENT_MATCH_DAYS),
                ~retired.clause(AccountStatement.id),
                # A first import is current even when its guardrails failed (its total may be a misread): such a
                # statement is no bill; the passing correction that replaces it is.
                ~exists().where(
                    StatementRevision.id == AccountStatement.current_revision_id,
                    StatementRevision.guardrail_ok.is_(False),
                ),
            )
            .order_by(func.abs(AccountStatement.period_end - date_to), AccountStatement.period_end.desc())
            .limit(1)
        )
        if account.is_credit
        else None
    )
    return {
        "account_id": account.id,
        "currency": account.currency,
        "date_from": date_from,
        "date_to": date_to,
        "spend": spend,
        "income": income,
        "rewards": rewards,
        "net": net,
        "charges": charges,
        "statement_total": statement_total,
        "end_balance": account_balance(db, account_id, as_of=date_to),
        "count": count,
    }


def get_entry_detail(db: Session, entry_id: int) -> dict | None:
    entry = db.get(LedgerEntry, entry_id)
    if entry is None:
        return None
    [detail] = _entry_rows(db, [LedgerEntry.id == entry_id], running_accounts=[entry.account_id])

    def rows(*filters) -> list[dict]:
        return list(reversed(_entry_rows(db, list(filters), running_accounts=None)))  # canonical order

    def one(*filters) -> dict | None:
        found = rows(*filters)
        return found[0] if found else None

    detail["children"] = rows(LedgerEntry.parent_entry_id == entry.id)
    detail["group_members"] = rows(LedgerEntry.group_id == entry.group_id) if entry.group_id else []
    if detail["group_members"]:
        from .split_protection import protected_reasons  # lazy: split_protection → entry_write_service → this module

        member_rows = db.scalars(
            select(LedgerEntry).where(LedgerEntry.id.in_([member["id"] for member in detail["group_members"]]))
        )
        reasons = protected_reasons(db, member_rows)
        for member in detail["group_members"]:
            member["protected_reason"] = reasons[member["id"]]
            member["protected"] = reasons[member["id"]] is not None
    detail["transfer_counterpart"] = (
        one(LedgerEntry.transfer_group_id == entry.transfer_group_id, LedgerEntry.id != entry.id)
        if entry.transfer_group_id
        else None
    )
    detail["settles"] = one(LedgerEntry.id == entry.settles_entry_id) if entry.settles_entry_id else None
    # Only linked settlements; an unlinked one (is_settlement without settles_entry_id) belongs to no entry.
    detail["settled_by"] = rows(LedgerEntry.settles_entry_id == entry.id)
    detail["refunds"] = one(LedgerEntry.id == entry.refunds_entry_id) if entry.refunds_entry_id else None
    detail["refunded_by"] = rows(LedgerEntry.refunds_entry_id == entry.id)
    detail["rules"] = [
        rule_out(rule)
        for rule in db.scalars(
            select(RewardRule)
            .join(EntryRewardRule, EntryRewardRule.rule_id == RewardRule.id)
            .where(EntryRewardRule.entry_id == entry.id)
            .order_by(RewardRule.sort_order, RewardRule.id)
        )
    ]
    detail["rewards"] = rows(LedgerEntry.reward_source_entry_id == entry.id)
    from . import entry_write_service, reward_engine  # lazy: both import this module

    # #509: the MOZE-era reward rows (no accrual) booked for this entry under a rule: a link to such a rule is not
    # removed while its row exists. For a reward row itself: whether it is one the owner may delete.
    detail["moze_rewards"] = [
        {"entry_id": reward_id, "rule_id": rule_id} for reward_id, rule_id in reward_engine.moze_rewards(db, entry.id)]
    detail["moze_reward"] = entry_write_service.is_moze_era_reward(db, entry)
    # `open_amount` comes with the row (`_entry_rows`); `is_settled` follows from it.
    open_amount = detail["open_amount"]
    detail["is_settled"] = None if open_amount is None else open_amount == 0
    detail["refunded_amount"] = sum((item["amount"] for item in detail["refunded_by"]), Decimal(0))
    from .schedule_read import loan_schedule_for

    # Only receivable / payable originals carry open_amount; only they can be a schedule's loan.
    detail["loan_schedule"] = loan_schedule_for(db, entry.id) if detail["open_amount"] is not None else None
    from .einvoice_read import entry_einvoice  # lazy: einvoice_read imports this module

    detail["einvoice"] = entry_einvoice(db, entry)
    from .debt_events import events_of  # lazy: debt_events imports this module

    # Whatever the row is now: a debt closed and then turned into another kind keeps its record (the list of closes
    # that wait for the owner still links here).
    detail["debt_events"] = events_of(db, entry.id)
    return detail
