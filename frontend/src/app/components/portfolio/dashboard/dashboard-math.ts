import { Observable, map } from 'rxjs';

import {
  Dividend,
  IncompleteXirrWindow,
  MarketCode,
  NetworthPoint,
  Paged,
  PortfolioSummary,
  StockHolding,
  XirrWindowKey,
} from '../../../models/portfolio.model';
import { MARKET_LABELS } from '../market';
import { allPages } from '../paging';

export { MARKET_LABELS };

function num(value: number | string | null | undefined): number {
  const n = Number(value ?? 0);
  return Number.isFinite(n) ? n : 0;
}

/** A total that is present (including "0") counts as is; only an absent or non-numeric one falls back to the parts. */
export function assetsTotal(p: {
  total_assets_twd?: number | string | null;
  total_market_value?: number | string | null;
  total_cash_twd?: number | string | null;
  futures_equity_twd?: number | string | null;
}): number {
  const total = p.total_assets_twd;
  if (total != null && total !== '' && Number.isFinite(Number(total))) return Number(total);
  return num(p.total_market_value) + num(p.total_cash_twd) + num(p.futures_equity_twd);
}

/** 今日 pill: the day P&L against the assets before today; no percent when that base is not positive. */
export function todayChange(
  summary: Pick<PortfolioSummary, 'total_day_pnl'> &
    Partial<Pick<PortfolioSummary, 'total_assets_twd' | 'total_market_value' | 'total_cash_twd' | 'futures_equity_twd'>>,
): { amount: number; percent: number | null } {
  const amount = num(summary.total_day_pnl);
  const base = assetsTotal(summary) - amount;
  return { amount, percent: base > 0 ? (amount / base) * 100 : null };
}

/**
 * Hero bar: stocks, cash and futures equity, each clamped at zero (a negative balance takes no share, it stays in the
 * amounts and the legend). Pending dividends are legend-only.
 */
export function composition(
  summary: Pick<PortfolioSummary, 'total_market_value' | 'total_cash_twd'> &
    Partial<Pick<PortfolioSummary, 'total_pending_dividends_net' | 'futures_equity_twd'>>,
): { stocks: number; cash: number; pending: number; stocksPct: number; cashPct: number; futures: number; futuresPct: number } {
  const stocks = num(summary.total_market_value);
  const cash = num(summary.total_cash_twd);
  const futures = num(summary.futures_equity_twd);
  const pending = num(summary.total_pending_dividends_net);
  const barStocks = Math.max(0, stocks);
  const barCash = Math.max(0, cash);
  const barFutures = Math.max(0, futures);
  const total = barStocks + barCash + barFutures;
  return {
    stocks,
    cash,
    pending,
    stocksPct: total > 0 ? (barStocks / total) * 100 : 0,
    cashPct: total > 0 ? (barCash / total) * 100 : 0,
    futures,
    futuresPct: total > 0 ? (barFutures / total) * 100 : 0,
  };
}

const TAIPEI_PARTS = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Taipei',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  weekday: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});

function taipeiParts(date: Date): { weekday: string; hour: number; minute: number; time: string; day: string; monthDay: string } {
  const parts: Record<string, string> = {};
  for (const part of TAIPEI_PARTS.formatToParts(date)) parts[part.type] = part.value;
  return {
    weekday: parts['weekday'],
    hour: Number(parts['hour']),
    minute: Number(parts['minute']),
    time: `${parts['hour']}:${parts['minute']}`,
    day: `${parts['year']}-${parts['month']}-${parts['day']}`,
    monthDay: `${parts['month']}/${parts['day']}`,
  };
}

const WEEKDAYS = new Set(['Mon', 'Tue', 'Wed', 'Thu', 'Fri']);

/** Mon–Fri 09:00 ≤ t < 13:30 Taipei, half-open like the backend's is_tw_market_session. */
function inTwSession(now: Date): boolean {
  const { weekday, hour, minute } = taipeiParts(now);
  const minutes = hour * 60 + minute;
  return WEEKDAYS.has(weekday) && minutes >= 9 * 60 && minutes < 13 * 60 + 30;
}

/**
 * `行情更新於 [MM/DD ]HH:mm · 盤中|台股收盤` when `refreshed` is true, or `資料讀取於 [MM/DD ]HH:mm · 盤中|台股收盤`
 * otherwise: the time from the summary read (dated when it is not today in Taipei), the session tag from `now`;
 * null when unknown.
 */
export function quoteTimeLabel(
  finishedAtIso: string | null | undefined,
  now: Date,
  refreshed = false,
): string | null {
  if (!finishedAtIso) return null;
  const finished = new Date(finishedAtIso);
  if (Number.isNaN(finished.getTime())) return null;
  const at = taipeiParts(finished);
  const when = at.day === taipeiParts(now).day ? at.time : `${at.monthDay} ${at.time}`;
  const prefix = refreshed ? '行情更新於' : '資料讀取於';
  return `${prefix} ${when} · ${inTwSession(now) ? '盤中' : '台股收盤'}`;
}

/**
 * 持股配置 colours for the five largest holdings, resolved by CSS at render time. Chart colours only: the semantic
 * inks (`--app-dividend`, `--app-success`, `--app-warning`) mean a state and are not used to tell holdings apart.
 */
export const ALLOCATION_SERIES: readonly string[] = ['--app-primary', '--app-accent', '--app-series-5', '--app-series-6', '--app-slate'];

/** Fills that fail WCAG AA with white initials in light mode (4.09, 4.22, 3.58:1). */
const DARK_INK_TOKENS: ReadonlySet<string> = new Set(['--app-series-5', '--app-series-6', '--app-slate']);

/** Initials ink for an allocation fill. 其他 (`--app-text-muted`) keeps light ink: white is 4.8:1 there, `--app-text` only 3.7:1. */
export function abbrInk(token: string): 'light' | 'dark' {
  return DARK_INK_TOKENS.has(token) ? 'dark' : 'light';
}
const OTHER_TOKEN = '--app-text-muted';

export interface AllocationSlice {
  name: string;
  symbol: string;
  market: MarketCode | null;
  pct: number;
  token: string;
}

/** Share of market value: five largest holdings plus 其他, one decimal, summing to exactly 100.0. */
export function allocation(holdings: readonly StockHolding[]): AllocationSlice[] {
  const ranked = holdings
    .map(h => ({ name: h.name || h.symbol, symbol: h.symbol, market: h.market as MarketCode | null, value: num(h.market_value) }))
    .filter(h => h.value > 0)
    .sort((a, b) => b.value - a.value);
  const total = ranked.reduce((sum, h) => sum + h.value, 0);
  if (total <= 0) return [];

  const top = ranked.slice(0, ALLOCATION_SERIES.length).map((h, i) => ({ ...h, token: ALLOCATION_SERIES[i] }));
  const rest = ranked.slice(ALLOCATION_SERIES.length);
  if (rest.length) {
    top.push({ name: '其他', symbol: '', market: null, value: rest.reduce((sum, h) => sum + h.value, 0), token: OTHER_TOKEN });
  }

  // Largest remainder in tenths of a percent; ties go to the earlier (larger) slice.
  const raw = top.map(s => (s.value / total) * 1000);
  const tenths = raw.map(Math.floor);
  const order = raw.map((_, i) => i).sort((a, b) => raw[b] - tenths[b] - (raw[a] - tenths[a]) || a - b);
  const missing = 1000 - tenths.reduce((sum, t) => sum + t, 0);
  for (let k = 0; k < missing; k++) tenths[order[k]]++;

  return top.map((s, i) => ({ name: s.name, symbol: s.symbol, market: s.market, pct: tenths[i] / 10, token: s.token }));
}

/** Row square label: last two digits of a numeric symbol, else the first character of the name. */
export function holdingAbbr(symbol: string, name?: string | null): string {
  if (/^\d+$/.test(symbol)) return symbol.slice(-2);
  return Array.from(name || symbol)[0] ?? '';
}

export interface PendingRow {
  id: number;
  month: string;
  day: string;
  name: string;
  note: string;
  amount: number;
  currency: string;
}

/**
 * `YYYY-MM-DD` without going through `new Date(string)`, which would parse it as UTC. The API sends ISO strings; the
 * model's `Date` is never produced at runtime, so anything else counts as missing.
 */
function dayString(value: string | Date | null | undefined): string {
  return typeof value === 'string' ? value.slice(0, 10) : '';
}

function present(value: number | string | null | undefined): boolean {
  return value != null && value !== '' && Number.isFinite(Number(value));
}

/** 待收股利 list: pending rows with a payment date first (soonest first), then undated ones by ex date. */
export function pendingRows(dividends: readonly Dividend[], nameFor: (d: Dividend) => string, limit = 3): PendingRow[] {
  return dividends
    .filter(d => d.receipt_status === 'pending')
    .map(d => ({ d, paid: dayString(d.payment_date), ex: dayString(d.ex_dividend_date) }))
    .sort((a, b) => {
      if (!!a.paid !== !!b.paid) return a.paid ? -1 : 1;
      return (a.paid || a.ex).localeCompare(b.paid || b.ex) || a.d.id - b.d.id;
    })
    .slice(0, limit)
    .map(({ d, paid, ex }) => {
      const [, month, day] = (paid || ex).split('-');
      const parts: string[] = [];
      if (present(d.cash_dividend_per_share)) {
        const perShare = Number(d.cash_dividend_per_share).toLocaleString('zh-TW', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
        parts.push(`每股 ${perShare}`);
      }
      if (present(d.quantity_at_record_date)) {
        parts.push(`${Number(d.quantity_at_record_date).toLocaleString('zh-TW', { maximumFractionDigits: 8 })} 股`);
      }
      if (!paid) parts.push('除息');
      return { id: d.id, month: `${Number(month)}月`, day: day ?? '', name: nameFor(d), note: parts.join(' · '), amount: num(d.amount), currency: d.currency || 'TWD' };
    });
}

/** Every dividend: pages at offset 0, pageSize, … until `Paged.total` is covered (at most 50 pages). */
export function allDividendPages(
  fetch: (offset: number) => Observable<Paged<Dividend>>,
  pageSize = 100,
): Observable<Dividend[]> {
  return allPages(fetch, pageSize).pipe(map(result => result.items));
}

/** D8: a snapshot row with no stock data at all (all five stock columns 0, no XIRR). */
export function isCashOnlyPoint(point: NetworthPoint): boolean {
  return (
    num(point.total_market_value) === 0 &&
    num(point.total_cost) === 0 &&
    num(point.total_unrealized_pnl) === 0 &&
    num(point.total_dividends) === 0 &&
    num(point.total_realized_pnl) === 0 &&
    point.portfolio_xirr === null
  );
}

function flowOf(point: NetworthPoint): number | null {
  const raw = point.net_flow_twd as unknown;
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw : null;
  if (typeof raw !== 'string' || raw.trim() === '') return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

const XIRR_WINDOW_KEYS: Record<string, XirrWindowKey> = { '1M': '1m', '3M': '3m', YTD: 'ytd', '1Y': '1y' };

/**
 * The summary's listing for the selected range when its window XIRR is withheld for incomplete data, else null.
 * 5Y shows the lifetime figure and is never listed; a summary without the field (older API) lists nothing.
 */
export function incompleteXirrWindow(
  summary: Pick<PortfolioSummary, 'portfolio_xirr_incomplete'> | null | undefined,
  range: string,
): IncompleteXirrWindow | null {
  const key = XIRR_WINDOW_KEYS[range];
  return (key && summary?.portfolio_xirr_incomplete?.[key]) || null;
}

/**
 * The remark shown beside the lifetime XIRR: the summary's `portfolio_xirr_note`, trimmed, when the selected range
 * shows the lifetime figure (5Y) and there is a figure to remark on. Null on every other range, without a figure,
 * and for a missing, empty or blank note (an API that predates the field sends none).
 */
export function lifetimeXirrNote(
  summary: Pick<PortfolioSummary, 'portfolio_xirr' | 'portfolio_xirr_note'> | null | undefined,
  range: string,
): string | null {
  if (range !== '5Y' || summary?.portfolio_xirr == null) return null;
  const note = typeof summary.portfolio_xirr_note === 'string' ? summary.portfolio_xirr_note.trim() : '';
  return note || null;
}

/** Up to five of the symbols that had no price, then how many there are. */
function namedSymbols(window: IncompleteXirrWindow): string {
  const symbols = window.unpriced.map(holding => holding.symbol);
  return symbols.slice(0, 5).join('、') + (symbols.length > 5 ? ` 等 ${symbols.length} 檔` : '');
}

/** Why a window XIRR is withheld: the opening day and the symbols that had no price on it. */
export function incompleteXirrNote(window: IncompleteXirrWindow): string {
  return `期初日（${window.opening_date}）有持股查不到收盤價或匯率，這段期間的報酬率不顯示：${namedSymbols(window)}。`;
}

/** Why 區間損益 of a range is withheld for the opening day of its window: the same facts as `incompleteXirrNote`. */
export function incompletePeriodPnlNote(window: IncompleteXirrWindow): string {
  return `期初日（${window.opening_date}）有持股查不到收盤價或匯率，區間損益不顯示：${namedSymbols(window)}。`;
}

/**
 * 區間損益 (deposits taken out) between the first and last RAW history point with stock data (all points when none
 * has any). null = no badge; amount null = 「—」 with the 期貨資料接不上 text, or with the 資料不完整 text when
 * `incomplete`: the first or the last point's day had a held symbol with no price, so its row is too low and the
 * difference would be wrong (a low end row is as wrong as a low start row).
 *
 * The incomplete check comes before everything that could hide it: a flagged point is never skipped as a cash-only
 * row (its day had a holding, whatever the row holds), and a flagged end says so even when the flow fields are
 * missing, where an unflagged range shows no badge.
 *
 * `openingIncomplete`: the summary lists the window of the range as opening on a day with an unpriced holding. The
 * points of 3M / YTD / 1Y are one row a week, so the first of them can be days after that opening day and unflagged
 * while the window XIRR is withheld; the amount is withheld on the same condition.
 */
export function periodPnl(
  points: readonly NetworthPoint[],
  openingIncomplete = false,
): { amount: number | null; incomplete?: true } | null {
  if (points.length < 2) return null;
  const withStock = points.filter(point => point.valuation_incomplete === true || !isCashOnlyPoint(point));
  const ends = withStock.length ? withStock : points;
  const first = ends[0];
  const last = ends[ends.length - 1];
  if (first === last) return null;
  if (openingIncomplete || first.valuation_incomplete === true || last.valuation_incomplete === true) {
    return { amount: null, incomplete: true };
  }
  const firstFlow = flowOf(first);
  const lastFlow = flowOf(last);
  if (firstFlow === null || lastFlow === null) return null;
  if (first.net_flow_known === false || last.net_flow_known === false) return { amount: null };
  const amount = assetsTotal(last) - assetsTotal(first) - (lastFlow - firstFlow);
  return Number.isFinite(amount) ? { amount } : null;
}

/** D8: cash-only runs after a holdings point take that point's five stock columns; 帳戶總值 = carried market + own cash + own futures equity. */
export function carryHoldings(points: readonly NetworthPoint[]): NetworthPoint[] {
  let last: NetworthPoint | null = null;
  return points.map(point => {
    if (!isCashOnlyPoint(point)) {
      last = point;
      return point;
    }
    if (!last) return point;
    const carried: NetworthPoint = last;
    return {
      ...point,
      total_market_value: carried.total_market_value,
      total_cost: carried.total_cost,
      total_unrealized_pnl: carried.total_unrealized_pnl,
      total_dividends: carried.total_dividends,
      total_realized_pnl: carried.total_realized_pnl,
      total_assets_twd: String(num(carried.total_market_value) + num(point.total_cash_twd) + num(point.futures_equity_twd)),
    };
  });
}

/** y-axis tick label in millions; decimals follow the tick step so narrow ranges stop repeating "3.4M". */
export function millionsTick(value: number, ticks: readonly { value: number }[]): string {
  const step = ticks.length > 1 ? Math.abs(ticks[1].value - ticks[0].value) : 100_000;
  const decimals = Math.min(3, Math.max(1, Math.ceil(-Math.log10(step / 1_000_000) - 1e-9)));
  return `${(value / 1_000_000).toFixed(decimals)}M`;
}
