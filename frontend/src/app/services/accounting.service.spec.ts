import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { Observable } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import {
  AccountInput,
  BalanceAdjustmentInput,
  EntryInput,
  ImportRun,
  Preference,
  RefundInput,
  SettleInput,
  SplitInput,
  SplitResult,
  TransferInput,
} from '../models/accounting.model';
import { makeAccount, makeEntry, makePreference } from '../components/accounting/testing/fixtures';
import { AccountingService } from './accounting.service';

const ENTRY_INPUT: EntryInput = {
  account_id: 2,
  kind: 'expense',
  amount: '170',
  original_amount: null,
  original_currency: null,
  fx_rate: null,
  entry_date: '2026-10-02',
  entry_time: '12:31',
  posted_date: null,
  category_id: 12,
  project_id: 5,
  name: '午餐',
  merchant: '麥當勞',
  counterparty_id: null,
  description: null,
  tags: ['LinePay'],
  invoice_number: null,
  invoice_random: null,
  fee: null,
  discount: null,
  reward_rule_ids: [],
};

const TRANSFER_INPUT: TransferInput = {
  from_account_id: 1,
  to_account_id: 2,
  out_amount: '10000',
  in_amount: null,
  entry_date: '2026-10-01',
  entry_time: null,
  posted_date: null,
  category_id: null,
  name: null,
  merchant: null,
  description: null,
  project_id: null,
  tags: [],
  out_fee: { amount: '15', name: '手續費' },
  out_discount: null,
  in_fee: null,
  in_discount: null,
  reward_rule_ids: [],
};

const SPLIT_INPUT: SplitInput = {
  name: '午餐',
  merchant: null,
  description: null,
  entry_date: '2026-10-02',
  entry_time: null,
  posted_date: null,
  project_id: null,
  tags: [],
  members: [
    { ...ENTRY_INPUT, client_key: 'a' },
    { ...ENTRY_INPUT, kind: 'receivable', amount: '180', counterparty_id: 4, client_key: 'b' },
  ],
};

const SETTLE_INPUT: SettleInput = { account_id: 1, amount: '200', entry_date: '2026-10-02', entry_time: null, description: null };
const REFUND_INPUT: RefundInput = { account_id: null, amount: '570', entry_date: '2026-10-02', entry_time: null, description: null };
const ADJUST_INPUT: BalanceAdjustmentInput = {
  account_id: 1,
  target_balance: '24798',
  entry_date: '2026-10-02',
  entry_time: null,
  description: null,
};
const ACCOUNT_INPUT: AccountInput = {
  name: '玉山 Only',
  currency: 'TWD',
  opening_balance: '0',
  is_archived: false,
  group_id: 3,
  icon: '💳',
  logo: null,
  color: null,
  note: null,
  sort_order: 0,
  include_in_total: true,
  is_credit: true,
  closing_day: 15,
  due_rule: 'days_after_closing',
  due_value: 20,
  credit_limit: '300000',
  combined_account_id: null,
  credit_sharing_id: null,
  auto_pay_account_id: null,
  fx_fee_pct: '1.5',
  fx_fee_rounding: 'floor',
  fx_fee_refundable: false,
};

interface Case {
  name: string;
  call: (service: AccountingService) => Observable<unknown>;
  method: 'GET' | 'POST' | 'PUT' | 'DELETE';
  url: string;
  body?: unknown;
  params?: Record<string, string | string[]>;
}

const API = '/api/accounting';

const CASES: Case[] = [
  { name: 'getAccount', call: s => s.getAccount(3), method: 'GET', url: `${API}/accounts/3` },
  { name: 'getAccount as of', call: s => s.getAccount(3, '2026-09-30'), method: 'GET', url: `${API}/accounts/3`, params: { as_of: '2026-09-30' } },
  { name: 'getEntries with text', call: s => s.getEntries(3, { q: '午餐', limit: 20 }), method: 'GET', url: `${API}/accounts/3/entries`, params: { q: '午餐', limit: '20' } },
  {
    name: 'getAllEntries',
    call: s => s.getAllEntries({ limit: 50, offset: 0, account_id: [1, 2], hide_rewards: true, date_from: '2026-10-01' }),
    method: 'GET',
    url: `${API}/entries`,
    params: { limit: '50', offset: '0', account_id: ['1', '2'], hide_rewards: 'true', date_from: '2026-10-01' },
  },
  { name: 'getMonthSummary', call: s => s.getMonthSummary('2026-09'), method: 'GET', url: `${API}/entries/summary`, params: { month: '2026-09' } },
  {
    name: 'getDailySummary',
    call: s => s.getDailySummary('2026-10'),
    method: 'GET',
    url: `${API}/entries/summary/daily`,
    params: { month: '2026-10' },
  },
  { name: 'getEntry', call: s => s.getEntry(9), method: 'GET', url: `${API}/entries/9` },
  { name: 'createEntry', call: s => s.createEntry(ENTRY_INPUT), method: 'POST', url: `${API}/entries`, body: ENTRY_INPUT },
  { name: 'updateEntry', call: s => s.updateEntry(9, ENTRY_INPUT), method: 'PUT', url: `${API}/entries/9`, body: ENTRY_INPUT },
  { name: 'deleteEntry', call: s => s.deleteEntry(9), method: 'DELETE', url: `${API}/entries/9` },
  { name: 'deleteEntry confirming the cascade (#390)', call: s => s.deleteEntry(9, true), method: 'DELETE', url: `${API}/entries/9`, params: { cascade: 'true' } },
  { name: 'createTransfer', call: s => s.createTransfer(TRANSFER_INPUT), method: 'POST', url: `${API}/transfers`, body: TRANSFER_INPUT },
  {
    name: 'updateTransfer',
    call: s => s.updateTransfer('6f1c3a52-0000-4000-8000-000000000001', TRANSFER_INPUT),
    method: 'PUT',
    url: `${API}/transfers/6f1c3a52-0000-4000-8000-000000000001`,
    body: TRANSFER_INPUT,
  },
  { name: 'createSplit', call: s => s.createSplit(SPLIT_INPUT), method: 'POST', url: `${API}/splits`, body: SPLIT_INPUT },
  { name: 'updateSplit', call: s => s.updateSplit(4, SPLIT_INPUT), method: 'PUT', url: `${API}/splits/4`, body: SPLIT_INPUT },
  {
    name: 'convertEntryToSplit', call: s => s.convertEntryToSplit(7, SPLIT_INPUT),
    method: 'PUT', url: `${API}/entries/7/split`, body: SPLIT_INPUT,
  },
  { name: 'deleteSplit', call: s => s.deleteSplit(4), method: 'DELETE', url: `${API}/splits/4` },
  { name: 'mergeEntries', call: s => s.mergeEntries({ entry_ids: [7, 8] }), method: 'POST', url: `${API}/splits/merge`, body: { entry_ids: [7, 8] } },
  { name: 'releaseSplit', call: s => s.releaseSplit(4), method: 'POST', url: `${API}/splits/4/release`, body: {} },
  { name: 'getReleasePreview', call: s => s.getReleasePreview(4), method: 'GET', url: `${API}/splits/4/release-preview` },
  { name: 'settleEntry', call: s => s.settleEntry(9, SETTLE_INPUT), method: 'POST', url: `${API}/entries/9/settle`, body: SETTLE_INPUT },
  { name: 'refundEntry', call: s => s.refundEntry(9, REFUND_INPUT), method: 'POST', url: `${API}/entries/9/refund`, body: REFUND_INPUT },
  { name: 'reopenDebt', call: s => s.reopenDebt(9), method: 'POST', url: `${API}/entries/9/reopen`, body: {} },
  { name: 'closeDebt', call: s => s.closeDebt(9), method: 'POST', url: `${API}/entries/9/close`, body: {} },
  { name: 'getDebtReviews', call: s => s.getDebtReviews(), method: 'GET', url: `${API}/debt-events/to-review`, params: { limit: '50' } },
  { name: 'reviewDebtEvent', call: s => s.reviewDebtEvent(7), method: 'POST', url: `${API}/debt-events/7/review`, body: {} },
  { name: 'createBalanceAdjustment', call: s => s.createBalanceAdjustment(ADJUST_INPUT), method: 'POST', url: `${API}/balance-adjustments`, body: ADJUST_INPUT },
  { name: 'createAccount', call: s => s.createAccount(ACCOUNT_INPUT), method: 'POST', url: `${API}/accounts`, body: ACCOUNT_INPUT },
  { name: 'updateAccount', call: s => s.updateAccount(3, ACCOUNT_INPUT), method: 'PUT', url: `${API}/accounts/3`, body: ACCOUNT_INPUT },
  { name: 'deleteAccount', call: s => s.deleteAccount(3), method: 'DELETE', url: `${API}/accounts/3` },
  { name: 'resetSettingsFlag', call: s => s.resetSettingsFlag(3), method: 'POST', url: `${API}/accounts/3/reset-settings-flag`, body: {} },
  { name: 'setAccountPinned (on)', call: s => s.setAccountPinned(3, true), method: 'PUT', url: `${API}/accounts/3/pin`, body: { pinned: true } },
  { name: 'setAccountPinned (off)', call: s => s.setAccountPinned(3, false), method: 'PUT', url: `${API}/accounts/3/pin`, body: { pinned: false } },
  { name: 'getAccountGroups', call: s => s.getAccountGroups(), method: 'GET', url: `${API}/account-groups` },
  { name: 'createAccountGroup', call: s => s.createAccountGroup({ name: '信用卡', sort_order: 2 }), method: 'POST', url: `${API}/account-groups`, body: { name: '信用卡', sort_order: 2 } },
  { name: 'updateAccountGroup', call: s => s.updateAccountGroup(2, { name: '卡片', sort_order: 2 }), method: 'PUT', url: `${API}/account-groups/2`, body: { name: '卡片', sort_order: 2 } },
  { name: 'deleteAccountGroup', call: s => s.deleteAccountGroup(2), method: 'DELETE', url: `${API}/account-groups/2` },
  { name: 'reorderAccountGroups', call: s => s.reorderAccountGroups([3, 1, 2]), method: 'PUT', url: `${API}/account-groups/order`, body: { ids: [3, 1, 2] } },
  { name: 'getCategories', call: s => s.getCategories('expense'), method: 'GET', url: `${API}/categories`, params: { kind: 'expense' } },
  {
    name: 'createCategory',
    call: s => s.createCategory({ kind: 'expense', parent_id: null, name: '飲食', icon: '🍜', color: '#f0cd92', sort_order: 0, is_hidden: false }),
    method: 'POST',
    url: `${API}/categories`,
    body: { kind: 'expense', parent_id: null, name: '飲食', icon: '🍜', color: '#f0cd92', sort_order: 0, is_hidden: false },
  },
  {
    name: 'updateCategory',
    call: s => s.updateCategory(12, { kind: 'expense', parent_id: 1, name: '午餐', icon: null, color: null, sort_order: 1, is_hidden: true }),
    method: 'PUT',
    url: `${API}/categories/12`,
    body: { kind: 'expense', parent_id: 1, name: '午餐', icon: null, color: null, sort_order: 1, is_hidden: true },
  },
  { name: 'deleteCategory', call: s => s.deleteCategory(12), method: 'DELETE', url: `${API}/categories/12` },
  { name: 'reorderCategories', call: s => s.reorderCategories([12, 11]), method: 'PUT', url: `${API}/categories/order`, body: { ids: [12, 11] } },
  { name: 'setCategoryPinned (on)', call: s => s.setCategoryPinned(12, true), method: 'PUT', url: `${API}/categories/12/pin`, body: { pinned: true } },
  { name: 'setCategoryPinned (off)', call: s => s.setCategoryPinned(12, false), method: 'PUT', url: `${API}/categories/12/pin`, body: { pinned: false } },
  { name: 'getProjects', call: s => s.getProjects(), method: 'GET', url: `${API}/projects` },
  { name: 'createProject', call: s => s.createProject({ name: '生活' }), method: 'POST', url: `${API}/projects`, body: { name: '生活' } },
  { name: 'updateProject', call: s => s.updateProject(5, { name: '日常', is_archived: true }), method: 'PUT', url: `${API}/projects/5`, body: { name: '日常', is_archived: true } },
  { name: 'deleteProject', call: s => s.deleteProject(5), method: 'DELETE', url: `${API}/projects/5` },
  { name: 'getCounterparties', call: s => s.getCounterparties(), method: 'GET', url: `${API}/counterparties` },
  { name: 'createCounterparty', call: s => s.createCounterparty({ name: 'Alan' }), method: 'POST', url: `${API}/counterparties`, body: { name: 'Alan' } },
  { name: 'updateCounterparty', call: s => s.updateCounterparty(4, { name: 'Alan Chen' }), method: 'PUT', url: `${API}/counterparties/4`, body: { name: 'Alan Chen' } },
  { name: 'deleteCounterparty', call: s => s.deleteCounterparty(4), method: 'DELETE', url: `${API}/counterparties/4` },
  { name: 'updatePreference', call: s => s.updatePreference(makePreference({ keypad_layout: 'phone' })), method: 'PUT', url: `${API}/preference`, body: makePreference({ keypad_layout: 'phone' }) },
  {
    name: 'getFxRate',
    call: s => s.getFxRate('2026-10-02', 'JPY', 'TWD'),
    method: 'GET',
    url: `${API}/fx-rate`,
    params: { date: '2026-10-02', base: 'JPY', quote: 'TWD' },
  },
  {
    name: 'getAccountSummary',
    call: s => s.getAccountSummary(3, '2026-09-16', '2026-10-15'),
    method: 'GET',
    url: `${API}/accounts/3/summary`,
    params: { date_from: '2026-09-16', date_to: '2026-10-15' },
  },
];

describe('AccountingService', () => {
  let service: AccountingService;
  let httpMock: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(AccountingService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => httpMock.verify());

  it('lists accounts without the archived flag by default', () => {
    let names: string[] = [];
    service.getAccounts().subscribe(accounts => (names = accounts.map(a => a.name)));

    httpMock.expectOne('/api/accounting/accounts').flush([{ id: 1, name: '錢包' }]);

    expect(names).toEqual(['錢包']);
  });

  it('passes through a null main-currency balance and a null mixed-currency group total', () => {
    let balances: (string | null)[] = [];
    let totals: (string | null)[] = [];
    service.getAccounts().subscribe(accounts => (balances = accounts.map(a => a.balance_main)));
    service.getAllEntries().subscribe(page => (totals = page.items.map(e => (e.group ? e.group.total : 'no group'))));

    httpMock.expectOne('/api/accounting/accounts').flush([makeAccount({ currency: 'JPY', balance_main: null })]);
    httpMock.expectOne('/api/accounting/entries').flush({
      items: [makeEntry({ group: { id: 4, kind: 'split', name: '旅行', merchant: null, description: null, count: 2, total: null, currency: 'JPY' } })],
      total: 1,
      limit: 50,
      offset: 0,
    });

    expect(balances).toEqual([null]);
    expect(totals).toEqual([null]);
  });

  it('asks for archived accounts only when requested', () => {
    service.getAccounts(true).subscribe();

    const req = httpMock.expectOne(r => r.url === '/api/accounting/accounts');
    expect(req.request.params.get('include_archived')).toBe('true');
    req.flush([]);
  });

  it('sends as_of only when a balance date is given', () => {
    service.getAccounts(false, '2026-09-30').subscribe();
    service.getAccount(3).subscribe();

    const list = httpMock.expectOne(r => r.url === '/api/accounting/accounts');
    expect(list.request.params.keys()).toEqual(['as_of']);
    expect(list.request.params.get('as_of')).toBe('2026-09-30');
    list.flush([]);
    const detail = httpMock.expectOne(r => r.url === '/api/accounting/accounts/3');
    expect(detail.request.params.has('as_of')).toBe(false);
    detail.flush({});
  });

  it('reads reward usage, sending date only when given', () => {
    service.getRewardUsage(11).subscribe();
    const bare = httpMock.expectOne(r => r.url === '/api/accounting/accounts/11/reward-usage');
    expect(bare.request.method).toBe('GET');
    expect(bare.request.params.has('date')).toBe(false);
    bare.flush([]);
    service.getRewardUsage(11, '2026-10-15').subscribe();
    const dated = httpMock.expectOne(r => r.url === '/api/accounting/accounts/11/reward-usage');
    expect(dated.request.params.get('date')).toBe('2026-10-15');
    dated.flush([]);
  });

  it('sends only the set entry query parameters', () => {
    service.getEntries(7, { limit: 50, offset: 100, kind: 'expense', date_from: null }).subscribe();

    const req = httpMock.expectOne(r => r.url === '/api/accounting/accounts/7/entries');
    expect(req.request.params.keys().sort()).toEqual(['kind', 'limit', 'offset']);
    expect(req.request.params.get('offset')).toBe('100');
    req.flush({ items: [], total: 0, limit: 50, offset: 100 });
  });

  it.each(CASES)('$name calls $method $url', ({ call, method, url, body, params }) => {
    call(service).subscribe();

    const req = httpMock.expectOne(r => r.url === url && r.method === method);
    if (body !== undefined) {
      expect(req.request.body).toEqual(body);
    }
    for (const [key, value] of Object.entries(params ?? {})) {
      if (Array.isArray(value)) {
        expect(req.request.params.getAll(key)).toEqual(value);
      } else {
        expect(req.request.params.get(key)).toBe(value);
      }
    }
    req.flush(method === 'DELETE' ? null : {});
  });

  // #396 / #390: a confirming parameter goes out only when the caller asked for it (the API then needs `admin`).
  it('confirms split member deletion together with an independent child-drop confirmation', () => {
    service.updateSplit(4, SPLIT_INPUT, true, 'a'.repeat(64)).subscribe();
    const req = httpMock.expectOne(r => r.url === `${API}/splits/4`);
    expect(req.request.body).toBe(SPLIT_INPUT);
    expect(req.request.params.get('confirm_token')).toBe('a'.repeat(64));
    expect(req.request.params.get('drop_children')).toBe('true');
    req.flush({ group_id: 4, member_ids: [7, 8], members: [] });
  });

  it.each([
    ['updateEntry', (s: AccountingService, on?: boolean) => s.updateEntry(9, ENTRY_INPUT, on), `${API}/entries/9`, 'drop_children'],
    ['updateTransfer', (s: AccountingService, on?: boolean) => s.updateTransfer('g-1', TRANSFER_INPUT, on), `${API}/transfers/g-1`, 'drop_children'],
    ['updateSplit', (s: AccountingService, on?: boolean) => s.updateSplit(4, SPLIT_INPUT, on), `${API}/splits/4`, 'drop_children'],
    ['convertEntryToSplit', (s: AccountingService, on?: boolean) => s.convertEntryToSplit(7, SPLIT_INPUT, on), `${API}/entries/7/split`, 'drop_children'],
    ['deleteEntry', (s: AccountingService, on?: boolean) => s.deleteEntry(9, on), `${API}/entries/9`, 'cascade'],
  ] as const)('%s sends its confirming parameter only when asked', (_name, call, url, key) => {
    for (const [asked, keys] of [[undefined, []], [false, []], [true, [key]]] as const) {
      call(service, asked).subscribe();
      const req = httpMock.expectOne(r => r.url === url);
      expect(req.request.params.keys()).toEqual([...keys]);
      if (asked) {
        expect(req.request.params.get(key)).toBe('true');
      }
      req.flush(null);
    }
  });

  // 合併 / 分開: the confirmation and the code of the list it confirms go out together, or neither does.
  it.each([
    ['mergeEntries', (s: AccountingService, code?: string | null) => s.mergeEntries({ entry_ids: [7, 8] }, code), `${API}/splits/merge`],
    ['releaseSplit', (s: AccountingService, code?: string | null) => s.releaseSplit(4, code), `${API}/splits/4/release`],
  ] as const)('%s sends release_matches only with the confirmation code of the list', (_name, call, url) => {
    const code = `0000${'a'.repeat(60)}`;
    for (const asked of [undefined, null, ''] as const) {
      call(service, asked).subscribe();
      const plain = httpMock.expectOne(r => r.url === url);
      expect(plain.request.params.keys()).toEqual([]);
      plain.flush(null);
    }
    call(service, code).subscribe();
    const confirmed = httpMock.expectOne(r => r.url === url);
    expect(confirmed.request.params.keys().sort()).toEqual(['confirm_token', 'release_matches']);
    expect(confirmed.request.params.get('release_matches')).toBe('true');
    expect(confirmed.request.params.get('confirm_token')).toBe(code);
    confirmed.flush(null);
  });

  // #509: the delete of a MOZE-era reward row is two calls; only the second one deletes.
  describe('MOZE-era reward delete (#509)', () => {
    const PREVIEW = {
      count: 1,
      rows: [{
        id: 71, role: 'entry', kind: 'reward', name: '測試回饋', amount: '200.0000', currency: 'TWD', account_id: 8,
        account_name: '測試點數', entry_date: '2026-04-01',
      }],
      purchase: { id: 42, name: '測試消費', merchant: null, amount: '-3000.0000', currency: 'TWD', entry_date: '2026-03-05' },
      rule: { id: 101, name: '規則甲' },
      unlink: true, linked: true, others_remaining: 0, group: null, cascade: false,
    };
    const refuse = (message: string) => [{ code: 409, message, trace_id: 't-1' }, { status: 409, statusText: 'Conflict' }] as const;

    const PREVIEW_URL = `${API}/entries/71/moze-reward-delete-preview`;

    it('reads the preview with a GET: asking deletes nothing', () => {
      const before = service.entriesChanged();
      let preview: unknown = null;
      service.previewMozeRewardDelete(71).subscribe(value => (preview = value));
      const req = httpMock.expectOne(PREVIEW_URL);
      expect(req.request.method).toBe('GET');
      req.flush(PREVIEW);
      expect(preview).toEqual(PREVIEW);
      expect(service.entriesChanged()).toBe(before);   // nothing was written
      httpMock.expectNone(r => r.method === 'DELETE');
    });

    it.each([
      ['a refusal', () => refuse('reward_not_deletable: reward 71 has no rule')],
      ['a row that is no MOZE reward', () => refuse('not_moze_reward: entry 71 is not a reward entry without an accrual')],
      ['a preview of another row', () => [{ ...PREVIEW, rows: [{ ...PREVIEW.rows[0], id: 72 }] }, { status: 200, statusText: 'OK' }] as const],
      ['a preview whose count and rows disagree', () => [{ ...PREVIEW, count: 3 }, { status: 200, statusText: 'OK' }] as const],
      ['a preview whose first row is no reward', () => [{ ...PREVIEW, rows: [{ ...PREVIEW.rows[0], kind: 'expense' }] }, { status: 200, statusText: 'OK' }] as const],
      ['a server error', () => [null, { status: 500, statusText: 'Server Error' }] as const],
    ])('fails on %s instead of giving a preview', (_name, answer) => {
      let preview: unknown = 'none';
      let failed = false;
      service.previewMozeRewardDelete(71).subscribe({ next: value => (preview = value), error: () => (failed = true) });
      const [body, options] = answer();
      httpMock.expectOne(PREVIEW_URL).flush(body, options);
      expect(preview).toBe('none');
      expect(failed).toBe(true);
      httpMock.expectNone(r => r.method === 'DELETE');
    });

    it('confirms with moze_reward=true, and cascade=true only when the preview asked for it', () => {
      const before = service.entriesChanged();
      service.deleteMozeReward(71).subscribe();
      const plain = httpMock.expectOne(r => r.method === 'DELETE' && r.url === `${API}/entries/71`);
      expect(plain.request.params.keys()).toEqual(['moze_reward']);
      expect(plain.request.params.get('moze_reward')).toBe('true');
      plain.flush({ deleted: [], unlinked: { entry_id: 42, rule_id: 101 } });
      expect(service.entriesChanged()).toBe(before + 1);

      service.deleteMozeReward(71, true).subscribe();
      const both = httpMock.expectOne(r => r.url === `${API}/entries/71`);
      expect(both.request.params.keys().sort()).toEqual(['cascade', 'moze_reward']);
      expect(both.request.params.get('cascade')).toBe('true');
      both.flush({ deleted: [] });
    });
  });

  it('posts the backup zip as multipart form data with the run options as query parameters', () => {
    const file = new File(['zip'], 'MOZE_4.0.zip', { type: 'application/zip' });
    service.importBackup(file, { dryRun: true, strict: false }).subscribe();

    const req = httpMock.expectOne(r => r.url === '/api/accounting/imports/moze-backup');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toBeInstanceOf(FormData);
    const form = req.request.body as FormData;
    expect((form.get('file') as File).name).toBe('MOZE_4.0.zip');
    expect(form.get('renames')).toBe('');
    expect(req.request.params.get('dry_run')).toBe('true');
    expect(req.request.params.get('strict')).toBe('false');
    expect(req.request.params.has('allow_fx_outliers')).toBe(false);
    req.flush({ id: null, kind: 'moze_backup', status: 'dry_run' });
  });

  it('auto-pay: reads the switch from the reconciliation settings, PATCHes only what changed, reads rows since a day', () => {
    const seen: unknown[] = [];
    service.getAutoPaySwitch().subscribe(v => seen.push(v));
    const get = httpMock.expectOne('/api/accounting/settings/reconciliation');
    expect(get.request.method).toBe('GET');
    get.flush({ version: 4, auto_pay: { enabled: true, enabled_from: '2026-10-01', max_amount: '200000' }, account_map: {} });
    expect(seen).toEqual([{ enabled: true, enabled_from: '2026-10-01', max_amount: '200000' }]);

    service.setAutoPay({ enabled: false }).subscribe(v => seen.push(v));
    const patch = httpMock.expectOne('/api/accounting/settings/reconciliation/auto-pay');
    expect(patch.request.method).toBe('PATCH');
    expect(patch.request.body).toEqual({ enabled: false });
    patch.flush({ enabled: false, enabled_from: '2026-10-01', version: 5 });
    expect(seen[1]).toEqual({ enabled: false, enabled_from: '2026-10-01' });

    service.getAutoPayRows('2026-10-12').subscribe(v => seen.push(v));
    const rows = httpMock.expectOne(r => r.url === '/api/accounting/reconciliation/auto-pay');
    expect(rows.request.params.get('since')).toBe('2026-10-12');
    rows.flush([]);
    expect(seen[2]).toEqual([]);
  });

  it('reads the preference once per session', () => {
    const seen: Preference[] = [];
    service.getPreference().subscribe(p => seen.push(p));
    httpMock.expectOne('/api/accounting/preference').flush(makePreference({ main_currency: 'TWD' }));
    service.getPreference().subscribe(p => seen.push(p));

    httpMock.expectNone('/api/accounting/preference');
    expect(seen.map(p => p.main_currency)).toEqual(['TWD', 'TWD']);
  });

  it('serves the updated preference after a write', () => {
    service.updatePreference(makePreference({ keypad_layout: 'phone' })).subscribe();
    httpMock.expectOne('/api/accounting/preference').flush(makePreference({ keypad_layout: 'phone' }));

    let layout = '';
    service.getPreference().subscribe(p => (layout = p.keypad_layout));
    httpMock.expectNone('/api/accounting/preference');
    expect(layout).toBe('phone');
  });

  it('bumps preferenceChanged (not entriesChanged) after a preference save succeeds', () => {
    const entries = service.entriesChanged();
    const before = service.preferenceChanged();
    service.updatePreference(makePreference()).subscribe();
    expect(service.preferenceChanged()).toBe(before);

    httpMock.expectOne('/api/accounting/preference').flush(makePreference());
    expect(service.preferenceChanged()).toBe(before + 1);
    expect(service.entriesChanged()).toBe(entries);
  });

  it('serializes nullable group id and client keys for dissolve', () => {
    const result: SplitResult = { group_id: null, member_ids: [7], members: [{ id: 7, client_key: 'a' }] };
    let received: SplitResult | undefined;
    service.updateSplit(4, SPLIT_INPUT).subscribe(value => (received = value));
    const req = httpMock.expectOne(`${API}/splits/4`);
    expect(req.request.method).toBe('PUT');
    req.flush(result);
    expect(received).toEqual(result);
  });

  it('bumps entriesChanged after an entry write succeeds, not before', () => {
    const before = service.entriesChanged();
    service.createEntry(ENTRY_INPUT).subscribe();
    expect(service.entriesChanged()).toBe(before);

    httpMock.expectOne('/api/accounting/entries').flush({ id: 1 });

    expect(service.entriesChanged()).toBe(before + 1);
  });

  it('bumps accountsChanged after an account write', () => {
    const before = service.accountsChanged();
    service.updateAccount(3, ACCOUNT_INPUT).subscribe();
    expect(service.accountsChanged()).toBe(before);

    httpMock.expectOne('/api/accounting/accounts/3').flush({ id: 3 });
    expect(service.accountsChanged()).toBe(before + 1);

    service.deleteAccountGroup(2).subscribe();
    httpMock.expectOne('/api/accounting/account-groups/2').flush(null);
    expect(service.accountsChanged()).toBe(before + 2);

    service.importBackup(new File(['zip'], 'b.zip'), { dryRun: true }).subscribe();
    httpMock.expectOne(r => r.url === '/api/accounting/imports/moze-backup').flush({ id: null, status: 'dry_run' });
    expect(service.accountsChanged()).toBe(before + 2);

    service.importBackup(new File(['zip'], 'b.zip'), { dryRun: false }).subscribe();
    httpMock.expectOne(r => r.url === '/api/accounting/imports/moze-backup').flush({ id: 4, status: 'succeeded' });
    expect(service.accountsChanged()).toBe(before + 3);
  });

  it('pinning an account reloads account lists; pinning a category bumps nothing (no category list is cached)', () => {
    const accounts = service.accountsChanged();
    const entries = service.entriesChanged();
    service.setAccountPinned(3, true).subscribe();
    expect(service.accountsChanged()).toBe(accounts);
    httpMock.expectOne('/api/accounting/accounts/3/pin').flush({ id: 3, is_pinned: true });
    expect(service.accountsChanged()).toBe(accounts + 1);

    service.setAccountPinned(3, false).subscribe({ error: () => undefined });
    httpMock.expectOne('/api/accounting/accounts/3/pin').flush(null, { status: 500, statusText: 'Server Error' });
    expect(service.accountsChanged()).toBe(accounts + 1); // a failed write changes nothing

    service.setCategoryPinned(12, true).subscribe();
    httpMock.expectOne('/api/accounting/categories/12/pin').flush({ id: 12, is_pinned: true });
    expect(service.accountsChanged()).toBe(accounts + 1);
    expect(service.entriesChanged()).toBe(entries);
  });

  describe('pin writes belong to the service, not to the caller', () => {
    it('are sent when called, with no subscriber, and still refresh the account lists', () => {
      const accounts = service.accountsChanged();
      service.setAccountPinned(3, true);
      const req = httpMock.expectOne('/api/accounting/accounts/3/pin');
      req.flush({ id: 3, is_pinned: true });
      expect(service.accountsChanged()).toBe(accounts + 1);

      service.setCategoryPinned(12, true);
      httpMock.expectOne('/api/accounting/categories/12/pin').flush({ id: 12, is_pinned: true });
    });

    it('are sent once however many subscribers there are, and unsubscribing does not cancel them', () => {
      const accounts = service.accountsChanged();
      const write = service.setAccountPinned(3, true);
      const answers: unknown[] = [];
      const leaving = write.subscribe(detail => answers.push(['left', detail]));
      write.subscribe(detail => answers.push(['stayed', detail]));
      leaving.unsubscribe();

      const req = httpMock.expectOne('/api/accounting/accounts/3/pin'); // one request, not one per subscriber
      expect(req.cancelled).toBe(false);
      req.flush({ id: 3, is_pinned: true });

      expect(answers).toEqual([['stayed', { id: 3, is_pinned: true }]]);
      expect(service.accountsChanged()).toBe(accounts + 1);
      // a subscriber that comes after the answer still gets it
      write.subscribe(detail => answers.push(['late', detail]));
      expect(answers[1]).toEqual(['late', { id: 3, is_pinned: true }]);
      httpMock.expectNone('/api/accounting/accounts/3/pin');
    });

    it('a failure reaches every subscriber, late ones too, and nobody listening is not an unhandled error', () => {
      const write = service.setCategoryPinned(12, true);
      const seen: number[] = [];
      write.subscribe({ error: err => seen.push(err.status) });
      httpMock.expectOne('/api/accounting/categories/12/pin').flush(null, { status: 500, statusText: 'Server Error' });
      write.subscribe({ error: err => seen.push(err.status) });
      expect(seen).toEqual([500, 500]);

      service.setAccountPinned(3, true); // nobody listens
      httpMock.expectOne('/api/accounting/accounts/3/pin').flush(null, { status: 500, statusText: 'Server Error' });
    });
  });

  it('maps a 404 from imports/latest to null', () => {
    let latest: ImportRun | null | undefined;
    service.getLatestImport().subscribe(run => (latest = run));

    httpMock
      .expectOne('/api/accounting/imports/latest')
      .flush({ code: 404, message: 'no import has run yet' }, { status: 404, statusText: 'Not Found' });

    expect(latest).toBeNull();
  });

  it('propagates other errors from imports/latest', () => {
    let failed = false;
    service.getLatestImport().subscribe({ error: () => (failed = true) });

    httpMock.expectOne('/api/accounting/imports/latest').flush('boom', { status: 500, statusText: 'Error' });

    expect(failed).toBe(true);
  });

  describe('account logos', () => {
    it('PUTs the raw blob with its content type and bumps accountsChanged', () => {
      const before = service.accountsChanged();
      const blob = new Blob([new Uint8Array([1])], { type: 'image/png' });
      service.uploadAccountLogo(7, blob).subscribe();
      const req = httpMock.expectOne('/api/accounting/accounts/7/logo');
      expect(req.request.method).toBe('PUT');
      expect(req.request.headers.get('Content-Type')).toBe('image/png');
      expect(req.request.body).toBeInstanceOf(Blob);
      req.flush(makeAccount());
      expect(service.accountsChanged()).toBe(before + 1);
    });

    it('falls back to octet-stream for an untyped blob', () => {
      service.uploadAccountLogo(7, new Blob([new Uint8Array([1])])).subscribe();
      const req = httpMock.expectOne('/api/accounting/accounts/7/logo');
      expect(req.request.headers.get('Content-Type')).toBe('application/octet-stream');
      req.flush(makeAccount());
    });

    it('DELETEs the logo and bumps accountsChanged', () => {
      const before = service.accountsChanged();
      service.deleteAccountLogo(7).subscribe();
      const req = httpMock.expectOne('/api/accounting/accounts/7/logo');
      expect(req.request.method).toBe('DELETE');
      req.flush(null);
      expect(service.accountsChanged()).toBe(before + 1);
    });

    it('builds the cache-busted image url', () => {
      expect(service.logoImageUrl(7, 'abc')).toBe('/api/accounting/accounts/7/logo.png?v=abc');
    });

    it('refreshAccounts bumps accountsChanged', () => {
      const before = service.accountsChanged();
      service.refreshAccounts();
      expect(service.accountsChanged()).toBe(before + 1);
    });
  });

  describe('confirm_first_reward (#585)', () => {
    const tid = '6f1c3a52-0000-4000-8000-000000000001';

    it.each([
      ['updateEntry', (s: AccountingService) => s.updateEntry(9, ENTRY_INPUT, false, true), `${API}/entries/9`, ['confirm_first_reward']],
      ['updateEntry with dropChildren', (s: AccountingService) => s.updateEntry(9, ENTRY_INPUT, true, true), `${API}/entries/9`, ['drop_children', 'confirm_first_reward']],
      ['updateEntryRewardRules', (s: AccountingService) => s.updateEntryRewardRules(9, [11, 12], true), `${API}/entries/9/reward-rules`, ['confirm_first_reward']],
      ['updateTransfer', (s: AccountingService) => s.updateTransfer(tid, TRANSFER_INPUT, false, true), `${API}/transfers/${tid}`, ['confirm_first_reward']],
      ['updateSplit', (s: AccountingService) => s.updateSplit(4, SPLIT_INPUT, false, null, true), `${API}/splits/4`, ['confirm_first_reward']],
      ['convertEntryToSplit', (s: AccountingService) => s.convertEntryToSplit(7, SPLIT_INPUT, true, true), `${API}/entries/7/split`, ['drop_children', 'confirm_first_reward']],
    ])('%s sends confirm_first_reward=true when confirmed', (_label, call, url, expectedKeys) => {
      call(service).subscribe();
      const req = httpMock.expectOne(r => r.method === 'PUT' && r.url === url);
      expect(req.request.params.keys().sort()).toEqual([...expectedKeys].sort());
      for (const key of expectedKeys) {
        expect(req.request.params.get(key)).toBe('true');
      }
      req.flush({});
    });

    it('omits confirm_first_reward by default on updateEntryRewardRules', () => {
      service.updateEntryRewardRules(9, [11]).subscribe();
      const req = httpMock.expectOne(r => r.method === 'PUT' && r.url === `${API}/entries/9/reward-rules`);
      expect(req.request.params.keys()).toEqual([]);
      req.flush({});
    });
  });
});
