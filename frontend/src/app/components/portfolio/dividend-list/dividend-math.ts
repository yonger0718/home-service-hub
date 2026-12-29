import { Dividend, DividendMatchLine, DividendMatchState } from '../../../models/portfolio.model';
import { displayedSign, formatMoney, formatNumber } from '../../ui/format';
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

/**
 * `legacy_unknown` and a missing status are both 舊資料 — except rows carrying `match_lines`, which are no longer
 * legacy and belong to none of the three client-side status cards (their money is in the API 已記錄股利 total).
 */
export function dividendStatus(d: Dividend): DividendStatus | null {
  if (hasMatchLines(d)) return null;
  const status = d.receipt_status;
  return status === 'pending' || status === 'confirmed' || status === 'unresolved' ? status : 'legacy';
}

/**
 * TWD sums per status over every given row without match lines. A foreign row without a finite positive fx is left out
 * of every bucket and counted once in `foreignWithoutFx`; a TWD row whose amount does not parse is skipped silently;
 * `unresolved` rows and rows with `match_lines` count nowhere here.
 * 已記錄股利 (`recorded`) is confirmed + legacy and never includes pending.
 */
export function dividendTotals(rows: readonly Dividend[]): DividendTotals & { foreignWithoutFx: number } {
  const totals = { confirmed: 0, confirmedCount: 0, pending: 0, pendingCount: 0, legacy: 0, legacyCount: 0, recorded: 0, foreignWithoutFx: 0 };
  for (const d of rows) {
    const status = dividendStatus(d);
    if (status === null || status === 'unresolved') continue;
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
 * Currency token for broker-side figures (`gross`, `tax`, `net`): prefers `broker_currency` from the API when present;
 * falls back to the `GBp` → `GBP` rule for matched pence estimates on older APIs.
 */
export function matchLineBrokerCurrency(line: DividendMatchLine): string {
  const brokerCurrency = line.broker_currency?.trim();
  if (brokerCurrency) return brokerCurrency;
  return line.state === 'matched' && line.currency === 'GBp' ? 'GBP' : line.currency;
}

export interface MatchLineDisplay {
  main: string;
  nativeText: string | null;
  taxText: string | null;
  grossText: string | null;
  noteText: string | null;
  /** Individual unbreakable caption pieces in display order (e.g. `['70.00 USD', '匯率 32.00', '扣稅 30.00', '稅前 100.00 USD']`). */
  detailParts: string[];
}

function finiteNumber(value: number | string | null | undefined): number | null {
  if (value == null || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

/** Counted amounts carry `+` (or `−` when negative) like Taiwan rows; uncounted amounts carry no `+` sign. */
export function formatMatchAmount(value: number | string | null | undefined, currency: string, counted: boolean): string {
  if (isTwdCurrency(currency)) {
    return formatMoney(value, counted ? { currency: 'TWD', symbol: false, sign: 'change' } : { currency: 'TWD', symbol: false });
  }
  return formatMoney(value, counted ? { currency, sign: 'change' } : { currency });
}

/** Native figure and optional FX rate as separate unbreakable caption pieces (e.g. `['70.00 USD', '匯率 32.00']`). */
export function matchNativeRateParts(
  nativeValue: number | string | null | undefined,
  currency: string,
  fxRate: number | string | null | undefined,
): string[] {
  if (isTwdCurrency(currency)) return [];
  const nativeNum = finiteNumber(nativeValue);
  if (nativeNum === null) return [];
  const parts = [formatMoney(nativeNum, { currency })];
  const fx = finiteNumber(fxRate);
  if (fx !== null && fx > 0) parts.push(`匯率 ${formatFxRate(fx)}`);
  return parts;
}

/** Native figure with FX rate (e.g. `70.00 USD · 匯率 32.00`), or native alone without a rate. Never multiplies. */
export function matchNativeRateCaption(
  nativeValue: number | string | null | undefined,
  currency: string,
  fxRate: number | string | null | undefined,
): string | null {
  const parts = matchNativeRateParts(nativeValue, currency, fxRate);
  return parts.length ? parts.join(' · ') : null;
}

function matchTaxAndGross(
  taxValue: number | string | null | undefined,
  grossValue: number | string | null | undefined,
  netValue: number | string | null | undefined,
  currency: string,
): { taxText: string | null; grossText: string | null } {
  const taxNum = finiteNumber(taxValue);
  const grossNum = finiteNumber(grossValue);
  const netNum = finiteNumber(netValue);
  const formattedTaxWithCurrency = taxNum === null ? null : formatMoney(Math.abs(taxNum), { currency });
  const hasTax = taxNum !== null && formattedTaxWithCurrency !== null && displayedSign(taxNum, formattedTaxWithCurrency) !== 0;
  const formattedGross = grossNum === null ? null : formatMoney(grossNum, { currency });
  const formattedNet = netNum === null ? null : formatMoney(netNum, { currency });
  const grossEqualsNet = formattedGross !== null && formattedNet !== null && formattedGross === formattedNet;
  const grossText = formattedGross === null || (!hasTax && grossEqualsNet) ? null : `稅前 ${formattedGross}`;
  let taxText: string | null = null;
  if (hasTax) {
    if (grossText !== null) {
      const digits = isTwdCurrency(currency) || currency.toUpperCase() === 'JPY' ? 0 : 2;
      taxText = `扣稅 ${formatNumber(Math.abs(taxNum), { digits })}`;
    } else {
      taxText = `扣稅 ${formattedTaxWithCurrency}`;
    }
  }
  return { taxText, grossText };
}

function buildMatchLineDisplay(
  main: string,
  nativeParts: string[],
  taxText: string | null,
  grossText: string | null,
  noteParts: string[],
): MatchLineDisplay {
  const detailParts = [...nativeParts, ...(taxText ? [taxText] : []), ...(grossText ? [grossText] : []), ...noteParts];
  return {
    main,
    nativeText: nativeParts.length ? nativeParts.join(' · ') : null,
    taxText,
    grossText,
    noteText: noteParts.length ? noteParts.join(' · ') : null,
    detailParts,
  };
}

/**
 * Pure display mapping for a dividend match line:
 * - When `amount_twd` is present: TWD main figure from `amount_twd` (same sign rule as Taiwan rows, never multiplied
 *   in the browser) and native figure + rate on the caption line (`70.00 USD · 匯率 32.00`).
 * - When `amount_twd` is null or absent: native amount stays the main figure with `未計入` when uncounted.
 * - Zero tax prints nothing for tax (and omits gross when gross equals net).
 * - estimated / overdue / ambiguous (share): labelled `稅前估算`.
 */
export function matchLineDisplay(line: DividendMatchLine): MatchLineDisplay {
  const currency = matchLineBrokerCurrency(line);
  const twdNum = finiteNumber(line.amount_twd);
  const uncountedParts = line.counted ? [] : ['未計入'];
  const preTaxNoteParts = line.counted ? ['稅前估算'] : ['稅前估算', '未計入'];

  if (line.state === 'matched') {
    const { taxText, grossText } = matchTaxAndGross(line.tax, line.gross, line.net, currency);
    if (twdNum !== null) {
      return buildMatchLineDisplay(
        formatMatchAmount(twdNum, 'TWD', line.counted),
        matchNativeRateParts(line.net, currency, line.fx_rate_to_twd),
        taxText,
        grossText,
        uncountedParts,
      );
    }
    return buildMatchLineDisplay(formatMatchAmount(line.net, currency, line.counted), [], taxText, grossText, uncountedParts);
  }
  if (line.state === 'estimated' || line.state === 'overdue') {
    const nativeAmount = line.estimate ?? line.amount;
    if (twdNum !== null) {
      return buildMatchLineDisplay(
        formatMatchAmount(twdNum, 'TWD', line.counted),
        matchNativeRateParts(nativeAmount, currency, line.fx_rate_to_twd),
        null,
        null,
        preTaxNoteParts,
      );
    }
    return buildMatchLineDisplay(formatMatchAmount(nativeAmount, currency, line.counted), [], null, null, preTaxNoteParts);
  }
  if (line.state === 'ambiguous' && line.estimate != null) {
    if (twdNum !== null) {
      return buildMatchLineDisplay(
        formatMatchAmount(twdNum, 'TWD', line.counted),
        matchNativeRateParts(line.estimate, currency, line.fx_rate_to_twd),
        null,
        null,
        preTaxNoteParts,
      );
    }
    return buildMatchLineDisplay(formatMatchAmount(line.estimate, currency, line.counted), [], null, null, preTaxNoteParts);
  }
  const nativeAmount = line.net ?? line.amount;
  const { taxText, grossText } = matchTaxAndGross(line.tax, line.gross, nativeAmount, currency);
  if (twdNum !== null) {
    return buildMatchLineDisplay(
      formatMatchAmount(twdNum, 'TWD', line.counted),
      matchNativeRateParts(nativeAmount, currency, line.fx_rate_to_twd),
      taxText,
      grossText,
      uncountedParts,
    );
  }
  return buildMatchLineDisplay(formatMatchAmount(nativeAmount, currency, line.counted), [], taxText, grossText, uncountedParts);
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
  if (d.receipt_status === 'confirmed') {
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
