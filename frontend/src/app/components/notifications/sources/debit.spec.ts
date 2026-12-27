import { LedgerAccount } from '../../../models/accounting.model';
import { BillingEvent } from '../../accounting/billing/billing-math';
import { BillState } from '../../accounting/billing/billing.service';
import { makeAccount } from '../../accounting/testing/fixtures';
import { NotifTask } from '../notif-task';
import { debitTasks } from './debit';

/** Today in this spec: Sunday 2026-12-27. Every name and amount is invented. */
const TODAY = '2026-12-27';
const PERIOD = { start: '2026-11-11', end: '2026-12-10' };

/** The debit account 測試活存 (id 3): 20,000 unless overridden. */
function bank(overrides: Partial<LedgerAccount> = {}): LedgerAccount {
  return makeAccount({ id: 3, name: '測試活存', balance: '20000.0000', ...overrides });
}

/** A card debited from account 3 unless overridden. */
function card(id: number, name: string, overrides: Partial<LedgerAccount> = {}): LedgerAccount {
  return makeAccount({ id, name, is_credit: true, balance: '-1.0000', auto_pay_account_id: 3, ...overrides });
}

/** A card's bill: nothing paid, a bank statement total, debit day = the due date unless overridden. */
interface Bill {
  readonly card: LedgerAccount;
  readonly payDate: string;
  readonly statement: number;
  readonly paid?: number;
  readonly estimated?: boolean;
  readonly currency?: string;
  /** False: the bill is unread or cannot be computed. */
  readonly resolved?: boolean;
}

function run(accounts: LedgerAccount[], bills: Bill[], today = TODAY): NotifTask[] {
  const dues: BillingEvent[] = bills.map(bill => ({
    accountId: bill.card.id, name: bill.card.name, kind: 'due', date: bill.payDate, period: PERIOD, nextClosing: '2027-01-10',
  }));
  const states = new Map<number, BillState | null>(
    bills.map(bill => {
      const paid = bill.paid ?? 0;
      const state: BillState = {
        accountId: bill.card.id, name: bill.card.name, period: PERIOD, due: bill.payDate, payDate: bill.payDate,
        currency: bill.currency ?? bill.card.currency, statement: bill.statement, paid,
        remaining: Math.round((bill.statement - paid) * 10_000) / 10_000, estimated: bill.estimated ?? false,
      };
      return [bill.card.id, bill.resolved === false ? null : state];
    }),
  );
  return debitTasks({ accounts, dues, bill: event => states.get(event.accountId) ?? null, today });
}

const A = card(11, '甲卡');
const B = card(12, '乙卡');
const C = card(13, '丙卡');
const lines = (tasks: NotifTask[]) => tasks.map(task => [task.id, task.when, task.meta]);

describe('debitTasks', () => {
  describe('one card', () => {
    it('a balance below the bill: one 今天 task with the gap, both figures, the card and both links', () => {
      expect(run([bank(), A], [{ card: A, payDate: '2026-12-29', statement: 32000 }])).toEqual([
        {
          id: 'debit:3',
          source: 'ledger',
          from: 'bills',
          tier: 'today',
          icon: 'pi-wallet',
          title: '測試活存 餘額不夠扣款',
          when: '12/29 扣款 · 差 $12,000',
          meta: '餘額 $20,000 · 要扣 $32,000 · 甲卡',
          amount: null,
          progress: null,
          primary: { label: '查看帳戶', route: '/accounting/accounts/3' },
          secondary: [{ label: '查看帳單', route: '/accounting/accounts/11' }],
          sortKey: '2026-12-29',
          wake: { amount: '32000', due: '2026-12-29' },
        },
      ]);
    });

    it('a balance that covers the bill: no task', () => {
      expect(run([bank({ balance: '50000.0000' }), A], [{ card: A, payDate: '2026-12-29', statement: 32000 }])).toEqual([]);
    });

    it.each([
      ['31999.9999', 1],
      ['32000.0000', 0],
      ['32000.0001', 0],
    ])('balance %s against a bill of 32,000 → %i task (strictly below only, one unit of 0.0001 decides)', (balance, count) => {
      expect(run([bank({ balance }), A], [{ card: A, payDate: '2026-12-29', statement: 32000 }])).toHaveLength(count);
    });

    it('a bill one unit above the balance alerts: amounts are compared in exact units, not as floats', () => {
      // 0.1 + 0.2 is 0.30000000000000004 as a float; as units it is exactly 0.3.
      const usd = card(11, '甲卡', { currency: 'USD' });
      const usdBank = (balance: string) => bank({ currency: 'USD', balance });
      const bill = { card: usd, payDate: '2026-12-29', statement: 0.1 + 0.2 };
      expect(run([usdBank('0.3000'), usd], [bill])).toEqual([]);
      expect(lines(run([usdBank('0.2900'), usd], [bill]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 US$0.01', '餘額 US$0.29 · 要扣 US$0.3 · 甲卡'],
      ]);
      expect(run([usdBank('0.2999'), usd], [bill])).toHaveLength(1);
    });

    it('partly paid: only what is left counts', () => {
      const bill = { card: A, payDate: '2026-12-29', statement: 32000, paid: 20000 };
      expect(run([bank({ balance: '15000.0000' }), A], [bill])).toEqual([]);
      expect(lines(run([bank({ balance: '10000.0000' }), A], [bill]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 $2,000', '餘額 $10,000 · 要扣 $12,000 · 甲卡'],
      ]);
    });

    it('a paid or credit-heavy bill: no task', () => {
      expect(run([bank({ balance: '0.0000' }), A], [{ card: A, payDate: '2026-12-29', statement: 32000, paid: 32000 }])).toEqual([]);
      expect(run([bank({ balance: '0.0000' }), A], [{ card: A, payDate: '2026-12-29', statement: -500 }])).toEqual([]);
      // Less than one unit of 0.0001 left (float noise): nothing to pay.
      expect(run([bank({ balance: '-1.0000' }), A], [{ card: A, payDate: '2026-12-29', statement: 0.00004 }])).toEqual([]);
    });

    it('an estimated bill counts, its amount marked （估算）', () => {
      expect(lines(run([bank(), A], [{ card: A, payDate: '2026-12-29', statement: 28000, estimated: true }]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 $8,000', '餘額 $20,000 · 要扣 $28,000（估算） · 甲卡'],
      ]);
    });

    it('an overdrawn account: the gap is the bill plus the overdraft', () => {
      expect(lines(run([bank({ balance: '-500.0000' }), A], [{ card: A, payDate: '2026-12-29', statement: 1000 }]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 $1,500', '餘額 −$500 · 要扣 $1,000 · 甲卡'],
      ]);
    });
  });

  describe('the debit day', () => {
    const short = (payDate: string) => run([bank(), A], [{ card: A, payDate, statement: 32000 }]);

    it('today (day 0): the row reads 今天扣款', () => {
      expect(lines(short('2026-12-27'))).toEqual([['debit:3', '今天扣款 · 差 $12,000', '餘額 $20,000 · 要扣 $32,000 · 甲卡']]);
    });

    it('three days ahead (day 3) still counts', () => {
      expect(lines(short('2026-12-30'))).toEqual([['debit:3', '12/30 扣款 · 差 $12,000', '餘額 $20,000 · 要扣 $32,000 · 甲卡']]);
    });

    it('four days ahead (day 4): not yet', () => {
      expect(short('2026-12-31')).toEqual([]);
    });

    it('after the debit day the task is gone', () => {
      expect(short('2026-12-26')).toEqual([]);
    });

    it('the window follows today across a month end', () => {
      expect(run([bank(), A], [{ card: A, payDate: '2027-01-02', statement: 32000 }], '2026-12-30')).toHaveLength(1);
      expect(run([bank(), A], [{ card: A, payDate: '2027-01-03', statement: 32000 }], '2026-12-30')).toEqual([]);
    });
  });

  describe('several cards on one debit account', () => {
    it('two bills inside the window are summed: one task, the earliest debit day, each card with its amount', () => {
      const tasks = run(
        [bank({ balance: '30000.0000' }), A, B],
        [{ card: B, payDate: '2026-12-30', statement: 15000 }, { card: A, payDate: '2026-12-29', statement: 20000 }],
      );
      expect(lines(tasks)).toEqual([['debit:3', '12/29 扣款 · 差 $5,000', '餘額 $30,000 · 要扣 $35,000 · 乙卡 $15,000、甲卡 $20,000']]);
      expect(tasks[0].secondary).toEqual([]);
      expect(tasks[0].sortKey).toBe('2026-12-29');
      expect(tasks[0].wake).toEqual({ amount: '35000', due: '2026-12-29' });
    });

    it('each bill alone is covered, the sum is not: still a task', () => {
      const tasks = run(
        [bank({ balance: '30000.0000' }), A, B],
        [{ card: A, payDate: '2026-12-27', statement: 20000 }, { card: B, payDate: '2026-12-30', statement: 15000 }],
      );
      expect(lines(tasks)).toEqual([['debit:3', '今天扣款 · 差 $5,000', '餘額 $30,000 · 要扣 $35,000 · 甲卡 $20,000、乙卡 $15,000']]);
    });

    it('three bills are summed; the estimated one carries the mark, the total does not', () => {
      const tasks = run(
        [bank({ balance: '40000.0000' }), A, B, C],
        [
          { card: A, payDate: '2026-12-28', statement: 20000 },
          { card: B, payDate: '2026-12-29', statement: 15000, estimated: true },
          { card: C, payDate: '2026-12-30', statement: 6001 },
        ],
      );
      expect(lines(tasks)).toEqual([
        ['debit:3', '12/28 扣款 · 差 $1,001', '餘額 $40,000 · 要扣 $41,001 · 甲卡 $20,000、乙卡 $15,000（估算）、丙卡 $6,001'],
      ]);
    });

    it('a bill outside the window, an unreadable one and a paid one are left out of the sum', () => {
      const tasks = run(
        [bank({ balance: '10000.0000' }), A, B, C, card(14, '丁卡')],
        [
          { card: A, payDate: '2026-12-29', statement: 12000 },
          { card: B, payDate: '2026-12-31', statement: 90000 },
          { card: C, payDate: '2026-12-29', statement: 90000, resolved: false },
          { card: card(14, '丁卡'), payDate: '2026-12-29', statement: 90000, paid: 90000 },
        ],
      );
      expect(lines(tasks)).toEqual([['debit:3', '12/29 扣款 · 差 $2,000', '餘額 $10,000 · 要扣 $12,000 · 甲卡']]);
      expect(tasks[0].secondary).toEqual([{ label: '查看帳單', route: '/accounting/accounts/11' }]);
    });

    it('two debit accounts: one task each, in account-list order', () => {
      const other = bank({ id: 4, name: '測試薪轉', balance: '100.0000' });
      const onOther = card(12, '乙卡', { auto_pay_account_id: 4 });
      const tasks = run(
        [other, bank(), A, onOther],
        [{ card: A, payDate: '2026-12-28', statement: 32000 }, { card: onOther, payDate: '2026-12-30', statement: 500 }],
      );
      expect(tasks.map(task => [task.id, task.title, task.when])).toEqual([
        ['debit:4', '測試薪轉 餘額不夠扣款', '12/30 扣款 · 差 $400'],
        ['debit:3', '測試活存 餘額不夠扣款', '12/28 扣款 · 差 $12,000'],
      ]);
    });
  });

  describe('never', () => {
    const bill = (owner: LedgerAccount, overrides: Partial<Bill> = {}): Bill => ({ card: owner, payDate: '2026-12-29', statement: 32000, ...overrides });

    it('a card without a debit account', () => {
      const unlinked = card(11, '甲卡', { auto_pay_account_id: null });
      expect(run([bank(), unlinked], [bill(unlinked)])).toEqual([]);
    });

    it('a bill that is unread or cannot be computed (amount unknown)', () => {
      expect(run([bank(), A], [bill(A, { resolved: false })])).toEqual([]);
    });

    it('a debit account that is not in the list (archived accounts are left out of it)', () => {
      expect(run([A], [bill(A)])).toEqual([]);
    });

    it.each<[string, Partial<LedgerAccount>]>([
      ['archived', { is_archived: true }],
      ['valuation-backed', { balance_kind: 'valuation' }],
      ['valuation-backed without a figure', { balance_kind: 'valuation', balance: null }],
      ['a credit account', { is_credit: true }],
      ['without a readable balance', { balance: null }],
      ['with a malformed balance', { balance: 'n/a' }],
    ])('a debit account that is %s', (_label, overrides) => {
      expect(run([bank(overrides), A], [bill(A)])).toEqual([]);
    });

    it('a card in another currency than its debit account: nothing is converted', () => {
      const usd = card(11, '甲卡', { currency: 'USD' });
      expect(run([bank(), usd], [bill(usd)])).toEqual([]);
      // The same when only the bill's own currency differs (a master billed in another currency).
      expect(run([bank(), A], [bill(A, { currency: 'USD' })])).toEqual([]);
    });

    it('a card that is not in the list', () => {
      expect(run([bank()], [bill(A)])).toEqual([]);
    });

    it('a closing event', () => {
      const state: BillState = {
        accountId: 11, name: '甲卡', period: PERIOD, due: '2026-12-29', payDate: '2026-12-29', currency: 'TWD',
        statement: 32000, paid: 0, remaining: 32000, estimated: false,
      };
      const closing: BillingEvent = { accountId: 11, name: '甲卡', kind: 'closing', date: '2026-12-29', period: PERIOD, nextClosing: '2027-01-10' };
      expect(debitTasks({ accounts: [bank(), A], dues: [closing], bill: () => state, today: TODAY })).toEqual([]);
    });
  });

  it('a foreign card on an account of the same currency is compared in that currency', () => {
    const usdBank = bank({ currency: 'USD', balance: '120.5000' });
    const usd = card(11, '甲卡', { currency: 'USD' });
    expect(lines(run([usdBank, usd], [{ card: usd, payDate: '2026-12-29', statement: 200.75 }]))).toEqual([
      ['debit:3', '12/29 扣款 · 差 US$80.25', '餘額 US$120.5 · 要扣 US$200.75 · 甲卡'],
    ]);
  });

  describe('the snooze wake values', () => {
    const wake = (accounts: LedgerAccount[], bills: Bill[]) => run(accounts, bills)[0].wake;
    const base = wake([bank(), A], [{ card: A, payDate: '2026-12-29', statement: 32000 }]);

    it('a balance that only moves leaves them unchanged', () => {
      expect(wake([bank({ balance: '900.0000' }), A], [{ card: A, payDate: '2026-12-29', statement: 32000 }])).toEqual(base);
    });

    it('a new total or another earliest debit day changes them', () => {
      expect(wake([bank(), A], [{ card: A, payDate: '2026-12-29', statement: 33000 }])).toEqual({ amount: '33000', due: '2026-12-29' });
      expect(wake([bank(), A], [{ card: A, payDate: '2026-12-28', statement: 32000 }])).toEqual({ amount: '32000', due: '2026-12-28' });
      expect(
        wake([bank(), A, B], [{ card: A, payDate: '2026-12-29', statement: 32000 }, { card: B, payDate: '2026-12-28', statement: 10 }]),
      ).toEqual({ amount: '32010', due: '2026-12-28' });
    });
  });
});
