import { describe, expect, it } from 'vitest';

import { NativeAmountPipe, formatNativeAmountShort } from './native-amount.pipe';

describe('NativeAmountPipe', () => {
  const pipe = new NativeAmountPipe();

  it('formats GBp with four decimals and suffix', () => {
    expect(pipe.transform(8050, 'GBp')).toBe('8050.0000 GBp');
  });

  it('formats USD with two decimals and suffix', () => {
    expect(pipe.transform(190.5, 'USD')).toBe('190.50 USD');
  });

  it('omits the suffix for TWD', () => {
    expect(pipe.transform(590, 'TWD')).toBe('590.00');
  });

  it('returns a dash for null values', () => {
    expect(pipe.transform(null, 'USD')).toBe('—');
  });

  it('drops the minus sign when a negative value rounds to zero', () => {
    expect(pipe.transform(-0.001, 'USD')).toBe('0.00 USD');
    expect(pipe.transform(-0.00001, 'GBp')).toBe('0.0000 GBp');
  });
});

describe('formatNativeAmountShort (a narrow row: the symbol, no ISO code)', () => {
  it('puts the currency symbol before the number', () => {
    expect(formatNativeAmountShort(412.35, 'USD')).toBe('US$412.35');
    expect(formatNativeAmountShort(88.1, 'HKD')).toBe('HK$88.10');
    expect(formatNativeAmountShort(12, 'GBP')).toBe('£12.00');
    expect(formatNativeAmountShort(9.5, 'EUR')).toBe('€9.50');
  });

  it('writes pence as the number and p, with four decimals', () => {
    expect(formatNativeAmountShort(8050, 'GBp')).toBe('8050.0000p');
  });

  it('keeps the code of a currency that has no symbol', () => {
    expect(formatNativeAmountShort(12, 'CHF')).toBe('12.00 CHF');
  });

  it('leaves TWD and a missing currency as the bare number', () => {
    expect(formatNativeAmountShort(590, 'TWD')).toBe('590.00');
    expect(formatNativeAmountShort(590, null)).toBe('590.00');
    expect(formatNativeAmountShort(590, undefined)).toBe('590.00');
  });

  it('returns a dash for a missing value and no sign for a rounded zero', () => {
    for (const value of [null, undefined, '', Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(formatNativeAmountShort(value as number, 'USD')).toBe('—');
    }
    expect(formatNativeAmountShort(-0.001, 'USD')).toBe('US$0.00');
    expect(formatNativeAmountShort(-0.00001, 'GBp')).toBe('0.0000p');
  });
});
