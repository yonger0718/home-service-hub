import { LedgerAccount } from '../../../models/accounting.model';
import { BillingEvent } from '../../accounting/billing/billing-math';
import { BillState } from '../../accounting/billing/billing.service';
import { makeAccount } from '../../accounting/testing/fixtures';
import { NotifTask } from '../notif-task';
import { snoozeEntry, wakes } from '../snooze';
import { formatMoney } from '../../accounting/format';
import { debitMoney, debitTasks } from './debit';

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
          wake: { count: 12000, members: ['card:11'] },
        },
      ]);
    });

    it('a balance that covers the bill: no task', () => {
      expect(run([bank({ balance: '50000.0000' }), A], [{ card: A, payDate: '2026-12-29', statement: 32000 }])).toEqual([]);
    });

    it.each([
      ['31999.0001', 0, null],
      ['31999.0000', 1, '12/29 扣款 · 差 $1'],
      ['31998.6000', 1, '12/29 扣款 · 差 $1'],
      ['31998.5000', 1, '12/29 扣款 · 差 $2'],
      ['31999.4000', 0, null],
      ['31999.9999', 0, null],
      ['32000.0000', 0, null],
      ['32000.0001', 0, null],
    ])('TWD balance %s against a bill of 32,000 → %i task (a shortfall under one dollar is no task; 差 never reads $0)', (balance, count, when) => {
      const tasks = run([bank({ balance }), A], [{ card: A, payDate: '2026-12-29', statement: 32000 }]);
      expect(tasks).toHaveLength(count);
      expect(tasks[0]?.when ?? null).toBe(when);
    });

    it('TWD amounts are whole dollars, rounded as everywhere else', () => {
      expect(lines(run([bank({ balance: '19999.5000' }), A], [{ card: A, payDate: '2026-12-29', statement: 32000.4 }]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 $12,001', '餘額 $20,000 · 要扣 $32,000 · 甲卡'],
      ]);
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
      expect(tasks[0].wake).toEqual({ count: 5000, members: ['card:12', 'card:11'] });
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

  describe('a USD debit account with USD cards', () => {
    const usdBank = (balance: string) => bank({ name: '測試美元戶', currency: 'USD', balance });
    const X = card(11, '甲卡', { currency: 'USD' });
    const Y = card(12, '乙卡', { currency: 'USD' });

    it('a shortfall with cents: two decimals and the US$ mark on every amount', () => {
      expect(run([usdBank('120.5000'), X], [{ card: X, payDate: '2026-12-29', statement: 121.27 }])).toMatchObject([
        { id: 'debit:3', title: '測試美元戶 餘額不夠扣款', when: '12/29 扣款 · 差 US$0.77', meta: '餘額 US$120.50 · 要扣 US$121.27 · 甲卡' },
      ]);
      expect(lines(run([usdBank('1120.5000'), X], [{ card: X, payDate: '2026-12-29', statement: 2200.75 }]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 US$1,080.25', '餘額 US$1,120.50 · 要扣 US$2,200.75 · 甲卡'],
      ]);
    });

    it.each([
      ['0.2960', 0, null],
      ['0.2901', 0, null],
      ['0.2900', 1, '12/29 扣款 · 差 US$0.01'],
      ['0.2849', 1, '12/29 扣款 · 差 US$0.02'],
      ['0.3000', 0, null],
    ])('USD balance %s against a bill of 0.30 → %i task (a shortfall under one cent is no task; 差 never reads US$0.00)', (balance, count, when) => {
      // 0.1 + 0.2 is 0.30000000000000004 as a float; as units it is exactly 0.3.
      const tasks = run([usdBank(balance), X], [{ card: X, payDate: '2026-12-29', statement: 0.1 + 0.2 }]);
      expect(tasks).toHaveLength(count);
      expect(tasks[0]?.when ?? null).toBe(when);
      if (count) expect(tasks[0].meta).toMatch(/要扣 US\$0\.30 · 甲卡$/);
    });

    it('two USD cards are summed; the estimated one carries the mark', () => {
      const tasks = run(
        [usdBank('300.0000'), X, Y],
        [{ card: X, payDate: '2026-12-29', statement: 250.4 }, { card: Y, payDate: '2026-12-30', statement: 80.15, estimated: true }],
      );
      expect(lines(tasks)).toEqual([
        ['debit:3', '12/29 扣款 · 差 US$30.55', '餘額 US$300.00 · 要扣 US$330.55 · 甲卡 US$250.40、乙卡 US$80.15（估算）'],
      ]);
      expect(tasks[0].wake).toEqual({ count: 3055, members: ['card:11', 'card:12'] });
    });

    it('an overdrawn USD account keeps its minus sign', () => {
      expect(lines(run([usdBank('-5.5000'), X], [{ card: X, payDate: '2026-12-29', statement: 10 }]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 US$15.50', '餘額 −US$5.50 · 要扣 US$10.00 · 甲卡'],
      ]);
    });

    it('a JPY account is shown in whole yen', () => {
      const jpy = card(11, '甲卡', { currency: 'JPY' });
      expect(lines(run([bank({ currency: 'JPY', balance: '1000.0000' }), jpy], [{ card: jpy, payDate: '2026-12-29', statement: 5390 }]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 ¥4,390', '餘額 ¥1,000 · 要扣 ¥5,390 · 甲卡'],
      ]);
    });
  });

  describe('the amount text is exact, and is the text formatMoney writes', () => {
    it('keeps every cent of a 16-digit shortfall (a float would print …000.02)', () => {
      const X = card(11, '甲卡', { currency: 'USD' });
      const usd = bank({ name: '測試美元戶', currency: 'USD', balance: '-79999999999999.0100' });
      expect(lines(run([usd, X], [{ card: X, payDate: '2026-12-29', statement: 1 }]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 US$80,000,000,000,000.01', '餘額 −US$79,999,999,999,999.01 · 要扣 US$1.00 · 甲卡'],
      ]);
    });

    it('keeps every dollar of a TWD shortfall past what a float can count', () => {
      // 9,007,199,254,740,993 is 2^53 + 1: a float holds …992 or …994, not …993.
      const twd = bank({ balance: '-9007199254740992.0000' });
      expect(lines(run([twd, A], [{ card: A, payDate: '2026-12-29', statement: 1 }]))).toEqual([
        ['debit:3', '12/29 扣款 · 差 $9,007,199,254,740,993', '餘額 −$9,007,199,254,740,992 · 要扣 $1 · 甲卡'],
      ]);
    });

    /** Units of 0.0001 as the decimal string the API would send (`-12.3450`). */
    const decimal = (units: bigint): string => {
      const magnitude = (units < 0n ? -units : units).toString().padStart(5, '0');
      return `${units < 0n ? '-' : ''}${magnitude.slice(0, -4)}.${magnitude.slice(-4)}`;
    };
    const ORDINARY = [
      0n, 1n, -1n, 40n, -40n, 49n, 50n, -50n, 51n, 4_999n, 5_000n, -5_000n, 5_001n, 7_700n, -7_700n, 10_000n, -10_000n, 25_000n, -25_000n,
      123_450n, -123_450n, 123_449n, 123_451n, 1_205_000n, -801_500n, 3_000_000n, 12_345_000n, -12_345_000n, 9_999_950n, 9_999_949n,
      320_000_000n, -320_000_000n, 12_345_678_900n, -12_345_678_950n, 999_999_999_999n,
    ];

    it.each(['TWD', 'JPY', 'USD', 'EUR', 'XYZ'])('%s: equals formatMoney for ordinary values (sign, zero, half-way cases)', currency => {
      for (const units of ORDINARY) {
        expect([decimal(units), debitMoney(units, currency)]).toEqual([decimal(units), formatMoney(decimal(units), currency)]);
      }
    });
  });

  describe('the snooze wake rule (with `wakes` of snooze.ts)', () => {
    /** Mid-day of `iso`; the snooze below runs far past every date used here. */
    const at = (iso: string) => new Date(`${iso}T12:00:00`);
    const UNTIL = new Date('2027-01-10T09:00:00');
    const bill = (owner: LedgerAccount, statement: number, payDate = '2026-12-29'): Bill => ({ card: owner, payDate, statement });
    const one = (accounts: LedgerAccount[], bills: Bill[], today = TODAY) => {
      const tasks = run(accounts, bills, today);
      expect(tasks).toHaveLength(1);
      return tasks[0];
    };
    /** Snoozed as [`accounts`, `bills`] looked on `today`; does the task as it looks later (`then`, on `thenDay`) wake? */
    const wakesLater = (was: NotifTask, then: NotifTask, thenDay = TODAY) => wakes(snoozeEntry(was, UNTIL), then, at(thenDay));
    const snoozed = one([bank(), A], [bill(A, 32000)]);

    it('the wake values: the shortfall as shown and the cards; the debit day is marked only on that day', () => {
      expect(snoozed.wake).toEqual({ count: 12000, members: ['card:11'] });
      expect(one([bank(), A], [bill(A, 32000)], '2026-12-29').wake).toEqual({ count: 12000, members: ['card:11', 'day:2026-12-29'] });
    });

    it('nothing changed: stays asleep', () => {
      expect(wakesLater(snoozed, one([bank(), A], [bill(A, 32000)]))).toBe(false);
    });

    it('(a) a bigger shortfall wakes: the bill rose, or the balance fell', () => {
      expect(wakesLater(snoozed, one([bank(), A], [bill(A, 33000)]))).toBe(true);
      expect(wakesLater(snoozed, one([bank({ balance: '19000.0000' }), A], [bill(A, 32000)]))).toBe(true);
    });

    it('a smaller or equal shortfall stays asleep: a part payment, a top-up that still leaves a gap, both moving alike', () => {
      expect(wakesLater(snoozed, one([bank(), A], [{ card: A, payDate: '2026-12-29', statement: 32000, paid: 5000 }]))).toBe(false);
      expect(wakesLater(snoozed, one([bank({ balance: '25000.0000' }), A], [bill(A, 32000)]))).toBe(false);
      expect(wakesLater(snoozed, one([bank({ balance: '21000.0000' }), A], [bill(A, 33000)]))).toBe(false);
    });

    it('a shortfall that grows by less than the smallest shown amount stays asleep', () => {
      expect(wakesLater(snoozed, one([bank({ balance: '19999.6000' }), A], [bill(A, 32000)]))).toBe(false);
    });

    it("(b) another card's debit joining wakes, even when the shortfall did not grow", () => {
      const joined = one([bank({ balance: '30000.0000' }), A, B], [bill(A, 32000), bill(B, 10000, '2026-12-30')]);
      expect(joined.wake).toEqual({ count: 12000, members: ['card:11', 'card:12'] });
      expect(wakesLater(snoozed, joined)).toBe(true);
    });

    it('a card dropping out stays asleep', () => {
      const two = one([bank(), A, B], [bill(A, 32000), bill(B, 10000, '2026-12-30')]);
      expect(wakesLater(two, one([bank(), A], [bill(A, 32000)]))).toBe(false);
      expect(wakesLater(two, one([bank(), B], [bill(B, 30000, '2026-12-30')]))).toBe(false);
    });

    it('(c) the debit day arriving wakes once; the day before does not', () => {
      expect(wakesLater(snoozed, one([bank(), A], [bill(A, 32000)], '2026-12-28'), '2026-12-28')).toBe(false);
      expect(wakesLater(snoozed, one([bank(), A], [bill(A, 32000)], '2026-12-29'), '2026-12-29')).toBe(true);
    });

    it('snoozed again on the debit day: stays asleep on every later read that day, until the shortfall grows', () => {
      const onTheDay = one([bank(), A], [bill(A, 32000)], '2026-12-29');
      expect(wakesLater(onTheDay, one([bank(), A], [bill(A, 32000)], '2026-12-29'), '2026-12-29')).toBe(false);
      expect(wakesLater(onTheDay, one([bank({ balance: '26000.0000' }), A], [bill(A, 32000)], '2026-12-29'), '2026-12-29')).toBe(false);
      expect(wakesLater(onTheDay, one([bank({ balance: '15000.0000' }), A], [bill(A, 32000)], '2026-12-29'), '2026-12-29')).toBe(true);
    });

    it("snoozed on one card's debit day: the next day, with that card gone and another still ahead, it stays asleep; that card's own debit day wakes it", () => {
      const first = one([bank(), A, B], [bill(A, 32000, '2026-12-27'), bill(B, 10000, '2026-12-29')]);
      expect(first.wake.members).toEqual(['card:11', 'card:12', 'day:2026-12-27']);
      const dayAfter = one([bank({ balance: '5000.0000' }), A, B], [bill(A, 32000, '2026-12-27'), bill(B, 10000, '2026-12-29')], '2026-12-28');
      expect(dayAfter.wake).toEqual({ count: 5000, members: ['card:12'] });
      expect(wakesLater(first, dayAfter, '2026-12-28')).toBe(false);
      const secondDay = one([bank({ balance: '5000.0000' }), A, B], [bill(A, 32000, '2026-12-27'), bill(B, 10000, '2026-12-29')], '2026-12-29');
      expect(wakesLater(first, secondDay, '2026-12-29')).toBe(true);
    });

    it('the snooze running out wakes it whatever the figures', () => {
      expect(wakes(snoozeEntry(snoozed, at('2026-12-28')), one([bank(), A], [bill(A, 32000)], '2026-12-28'), at('2026-12-28'))).toBe(true);
    });
  });
});
