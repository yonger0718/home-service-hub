from datetime import date, time
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

EntryKind = Literal[
    "expense", "income", "transfer_out", "transfer_in", "receivable", "payable",
    "balance_adjustment", "fee", "discount", "reward", "interest", "refund",
]
EntrySource = Literal["moze_import", "moze_backup", "manual", "hermes", "rule", "schedule", "statement"]
FxSource = Literal["fx_api", "moze_backup", "manual"]
RoundingMode = Literal["keep", "round", "floor", "ceil"]


class EinvoiceItemOut(BaseModel):
    name: str
    subtotal: Decimal


class RewardRuleOut(BaseModel):
    id: int
    account_id: int
    name: str
    method: Literal["percent", "fixed", "per_unit"]
    rate: Decimal | None
    fixed_amount: Decimal | None
    unit_spend: Decimal | None
    unit_reward: Decimal | None
    spend_rounding: RoundingMode
    window: Literal["statement_cycle", "calendar_month"]
    posting: Literal["after_window", "after_transaction", "manual"]
    delay_days: int
    post_month_offset: int
    post_day: int
    txn_rounding: RoundingMode
    total_rounding: RoundingMode
    total_cap: Decimal | None
    shared_cap_id: UUID | None
    is_basic: bool
    excluded_category_ids: list[int]
    reward_account_id: int | None
    reward_project_id: int | None
    starts_on: date | None
    ends_on: date | None
    is_enabled: bool
    description: str | None
    sort_order: int
    moze_id: str | None


RewardRuleState = Literal["active", "disabled", "expired", "upcoming"]


class RewardTotalOut(BaseModel):
    currency: str
    amount: Decimal


class RewardRuleStatsOut(BaseModel):
    linked_entries: int
    linked_entries_12m: int
    rewards_count: int
    rewards_total: list[RewardTotalOut]
    rewards_last_date: date | None


class RewardRuleOverviewRuleOut(RewardRuleOut):
    state: RewardRuleState
    stats: RewardRuleStatsOut


class RewardUsageOut(BaseModel):
    rule_ids: list[int]
    shared_cap_id: UUID | None
    name: str
    window_start: date
    window_end: date
    used: Decimal
    estimated: Decimal
    cap: Decimal | None
    remaining: Decimal | None
    reward_account_id: int
    reward_account_name: str
    reward_is_money: bool


class RewardRuleOverviewAccountOut(BaseModel):
    account_id: int
    account_name: str
    currency: str
    is_credit: bool
    is_archived: bool
    icon: str | None
    logo: str | None
    logo_hash: str | None
    closing_day: int | None  # the closing day reward windows use: own, else the combined parent's, else None
    usage: list[RewardUsageOut]
    rules: list[RewardRuleOverviewRuleOut]


class RewardRuleCountsOut(BaseModel):
    active: int
    disabled: int
    expired: int
    upcoming: int
    enabled_expired: int


class RewardRuleOverviewOut(BaseModel):
    accounts: list[RewardRuleOverviewAccountOut]
    counts: RewardRuleCountsOut

class ValuationOut(BaseModel):
    value: Decimal
    currency: str
    as_of: date
    priced_through: date | None
    complete: bool
    missing: list[str]


class AccountOut(BaseModel):
    id: int
    name: str
    currency: str
    opening_balance: Decimal
    balance: Decimal | None
    balance_main: Decimal | None
    # Combined-card family: a master plus the accounts combined into it (one level, archived members included).
    # The sum of the members' ledger balances as of `as_of`, the same value on every member; null outside a family,
    # for a family with more than one currency and when a member is valuation-backed. The SPA's master row sums the
    # same members itself (the listed ones and, for a listed master, its archived cards), so the two agree wherever
    # this is not null; where it is null the SPA prints its own sum in the main currency, or none.
    family_balance: Decimal | None
    # The accounts combined into this one (the same family: one level, archived cards included), ascending; empty
    # outside a family and on a combined card itself. The default list hides archived accounts, so this is how the SPA
    # learns of an archived card whose purchases are still billed on this account's statement.
    combined_child_ids: list[int]
    balance_kind: Literal["ledger", "valuation"] = "ledger"
    stale: bool = False
    valuation: ValuationOut | None = None
    entry_count: int
    group_id: int | None
    group_name: str | None
    icon: str | None
    logo: str | None
    logo_hash: str | None
    color: str | None
    is_archived: bool
    include_in_total: bool
    is_credit: bool
    closing_day: int | None
    due_rule: Literal["fixed_day", "days_after_closing"] | None
    due_value: int | None
    credit_limit: Decimal | None
    # Null without a credit limit, and for every member of a combined family that is not wholly in one shared limit.
    available_credit: Decimal | None
    # 提醒值: the balance (non-credit) or `available_credit` (credit) below which the SPA raises a task; null = off.
    balance_alert_below: Decimal | None
    combined_account_id: int | None
    credit_sharing_id: UUID | None
    auto_pay_account_id: int | None
    fx_fee_pct: Decimal | None
    fx_fee_rounding: RoundingMode | None
    fx_fee_refundable: bool
    cash_equivalent: bool
    sort_order: int
    settings_locally_edited: bool
    # 釘選: the pickers list a pinned account first. Set through `PUT /accounts/{id}/pin` only.
    is_pinned: bool
    moze_id: str | None
    settlement_source: str | None
    valuation_source: str | None
    rule_summaries: list[str]


class AccountDetailOut(AccountOut):
    note: str | None
    reward_rules: list[RewardRuleOut]
    credit_sharing_members: list[int] = []


class EntryGroupSummaryOut(BaseModel):
    id: int
    kind: Literal["split", "reward_claim", "installment"]
    name: str | None
    merchant: str | None  # the entry_group row's own fields, so a client can rebuild PUT /splits from them
    description: str | None
    count: int
    total: Decimal | None
    currency: str


class EntryScheduleOut(BaseModel):
    """The posted schedule period that wrote this entry (the 週期 #k/N / 分期 #k/N pill)."""

    definition_id: int
    instance_id: int
    kind: Literal["recurring", "installment"]
    seq: int
    times: int | None
    name: str
    is_partial: bool
    acted_by: Literal["auto", "owner", "import"] | None
    posted_entry_ids: list[int]


class CurrencyAmountOut(BaseModel):
    currency: str
    amount: Decimal


class DebtTotalOut(BaseModel):
    open_main: Decimal
    count: int
    unconverted: list[CurrencyAmountOut]


class DebtsSummaryOut(BaseModel):
    main_currency: str
    payables: DebtTotalOut
    receivables: DebtTotalOut


class LoanScheduleOut(BaseModel):
    definition_id: int
    name: str
    status: Literal["active", "paused", "ended"]
    posting_mode: Literal["auto", "confirm"]
    posted_count: int
    times: int | None
    next_due_date: date | None
    next_amount: list[CurrencyAmountOut]
    remaining: Decimal | None
    repaid: Decimal | None
    needs_check: bool


class AccrualOut(BaseModel):
    id: int
    rule_id: int
    rule_name: str
    estimate: Decimal
    amount: Decimal
    state: Literal["estimated", "posted", "bank_confirmed", "forfeited"]
    post_on: date | None
    ledger_entry_id: int | None
    ledger_amount: Decimal | None  # the reward row's amount (the bank's figure once bank_confirmed); null without one
    reward_account_id: int  # the rule's reward account (its card when unset)
    reward_account_name: str


class EntryEinvoiceOut(BaseModel):
    """The e-invoice linked to an entry directly, or through its split group (spec §7.6)."""

    id: int
    number: str
    issue_date: date
    seller_name: str
    total_amount: Decimal
    linked_by: Literal["auto", "owner"]
    linked_to: Literal["entry", "group"]
    #: What the linked entry or group records in the invoice's terms (D12 match chip); null for a mixed-currency group.
    recorded_amount: Decimal | None = None
    items: list[EinvoiceItemOut]


class RewardBatchOut(BaseModel):
    """#304: the posting batch of an engine reward row: same rule, same window, same entry_date. Display only (the
    SPA folds a batch into one row); `count` / `total` cover the whole batch, not the loaded page."""

    rule_id: int
    rule_name: str
    window_start: date
    window_end: date
    entry_date: date
    count: int
    total: Decimal
    currency: str


class EntryOut(BaseModel):
    id: int
    kind: EntryKind
    amount: Decimal
    currency: str
    original_amount: Decimal | None
    original_currency: str | None
    fx_rate: Decimal | None
    fx_source: FxSource | None
    entry_date: date
    entry_time: time | None
    posted_date: date
    account_id: int
    account_name: str
    category_id: int | None
    category: str | None
    category_icon: str | None
    category_color: str | None
    project_id: int | None
    project: str | None
    name: str | None
    merchant: str | None
    counterparty_id: int | None
    counterparty: str | None
    description: str | None
    tags: list[str]
    parent_entry_id: int | None
    transfer_group_id: UUID | None
    is_settlement: bool
    is_closed: bool
    group: EntryGroupSummaryOut | None
    rule_names: list[str]
    invoice_number: str | None
    needs_review: bool
    accruals: list[AccrualOut] = []
    reward_batch: RewardBatchOut | None = None  # #304: engine reward rows only
    review_reason: str | None  # why needs_review is set; today only `reward_posted` (reward engine, P10)
    source: EntrySource
    moze_id: str | None
    locked: bool
    running_balance: Decimal
    # Receivable / payable originals: |amount + Σ linked settlements| (0 when closed); null for every other row.
    open_amount: Decimal | None
    schedule: EntryScheduleOut | None = None
    invoice_item_hits: list[str] = []  # linked-invoice item names matching `q` (GET /entries include_invoice_items)


class EntryPage(BaseModel):
    items: list[EntryOut]
    total: int
    limit: int
    offset: int


ProtectedReason = Literal["settlement", "refund", "transfer", "system", "settled_original", "scheduled_loan"]


class GroupMemberOut(EntryOut):
    """A member of the entry's group with the split rework's protection flag (§1.2): a protected member only takes
    metadata (name, project, tags, description) in a split write."""

    protected: bool
    protected_reason: ProtectedReason | None


class DebtEventOut(BaseModel):
    """One close / reopen of a debt (#401). `open_amount`: the remainder the close took out or the reopen brought
    back. `needs_review`: the entry's latest event is this close, it left a remainder and the owner has not confirmed
    it."""

    id: int
    action: Literal["close", "reopen"]
    actor: str | None
    open_amount: Decimal
    currency: str
    event_date: date
    needs_review: bool


class DebtReviewItem(BaseModel):
    """A close that waits for the owner (`GET /debt-events/to-review`). `deleted`: the entry is gone and the name,
    counterparty, date and amount are the snapshot taken at the close. `open_amount` is the remainder at the close;
    `current_open_amount` (#403) the debt's remainder now, null for a deleted debt."""

    event_id: int
    entry_id: int
    deleted: bool
    kind: Literal["receivable", "payable"]
    name: str | None
    counterparty: str | None
    entry_date: date
    amount: Decimal
    currency: str
    open_amount: Decimal
    current_open_amount: Decimal | None = None
    actor: str | None
    event_date: date


class DebtReviewPage(BaseModel):
    items: list[DebtReviewItem]
    total: int


class MozeRewardDeleteRowOut(BaseModel):
    id: int
    role: str  # `entry` for the reward row itself (always first), `child` for a row deleted with it
    kind: str
    name: str | None
    amount: str
    currency: str
    account_id: int
    account_name: str
    entry_date: date


class MozeRewardDeletePurchaseOut(BaseModel):
    id: int
    name: str | None
    merchant: str | None
    amount: str
    currency: str
    entry_date: date


class MozeRewardDeleteRuleOut(BaseModel):
    id: int
    name: str


class MozeRewardDeleteGroupOut(BaseModel):
    id: int
    kind: str
    members_left: int


class MozeRewardDeletePreviewOut(BaseModel):
    """`GET /entries/{id}/moze-reward-delete-preview` (#509): what the confirmed delete of a MOZE-era reward row
    removes. The same body is the detail of the unconfirmed delete's 409 `moze_reward_unconfirmed`."""

    count: int
    rows: list[MozeRewardDeleteRowOut]
    purchase: MozeRewardDeletePurchaseOut
    rule: MozeRewardDeleteRuleOut
    unlink: bool  # the purchase's link to `rule` goes with the row
    linked: bool  # the purchase is linked to `rule`
    others_remaining: int  # other MOZE-era rows of the same purchase and rule; the link stays until the last
    group: MozeRewardDeleteGroupOut | None
    cascade: bool  # a child sits on another account: the confirmed call also needs `cascade=true`


class MozeRewardRefOut(BaseModel):
    """A MOZE-era reward row (no accrual) booked for an entry under a rule (#509)."""

    entry_id: int
    rule_id: int


class EntryDetailOut(EntryOut):
    invoice_random: str | None
    children: list[EntryOut]
    group_members: list[GroupMemberOut]
    transfer_counterpart: EntryOut | None
    settles: EntryOut | None
    settled_by: list[EntryOut]
    refunds: EntryOut | None
    refunded_by: list[EntryOut]
    rules: list[RewardRuleOut]
    rewards: list[EntryOut]
    # #509: MOZE-era reward rows booked for this entry; the entry's link to one of their rules cannot be removed
    moze_rewards: list[MozeRewardRefOut] = []
    # #509: this row is a MOZE-era reward row, deleted only with `DELETE /entries/{id}?moze_reward=true`
    moze_reward: bool = False
    is_settled: bool | None
    refunded_amount: Decimal
    loan_schedule: LoanScheduleOut | None = None
    einvoice: EntryEinvoiceOut | None = None
    debt_events: list[DebtEventOut] = []  # #401: closes / reopens of a receivable / payable, oldest first


class DeletedEntryOut(BaseModel):
    """A row `DELETE /entries/{id}` removed (#390): the entry itself, another leg of its transfer, or a fee /
    discount child of either."""

    id: int
    role: Literal["entry", "transfer_leg", "child"]
    parent_entry_id: int | None
    kind: EntryKind
    name: str | None
    amount: Decimal
    currency: str
    account_id: int
    account_name: str
    entry_date: date


class EntryDeleteOut(BaseModel):
    deleted: list[DeletedEntryOut]
    # #509: the rule link a MOZE-era reward row's delete removed from its purchase (`entry_id`); null otherwise
    unlinked: MozeRewardRefOut | None = None


class CategoryExpenseOut(BaseModel):
    """One top-level category's share of the month expense (negative, main currency); category_id None = 未分類."""
    category_id: int | None
    name: str
    color: str | None
    expense: Decimal


class MonthSummaryOut(BaseModel):
    month: str
    currency: str
    expense: Decimal
    income: Decimal
    net: Decimal
    missing_rates: list[str]
    by_category: list[CategoryExpenseOut] = []


class DaySummaryOut(BaseModel):
    date: date
    expense: Decimal
    income: Decimal
    count: int


class DailySummaryOut(BaseModel):
    """The month summary's figures per entry_date, for the calendar view; days without counted rows are omitted."""

    month: str
    currency: str
    days: list[DaySummaryOut]
    missing_rates: list[str]


class AccountPeriodSummaryOut(BaseModel):
    """One account over [date_from, date_to] by posted_date, in the account's currency."""

    account_id: int
    currency: str
    date_from: date
    date_to: date
    spend: Decimal
    income: Decimal
    rewards: Decimal
    net: Decimal
    charges: Decimal
    statement_total: Decimal | None
    end_balance: Decimal
    count: int


# Settings read shapes; Task 16's settings routers use them as response models.
class AccountGroupOut(BaseModel):
    id: int
    name: str
    sort_order: int
    moze_id: str | None


class CategoryOut(BaseModel):
    id: int
    kind: EntryKind
    parent_id: int | None
    name: str
    icon: str | None
    color: str | None
    sort_order: int
    is_hidden: bool
    # 釘選: the category picker lists a pinned category first. Set through `PUT /categories/{id}/pin` only.
    is_pinned: bool
    default_account_id: int | None
    default_project_id: int | None
    moze_id: str | None
    children: list["CategoryOut"] = []


class ProjectOut(BaseModel):
    id: int
    name: str
    is_archived: bool
    sort_order: int
    moze_id: str | None
    exclude_from_reports: bool


class OpenAmountOut(BaseModel):
    currency: str
    amount: Decimal


class CounterpartyOut(BaseModel):
    id: int
    name: str
    moze_id: str | None
    open_amounts: list[OpenAmountOut]
    # Open (unsettled, not closed) receivable / payable originals: never nets the two sides like `open_amounts`.
    open_count: int


class PreferenceOut(BaseModel):
    expense_income_colors: Literal["red_green", "green_red"]
    keypad_layout: Literal["calculator", "phone"]
    week_start: int
    main_currency: str
    hide_rewards_on_timeline: bool
    abbreviate_totals: bool


class FxRateOut(BaseModel):
    date: date  # the requested day
    base: str
    quote: str
    rate: Decimal
    source: str
    rate_date: date  # the release the rate comes from; earlier than `date` for today / future days (latest release)
