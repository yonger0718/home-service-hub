import { ENTRY_KIND_LABELS, LedgerEntry } from '../../models/accounting.model';

/** Currencies shown as whole units, the way cash amounts are written day to day. */
const WHOLE_UNIT_CURRENCIES = new Set(['TWD', 'JPY']);

const WHOLE_FORMAT = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });

/** Money text of every other currency: always two decimals (`US$120.50`, `US$0.30`). */
const DECIMAL_FORMAT = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

/** Bare numbers (`formatNumber`: input values, figures without a currency mark): up to two decimals, no padding. */
const PLAIN_DECIMAL_FORMAT = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
});

const DECIMAL_ONE = new Intl.NumberFormat('en-US', { maximumFractionDigits: 1 });

const CURRENCY_SYMBOLS: Record<string, string> = {
  TWD: '$',
  JPY: '¥',
  USD: 'US$',
  EUR: '€',
  GBP: '£',
  CNY: 'CN¥',
  HKD: 'HK$',
  KRW: '₩',
};

const MINUS = '−';

function toNumber(value: string | number | null | undefined): number {
  const amount = Number(value ?? 0);
  return Number.isFinite(amount) ? amount : 0;
}

/** The number part of a money text: whole units for TWD and JPY, exactly two decimals for every other currency. */
function numberFormat(currency: string): Intl.NumberFormat {
  return WHOLE_UNIT_CURRENCIES.has(currency) ? WHOLE_FORMAT : DECIMAL_FORMAT;
}

/** A formatted number that shows no non-zero digit (`0`, `0.00`): zero after display rounding. */
function isZeroText(body: string): boolean {
  return !/[1-9]/.test(body);
}

/** Decimals shown and typed for a currency: 0 for TWD and JPY, 2 otherwise (display rounding only). */
export function currencyDecimals(currency: string): number {
  return WHOLE_UNIT_CURRENCIES.has(currency) ? 0 : 2;
}

/** `$` for TWD (the main currency), `¥` for JPY, `US$` …; unknown codes such as USDT as `USDT `. */
export function currencySymbol(currency: string): string {
  return CURRENCY_SYMBOLS[currency] ?? `${currency} `;
}

/**
 * Format a ledger amount in its own currency: code prefix and grouping separators.
 * TWD and JPY are rounded to whole units (half away from zero); every other currency shows exactly 2 decimals.
 * Display only — stored amounts keep 4 decimals.
 * Uses the code as text (not Intl currency style) because MOZE codes such as USDT are not ISO-4217.
 * A value that rounds to zero carries no sign (`USD 0.00`, never `USD -0.00`).
 */
export function formatAmount(value: string | number | null | undefined, currency: string): string {
  const body = numberFormat(currency).format(toNumber(value));
  return `${currency} ${isZeroText(body) ? body.replace(/^-/, '') : body}`;
}

/**
 * The number part of a money text without sign or mark: `6,000` for JPY, `12.50` for USD. For a line whose currency
 * is written once elsewhere (`車票 12.50 + 咖啡 6.00 = USD 18.50`). Without a currency it is the bare number (up to
 * two decimals, no padding): nothing says the figure has minor units.
 */
export function formatMagnitude(value: string | number | null | undefined, currency: string | null | undefined): string {
  return (currency ? numberFormat(currency) : PLAIN_DECIMAL_FORMAT).format(Math.abs(toNumber(value)));
}

/**
 * Grouped bare number, `−` for negatives, no symbol: what an amount input shows after a commit, and figures that
 * carry no currency mark (points, a statement line of unknown currency). TWD and JPY whole units; otherwise up to
 * two decimals with trailing zeros dropped (`12.5`), unlike the money texts below, so a typed value is not padded.
 */
export function formatNumber(value: string | number | null | undefined, currency: string): string {
  const amount = toNumber(value);
  const body = (WHOLE_UNIT_CURRENCIES.has(currency) ? WHOLE_FORMAT : PLAIN_DECIMAL_FORMAT).format(Math.abs(amount));
  return amount < 0 && !isZeroText(body) ? `${MINUS}${body}` : body;
}

/**
 * `−$1,166`, `¥5,390`, `US$12.50`, `USDT 3.00`: symbol, grouping, `−` only for negatives;
 * `{ sign: true }` adds `+` to positive amounts (zero after display rounding never gets a sign).
 * TWD and JPY are whole units; every other currency always shows two decimals (`US$120.50`, `US$0.00`).
 */
export function formatMoney(
  value: string | number | null | undefined,
  currency: string,
  options: { sign?: boolean } = {},
): string {
  const amount = toNumber(value);
  const body = numberFormat(currency).format(Math.abs(amount));
  if (isZeroText(body)) {
    return `${currencySymbol(currency)}${body}`;
  }
  const sign = amount < 0 ? MINUS : options.sign ? '+' : '';
  return `${sign}${currencySymbol(currency)}${body}`;
}

/** `+$62,000` / `−$170` / `+US$12.50`; zero (after display rounding) has no sign (`$0`, `US$0.00`). */
export function formatSigned(value: string | number | null | undefined, currency: string): string {
  const amount = toNumber(value);
  const body = numberFormat(currency).format(Math.abs(amount));
  if (isZeroText(body)) {
    return `${currencySymbol(currency)}${body}`;
  }
  return `${amount < 0 ? MINUS : '+'}${currencySymbol(currency)}${body}`;
}

/**
 * Abbreviated `formatSigned` for tight spaces: the same sign and currency prefix, amounts under 1,000
 * in full, `29.6k` / `72k` from 1,000 (one decimal, trailing `.0` dropped) and `1.23M` / `1.5M` from
 * 1,000,000 (two decimals at most, trailing zeros dropped). 999,950 and up reads `1M`, never `1000k`.
 */
export function formatSignedShort(value: string | number | null | undefined, currency: string): string {
  const amount = toNumber(value);
  const magnitude = Math.abs(amount);
  if (magnitude < 1000) {
    return formatSigned(amount, currency);
  }
  const tenthsOfK = Math.round(magnitude / 100) / 10;
  const body = tenthsOfK >= 1000
    ? `${Number((Math.round(magnitude / 10000) / 100).toFixed(2))}M`
    : `${Number(tenthsOfK.toFixed(1))}k`;
  return `${amount < 0 ? MINUS : '+'}${currencySymbol(currency)}${body}`;
}

/**
 * Compact figure for tight spaces (calendar cells): whole units, no symbol, `−` for negatives;
 * from 10,000 `1.2萬`, from 100,000,000 `1.2億` (one decimal, trailing `.0` trimmed).
 * Every currency (JPY, USD …) is whole units here; `currency` keeps the call shape of `formatMoney`.
 */
export function compactMoney(value: string | number | null | undefined, currency: string): string {
  const raw = toNumber(value);
  const amount = Math.round(Math.abs(raw));
  const sign = raw < 0 && amount !== 0 ? MINUS : '';
  const scaled = (unit: number) => Math.round(amount / (unit / 10)) / 10;
  let body: string;
  if (amount >= 1e8 || scaled(1e4) >= 1e4) {
    body = `${DECIMAL_ONE.format(scaled(1e8))}億`;
  } else if (amount >= 1e4) {
    body = `${DECIMAL_ONE.format(scaled(1e4))}萬`;
  } else {
    body = WHOLE_FORMAT.format(amount);
  }
  return `${sign}${body}`;
}

export function isNegative(value: string | number | null | undefined): boolean {
  return Number(value ?? 0) < 0;
}

/** Category path for headers and pills: `購物 › 衣物`; the kind label when uncategorised. */
export function displayCategory(entry: Pick<LedgerEntry, 'category' | 'kind'>): string {
  return entry.category ? entry.category.split('/').join(' › ') : ENTRY_KIND_LABELS[entry.kind];
}

/** Row title: the entry's name, else its (sub-)category, else the kind label. */
export function displayTitle(entry: Pick<LedgerEntry, 'name' | 'category' | 'kind'>): string {
  const name = entry.name?.trim();
  if (name) {
    return name;
  }
  if (entry.category) {
    return entry.category.split('/').at(-1)!;
  }
  return ENTRY_KIND_LABELS[entry.kind];
}

/**
 * A server decimal as the form shows it (`"-1234567890123.4500"` → `"-1234567890123.45"`), on the text only: no
 * `Number` round-trip, so amounts ≥ 1e12 keep every digit. Anything that is not a plain decimal is shown as sent.
 */
export function decimalText(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') {
    return '';
  }
  const text = value.trim();
  const match = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(text);
  if (!match || (match[2] === '' && !match[3])) {
    return text;
  }
  const whole = match[2].replace(/^0+(?=\d)/, '') || '0';
  const fraction = (match[3] ?? '').replace(/0+$/, '');
  const digits = fraction ? `${whole}.${fraction}` : whole;
  return match[1] === '-' && /[1-9]/.test(digits) ? `-${digits}` : digits;
}

/** A plain decimal's text without padding zeros or a sign on zero (`'-0.50'` → `'-0.5'`); null when not one. */
function canonicalDecimal(value: string | number | null | undefined): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  const match = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(String(value).trim());
  if (!match || (match[2] === '' && !match[3])) {
    return null;
  }
  const whole = match[2].replace(/^0+/, '');
  const fraction = (match[3] ?? '').replace(/0+$/, '');
  if (!whole && !fraction) {
    return '0';
  }
  return `${match[1] === '-' ? '-' : ''}${whole || '0'}${fraction ? `.${fraction}` : ''}`;
}

/**
 * Two server decimals denote the same number (`'220.0000'` and `'220'`), compared on the text: no `Number`
 * round-trip, so amounts past 2^53 keep every digit. A missing or non-decimal value equals nothing, not even itself.
 */
export function sameDecimal(a: string | number | null | undefined, b: string | number | null | undefined): boolean {
  const left = canonicalDecimal(a);
  return left !== null && left === canonicalDecimal(b);
}
