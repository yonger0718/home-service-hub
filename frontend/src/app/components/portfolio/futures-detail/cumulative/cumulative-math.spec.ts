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
      [[30100, 40900], { min: 30000, max: 42000, zero: false }],
      [[18000, 38000], { min: 18000, max: 38000, zero: false }],
      [[-40000, -31000], { min: -40000, max: -31000, zero: false }],
      [[100, 1100], { min: 100, max: 1100, zero: false }],
      [[-500, 1200], { min: -600, max: 1200, zero: true }],
      [[-1150, -150], { min: -1200, max: 0, zero: true }],
      [[30000, 30000], { min: 28000, max: 32000, zero: false }],
      [[31000, 31000], { min: 28000, max: 34000, zero: false }],
      [[-31000, -31000], { min: -34000, max: -28000, zero: false }],
      [[0, 0], { min: -1, max: 1, zero: true }],
      [[7], { min: 6, max: 8, zero: false }],
      [[100.2, 100.7], { min: 100, max: 101, zero: false }],
      [[1234567, 9876543], { min: 1000000, max: 10000000, zero: false }],
    ])('%j gives %j', (values, axis) => {
      expect(fitAxis(values)).toEqual(axis);
    });

    it('never returns a negative zero', () => {
      const axis = fitAxis([-1150, -150]);
      expect(Object.is(axis.max, -0)).toBe(false);
      expect(axis).toEqual({ min: -1200, max: 0, zero: true });
    });

    it('ignores the order of the values', () => {
      expect(fitAxis([40900, 30100, 35000])).toEqual({ min: 30000, max: 42000, zero: false });
    });

    it('fits a few hundred seeded pairs on whole 1-2-5 units with 1 to 10 cells', () => {
      let seed = 20261129;
      const random = () => {
        // mulberry32
        seed = (seed + 0x6d2b79f5) | 0;
        let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
      };
      // the smallest 1, 2 or 5 x 10^k (k >= 0) with at most 10 cells, recomputed here independently of fitAxis
      const unitFor = (lo: number, hi: number): number => {
        for (let k = 0; ; k++) {
          for (const m of [1, 2, 5]) {
            const u = m * 10 ** k;
            if (Math.ceil(hi / u) - Math.floor(lo / u) <= 10) return u;
          }
        }
      };
      for (let i = 0; i < 400; i++) {
        const magnitude = 10 ** (random() * 9);
        const sign = random() < 0.5 ? -1 : 1;
        const a = Math.round(sign * magnitude * (0.1 + random()) * 100) / 100;
        const b = Math.round((a + (random() < 0.5 ? -1 : 1) * magnitude * random()) * 100) / 100;
        const [lo, hi] = a < b ? [a, b] : [b, a];
        if (lo === hi) continue;

        const { min, max } = fitAxis([lo, hi]);
        const unit = unitFor(lo, hi);
        const cells = (max - min) / unit;

        expect(min).toBeLessThanOrEqual(lo);
        expect(max).toBeGreaterThanOrEqual(hi);
        expect(Number.isInteger(min / unit)).toBe(true);
        expect(Number.isInteger(max / unit)).toBe(true);
        expect(Number.isInteger(cells)).toBe(true);
        expect(cells).toBeGreaterThanOrEqual(1);
        expect(cells).toBeLessThanOrEqual(10);
        if (hi - lo >= 10) expect(cells).toBeGreaterThanOrEqual(4);
      }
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

describe('UTC day-number contract', () => {
  it('keeps API calendar days as whole UTC days across the Taipei midnight boundary', () => {
    // dayNumber consumes an API calendar date, never an instant or the current clock.
    const day = dayNumber('2027-04-01');
    expect(day * 86_400_000).toBe(Date.UTC(2027, 3, 1));
    expect(dayLabel(day)).toBe('2027/04/01');
    expect(dayLabel(day - 1)).toBe('2027/03/31');
    expect(dayNumber('2027-04-02') - day).toBe(1);
  });
});
