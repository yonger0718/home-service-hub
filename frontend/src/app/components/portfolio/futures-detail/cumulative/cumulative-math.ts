import { FuturesCumulativePoint } from '../../../../models/portfolio.model';
import { formatMoney } from '../../../ui/format';

/** The 累計損益 range buttons: 3M / 1Y / 全部, cut relative to the latest point (spec call 5). */
export type CumulativeRange = '3M' | '1Y' | 'ALL';

const DAY_MS = 86_400_000;

/** A `YYYY-MM-DD` date as whole UTC days since 1970-01-01: the chart's x value, so distance = days. */
export function dayNumber(date: string): number {
  const [y, m, d] = date.slice(0, 10).split('-').map(Number);
  return Math.round(Date.UTC(y, m - 1, d) / DAY_MS);
}

/** A day number as `YYYY/MM/DD`. */
export function dayLabel(day: number): string {
  return new Date(day * DAY_MS).toISOString().slice(0, 10).replaceAll('-', '/');
}

/**
 * First date of a range ending on `latest`: 3 or 12 calendar months back, the day clamped to the target month's
 * length (05-31 − 3M = 02-28).
 */
export function rangeStart(latest: string, range: '3M' | '1Y'): string {
  const [y, m, d] = latest.slice(0, 10).split('-').map(Number);
  const index = y * 12 + (m - 1) - (range === '3M' ? 3 : 12);
  const year = Math.floor(index / 12);
  const month = index % 12;
  const length = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  return `${year}-${pad(month + 1)}-${pad(Math.min(d, length))}`;
}

/** The points dated on or after the range's start, relative to the last point; 全部 returns the input. */
export function cutRange(points: FuturesCumulativePoint[], range: CumulativeRange): FuturesCumulativePoint[] {
  if (range === 'ALL' || points.length === 0) return points;
  const start = rangeStart(points[points.length - 1].date, range);
  return points.filter(point => point.date.slice(0, 10) >= start);
}

/** The y axis of a chart that hugs its data: `zero` says whether $0 lies inside `[min, max]`. */
export interface CumulativeAxis {
  min: number;
  max: number;
  zero: boolean;
}

/**
 * Axis for the 3M / 1Y ranges (spec Part 3): the lowest to the highest value, padded by a tenth of that span (a tenth
 * of the value, at least 1, when every value is equal), then the low end rounded down and the high end rounded up to
 * the largest power of ten not above the pad (at least 1), so the two labels are round numbers.
 * Precondition: at least one value (the card draws the chart only with 2 or more points); no empty-input branch.
 */
export function fitAxis(values: readonly number[]): CumulativeAxis {
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const pad = hi === lo ? Math.max(Math.abs(hi) / 10, 1) : (hi - lo) / 10;
  let step = 1;
  while (step * 10 <= pad) step *= 10;
  // `+ 0` turns a -0 (ceil of a small negative) into 0
  const min = Math.floor((lo - pad) / step) * step + 0;
  const max = Math.ceil((hi + pad) / step) * step + 0;
  return { min, max, zero: min <= 0 && 0 <= max };
}

/**
 * Screen-reader summary of the chart: first point as `YYYY/MM`, last as `MM/DD`, the lowest point and the latest.
 * The low is taken over the points only; the $0 line is not a point. An empty series reads as ''.
 */
export function cumulativeAria(points: FuturesCumulativePoint[]): string {
  if (points.length === 0) return '';
  const first = points[0];
  const last = points[points.length - 1];
  const low = Math.min(...points.map(point => Number(point.pnl)));
  const from = first.date.slice(0, 7).replace('-', '/');
  const to = last.date.slice(5, 10).replace('-', '/');
  return (
    `累計損益走勢，${from} 到 ${to}，` +
    `最低 ${formatMoney(low, { sign: 'change' })}，最新 ${formatMoney(last.pnl, { sign: 'change' })}，使用左右鍵檢視各點`
  );
}

function pad(value: number): string {
  return `${value}`.padStart(2, '0');
}
