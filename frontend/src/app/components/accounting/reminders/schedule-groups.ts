import { ScheduleInstance } from '../../../models/accounting.model';

/**
 * How a schedule's due periods are counted. One rule, read by the notification page (`scheduleTasks`) and by the
 * timeline's 近期到期 (`nextDueItems`), so the two cannot disagree on how many periods of a schedule are waiting.
 */
export interface ScheduleGroup {
  readonly definitionId: number;
  /** Pending instances due on or before today, oldest first: the periods that count as one item. */
  readonly open: readonly ScheduleInstance[];
  /** Posted instances flagged `is_partial`, oldest first. */
  readonly partial: readonly ScheduleInstance[];
}

function byDue(a: ScheduleInstance, b: ScheduleInstance): number {
  return a.due_date < b.due_date ? -1 : a.due_date > b.due_date ? 1 : a.seq - b.seq;
}

/**
 * One group per definition with a pending instance due ≤ today, or with a posted-partial instance, in the order the
 * definitions first appear in the queue. A pending instance due later belongs to no group.
 */
export function scheduleGroups(queue: readonly ScheduleInstance[], today: string): ScheduleGroup[] {
  const byDefinition = new Map<number, ScheduleInstance[]>();
  for (const i of queue) {
    const g = byDefinition.get(i.definition_id);
    if (g) g.push(i);
    else byDefinition.set(i.definition_id, [i]);
  }
  const groups: ScheduleGroup[] = [];
  for (const [definitionId, items] of byDefinition) {
    const open = items.filter((i) => i.status === 'pending' && i.due_date <= today).sort(byDue);
    // Partial = a posted instance flagged is_partial. The queue endpoint sends exactly these besides the waiting
    // pending rows (services/accounting-service/app/services/schedule_read.py:301-312: `status == "posted"` and
    // `is_partial`), and the reminders page counts every flagged row (reminder-count.ts:21, schedule-queue.ts:86),
    // so for rows the backend can send the two agree. A flagged skipped or pending row is not sent; if one ever
    // arrives it joins no group here (the reminders page would still list it).
    const partial = items.filter((i) => i.is_partial && i.status === 'posted').sort(byDue);
    if (open.length || partial.length) groups.push({ definitionId, open, partial });
  }
  return groups;
}

/** The title of a schedule with more than one open period: `Netflix · 3 期未入帳`. */
export function openPeriodsTitle(name: string, periods: number): string {
  return `${name} · ${periods} 期未入帳`;
}

/** Σ totals per currency, in first-seen order. */
export function totalsByCurrency(instances: readonly ScheduleInstance[]): [currency: string, amount: number][] {
  const sums = new Map<string, number>();
  for (const i of instances) {
    for (const t of i.totals) sums.set(t.currency, (sums.get(t.currency) ?? 0) + Number(t.amount));
  }
  return [...sums];
}
