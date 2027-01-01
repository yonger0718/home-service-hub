import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { currentMonth, todayIso } from '../components/accounting/dates';
import { taipeiDateString, todayTaipei, todayTaipeiForPicker } from './taipei-date';

describe('Taipei calendar days', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2027-03-31T16:30:00Z'));
  });
  afterEach(() => vi.useRealTimers());

  it('rolls today and the accounting month over at 00:30 Taipei', () => {
    expect(todayTaipei()).toBe('2027-04-01');
    expect(todayIso()).toBe('2027-04-01');
    expect(currentMonth()).toBe('2027-04');
  });

  it('rolls over at exactly 16:00 UTC and handles the year boundary', () => {
    expect(taipeiDateString(new Date('2027-03-31T15:59:59Z'))).toBe('2027-03-31');
    expect(taipeiDateString(new Date('2027-03-31T16:00:00Z'))).toBe('2027-04-01');
    expect(taipeiDateString(new Date('2027-12-31T16:30:00Z'))).toBe('2028-01-01');
  });

  it('gives date pickers browser-local parts of the Taipei day', () => {
    const selection = todayTaipeiForPicker();
    expect([selection.getFullYear(), selection.getMonth() + 1, selection.getDate()]).toEqual([2027, 4, 1]);
  });
});
