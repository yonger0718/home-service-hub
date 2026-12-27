import { LedgerAccount } from '../../../models/accounting.model';
import { makeAccount } from '../../accounting/testing/fixtures';
import { NotifTask } from '../notif-task';
import { balanceTasks } from './balance';

const TODAY = '2026-10-24';
const GROUP = '5b1f0c1e-0000-4000-8000-000000000001';
const OTHER_GROUP = '5b1f0c1e-0000-4000-8000-000000000002';

/** A bank account: balance 3,200 against a threshold of 5,000 unless overridden. */
function bank(overrides: Partial<LedgerAccount> = {}): LedgerAccount {
  return makeAccount({ id: 3, name: '國泰活存', balance: '3200.0000', balance_alert_below: '5000.0000', ...overrides });
}

/** A card: limit 100,000, 12,000 available, threshold 20,000 unless overridden. */
function card(overrides: Partial<LedgerAccount> = {}): LedgerAccount {
  return makeAccount({
    id: 21,
    name: '測試銀行卡',
    is_credit: true,
    balance: '-88000.0000',
    credit_limit: '100000.0000',
    available_credit: '12000.0000',
    balance_alert_below: '20000.0000',
    ...overrides,
  });
}

function run(...accounts: LedgerAccount[]): NotifTask[] {
  return balanceTasks({ accounts, today: TODAY });
}

const ids = (tasks: NotifTask[]) => tasks.map(task => task.id);

describe('balanceTasks', () => {
  describe('a non-credit account', () => {
    it('below its threshold: one 今天 task with the balance, the threshold and both links', () => {
      expect(run(bank())).toEqual([
        {
          id: 'balance:3',
          source: 'ledger',
          from: 'balance',
          tier: 'today',
          icon: 'pi-wallet',
          title: '國泰活存 餘額偏低',
          when: '剩 $3,200',
          meta: '提醒值 $5,000',
          amount: null,
          progress: null,
          primary: { label: '查看帳戶', route: '/accounting/accounts/3' },
          secondary: [{ label: '調整提醒', route: '/accounting/accounts/3/settings', fragment: 's-basic' }],
          sortKey: TODAY,
          wake: { key: '5000' },
        },
      ]);
    });

    it.each([
      ['4999.9999', 1],
      ['5000.0000', 0],
      ['5000.0001', 0],
      ['8000.0000', 0],
    ])('balance %s against 5,000 → %i task(s): only strictly below alerts', (balance, count) => {
      expect(run(bank({ balance }))).toHaveLength(count);
    });

    it('no threshold, no task', () => {
      expect(run(bank({ balance_alert_below: null }))).toEqual([]);
      expect(run(makeAccount({ id: 3, balance: '-900.0000' }))).toEqual([]); // the field absent (older API)
    });

    it('a threshold of 0 alerts only once the account is overdrawn', () => {
      expect(run(bank({ balance: '0.0000', balance_alert_below: '0.0000' }))).toEqual([]);
      expect(run(bank({ balance: '-1.0000', balance_alert_below: '0.0000' }))).toHaveLength(1);
    });

    it('compares exactly: one unit of 0.0001 below alerts however large the amounts, equal does not', () => {
      const threshold = '1000000000000.0001';
      expect(run(bank({ balance: '1000000000000.0000', balance_alert_below: threshold }))).toHaveLength(1);
      expect(run(bank({ balance: '1000000000000.0001', balance_alert_below: threshold }))).toEqual([]);
    });

    it('an unreadable figure or threshold raises no task', () => {
      expect(run(bank({ balance: 'n/a' }))).toEqual([]);
      expect(run(bank({ balance_alert_below: '5e3' }))).toEqual([]);
    });

    it('a negative balance keeps its sign', () => {
      const [task] = run(bank({ balance: '-1200.0000' }));
      expect(task.when).toBe('剩 −$1,200');
    });

    it('a foreign-currency account compares and prints in its own currency', () => {
      const [task, ...rest] = run(
        bank({ id: 8, name: '測試美元戶', currency: 'USD', balance: '120.5000', balance_main: '3856.0000', balance_alert_below: '300.0000' }),
      );
      expect(rest).toEqual([]);
      expect(task).toMatchObject({ title: '測試美元戶 餘額偏低', when: '剩 US$120.50', meta: '提醒值 US$300.00' });
      // above the threshold in USD, whatever the main-currency figure is
      expect(run(bank({ currency: 'USD', balance: '301.0000', balance_main: '9632.0000', balance_alert_below: '300.0000' }))).toEqual([]);
    });

    it('ignores credit-only figures: a bank account is judged on its balance', () => {
      expect(run(bank({ balance: '9000.0000', available_credit: '100.0000' }))).toEqual([]);
    });

    it('points accounts and accounts left out of the total alert like any other (the owner opted in)', () => {
      expect(ids(run(bank({ id: 5, cash_equivalent: true }), bank({ id: 6, include_in_total: false })))).toEqual([
        'balance:5',
        'balance:6',
      ]);
    });
  });

  describe('accounts that never alert', () => {
    it.each([
      ['archived', bank({ is_archived: true })],
      ['archived card', card({ is_archived: true })],
      ['valuation-backed', bank({ balance_kind: 'valuation', balance: '100.0000' })],
      ['valuation-backed with no value', bank({ balance_kind: 'valuation', balance: null })],
      ['balance unavailable', bank({ balance: null })],
      ['card without a limit (available_credit null)', card({ credit_limit: null, available_credit: null })],
    ])('%s', (_name, account) => {
      expect(run(account)).toEqual([]);
    });
  });

  describe('a credit account', () => {
    it('below its threshold: 可用額度偏低 with the API figure, the threshold, the limit and the card anchor', () => {
      expect(run(card())).toEqual([
        {
          id: 'balance:21',
          source: 'ledger',
          from: 'balance',
          tier: 'today',
          icon: 'pi-credit-card',
          title: '測試銀行卡 可用額度偏低',
          when: '剩 $12,000',
          meta: '提醒值 $20,000 · 額度 $100,000',
          amount: null,
          progress: null,
          primary: { label: '查看帳戶', route: '/accounting/accounts/21' },
          secondary: [{ label: '調整提醒', route: '/accounting/accounts/21/settings', fragment: 's-card' }],
          sortKey: TODAY,
          wake: { key: '20000' },
        },
      ]);
    });

    it.each([
      ['19999.9999', 1],
      ['20000.0000', 0],
      ['35000.0000', 0],
    ])('available credit %s against 20,000 → %i task(s)', (available_credit, count) => {
      expect(run(card({ available_credit }))).toHaveLength(count);
    });

    it('an over-limit card prints the negative figure', () => {
      const [task] = run(card({ available_credit: '-4500.0000' }));
      expect(task.when).toBe('剩 −$4,500');
    });

    it('takes available_credit from the API and never derives it from credit_limit and balance', () => {
      // limit + balance = 100,000 − 30,000 = 70,000 (above the threshold); the API, which pools the shared limit,
      // says 12,000: the API figure decides and is the one shown.
      const pooled = card({ balance: '-30000.0000', credit_limit: '100000.0000', available_credit: '12000.0000' });
      const [task, ...rest] = run(pooled);
      expect(rest).toEqual([]);
      expect(task.when).toBe('剩 $12,000');

      // and the other way round: limit + balance = 5,000 (below), the API says 60,000 → no task
      expect(run(card({ balance: '-95000.0000', credit_limit: '100000.0000', available_credit: '60000.0000' }))).toEqual([]);
    });

    it('a card is not judged on its balance', () => {
      expect(run(card({ balance: '-99000.0000', available_credit: '25000.0000' }))).toEqual([]);
    });
  });

  describe('cards sharing one limit', () => {
    it('two members below the same threshold: one task, the lowest account id', () => {
      const tasks = run(
        card({ id: 22, name: '測試副卡', credit_sharing_id: GROUP, available_credit: '10000.0000' }),
        card({ id: 21, name: '測試銀行卡', credit_sharing_id: GROUP, available_credit: '10000.0000' }),
      );
      expect(ids(tasks)).toEqual(['balance:21']);
      expect(tasks[0].when).toBe('剩 $10,000');
    });

    it('equal shortfalls that floats would rank apart are a tie: the lowest account id', () => {
      // 0.30 - 0.20 and 0.20 - 0.10 are both 0.10; as binary floats the first comes out smaller.
      const tasks = run(
        card({ id: 22, name: '測試副卡', credit_sharing_id: GROUP, available_credit: '0.1000', balance_alert_below: '0.2000' }),
        card({ id: 21, name: '測試銀行卡', credit_sharing_id: GROUP, available_credit: '0.2000', balance_alert_below: '0.3000' }),
      );
      expect(ids(tasks)).toEqual(['balance:21']);
    });

    it('only one member has a threshold: one task, for that member', () => {
      const tasks = run(
        card({ id: 21, credit_sharing_id: GROUP, available_credit: '10000.0000', balance_alert_below: null }),
        card({ id: 22, name: '測試副卡', credit_sharing_id: GROUP, available_credit: '10000.0000' }),
      );
      expect(ids(tasks)).toEqual(['balance:22']);
      expect(tasks[0]).toMatchObject({ title: '測試副卡 可用額度偏低', when: '剩 $10,000' });
    });

    it('the member furthest below its own threshold wins, with its own figures', () => {
      const tasks = run(
        card({ id: 21, name: '卡 A', credit_sharing_id: GROUP, available_credit: '10000.0000', balance_alert_below: '20000.0000' }),
        card({ id: 22, name: '卡 B', credit_sharing_id: GROUP, available_credit: '10000.0000', balance_alert_below: '50000.0000' }),
      );
      expect(ids(tasks)).toEqual(['balance:22']);
      expect(tasks[0]).toMatchObject({ title: '卡 B 可用額度偏低', when: '剩 $10,000', wake: { key: '50000' } });
    });

    it('members with different limits are ranked by threshold minus available credit', () => {
      // A: 30,000 − 25,000 = 5,000 short; B: 12,000 − 5,000 = 7,000 short → B, although its threshold is lower
      const tasks = run(
        card({ id: 21, credit_sharing_id: GROUP, credit_limit: '100000.0000', available_credit: '25000.0000', balance_alert_below: '30000.0000' }),
        card({ id: 22, credit_sharing_id: GROUP, credit_limit: '80000.0000', available_credit: '5000.0000', balance_alert_below: '12000.0000' }),
      );
      expect(ids(tasks)).toEqual(['balance:22']);
      expect(tasks[0].meta).toBe('提醒值 $12,000 · 額度 $80,000');
    });

    it('a member at or above its threshold, without a limit, or archived does not stand in for the group', () => {
      expect(
        run(
          card({ id: 21, credit_sharing_id: GROUP, available_credit: '20000.0000' }),
          card({ id: 22, credit_sharing_id: GROUP, credit_limit: null, available_credit: null }),
          card({ id: 23, credit_sharing_id: GROUP, available_credit: '10000.0000', is_archived: true }),
        ),
      ).toEqual([]);
    });

    it('two groups and a card outside any group: one task per group, the lone card on its own', () => {
      const tasks = run(
        card({ id: 21, credit_sharing_id: GROUP }),
        card({ id: 22, credit_sharing_id: GROUP }),
        card({ id: 31, credit_sharing_id: OTHER_GROUP }),
        card({ id: 32, credit_sharing_id: OTHER_GROUP, balance_alert_below: '90000.0000' }),
        card({ id: 41 }),
        card({ id: 42 }),
      );
      expect(ids(tasks)).toEqual(['balance:21', 'balance:32', 'balance:41', 'balance:42']);
    });
  });

  // #554: a combined-card family that is not wholly in one shared-limit group has no available_credit in the API; null is
  // the rule here, and membership is never judged a second time.
  describe('combined-card families', () => {
    const master = (overrides: Partial<LedgerAccount> = {}) => card({ id: 50, name: '測試主卡', combined_child_ids: [51], ...overrides });
    const child = (overrides: Partial<LedgerAccount> = {}) => card({ id: 51, name: '測試子卡', combined_account_id: 50, ...overrides });
    const NONE = { available_credit: null };

    it('no member in a sharing group: no task for master or card', () => {
      expect(run(master(NONE), child(NONE))).toEqual([]);
    });

    it('only some members in a group: no task for any member, the grouped ones included', () => {
      expect(
        run(
          master({ ...NONE, combined_child_ids: [51, 52], credit_sharing_id: GROUP }),
          child({ ...NONE, credit_sharing_id: GROUP }),
          child({ ...NONE, id: 52 }),
        ),
      ).toEqual([]);
    });

    it('a family across two groups: no task for any member; another card of one of the groups still alerts', () => {
      const tasks = run(
        master({ ...NONE, credit_sharing_id: GROUP }),
        child({ ...NONE, credit_sharing_id: OTHER_GROUP }),
        card({ id: 70, credit_sharing_id: OTHER_GROUP }),
      );
      expect(ids(tasks)).toEqual(['balance:70']);
    });

    it('a master whose only combined card is archived (not in the list): the null figure decides', () => {
      expect(run(master({ ...NONE, combined_child_ids: [77], credit_sharing_id: GROUP }))).toEqual([]);
    });

    it('master and card in one sharing group: one task for the group, by the group rule', () => {
      const tasks = run(
        master({ credit_sharing_id: GROUP, available_credit: '10000.0000', balance_alert_below: '20000.0000' }),
        child({ credit_sharing_id: GROUP, available_credit: '10000.0000', balance_alert_below: '50000.0000' }),
      );
      expect(ids(tasks)).toEqual(['balance:51']);
      expect(tasks[0]).toMatchObject({ title: '測試子卡 可用額度偏低', when: '剩 $10,000', meta: '提醒值 $50,000 · 額度 $100,000' });

      // equally far below: the lowest id, here the master
      expect(ids(run(master({ credit_sharing_id: GROUP }), child({ credit_sharing_id: GROUP })))).toEqual(['balance:50']);
    });

    it('a plain card, in no family and no group, still alerts on its own', () => {
      expect(ids(run(card({ id: 60, combined_account_id: null, combined_child_ids: [] }), master(NONE), child(NONE)))).toEqual(['balance:60']);
    });

    it('a card that names itself as its master is not a family', () => {
      expect(ids(run(card({ id: 61, combined_account_id: 61 })))).toEqual(['balance:61']);
    });

    it('a non-credit account is never held back by the family rule', () => {
      expect(ids(run(bank({ id: 9, combined_child_ids: [51] })))).toEqual(['balance:9']);
    });
  });

  describe('order and identity', () => {
    it('non-credit accounts first, each kind in list order', () => {
      const tasks = run(card({ id: 21 }), bank({ id: 7 }), card({ id: 12 }), bank({ id: 3 }));
      expect(ids(tasks)).toEqual(['balance:7', 'balance:3', 'balance:21', 'balance:12']);
    });

    it('every task sorts on today', () => {
      expect(run(bank(), card()).map(task => task.sortKey)).toEqual([TODAY, TODAY]);
    });

    it('the wake key is the threshold alone: the same for any balance, another for another threshold', () => {
      const key = (account: LedgerAccount) => run(account)[0].wake;
      expect(key(bank({ balance: '3200.0000' }))).toEqual(key(bank({ balance: '15.0000' })));
      expect(key(bank({ balance_alert_below: '5000' }))).toEqual({ key: '5000' }); // however the API pads it
      expect(key(bank({ balance_alert_below: '6000.0000' }))).toEqual({ key: '6000' });
      expect(key(card({ available_credit: '12000.0000' }))).toEqual(key(card({ available_credit: '-300.0000' })));
    });
  });
});
