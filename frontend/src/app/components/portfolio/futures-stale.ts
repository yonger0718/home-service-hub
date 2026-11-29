import { FuturesSummary } from '../../models/portfolio.model';

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

/**
 * The one stale rule for the 永豐期貨 equity (spec C2 / C5; the dashboard card, its 總資產 legend mark and the import
 * page card): positions are open and the equity's source date is older than the previous trading day. Returns that
 * source date, else null. A missing, undefined, null or malformed (not `YYYY-MM-DD`) `prev_trading_day` is never
 * stale, nor is 沒有留倉. `value.frozen` is not read. Dates are `YYYY-MM-DD`, so the string order is the date order.
 */
export function futuresStaleSince(summary: FuturesSummary | null): string | null {
  const value = summary?.value;
  const prev = summary?.prev_trading_day;
  if (!value || !value.positions_open || typeof prev !== 'string' || !ISO_DATE.test(prev)) return null;
  return value.source_date < prev ? value.source_date : null;
}
