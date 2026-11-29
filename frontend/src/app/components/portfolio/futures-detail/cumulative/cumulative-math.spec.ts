import { describe, expect, it } from 'vitest';

import { FuturesCumulativePoint } from '../../../../models/portfolio.model';
import { cumulativeAria, cutRange, dayLabel, dayNumber, fitAxis, rangeStart } from './cumulative-math';

const point = (date: string, pnl: string): FuturesCumulativePoint => ({ date, pnl });

describe('cumulative math', () => {
  describe('dayNumber', () => {
    it('counts UTC days, so the distance between two dates is their day gap', () => {
      expect(dayNumber('2026-11-25') - dayNumber('2026-11-20')).toBe(5);
      expect(dayNumber('2026-12-02') - dayNumber('2026-11-27')).toBe(5);
      expect(dayNumber('2028-03-01') - dayNumber('2028-02-28')).toBe(2);
      expect(dayNumber('1970-01-01')).toBe(0);
    });
  });

  describe('dayLabel', () => {
    it('reads a day number back as YYYY/MM/DD', () => {
      expect(dayLabel(dayNumber('2026-11-25'))).toBe('2026/11/25');
      expect(dayLabel(dayNumber('2024-08-01'))).toBe('2024/08/01');
    });
  });

  describe('rangeStart', () => {
    it('goes back whole calendar months', () => {
      expect(rangeStart('2026-11-25', '3M')).toBe('2026-08-25');
      expect(rangeStart('2026-01-15', '3M')).toBe('2025-10-15');
      expect(rangeStart('2026-11-25', '1Y')).toBe('2025-11-25');
    });

    it("clamps the day to the target month's length", () => {
      expect(rangeStart('2026-05-31', '3M')).toBe('2026-02-28');
      expect(rangeStart('2028-02-29', '1Y')).toBe('2027-02-28');
      expect(rangeStart('2028-05-31', '3M')).toBe('2028-02-29');
    });
  });

  describe('fitAxis', () => {
    it.each([
      [[12345, 22345], { min: 11000, max: 24000, zero: false }],
      [[-500, 1500], { min: -700, max: 1700, zero: true }],
      [[5000, 5000], { min: 4500, max: 5500, zero: false }],
      [[0, 0], { min: -1, max: 1, zero: true }],
      [[100, 1000], { min: 10, max: 1090, zero: false }],
      [[-22345, -12345], { min: -24000, max: -11000, zero: false }],
      [[100, 1100], { min: 0, max: 1200, zero: true }],
    ])('%j gives %j', (values, axis) => {
      expect(fitAxis(values)).toEqual(axis);
    });

    it('never returns a negative zero', () => {
      const axis = fitAxis([-1150, -150]);
      expect(Object.is(axis.max, -0)).toBe(false);
      expect(axis).toEqual({ min: -1300, max: 0, zero: true });
    });

    it('ignores the order of the values', () => {
      expect(fitAxis([22345, 12345, 17000])).toEqual({ min: 11000, max: 24000, zero: false });
    });
  });

  describe('cutRange', () => {
    const points = [
      point('2026-05-31', '100.0000'),
      point('2026-08-24', '200.0000'),
      point('2026-08-25', '300.0000'),
      point('2026-11-25', '400.0000'),
    ];

    it('keeps points dated on or after the start, relative to the last point', () => {
      expect(cutRange(points, '3M').map(p => p.date)).toEqual(['2026-08-25', '2026-11-25']);
      expect(cutRange(points, '1Y')).toEqual(points);
    });

    it('returns the input for 全部 and for an empty series', () => {
      expect(cutRange(points, 'ALL')).toBe(points);
      expect(cutRange([], '3M')).toEqual([]);
    });
  });

  describe('cumulativeAria', () => {
    it('summarises the range, the low and the latest', () => {
      const points = [
        point('2024-08-31', '0.0000'),
        point('2025-03-31', '-1000.0000'),
        point('2026-11-20', '1500.0000'),
        point('2026-11-25', '2000.0000'),
      ];

      expect(cumulativeAria(points)).toBe('累計損益走勢，2024/08 到 11/25，最低 −$1,000，最新 +$2,000，使用左右鍵檢視各點');
    });

    it('returns an empty string for an empty series', () => {
      expect(cumulativeAria([])).toBe('');
    });

    it('never counts the $0 line as the low', () => {
      const points = [
        point('2026-01-31', '-500.0000'),
        point('2026-02-28', '-1500.0000'),
        point('2026-03-31', '-1000.0000'),
      ];

      expect(cumulativeAria(points)).toBe('累計損益走勢，2026/01 到 03/31，最低 −$1,500，最新 −$1,000，使用左右鍵檢視各點');

      const above = [point('2026-01-31', '500.0000'), point('2026-02-28', '1500.0000'), point('2026-03-31', '1000.0000')];
      expect(cumulativeAria(above)).toBe('累計損益走勢，2026/01 到 03/31，最低 +$500，最新 +$1,000，使用左右鍵檢視各點');
    });
  });
});
