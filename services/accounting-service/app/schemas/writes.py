"""Request bodies for ledger and settings writes (phase 2a). Amounts are unsigned unless named otherwise."""

from datetime import date, time
from decimal import Decimal
from typing import Annotated, Any, Literal, get_args
from uuid import UUID

from pydantic import (
    AfterValidator, BaseModel, BeforeValidator, ConfigDict, Discriminator, Field, StrictBool, Tag, model_validator,
)

from .ledger import EntryDetailOut, EntryKind

MAX_ABS_AMOUNT = Decimal("1e16")  # NUMERIC(20,4) holds 16 integer digits


def _four_places(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError("must be a finite number")
    if value.normalize().as_tuple().exponent < -4:
        raise ValueError("at most 4 decimal places")
    if abs(value) >= MAX_ABS_AMOUNT:
        raise ValueError("too large for NUMERIC(20,4)")
    return value


SignedMoney = Annotated[Decimal, AfterValidator(_four_places)]
Money = Annotated[Decimal, Field(gt=0), AfterValidator(_four_places)]
NonNegativeMoney = Annotated[Decimal, Field(ge=0), AfterValidator(_four_places)]
MAX_RATE = Decimal("1e9")
INT32_MIN, INT32_MAX = -(2**31), 2**31 - 1
Rate = Annotated[Decimal, Field(gt=0, le=MAX_RATE)]
Int32 = Annotated[int, Field(ge=INT32_MIN, le=INT32_MAX)]  # ids and sort_order are INTEGER columns
Currency = Annotated[str, Field(min_length=1, max_length=8, pattern=r"^[A-Z0-9]+$")]
Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")]
ShortText = Annotated[str, Field(max_length=128)]
EditableKind = Literal["expense", "income", "receivable", "payable"]
# kinds a manual entry form can write; also the only kinds a split member may have (`entry_grouping`, the matcher's
# `group_eligible`), so the matcher never lists a set the action refuses
EDITABLE_KINDS: tuple[str, ...] = get_args(EditableKind)
RoundingMode = Literal["keep", "round", "floor", "ceil"]


class ChildIn(BaseModel):
    amount: Money
    name: ShortText | None = None


class EntryIn(BaseModel):
    account_id: Int32
    kind: EditableKind
    amount: Money | None = None
    original_amount: Money | None = None
    original_currency: Currency | None = None
    fx_rate: Rate | None = None
    entry_date: date
    entry_time: time | None = None
    posted_date: date | None = None
    category_id: Int32 | None = None
    project_id: Int32 | None = None
    name: ShortText | None = None
    merchant: ShortText | None = None
    counterparty_id: Int32 | None = None
    description: str | None = None
    tags: list[str] = []
    invoice_number: Annotated[str, Field(max_length=16)] | None = None
    invoice_random: Annotated[str, Field(max_length=8)] | None = None
    fee: ChildIn | None = None
    discount: ChildIn | None = None
    reward_rule_ids: list[Int32] = []


class EntryUpdateIn(EntryIn):
    pass


class RewardRulesIn(BaseModel):
    """PUT /entries/{id}/reward-rules: the entry's full rule link list (replaces the current links)."""
    reward_rule_ids: list[Int32]


class FirstRewardPreview(BaseModel):
    """JSON in 409 `first_reward_unconfirmed`. `new_items` contain final amounts and rule/window fields.

    For pre-request entries use `entry_id`; for new split members use `request_key="members.<index>"`
    (zero-based submitted position), `entry_date` and nullable `entry_name`, with no database ids.
    A newly created refund uses `request_key="refund"` with the same date/name fields and no ids.
    `adjustments` name only pre-request accruals by stable `accrual_id` and `entry_id`, with before/after.
    `total` is all new amounts plus adjustment deltas. Confirm sends `confirm_first_reward=true` and
    `first_reward_token`; the token binds the submitted request and final stable preview, excluding trial ids.
    """

    new_items: list[dict]
    adjustments: list[dict]
    total: str
    first_reward_token: str


MAX_SPLIT_MEMBERS = 50  # POST /splits and convert; PUT /splits/{id} allows max(50, the group's current member count)
ClientKey = Annotated[str, Field(min_length=1, max_length=64)]


class SplitMemberIn(EntryIn):
    """A full split member. `id` names an existing member (PUT /splits/{id} upsert, the convert anchor); without
    it the member is new. `client_key` is echoed in the response and never stored. For new members (and direct
    Python calls), entry_date, entry_time, posted_date, project_id and tags default to the group's when omitted
    (split_service.member_payload); on HTTP updates existing full members keep their own stored values."""

    id: Int32 | None = None
    client_key: ClientKey | None = None
    entry_date: date | None = None


class SplitKeepIn(BaseModel):
    """A metadata-only reference to an existing member (the only form a protected member accepts). Omitted fields
    stay as stored; sent fields, `null` and `[]` included, are applied. Amount, kind, account, category,
    counterparty, FX, fee / discount, rule, merchant, invoice and date fields are refused (extra="forbid")."""

    model_config = ConfigDict(extra="forbid")

    id: Int32
    keep: Literal[True]
    client_key: ClientKey | None = None
    name: ShortText | None = None
    project_id: Int32 | None = None
    tags: list[str] | None = None
    description: str | None = None


def _member_form(value) -> str:
    """Discriminator of SplitIn.members: `keep: true` selects SplitKeepIn, anything else a full member."""
    keep = value.get("keep") if isinstance(value, dict) else getattr(value, "keep", None)
    return "keep" if keep is True else "full"


SplitMemberItem = Annotated[
    Annotated[SplitMemberIn, Tag("full")] | Annotated[SplitKeepIn, Tag("keep")],
    Discriminator(_member_form),
]


class TransferIn(BaseModel):
    from_account_id: Int32
    to_account_id: Int32
    out_amount: Money
    in_amount: Money | None = None
    entry_date: date
    entry_time: time | None = None
    posted_date: date | None = None
    category_id: Int32 | None = None
    name: ShortText | None = None
    merchant: ShortText | None = None
    description: str | None = None
    project_id: Int32 | None = None
    tags: list[str] = []
    out_fee: ChildIn | None = None
    out_discount: ChildIn | None = None
    in_fee: ChildIn | None = None
    in_discount: ChildIn | None = None
    reward_rule_ids: list[Int32] = []


class SplitIn(BaseModel):
    """Body of POST /splits, PUT /splits/{id} and PUT /entries/{id}/split. Group fields plus 1+ members. The
    schema-level checks (duplicate ids, POST >= 2 without ids, convert: exactly the anchor with an id) run before
    any database read; PUT's <= max(50, current) needs the group, so it runs after the group lookup (404 group,
    409 group_scheduled come first). See the precedence chain in openspec accounting-ledger "Split write phases…"."""

    name: ShortText | None = None
    merchant: ShortText | None = None
    description: str | None = None
    entry_date: date
    entry_time: time | None = None
    posted_date: date | None = None
    project_id: Int32 | None = None
    tags: list[str] = []
    members: list[SplitMemberItem] = Field(min_length=1)

    @model_validator(mode="after")
    def _distinct_ids_and_client_keys(self) -> "SplitIn":
        ids = [member.id for member in self.members if member.id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("members: duplicate id")
        keys = [member.client_key for member in self.members if member.client_key is not None]
        if len(keys) != len(set(keys)):
            raise ValueError("members: duplicate client_key")
        return self


class SettleIn(BaseModel):
    account_id: Int32
    amount: Money
    original_amount: Money | None = None
    entry_date: date
    entry_time: time | None = None
    description: str | None = None


class RefundIn(BaseModel):
    account_id: Int32 | None = None
    amount: Money
    entry_date: date
    entry_time: time | None = None
    description: str | None = None


class BalanceAdjustmentIn(BaseModel):
    account_id: Int32
    target_balance: SignedMoney
    entry_date: date
    entry_time: time | None = None
    description: str | None = None


SETTLEMENT_SOURCES = ("portfolio:cathay",)  # the settlement feeds HomeHub can read (portfolio integration spec §4.2)
# The one currency each source's feed answers in (PR #234 review finding 1): an account carrying the source must be in
# it, and so must every feed row (`trade_settlement_service.currency_mismatch`). Phase 1: the 國泰 feed is TWD only.
SOURCE_CURRENCIES = {"portfolio:cathay": "TWD"}


def _empty_is_null(value):
    return None if value == "" else value


class AccountSourcesPatch(BaseModel):
    """Only the fields present are written (an explicit null clears one). `settlement_source` is one of
    `SETTLEMENT_SOURCES` or null; "" clears it as null does (R7 final review Minor 3)."""
    settlement_source: Annotated[Literal[SETTLEMENT_SOURCES] | None, BeforeValidator(_empty_is_null)] = None
    valuation_source: Annotated[str, Field(max_length=64)] | None = None


class AccountIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=64)]
    currency: Currency
    opening_balance: SignedMoney = Decimal("0")
    is_archived: bool = False
    group_id: Int32 | None = None
    icon: Annotated[str, Field(max_length=16)] | None = None
    logo: Annotated[str, Field(pattern=r"^[a-z0-9-]{1,32}$")] | None = None
    color: Color | None = None
    note: str | None = None
    sort_order: Int32 = 0
    include_in_total: bool = True
    is_credit: bool = False
    closing_day: Annotated[int, Field(ge=1, le=31)] | None = None
    due_rule: Literal["fixed_day", "days_after_closing"] | None = None
    due_value: Annotated[int, Field(ge=0, le=120)] | None = None
    credit_limit: NonNegativeMoney | None = None
    combined_account_id: Int32 | None = None
    credit_sharing_id: UUID | None = None
    # 額度共用: the full list of the OTHER accounts sharing this account's limit. Omitted (None) keeps the old
    # behaviour (credit_sharing_id written as sent); present, the service rebuilds the set from it atomically.
    credit_sharing_members: list[Int32] | None = None
    auto_pay_account_id: Int32 | None = None
    fx_fee_pct: Annotated[Decimal, Field(ge=0, le=100, max_digits=6, decimal_places=3)] | None = None
    fx_fee_rounding: RoundingMode | None = None
    fx_fee_refundable: bool = False
    # 1 點 = 1 元. Optional on purpose: a PUT that omits it keeps the stored value (older SPA / Hermes bodies), and
    # a POST without it creates the account with false.
    cash_equivalent: bool | None = None
    # 餘額 / 可用額度提醒值. A PUT that omits the key keeps the stored value (older SPA / Hermes bodies), except when
    # the same PUT changes `is_credit`: the number then means something else, so it is cleared. An explicit null
    # clears it.
    balance_alert_below: NonNegativeMoney | None = None


class PinIn(BaseModel):
    """Body of `PUT /accounts/{id}/pin` and `PUT /categories/{id}/pin`: the wanted state, so a repeat is harmless."""
    model_config = ConfigDict(extra="forbid")

    pinned: StrictBool


class AccountGroupIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=64)]
    sort_order: Int32 = 0


class CategoryIn(BaseModel):
    kind: EntryKind
    parent_id: Int32 | None = None
    name: Annotated[str, Field(min_length=1, max_length=64)]
    icon: Annotated[str, Field(max_length=16)] | None = None
    color: Color | None = None
    sort_order: Int32 = 0
    is_hidden: bool = False


class ProjectIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=128)]
    is_archived: bool = False
    sort_order: Int32 = 0
    exclude_from_reports: bool = False


ShareCapWith = Literal["none"] | Int32 | None


class RewardRuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, BeforeValidator(lambda v: v.strip() if isinstance(v, str) else v), Field(min_length=1, max_length=128)]
    method: Literal["percent", "fixed", "per_unit"]
    rate: Annotated[Decimal, Field(gt=0, le=100, decimal_places=4)] | None = None
    fixed_amount: Money | None = None
    unit_spend: Money | None = None
    unit_reward: Money | None = None
    spend_rounding: RoundingMode = "keep"
    window: Literal["statement_cycle", "calendar_month"] = "statement_cycle"
    posting: Literal["after_window", "after_transaction", "manual"]
    delay_days: int = Field(default=0, ge=0, le=365)
    post_month_offset: int = Field(default=0, ge=0, le=2)
    post_day: int = Field(default=1, ge=1, le=31)
    txn_rounding: RoundingMode = "keep"
    total_rounding: RoundingMode = "keep"
    total_cap: Money | None = None
    is_basic: bool = False
    excluded_category_ids: Annotated[list[Int32], Field(max_length=200)] | None = None
    reward_account_id: Int32 | None = None
    reward_project_id: Int32 | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    is_enabled: bool = True
    description: Annotated[str, Field(max_length=2000)] | None = None
    sort_order: Int32 | None = None
    share_cap_with: ShareCapWith = None

    @model_validator(mode="after")
    def _reset_unused_posting_fields(self) -> "RewardRuleIn":
        """Normalise only; cross-field rules raise from the service so `loc` names the field."""
        if self.posting == "after_window":
            self.delay_days = 0
        else:
            self.post_month_offset, self.post_day = 0, 1
            if self.posting == "manual":
                self.delay_days = 0
        return self


class RewardRuleUpdateIn(RewardRuleIn):
    """PUT body: a stored MOZE placeholder (fixed, amount 0) must stay editable; the service gates the 0 (#289)."""

    fixed_amount: NonNegativeMoney | None = None


class CounterpartyIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=128)]


class PreferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expense_income_colors: Literal["red_green", "green_red"]
    keypad_layout: Literal["calculator", "phone"]
    week_start: int = Field(ge=0, le=6)
    main_currency: str = Field(pattern=r"^[A-Z0-9]{3,8}$")
    hide_rewards_on_timeline: bool
    abbreviate_totals: bool


class OrderIn(BaseModel):
    ids: list[Int32] = Field(min_length=1)


class DefaultRuleSkippedOut(BaseModel):
    rule_id: int
    rule_name: str
    category_id: int
    reason: Literal["category_excluded"] = "category_excluded"


class SplitDefaultRuleSkippedOut(DefaultRuleSkippedOut):
    index: int


class EntryWriteOut(EntryDetailOut):
    """Detail of the written entry plus the foreign-transaction fee the client may add (never added silently), and
    any default basic reward rule skipped because of the entry's category."""

    proposed_fee: Decimal | None = None
    default_rule_skipped: DefaultRuleSkippedOut | None = None


class TransferOut(BaseModel):
    transfer_group_id: UUID
    out_entry_id: int
    in_entry_id: int


class SplitMemberRefOut(BaseModel):
    id: int
    client_key: str | None


class SplitOut(BaseModel):
    """Every split write (POST /splits, PUT /splits/{id} incl. dissolve, PUT /entries/{id}/split): ids and client
    keys in request order; group_id is null after a dissolve."""

    group_id: int | None
    member_ids: list[int]
    members: list[SplitMemberRefOut]
    default_rules_skipped: list[SplitDefaultRuleSkippedOut] = []


class SplitMergeIn(BaseModel):
    """POST /splits/merge: the existing entries to put into one new split group. `name`, `merchant` and
    `description` are the group's; an omitted `name` / `merchant` takes the lowest-id entry's. The undo of a release
    sends back what the release answered."""

    entry_ids: Annotated[list[Int32], Field(min_length=2, max_length=MAX_SPLIT_MEMBERS)]
    name: ShortText | None = None
    merchant: ShortText | None = None
    description: str | None = None

    @model_validator(mode="after")
    def _distinct(self):
        if len(set(self.entry_ids)) != len(self.entry_ids):
            raise ValueError("entry_ids: an entry is listed twice")
        return self


class ReleasedMatchOut(BaseModel):
    """One statement match a confirmed merge / release released (ids only). Neither route brings it back: the next
    reconciliation run (the daily batch, or `POST /accounts/{account_id}/statements/{statement_id}/reconcile`)
    matches the line again from the ledger."""

    entry_id: int | None
    group_id: int | None
    account_id: int
    statement_id: int
    line_id: int


class SplitFilledOut(BaseModel):
    """One member a release wrote a name or merchant on: `fields` holds `name`, `merchant` or both."""

    entry_id: int
    fields: list[str]


class SplitMergeOut(BaseModel):
    """POST /splits/merge: the new group and its members (ascending id). `POST /splits/{group_id}/release` undoes
    it. `released_matches` is empty unless the call carried `?release_matches=true` and the `confirm_token` of
    the preview: then it is exactly the previewed list."""

    group_id: int
    member_ids: list[int]
    name: str | None
    merchant: str | None
    description: str | None
    released_matches: list[ReleasedMatchOut] = []


class SplitReleaseOut(BaseModel):
    """POST /splits/{group_id}/release: the group that is gone, with what `POST /splits/merge` needs to build it
    again (`entry_ids` = `member_ids`, and the three fields). `remergeable` is false when that merge would be
    refused: several currencies, dates more than 7 days apart, or more than 50 members. `filled`: the members
    whose blank `name` or `merchant` took the group's value (the only member columns a release writes besides
    `group_id`); a merge does not blank them again."""

    group_id: int
    member_ids: list[int]
    name: str | None
    merchant: str | None
    description: str | None
    remergeable: bool
    filled: list[SplitFilledOut] = []
    released_matches: list[ReleasedMatchOut] = []


class SplitReleasePreviewOut(BaseModel):
    """GET /splits/{group_id}/release-preview: what `POST /splits/{group_id}/release` would do, read in one
    snapshot, without a lock and without a write. `would_fill`: the members whose blank `name` / `merchant` the
    release would fill with the group's (what the release then answers as `filled`). `matches`: None when no
    statement match is in the way; else the body a 409 `matches_unconfirmed` of the release carries (the release
    then needs `?release_matches=true` and that body's `confirm_token`), which holds `would_fill` again."""

    group_id: int
    member_ids: list[int]
    name: str | None
    merchant: str | None
    description: str | None
    remergeable: bool
    would_fill: list[SplitFilledOut] = []
    matches: dict[str, Any] | None = None


class RewardAccrualPostIn(BaseModel):
    """POST /reward-accruals/{id}/post: the reward row's date; null posts today (Asia/Taipei)."""

    model_config = ConfigDict(extra="forbid")

    on: date | None = None


class RewardAccrualPostOut(BaseModel):
    result: Literal["posted", "forfeited"]
    ledger_entry_id: int | None


class RewardRepriceIn(BaseModel):
    """POST /entries/{id}/reward-reprice (issue #306): `keep=false` reprices the purchase's posted rewards on its
    current figures and clears the `reward_posted` flag unless a rule_unlinked / window_moved / zero row remains;
    `keep=true` keeps them (保持原樣) and always clears it."""
    keep: bool = False


RepriceStatus = Literal["reprice", "same", "confirmed", "rule_unlinked", "window_moved", "row_edited", "zero"]


class RewardRepriceItemOut(BaseModel):
    accrual_id: int
    rule_id: int
    rule_name: str
    reward_entry_id: int | None
    booked: Decimal
    new: Decimal | None
    status: RepriceStatus


class RewardRepriceOut(BaseModel):
    entry_id: int
    flagged: bool
    items: list[RewardRepriceItemOut]
    applied: list[int]
