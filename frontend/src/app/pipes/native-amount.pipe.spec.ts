import { describe, expect, it } from 'vitest';

import { NativeAmountPipe, formatMoneyShort, formatNativeAmountShort } from './native-amount.pipe';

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

describe('formatMoneyShort (a narrow row: formatMoney with the symbol, no ISO code)', () => {
  it('puts the sign, then the symbol, then the grouped number', () => {
    expect(formatMoneyShort(-3318, { currency: 'USD', sign: 'change' })).toBe('−US$3,318.00');
    expect(formatMoneyShort(1234.5, { currency: 'USD', sign: 'change' })).toBe('+US$1,234.50');
    expect(formatMoneyShort(1234.5, { currency: 'USD' })).toBe('US$1,234.50');
    expect(formatMoneyShort(-88.1, { currency: 'HKD' })).toBe('−HK$88.10');
    expect(formatMoneyShort(-3318, { currency: 'JPY', sign: 'change' })).toBe('−¥3,318');
  });

  it('writes pence as the number and p, with the decimals formatMoney gives', () => {
    expect(formatMoneyShort(6000, { currency: 'GBp', sign: 'change' })).toBe('+6,000.00p');
    expect(formatMoneyShort(-250.5, { currency: 'GBp', sign: 'change' })).toBe('−250.50p');
  });

  it('keeps the code of a currency that has no symbol', () => {
    expect(formatMoneyShort(12, { currency: 'CHF', sign: 'change' })).toBe('+12.00 CHF');
    expect(formatMoneyShort(-12, { currency: 'CHF', sign: 'change' })).toBe('−12.00 CHF');
  });

  it('leaves a home-currency amount as formatMoney prints it', () => {
    expect(formatMoneyShort(12345, { currency: 'TWD', sign: 'change' })).toBe('+$12,345');
    expect(formatMoneyShort(-12345, { currency: null, sign: 'change' })).toBe('−$12,345');
    expect(formatMoneyShort(12345)).toBe('$12,345');
  });

  it('returns a dash for a missing value and no sign for a rounded zero', () => {
    for (const value of [null, undefined, '']) {
      expect(formatMoneyShort(value, { currency: 'USD', sign: 'change' })).toBe('—');
    }
    expect(formatMoneyShort(-0.001, { currency: 'USD', sign: 'change' })).toBe('US$0.00');
    expect(formatMoneyShort(0.001, { currency: 'GBp', sign: 'change' })).toBe('0.00p');
  });
});
