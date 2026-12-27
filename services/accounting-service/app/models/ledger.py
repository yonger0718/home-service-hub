from sqlalchemy import (
    DDL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Enum,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
    event,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB
from sqlalchemy.sql import func

from ..database import Base, TimestampMixin

ENTRY_KINDS = (
    "expense",
    "income",
    "transfer_out",
    "transfer_in",
    "receivable",
    "payable",
    "balance_adjustment",
    "fee",
    "discount",
    "reward",
    "interest",
    "refund",
)
SYSTEM_KINDS = ("fee", "discount", "reward", "interest", "balance_adjustment")
ENTRY_SOURCES = ("moze_import", "moze_backup", "manual", "hermes", "rule", "schedule", "statement")
MOZE_SOURCES = ("moze_import", "moze_backup")
FX_SOURCES = ("fx_api", "moze_backup", "manual")
DUE_RULES = ("fixed_day", "days_after_closing")
ROUNDING_MODES = ("keep", "round", "floor", "ceil")
ENTRY_GROUP_KINDS = ("split", "reward_claim", "installment")
REWARD_METHODS = ("percent", "fixed", "per_unit")
REWARD_WINDOWS = ("statement_cycle", "calendar_month")
REWARD_ACCRUAL_STATES = ("estimated", "posted", "bank_confirmed", "forfeited")
REWARD_POSTINGS = ("after_window", "after_transaction", "manual")
COLOR_CONVENTIONS = ("red_green", "green_red")
KEYPAD_LAYOUTS = ("calculator", "phone")
# The statement_source_root type is created by app/models/statements.py, which imports this tuple.
STATEMENT_SOURCE_ROOTS = ("mail", "manual")

entry_kind_enum = Enum(*ENTRY_KINDS, name="entry_kind")
entry_source_enum = Enum(*ENTRY_SOURCES, name="entry_source")
fx_source_enum = Enum(*FX_SOURCES, name="fx_source")
due_rule_enum = Enum(*DUE_RULES, name="due_rule")
rounding_mode_enum = Enum(*ROUNDING_MODES, name="rounding_mode")
entry_group_kind_enum = Enum(*ENTRY_GROUP_KINDS, name="entry_group_kind")
reward_method_enum = Enum(*REWARD_METHODS, name="reward_method")
reward_window_enum = Enum(*REWARD_WINDOWS, name="reward_window")
reward_accrual_state_enum = Enum(*REWARD_ACCRUAL_STATES, name="reward_accrual_state")
reward_posting_enum = Enum(*REWARD_POSTINGS, name="reward_posting")
color_convention_enum = Enum(*COLOR_CONVENTIONS, name="color_convention")
keypad_layout_enum = Enum(*KEYPAD_LAYOUTS, name="keypad_layout")

# posted_date defaults to entry_date (D14). A column default cannot read another column,
# so a BEFORE trigger fills it; the migration installs the same function and trigger.
POSTED_DATE_FUNCTION_SQL = """
CREATE FUNCTION ledger_entry_default_posted_date() RETURNS trigger AS $$
BEGIN
    IF NEW.posted_date IS NULL THEN
        NEW.posted_date := NEW.entry_date;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""
POSTED_DATE_TRIGGER_SQL = """
CREATE TRIGGER trg_ledger_entry_posted_date
BEFORE INSERT OR UPDATE ON ledger_entry
FOR EACH ROW EXECUTE FUNCTION ledger_entry_default_posted_date()
"""

# A collection (receivable, amount > 0) or repayment (payable, amount < 0) must carry
# is_settlement, and only receivable/payable rows may carry it. The migration uses the same text.
SETTLEMENT_SIGN_SQL = (
    "(is_settlement OR NOT ((kind = 'receivable' AND amount > 0) OR (kind = 'payable' AND amount < 0)))"
    " AND (NOT is_settlement OR kind IN ('receivable', 'payable'))"
)


class AccountGroup(Base):
    __tablename__ = "account_group"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False, unique=True)
    sort_order = Column(Integer, nullable=False, server_default=text("0"))
    moze_id = Column(String(64), nullable=True, unique=True)


class Account(Base, TimestampMixin):
    __tablename__ = "account"
    __table_args__ = (
        CheckConstraint("closing_day BETWEEN 1 AND 31", name="ck_account_closing_day"),
        CheckConstraint("combined_account_id <> id", name="ck_account_combined_not_self"),
        CheckConstraint("balance_alert_below >= 0", name="ck_account_balance_alert_nonneg"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False, unique=True)
    currency = Column(String(8), nullable=False)
    opening_balance = Column(Numeric(20, 4), nullable=False, server_default=text("0"))
    is_archived = Column(Boolean, nullable=False, server_default=text("false"))
    group_id = Column(Integer, ForeignKey("account_group.id"), nullable=True)
    icon = Column(String(16), nullable=True)
    logo = Column(String(32), nullable=True)
    color = Column(String(9), nullable=True)
    note = Column(Text, nullable=True)
    sort_order = Column(Integer, nullable=False, server_default=text("0"))
    include_in_total = Column(Boolean, nullable=False, server_default=text("true"))
    is_credit = Column(Boolean, nullable=False, server_default=text("false"))
    closing_day = Column(SmallInteger, nullable=True)
    due_rule = Column(due_rule_enum, nullable=True)
    due_value = Column(SmallInteger, nullable=True)
    credit_limit = Column(Numeric(20, 4), nullable=True)
    # 餘額 / 可用額度提醒 (add-balance-alerts D1): an amount in the account's currency, NULL = no alert. A non-credit
    # account alerts when its balance is below it, a credit account when its available credit is. Only the account
    # write path sets it; the MOZE backup import never does.
    balance_alert_below = Column(Numeric(20, 4), nullable=True)
    combined_account_id = Column(Integer, ForeignKey("account.id"), nullable=True)
    credit_sharing_id = Column(Uuid, nullable=True)
    auto_pay_account_id = Column(Integer, ForeignKey("account.id"), nullable=True)
    fx_fee_pct = Column(Numeric(6, 3), nullable=True)
    fx_fee_rounding = Column(rounding_mode_enum, nullable=True)
    fx_fee_refundable = Column(Boolean, nullable=False, server_default=text("false"))
    # 1 點 = 1 元: rewards paid into this account count as money (polish-reward-and-account-settings D1a, PR A2).
    cash_equivalent = Column(Boolean, nullable=False, server_default=text("false"))
    settings_locally_edited = Column(Boolean, nullable=False, server_default=text("false"))
    # 釘選 (add-pinned-accounts-categories D1): shown first in the account pickers. Only `PUT /accounts/{id}/pin` sets
    # it; that write does not touch `settings_locally_edited`, and the MOZE backup import never reads or writes it.
    is_pinned = Column(Boolean, nullable=False, server_default=text("false"))
    moze_id = Column(String(64), nullable=True, unique=True)
    statement_password_rule = Column(String(64), nullable=True)
    statement_live_from = Column(Date, nullable=True)
    settlement_source = Column(String(64), nullable=True)
    valuation_source = Column(String(64), nullable=True)
    # app/models/statements.py owns (creates) the statement_source_root type; the PostgreSQL ENUM is used here
    # because the generic Enum silently ignores create_type.
    statement_source_root = Column(
        ENUM(*STATEMENT_SOURCE_ROOTS, name="statement_source_root", create_type=False), nullable=True
    )


class AccountLogoImage(Base):
    """Uploaded account logo, already normalised to a 256×256 PNG by account_logo_service. One row per account."""

    __tablename__ = "account_logo_image"

    account_id = Column(Integer, ForeignKey("account.id", ondelete="CASCADE"), primary_key=True)
    png = Column(LargeBinary, nullable=False)
    sha256 = Column(String(64), nullable=False)
    source_media_type = Column(String(32), nullable=False)
    source_bytes = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class Category(Base):
    __tablename__ = "category"
    __table_args__ = (
        UniqueConstraint(
            "kind",
            "parent_id",
            "name",
            name="uq_category_kind_parent_name",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id = Column(Integer, primary_key=True)
    kind = Column(entry_kind_enum, nullable=False)
    parent_id = Column(Integer, ForeignKey("category.id"), nullable=True)
    name = Column(String(64), nullable=False)
    icon = Column(String(16), nullable=True)
    color = Column(String(9), nullable=True)
    sort_order = Column(Integer, nullable=False, server_default=text("0"))
    is_hidden = Column(Boolean, nullable=False, server_default=text("false"))
    # 釘選: shown first in the category picker of its own kind. Only `PUT /categories/{id}/pin` sets it; neither the
    # category save nor a MOZE import does.
    is_pinned = Column(Boolean, nullable=False, server_default=text("false"))
    default_account_id = Column(Integer, ForeignKey("account.id"), nullable=True)
    default_project_id = Column(Integer, ForeignKey("project.id"), nullable=True)
    moze_id = Column(String(64), nullable=True, unique=True)


class Project(Base):
    __tablename__ = "project"

    id = Column(Integer, primary_key=True)
    name = Column(String(128), nullable=False, unique=True)
    is_archived = Column(Boolean, nullable=False, server_default=text("false"))
    sort_order = Column(Integer, nullable=False, server_default=text("0"))
    moze_id = Column(String(64), nullable=True, unique=True)
    exclude_from_reports = Column(Boolean, nullable=False, server_default=text("false"))


class Counterparty(Base):
    __tablename__ = "counterparty"

    id = Column(Integer, primary_key=True)
    name = Column(String(128), nullable=False, unique=True)
    moze_id = Column(String(64), nullable=True, unique=True)


class EntryGroup(Base):
    __tablename__ = "entry_group"

    id = Column(Integer, primary_key=True)
    kind = Column(entry_group_kind_enum, nullable=False)
    name = Column(String(128), nullable=True)
    merchant = Column(String(128), nullable=True)
    description = Column(Text, nullable=True)
    moze_id = Column(String(64), nullable=True, unique=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class RewardRule(Base):
    __tablename__ = "reward_rule"
    __table_args__ = (
        CheckConstraint("post_month_offset BETWEEN 0 AND 2", name="ck_reward_rule_post_month_offset"),
        CheckConstraint("post_day BETWEEN 1 AND 31", name="ck_reward_rule_post_day"),
        Index("ix_reward_rule_account_id", "account_id"),
    )

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey("account.id"), nullable=False)
    name = Column(String(128), nullable=False)
    method = Column(reward_method_enum, nullable=False)
    rate = Column(Numeric(8, 4), nullable=True)
    fixed_amount = Column(Numeric(20, 4), nullable=True)
    window = Column(reward_window_enum, nullable=False, server_default=text("'statement_cycle'"))
    posting = Column(reward_posting_enum, nullable=False)
    delay_days = Column(SmallInteger, nullable=False, server_default=text("0"))
    post_month_offset = Column(SmallInteger, nullable=False, server_default=text("0"))
    post_day = Column(SmallInteger, nullable=False, server_default=text("1"))
    txn_rounding = Column(rounding_mode_enum, nullable=False, server_default=text("'keep'"))
    total_rounding = Column(rounding_mode_enum, nullable=False, server_default=text("'keep'"))
    total_cap = Column(Numeric(20, 4), nullable=True)
    unit_spend = Column(Numeric(20, 4), nullable=True)
    unit_reward = Column(Numeric(20, 4), nullable=True)
    spend_rounding = Column(rounding_mode_enum, nullable=False, server_default=text("'keep'"))
    shared_cap_id = Column(Uuid, nullable=True)
    is_basic = Column(Boolean, nullable=False, server_default=text("false"))
    excluded_category_ids = Column(ARRAY(Integer), nullable=False, server_default=text("'{}'::integer[]"))
    reward_account_id = Column(Integer, ForeignKey("account.id"), nullable=True)
    reward_project_id = Column(Integer, ForeignKey("project.id"), nullable=True)
    starts_on = Column(Date, nullable=True)
    ends_on = Column(Date, nullable=True)
    is_enabled = Column(Boolean, nullable=False, server_default=text("true"))
    description = Column(Text, nullable=True)
    sort_order = Column(Integer, nullable=False, server_default=text("0"))
    moze_id = Column(String(64), nullable=True, unique=True)


class RewardAccrual(Base):
    __tablename__ = "reward_accrual"
    __table_args__ = (
        UniqueConstraint("source_entry_id", "rule_id", name="ux_reward_accrual_source_rule"),
        Index("ix_reward_accrual_rule_window", "rule_id", "window_start"),
        Index("ix_reward_accrual_state_post_on", "state", "post_on"),
    )

    id = Column(Integer, primary_key=True)
    source_entry_id = Column(Integer, ForeignKey("ledger_entry.id", ondelete="SET NULL"), nullable=True)
    rule_id = Column(Integer, ForeignKey("reward_rule.id", ondelete="RESTRICT"), nullable=False)
    window_start = Column(Date, nullable=False)
    window_end = Column(Date, nullable=False)
    post_on = Column(Date, nullable=True)
    estimate = Column(Numeric(20, 4), nullable=False)
    amount = Column(Numeric(20, 4), nullable=False)
    state = Column(reward_accrual_state_enum, nullable=False, server_default=text("'estimated'"))
    ledger_entry_id = Column(Integer, ForeignKey("ledger_entry.id", ondelete="SET NULL"), nullable=True, unique=True)
    confirmed_statement_id = Column(Integer, ForeignKey("account_statement.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class LedgerEntry(Base):
    __tablename__ = "ledger_entry"
    __table_args__ = (
        Index("ix_ledger_entry_account_order", "account_id", "entry_date", "entry_time", "seq"),
        Index("ix_ledger_entry_account_posted", "account_id", "posted_date"),
        Index("ix_ledger_entry_entry_date", "entry_date"),
        Index("ix_ledger_entry_transfer_group_id", "transfer_group_id"),
        Index("ix_ledger_entry_counterparty_id", "counterparty_id"),
        Index("ix_ledger_entry_group_id", "group_id"),
        Index("ix_ledger_entry_settles_entry_id", "settles_entry_id"),
        Index("ix_ledger_entry_reward_source_entry_id", "reward_source_entry_id"),
        Index("ix_ledger_entry_refunds_entry_id", "refunds_entry_id"),
        Index("ix_ledger_entry_parent_entry_id", "parent_entry_id"),
        Index("ix_ledger_entry_source", "source"),
        Index(
            "ux_ledger_entry_reward_source_rule",
            "reward_source_entry_id",
            "reward_rule_id",
            unique=True,
            postgresql_where=text("reward_source_entry_id IS NOT NULL AND reward_rule_id IS NOT NULL"),
        ),
        CheckConstraint(SETTLEMENT_SIGN_SQL, name="ck_ledger_entry_settlement_sign"),
    )

    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey("account.id", ondelete="RESTRICT"), nullable=False)
    kind = Column(entry_kind_enum, nullable=False)
    amount = Column(Numeric(20, 4), nullable=False)
    currency = Column(String(8), nullable=False)
    original_amount = Column(Numeric(20, 4), nullable=True)
    original_currency = Column(String(8), nullable=True)
    fx_rate = Column(Numeric(20, 10), nullable=True)
    fx_source = Column(fx_source_enum, nullable=True)
    entry_date = Column(Date, nullable=False)
    entry_time = Column(Time, nullable=True)
    # Filled from entry_date by trg_ledger_entry_posted_date when NULL; FetchedValue makes the ORM reload it.
    posted_date = Column(Date, nullable=False, server_default=FetchedValue(), server_onupdate=FetchedValue())
    category_id = Column(Integer, ForeignKey("category.id"), nullable=True)
    project_id = Column(Integer, ForeignKey("project.id"), nullable=True)
    name = Column(String(128), nullable=True)
    merchant = Column(String(128), nullable=True)
    counterparty_id = Column(Integer, ForeignKey("counterparty.id"), nullable=True)
    description = Column(Text, nullable=True)
    tags = Column(ARRAY(Text), nullable=False, server_default=text("'{}'::text[]"))
    parent_entry_id = Column(Integer, ForeignKey("ledger_entry.id"), nullable=True)
    group_id = Column(Integer, ForeignKey("entry_group.id"), nullable=True)
    transfer_group_id = Column(Uuid, nullable=True)
    settles_entry_id = Column(Integer, ForeignKey("ledger_entry.id", ondelete="SET NULL"), nullable=True)
    refunds_entry_id = Column(Integer, ForeignKey("ledger_entry.id", ondelete="SET NULL"), nullable=True)
    # True for collections/repayments (set by settle, the backup importer and the CSV importer by sign).
    is_settlement = Column(Boolean, nullable=False, server_default=text("false"))
    # A closed receivable / payable: no remainder, whatever its settlements sum to. Set by the MOZE import (its
    # AHTarget's isSettle) and by POST /entries/{id}/close; cleared by POST /entries/{id}/reopen (#391).
    is_closed = Column(Boolean, nullable=False, server_default=text("false"))
    reward_rule_id = Column(Integer, ForeignKey("reward_rule.id"), nullable=True)
    reward_source_entry_id = Column(Integer, ForeignKey("ledger_entry.id", ondelete="SET NULL"), nullable=True)
    invoice_number = Column(String(16), nullable=True)
    invoice_random = Column(String(8), nullable=True)
    needs_review = Column(Boolean, nullable=False, server_default=text("false"))
    review_reason = Column(String(32), nullable=True)
    source = Column(entry_source_enum, nullable=False)
    import_run_id = Column(Integer, ForeignKey("import_run.id"), nullable=True)
    moze_id = Column(String(64), nullable=True, unique=True)
    seq = Column(
        BigInteger,
        nullable=False,
        unique=True,
        server_default=text("nextval('ledger_entry_seq_seq')"),
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


event.listen(LedgerEntry.__table__, "after_create", DDL(POSTED_DATE_FUNCTION_SQL))
event.listen(LedgerEntry.__table__, "after_create", DDL(POSTED_DATE_TRIGGER_SQL))


class DebtStateEvent(Base):
    """One change of a debt's `is_closed` through POST /entries/{id}/close or /reopen (#401).

    `entry_id` carries NO foreign key on purpose: the event outlives the entry (ledger ids are never reused), and the
    entry delete path keeps its lock order and FK actions. The entry_* / counterparty columns are a snapshot for the
    day the entry is gone. `reviewed_at`: the owner's confirmation; set at once when the caller held the owner's scope.
    """

    __tablename__ = "debt_state_event"
    __table_args__ = (
        CheckConstraint("action IN ('close', 'reopen')", name="ck_debt_state_event_action"),
        Index("ix_debt_state_event_entry_id", "entry_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    entry_id = Column(Integer, nullable=False)
    action = Column(String(8), nullable=False)
    actor = Column(String(64), nullable=True)
    # What `settlement_service.open_amount` said at that moment: the remainder a close took out or a reopen brought back.
    open_amount = Column(Numeric(20, 4), nullable=False)
    currency = Column(String(8), nullable=False)
    entry_kind = Column(String(16), nullable=False)
    entry_name = Column(String(128), nullable=True)
    counterparty = Column(String(128), nullable=True)
    entry_amount = Column(Numeric(20, 4), nullable=False)
    entry_date = Column(Date, nullable=False)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class EntryRewardRule(Base):
    __tablename__ = "entry_reward_rule"

    entry_id = Column(Integer, ForeignKey("ledger_entry.id", ondelete="CASCADE"), primary_key=True)
    rule_id = Column(Integer, ForeignKey("reward_rule.id", ondelete="RESTRICT"), primary_key=True)


class Preference(Base):
    __tablename__ = "preference"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_preference_single_row"),
        CheckConstraint("week_start BETWEEN 0 AND 6", name="ck_preference_week_start"),
    )

    id = Column(Integer, primary_key=True, autoincrement=False, server_default=text("1"))
    expense_income_colors = Column(color_convention_enum, nullable=False, server_default=text("'red_green'"))
    keypad_layout = Column(keypad_layout_enum, nullable=False, server_default=text("'calculator'"))
    week_start = Column(SmallInteger, nullable=False, server_default=text("0"))
    main_currency = Column(String(8), nullable=False, server_default=text("'TWD'"))
    hide_rewards_on_timeline = Column(Boolean, nullable=False, server_default=text("false"))
    abbreviate_totals = Column(Boolean, nullable=False, server_default=text("true"))


class Budget(Base):
    __tablename__ = "budget"
    __table_args__ = (
        CheckConstraint("scope IN ('total', 'category', 'project')", name="ck_budget_scope"),
        CheckConstraint("amount > 0", name="ck_budget_amount_positive"),
        Index("ix_budget_identity", "scope", "category_id", "project_id", "effective_from"),
        Index(
            "uq_budget_identity_live",
            "scope",
            text("coalesce(category_id, 0)"),
            text("coalesce(project_id, 0)"),
            text("coalesce(effective_from, '')"),
            unique=True,
            postgresql_where=text("NOT archived"),
        ),
    )

    id = Column(Integer, primary_key=True)
    scope = Column(String(16), nullable=False)
    category_id = Column(Integer, ForeignKey("category.id", ondelete="CASCADE"), nullable=True)
    project_id = Column(Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=True)
    amount = Column(Numeric(20, 4), nullable=False)
    effective_from = Column(String(7), nullable=True)
    archived = Column(Boolean, nullable=False, server_default=text("false"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class SavedReport(Base):
    __tablename__ = "saved_report"

    id = Column(Integer, primary_key=True)
    name = Column(String(40), nullable=False, unique=True)
    config = Column(JSONB, nullable=False)
    chart = Column(String(8), nullable=False)
    pinned = Column(Boolean, nullable=False, server_default=text("false"))
    sort_order = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
