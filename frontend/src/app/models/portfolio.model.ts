export enum TransactionType {
  BUY = 'BUY',
  SELL = 'SELL'
}

export type PositionSide = 'LONG' | 'SHORT';
export type MarketCode = 'TW' | 'US' | 'LSE';
export type HoldingKey = `${string}|${MarketCode}`;
export type Broker =
  | 'TW_CATHAY'
  | 'TW_SINOPAC'
  | 'TW_MANUAL'
  | 'IB'
  | 'FIRSTRADE'
  | 'SCHWAB'
  | 'FOREIGN_MANUAL';

export const BROKER_LABELS: Record<Broker, string> = {
  IB: 'IB',
  FIRSTRADE: 'Firstrade',
  SCHWAB: 'Schwab',
  TW_CATHAY: '國泰',
  TW_SINOPAC: '永豐',
  TW_MANUAL: '國泰',
  FOREIGN_MANUAL: '海外手動',
};

export function brokerLabel(broker: Broker | null | undefined): string {
  if (!broker) return '';
  return BROKER_LABELS[broker] ?? broker;
}

export interface HoldingIdentity {
  symbol: string;
  market: MarketCode;
}

export function holdingKey(h: HoldingIdentity): HoldingKey {
  return `${h.symbol}|${h.market}`;
}

export interface Transaction {
  id: number;
  symbol: string;
  name?: string;
  type: TransactionType;
  broker?: Broker | null;
  market?: MarketCode;
  currency?: string;
  fx_rate_to_twd?: number | string;
  position_side?: PositionSide;
  quantity: number;
  price: number;
  trade_date?: string | Date;
  fee: number;
  tax: number;
  is_day_trade?: boolean;
  /** 小樹點數 paid the whole buy: the row books no cash. */
  paid_with_points?: boolean;
  created_at?: string;
  updated_at?: string;
}

export type ImportKind = 'transactions' | 'dividends';

/**
 * `rehash` (Cathay only): an existing trade re-fingerprinted in place, nothing inserted. `covered`: already booked by a 對帳單 import.
 * `held`, `flagged`, `unsupported`: Firstrade only (`FirstradeOutcome`).
 */
export type ImportRowStatus = 'new' | 'duplicate' | 'covered' | 'rehash' | 'unresolved' | 'error' | 'held' | 'flagged' | 'unsupported';

export interface ImportRow {
  row_index: number;
  fingerprint: string;
  payload: Record<string, string | null>;
  /** Per-row fate from the import response; absent on older APIs. */
  status?: ImportRowStatus | null;
}

export interface ImportError {
  row_index: number;
  message: string;
}

export interface UnresolvedName {
  name: string;
  occurrences: number;
  sample_dates: string[];
}

export type OverrideStatus =
  | 'verified'
  | 'name_mismatch'
  | 'not_traded_on_date'
  | 'fetch_failed'
  | 'user_overridden';

export interface OverrideValidation {
  name: string;
  code: string;
  status: OverrideStatus;
  expected_name?: string | null;
  fetched_name?: string | null;
}

export type FirstradeOutcome = 'new' | 'duplicate' | 'held' | 'flagged' | 'unsupported' | 'error';

/** The check of a Firstrade file, in the answer of its dry run and of its import. */
export interface FirstradeImportCheck {
  file_sha256: string;
  /** First day (ISO) whose rows are held back. */
  held_from: string;
  /** First and last day among the rows that are not held; null when there is none. */
  coverage_start: string | null;
  coverage_end: string | null;
  counts: Record<FirstradeOutcome, number>;
  warnings: { code: string; previous_end: string; first_day: string }[];
  /** The import of this file sends it back: it names the file and this result. */
  confirmation: string;
  /**
   * Tax rows: a dividend with withheld tax is one line of the file and two rows (the dividend and the tax), so `counts`
   * add up to more than the file has lines. `rows`: tax rows of the file in any outcome; `new`: the ones this import
   * writes; `new_amount`: their total, positive. Absent on older APIs.
   */
  withholding?: { rows: number; new: number; new_amount: string; currency: string };
  /** Dry run only: the moment (ISO-8601, UTC) from which `confirmation` is refused; null when it is not known. Absent on older APIs. */
  valid_until?: string | null;
}

export interface ImportResult {
  parsed: number;
  created: number;
  skipped_duplicates: number;
  covered?: number;
  rehashed?: number;
  would_rehash?: number;
  would_insert?: number;
  would_skip_duplicate?: number;
  skipped_unresolved?: number;
  skipped_unverified?: number;
  unresolved_names?: UnresolvedName[];
  override_validations?: OverrideValidation[];
  dry_run: boolean;
  errors: ImportError[];
  created_ids: number[];
  rows: ImportRow[];
  recalc_scheduled?: boolean;
  csv_format?: 'generic' | 'cathay' | 'IB' | 'FIRSTRADE' | 'SCHWAB';
  /** Only for a Firstrade file. */
  import_check?: FirstradeImportCheck;
}

export type BrokerCashFlowType = 'deposit' | 'withdrawal' | 'interest' | 'dividend_cash' | 'fee';

export const CASH_FLOW_TYPE_LABELS: Record<BrokerCashFlowType, string> = {
  deposit: '存入',
  withdrawal: '提領',
  interest: '利息',
  dividend_cash: '股利',
  fee: '費用',
};

export interface BrokerCashFlow {
  id?: number;
  broker: Broker;
  date: string;
  type: BrokerCashFlowType | string;
  amount: string | number;
  currency: string;
  fx_rate_to_twd?: string | number | null;
  note?: string | null;
  import_fingerprint?: string | null;
  created_at?: string;
}

export interface BrokerCashBalance {
  broker: Broker;
  currency: string;
  balance: string | number;
  as_of_date: string;
}

export interface BrokerCsvImportResult {
  detected_broker: string | null;
  /** Only for a Firstrade file. */
  import_check?: FirstradeImportCheck;
  dry_run: boolean;
  transactions: any[];
  cash_flows: any[];
  counts: {
    created: number;
    skipped: number;
    rejected: number;
  };
  errors: {
    row_index: number;
    reason: string;
  }[];
}

export interface DeferredDividendEvent {
  symbol: string;
  ex_date: string;
  cash_dividend_per_share: string | null;
  stock_dividend_per_thousand: string | null;
  eligible_quantity: string;
  payment_date: string | null;
  source: string;
  status: 'deferred' | 'pending' | 'unresolved' | 'confirmed';
  reason: string;
}

export interface RecalcStepStatus {
  name: string;
  status: 'ok' | 'failed' | 'skipped' | 'partial';
  detail?: Record<string, unknown> & {
    deferred_events?: DeferredDividendEvent[];
    source_errors?: { source: string; symbol: string; year: number; reason: string }[];
  };
  error?: string | null;
}

export type CathayPendingStatus = 'held' | 'mismatch' | 'conflict';
export interface CathayPendingDay { trade_date: string; status: CathayPendingStatus; reason: string | null; since: string | null; last_at: string | null; }
export interface CathayPending { items: CathayPendingDay[]; total: number; truncated: boolean; }
export interface CathayRun { run_at: string; result: 'ok' | 'latched' | 'failed'; code: string | null; files_seen: number; posted: number; }
export interface CathayRuns { latest: CathayRun | null; latest_ok: CathayRun | null; }

/** 永豐期貨對帳單 pending (`GET …/sinopac-futures-statement/pending`): `key` a date (`day`) or `YYYY-MM` (`month`). */
export type FuturesPendingStatus = 'conflict' | 'findings';
export interface FuturesPendingItem {
  key: string;
  kind: 'day' | 'month';
  status: FuturesPendingStatus;
  /** Findings codes joined by `,` (`prev:MM/DD`, `gap:n`, `carry`, `diff:BK`), cut at 40 characters; null on a conflict. */
  reason: string | null;
  since: string | null;
  last_at: string | null;
}
export interface FuturesPending { items: FuturesPendingItem[]; total: number; truncated: boolean; }
/** `GET …/sinopac-futures-statement/runs/latest`: the 國泰 run vocabulary. */
export type FuturesRuns = CathayRuns;

export interface RecalcStatus {
  kind?: 'import' | 'quotes';
  quote_refresh?: RecalcStatus;
  state: 'idle' | 'running' | 'completed' | 'partial' | 'failed';
  started_at?: string;
  finished_at?: string | null;
  recalc_from?: string | null;
  recalc_to?: string | null;
  touched_symbols?: string[];
  current_step?: string | null;
  steps?: RecalcStepStatus[];
}

export interface RecalcTriggerResponse {
  recalc_scheduled: boolean;
  start_date: string;
  end_date: string;
  touched_symbols: string[];
}

export type DividendMatchState =
  | 'matched'
  | 'estimated'
  | 'overdue'
  | 'received_no_estimate'
  | 'ambiguous'
  | 'no_symbol'
  | 'tax_without_dividend';

export type DividendMatchReason =
  | 'several_candidates'
  | 'amount_mismatch'
  | 'currency_mismatch'
  | 'payment_may_be_among_later_rows'
  | 'holder_unknown'
  | 'no_dividend_row'
  | 'several_dividend_rows';

export type DividendMatchRateSource = 'broker' | 'estimate' | 'dividend_row' | 'none';

export interface DividendMatchLine {
  state: DividendMatchState;
  reason?: DividendMatchReason | string | null;
  counted: boolean;
  rate_source: DividendMatchRateSource;
  broker?: Broker | string | null;
  symbol?: string | null;
  market?: MarketCode | string | null;
  currency: string;
  day: string;
  amount: number | string;
  fx_rate_to_twd?: number | string | null;
  amount_twd?: number | string | null;
  broker_currency?: string | null;
  dividend_id?: number | null;
  ex_date?: string | null;
  estimate?: number | string | null;
  cash_flow_id?: number | null;
  paid_date?: string | null;
  gross?: number | string | null;
  tax?: number | string | null;
  net?: number | string | null;
  tax_row_ids?: number[];
}

export interface Dividend {
  match_lines?: DividendMatchLine[];
  receipt_status?: 'pending' | 'confirmed' | 'legacy_unknown' | 'unresolved';
  payment_date?: string | null;
  payment_date_source?: string | null;
  receipt_date?: string | null;
  receipt_account_id?: number | null;
  revision?: number;
  source_correction?: Record<string, unknown> | null;
  review_reason?: string | null;
  id: number;
  symbol: string;
  amount: number;
  currency?: string;
  /** TWD per unit of `currency` (a Decimal string from the API); missing for some foreign rows. */
  fx_rate_to_twd?: number | string | null;
  market?: MarketCode;
  ex_dividend_date: string | Date;
  received_date?: string | Date;
  fee?: number;
  tax?: number;
  cash_dividend_per_share?: number;
  stock_dividend_shares?: number;
  source?: string;
  quantity_at_record_date?: number;
  created_at?: string;
  updated_at?: string;
}

export interface UpcomingEvent {
  date: string;
  symbol: string;
  name?: string;
  type: 'CASH_DIV' | 'STOCK_DIV' | 'BOTH' | 'FACE_VALUE';
  cash_dividend?: string;
  stock_dividend_shares?: string;
  ratio?: string;
  reference_price_change?: string;
  source?: string;
}

export interface EstimatedMarketTotals {
  currency: string | null;
  market_value: number | string | null;
  cost: number | string | null;
  unrealized_pnl: number | string | null;
  recorded_dividends: number | string | null;
  pending_dividends_net: number | string;
  estimated_pnl_with_dividends: number | string | null;
  estimated_pnl_percent: number | string | null;
}

export interface StockHolding {
  pending_dividends_net?: number | string;
  estimated_pnl_with_dividends?: number | string | null;
  estimated_pnl_percent?: number | string | null;
  estimated_pnl_with_dividends_native?: number | string | null;
  estimated_pnl_percent_native?: number | string | null;
  symbol: string;
  market: MarketCode;
  name?: string;
  total_quantity: number;
  avg_cost: number;
  current_price: number;
  market_value: number;
  unrealized_pnl: number;
  unrealized_pnl_percent: number;
  day_change_amount: number;
  day_change_percent: number;
  day_pnl: number;
  total_dividends: number;
  total_pnl_with_dividend: number;
  native_close: number | string | null;
  native_currency: string | null;
  live_fx_rate_to_twd: number | string | null;
  avg_cost_native: number | string | null;
  market_value_native: number | string | null;
  unrealized_pnl_native: number | string | null;
  unrealized_pnl_percent_native: number | string | null;
  total_dividends_native: number | string | null;
  total_pnl_with_dividend_native: number | string | null;
  xirr?: number;              // 年化報酬率，e.g. 0.1523 = 15.23%
  xirr_1m: number | null;
  xirr_3m: number | null;
  xirr_1y: number | null;
  xirr_ytd: number | null;
  period_return_1m?: number | null;
  period_return_3m?: number | null;
  period_return_ytd?: number | null;
}

/** A symbol held on a day with no price to value it at; the snapshot row of that day counts it as 0. */
export interface UnpricedHolding {
  symbol: string;
  market: string;
  reason: 'no_close_yet' | 'no_fx_rate';
}

/** Why a window XIRR is withheld: its opening snapshot row, of `opening_date`, left these holdings out. */
export interface IncompleteXirrWindow {
  opening_date: string;
  unpriced: UnpricedHolding[];
}

export type XirrWindowKey = '1m' | '3m' | '1y' | 'ytd';

export interface PortfolioSummary {
  total_pending_dividends_net?: number | string;
  estimated_pnl_with_dividends?: number | string | null;
  estimated_pnl_percent?: number | string | null;
  market_totals?: Partial<Record<MarketCode, EstimatedMarketTotals>>;
  total_market_value: number;
  total_cash_twd: string;
  /** 永豐期貨 equity (4-decimal string); absent on responses cached before it existed. */
  futures_equity_twd?: string;
  total_assets_twd: string;
  total_cost: number;
  total_unrealized_pnl: number;
  total_unrealized_pnl_percent: number;
  total_day_pnl: number;
  total_dividends: number;
  total_realized_pnl: number;     // 累積已實現損益（含當沖）
  holdings: StockHolding[];
  portfolio_xirr?: number;    // 整體投資組合年化報酬率
  portfolio_xirr_1m: number | null;
  portfolio_xirr_3m: number | null;
  portfolio_xirr_1y: number | null;
  portfolio_xirr_ytd: number | null;
  portfolio_period_return_1m?: number | null;
  portfolio_period_return_3m?: number | null;
  portfolio_period_return_ytd?: number | null;
  portfolio_period_return_start_1m?: string | null;
  portfolio_period_return_start_3m?: string | null;
  portfolio_period_return_start_ytd?: string | null;
  /** Windows whose XIRR is withheld for incomplete data; absent on an API from before the field (= none). */
  portfolio_xirr_incomplete?: Partial<Record<XirrWindowKey, IncompleteXirrWindow>>;
  /** The owner's remark on the lifetime figure (`portfolio_xirr`), set on the host; plain text. Null or missing: none. */
  portfolio_xirr_note?: string | null;
}

export interface NetworthPoint {
  date: string;
  total_market_value: string;
  total_cash_twd: string;
  futures_equity_twd?: string;
  total_assets_twd: string;
  total_cost: string;
  total_unrealized_pnl: string;
  total_dividends: string;
  total_realized_pnl: string;
  portfolio_xirr: string | null;
  /** Σ external flows through this date, TWD (4-decimal string); absent on responses cached before D3. */
  net_flow_twd?: string;
  net_flow_known?: boolean;
  /** The day had a held symbol with no price, so the row's market value leaves it out; absent = complete. */
  valuation_incomplete?: boolean;
  unpriced?: UnpricedHolding[];
}

export interface CorporateAction {
  id: number;
  symbol: string;
  effective_date: string;
  action_type: string;
  ratio: string;
  source: string;
  source_event_key: string;
}

export interface ExDividendRecord {
  symbol: string;
  name: string;
  ex_dividend_date?: string;
  ex_rights_date?: string;
  cash_dividend?: string;
  stock_dividend?: string;
}

export interface Paged<T> {
  items: T[];
  total: number;
}

export interface PagedDividends extends Paged<Dividend> {
  broker_only_lines?: DividendMatchLine[];
}

export interface TransactionQuery {
  offset?: number;
  limit?: number;
  symbol?: string | null;
  date_from?: string | null;
  date_to?: string | null;
  side?: 'BUY' | 'SELL' | null;
  broker?: Broker | null;
  sort?: string;
}

export interface DividendQuery {
  offset?: number;
  limit?: number;
  symbol?: string | null;
  date_from?: string | null;
  date_to?: string | null;
  source?: string | null;
  sort?: string;
}

export interface RealizedPnlEvent {
  trade_date: string;
  symbol: string;
  market: MarketCode;
  broker?: Broker | null;
  name: string | null;
  quantity: number;
  sell_price: string;
  avg_cost_at_sale: string;
  fee: string;
  tax: string;
  proceeds_gross: string;
  proceeds_net: string;
  cost_out: string;
  realized_pnl: string;
  native_sell_price?: string | number | null;
  native_proceeds_gross?: string | number | null;
  native_proceeds: string | number | null;
  native_cost: string | number | null;
  native_fee?: string | number | null;
  native_tax?: string | number | null;
  native_currency: string | null;
  is_day_trade: boolean;
  position_side: PositionSide;
  note: string | null;
}

export interface RealizedPnlSummary {
  filter_scope_total: string;
  filter_scope_count: number;
  ytd_total: string;
  ytd_count: number;
}

export interface RealizedPnlQuery {
  offset?: number;
  limit?: number;
  symbol?: string | null;
  date_from?: string | null;
  date_to?: string | null;
  year?: number | null;
  day_trade_only?: boolean | null;
  broker?: Broker | null;
  sort?: string;
}

export type RealizedPnlPaged = Paged<RealizedPnlEvent> & { summary: RealizedPnlSummary };

export type BrokerEnum = 'cathay' | 'sinopac' | 'firstrade' | 'ib' | 'cs' | 'other';

export type CashTransactionType =
  | 'deposit' | 'withdraw'
  | 'trade'
  | 'buy_settle' | 'sell_settle'
  | 'fee' | 'tax'
  | 'dividend_cash' | 'interest_in'
  | 'margin_interest' | 'wire_fee'
  | 'fx_convert';

export type CreateCashTransactionType = Exclude<CashTransactionType, 'trade'>;

export type CashTransactionSource = 'manual' | 'csv_import' | 'auto_derive';

export interface BrokerAccount {
  id: number;
  broker: BrokerEnum;
  nickname: string;
  currency: string;
  opening_balance: string;
  opening_date: string;
  is_active: boolean;
  created_at: string;
  native_balance: string;
  target_balance?: string | null;
  target_currency?: string | null;
}

export interface CreateBrokerAccount {
  broker: BrokerEnum;
  nickname: string;
  currency: string;
  opening_balance?: string;
  opening_date: string;
  is_active?: boolean;
}

export interface PatchBrokerAccount {
  nickname?: string;
  opening_balance?: string;
  opening_date?: string;
  is_active?: boolean;
}

export interface CashTransaction {
  id: number;
  account_id: number;
  txn_date: string;
  type: CashTransactionType;
  amount: string;
  currency: string;
  note?: string | null;
  related_transaction_id?: number | null;
  related_dividend_id?: number | null;
  /** Response-only context from the linked transaction / dividend (decimals as strings). */
  related_symbol?: string | null;
  related_quantity?: string | null;
  /** Asia/Taipei calendar date of the trade, `YYYY-MM-DD`. */
  related_trade_date?: string | null;
  related_per_share?: string | null;
  related_fee?: string | null;
  related_tax?: string | null;
  child_legs?: CashTransaction[] | null;
  source: CashTransactionSource;
  import_fingerprint: string;
  created_at: string;
}

export interface CreateCashTransaction {
  txn_date: string;
  type: CreateCashTransactionType;
  amount: string;
  currency: string;
  note?: string | null;
}

export interface CashTransactionQuery {
  date_from?: string;
  date_to?: string;
  type?: CashTransactionType;
  sort?: string;
  offset?: number;
  limit?: number;
  merge_related?: boolean;
}

export interface CashTransactionPaged {
  items: CashTransaction[];
  total: number;
  offset: number;
  limit: number;
}

export interface BalancePoint {
  date: string;
  balance: string;
}

export interface BalanceHistory {
  account_id: number;
  currency: string;
  points: BalancePoint[];
}

export interface AccountsList {
  items: BrokerAccount[];
  target_currency: string | null;
  total_target_balance: string | null;
  skipped_currencies: string[];
}

export interface FxFetchPerBase {
  success: boolean;
  upserted: number;
  source_url: string | null;
  error: string | null;
}

export interface FxFetchResult {
  success: boolean;
  per_base: Record<string, FxFetchPerBase>;
  upserted_count: number;
  error: string | null;
}

export interface FuturesSummaryValue {
  total_equity: string;
  balance: string;
  source_date: string;
  source_kind: 'daily' | 'monthly';
  positions_open: boolean;
  frozen: boolean;
}

export interface FuturesLatestDaily {
  statement_date: string;
  withdrawable: string;
  initial_margin: string;
  maintenance_margin: string;
  excess_margin: string;
  margin_call: string;
}

export interface FuturesMonth {
  month: string;
  pnl: string | null;
  pnl_complete: boolean;
  pnl_reason: 'no_baseline' | 'findings' | null;
  futures_realized: string;
}

/** `GET /api/portfolio/futures/summary`; `month` is null only when `value` is null. */
export interface FuturesSummary {
  as_of: string;
  /**
   * Latest TW exchange close before `as_of` (`YYYY-MM-DD`). Missing (an API before the field existed), `undefined`
   * and `null` all mean "unknown", which is never stale; read by `futuresStaleSince`.
   */
  prev_trading_day?: string | null;
  value: FuturesSummaryValue | null;
  latest_daily: FuturesLatestDaily | null;
  month: FuturesMonth | null;
  /**
   * The latest 累計損益 point on or before `as_of`. Added by PR D: missing (an older API) means null.
   */
  cumulative?: FuturesCumulativePoint | null;
}

/** One 累計損益 point (權益 − 累計淨入金) on a statement date; `pnl` is a 4-decimal string. */
export interface FuturesCumulativePoint {
  date: string;
  pnl: string;
}

/**
 * `GET /api/portfolio/futures/cumulative`: points oldest first; `start` = the earliest statement's month (`YYYY-MM`),
 * `latest` = the last point, `ends_early` = the first month that could not be linked (the series stops before it).
 */
export interface FuturesCumulative {
  start: string | null;
  points: FuturesCumulativePoint[];
  latest: FuturesCumulativePoint | null;
  ends_early: string | null;
}

/** `GET /api/portfolio/futures/months`: month keys (`YYYY-MM`), newest first. */
export interface FuturesMonths {
  months: string[];
}

export interface FuturesClose {
  date: string;
  qty: number;
  price: string;
}

export interface FuturesFill {
  kind: 'future' | 'option';
  order_no: string;
  product: string;
  month: string;
  strike: string | null;
  right: 'Call' | 'Put' | null;
  action: '新買' | '新賣' | '平買' | '平賣';
  qty: number;
  price: string;
  tax: string;
  fee: string;
  /** 平倉損益 for a future, 權利金 for an option. */
  pnl: string;
  closes: FuturesClose[];
}

export interface FuturesFillsTotal {
  tax: string;
  fee: string;
  pnl: string;
}

export interface FuturesDeposit {
  direction: 'in' | 'out';
  amount: string;
}

export interface FuturesDay {
  date: string;
  no_trade: boolean;
  fills: FuturesFill[];
  fills_total: FuturesFillsTotal | null;
  deposits: FuturesDeposit[];
}

export interface FuturesDetailSummary {
  futures_realized: string;
  premium_net: string;
  fees_and_tax: string;
  deposits_net: string;
  source: 'monthly' | 'daily_sum';
  complete: boolean;
  reason: 'findings' | null;
  missing_days: number;
  /**
   * daily_sum: how many of this month's daily statements carry findings (acked or not); monthly: 0. Optional only so
   * the SPA tolerates an older API (SPA released ahead of it, or an API rollback) that does not send it yet.
   */
  findings_count?: number;
}

export interface FuturesPosition {
  /**
   * The lot's 新倉 date, `YYYY-MM-DD`. Optional only so the SPA tolerates an older API (SPA released ahead of it, or
   * an API rollback) that does not send it yet; the lot line then has no date part.
   */
  opened?: string;
  product: string;
  month: string;
  strike: string | null;
  right: 'Call' | 'Put' | null;
  side: '買' | '賣';
  qty: number;
  entry_price: string;
  mark_price: string;
  /** 未沖銷損益, for a future. */
  unrealized: string;
  /** 權利金市值 for an option, signed by side as the API returns it (a sold option is negative). */
  premium_value: string;
}

export interface FuturesPositions {
  date: string;
  month_end_may_differ: boolean;
  items: FuturesPosition[];
}

/** `GET /api/portfolio/futures/detail?month=YYYY-MM`. */
export interface FuturesDetail {
  month: string;
  summary: FuturesDetailSummary;
  days: FuturesDay[];
  positions: FuturesPositions | null;
}
