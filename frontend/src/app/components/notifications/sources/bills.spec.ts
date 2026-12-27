import { BillState } from '../../accounting/billing/billing.service';
import { BillingEvent } from '../../accounting/billing/billing-math';
import { BILL_TRACKING_DAYS, billTasks } from './bills';

const TODAY = '2026-10-24';

function due(overrides: Partial<BillingEvent> = {}): BillingEvent {
  return {
    accountId: 11,
    name: '測試銀行卡',
    kind: 'due',
    date: '2026-10-20',
    period: { start: '2026-09-01', end: '2026-09-30' },
    nextClosing: '2026-10-31',
    ...overrides,
  };
}

function state(overrides: Partial<BillState> = {}): BillState {
  return {
    accountId: 11,
    name: '測試銀行卡',
    period: { start: '2026-09-01', end: '2026-09-30' },
    due: '2026-10-20',
    payDate: '2026-10-20',
    currency: 'TWD',
    statement: 16639,
    paid: 0,
    remaining: 16639,
    estimated: false,
    ...overrides,
  };
}

function run(event: BillingEvent, bill: BillState | null) {
  return billTasks({ dues: [event], bill: () => bill, today: TODAY });
}

describe('billTasks', () => {
  it('tracks a week', () => expect(BILL_TRACKING_DAYS).toBe(7));

  it.each([
    ['2026-10-20', 'overdue', '10/20 截止 · 逾期 4 天'],
    ['2026-10-24', 'today', '今天截止'],
    ['2026-10-25', 'tracking', '10/25 截止'],
    ['2026-10-31', 'tracking', '10/31 截止'],
  ])('payDate %s → %s', (payDate, tier, when) => {
    const [t, ...rest] = run(due({ date: payDate }), state({ due: '2026-10-20', payDate }));
    expect(rest).toEqual([]);
    expect(t).toMatchObject({
      id: 'bill:11:2026-10-20',
      from: 'bills',
      source: 'ledger',
      icon: 'pi-credit-card',
      tier,
      when,
      title: '測試銀行卡帳單',
      amount: '$16,639',
      progress: null,
      secondary: [],
      primary: { label: '記繳款', route: '/accounting/accounts/11' },
      sortKey: payDate,
    });
  });

  it('a bill due in 8 days is absent', () => {
    expect(run(due(), state({ payDate: '2026-11-01' }))).toEqual([]);
  });

  it('a paid bill (remaining 0) and an unresolved bill (null) are absent', () => {
    expect(run(due(), state({ paid: 16639, remaining: 0 }))).toEqual([]);
    expect(run(due(), null)).toEqual([]);
  });

  it('tiers by the debit day, keeps the printed due date in the id', () => {
    const [t] = run(due({ date: '2026-10-24' }), state({ due: '2026-10-24', payDate: '2026-10-26' }));
    expect(t.tier).toBe('tracking');
    expect(t.id).toBe('bill:11:2026-10-24');
    expect(t.when).toBe('10/26 截止');
  });

  it('meta never repeats the row amount: nothing paid gives no meta in every tier; a different figure is kept', () => {
    expect(run(due(), state())[0]).toMatchObject({ meta: null, amount: '$16,639', when: '10/20 截止 · 逾期 4 天' });
    expect(run(due({ date: '2026-10-24' }), state({ due: '2026-10-24', payDate: '2026-10-24' }))[0]).toMatchObject({ tier: 'today', meta: null, amount: '$16,639' });
    expect(run(due({ date: '2026-10-26' }), state({ due: '2026-10-26', payDate: '2026-10-26' }))[0]).toMatchObject({ tier: 'tracking', meta: null, amount: '$16,639' });
    expect(run(due(), state({ paid: 5000, remaining: 11639 }))[0]).toMatchObject({
      meta: '帳單 $16,639 · 已繳 $5,000',
      amount: '$11,639',
    });
  });

  it('wake values are the remaining amount and the debit day', () => {
    expect(run(due(), state())[0].wake).toEqual({ amount: '16639', due: '2026-10-20' });
    expect(run(due(), state({ remaining: 100 }))[0].wake).toEqual({ amount: '100', due: '2026-10-20' });
    expect(run(due(), state({ payDate: '2026-10-22' }))[0].wake).toEqual({ amount: '16639', due: '2026-10-22' });
  });

  it('skips closing events', () => {
    expect(billTasks({ dues: [due({ kind: 'closing' })], bill: () => state(), today: TODAY })).toEqual([]);
  });

  it('two cards give two distinct ids', () => {
    const b = due({ accountId: 12, name: '測試銀行卡乙' });
    const tasks = billTasks({
      dues: [due(), b],
      bill: (e) => state({ accountId: e.accountId, name: e.name }),
      today: TODAY,
    });
    expect(tasks.map((t) => t.id)).toEqual(['bill:11:2026-10-20', 'bill:12:2026-10-20']);
  });

  it('the tracking window crosses a year end', () => {
    const [t] = billTasks({ dues: [due()], bill: () => state({ payDate: '2027-01-02' }), today: '2026-12-28' });
    expect(t).toMatchObject({ tier: 'tracking', when: '01/02 截止' });
    expect(billTasks({ dues: [due()], bill: () => state({ payDate: '2027-01-05' }), today: '2026-12-28' })).toEqual([]);
    const [o] = billTasks({ dues: [due()], bill: () => state({ payDate: '2026-12-30' }), today: '2027-01-02' });
    expect(o.when).toBe('12/30 截止 · 逾期 3 天');
  });

  it('a foreign-currency card shows its currency in the amount text', () => {
    const [t] = run(due(), state({ currency: 'USD', statement: 120.5, paid: 20.5, remaining: 100 }));
    expect(t.amount).toBe('US$100.00');
    expect(t.meta).toBe('帳單 US$120.50 · 已繳 US$20.50');
  });

  it('an estimated bill always prints its statement figure with the 估算 mark', () => {
    expect(run(due(), state({ estimated: true }))[0]).toMatchObject({ meta: '帳單 $16,639（估算）', amount: '$16,639' });
    expect(run(due(), state({ estimated: true, paid: 5000, remaining: 11639 }))[0].meta).toBe('帳單 $16,639（估算） · 已繳 $5,000');
    // The mark is not part of what wakes a snoozed bill.
    expect(run(due(), state({ estimated: true }))[0].wake).toEqual(run(due(), state())[0].wake);
  });

  it('a bill whose statement equals the row amount but with something paid keeps only the paid figure', () => {
    expect(run(due(), state({ paid: 100, remaining: 16639 }))[0].meta).toBe('已繳 $100');
  });

  it('float noise formats cleanly', () => {
    const [t] = run(due(), state({ statement: 0.1 + 0.2, paid: 0, remaining: 0.1 + 0.2, currency: 'USD' }));
    expect(t.amount).toBe('US$0.30');
  });

  it('a bill auto-pay will pay is tracked, not a to-do: 今天自動扣繳 / MM/DD 自動扣繳 (E3b)', () => {
    const today = billTasks({ dues: [due({ date: TODAY })], bill: () => state({ payDate: TODAY }), today: TODAY, autoPay: () => true });
    expect(today[0]).toMatchObject({ tier: 'tracking', when: '今天自動扣繳' });
    const later = billTasks({
      dues: [due({ date: '2026-10-26' })],
      bill: () => state({ payDate: '2026-10-26' }),
      today: TODAY,
      autoPay: () => true,
    });
    expect(later[0]).toMatchObject({ tier: 'tracking', when: '10/26 自動扣繳' });
    const plain = billTasks({ dues: [due({ date: TODAY })], bill: () => state({ payDate: TODAY }), today: TODAY, autoPay: () => false });
    expect(plain[0]).toMatchObject({ tier: 'today', when: '今天截止' });
  });

  it('autoPay is asked with the event and its state', () => {
    const seen: unknown[] = [];
    const event = due({ date: TODAY });
    const bill = state({ payDate: TODAY });
    billTasks({ dues: [event], bill: () => bill, today: TODAY, autoPay: (e, b) => (seen.push([e, b]), false) });
    expect(seen).toEqual([[event, bill]]);
  });
});
