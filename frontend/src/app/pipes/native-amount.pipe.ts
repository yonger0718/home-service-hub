import { Pipe, PipeTransform } from '@angular/core';

import { currencySymbol } from '../components/accounting/format';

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
 * A native amount for a narrow row: the currency's symbol and the number, without the ISO code (`US$412.35`,
 * `8050.0000p` for pence). The symbols are the ledger's (`currencySymbol`). A currency that has no symbol keeps its
 * code (`12.00 CHF`), so the reader still sees what the number is in.
 */
export function formatNativeAmountShort(
  value: number | string | null | undefined,
  currency: string | null | undefined,
): string {
  const amount = nativeNumber(value, currency);
  if (amount === null) return '—';
  if (!currency || currency === 'TWD') return amount;
  if (currency === 'GBp') return `${amount}p`;
  const symbol = currencySymbol(currency);
  return symbol.trim() === currency ? `${amount} ${currency}` : `${symbol}${amount}`;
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
