import { Pipe, PipeTransform } from '@angular/core';

export function formatNativeAmount(
  value: number | string | null | undefined,
  currency: string | null | undefined,
): string {
  if (value === null || value === undefined || value === '') return '—';

  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return '—';

  const decimals = currency === 'GBp' ? 4 : 2;
  const fixed = numeric.toFixed(decimals);
  const amount = Number(fixed) === 0 ? (0).toFixed(decimals) : fixed;
  return currency && currency !== 'TWD' ? `${amount} ${currency}` : amount;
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
