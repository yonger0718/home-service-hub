import { ScheduleInstance, ScheduleInstanceStatus } from '../../../models/accounting.model';
import { scheduleTasks } from '../../notifications/sources/schedules';
import { makeInstance } from '../testing/fixtures';
import { DueBill, nextDueItems } from './due-items';

describe('nextDueItems', () => {
  const inst = (id: number, due: string, status: ScheduleInstanceStatus = 'pending', amount = '-1200') =>
    ({ id, definition_name: '房租', seq: 3, times: null, due_date: due, status, totals: [{ currency: 'TWD', amount }] }) as ScheduleInstance;
  const bill: DueBill = { key: 'bill:7:2026-10', name: '玉山 UNI', date: '2026-10-28', payDate: '2026-10-28', amountText: '$12,345' };

  it('merges bills and pending instances, earliest first, three at most', () => {
    const items = nextDueItems([bill], [inst(1, '2026-10-26'), inst(2, '2026-11-05'), inst(3, '2026-11-20')], '2026-10-25');
    expect(items.map(i => [i.kind, i.date])).toEqual([['schedule', '2026-10-26'], ['bill', '2026-10-28'], ['schedule', '2026-11-05']]);
    expect(items[0]).toMatchObject({ name: '房租 #3', amountText: '$1,200', dueText: '明天' });
    expect(items[1]).toMatchObject({ amountText: '$12,345', dueText: '還有 3 天' });
  });
  it('shows an outflow as its absolute value and an inflow as is', () => {
    const items = nextDueItems([], [inst(1, '2026-10-26', 'pending', '-18000'), inst(2, '2026-10-27', 'pending', '500')], '2026-10-25');
    expect(items.map(i => i.amountText)).toEqual(['$18,000', '$500']);
  });
  it('skips posted and skipped instances and lists overdue ones first', () => {
    const items = nextDueItems([], [inst(1, '2026-10-20'), inst(2, '2026-10-30', 'posted'), inst(3, '2026-10-29', 'skipped')], '2026-10-25');
    expect(items).toHaveLength(1);
    expect(items[0].dueText).toBe('已逾期 5 天');
  });
  it('puts a bill before an instance due the same day and tolerates an instance without totals', () => {
    const items = nextDueItems([bill], [{ ...inst(9, '2026-10-28'), totals: [] }], '2026-10-25');
    expect(items.map(i => i.kind)).toEqual(['bill', 'schedule']);
    expect(items[1].amountText).toBeNull();
  });
});

describe('nextDueItems counts a schedule\'s due periods as the notification page does', () => {
  const TODAY = '2026-10-24';
  const period = (id: number, definitionId: number, name: string, due: string, overrides: Partial<ScheduleInstance> = {}) =>
    makeInstance({ id, definition_id: definitionId, definition_name: name, seq: id, due_date: due, rule_date: due, ...overrides });
  const bill: DueBill = { key: 'bill:7:2026-10', name: '範例卡', date: '2026-10-28', payDate: '2026-10-28', amountText: '$12,345' };
  /** Every row, not only the first three. */
  const all = (queue: ScheduleInstance[], bills: DueBill[] = []) => nextDueItems(bills, queue, TODAY, 99);

  it('three overdue periods of one schedule make one row with their sum, dated by the oldest', () => {
    const queue = [period(1, 1, '測試月費', '2026-08-20'), period(2, 1, '測試月費', '2026-09-20'), period(3, 1, '測試月費', '2026-10-20')];
    expect(all(queue)).toEqual([
      { key: 'sched:1', kind: 'schedule', name: '測試月費 · 3 期未入帳', date: '2026-08-20', amountText: '$1,170', dueText: '已逾期 65 天' },
    ]);
  });

  it('leaves the other two of the three rows to the next dues instead of the same schedule three times', () => {
    const queue = [
      period(1, 1, '測試月費', '2026-08-20'),
      period(2, 1, '測試月費', '2026-09-20'),
      period(3, 1, '測試月費', '2026-10-20'),
      period(4, 2, '測試房租', '2026-11-01', { totals: [{ currency: 'TWD', amount: '-18000.0000' }] }),
    ];
    expect(nextDueItems([bill], queue, TODAY).map(i => i.name)).toEqual(['測試月費 · 3 期未入帳', '範例卡', '測試房租 #4']);
  });

  it('counts a period due today with the overdue ones, and keeps a later period of the same schedule as its own row', () => {
    const queue = [
      period(1, 1, '測試月費', '2026-09-24'),
      period(2, 1, '測試月費', TODAY),
      period(3, 1, '測試月費', '2026-11-24'),
    ];
    expect(all(queue).map(i => [i.key, i.name, i.dueText, i.amountText])).toEqual([
      ['sched:1', '測試月費 · 2 期未入帳', '已逾期 30 天', '$780'],
      ['schedule:3', '測試月費 #3', '還有 31 天', '$390'],
    ]);
  });

  it('keeps the single-period name and amount when only one period is due', () => {
    const [row, ...rest] = all([period(5, 2, '測試分期', '2026-10-10', { times: 12 })]);
    expect(rest).toEqual([]);
    expect(row).toMatchObject({ key: 'sched:2', name: '測試分期 #5/12', amountText: '$390', dueText: '已逾期 14 天' });
  });

  it('sums the first currency of the merged periods', () => {
    const usd = { totals: [{ currency: 'USD', amount: '-12.5000' }, { currency: 'TWD', amount: '-30.0000' }] };
    const [row] = all([period(1, 1, '測試訂閱', '2026-09-20', usd), period(2, 1, '測試訂閱', '2026-10-20', usd)]);
    expect(row).toMatchObject({ name: '測試訂閱 · 2 期未入帳', amountText: 'US$25.00' });
  });

  it('has one row per notification schedule task with a due period, with the same id and the same period count', () => {
    const queue = [
      // 1: three overdue.
      period(1, 1, '測試月費', '2026-08-20'),
      period(2, 1, '測試月費', '2026-09-20'),
      period(3, 1, '測試月費', '2026-10-20'),
      // 2: one overdue.
      period(4, 2, '測試分期', '2026-10-10', { times: 12 }),
      // 3: nothing due yet.
      period(5, 3, '測試房租', '2026-11-01'),
      // 4: only a partly posted period (a 金額未入滿 task on the notification page, not a due).
      period(6, 4, '測試水費', '2026-10-05', { status: 'posted', is_partial: true }),
      // 5: two overdue, one today, one later.
      period(7, 5, '測試保費', '2026-08-24'),
      period(8, 5, '測試保費', '2026-09-24'),
      period(9, 5, '測試保費', TODAY),
      period(10, 5, '測試保費', '2026-11-24'),
      // 6: due today only.
      period(11, 6, '測試會費', TODAY),
    ];
    const tasks = scheduleTasks(queue, TODAY);
    const due = tasks.filter(task => task.tier !== 'confirm');
    const merged = all(queue).filter(item => item.key.startsWith('sched:'));

    expect(tasks.map(task => task.id)).toEqual(['sched:1', 'sched:2', 'sched:4', 'sched:5', 'sched:6']);
    expect(merged.map(item => item.key).sort()).toEqual(due.map(task => task.id).sort());
    expect(merged.map(item => item.key)).not.toContain('sched:4');
    for (const task of due) {
      const row = merged.find(item => item.key === task.id)!;
      const count = (task.wake as { count: number }).count;
      // The page's own words for more than one period, so the number shown is the same number.
      expect(count > 1 ? row.name : null).toBe(count > 1 ? task.title : null);
      expect(row.date).toBe(task.sortKey);
    }
    expect(merged.map(item => item.name).sort()).toEqual(['測試保費 · 3 期未入帳', '測試分期 #4/12', '測試會費 #11', '測試月費 · 3 期未入帳'].sort());
    // Periods not due yet are on neither list as a task; here they stay one row each.
    expect(all(queue).filter(item => item.key.startsWith('schedule:')).map(item => item.key)).toEqual(['schedule:5', 'schedule:10']);
  });
});
