import { Dividend, DividendMatchLine, DividendMatchState } from '../../../models/portfolio.model';
import { formatMoney } from '../../ui/format';
import { formatFxRate, formatNativeAmount, groupedInteger, isTwdCurrency, twdAmount } from '../money';

export type DividendStatus = 'pending' | 'confirmed' | 'legacy' | 'unresolved';

/** Card figures in TWD (CONTEXT.md): 已確認收款, 有效待收, 舊資料帳面 and 已記錄股利 = confirmed + legacy. */
export interface DividendTotals {
  confirmed: number;
  confirmedCount: number;
  pending: number;
  pendingCount: number;
  legacy: number;
  legacyCount: number;
  recorded: number;
}

/**
 * The TWD value of a dividend amount. A `GBp` row (exact token) stores its amount in pence while its
 * `fx_rate_to_twd` is per pound (the GBP rate on the ex-date), so the amount is divided by 100 before
 * `twdAmount`: pence stored, pounds valued, the same as the API's `_dividend_amount_twd`. `GBP` and every
 * other currency are not divided. Transactions are different: a `GBp` trade stores a per-penny fx, so the
 * shared `twdAmount` itself never divides.
 */
export function dividendTwdAmount(
  value: number | string | null | undefined,
  fx: number | string | null | undefined,
  currency: string | null | undefined,
): number | null {
  if (currency !== 'GBp' || value == null || value === '') return twdAmount(value, fx, currency);
  return twdAmount(Number(value) / 100, fx, currency);
}

/** `legacy_unknown` and a missing status are both 舊資料. */
export function dividendStatus(d: Dividend): DividendStatus {
  const status = d.receipt_status;
  return status === 'pending' || status === 'confirmed' || status === 'unresolved' ? status : 'legacy';
}

/**
 * TWD sums per status over every given row. A foreign row without a finite positive fx is left out of every bucket
 * and counted once in `foreignWithoutFx`; a TWD row whose amount does not parse is skipped silently; `unresolved`
 * rows count nowhere.
 * 已記錄股利 (`recorded`) is confirmed + legacy and never includes pending.
 */
export function dividendTotals(rows: readonly Dividend[]): DividendTotals & { foreignWithoutFx: number } {
  const totals = { confirmed: 0, confirmedCount: 0, pending: 0, pendingCount: 0, legacy: 0, legacyCount: 0, recorded: 0, foreignWithoutFx: 0 };
  for (const d of rows) {
    const status = dividendStatus(d);
    if (status === 'unresolved') continue;
    const twd = dividendTwdAmount(d.amount, d.fx_rate_to_twd, d.currency);
    if (twd == null) {
      if (!isTwdCurrency(d.currency)) totals.foreignWithoutFx++;
      continue;
    }
    totals[status] += twd;
    totals[`${status}Count`]++;
  }
  totals.recorded = totals.confirmed + totals.legacy;
  return totals;
}

const STATUS_TAGS: Record<DividendStatus, string> = {
  pending: '待收',
  confirmed: '已收款',
  legacy: '舊資料 · 未核實',
  unresolved: '待人工釐清',
};

export function statusTag(s: DividendStatus): string {
  return STATUS_TAGS[s];
}

const MATCH_STATE_TAGS: Record<DividendMatchState, string> = {
  matched: '已對上',
  estimated: '估算中',
  overdue: '逾期',
  received_no_estimate: '有入帳無估算',
  ambiguous: '待確認',
  no_symbol: '無代號',
  tax_without_dividend: '只有扣稅',
};

export function matchStateTag(state: DividendMatchState): string {
  return MATCH_STATE_TAGS[state] ?? state;
}

const MATCH_REASON_LABELS: Record<string, string> = {
  several_candidates: '有多筆符合條件的入帳',
  amount_mismatch: '入帳金額與估算差距過大',
  currency_mismatch: '入帳幣別與估算不同',
  payment_may_be_among_later_rows: '入帳可能落在較晚除息日',
  holder_unknown: '除息日前查無持股券商',
  no_dividend_row: '同日查無對應股利入帳',
  several_dividend_rows: '同日有多筆股利，無法指定歸屬',
};

/** Plain Chinese reason for ambiguous and tax_without_dividend lines; null for other states or empty reasons. */
export function matchReasonLabel(state: DividendMatchState, reason: string | null | undefined): string | null {
  if (state !== 'ambiguous' && state !== 'tax_without_dividend') return null;
  const key = reason?.trim();
  if (!key) return null;
  return MATCH_REASON_LABELS[key] ?? key;
}

/** Whether a dividend row carries API match lines (and therefore drops the legacy 「舊資料 · 未核實」 label). */
export function hasMatchLines(d: Dividend): boolean {
  return Array.isArray(d.match_lines) && d.match_lines.length > 0;
}

/**
 * Broker-side gross/tax/net on a matched GBp estimate are in pounds (GBP), while the estimate itself is in pence (GBp).
 * Every other currency uses the line's currency directly.
 */
export function matchLineBrokerCurrency(line: DividendMatchLine): string {
  return line.state === 'matched' && line.currency === 'GBp' ? 'GBP' : line.currency;
}

export interface MatchLineDisplay {
  main: string;
  taxText: string | null;
  grossText: string | null;
  noteText: string | null;
}

function finiteNumber(value: number | string | null | undefined): number | null {
  if (value == null || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

/**
 * Pure display mapping for a dividend match line:
 * - matched: broker net as main amount, withheld tax in words and figures, and broker gross.
 * - estimated / overdue: share estimate before tax, explicitly labelled 「稅前估算」 (no tax rate assumed).
 * - ambiguous (share): share estimate before tax, labelled uncounted when `counted` is false.
 */
export function matchLineDisplay(line: DividendMatchLine): MatchLineDisplay {
  if (line.state === 'matched') {
    const currency = matchLineBrokerCurrency(line);
    const taxNum = finiteNumber(line.tax);
    const grossNum = finiteNumber(line.gross);
    return {
      main: formatMoney(line.net, { currency, sign: 'change' }),
      taxText: taxNum === null ? null : `扣稅 ${formatMoney(Math.abs(taxNum), { currency })}`,
      grossText: grossNum === null ? null : `稅前 ${formatMoney(grossNum, { currency })}`,
      noteText: null,
    };
  }
  if (line.state === 'estimated' || line.state === 'overdue') {
    return {
      main: formatMoney(line.estimate ?? line.amount, { currency: line.currency, sign: 'change' }),
      taxText: null,
      grossText: null,
      noteText: '稅前估算',
    };
  }
  if (line.state === 'ambiguous' && line.estimate != null) {
    return {
      main: formatMoney(line.estimate, { currency: line.currency }),
      taxText: null,
      grossText: null,
      noteText: line.counted ? '稅前估算' : '稅前估算 · 未計入',
    };
  }
  const taxNum = finiteNumber(line.tax);
  const grossNum = finiteNumber(line.gross);
  return {
    main: formatMoney(line.net ?? line.amount, { currency: line.currency, sign: 'change' }),
    taxText: taxNum === null ? null : `扣稅 ${formatMoney(Math.abs(taxNum), { currency: line.currency })}`,
    grossText: grossNum === null ? null : `稅前 ${formatMoney(grossNum, { currency: line.currency })}`,
    noteText: null,
  };
}

/** 'MM/DD' when the date's year matches `exDate`, else 'YYYY/MM/DD'. */
export function shortMatchDate(date: string, exDate: string | Date): string {
  return shortDate(date, exDate);
}

function exYear(date: string | Date): string {
  return typeof date === 'string' ? date.slice(0, 4) : String(date.getFullYear());
}

/** 'MM/DD' when the date's year is the ex-date's year, else 'YYYY/MM/DD'; read from the string parts (no Date parsing). */
function shortDate(date: string, exDate: string | Date): string {
  const [year, month, day] = date.slice(0, 10).split('-');
  return year === exYear(exDate) ? `${month}/${day}` : `${year}/${month}/${day}`;
}

/**
 * 發放 / 收款 column: a confirmed row with a receipt date → '收款 MM/DD' over the receiving account's name;
 * any other row with a payment date → '預定 MM/DD' over its `payment_date_source`; otherwise '—'.
 */
export function payLine(d: Dividend, accountName: (id: number) => string | null): { main: string; sub: string | null } {
  if (dividendStatus(d) === 'confirmed') {
    if (!d.receipt_date) return { main: '—', sub: null };
    const account = d.receipt_account_id != null ? accountName(d.receipt_account_id) : null;
    return { main: `收款 ${shortDate(d.receipt_date, d.ex_dividend_date)}`, sub: account ?? null };
  }
  if (!d.payment_date) return { main: '—', sub: null };
  return { main: `預定 ${shortDate(d.payment_date, d.ex_dividend_date)}`, sub: d.payment_date_source || null };
}

/**
 * 淨額 column: TWD rows → '+{TWD}'; foreign rows with fx → '+{TWD}' over '{native} · 匯率 {fx}';
 * foreign rows without fx → '+{native}' over '—' (`twd` null).
 */
export function netAmountLines(d: Dividend): { main: string; sub: string | null; twd: number | null } {
  const twd = dividendTwdAmount(d.amount, d.fx_rate_to_twd, d.currency);
  if (isTwdCurrency(d.currency)) return { main: twd == null ? '—' : `+${groupedInteger(twd)}`, sub: null, twd };
  const native = formatNativeAmount(d.amount, d.currency);
  if (twd == null) return { main: `+${native}`, sub: '—', twd: null };
  // The stored per-pound fx for a GBp row (40.50), never divided.
  const rate = twdAmount(1, d.fx_rate_to_twd, d.currency)!;
  return { main: `+${groupedInteger(twd)}`, sub: `${native} · 匯率 ${formatFxRate(rate)}`, twd };
}
