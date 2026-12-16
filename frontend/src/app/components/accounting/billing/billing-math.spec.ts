import { describe, expect, it } from 'vitest';

import { makeAccount } from '../testing/fixtures';
import {
  REMINDER_HORIZON_DAYS,
  billBalance,
  billingEvents,
  currentDues,
  reminderDues,
  dueCountdown,
  paymentWindowEnd,
  duePillText,
  payDateOf,
  upcomingDues,
} from './billing-math';
import { calendarFrom } from './business-days';

const card = (overrides: Parameters<typeof makeAccount>[0]) =>
  makeAccount({ is_credit: true, due_rule: null, due_value: null, ...overrides });

describe('billingEvents', () => {
  it('puts the 15th closing and the due day 20 days later in their months', () => {
    const uni = card({ id: 1, name: '玉山 UNI', closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });
    expect(billingEvents([uni], '2026-10')).toEqual([
      { accountId: 1, name: '玉山 UNI', kind: 'due', date: '2026-10-05', period: { start: '2026-08-16', end: '2026-09-15' }, nextClosing: '2026-10-15' },
      { accountId: 1, name: '玉山 UNI', kind: 'closing', date: '2026-10-15', period: { start: '2026-09-16', end: '2026-10-15' }, nextClosing: '2026-11-15' },
    ]);
    // The October statement falls due in November.
    expect(billingEvents([uni], '2026-11')[0]).toEqual({
      accountId: 1,
      name: '玉山 UNI',
      kind: 'due',
      date: '2026-11-04',
      period: { start: '2026-09-16', end: '2026-10-15' },
      nextClosing: '2026-11-15',
    });
  });

  it('puts a fixed day 5 after a 25th closing in the next month', () => {
    const fubon = card({ id: 7, name: '富邦 J卡', closing_day: 25, due_rule: 'fixed_day', due_value: 5 });
    expect(billingEvents([fubon], '2026-10').map(event => [event.kind, event.date, event.period.end])).toEqual([
      ['due', '2026-10-05', '2026-09-25'],
      ['closing', '2026-10-25', '2026-10-25'],
    ]);
  });

  it('carries a days_after_closing due date from December into January', () => {
    const dec = card({ id: 4, closing_day: 20, due_rule: 'days_after_closing', due_value: 15 });
    expect(billingEvents([dec], '2027-01')).toEqual([
      { accountId: 4, name: '錢包', kind: 'due', date: '2027-01-04', period: { start: '2026-11-21', end: '2026-12-20' }, nextClosing: '2027-01-20' },
      { accountId: 4, name: '錢包', kind: 'closing', date: '2027-01-20', period: { start: '2026-12-21', end: '2027-01-20' }, nextClosing: '2027-02-20' },
    ]);
  });

  it('puts a fixed due day equal to the closing day in the next month', () => {
    const same = card({ id: 5, closing_day: 10, due_rule: 'fixed_day', due_value: 10 });
    expect(billingEvents([same], '2026-10').map(event => [event.kind, event.date, event.period.end])).toEqual([
      ['due', '2026-10-10', '2026-09-10'],
      ['closing', '2026-10-10', '2026-10-10'],
    ]);
  });

  it('clamps a 31st closing day to the end of February', () => {
    const late = card({ id: 2, closing_day: 31 });
    expect(billingEvents([late], '2026-02')).toEqual([
      { accountId: 2, name: '錢包', kind: 'closing', date: '2026-02-28', period: { start: '2026-02-01', end: '2026-02-28' }, nextClosing: '2026-03-31' },
    ]);
  });

  it('gives a card without a due rule closing events only', () => {
    const plain = card({ id: 3, closing_day: 10 });
    expect(billingEvents([plain], '2026-10').map(event => event.kind)).toEqual(['closing']);
  });

  it('ignores archived cards and non-credit accounts, with or without a closing day', () => {
    const rule = { closing_day: 15, due_rule: 'days_after_closing' as const, due_value: 20 };
    expect(
      billingEvents(
        [
          card({ id: 1, ...rule, is_archived: true }),
          makeAccount({ id: 2, ...rule, is_credit: false }),
          makeAccount({ id: 3, closing_day: null, due_rule: 'fixed_day', due_value: 5 }),
          card({ id: 4, closing_day: null, due_rule: 'fixed_day', due_value: 5, is_archived: true }),
        ],
        '2026-10',
      ),
    ).toEqual([]);
  });

  describe('combined cards (副卡 with combined_account_id)', () => {
    const rule = { closing_day: 15, due_rule: 'days_after_closing' as const, due_value: 20 };
    const master = card({ id: 10, name: '玉山信用卡', ...rule });
    const child = card({ id: 11, name: '玉山 UNI', ...rule, combined_account_id: 10 });
    const archivedChild = card({ id: 12, ...rule, combined_account_id: 10, is_archived: true });
    const orphan = card({ id: 13, ...rule, combined_account_id: 99 });

    it("roll into the master's events and produce none of their own", () => {
      const events = billingEvents([master, child, orphan], '2026-10');
      expect(events.map(event => [event.accountId, event.kind, event.childIds])).toEqual([
        [10, 'due', [11]],
        [10, 'closing', [11]],
      ]);
      expect(currentDues([master, child, orphan], '2026-10-03').map(event => [event.accountId, event.childIds])).toEqual([
        [10, [11]],
      ]);
      expect(reminderDues([child, orphan], '2026-10-03')).toEqual([]);
    });

    describe('archived (#484): the bank still bills the cycle on the master', () => {
      const ids = (events: { accountId: number; childIds?: number[] }[]) => events.map(event => [event.accountId, event.childIds]);

      it('count when the list holds the archived card', () => {
        expect(ids(currentDues([master, child, archivedChild], '2026-10-03'))).toEqual([[10, [11, 12]]]);
        expect(ids(billingEvents([master, archivedChild], '2026-10'))).toEqual([[10, [12]], [10, [12]]]);
      });

      it('count when only the master names it (the list leaves archived accounts out)', () => {
        const named = { ...master, combined_child_ids: [11, 12] };
        // Listed cards first, in list order; then the ones only the master names. Never twice.
        expect(ids(currentDues([named, child], '2026-10-03'))).toEqual([[10, [11, 12]]]);
        expect(ids(billingEvents([named, child], '2026-10'))).toEqual([[10, [11, 12]], [10, [11, 12]]]);
        expect(ids(reminderDues([{ ...master, combined_child_ids: [12] }], '2026-10-03'))).toEqual([[10, [12]]]);
        expect(ids(upcomingDues([{ ...master, combined_child_ids: [12] }], '2026-10-01'))).toEqual([[10, [12]]]);
      });

      it('keep the listed order ahead of the ids the master names', () => {
        const second = card({ id: 9, ...rule, combined_account_id: 10 });
        const named = { ...master, combined_child_ids: [9, 11, 12] };
        expect(ids(currentDues([named, child, second], '2026-10-03'))).toEqual([[10, [11, 9, 12]]]);
      });

      it('give an archived master no events, whatever it names', () => {
        const archivedMaster = { ...master, is_archived: true, combined_child_ids: [11, 12] };
        expect(currentDues([archivedMaster], '2026-10-03')).toEqual([]);
        expect(billingEvents([archivedMaster, archivedChild], '2026-10')).toEqual([]);
      });

      it('leave a card without combined cards as it was (an empty or absent list adds no field)', () => {
        const solo = card({ id: 30, ...rule, combined_child_ids: [] });
        const older = { ...card({ id: 31, ...rule }), combined_child_ids: undefined };
        expect(currentDues([solo, older], '2026-10-03').map(event => 'childIds' in event)).toEqual([false, false]);
      });
    });

    it('treat a self-referencing combined_account_id as a plain card', () => {
      const self = card({ id: 20, ...rule, combined_account_id: 20 });
      expect(currentDues([self], '2026-10-03').map(event => event.accountId)).toEqual([20]);
    });
  });

  describe('a card whose statement is the calendar month (closing_day null)', () => {
    it('closes on the month end and falls due by a fixed day in the next month', () => {
      const monthly = card({ id: 3, name: '月結卡', closing_day: null, due_rule: 'fixed_day', due_value: 5 });
      expect(billingEvents([monthly], '2026-10')).toEqual([
        {
          accountId: 3, name: '月結卡', kind: 'due', date: '2026-10-05',
          period: { start: '2026-09-01', end: '2026-09-30' }, nextClosing: '2026-10-31',
        },
        {
          accountId: 3, name: '月結卡', kind: 'closing', date: '2026-10-31',
          period: { start: '2026-10-01', end: '2026-10-31' }, nextClosing: '2026-11-30',
        },
      ]);
      // A fixed day past the shorter month's end is still strictly after its closing.
      const late = card({ id: 5, closing_day: null, due_rule: 'fixed_day', due_value: 31 });
      expect(billingEvents([late], '2026-03').filter(event => event.kind === 'due').map(event => event.date)).toEqual([
        '2026-03-31',
      ]);
      expect(billingEvents([late], '2026-03').find(event => event.kind === 'due')!.period.end).toBe('2026-02-28');
    });

    it('counts days_after_closing from the month end', () => {
      const monthly = card({ id: 3, closing_day: null, due_rule: 'days_after_closing', due_value: 15 });
      expect(billingEvents([monthly], '2026-10').map(event => [event.kind, event.date])).toEqual([
        ['due', '2026-10-15'],
        ['closing', '2026-10-31'],
      ]);
    });

    it('is a current statement and a reminder, with a payment window to the next month end', () => {
      const monthly = card({ id: 3, closing_day: null, due_rule: 'fixed_day', due_value: 5 });
      const [due] = currentDues([monthly], '2026-10-03');
      expect(due).toEqual({
        accountId: 3, name: '錢包', kind: 'due', date: '2026-10-05',
        period: { start: '2026-09-01', end: '2026-09-30' }, nextClosing: '2026-10-31',
      });
      expect(reminderDues([monthly], '2026-10-03')).toEqual([due]);
      expect(paymentWindowEnd(due, '2026-10-03')).toBe('2026-10-03');
      expect(paymentWindowEnd(due, '2026-11-02')).toBe('2026-10-30');
      // The month's last day still belongs to the open cycle.
      expect(currentDues([monthly], '2026-10-31')[0].period.end).toBe('2026-09-30');
      expect(currentDues([monthly], '2026-11-01')[0].period.end).toBe('2026-10-31');
    });
  });

  it('lists two cards due on the same day as two events', () => {
    const a = card({ id: 1, name: 'A 卡', closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });
    const b = card({ id: 2, name: 'B 卡', closing_day: 20, due_rule: 'fixed_day', due_value: 5 });
    const due = billingEvents([a, b], '2026-10').filter(event => event.kind === 'due');
    expect(due.map(event => [event.accountId, event.date])).toEqual([
      [1, '2026-10-05'],
      [2, '2026-10-05'],
    ]);
  });
});

describe('upcomingDues', () => {
  const uni = card({ id: 1, name: '玉山 UNI', closing_day: 15, due_rule: 'fixed_day', due_value: 3 });

  it('covers today through six days ahead, crossing into next month', () => {
    expect(upcomingDues([uni], '2026-10-28').map(event => event.date)).toEqual(['2026-11-03']);
    expect(upcomingDues([uni], '2026-11-03').map(event => event.date)).toEqual(['2026-11-03']);
    expect(upcomingDues([uni], '2026-10-27')).toEqual([]);
    expect(upcomingDues([uni], '2026-11-04')).toEqual([]);
  });

  it('keeps a due printed in the previous month whose debit day is still ahead', () => {
    // Closing 10-15 + 16 days = Sat 2026-10-31; weekends-only debit Mon 11-02. Today Sun 11-01 scans Nov + Dec, so the
    // October due must come from the previous month's events.
    const monthEnd = card({ id: 2, name: '月底卡', closing_day: 15, due_rule: 'days_after_closing', due_value: 16 });
    expect(upcomingDues([monthEnd], '2026-11-01')).toMatchObject([{ date: '2026-10-31', payDate: '2026-11-02' }]);
    expect(upcomingDues([monthEnd], '2026-11-02')).toHaveLength(1);
    expect(upcomingDues([monthEnd], '2026-11-03')).toEqual([]);
    // A previous-month due whose debit day has also passed stays out.
    expect(upcomingDues([monthEnd], '2026-11-01').filter(event => event.date === '2026-09-30')).toEqual([]);
  });

  it('never includes closing days', () => {
    expect(upcomingDues([uni], '2026-10-12')).toEqual([]);
  });
});

describe('billBalance', () => {
  it('turns the negative spend into a statement and subtracts the payments', () => {
    expect(billBalance('-12345.0000', ['5000.0000'])).toEqual({ statement: 12345, paid: 5000, remaining: 7345 });
  });

  it('leaves nothing remaining for a zero, refund-heavy or fully paid statement', () => {
    expect(billBalance('0.0000', []).remaining).toBe(0);
    expect(billBalance('300.0000', []).remaining).toBe(-300);
    expect(billBalance('-800.1000', ['500.0500', '300.0500']).remaining).toBe(0);
  });
});

describe('currentDues', () => {
  const uni = card({ id: 1, name: '玉山 UNI', closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });

  it("is the last closed statement's due event, overdue or not", () => {
    expect(currentDues([uni], '2026-10-03')).toEqual([
      { accountId: 1, name: '玉山 UNI', kind: 'due', date: '2026-10-05', period: { start: '2026-08-16', end: '2026-09-15' }, nextClosing: '2026-10-15' },
    ]);
    expect(currentDues([uni], '2026-10-09')[0].date).toBe('2026-10-05');
    // On the closing day the cycle is still open; the day after, the new statement is the current one.
    expect(currentDues([uni], '2026-10-15')[0].date).toBe('2026-10-05');
    expect(currentDues([uni], '2026-10-16')[0].date).toBe('2026-11-04');
  });

  it('skips cards without a due rule, archived cards and non-credit accounts', () => {
    const noRule = card({ id: 2, closing_day: 10 });
    const archived = card({ id: 3, closing_day: 10, due_rule: 'fixed_day', due_value: 1, is_archived: true });
    const wallet = makeAccount({ id: 4, closing_day: 10, due_rule: 'fixed_day', due_value: 1 });
    expect(currentDues([noRule, archived, wallet, uni], '2026-10-03').map(event => event.accountId)).toEqual([1]);
  });

  it('keeps the reminder centre to statements due within 45 days (overdue ones included)', () => {
    expect(REMINDER_HORIZON_DAYS).toBe(45);
    const slow = card({ id: 5, closing_day: 30, due_rule: 'days_after_closing', due_value: 60 });
    const edge = card({ id: 6, closing_day: 30, due_rule: 'days_after_closing', due_value: 48 });
    const overdue = card({ id: 8, closing_day: 28, due_rule: 'days_after_closing', due_value: 3 });
    // 09/30 + 60 = 11/29 (57 days away) is left out; 09/30 + 48 = 11/17 is exactly 45 days away.
    expect(reminderDues([slow, edge, overdue, uni], '2026-10-03').map(event => [event.accountId, event.date])).toEqual([
      [6, '2026-11-17'],
      [8, '2026-10-01'],
      [1, '2026-10-05'],
    ]);
  });
});

describe('due wording', () => {
  it('counts down to the due day and past it', () => {
    expect(dueCountdown('2026-10-08', '2026-10-03')).toBe('還有 5 天');
    expect(dueCountdown('2026-10-05', '2026-10-03')).toBe('還有 2 天');
    expect(dueCountdown('2026-10-04', '2026-10-03')).toBe('明天');
    expect(dueCountdown('2026-10-03', '2026-10-03')).toBe('今天');
    expect(dueCountdown('2026-10-01', '2026-10-03')).toBe('已逾期 2 天');
  });

  it('labels the accounts-list pill', () => {
    expect(duePillText('2026-11-04', '2026-10-03')).toBe('11/04 繳費截止');
    expect(duePillText('2026-10-05', '2026-10-03')).toBe('10/05 繳費截止');
    expect(duePillText('2026-10-04', '2026-10-03')).toBe('明天繳費截止');
    expect(duePillText('2026-10-03', '2026-10-03')).toBe('今天繳費截止');
    expect(duePillText('2026-10-02', '2026-10-03')).toBe('已逾期');
  });
});

describe('paymentWindowEnd', () => {
  const event = {
    accountId: 1, name: '玉山 UNI', kind: 'due' as const, date: '2026-10-05',
    period: { start: '2026-08-16', end: '2026-09-15' }, nextClosing: '2026-10-15',
  };

  it('runs to the day before the next closing, capped at today', () => {
    expect(paymentWindowEnd(event, '2026-10-03')).toBe('2026-10-03');
    // Past the due date a late payment still counts, until the next statement closes.
    expect(paymentWindowEnd(event, '2026-10-09')).toBe('2026-10-09');
    expect(paymentWindowEnd(event, '2026-10-20')).toBe('2026-10-14');
  });

  it('reaches the due date when it falls after the next closing', () => {
    const slow = { ...event, date: '2026-11-10' };
    expect(paymentWindowEnd(slow, '2026-12-01')).toBe('2026-11-10');
    expect(paymentWindowEnd(slow, '2026-10-20')).toBe('2026-10-20');
  });

  it('never ends before the closing date (a statement not yet closed)', () => {
    expect(paymentWindowEnd(event, '2026-09-01')).toBe('2026-09-15');
  });
});

describe('payDate (#197)', () => {
  const OCT_2026 = calendarFrom({ holidays: ['2026-10-09', '2026-10-26'], workdays: [], last_known_day: '2027-12-31' });
  // Closes the 6th, due 18 days later: the September statement falls due Sat 2026-10-24.
  const hsbc = card({ id: 94, name: 'HSBC', closing_day: 6, due_rule: 'days_after_closing', due_value: 18 });

  it('is absent when the due date is a business day', () => {
    const uni = card({ id: 1, name: '玉山 UNI', closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });
    // Today 2026-10-10: the last closed cycle ends 09-15 and falls due Mon 2026-10-05.
    const [due] = currentDues([uni], '2026-10-10', OCT_2026);
    expect(due.date).toBe('2026-10-05');
    expect(due.payDate).toBeUndefined();
    expect(payDateOf(due)).toBe('2026-10-05');
  });

  it('moves a weekend due date to the next business day, over a holiday when the calendar lists one', () => {
    const [due] = currentDues([hsbc], '2026-10-26', OCT_2026);
    expect(due).toMatchObject({ date: '2026-10-24', payDate: '2026-10-27' });
    expect(payDateOf(due)).toBe('2026-10-27');
    // Without the calendar only the weekend shifts.
    expect(currentDues([hsbc], '2026-10-26')[0].payDate).toBe('2026-10-26');
    // The same statement as a month event and as a reminder carries the same debit day.
    expect(billingEvents([hsbc], '2026-10', OCT_2026).find(event => event.kind === 'due')).toMatchObject({ date: '2026-10-24', payDate: '2026-10-27' });
    expect(reminderDues([hsbc], '2026-10-26', OCT_2026)[0].payDate).toBe('2026-10-27');
    // The 近 7 天 window is on the debit day: 10-20..10-26 misses the Tue 10-27 debit, 10-21..10-27 has it.
    expect(upcomingDues([hsbc], '2026-10-20', OCT_2026)).toHaveLength(0);
    expect(upcomingDues([hsbc], '2026-10-21', OCT_2026)[0]).toMatchObject({ date: '2026-10-24', payDate: '2026-10-27' });
    // Sun 10-25: the printed due date has passed but the debit (Tue 10-27) is ahead, so the 近 7 天 banner keeps it.
    expect(upcomingDues([hsbc], '2026-10-25', OCT_2026)).toHaveLength(1);
    expect(upcomingDues([hsbc], '2026-10-28', OCT_2026)).toHaveLength(0);
  });

  it('counts the countdown and the pill to the debit day', () => {
    expect(dueCountdown('2026-10-27', '2026-10-26')).toBe('明天');
    expect(duePillText('2026-10-27', '2026-10-26')).toBe('明天繳費截止');
    expect(dueCountdown('2026-10-27', '2026-10-28')).toBe('已逾期 1 天');
  });

  it('extends the payment window to the debit day when it falls after the next closing\'s eve', () => {
    const event = { date: '2026-11-05', payDate: '2026-11-09', period: { start: '2026-10-07', end: '2026-11-06' }, nextClosing: '2026-11-06' };
    expect(paymentWindowEnd(event, '2026-11-20')).toBe('2026-11-09');
    expect(paymentWindowEnd({ ...event, payDate: undefined }, '2026-11-20')).toBe('2026-11-06');
  });
});
