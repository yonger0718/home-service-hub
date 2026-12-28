import { Pipe, PipeTransform } from '@angular/core';

import { currencySymbol } from '../components/accounting/format';
import { isTwdCurrency } from '../components/portfolio/money';
import { Amount, formatMoney } from '../components/ui/format';

/** The number part of a native amount (4 decimals for GBp, else 2; a rounded zero has no sign), or null when missing. */
function nativeNumber(value: number | string | null | undefined, currency: string | null | undefined): string | null {
  if (value === null || value === undefined || value === '') return null;

  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return null;

  const decimals = currency === 'GBp' ? 4 : 2;
  const fixed = numeric.toFixed(decimals);
  return Number(fixed) === 0 ? (0).toFixed(decimals) : fixed;
}

export function formatNativeAmount(
  value: number | string | null | undefined,
  currency: string | null | undefined,
): string {
  const amount = nativeNumber(value, currency);
  if (amount === null) return '—';
  return currency && currency !== 'TWD' ? `${amount} ${currency}` : amount;
}

/**
 * A foreign currency on a number, the short way: its symbol in front (`US$412.35`), `p` after pence (`8050.0000p`).
 * The symbols are the ledger's (`currencySymbol`). A currency that has no symbol keeps its code (`12.00 CHF`), so the
 * reader still sees what the number is in.
 */
function shortCurrency(number: string, currency: string): string {
  if (currency === 'GBp') return `${number}p`;
  const symbol = currencySymbol(currency);
  return symbol.trim() === currency ? `${number} ${currency}` : `${symbol}${number}`;
}

/** A native amount for a narrow row: the currency's symbol and the number, without the ISO code (see `shortCurrency`). */
export function formatNativeAmountShort(
  value: number | string | null | undefined,
  currency: string | null | undefined,
): string {
  const amount = nativeNumber(value, currency);
  if (amount === null) return '—';
  if (!currency || currency === 'TWD') return amount;
  return shortCurrency(amount, currency);
}

/**
 * `formatMoney` for a narrow row: the same sign, grouping and decimals, with a foreign currency written the short way
 * (see `shortCurrency`) and the sign in front of the symbol: `−US$3,318.00`, `+6,000.00p`, `+12.00 CHF`.
 * A home-currency amount and a missing one are exactly what `formatMoney` prints.
 */
export function formatMoneyShort(value: Amount, options: { currency?: string | null; sign?: 'change' } = {}): string {
  const full = formatMoney(value, options);
  const currency = options.currency;
  const code = ` ${currency}`;
  if (!currency || isTwdCurrency(currency) || !full.endsWith(code)) return full;
  const number = full.slice(0, -code.length);
  const sign = /^[+−]/.test(number) ? number[0] : '';
  return `${sign}${shortCurrency(number.slice(sign.length), currency)}`;
}

@Pipe({
  name: 'nativeAmount',
  standalone: true,
  pure: true,
})
export class NativeAmountPipe implements PipeTransform {
  transform(value: number | string | null | undefined, currency: string | null | undefined): string {
    return formatNativeAmount(value, currency);
  }
}
