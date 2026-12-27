import { describe, expect, it } from 'vitest';

import { makeEntry } from './testing/fixtures';
import {
  compactMoney,
  currencyDecimals,
  displayCategory,
  displayTitle,
  formatAmount,
  formatMagnitude,
  formatMoney,
  formatNumber,
  formatSigned,
  formatSignedShort,
  isNegative,
  sameDecimal,
} from './format';

describe('formatAmount', () => {
  it('groups thousands and shows exactly 2 decimals for currencies with minor units', () => {
    expect(formatAmount('2299.5000', 'USD')).toBe('USD 2,299.50');
    expect(formatAmount('2299', 'USD')).toBe('USD 2,299.00');
    expect(formatAmount('1234567.891', 'USD')).toBe('USD 1,234,567.89');
  });

  it('a value that rounds to zero carries no sign', () => {
    expect(formatAmount(-0.004, 'USD')).toBe('USD 0.00');
    expect(formatAmount('-0.4', 'TWD')).toBe('TWD 0');
    expect(formatAmount(-0.004, 'XYZ')).toBe('XYZ 0.00');
    expect(formatAmount('-0.0000', 'USD')).toBe('USD 0.00');
    expect(formatAmount(-0.005, 'USD')).toBe('USD -0.01');
  });

  it('rounds TWD to whole dollars, as cash amounts are shown in Taiwan', () => {
    expect(formatAmount('-360.1234', 'TWD')).toBe('TWD -360');
    expect(formatAmount('1234567.891', 'TWD')).toBe('TWD 1,234,568');
    expect(formatAmount('2299.5000', 'TWD')).toBe('TWD 2,300');
    expect(formatAmount('-2299.5000', 'TWD')).toBe('TWD -2,300');
  });

  it('formats negative balances with a minus sign', () => {
    expect(formatAmount('-1500.0000', 'TWD')).toBe('TWD -1,500');
  });

  it('rounds JPY to whole yen', () => {
    expect(formatAmount('180000.0000', 'JPY')).toBe('JPY 180,000');
    expect(formatAmount('7215.6184', 'JPY')).toBe('JPY 7,216');
  });

  it('formats non-ISO MOZE currencies such as USDT without throwing', () => {
    expect(formatAmount('12.3400', 'USDT')).toBe('USDT 12.34');
  });
});

describe('isNegative', () => {
  it('detects negative decimal strings', () => {
    expect(isNegative('-0.0100')).toBe(true);
    expect(isNegative('0.0000')).toBe(false);
  });
});

describe('currencyDecimals', () => {
  it('uses whole units for TWD and JPY and 2 decimals otherwise', () => {
    expect(currencyDecimals('TWD')).toBe(0);
    expect(currencyDecimals('JPY')).toBe(0);
    expect(currencyDecimals('USD')).toBe(2);
    expect(currencyDecimals('USDT')).toBe(2);
  });
});

describe('formatSigned / formatMoney / formatNumber', () => {
  it('prefixes + or − and the currency symbol', () => {
    expect(formatSigned('-170.0000', 'TWD')).toBe('−$170');
    expect(formatSigned('62000', 'TWD')).toBe('+$62,000');
    expect(formatSigned('-5390', 'JPY')).toBe('−¥5,390');
    expect(formatSigned('12.5', 'USD')).toBe('+US$12.50');
    expect(formatSigned('-0.3', 'USD')).toBe('−US$0.30');
    expect(formatSigned('3', 'USDT')).toBe('+USDT 3.00');
  });

  it('shows zero, and amounts that round to zero, without a sign', () => {
    expect(formatSigned('0', 'TWD')).toBe('$0');
    expect(formatSigned('-0.4', 'TWD')).toBe('$0');
    expect(formatSigned('0', 'USD')).toBe('US$0.00');
    expect(formatSigned('-0.004', 'USD')).toBe('US$0.00');
  });

  it('formats money with a minus only for negatives', () => {
    expect(formatMoney('-1166.0000', 'TWD')).toBe('−$1,166');
    expect(formatMoney('5390', 'JPY')).toBe('¥5,390');
  });

  it('formats a bare number with the currency decimals', () => {
    expect(formatNumber('1235', 'TWD')).toBe('1,235');
    expect(formatNumber('33.333', 'USD')).toBe('33.33');
    expect(formatNumber(-8, 'TWD')).toBe('−8');
  });

  it('a bare number is not padded: an input shows what was typed', () => {
    expect(formatNumber('12.5', 'USD')).toBe('12.5');
    expect(formatNumber('120', 'USD')).toBe('120');
    expect(formatNumber('-0.3', 'USD')).toBe('−0.3');
    expect(formatNumber('1234.5', '')).toBe('1,234.5');
    expect(formatNumber('1200.4', 'JPY')).toBe('1,200');
  });

  it('formatMagnitude is the number of a money text: whole units for TWD and JPY, two decimals otherwise', () => {
    expect(formatMagnitude('-3000.0000', 'JPY')).toBe('3,000');
    expect(formatMagnitude('12.5', 'USD')).toBe('12.50');
    expect(formatMagnitude(1234.5, 'USD')).toBe('1,234.50');
    expect(formatMagnitude('1200.4', 'TWD')).toBe('1,200');
    // no currency known: the bare number
    expect(formatMagnitude('12.5', null)).toBe('12.5');
    expect(formatMagnitude('12.5', '')).toBe('12.5');
  });

  it('no formatter writes a negative zero', () => {
    for (const currency of ['USD', 'TWD', 'XYZ']) {
      const small = currency === 'TWD' ? '-0.4' : '-0.004';
      expect(formatNumber(small, currency)).toBe('0');
      expect(formatMagnitude(small, currency)).toBe(currency === 'TWD' ? '0' : '0.00');
      expect(formatMoney(small, currency)).not.toContain('−');
      expect(formatSigned(small, currency)).not.toMatch(/[−+-]/);
      expect(formatSignedShort(small, currency)).not.toMatch(/[−+-]/);
    }
    expect(formatNumber('-0.004', '')).toBe('0');
    expect(formatMagnitude('-0.004', null)).toBe('0');
  });
});

describe('displayCategory / displayTitle', () => {
  it('shows the category path with › and falls back to the kind', () => {
    expect(displayCategory(makeEntry({ category: '購物/衣物' }))).toBe('購物 › 衣物');
    expect(displayCategory(makeEntry({ category: null, kind: 'transfer_out' }))).toBe('轉出');
  });

  it('prefers the name, then the sub-category, then the kind', () => {
    expect(displayTitle(makeEntry({ name: 'Uniqlo 外套', category: '購物/衣物' }))).toBe('Uniqlo 外套');
    expect(displayTitle(makeEntry({ name: '  ', category: '飲食/午餐' }))).toBe('午餐');
    expect(displayTitle(makeEntry({ name: null, category: null, kind: 'reward' }))).toBe('紅利回饋');
  });
});

describe('compactMoney', () => {
  it('shows whole units below 10,000 without a symbol', () => {
    expect(compactMoney(999, 'TWD')).toBe('999');
    expect(compactMoney('1234.6', 'TWD')).toBe('1,235');
    expect(compactMoney('12.34', 'USD')).toBe('12');
    expect(compactMoney(-8, 'TWD')).toBe('−8');
  });

  it('abbreviates 萬 and 億 with one trimmed decimal', () => {
    expect(compactMoney(10000, 'TWD')).toBe('1萬');
    expect(compactMoney(12345, 'TWD')).toBe('1.2萬');
    expect(compactMoney(-123456, 'TWD')).toBe('−12.3萬');
    expect(compactMoney(100000000, 'TWD')).toBe('1億');
    expect(compactMoney(123456789, 'TWD')).toBe('1.2億');
    expect(compactMoney(99999999, 'TWD')).toBe('1億');
  });

  it('keeps JPY in whole yen', () => {
    expect(compactMoney('5390.6', 'JPY')).toBe('5,391');
    expect(compactMoney('180000', 'JPY')).toBe('18萬');
  });
});

describe('formatSignedShort', () => {
  it('shows values under 1,000 exactly as formatSigned does', () => {
    expect(formatSignedShort(0, 'TWD')).toBe('$0');
    expect(formatSignedShort(999, 'TWD')).toBe('+$999');
    expect(formatSignedShort(-170, 'TWD')).toBe('−$170');
    expect(formatSignedShort('-170.0000', 'TWD')).toBe(formatSigned('-170.0000', 'TWD'));
    expect(formatSignedShort(12.5, 'USD')).toBe('+US$12.50');
    expect(formatSignedShort(999.5, 'USD')).toBe('+US$999.50');
    expect(formatSignedShort(0, 'USD')).toBe('US$0.00');
  });

  it('uses k from 1,000 with one decimal and no trailing .0', () => {
    expect(formatSignedShort(1000, 'TWD')).toBe('+$1k');
    expect(formatSignedShort(-29626, 'TWD')).toBe('−$29.6k');
    expect(formatSignedShort(72000, 'TWD')).toBe('+$72k');
    expect(formatSignedShort(42412, 'TWD')).toBe('+$42.4k');
    expect(formatSignedShort(-999900, 'TWD')).toBe('−$999.9k');
  });

  it('rolls 999,950 and up over to M instead of printing 1000k', () => {
    expect(formatSignedShort(999949, 'TWD')).toBe('+$999.9k');
    expect(formatSignedShort(999950, 'TWD')).toBe('+$1M');
  });

  it('uses M from 1,000,000 with two decimals at most and no trailing zeros', () => {
    expect(formatSignedShort(1234567, 'TWD')).toBe('+$1.23M');
    expect(formatSignedShort(-1234567, 'TWD')).toBe('−$1.23M');
    expect(formatSignedShort(1500000, 'TWD')).toBe('+$1.5M');
    expect(formatSignedShort(12345678, 'TWD')).toBe('+$12.35M');
    expect(formatSignedShort(123456789, 'TWD')).toBe('+$123.46M');
  });

  it('keeps the currency prefix of the full text and accepts numeric strings', () => {
    expect(formatSignedShort('-1234567.0000', 'USD')).toBe('−US$1.23M');
    expect(formatSignedShort(56000, 'JPY')).toBe('+¥56k');
    expect(formatSignedShort(5000, 'USDT')).toBe('+USDT 5k');
    expect(formatSignedShort(null, 'TWD')).toBe('$0');
  });
});

describe('sameDecimal', () => {
  it('is true for two texts of the same number, whatever their zeros and sign of zero', () => {
    expect(sameDecimal('220.0000', '220')).toBe(true);
    expect(sameDecimal('-0.50', '-0.5')).toBe(true);
    expect(sameDecimal('0', '-0.0')).toBe(true);
    expect(sameDecimal('00220.10', '+220.1')).toBe(true);
    expect(sameDecimal('.5', '0.5')).toBe(true);
    expect(sameDecimal('220.0000', 220)).toBe(true);
  });

  it('compares the digits exactly, past what a Number can hold', () => {
    expect(sameDecimal('9007199254740992.0000', '9007199254740993.0000')).toBe(false);
    expect(sameDecimal('1234567890123.4500', '1234567890123.45')).toBe(true);
    expect(sameDecimal('220.0001', '220')).toBe(false);
    expect(sameDecimal('-220', '220')).toBe(false);
  });

  it('is false when either side is missing or not a plain decimal, even against the same', () => {
    expect(sameDecimal(null, null)).toBe(false);
    expect(sameDecimal(undefined, undefined)).toBe(false);
    expect(sameDecimal('', '')).toBe(false);
    expect(sameDecimal(null, '0')).toBe(false);
    expect(sameDecimal('220', undefined)).toBe(false);
    expect(sameDecimal('abc', 'abc')).toBe(false);
    expect(sameDecimal('.', '0')).toBe(false);
  });
});
