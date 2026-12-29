import { Broker, Dividend, DividendMatchLine, DividendMatchState, brokerLabel } from '../../../models/portfolio.model';
import { displayedSign, formatMoney } from '../../ui/format';
import { TagVariant } from '../../ui/tag/tag';
import { formatNativeAmount, groupedInteger, isTwdCurrency } from '../money';
import { StockSquare, stockSquare } from '../square';
import {
  DividendStatus,
  dividendStatus,
  formatMatchAmount,
  hasMatchLines,
  matchLineBrokerCurrency,
  matchLineDisplay,
  matchNativeRateCaption,
  matchReasonLabel,
  matchStateTag,
  netAmountLines,
  payLine,
  shortMatchDate,
  statusTag,
} from './dividend-math';

/** The page's status SegToggle: 全部 / 待收 / 已收款 / 舊資料. */
export type DividendStatusFilter = 'all' | 'pending' | 'confirmed' | 'legacy';

/** One broker share line under a foreign dividend row. */
export interface DividendMatchLineView {
  state: DividendMatchState;
  broker: string;
  paidLabel: string | null;
  amount: string;
  amountClass: 'primary' | 'dividend' | 'muted';
  nativeText: string | null;
  taxText: string | null;
  grossText: string | null;
  noteText: string | null;
  detailParts: string[];
  /** Single caption joining native/rate, tax, gross and note with ` · `, or null when empty. */
  detailCaption: string | null;
  /** Phone caption joining `detailParts` and `reasonText` with ` · `, so long reasons wrap cleanly. */
  phoneCaption: string | null;
  tag: { text: string; variant: TagVariant };
  reasonText: string | null;
  counted: boolean;
}

/** One `.div-row` of the dividends list (Decision 8). */
export interface DividendRowView {
  id: number;
  status: DividendStatus | null;
  square: StockSquare;
  /** `{name} {symbol}`, or the symbol alone without a name. */
  primary: string;
  /** 除息日 `YYYY/MM/DD`. */
  exDate: string;
  /** Phone line under the amount: `除息 {exDate} · {pay.main}`, without the pay part when it is `—`. */
  dateLine: string;
  /** 發放 / 收款 column. */
  pay: { main: string; sub: string | null };
  /** 每股 × 股數 column: `0.48 × 20,000`, `0.0001`, or `現金股利`. */
  perShare: string;
  /** `匯費 x · 補充保費 y` (parts above zero), else null. */
  deductions: string | null;
  net: { main: string; sub: string | null };
  /** Pending rows in `--app-primary`, confirmed / legacy / unresolved in `--app-dividend`. */
  netClass: 'primary' | 'dividend';
  /** Receipt status tag for TW rows and rows without match lines; null when `matchLines` is non-empty. */
  tag: { text: string; variant: TagVariant } | null;
  /** Per-broker match lines from the API; empty for Taiwan rows and legacy rows without match lines. */
  matchLines: DividendMatchLineView[];
  reviewReason: string | null;
  sourceCorrected: boolean;
}

const TAG_VARIANTS: Record<DividendStatus, TagVariant> = {
  pending: 'primary',
  confirmed: 'dividend',
  legacy: 'neutral',
  unresolved: 'warning',
};

const MATCH_TAG_VARIANTS: Record<DividendMatchState, TagVariant> = {
  matched: 'success',
  estimated: 'primary',
  overdue: 'danger',
  received_no_estimate: 'accent',
  ambiguous: 'warning',
  no_symbol: 'warning',
  tax_without_dividend: 'warning',
};

export function statusTagVariant(s: DividendStatus): TagVariant {
  return TAG_VARIANTS[s];
}

export function matchStateTagVariant(state: DividendMatchState): TagVariant {
  return MATCH_TAG_VARIANTS[state] ?? 'neutral';
}

export function formatBrokerName(broker: Broker | string | null | undefined): string {
  if (!broker) return '未指定券商';
  return brokerLabel(broker as Broker) || broker;
}

export function dividendMatchLineView(line: DividendMatchLine, exDate: string | Date): DividendMatchLineView {
  const display = matchLineDisplay(line);
  const detailParts = [display.nativeText, display.taxText, display.grossText, display.noteText].filter((p): p is string => !!p);
  const reasonText = matchReasonLabel(line.state, line.reason);
  const detailCaption = detailParts.length ? detailParts.join(' · ') : null;
  const phoneParts = [...detailParts, reasonText].filter((p): p is string => !!p);
  const amountClass: DividendMatchLineView['amountClass'] =
    !line.counted ? 'muted' : line.state === 'matched' ? 'dividend' : 'primary';
  return {
    state: line.state,
    broker: formatBrokerName(line.broker),
    paidLabel: line.state === 'matched' && line.paid_date ? `入帳 ${shortMatchDate(line.paid_date, exDate)}` : null,
    amount: display.main,
    amountClass,
    nativeText: display.nativeText,
    taxText: display.taxText,
    grossText: display.grossText,
    noteText: display.noteText,
    detailParts,
    detailCaption,
    phoneCaption: phoneParts.length ? phoneParts.join(' · ') : null,
    tag: { text: matchStateTag(line.state), variant: matchStateTagVariant(line.state) },
    reasonText,
    counted: line.counted,
  };
}

/** 全部 lists every row; the other options their own status (unresolved rows and rows with match lines only under 全部). */
export function matchesStatus(d: Dividend, filter: DividendStatusFilter): boolean {
  return filter === 'all' || dividendStatus(d) === filter;
}

/** 'YYYY/MM/DD': a string's own date part (no Date parsing), a Date's local calendar day. */
export function exDateLabel(date: string | Date): string {
  if (typeof date === 'string') return date.slice(0, 10).replaceAll('-', '/');
  return `${date.getFullYear()}/${String(date.getMonth() + 1).padStart(2, '0')}/${String(date.getDate()).padStart(2, '0')}`;
}

/** `0.48 × 20,000` (per share 2–4 fraction digits, quantity grouped; a foreign row suffixes its currency); `現金股利` without a per-share figure. */
export function perShareLine(d: Dividend): string {
  if (d.cash_dividend_per_share == null) return '現金股利';
  const perShare = Number(d.cash_dividend_per_share || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
  const qty = Number(d.quantity_at_record_date || 0);
  const price = isTwdCurrency(d.currency) ? perShare : `${perShare} ${d.currency}`;
  return qty > 0 ? `${price} × ${qty.toLocaleString('en-US')}` : price;
}

/** `匯費 {fee} · 補充保費 {tax}` with only the parts above zero, in the row's currency; null when neither is. */
export function deductionLine(d: Dividend): string | null {
  const amount = (value: number) => (isTwdCurrency(d.currency) ? groupedInteger(value) : formatNativeAmount(value, d.currency));
  const fee = Number(d.fee || 0);
  const tax = Number(d.tax || 0);
  const parts: string[] = [];
  if (fee > 0) parts.push(`匯費 ${amount(fee)}`);
  if (tax > 0) parts.push(`補充保費 ${amount(tax)}`);
  return parts.length ? parts.join(' · ') : null;
}

/** One row in the 「券商入帳、未對上估算」 (`broker_only_lines`) block. */
export interface BrokerOnlyLineView {
  day: string;
  symbol: string;
  broker: string;
  gross: string;
  tax: string;
  net: string;
  netSub: string | null;
  tag: { text: string; variant: TagVariant };
  reasonText: string | null;
  counted: boolean;
  countedText: '計入合計' | '未計入';
}

function hasFiniteNumber(value: number | string | null | undefined): boolean {
  return value != null && value !== '' && Number.isFinite(Number(value));
}

export function brokerOnlyLineView(line: DividendMatchLine): BrokerOnlyLineView {
  const currency = matchLineBrokerCurrency(line);
  const taxNum = hasFiniteNumber(line.tax) ? Math.abs(Number(line.tax)) : null;
  const formattedTax = taxNum === null ? null : formatMoney(taxNum, { currency });
  const hasTax = taxNum !== null && formattedTax !== null && displayedSign(taxNum, formattedTax) !== 0;

  let net: string;
  let netSub: string | null = null;
  if (line.state === 'tax_without_dividend') {
    if (!line.counted) {
      net = '—';
    } else if (hasFiniteNumber(line.amount_twd)) {
      net = formatMatchAmount(line.amount_twd, 'TWD', true);
      netSub = matchNativeRateCaption(line.amount, currency, line.fx_rate_to_twd);
    } else {
      net = formatMatchAmount(line.amount, currency, true);
    }
  } else if (hasFiniteNumber(line.amount_twd)) {
    net = formatMatchAmount(line.amount_twd, 'TWD', line.counted);
    netSub = matchNativeRateCaption(line.net ?? line.amount, currency, line.fx_rate_to_twd);
  } else {
    net = formatMatchAmount(line.net, currency, line.counted);
  }

  return {
    day: exDateLabel(line.day),
    symbol: line.symbol?.trim() ? line.symbol.trim() : '無代號',
    broker: formatBrokerName(line.broker),
    gross: formatMoney(line.gross, { currency }),
    tax: hasTax ? formattedTax! : '—',
    net,
    netSub,
    tag: { text: matchStateTag(line.state), variant: matchStateTagVariant(line.state) },
    reasonText: matchReasonLabel(line.state, line.reason),
    counted: line.counted,
    countedText: line.counted ? '計入合計' : '未計入',
  };
}

/** One list row; `name` is the page's display name for the symbol, `accountName` resolves the receiving account. */
export function dividendRow(d: Dividend, name: string | null, accountName: (id: number) => string | null): DividendRowView {
  const withMatches = hasMatchLines(d);
  const status = dividendStatus(d);
  const net = withMatches ? { main: '', sub: null } : netAmountLines(d);
  const exDate = exDateLabel(d.ex_dividend_date);
  const pay = payLine(d, accountName);
  const matchLines = withMatches
    ? d.match_lines!.map(line => dividendMatchLineView(line, d.ex_dividend_date))
    : [];
  return {
    id: d.id,
    status,
    square: stockSquare(d.symbol, name),
    primary: name ? `${name} ${d.symbol}` : d.symbol,
    exDate,
    dateLine: pay.main === '—' ? `除息 ${exDate}` : `除息 ${exDate} · ${pay.main}`,
    pay,
    perShare: perShareLine(d),
    deductions: deductionLine(d),
    net: { main: net.main, sub: net.sub },
    netClass: status === 'pending' ? 'primary' : 'dividend',
    tag: status !== null ? { text: statusTag(status), variant: statusTagVariant(status) } : null,
    matchLines,
    reviewReason: d.review_reason || null,
    sourceCorrected: !!d.source_correction,
  };
}
