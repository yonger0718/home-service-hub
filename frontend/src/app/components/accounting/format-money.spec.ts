import { describe, expect, it } from 'vitest';

import { formatMoney } from './format';

describe('formatMoney', () => {
  it('uses a currency symbol and whole units for TWD and JPY', () => {
    expect(formatMoney('220.0000', 'TWD')).toBe('$220');
    expect(formatMoney('-1183', 'TWD')).toBe('−$1,183');
    expect(formatMoney('5390', 'JPY')).toBe('¥5,390');
    expect(formatMoney('-0.4', 'TWD')).toBe('$0');
  });

  it('always shows two decimals elsewhere and falls back to the code', () => {
    expect(formatMoney('12.5', 'USD')).toBe('US$12.50');
    expect(formatMoney('3', 'USDT')).toBe('USDT 3.00');
  });

  it('pads, groups and rounds a foreign amount to exactly two decimals', () => {
    expect(formatMoney('120.5', 'USD')).toBe('US$120.50');
    expect(formatMoney(0.3, 'USD')).toBe('US$0.30');
    expect(formatMoney('1234.5', 'USD')).toBe('US$1,234.50');
    expect(formatMoney('120', 'USD')).toBe('US$120.00');
    expect(formatMoney('99.9950', 'USD')).toBe('US$100.00');
    expect(formatMoney('12.3449', 'USD')).toBe('US$12.34');
    expect(formatMoney(0.1 + 0.2, 'USD')).toBe('US$0.30');
    expect(formatMoney('250.4', 'EUR')).toBe('€250.40');
    expect(formatMoney('88', 'HKD')).toBe('HK$88.00');
  });

  it('keeps the minus before the mark and the plus on request for a foreign amount', () => {
    expect(formatMoney('-80.15', 'USD')).toBe('−US$80.15');
    expect(formatMoney('-1234.5', 'USD')).toBe('−US$1,234.50');
    expect(formatMoney('7.1', 'USD', { sign: true })).toBe('+US$7.10');
  });

  it('prints a foreign zero, and an amount that rounds to zero, as 0.00 without a sign', () => {
    expect(formatMoney(0, 'USD')).toBe('US$0.00');
    expect(formatMoney('0.0000', 'USD', { sign: true })).toBe('US$0.00');
    expect(formatMoney('-0.004', 'USD')).toBe('US$0.00');
    expect(formatMoney('0.004', 'USD', { sign: true })).toBe('US$0.00');
    expect(formatMoney('-0.005', 'USD')).toBe('−US$0.01');
  });

  it('keeps TWD and JPY in whole units', () => {
    expect(formatMoney('1200.4', 'TWD')).toBe('$1,200');
    expect(formatMoney('1200.5', 'TWD')).toBe('$1,201');
    expect(formatMoney('5390.4', 'JPY')).toBe('¥5,390');
    expect(formatMoney(0, 'JPY')).toBe('¥0');
  });

  it('an unknown currency code is written out, with two decimals', () => {
    expect(formatMoney('12.5', 'XYZ')).toBe('XYZ 12.50');
    expect(formatMoney('-3', 'USDT')).toBe('−USDT 3.00');
    expect(formatMoney(0, 'XYZ')).toBe('XYZ 0.00');
  });

  it('adds a plus sign on request', () => {
    expect(formatMoney('41', 'TWD', { sign: true })).toBe('+$41');
    expect(formatMoney(0, 'TWD', { sign: true })).toBe('$0');
  });
});
