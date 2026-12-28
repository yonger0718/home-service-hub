import { ScheduleInstance } from '../../../models/accounting.model';
import { dueCountdown } from '../billing/billing-math';
import { formatMoney } from '../format';
import { openPeriodsTitle, scheduleGroups, totalsByCurrency } from '../reminders/schedule-groups';
import { queueTitle } from '../reminders/schedule-queue';

/** A credit-card bill with a remaining statement, prepared by the timeline. */
export interface DueBill {
  key: string;
  name: string;
  /** The printed due date (sort key). */
  date: string;
  /** The debit day the countdown counts to (`date` when nothing shifts). */
  payDate: string;
  amountText: string;
}

export interface DueItem {
  key: string;
  kind: 'bill' | 'schedule';
  name: string;
  date: string;
  amountText: string | null;
  dueText: string;
}

/** One convention with the bills (positive): an outflow shows as its absolute value, an inflow keeps its (plain) sign. */
function dueAmount(amount: string | number, currency: string): string {
  const value = Number(amount);
  return formatMoney(value < 0 ? Math.abs(value) : amount, currency);
}

/** The first currency's sum over the instances (one instance: its own first total). */
function scheduleAmount(instances: readonly ScheduleInstance[]): string | null {
  const [first] = totalsByCurrency(instances);
  return first ? dueAmount(first[1], first[0]) : null;
}

/**
 * The next dues across bills and pending 待完成交易, earliest first (bills before schedules on a tie).
 *
 * A schedule's periods due on or before today make ONE row, grouped by `scheduleGroups`, the rule the notification
 * page's schedule tasks are built from: more than one period reads `名稱 · N 期未入帳` with their sum, dated by the
 * oldest. A period due later is not on the notification page yet and keeps its own row.
 */
export function nextDueItems(bills: readonly DueBill[], instances: readonly ScheduleInstance[], today: string, limit = 3): DueItem[] {
  const items: DueItem[] = [
    ...bills.map(bill => ({ ...bill, kind: 'bill' as const, dueText: dueCountdown(bill.payDate, today) })),
    ...scheduleGroups(instances, today)
      .filter(group => group.open.length)
      .map(({ definitionId, open }) => ({
        // The notification task's id for the same schedule.
        key: `sched:${definitionId}`,
        kind: 'schedule' as const,
        name: open.length > 1 ? openPeriodsTitle(open[0].definition_name, open.length) : queueTitle(open[0]),
        date: open[0].due_date,
        amountText: scheduleAmount(open),
        dueText: dueCountdown(open[0].due_date, today),
      })),
    ...instances
      .filter(item => item.status === 'pending' && item.due_date > today)
      .map(item => ({
        key: `schedule:${item.id}`,
        kind: 'schedule' as const,
        name: queueTitle(item),
        date: item.due_date,
        amountText: scheduleAmount([item]),
        dueText: dueCountdown(item.due_date, today),
      })),
  ];
  // Array.sort is stable, so bills (listed first) stay ahead on equal dates.
  return items.sort((a, b) => a.date.localeCompare(b.date)).slice(0, limit);
}
