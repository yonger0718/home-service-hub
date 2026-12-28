import { EntryEinvoice } from '../components/accounting/inbox/einvoice.model';

export type EntryKind =
  | 'expense'
  | 'income'
  | 'transfer_out'
  | 'transfer_in'
  | 'receivable'
  | 'payable'
  | 'balance_adjustment'
  | 'fee'
  | 'discount'
  | 'reward'
  | 'interest'
  | 'refund';

/** Kinds created through `POST /entries`; the server applies the sign. */
export type WritableEntryKind = 'expense' | 'income' | 'receivable' | 'payable';
export type EntrySource = 'moze_import' | 'moze_backup' | 'manual' | 'hermes' | 'rule' | 'schedule' | 'statement';
export type FxSource = 'fx_api' | 'moze_backup' | 'manual';
export type DueRule = 'fixed_day' | 'days_after_closing';
export type RoundingMode = 'keep' | 'round' | 'floor' | 'ceil';
export type EntryGroupKind = 'split' | 'reward_claim' | 'installment';
export type RewardMethod = 'percent' | 'fixed' | 'per_unit';
export type RewardWindow = 'statement_cycle' | 'calendar_month';
export type RewardAccrualState = 'estimated' | 'posted' | 'bank_confirmed' | 'forfeited';
export type RewardPosting = 'after_window' | 'after_transaction' | 'manual';
export type ColorConvention = 'red_green' | 'green_red';
export type KeypadLayout = 'calculator' | 'phone';
export type ImportKind = 'moze_csv' | 'moze_backup';

/** Decimal values travel as strings (NUMERIC on the server); parse with Number() for display only. */
export interface RewardRule {
  id: number;
  account_id: number;
  name: string;
  method: RewardMethod;
  rate: string | null;
  fixed_amount: string | null;
  unit_spend: string | null;
  unit_reward: string | null;
  window: RewardWindow;
  posting: RewardPosting;
  delay_days: number;
  post_month_offset: number;
  post_day: number;
  spend_rounding: RoundingMode;
  txn_rounding: RoundingMode;
  total_rounding: RoundingMode;
  total_cap: string | null;
  shared_cap_id: string | null;
  is_basic: boolean;
  excluded_category_ids: number[];
  reward_account_id: number | null;
  reward_project_id: number | null;
  starts_on: string | null;
  ends_on: string | null;
  is_enabled: boolean;
  description: string | null;
  sort_order: number;
  moze_id: string | null;
}

/** `GET /accounts/{id}/reward-usage`: one item per in-date rule, a shared-cap group once (`rule_ids` lists every member). */
export interface RewardUsage {
  rule_ids: number[];
  shared_cap_id: string | null;
  name: string;
  window_start: string;
  window_end: string;
  used: string;
  estimated: string;
  cap: string | null;
  remaining: string | null;
  /** The account the row's first rule pays into; `reward_is_money` false → figures read 「N <name>」 (D1a). */
  reward_account_id: number;
  reward_account_name: string;
  reward_is_money: boolean;
}

/** One reward accrual on an entry (`EntryOut.accruals`). */
export interface RewardAccrual {
  id: number;
  rule_id: number;
  rule_name: string;
  estimate: string;
  amount: string;
  state: RewardAccrualState;
  post_on: string | null;
  ledger_entry_id: number | null;
  /** The reward row's amount (the bank's figure once `bank_confirmed`); null without a row (#294). */
  ledger_amount: string | null;
  /** The rule's reward account (its card when unset). */
  reward_account_id: number;
  reward_account_name: string;
}

/** `RewardRepriceItemOut.status` (#306): `reprice` / `same` / `zero` are repriceable, the rest are shown only. */
export type RewardRepriceStatus = 'reprice' | 'same' | 'zero' | 'confirmed' | 'rule_unlinked' | 'window_moved' | 'row_edited';

/** One posted / bank-confirmed accrual of a purchase: booked amount vs what it would be now (#306). */
export interface RewardRepriceItem {
  accrual_id: number;
  rule_id: number;
  rule_name: string;
  reward_entry_id: number | null;
  booked: string;
  new: string | null;
  status: RewardRepriceStatus;
}

/** `GET / POST /entries/{id}/reward-reprice` (#306). */
export interface RewardReprice {
  entry_id: number;
  flagged: boolean;
  items: RewardRepriceItem[];
  applied: number[];
}

export type ShareCapWith = 'none' | number | null;

/** Writable fields of a reward rule (`POST/PUT /accounts/{id}/reward-rules`). */
export interface RewardRuleInput {
  name: string;
  method: RewardMethod;
  rate: string | null;
  fixed_amount: string | null;
  unit_spend: string | null;
  unit_reward: string | null;
  window: RewardWindow;
  posting: RewardPosting;
  delay_days: number;
  post_month_offset: number;
  post_day: number;
  spend_rounding: RoundingMode;
  txn_rounding: RoundingMode;
  total_rounding: RoundingMode;
  total_cap: string | null;
  is_basic: boolean;
  excluded_category_ids: number[];
  reward_account_id: number | null;
  reward_project_id: number | null;
  starts_on: string | null;
  ends_on: string | null;
  is_enabled: boolean;
  description: string | null;
  sort_order?: number;
  share_cap_with?: ShareCapWith;
}

export type RewardRuleState = 'active' | 'disabled' | 'expired' | 'upcoming';

export interface RewardTotal {
  currency: string;
  amount: string;
}

export interface RewardRuleStats {
  linked_entries: number;
  linked_entries_12m: number;
  rewards_count: number;
  rewards_total: RewardTotal[];
  rewards_last_date: string | null;
}

export interface RewardRuleOverviewRule extends RewardRule {
  state: RewardRuleState;
  stats: RewardRuleStats;
}

export interface RewardRuleOverviewAccount {
  account_id: number;
  account_name: string;
  currency: string;
  is_credit: boolean;
  is_archived: boolean;
  icon: string | null;
  logo: string | null;
  logo_hash: string | null;
  /** The effective card closing day (own, else the combined parent's); null for calendar-only accounts. */
  closing_day: number | null;
  /** Today's window per in-date rule (a shared-cap group once), whatever the filters (#342). */
  usage: RewardUsage[];
  rules: RewardRuleOverviewRule[];
}

export interface RewardRuleCounts {
  active: number;
  disabled: number;
  expired: number;
  upcoming: number;
  enabled_expired: number;
}

export interface RewardRuleOverview {
  accounts: RewardRuleOverviewAccount[];
  counts: RewardRuleCounts;
}

export interface RewardRuleOverviewQuery {
  account_id?: number[];
  state?: RewardRuleState | 'all';
  include_archived_accounts?: boolean;
}

/** `AccountOut.valuation`: the portfolio's market total behind a `balance_kind: "valuation"` account (R7 spec §5). */
export interface AccountValuation {
  value: string;
  currency: string;
  as_of: string;
  /** Latest priced day behind `value`; null when nothing was priced yet. */
  priced_through: string | null;
  complete: boolean;
  /** Symbols without a price on `as_of`. */
  missing: string[];
}

/** `GET /accounts` row (`AccountOut`). */
export interface LedgerAccount {
  id: number;
  name: string;
  currency: string;
  opening_balance: string;
  /**
   * Ledger sum, or the portfolio market total for a `balance_kind: "valuation"` account; null while that valuation
   * is unavailable (no feed, incomplete prices) — shown as 市值暫不可得 and left out of every sum.
   */
  balance: string | null;
  /** Balance in the main currency; null when no rate to the main currency is cached (or `balance` is null). */
  balance_main: string | null;
  /** Combined-card family ledger sum as of `as_of`; null when standalone, mixed-currency, or valuation-backed. */
  family_balance: string | null;
  /**
   * Ids of the accounts combined into this one (one level, archived cards included), ascending; empty outside a
   * family. The account list leaves archived accounts out, so this is where an archived card still billed on this
   * account's statement shows. Absent from an API older than the field.
   */
  combined_child_ids?: number[];
  /** "valuation" when `valuation_source` is set on the account: `balance` is a market value, labelled 市值. */
  balance_kind: 'ledger' | 'valuation';
  /** True when the valuation shown is older than today's (or missing). */
  stale: boolean;
  valuation: AccountValuation | null;
  entry_count: number;
  group_id: number | null;
  group_name: string | null;
  icon: string | null;
  /** Bundled institution-logo slug (see theme/account-logos.ts); null = none. */
  logo: string | null;
  /** sha256 prefix of the uploaded logo image; null = none. Uploaded image beats `logo`. */
  logo_hash: string | null;
  color: string | null;
  is_archived: boolean;
  include_in_total: boolean;
  is_credit: boolean;
  /** 「1 點 = 1 元」 points account counted as money (#323 A2); absent from older APIs. */
  cash_equivalent?: boolean;
  closing_day: number | null;
  due_rule: DueRule | null;
  due_value: number | null;
  credit_limit: string | null;
  combined_account_id: number | null;
  credit_sharing_id: string | null;
  auto_pay_account_id: number | null;
  fx_fee_pct: string | null;
  fx_fee_rounding: RoundingMode | null;
  fx_fee_refundable: boolean;
  sort_order: number;
  moze_id: string | null;
  /**
   * Credit accounts with a limit: the limit plus the balance, pooled by the API across a shared-limit group
   * (`credit_sharing_id`); null otherwise, and for every member of a combined-card family (archived cards included)
   * that is not wholly in one such group. Shown and compared as it is, never recomputed here.
   */
  available_credit: string | null;
  /**
   * 提醒值 in the account's currency: a task shows while the balance (non-credit) or `available_credit` (credit) is
   * below it. Null = no alert; absent from an API older than the field.
   */
  balance_alert_below?: string | null;
  /**
   * 釘選: the account pickers list a pinned account first, in a 釘選 section. Set through `PUT /accounts/{id}/pin`
   * only; absent from an API older than the field, which reads as not pinned.
   */
  is_pinned?: boolean;
  rule_summaries: string[];
  settings_locally_edited: boolean;
}

/** `GET /accounts/{id}` (`AccountDetailOut`). */
export interface AccountDetail extends LedgerAccount {
  note: string | null;
  reward_rules: RewardRule[];
  /** Other accounts sharing this account's credit limit (same `credit_sharing_id`); empty when none. */
  credit_sharing_members: number[];
}

/** `GET /calendar/business-days?from=&to=`: closed days beyond weekends, and make-up workdays, within the range. */
export interface BusinessDays {
  holidays: string[];
  workdays: string[];
  /** Last day the server's holiday table knows; later dates shift over weekends only. */
  last_known_day: string;
}

/** `GET /accounts/{id}/summary?date_from=&date_to=` (`AccountPeriodSummaryOut`, Task 4); dates filter on `posted_date`. */
export interface AccountPeriodSummary {
  account_id: number;
  currency: string;
  date_from: string;
  date_to: string;
  /** Σ negative expense / fee amounts, net of refunds (negative when spend exceeds refunds). */
  spend: string;
  /** Σ positive income / interest / discount amounts. */
  income: string;
  /** Σ reward amounts. */
  rewards: string;
  /** Σ all amounts in the period. */
  net: string;
  /** Σ all non-`transfer_in` amounts in the period (signed); absent from an older API. */
  charges?: string;
  /**
   * Bank statement total of a credit card: its non-retired statement ending nearest to `date_to` (within 5 days, as a
   * bank's closing date drifts around the configured closing day); null without one; absent from an older API.
   */
  statement_total?: string | null;
  /** Balance as of `date_to` (posted-date based). */
  end_balance: string;
  count: number;
}

export interface EntryGroupSummary {
  id: number;
  kind: EntryGroupKind;
  name: string | null;
  /** The group row's own merchant / description, so a split edit can rebuild `PUT /splits` from them. */
  merchant: string | null;
  description: string | null;
  count: number;
  /** Sum of the members' amounts, in the first member's currency; null for a mixed-currency group without a cached rate. */
  total: string | null;
  /** Currency of `total` (the first member's currency; `EntryGroupSummaryOut.currency`, Task 4). */
  currency: string;
}

/**
 * `EntryOut.reward_batch` (#304): the posting batch of an engine reward row (same rule, window and entry_date). Display
 * only: the timeline and passbook fold a batch into one row. `count` / `total` cover the whole batch, not the page.
 */
export interface RewardBatch {
  rule_id: number;
  rule_name: string;
  window_start: string;
  window_end: string;
  entry_date: string;
  count: number;
  total: string;
  currency: string;
}

/** List row (`EntryOut`). */
export interface LedgerEntry {
  id: number;
  /** Linked-invoice item names matching `q` (only with `include_invoice_items`). */
  invoice_item_hits?: string[];
  kind: EntryKind;
  amount: string;
  currency: string;
  original_amount: string | null;
  original_currency: string | null;
  fx_rate: string | null;
  fx_source: FxSource | null;
  entry_date: string;
  entry_time: string | null;
  posted_date: string;
  account_id: number;
  account_name: string;
  /** Category path `main/sub`. */
  category: string | null;
  category_id: number | null;
  category_icon: string | null;
  category_color: string | null;
  project_id: number | null;
  project: string | null;
  name: string | null;
  merchant: string | null;
  counterparty: string | null;
  counterparty_id: number | null;
  description: string | null;
  tags: string[];
  parent_entry_id: number | null;
  transfer_group_id: string | null;
  group: EntryGroupSummary | null;
  rule_names: string[];
  invoice_number: string | null;
  needs_review: boolean;
  /** `EntryOut.review_reason`: why `needs_review` is set (`reward_posted`, #306); optional for older literals. */
  review_reason?: string | null;
  /**
   * `EntryOut.is_settlement` (plan-review round 2): true for 收款 / 還款 rows written by `settle` or imported from
   * MOZE types 5 / 6, with or without a `settles_entry_id` link. Such rows cannot be edited (`PUT` answers 422 `kind`).
   */
  is_settlement: boolean;
  /**
   * `EntryOut.is_closed`: a receivable / payable original closed by the MOZE import (target isSettle) or by 標記結清
   * (#391), even when its settlements do not net it to zero. The server then reports `open_amount` 0 and
   * `is_settled` true; 重新開啟 clears it.
   */
  is_closed: boolean;
  /**
   * `EntryOut.open_amount`: what is left on a receivable / payable original (|amount + Σ linked settlements|, 0 when
   * closed); null for every other row (settlements included).
   */
  open_amount: string | null;
  /** Running balance in canonical order (`EntryOut.running_balance`, Task 4); typed nullable so older payloads still parse. */
  running_balance: string | null;
  source: EntrySource;
  moze_id: string | null;
  locked: boolean;
  /** `EntryOut.schedule`: the posted schedule period that wrote this entry (週期 #k/N, 分期 #k/N pill); optional for older literals. */
  schedule?: EntryScheduleLink | null;
  /** `EntryOut.reward_batch` (#304); optional for older literals and payloads. */
  reward_batch?: RewardBatch | null;
}

/** `GET /entries/{id}` and every entry write response (`EntryDetailOut`). */
export interface EntryDetail extends LedgerEntry {
  einvoice?: EntryEinvoice | null;
  invoice_random: string | null;
  children: LedgerEntry[];
  /** Split members carry the server's protection flag (one predicate for the read flag and the write guard). */
  group_members: SplitGroupMember[];
  transfer_counterpart: LedgerEntry | null;
  settles: LedgerEntry | null;
  settled_by: LedgerEntry[];
  refunds: LedgerEntry | null;
  refunded_by: LedgerEntry[];
  rules: RewardRule[];
  rewards: LedgerEntry[];
  /** #509: the MOZE-era reward rows (no accrual) booked for this entry under a rule; the API refuses to remove the
   * entry's link to one of those rules while its row exists. Missing on an API from before #509. */
  moze_rewards?: { entry_id: number; rule_id: number }[];
  /** #509: this row is a MOZE-era reward row; its delete needs the server's preview and the owner's confirmation. */
  moze_reward?: boolean;
  accruals: RewardAccrual[];
  is_settled: boolean | null;
  refunded_amount: string;
  /** Write responses only: the foreign-transaction fee the account proposes, for the client to add. */
  proposed_fee?: string | null;
  /** `EntryDetailOut.loan_schedule`: a payable / receivable original that a schedule repays (剩餘 · 已還 · 下期). */
  loan_schedule?: LoanSchedule | null;
  /** `EntryDetailOut.debt_events` (#401): the closes / reopens of a receivable / payable, oldest first. Missing on an
   * API from before #401. */
  debt_events?: DebtEvent[];
}

/** `DebtEventOut` (#401). `open_amount`: the remainder a close took out or a reopen brought back. `needs_review`: this
 * close is the debt's latest event, left a remainder and waits for the owner's 已確認. */
export interface DebtEvent {
  id: number;
  action: 'close' | 'reopen';
  /** The caller's token label (`spa`, `hermes`, …); null without one. */
  actor: string | null;
  open_amount: string;
  currency: string;
  event_date: string;
  needs_review: boolean;
}

/** `DebtReviewItem` (#401): a close that waits for the owner. `deleted`: the entry is gone and the name, counterparty,
 * date and amount are the snapshot taken at the close. */
export interface DebtReviewItem {
  event_id: number;
  entry_id: number;
  deleted: boolean;
  kind: 'receivable' | 'payable';
  name: string | null;
  counterparty: string | null;
  entry_date: string;
  amount: string;
  currency: string;
  open_amount: string;
  /** #403: the debt's remainder now (`open_amount` is the one at the close). Null for a deleted debt; missing on an
   * API from before #403. */
  current_open_amount?: string | null;
  actor: string | null;
  event_date: string;
}

export interface DebtReviewPage {
  items: DebtReviewItem[];
  total: number;
}

export interface EntryPage {
  items: LedgerEntry[];
  total: number;
  limit: number;
  offset: number;
}

export interface EntryQuery {
  limit?: number;
  offset?: number;
  kind?: EntryKind | null;
  date_from?: string | null;
  date_to?: string | null;
  q?: string | null;
}

export interface AllEntriesQuery extends EntryQuery {
  /** Also match `q` against linked e-invoice item names. */
  include_invoice_items?: boolean;
  account_id?: number[];
  hide_rewards?: boolean;
  counterparty_id?: number;
  /** Only unsettled receivable / payable originals (settlements excluded). */
  open?: boolean;
  /** Rows carrying ANY of these tags. */
  tag?: string[];
  /** Rows in any of these categories or their sub-categories. */
  category_id?: number[];
  project_id?: number;
  /** Only rows without a project (#261); never sent together with `project_id`. */
  no_project?: boolean;
  /** Case-insensitive substring of the merchant (`%` and `_` are literal). */
  merchant?: string | null;
  /** Signed, inclusive bounds on the entry's amount in its account's currency (no conversion), as decimal strings. */
  amount_min?: string | null;
  amount_max?: string | null;
}

export interface MonthSummary {
  month: string;
  currency: string;
  /** Negative (sum of negative amounts), as `MonthSummaryOut` sends it; `net = income + expense`. */
  expense: string;
  income: string;
  net: string;
  /** Currencies without a cached rate to the main currency (left out of the totals). */
  missing_rates: string[];
  /** Spend per top-level category, largest first; absent from an older API (→ no distribution bar). */
  by_category?: CategoryExpense[];
}

/** One top-level category's spend in `MonthSummary.by_category`; `category_id: null` is 未分類. */
export interface CategoryExpense {
  category_id: number | null;
  name: string;
  color: string | null;
  /** Negative like `MonthSummary.expense` (net of refunds, so a refund-heavy root may be ≥ 0), 4 dp, main currency. */
  expense: string;
}

/** One entry_date of `GET /entries/summary/daily`; same rules and currency as `MonthSummary`. */
export interface DailySummaryDay {
  date: string;
  /** Negative (spend net of refunds) in the main currency. */
  expense: string;
  income: string;
  /** Rows counted into the figures. */
  count: number;
}

/** `GET /entries/summary/daily?month=`: days without counted rows are omitted. */
export interface DailySummary {
  month: string;
  currency: string;
  days: DailySummaryDay[];
  missing_rates: string[];
}

export interface ChildInput {
  /** Unsigned; the server stores fees negative and discounts positive. */
  amount: string;
  name: string | null;
}

export interface EntryInput {
  account_id: number;
  kind: WritableEntryKind;
  /** Unsigned, in the account currency; null when the server converts `original_amount`. */
  amount: string | null;
  original_amount: string | null;
  original_currency: string | null;
  fx_rate: string | null;
  entry_date: string;
  entry_time: string | null;
  posted_date: string | null;
  category_id: number | null;
  project_id: number | null;
  name: string | null;
  merchant: string | null;
  counterparty_id: number | null;
  description: string | null;
  tags: string[];
  invoice_number: string | null;
  invoice_random: string | null;
  fee: ChildInput | null;
  discount: ChildInput | null;
  reward_rule_ids: number[];
}

export interface TransferInput {
  from_account_id: number;
  to_account_id: number;
  out_amount: string;
  in_amount: string | null;
  entry_date: string;
  entry_time: string | null;
  posted_date: string | null;
  category_id: number | null;
  name: string | null;
  merchant: string | null;
  description: string | null;
  project_id: number | null;
  tags: string[];
  out_fee: ChildInput | null;
  out_discount: ChildInput | null;
  in_fee: ChildInput | null;
  in_discount: ChildInput | null;
  reward_rule_ids: number[];
}

/** A full split member: an entry payload, with `id` when it updates an existing member in place. */
export type SplitMemberInput = EntryInput & { id?: number; client_key: string };

/** A protected (or untouched) existing member: only these metadata fields may change. */
export interface SplitKeepInput {
  id: number;
  keep: true;
  client_key: string;
  name?: string | null;
  project_id?: number | null;
  tags?: string[];
  description?: string | null;
}

/** A row of `EntryDetail.group_members`. */
export interface SplitGroupMember extends LedgerEntry {
  protected: boolean;
  /** `settlement`, `refund`, `transfer`, `system`, `settled_original`, `scheduled_loan`, or null. */
  protected_reason: string | null;
}

export interface SplitInput {
  name: string | null;
  merchant: string | null;
  description: string | null;
  entry_date: string;
  entry_time: string | null;
  posted_date: string | null;
  project_id: number | null;
  tags: string[];
  members: Array<SplitMemberInput | SplitKeepInput>;
}

/** Every split write's answer, in request order; `group_id` is null after a dissolve. */
export interface SplitResult {
  group_id: number | null;
  member_ids: number[];
  members: Array<{ id: number; client_key: string | null }>;
}

/** `POST /splits/merge`: 2 to 50 existing entries; the three fields are the group's (the undo of a release sends
 * back what the release answered; omitted `name` / `merchant` take the lowest-id entry's). */
export interface SplitMergeInput {
  entry_ids: number[];
  name?: string | null;
  merchant?: string | null;
  description?: string | null;
}

/** One statement match a confirmed merge / release freed (ids only); the next reconciliation matches the line again. */
export interface ReleasedMatch {
  entry_id: number | null;
  group_id: number | null;
  account_id: number;
  statement_id: number;
  line_id: number;
}

export interface SplitMergeResult {
  group_id: number;
  member_ids: number[];
  name: string | null;
  merchant: string | null;
  description: string | null;
  released_matches: ReleasedMatch[];
}

/** `POST /splits/{id}/release`. `remergeable` false: a merge of `member_ids` would be refused, so there is no undo.
 * `filled`: the members whose blank name / merchant took the group's value. */
export interface SplitReleaseResult extends SplitMergeResult {
  remergeable: boolean;
  filled: Array<{ entry_id: number; fields: string[] }>;
}

export interface SettleInput {
  account_id: number;
  amount: string;
  /** Unsigned, in the debt's currency; sent only when the account's currency differs from the entry's. */
  original_amount?: string;
  entry_date: string;
  entry_time: string | null;
  description: string | null;
}

export interface RefundInput {
  account_id: number | null;
  amount: string;
  entry_date: string;
  entry_time: string | null;
  description: string | null;
}

export interface BalanceAdjustmentInput {
  account_id: number;
  target_balance: string;
  entry_date: string;
  entry_time: string | null;
  description: string | null;
}

export interface AccountInput {
  name: string;
  currency: string;
  opening_balance: string;
  is_archived: boolean;
  group_id: number | null;
  icon: string | null;
  logo: string | null;
  color: string | null;
  note: string | null;
  sort_order: number;
  include_in_total: boolean;
  is_credit: boolean;
  closing_day: number | null;
  due_rule: DueRule | null;
  due_value: number | null;
  credit_limit: string | null;
  combined_account_id: number | null;
  credit_sharing_id: string | null;
  auto_pay_account_id: number | null;
  fx_fee_pct: string | null;
  fx_fee_rounding: RoundingMode | null;
  fx_fee_refundable: boolean;
  /**
   * Full member list of the shared credit limit (other account ids). When present, the server gives
   * `{this account} ∪ members` one `credit_sharing_id` and clears it from accounts that left the set.
   */
  credit_sharing_members?: number[];
  /** Sent only when changed on a non-credit account; omitted keeps the stored value. */
  cash_equivalent?: boolean;
  /**
   * 提醒值; null clears it. Sent only when changed: omitted keeps the stored value, except that a write changing
   * `is_credit` without it clears it on the server.
   */
  balance_alert_below?: string | null;
}

export interface AccountGroup {
  id: number;
  name: string;
  sort_order: number;
  moze_id: string | null;
}

export interface AccountGroupInput {
  name: string;
  sort_order?: number;
}

export interface CategoryNode {
  id: number;
  kind: string;
  parent_id: number | null;
  name: string;
  icon: string | null;
  color: string | null;
  sort_order: number;
  is_hidden: boolean;
  /**
   * 釘選: the category picker lists a pinned category first. Set through `PUT /categories/{id}/pin` only; absent
   * from an API older than the field, which reads as not pinned.
   */
  is_pinned?: boolean;
  default_account_id: number | null;
  default_project_id: number | null;
  /** `CategoryOut.moze_id`; optional so hand-written test literals may omit it. */
  moze_id?: string | null;
  children: CategoryNode[];
}

export interface CategoryInput {
  kind: string;
  parent_id: number | null;
  name: string;
  icon: string | null;
  color: string | null;
  sort_order?: number;
  is_hidden?: boolean;
}

export interface Project {
  id: number;
  name: string;
  is_archived: boolean;
  sort_order: number;
  moze_id: string | null;
  /** 不計入報表 (add-accounting-reports D2); absent from an older API. */
  exclude_from_reports?: boolean;
}

export interface ProjectInput {
  name: string;
  is_archived?: boolean;
  sort_order?: number;
  exclude_from_reports?: boolean;
}

export interface Counterparty {
  id: number;
  name: string;
  /** `CounterpartyOut.moze_id`; optional so hand-written test literals may omit it. */
  moze_id?: string | null;
  /** Non-zero currencies only; `amount = −Σ amount` of that counterparty's receivable / payable entries. */
  open_amounts: { currency: string; amount: string }[];
  /**
   * `CounterpartyOut.open_count`: open (unsettled, not closed) receivable / payable originals; unlike `open_amounts`
   * it never nets the two sides. Optional so hand-written test literals may omit it (counts as 0).
   */
  open_count?: number;
}

export interface CounterpartyInput {
  name: string;
}

export interface Preference {
  expense_income_colors: ColorConvention;
  keypad_layout: KeypadLayout;
  week_start: number;
  main_currency: string;
  hide_rewards_on_timeline: boolean;
  abbreviate_totals: boolean;
}

/** Used until `GET /preference` answers, and when it fails. Mirrors the server defaults. */
export const DEFAULT_PREFERENCE: Preference = {
  expense_income_colors: 'red_green',
  keypad_layout: 'calculator',
  week_start: 0,
  main_currency: 'TWD',
  hide_rewards_on_timeline: false,
  abbreviate_totals: true,
};

export interface FxRateOut {
  date: string;
  base: string;
  quote: string;
  rate: string;
  source: string;
}

export interface BackupAccountReport {
  name: string;
  currency: string;
  balance: string;
  moze_part: string | null;
  previous_moze_part: string | null;
  moze_balance: string | null;
  difference: string | null;
  compared: boolean;
}

/** `import_run.summary` of a backup import (keys listed in the Interface Contract). */
export interface BackupImportReport {
  kind: ImportKind;
  exported_at: string | null;
  kind_counts: Record<string, number>;
  skipped_future: Record<string, number>;
  /** The schedule block of the import (definitions, periods, mirror-period reconciliation). */
  schedules?: ScheduleImportReport;
  groups: number;
  transfers: number;
  /** Transfers whose two legs imply different FX rates. */
  transfer_rate_mismatches: number;
  rules: number;
  attachments: number;
  counterparties: number;
  needs_review: { count: number; reasons: Record<string, number> };
  rules_unknown: number;
  settings_skipped: unknown[];
  accounts: BackupAccountReport[];
  compared_accounts: { compared: number; total: number };
  /** Names of the accounts whose balance could not be compared with MOZE. */
  not_compared: string[];
  fx_outliers: unknown[];
  confirmed_maps: Record<string, unknown>;
  accounts_created: string[];
  accounts_archived: string[];
  accounts_renamed: { from: string; to: string }[];
}

export interface BackupImportOptions {
  dryRun?: boolean;
  strict?: boolean;
  allowFxOutliers?: boolean;
  /** JSON object `{"old name": "new name"}` as a string (same as `POST /imports/moze`); empty means none. */
  renames?: string;
}

export interface UnpairedTransfer {
  row: number;
  account: string;
  kind: EntryKind;
  date: string;
  time: string | null;
  amount: string;
  currency: string;
}

/** CSV runs carry `unpaired_transfers`; backup runs carry the `BackupImportReport` keys. */
export interface ImportSummary extends Partial<BackupImportReport> {
  unpaired_transfers?: UnpairedTransfer[];
  error?: string;
}

export interface ImportRun {
  id: number | null;
  kind?: ImportKind;
  status: 'running' | 'succeeded' | 'failed' | 'dry_run';
  started_at: string;
  finished_at: string | null;
  file_name: string;
  file_sha256: string;
  row_count: number | null;
  summary: ImportSummary | null;
}

export const ENTRY_KIND_LABELS: Record<EntryKind, string> = {
  expense: '支出',
  income: '收入',
  transfer_out: '轉出',
  transfer_in: '轉入',
  receivable: '應收款項',
  payable: '應付款項',
  balance_adjustment: '餘額調整',
  fee: '手續費',
  discount: '折扣',
  reward: '紅利回饋',
  interest: '利息',
  refund: '退款',
};

/**
 * Design D25 default icons, applied client-side when a category has no icon:
 * keyed by the imported main-category name, then by record kind.
 */
export const DEFAULT_CATEGORY_ICONS: Record<string, string> = {
  飲食: '🍜',
  交通: '🚌',
  娛樂: '🎮',
  購物: '🛍️',
  個人: '💇',
  醫療: '🩺',
  家居: '🏠',
  家庭: '👨‍👩‍👧',
  生活: '🧾',
  學習: '📚',
  其他: '📦',
  對帳待分類: '🗂️',
  expense: '📦',
  income: '💰',
  transfer_out: '⇄',
  transfer_in: '⇄',
  receivable: '🤝',
  payable: '🏦',
  balance_adjustment: '⚖️',
  fee: '🧾',
  discount: '🧾',
  reward: '🧾',
  interest: '🧾',
  refund: '🧾',
};

/** Icon for a category without its own: by main-category name, then by kind, then 📦. */
export function defaultCategoryIcon(mainName: string | null | undefined, kind: string): string {
  return (mainName ? DEFAULT_CATEGORY_ICONS[mainName] : undefined) ?? DEFAULT_CATEGORY_ICONS[kind] ?? '📦';
}

// ---- schedules (週期 / 分期 / 待完成交易) -----------------------------------------------------------------------

export type ScheduleDefinitionKind = 'recurring' | 'installment';
export type ScheduleIntervalUnit = 'day' | 'week' | 'month' | 'year';
export type SchedulePostingMode = 'auto' | 'confirm';
export type ScheduleStatus = 'active' | 'paused' | 'ended';
export type ScheduleInstanceStatus = 'pending' | 'posted' | 'skipped';
export type ScheduleActor = 'auto' | 'owner' | 'import';
export type ScheduleLineKind =
  | 'expense'
  | 'income'
  | 'receivable'
  | 'payable'
  | 'transfer'
  | 'repayment'
  | 'collection'
  | 'interest';

/** One template line; amounts are unsigned decimal strings, the server applies the sign. */
export interface ScheduleLineInput {
  kind: ScheduleLineKind;
  account_id: number;
  to_account_id: number | null;
  to_amount: string | null;
  counterparty_id: number | null;
  category_id: number | null;
  project_id: number | null;
  amount: string;
  currency: string;
  loan_entry_id: number | null;
  /** Set only by the attach-loan endpoint; the server copies it forward when a PUT omits it for the same loan. */
  loan_from_seq?: number | null;
  name: string | null;
  merchant: string | null;
}

export interface ScheduleLine extends ScheduleLineInput {
  account_name: string | null;
  to_account_name: string | null;
  category: string | null;
  counterparty: string | null;
}

export interface ScheduleTemplateInput {
  lines: ScheduleLineInput[];
  description: string | null;
  tags: string[];
}

export interface ScheduleTemplate {
  lines: ScheduleLine[];
  description: string | null;
  tags: string[];
}

export interface CurrencyAmount {
  currency: string;
  amount: string;
}

export interface ScheduleFailing {
  instance_id: number;
  due_date: string;
  last_error: string;
}

/** `GET /schedules/definitions` row (`DefinitionOut`). */
export interface ScheduleDefinition {
  id: number;
  kind: ScheduleDefinitionKind;
  name: string;
  status: ScheduleStatus;
  posting_mode: SchedulePostingMode;
  interval_unit: ScheduleIntervalUnit;
  interval_n: number;
  anchor_date: string;
  day_of_month: number | null;
  first_seq: number;
  times: number | null;
  end_date: string | null;
  total_amount: string | null;
  auto_post_from: string;
  template: ScheduleTemplate;
  created_locally: boolean;
  /** The owner edited the template (D27): a backup import keeps it and lists MOZE's differing amounts. */
  template_owner_edited: boolean;
  imported: boolean;
  /** Imported and before cutover: 編輯整個排程 and 刪除 answer 409 locked_until_cutover. */
  locked: boolean;
  review_reason: string | null;
  generated_until: string | null;
  posted_count: number;
  skipped_count: number;
  pending_count: number;
  next_due_date: string | null;
  next_amount: CurrencyAmount[];
  /**
   * Positive magnitudes (spec §4.1b). Loans: what is still open on the linked loan and what was repaid; card
   * installments: what is left of the total (`repaid` null). The row words it 欠 / 待收 for a loan-kind template
   * (a repayment / collection line, linked or not) and 剩餘 otherwise.
   */
  remaining: string | null;
  repaid: string | null;
  loan_entry_id: number | null;
  needs_check: boolean;
  failing: ScheduleFailing | null;
  category_icon: string | null;
  category_color: string | null;
}

export interface ScheduleInstanceLine {
  kind: ScheduleLineKind;
  account_id: number;
  account_name: string | null;
  to_account_id: number | null;
  to_account_name: string | null;
  category: string | null;
  counterparty: string | null;
  /** Signed: money leaving the paying account is negative. */
  amount: string;
  currency: string;
}

/** `GET /schedules/instances` row (`InstanceOut`). */
export interface ScheduleInstance {
  id: number;
  definition_id: number;
  definition_name: string;
  kind: ScheduleDefinitionKind;
  posting_mode: SchedulePostingMode;
  seq: number;
  times: number | null;
  due_date: string;
  rule_date: string;
  status: ScheduleInstanceStatus;
  is_partial: boolean;
  overdue_days: number;
  lines: ScheduleInstanceLine[];
  totals: CurrencyAmount[];
  /** Unsigned amounts aligned with the template lines ("0" = not written), for repost bodies. */
  amounts: string[];
  last_error: string | null;
  reopened: boolean;
  edited_by_owner: boolean;
  note: string | null;
  posted_entry_ids: number[];
  acted_at: string | null;
  acted_by: ScheduleActor | null;
  category_icon: string | null;
  category_color: string | null;
}

export interface ScheduleDefinitionDetail extends ScheduleDefinition {
  instances: ScheduleInstance[];
  /** Decimal strings (or null): the unposted principal and what is still owed on the attached loan. */
  pending_principal: string | null;
  loan_remaining: string | null;
}

/** `GET /accounts/debts` per side: positive magnitudes in the main currency. */
export interface DebtTotal {
  open_main: string;
  count: number;
  unconverted: CurrencyAmount[];
}

export interface DebtsSummary {
  main_currency: string;
  payables: DebtTotal;
  receivables: DebtTotal;
}

export interface ScheduleLoanInput {
  account_id: number;
  counterparty_id: number;
  category_id: number | null;
  amount: string;
  entry_date: string;
  name: string | null;
}

export interface ScheduleDefinitionInput {
  kind: ScheduleDefinitionKind;
  name: string;
  template: ScheduleTemplateInput;
  interval_unit: ScheduleIntervalUnit;
  interval_n: number;
  anchor_date: string;
  day_of_month: number | null;
  times: number | null;
  end_date: string | null;
  total_amount: string | null;
  posting_mode: SchedulePostingMode;
  loan: ScheduleLoanInput | null;
}

/** `PUT /schedules/definitions/{id}`: the create fields except `kind` and `loan`; a left-out `posting_mode` keeps the stored one. */
export type ScheduleDefinitionUpdate = Omit<ScheduleDefinitionInput, 'kind' | 'loan' | 'posting_mode'> & {
  posting_mode?: SchedulePostingMode;
};

/** 套用範圍 of a period edit: 僅這一期 / 這一期與之後 / 全部週期. */
export type ScheduleInstanceScope = 'this' | 'following' | 'all';

/** `PUT /schedules/instances/{id}` `scope` (套用範圍): 僅這一期 / 這一期與之後 / 全部週期 — the name Task 24 uses. */
export type ScheduleAmountScope = ScheduleInstanceScope;

/** `PUT /schedules/instances/{id}` (`InstanceUpdateIn`). */
export interface ScheduleInstanceUpdate {
  due_date?: string;
  amounts?: string[];
  scope?: ScheduleInstanceScope;
}

export interface ScheduleInstanceQuery {
  from?: string;
  until?: string;
  status?: ScheduleInstanceStatus | 'all';
  definition_id?: number;
  queue?: boolean;
}

export interface ScheduleCatchUpResult {
  posted: number[];
  failed: { instance_id: number; error: string } | null;
  definition: ScheduleDefinition;
}

export interface ScheduleRunReport {
  trigger: string;
  today: string;
  status: string;
  generated: number;
  /** Ids of the definitions whose generation failed in this run. */
  generation_failed: number[];
  posted: number[];
  failed: number[];
  stopped_definitions: number[];
}

/** `EntryOut.schedule`. */
export interface EntryScheduleLink {
  definition_id: number;
  instance_id: number;
  kind: ScheduleDefinitionKind;
  seq: number;
  times: number | null;
  name: string;
  is_partial: boolean;
  acted_by: ScheduleActor | null;
  posted_entry_ids: number[];
}

/** `EntryDetailOut.loan_schedule`. */
export interface LoanSchedule {
  definition_id: number;
  name: string;
  status: ScheduleStatus;
  posting_mode: SchedulePostingMode;
  posted_count: number;
  times: number | null;
  next_due_date: string | null;
  next_amount: CurrencyAmount[];
  /** Positive magnitudes: the entry's kind says whether it is owed (欠) or to collect (待收). */
  remaining: string | null;
  repaid: string | null;
  needs_check: boolean;
}

/** One differing line of a period (Multica R-F5): HomeHub's amount against MOZE's record; owner-facing, never logged. */
export interface ScheduleAmountDiffer {
  definition_id: number;
  name: string;
  seq: number;
  date: string;
  line: number;
  kind: ScheduleLineKind | 'transfer_in';
  amount: string;
  moze_amount: string;
}

/** `review[].reason` of a backup import's schedules block (`not_live` / `loan_missing` also land on `review_reason`). */
export type ScheduleReviewReason =
  | 'interval_mismatch'
  | 'same_date'
  | 'no_records'
  | 'event_missing'
  | 'seq_conflict'
  | 'account_missing'
  | 'loan_missing'
  | 'not_live';

/** `summary.schedules` of a backup import. */
export interface ScheduleImportReport {
  definitions: Record<'recurring' | 'installment' | 'single', { created: number; updated: number; ended: number; deleted: number }>;
  instances: Record<string, number>;
  records_mapped: number;
  rewards_ignored: number;
  unsupported_types: Record<string, number>;
  past_records_already_posted: number;
  past_records_already_skipped: number;
  past_records_amount_differs: { count: number; instance_ids: number[]; lines: ScheduleAmountDiffer[] };
  /** R-F1: owner-edited pending periods whose MOZE record turned past (the record was not imported). */
  past_records_owner_pending: { definition_id: number; seq: number; date: string }[];
  relinked: { templates: number; settlements: number };
  review: { moze_id: string; reason: ScheduleReviewReason }[];
  /** R-A3: pending periods whose kept amounts (owner price, owner edit) differ from MOZE's, per line. */
  amount_differs: ScheduleAmountDiffer[];
  loan_remainder_check: { definition: string; moze_remainder: string; open_amount: string; difference: string }[];
  /** MOZE records hanging off a skipped / owner-held period (fee, discount, …): not imported, MOZE type number kept. */
  dependants_suppressed: { count: number; records: { moze_id: string; parent_moze_id: string; type: number }[] };
}
