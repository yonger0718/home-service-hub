import { TransferPanelComponent } from '../transfer-panel/transfer-panel';
import { By } from '@angular/platform-browser';
import { AccountPickerComponent } from '../account-picker/account-picker';
import { RECENT_ACCOUNTS_KEY } from '../account-picker/recent-accounts';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Location } from '@angular/common';
import { provideLocationMocks } from '@angular/common/testing';
import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, Routes, UrlTree, provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { Observable, Subject } from 'rxjs';
import { MockInstance, afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { EntryDetail, Project, defaultCategoryIcon } from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { LayoutMode, LayoutModeService } from '../../../services/layout-mode.service';
import { makeAccount, makeAccountDetail, makeCategory, makeEntry, makeEntryDetail, makeGroupMember, makePreference, makeRule } from '../testing/fixtures';
import { EntryDetailComponent } from '../entry-detail/entry-detail';
import { DirtyFormRegistry } from '../dirty-form.service';
import { EntryFormComponent, NO_RELATED, RelatedLoad } from './entry-form';
import { todayIso } from './entry-draft';

const firstRewardMessage = (entryId = 9, amount = '30', newMember = false): string => `first_reward_unconfirmed: ${JSON.stringify({
  new_items: [{ entry_id: entryId, rule_id: 12, rule_name: '規則乙', amount,
    window_start: '2026-02-16', window_end: '2026-03-15' },
    ...(newMember ? [{ request_key: 'members.1', entry_date: '2026-03-10', entry_name: '測試新增項目',
      rule_id: 12, rule_name: '規則乙', amount: '4', window_start: '2026-02-16', window_end: '2026-03-15' }] : [])],
  adjustments: [], total: newMember ? String(Number(amount) + 4) : amount, first_reward_token: '0000-plan',
})}`;

/** Stands in for the timeline so the form's real `navigateByUrl('/accounting')` (leave()) has somewhere to land. */
@Component({ template: '' })
class AccountingStubComponent {}

const ROUTES: Routes = [
  { path: 'accounting', component: AccountingStubComponent },
  { path: 'accounting/entry', component: EntryFormComponent },
  { path: 'accounting/entries/:id/edit', component: EntryFormComponent },
  // A parent-mode save returns to the group view (PR-9).
  { path: 'accounting/entries/:id/group', component: AccountingStubComponent },
  { path: 'accounting/entries/:id', component: AccountingStubComponent },
];

const ACCOUNTS = [
  makeAccount({ id: 1, name: '錢包' }),
  makeAccount({ id: 2, name: '玉山 UNI', is_credit: true, balance: '-27218.0000' }),
];
const PROJECTS: Project[] = [{ id: 5, name: '生活', is_archived: false, sort_order: 0, moze_id: null }];
const LUNCH = makeCategory({ id: 12, parent_id: 1, name: '午餐', default_account_id: 2, default_project_id: 5 });
const FOOD = makeCategory({ id: 1, name: '飲食', icon: '🍜', color: '#f0cd92', children: [LUNCH] });
const SALARY = makeCategory({ id: 30, kind: 'income', name: '薪水', icon: '💰', default_account_id: 2 });
const OLD_CARD = makeAccount({ id: 3, name: '舊卡', is_archived: true });
const YEN_WALLET = makeAccount({ id: 4, name: '日幣現金', currency: 'JPY' });
const USD_CARD = makeAccount({ id: 5, name: '美元卡', currency: 'USD' });
const FX_ACCOUNTS = [...ACCOUNTS, YEN_WALLET, USD_CARD];
const RAMEN = makeCategory({ id: 13, parent_id: 1, name: '拉麵', default_account_id: 4 });
const STEAK = makeCategory({ id: 14, parent_id: 1, name: '牛排', default_account_id: 5 });
const SPLIT_GROUP = { id: 4, kind: 'split' as const, name: null, merchant: null, description: null, count: 2, total: '-300.0000', currency: 'TWD' };
const SPLIT_SEVEN = makeEntryDetail({
  id: 7,
  account_id: 2,
  category_id: 12,
  name: '聚餐',
  amount: '-200.0000',
  group: SPLIT_GROUP,
  group_members: [makeGroupMember({ id: 7 }), makeGroupMember({ id: 8 })],
});
const SPLIT_EIGHT = makeEntryDetail({ id: 8, account_id: 2, category_id: 12, name: '代墊', amount: '-100.0000', group: SPLIT_GROUP });

describe('EntryFormComponent', () => {
  let httpMock: HttpTestingController;
  let harness: RouterTestingHarness;
  /** Call-through spy on `Router.navigateByUrl`, installed by `open()`. */
  let navigate: MockInstance<Router['navigateByUrl']> | undefined;

  beforeEach(() => {
    navigate = undefined;
    localStorage.clear();
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 9, 2, 14, 42));
    TestBed.configureTestingModule({
      providers: [provideRouter(ROUTES), provideHttpClient(), provideHttpClientTesting(), provideLocationMocks()],
    });
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(async () => {
    // leave()'s `void router.navigateByUrl('/accounting')` is real now: let it finish (and surface a rejection)
    // before the module is torn down.
    await Promise.all(navigate?.mock.results.map(result => result.value) ?? []);
    httpMock.verify();
    vi.useRealTimers();
    vi.restoreAllMocks();
    // Saves write this device's last use / quick amounts; leave no state for other spec files.
    localStorage.clear();
  });

  /** Holds the `loadRelated` stage open: each call gets a Subject (latest per entry id) the test answers itself. */
  function holdRelated(): Map<number, Subject<RelatedLoad>> {
    const pending = new Map<number, Subject<RelatedLoad>>();
    const proto = EntryFormComponent.prototype as unknown as { loadRelated(detail: EntryDetail): Observable<RelatedLoad> };
    vi.spyOn(proto, 'loadRelated').mockImplementation(detail => {
      const related = new Subject<RelatedLoad>();
      pending.set(detail.id, related);
      return related;
    });
    return pending;
  }

  function release(related: Subject<RelatedLoad> | undefined): void {
    related?.next(NO_RELATED);
    related?.complete();
    settle();
  }

  /** Runs change detection a few times so signal → observable hops (toObservable) settle. */
  function settle(): void {
    for (let i = 0; i < 3; i++) {
      harness.detectChanges();
    }
  }

  /** Flushes every live GET to `url`; requests cancelled by a switchMap (e.g. the first tab's categories) are dropped. */
  function respond(url: string, body: object): void {
    const requests = httpMock.match(r => r.url === url && r.method === 'GET').filter(request => !request.cancelled);
    expect(requests.length, `GET ${url}`).toBeGreaterThan(0);
    requests.forEach(request => request.flush(body));
    settle();
  }

  /** Router.navigate() reaches the navigateByUrl spy as (UrlTree, extras): compare the serialised URL and the extras. */
  function expectNavigatedTo(url: string, extras: Record<string, unknown>): void {
    const router = TestBed.inject(Router);
    expect(
      navigate!.mock.calls.some(([target, given]) => router.serializeUrl(target as UrlTree).split('?')[0] === url && JSON.stringify(given) === JSON.stringify(extras)),
    ).toBe(true);
  }

  async function open(url: string, mode: LayoutMode = 'phone', accounts = ACCOUNTS) {
    TestBed.inject(LayoutModeService).set(mode);
    harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(url);
    settle();
    const accountList = httpMock.expectOne(r => r.method === 'GET' && r.url === '/api/accounting/accounts');
    expect(accountList.request.params.get('include_archived')).toBe('true');
    accountList.flush(accounts);
    settle();
    respond('/api/accounting/projects', PROJECTS);
    respond('/api/accounting/counterparties', []);
    respond('/api/accounting/preference', makePreference());
    // The spy MUST call through: RouterTestingHarness.navigateByUrl() goes through Router.navigateByUrl() and then waits
    // for the real NavigationEnd, so a stubbed (mockResolvedValue) router would hang every later harness navigation
    // (entry 7 → entry 9, edit → new) and never reach the cancellation path. leave()'s '/accounting' lands on the stub.
    const spy = vi.spyOn(TestBed.inject(Router), 'navigateByUrl');
    navigate = spy;
    // back() alone is stubbed: a real SpyLocation.back() would pop to the previous form URL and start a router
    // navigation (and a fresh GET of that entry) after the test has finished asserting.
    const back = vi.spyOn(TestBed.inject(Location), 'back').mockImplementation(() => undefined);
    const el = harness.routeNativeElement as HTMLElement;
    const router = TestBed.inject(Router);
    const left = () =>
      spy.mock.calls.some(([target]) => (typeof target === 'string' ? target : router.serializeUrl(target)).split('?')[0] === '/accounting') ||
      back.mock.calls.length > 0;
    return { el, left };
  }


  function pendingClose(): () => void {
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.isDirty()).toBe(true);
    const run = vi.fn();
    const registry = TestBed.inject(DirtyFormRegistry);
    registry.requestClose(run); settle();
    expect(registry.promptOpen()).toBe(true);
    expect(run).not.toHaveBeenCalled();
    return () => {
      expect(registry.promptOpen()).toBe(false);
      registry.confirmDiscard();
      expect(run).not.toHaveBeenCalled();
      expect(form.isDirty()).toBe(false);
    };
  }

  function tap(el: HTMLElement, selector: string, label: string): void {
    const target = Array.from(el.querySelectorAll<HTMLElement>(selector)).find(node => node.textContent?.includes(label));
    if (!target) {
      throw new Error(`no ${selector} with ${label}`);
    }
    target.click();
    settle();
  }

  function keys(el: HTMLElement, ...pressed: string[]): void {
    for (const key of pressed) {
      (el.querySelector(`app-amount-keypad button[data-key="${key}"]`) as HTMLButtonElement).click();
      settle();
    }
  }

  function text(node: Element | null): string {
    return node?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
  }

  it('shows 市值暫不可得 as 當前餘額 for a valuation account without a value (R7 §5)', async () => {
    // 當前餘額 reads the account list row (the detail GET only carries the rules), so the null balance comes from there.
    const position = makeAccount({ id: 1, name: '國泰高雄', balance: null, balance_main: null, balance_kind: 'valuation', stale: true });
    const { el } = await open('/accounting/entry?kind=system', 'phone', [position, ...ACCOUNTS.slice(1)]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ ...position }));
    expect(text(el.querySelector('.current-balance'))).toContain('市值暫不可得');
    // The expense category tree is requested (and cancelled) in the background; it plays no part here.
    httpMock.match(r => r.url.startsWith('/api/accounting/categories'));
  });

  it('labels 當前餘額 市值 for a valued valuation account (R7 §5)', async () => {
    const position = makeAccount({ id: 1, name: '國泰高雄', balance: '514200', balance_main: '514200', balance_kind: 'valuation' });
    const { el } = await open('/accounting/entry?kind=system', 'phone', [position, ...ACCOUNTS.slice(1)]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ ...position }));
    expect(text(el.querySelector('.current-balance'))).toBe('當前餘額$514,200市值');
    expect(text(el.querySelector('.current-balance .kind-hint'))).toBe('市值');
    httpMock.match(r => r.url.startsWith('/api/accounting/categories'));
  });

  it('creates an expense in three taps: 飲食, 午餐, 170, ✓', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2, name: '玉山 UNI' }));
    expect(el.querySelector('.event-hint')).toBeNull();
    keys(el, '1', '7', '0', '✓');

    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(req.request.body).toMatchObject({
      account_id: 2,
      kind: 'expense',
      amount: '170',
      original_amount: null,
      category_id: 12,
      project_id: 5,
      entry_date: '2026-10-02',
      entry_time: '14:42',
      fee: null,
      discount: null,
      tags: [],
      reward_rule_ids: [],
    });
    const cleared = pendingClose();
    req.flush(makeEntryDetail({ id: 99, amount: '-170.0000', account_id: 2, category_id: 12 }));
    settle();

    cleared();
    expect(left()).toBe(true);
    expect(JSON.parse(localStorage.getItem('hh.accounting.lastUse.12')!)).toEqual({ account_id: 2, project_id: 5 });
    expect(JSON.parse(localStorage.getItem('hh.accounting.amounts.12.TWD')!)).toEqual([170]);
  });

  // 釘選 (add-pinned-accounts-categories): invented categories only.
  it('a pinned sub-category is on the main page as 主分類 › 子分類; one tap picks it with its defaults and saves its id', async () => {
    const pinnedSub = makeCategory({ id: 62, parent_id: 6, name: '測試子乙', is_pinned: true, default_account_id: 2, default_project_id: 5 });
    const main = makeCategory({ id: 6, name: '測試主甲', icon: '🅰', children: [makeCategory({ id: 61, parent_id: 6, name: '測試子甲' }), pinnedSub] });
    const other = makeCategory({ id: 7, name: '測試主乙', icon: '🅱', is_pinned: true });
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [main, other]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

    const tiles = Array.from(el.querySelectorAll('.grid .cat')).map(text);
    expect(tiles).toEqual(['🅱釘選 測試主乙', '🅰釘選 測試主甲 › 測試子乙', '🅰測試主甲']);

    tap(el, '.pinned-sub', '測試子乙');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    expect(text(el.querySelector('.strip .sel b'))).toBe('測試子乙');
    expect(pickerValue(el)).toBe('2'); // the sub-category's default account applied, as after the two-tap path

    keys(el, '1', '2', '0', '✓');
    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(req.request.body).toMatchObject({ kind: 'expense', amount: '120', category_id: 62, account_id: 2, project_id: 5 });
    req.flush(makeEntryDetail({ id: 98, amount: '-120.0000', account_id: 2, category_id: 62 }));
    settle();
  });

  it('expense pins do not show under 收入: each record type lists only its own pinned categories', async () => {
    const expense = makeCategory({
      id: 6, name: '測試主甲', icon: '🅰', is_pinned: true,
      children: [makeCategory({ id: 62, parent_id: 6, name: '測試子乙', is_pinned: true })],
    });
    const income = [
      makeCategory({ id: 71, kind: 'income', name: '測試收入甲', icon: '💠' }),
      makeCategory({ id: 72, kind: 'income', name: '測試收入乙', icon: '💠', is_pinned: true }),
    ];
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [expense]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    expect(Array.from(el.querySelectorAll('.grid .cat')).map(text)).toEqual(['🅰釘選 測試主甲', '🅰釘選 測試主甲 › 測試子乙']);

    tap(el, '.kind-tab', '收入');
    const reads = httpMock.match(r => r.method === 'GET' && r.url === '/api/accounting/categories').filter(request => !request.cancelled);
    expect(reads.map(request => request.request.params.get('kind'))).toEqual(['income']);
    reads[0].flush(income);
    settle();

    expect(Array.from(el.querySelectorAll('.grid .cat')).map(text)).toEqual(['💠釘選 測試收入乙', '💠測試收入甲']);
    expect(el.querySelector('.pinned-sub')).toBeNull();
    expect(text(el.querySelector('.grid'))).not.toContain('測試主甲');
  });

  it("prefers this device's last use of the category over the server defaults", async () => {
    localStorage.setItem('hh.accounting.lastUse.12', JSON.stringify({ account_id: 1, project_id: null }));
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');

    expect(pickerValue(el)).toBe('1');
    expect((el.querySelector('.project-select') as HTMLSelectElement).value).toBe('');
  });

  it('shows the lock banner and read-only fields for a locked imported entry', async () => {
    const { el } = await open('/accounting/entries/9/edit');
    respond(
      '/api/accounting/entries/9',
      makeEntryDetail({
        id: 9,
        source: 'moze_backup',
        moze_id: 'R-9',
        locked: true,
        account_id: 2,
        category_id: 12,
        name: '午餐',
        amount: '-170.0000',
      }),
    );
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    expect(text(el.querySelector('app-lock-banner'))).toContain('MOZE 匯入資料，切換後可編輯');
    expect((el.querySelector('fieldset.content') as HTMLFieldSetElement).disabled).toBe(true);
    expect((el.querySelector('button.save') as HTMLButtonElement).disabled).toBe(true);
    expect(el.querySelector('app-amount-keypad')).toBeNull();
    expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('午餐');
    expect(text(el.querySelector('.amount-value'))).toBe('170');
    expect(text(el.querySelector('.strip .sel b'))).toBe('午餐');
  });

  it('saves with ⇧⏎ and starts a new record keeping kind, account and date', async () => {
    const { el, left } = await open('/accounting/entry?kind=income');
    respond('/api/accounting/categories', [SALARY]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

    tap(el, '.cat', '薪水');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    const date = el.querySelector('.date-input') as HTMLInputElement;
    date.value = '2026-09-30';
    date.dispatchEvent(new Event('change'));
    settle();
    keys(el, '5', '0', '0', '0');
    el.querySelector('.entry-form')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true }));

    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(req.request.body).toMatchObject({ kind: 'income', amount: '5000', account_id: 2, entry_date: '2026-09-30', category_id: 30 });
    req.flush(makeEntryDetail({ id: 77, kind: 'income', amount: '5000.0000' }));
    settle();

    expect(left()).toBe(false);
    expect(el.querySelector('.strip')).toBeNull();
    expect(text(el.querySelector('.grid .cat'))).toContain('薪水');
    expect(text(el.querySelector('.amount-value'))).toBe('0');
    expect(text(el.querySelector('.kind-tab.on'))).toBe('收入');
    expect(pickerValue(el)).toBe('2');
    expect((el.querySelector('.date-input') as HTMLInputElement).value).toBe('2026-09-30');
    expect(el.querySelector('.saved-flash')).not.toBeNull();
  });

  it('evaluates the amount expression on blur at 1280px and blocks saving when it is invalid', async () => {
    const { el } = await open('/accounting/entry', 'panes');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    expect(el.querySelector('app-amount-keypad')).toBeNull();
    const input = el.querySelector('.amount-input') as HTMLInputElement;

    input.value = '1200+35';
    input.dispatchEvent(new Event('input'));
    input.dispatchEvent(new Event('blur'));
    settle();
    expect(input.value).toBe('1,235');

    input.value = '1/0';
    input.dispatchEvent(new Event('input'));
    input.dispatchEvent(new Event('blur'));
    settle();
    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();

    expect(el.querySelector('.tile.amount.invalid')).not.toBeNull();
    expect(text(el.querySelector('.form-error'))).toBe('金額算式有誤');
    httpMock.expectNone(r => r.method === 'POST');
  });

  it('offers the proposed foreign-transaction fee after saving and adds it as a fee child', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    keys(el, '1', '1', '6', '6', '✓');
    expect(form.isDirty()).toBe(true);

    const cleared = pendingClose();
    httpMock
      .expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries')
      .flush(makeEntryDetail({ id: 99, amount: '-1166.0000', proposed_fee: '17.0000' }));
    settle();
    cleared();
    expect(left()).toBe(false);
    expect(form.isDirty()).toBe(false);
    expect(text(el.querySelector('.fee-prompt .add-fee'))).toBe('＋ 國外交易手續費 −$17');

    // ✓ again while the question is open: no second write, the prompt's first choice takes the focus.
    keys(el, '✓');
    httpMock.expectNone(r => r.method === 'POST' || r.method === 'PUT');
    expect(document.activeElement).toBe(el.querySelector('.fee-prompt .add-fee'));

    (el.querySelector('.fee-prompt .add-fee') as HTMLButtonElement).click();
    const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/99');
    expect(put.request.body).toMatchObject({ amount: '1166', fee: { amount: '17.0000', name: '國外交易手續費' } });
    put.flush(makeEntryDetail({ id: 99 }));
    settle();

    expect(left()).toBe(true);
  });

  // The 手續費 chip carries a negative amount in both of its states, so it keeps the amount red (the market pair) and
  // never takes the danger colour of the state marks beside it.
  it('keeps the amount red on the suggested fee chip, not the danger state colour', async () => {
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    keys(el, '1', '1', '6', '6', '✓');
    const cleared = pendingClose();
    httpMock
      .expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries')
      .flush(makeEntryDetail({ id: 99, amount: '-1166.0000', proposed_fee: '17.0000' }));
    settle();
    cleared();

    const chip = el.querySelector('.fee-prompt .chip.fee.add-fee') as HTMLElement;
    expect(text(chip)).toBe('＋ 國外交易手續費 −$17');
    const css = getComputedStyle(chip);
    expect(css.color).toBe('var(--c-red-pill-ink)');
    expect(css.getPropertyValue('background')).toBe('var(--c-red-soft)');
  });

  it('keeps the amount red on an added fee chip, not the danger state colour', async () => {
    const { el } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({
      id: 9, account_id: 2, category_id: 12, amount: '-170.0000',
      children: [makeEntry({ id: 10, kind: 'fee', account_id: 2, amount: '-5.0000', parent_entry_id: 9 })],
    }));
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    const chip = el.querySelector('span.chip.fee') as HTMLElement;
    expect(text(chip)).toBe('手續費 −$5');
    const css = getComputedStyle(chip);
    expect(css.color).toBe('var(--c-red-pill-ink)');
    expect(css.getPropertyValue('background')).toBe('var(--c-red-soft)');
  });

  it('ignores stale detail, related-stage and refetch responses after navigating to another entry', async () => {
    // Request order under real routing:
    //   open(): GET accounts → projects → counterparties → preference (categories 'expense' already pending) →
    //           ready → GET entries/7.
    //   entries/7 answers → loadRelated(7) held open (no account GET: entry 7 is never applied).
    //   harness → /entries/9/edit: same route config, component reused; paramMap emits during activation → load()
    //           switchMaps away from entry 7's related stage → GET entries/9 (issued before NavigationEnd).
    //   entries/9 answers → loadRelated(9) held → released → applied → GET accounts/2.
    //   categories (the open() one) and accounts/2 answered; reload() ×2 → GET entries/9 twice, first cancelled.
    //   save → PUT entries/9 → leave(): second navigation, so navigationId 2 → location.back() (stubbed).
    const related = holdRelated();
    const { el, left } = await open('/accounting/entries/7/edit');
    // Entry 7's detail answers, so its load waits in the related stage when the owner moves on.
    respond('/api/accounting/entries/7', makeEntryDetail({ id: 7, account_id: 1, category_id: 12, name: '午餐', amount: '-120.0000' }));
    const sevenRelated = related.get(7);
    expect(sevenRelated).toBeDefined();
    httpMock.expectNone(r => r.url.startsWith('/api/accounting/accounts/'));

    // Real navigation (the navigateByUrl spy calls through), so this resolves on NavigationEnd.
    await harness.navigateByUrl('/accounting/entries/9/edit');
    settle();
    expect(related.get(9)).toBeUndefined();
    respond(
      '/api/accounting/entries/9',
      makeEntryDetail({ id: 9, account_id: 2, category_id: 12, name: '晚餐', amount: '-250.0000' }),
    );
    expect(related.get(9)).toBeDefined();
    release(related.get(9));
    // Entry 7's related answer arrives last. switchMap has unsubscribed it; if it were still live, the loadId guard drops it.
    release(sevenRelated);
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('晚餐');
    expect(text(el.querySelector('.amount-value'))).toBe('250');
    expect(pickerValue(el)).toBe('2');

    // Two refetches through load(): the first one's late answer is ignored.
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    form.reload();
    const firstRefetch = httpMock.match(r => r.method === 'GET' && r.url === '/api/accounting/entries/9');
    expect(firstRefetch.length).toBe(1);
    form.reload();
    // The second load() switchMaps away from the first GET before it answers (an already-cancelled request cannot be flushed).
    expect(firstRefetch[0].cancelled).toBe(true);
    settle();
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, category_id: 12, name: '晚餐', amount: '-250.0000' }));
    release(related.get(9));
    firstRefetch.filter(request => !request.cancelled).forEach(request => request.flush(makeEntryDetail({ id: 9, account_id: 2, category_id: 12, name: '宵夜', amount: '-90.0000' })));
    settle();
    expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('晚餐');

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const put = httpMock.expectOne(r => r.method === 'PUT');
    expect(put.request.url).toBe('/api/accounting/entries/9');
    expect(put.request.body).toMatchObject({ account_id: 2, name: '晚餐', amount: '250' });
    put.flush(makeEntryDetail({ id: 9 }));
    settle();

    expect(left()).toBe(true);
  });

  it('offers only 單次 when editing an entry and saves it with PUT, never as a schedule', async () => {
    // Final review F1: /entries/:id/edit (also 編輯這一筆 of a schedule entry) edits that one record.
    const { el, left } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, category_id: 12, amount: '-170.0000' }));
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    const tabs = Array.from(el.querySelectorAll('.schedule-tab')).map(node => text(node));
    const disabled = Array.from(el.querySelectorAll('.event-tab'))
      .filter(node => node.getAttribute('aria-disabled') === 'true')
      .map(node => text(node));
    expect(tabs).toEqual(['單次', '週期', '分期']);
    expect(disabled).toEqual(['週期', '分期']);
    expect(text(el.querySelector('.event-hint'))).toBe('要改週期／分期，請到提醒中心的排程管理');

    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    form.scheduleDraft.update(draft => ({ ...draft, tab: 'recurring' }));
    form.save(false);
    settle();

    httpMock.expectNone(r => r.method === 'POST' && r.url === '/api/accounting/schedules/definitions');
    const cleared = pendingClose();
    httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9').flush(makeEntryDetail({ id: 9 }));
    settle();
    cleared();
    expect(left()).toBe(true);
  });

  it('keeps loading until related entries have loaded', async () => {
    // Request order (no navigation after open()): open() as above → GET entries/9 → answered → loadRelated(9) held;
    // ⏎ and save() issue nothing → release → applied → GET accounts/2 → categories and accounts/2 answered.
    const related = holdRelated();
    const { el } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, category_id: 12, amount: '-170.0000' }));

    const save = el.querySelector('button.save') as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    el.querySelector('.entry-form')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    settle();
    (harness.routeDebugElement!.componentInstance as EntryFormComponent).save(false);
    settle();
    httpMock.expectNone(r => r.method === 'PUT' || r.method === 'POST');

    release(related.get(9));
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    expect(save.disabled).toBe(false);
    expect(text(el.querySelector('.amount-value'))).toBe('170');
  });

  it('does not save while the entry is loading', async () => {
    const { el } = await open('/accounting/entries/9/edit');
    const save = el.querySelector('button.save') as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    expect((el.querySelector('fieldset.content') as HTMLFieldSetElement).disabled).toBe(true);

    el.querySelector('.entry-form')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    settle();
    keys(el, '✓');

    httpMock.expectNone(r => r.method === 'PUT' || r.method === 'POST');
    expect(el.querySelector('.form-error')).toBeNull();

    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, category_id: 12, amount: '-170.0000' }));
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    expect(save.disabled).toBe(false);
    expect((el.querySelector('fieldset.content') as HTMLFieldSetElement).disabled).toBe(false);
  });

  it('keeps an archived account selectable when editing its entry', async () => {
    const { el } = await open('/accounting/entries/9/edit', 'phone', [...ACCOUNTS, OLD_CARD]);
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 3, account_name: '舊卡', category_id: 12, amount: '-80.0000' }));
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/3', makeAccountDetail({ id: 3, name: '舊卡', is_archived: true }));

    (el.querySelector('.account-picker .acct-trigger') as HTMLButtonElement).click();
    settle();
    expect(Array.from(el.querySelectorAll('.account-picker .acct-option .acct-name')).map(node => text(node))).toEqual(['錢包', '玉山 UNI', '舊卡']);
    expect(Array.from(el.querySelectorAll('.account-picker .acct-group-name')).map(node => text(node))).toEqual(['未分組', '已封存']);
    expect(pickerValue(el)).toBe('3');
    (el.querySelector('.account-picker .acct-panel') as HTMLElement).dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    settle();


    // A new record never offers the archived account (the preference is cached, so it is not requested again).
    // Real navigation to a different route config: the edit form is destroyed and a fresh form issues accounts,
    // projects, counterparties and categories; once ready, start(null) picks account 1 → GET accounts/1.
    await harness.navigateByUrl('/accounting/entry');
    settle();
    respond('/api/accounting/accounts', [...ACCOUNTS, OLD_CARD]);
    respond('/api/accounting/projects', PROJECTS);
    respond('/api/accounting/counterparties', []);
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

    const fresh = harness.routeNativeElement as HTMLElement;
    (fresh.querySelector('.account-picker .acct-trigger') as HTMLButtonElement).click();
    settle();
    expect(Array.from(fresh.querySelectorAll('.account-picker .acct-option .acct-name')).map(node => text(node))).toEqual(['錢包', '玉山 UNI']);

  });

  it('prefills the date from ?date=', async () => {
    const { el } = await open('/accounting/entry?date=2026-10-21&month=2026-10&day=2026-10-21');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    expect((el.querySelector('input.date-input') as HTMLInputElement).value).toBe('2026-10-21');
  });

  describe('prefill from an e-invoice (記成新的一筆: ?amount= &merchant= &invoice=)', () => {
    async function prefilled(query: string) {
      const { el } = await open(`/accounting/entry?${query}`);
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
      return { el, form };
    }

    it('fills date, amount, merchant and the invoice number', async () => {
      const { el, form } = await prefilled('kind=expense&date=2026-10-22&amount=85&name=%E6%B8%AC%E8%A9%A6%E6%8B%BF%E9%90%B5&merchant=%E6%B8%AC%E8%A9%A6%E5%92%96%E5%95%A1&invoice=AB00000001');
      expect((el.querySelector('input.date-input') as HTMLInputElement).value).toBe('2026-10-22');
      expect(form.amountExpr()).toBe('85');
      expect(form.name()).toBe('測試拿鐵');
      expect((el.querySelector('input.name-input') as HTMLInputElement).value).toBe('測試拿鐵');
      expect(form.merchant()).toBe('測試咖啡');
      expect(form.invoiceNumber()).toBe('AB00000001');
      expect(form.kind()).toBe('expense');
    });

    it('a foreign amount with decimals is kept as given', async () => {
      const { form } = await prefilled('amount=12.5');
      expect(form.amountExpr()).toBe('12.5');
    });

    it('malformed values are ignored one by one', async () => {
      const long = encodeURIComponent('測'.repeat(101));
      const { form } = await prefilled(`amount=8x5&invoice=ab1&merchant=${long}&name=${long}`);
      expect(form.amountExpr()).toBe('');
      expect(form.name()).toBe('');
      expect(form.invoiceNumber()).toBe('');
      expect(form.merchant()).toBe('');
    });

    it('a blank merchant is ignored; surrounding spaces are trimmed', async () => {
      const { form } = await prefilled(`merchant=${encodeURIComponent('  測試店  ')}`);
      expect(form.merchant()).toBe('測試店');
    });
  });

  it('ignores a malformed date', async () => {
    const { el } = await open('/accounting/entry?date=tomorrow');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    expect((el.querySelector('input.date-input') as HTMLInputElement).value).toBe(todayIso());
  });

  it('cancel with no history returns to the calendar day', async () => {
    const { el } = await open('/accounting/entry?month=2026-10&day=2026-10-21');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    Object.defineProperty(TestBed.inject(Router), 'lastSuccessfulNavigation', { configurable: true, value: () => ({}) });
    el.querySelector('.entry-form')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    settle();
    expect(navigate!.mock.calls.some(([target]) => TestBed.inject(Router).serializeUrl(target as UrlTree) === '/accounting?month=2026-10&day=2026-10-21')).toBe(true);
  });

  it('cancels on Esc unless the Esc was already handled', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    const form = el.querySelector('.entry-form')!;

    const handled = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    handled.preventDefault();
    form.dispatchEvent(handled);
    settle();
    expect(left()).toBe(false);

    const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    form.dispatchEvent(escape);
    settle();
    expect(escape.defaultPrevented).toBe(true);
    expect(left()).toBe(true);
  });

  it('stays loading, with the phone keypad disabled, until the reference data has arrived', async () => {
    TestBed.inject(LayoutModeService).set('phone');
    harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/accounting/entry');
    settle();
    const el = harness.routeNativeElement as HTMLElement;
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    const keypadDisabled = () =>
      Array.from(el.querySelectorAll<HTMLButtonElement>('app-amount-keypad button')).every(button => button.disabled);

    expect(form.loading()).toBe(true);
    expect(el.querySelectorAll('app-amount-keypad button').length).toBeGreaterThan(0);
    expect(keypadDisabled()).toBe(true);
    expect((el.querySelector('button.save') as HTMLButtonElement).disabled).toBe(true);

    httpMock.expectOne(r => r.url === '/api/accounting/accounts').flush(ACCOUNTS);
    respond('/api/accounting/projects', PROJECTS);
    respond('/api/accounting/counterparties', []);
    // Still one of the four outstanding.
    expect(form.loading()).toBe(true);
    expect(keypadDisabled()).toBe(true);
    respond('/api/accounting/preference', makePreference());
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

    expect(form.loading()).toBe(false);
    expect(Array.from(el.querySelectorAll<HTMLButtonElement>('app-amount-keypad button')).some(button => button.disabled)).toBe(false);
  });

  it('blocks ✓ and the keypad of a single entry while only its category tree is outstanding', async () => {
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    const keypad = () => Array.from(el.querySelectorAll<HTMLButtonElement>('app-amount-keypad button'));
    // Reference data is in: not loading, the fieldset stays usable; only the child's resources are pending.
    expect(form.loading()).toBe(false);
    expect((el.querySelector('fieldset.content') as HTMLFieldSetElement).disabled).toBe(false);
    expect(form.resourcesBlocking()).toBe(true);
    expect(keypad().every(button => button.disabled)).toBe(true);
    expect((el.querySelector('button.save') as HTMLButtonElement).disabled).toBe(true);
    // ✓ from the keyboard (⏎) still reaches save(): a valid amount, and the write waits for the tree.
    form.onAmountInput('170');
    settle();
    form.save(false);
    settle();
    httpMock.expectNone(r => r.method === 'POST');
    expect(text(el.querySelector('.form-error'))).toBe('子項設定載入中，請稍候');

    respond('/api/accounting/categories', [FOOD]);
    expect(form.resourcesBlocking()).toBe(false);
    expect(keypad().some(button => button.disabled)).toBe(false);
  });

  it('keeps the form disabled when the reference data fails to load', async () => {
    TestBed.inject(LayoutModeService).set('phone');
    harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/accounting/entry');
    settle();
    const el = harness.routeNativeElement as HTMLElement;
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    httpMock.expectOne(r => r.url === '/api/accounting/accounts').flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
    settle();
    // The forkJoin is gone with the error; whatever else it had in flight was cancelled.
    httpMock.match(() => true).forEach(request => request.cancelled || request.flush([]));
    settle();

    expect(text(el.querySelector('.form-error'))).toBe('資料讀取失敗，請稍後再試。');
    expect(form.loading()).toBe(true);
    expect((el.querySelector('fieldset.content') as HTMLFieldSetElement).disabled).toBe(true);
    expect((el.querySelector('button.save') as HTMLButtonElement).disabled).toBe(true);
    expect(Array.from(el.querySelectorAll<HTMLButtonElement>('app-amount-keypad button')).every(button => button.disabled)).toBe(true);
    form.save(false);
    httpMock.expectNone(r => r.method === 'POST');
  });

  it('stays loading until the related stage completes, not on its first value', async () => {
    const related = holdRelated();
    const { el } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, category_id: 12, amount: '-170.0000' }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;

    related.get(9)!.next(NO_RELATED);
    settle();
    expect(form.loading()).toBe(true);
    expect((el.querySelector('button.save') as HTMLButtonElement).disabled).toBe(true);

    related.get(9)!.complete();
    settle();
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    expect(form.loading()).toBe(false);
    expect(text(el.querySelector('.amount-value'))).toBe('170');
  });

  it('re-reads the preference when it is saved elsewhere', async () => {
    await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.preference().keypad_layout).toBe(makePreference().keypad_layout);

    const changed = makePreference({ keypad_layout: makePreference().keypad_layout === 'phone' ? 'calculator' : 'phone' });
    TestBed.inject(AccountingService).updatePreference(changed).subscribe();
    httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/preference').flush(changed);
    settle();

    expect(form.preference().keypad_layout).toBe(changed.keypad_layout);
  });

  it('does not save on ⏎ while an IME candidate is committed (keyCode 229) or on an 事件類型 tab', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    keys(el, '1', '7', '0');

    // Safari: the committing Enter arrives after compositionend with isComposing false and keyCode 229.
    el.querySelector('.name-input')!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true, cancelable: true }),
    );
    settle();
    el.querySelector('.event-tab')!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
    );
    settle();

    httpMock.expectNone(r => r.method === 'POST');
    expect(left()).toBe(false);
  });

  it('does not save on ⏎ from a <select> (it opens / picks the option)', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    keys(el, '1', '7', '0');

    const enter = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
    el.querySelector('.project-select')!.dispatchEvent(enter);
    settle();

    expect(enter.defaultPrevented).toBe(false);
    httpMock.expectNone(r => r.method === 'POST');
    expect(left()).toBe(false);
  });

  it('adds no tag on ⏎ during IME composition in the tag input', async () => {
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    const input = el.querySelector('.chip-input') as HTMLInputElement;
    input.value = '#午餐';

    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true }));
    settle();
    expect(el.querySelector('.chip.tag')).toBeNull();
    expect(input.value).toBe('#午餐');

    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    settle();
    expect(text(el.querySelector('.chip.tag'))).toContain('#午餐');
    httpMock.expectNone(r => r.method === 'POST');
  });

  it('refuses to save an edit whose record failed to load', async () => {
    const { el } = await open('/accounting/entries/9/edit');
    httpMock
      .expectOne(r => r.method === 'GET' && r.url === '/api/accounting/entries/9')
      .flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
    settle();
    respond('/api/accounting/categories', [FOOD]);

    expect((el.querySelector('button.save') as HTMLButtonElement).disabled).toBe(true);
    (harness.routeDebugElement!.componentInstance as EntryFormComponent).save(false);
    settle();

    httpMock.expectNone(r => r.method === 'POST' || r.method === 'PUT');
    expect(text(el.querySelector('.form-error'))).toBe('記錄未載入，無法儲存');
  });

  it('does not save a split until its members have loaded', async () => {
    const { el, left } = await open('/accounting/entries/7/edit');
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    const save = el.querySelector('button.save') as HTMLButtonElement;
    respond('/api/accounting/entries/7', SPLIT_SEVEN);

    // The detail is in, its other member (entry 8) is not: the record is still loading.
    expect(save.disabled).toBe(true);
    form.save(false);
    settle();
    httpMock.expectNone(r => r.method === 'PUT' || r.method === 'POST');

    respond('/api/accounting/entries/8', SPLIT_EIGHT);
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    expect(save.disabled).toBe(false);
    expect(form.children().map(child => child.id)).toEqual([7, 8]);
    expect(el.querySelectorAll('[data-bubble]:not([data-bubble="parent"])').length).toBe(2);
    save.click();
    settle();
    const put = httpMock.expectOne(r => r.method === 'PUT');
    expect(put.request.url).toBe('/api/accounting/splits/4');
    expect(put.request.body.members.map((member: { id: number }) => member.id)).toEqual([7, 8]);
    expect(put.request.body.members.map((member: { client_key: string }) => member.client_key))
      .toEqual(form.children().map(child => child.key));
    put.flush({ group_id: 4, member_ids: [7, 8], members: form.children().map(child => ({ id: child.id!, client_key: child.key })) });
    settle();
    expectNavigatedTo('/accounting/entries/7', { replaceUrl: true, queryParams: {}, state: { closeTo: 'list' } });
    expect(left()).toBe(false);
  });

  it('drops member responses that belong to a previous entry', async () => {
    const { el } = await open('/accounting/entries/7/edit');
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    httpMock.expectOne(r => r.method === 'GET' && r.url === '/api/accounting/entries/7').flush(SPLIT_SEVEN);
    settle();
    const memberRequests = httpMock.match(r => r.method === 'GET' && r.url === '/api/accounting/entries/8');
    expect(memberRequests.length).toBe(1);

    await harness.navigateByUrl('/accounting/entries/9/edit');
    settle();
    respond(
      '/api/accounting/entries/9',
      makeEntryDetail({ id: 9, account_id: 2, category_id: 12, name: '晚餐', amount: '-250.0000' }),
    );
    // Entry 7's member answers last. switchMap has unsubscribed it; if it were still live, the loadId guard drops it.
    memberRequests.filter(request => !request.cancelled).forEach(request => request.flush(SPLIT_EIGHT));
    settle();
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('晚餐');
    expect(form.children().map(child => child.id)).toEqual([9]);
    expect(form.groupId()).toBeNull();
    expect(el.querySelector('[data-bubble="parent"]')).toBeNull();

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const put = httpMock.expectOne(r => r.method === 'PUT');
    expect(put.request.url).toBe('/api/accounting/entries/9');
    put.flush(makeEntryDetail({ id: 9 }));
    settle();
  });
  /** The transfer panel's own category request carries `kind=transfer_out`; the form asks for the same tree. */
  function respondTransferCategories(): void {
    respond('/api/accounting/categories', [makeCategory({ id: 40, kind: 'transfer_out', name: '轉帳', icon: '⇄' })]);
  }

  function typeInto(el: HTMLElement, selector: string, value: string): void {
    const input = el.querySelector(selector) as HTMLInputElement;
    input.value = value;
    input.dispatchEvent(new Event('input'));
    input.dispatchEvent(new Event('blur'));
    settle();
  }

  it('asks for the transfer category tree once (the panel owns it)', async () => {
    await open('/accounting/entry?kind=transfer');
    const trees = httpMock.match(r => r.url === '/api/accounting/categories').filter(request => !request.cancelled);
    expect(trees.map(r => r.request.params.get('kind'))).toEqual(['transfer_out']);
    trees.forEach(r => r.flush([makeCategory({ id: 40, kind: 'transfer_out', name: '轉帳' })]));
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    httpMock.expectNone(r => r.url === '/api/accounting/categories');
  });

  it('records a transfer from the 轉帳 tab with the shared name and date tiles', async () => {
    const { el, left } = await open('/accounting/entry?kind=transfer');
    respondTransferCategories();
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

    expect(el.querySelector('app-category-picker')).toBeNull();
    expect(el.querySelector('.account-picker')).toBeNull();
    typeInto(el, 'app-transfer-panel .out-amount', '3000');
    typeInto(el, '.name-input', ' 繳卡費 ');
    expect((el.querySelector('app-transfer-panel .in-amount') as HTMLInputElement).value).toBe('3000');

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/transfers');
    expect(req.request.body).toMatchObject({
      from_account_id: 1,
      to_account_id: 2,
      out_amount: '3000',
      in_amount: '3000',
      category_id: 40,
      name: '繳卡費',
      entry_date: '2026-10-02',
      entry_time: '14:42',
      reward_rule_ids: [],
    });
    const cleared = pendingClose();
    const panel = harness.routeDebugElement!.query(By.directive(TransferPanelComponent)).componentInstance as TransferPanelComponent;
    panel.fromId.set(2); panel.toId.set(1); settle();
    req.flush({ transfer_group_id: 'g-1', out_entry_id: 1, in_entry_id: 2 });
    settle();
    expect(JSON.parse(localStorage.getItem(RECENT_ACCOUNTS_KEY)!)).toEqual([1, 2]);
    cleared();
    expect(left()).toBe(true);
  });

  it('saves once on ⏎ in the transfer amount and keeps the form on a panel validation error', async () => {
    const { el } = await open('/accounting/entry?kind=transfer');
    respondTransferCategories();
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

    const out = el.querySelector('app-transfer-panel .out-amount') as HTMLInputElement;
    out.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    settle();
    httpMock.expectNone(r => r.method === 'POST');
    expect(el.querySelector('.transfer-error')?.textContent).toContain('請輸入轉出金額');
    expect((el.querySelector('button.save') as HTMLButtonElement).disabled).toBe(false);

    out.value = '500';
    out.dispatchEvent(new Event('input'));
    out.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    settle();
    httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/transfers').flush({});
    settle();
  });

  it('starts the next transfer blank after ⇧⏎ (連續記帳)', async () => {
    const { el, left } = await open('/accounting/entry?kind=transfer');
    respondTransferCategories();
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    typeInto(el, 'app-transfer-panel .out-amount', '800');

    const out = el.querySelector('app-transfer-panel .out-amount') as HTMLInputElement;
    out.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true }));
    settle();
    const cleared = pendingClose();
    httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/transfers').flush({});
    settle();

    cleared();
    expect(left()).toBe(false);
    expect(text(el.querySelector('.kind-tab.on'))).toBe('轉帳');
    expect((el.querySelector('app-transfer-panel .out-amount') as HTMLInputElement).value).toBe('');
  });

  it('edits both legs of a loaded transfer and saves them with PUT', async () => {
    const { el, left } = await open('/accounting/entries/8/edit');
    const inLeg = makeEntryDetail({
      id: 8,
      kind: 'transfer_in',
      account_id: 2,
      amount: '5000.0000',
      category_id: 40,
      name: '繳卡費',
      transfer_group_id: 'g-7',
      transfer_counterpart: makeEntry({ id: 7, kind: 'transfer_out', account_id: 1 }),
    });
    respond('/api/accounting/entries/8', inLeg);
    respond('/api/accounting/entries/7', { ...inLeg, id: 7, kind: 'transfer_out', account_id: 1, amount: '-5000.0000' });
    respondTransferCategories();

    expect(text(el.querySelector('.kind-tab.on'))).toBe('轉帳');
    const tabs = Array.from(el.querySelectorAll<HTMLButtonElement>('.kind-tab'));
    expect(tabs.filter(tab => tab.disabled).map(tab => text(tab))).toEqual(['支出', '收入', '應收款項', '應付款項', '系統']);
    expect(el.querySelector('app-transfer-panel .from-picker .acct-trigger')!.getAttribute('data-value')).toBe('1');
    expect((el.querySelector('app-transfer-panel .out-amount') as HTMLInputElement).value).toBe('5000');
    expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('繳卡費');

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const put = httpMock.expectOne(r => r.method === 'PUT');
    expect(put.request.url).toBe('/api/accounting/transfers/g-7');
    expect(put.request.body).toMatchObject({ from_account_id: 1, to_account_id: 2, out_amount: '5000', category_id: 40 });
    put.flush({});
    settle();
    expect(left()).toBe(true);
  });

  it('shows new rewards, existing adjustments and net for a transfer and confirms the same plan (#585)', async () => {
    const { el, left } = await open('/accounting/entries/8/edit');
    const inLeg = makeEntryDetail({ id: 8, kind: 'transfer_in', account_id: 2, amount: '1000.0000',
      category_id: 40, transfer_group_id: 'g-7',
      transfer_counterpart: makeEntry({ id: 7, kind: 'transfer_out', account_id: 1 }) });
    respond('/api/accounting/entries/8', inLeg);
    respond('/api/accounting/entries/7', { ...inLeg, id: 7, kind: 'transfer_out', account_id: 1, amount: '-1000.0000' });
    respondTransferCategories();
    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const first = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/transfers/g-7');
    const body = structuredClone(first.request.body);
    first.flush({ message: `first_reward_unconfirmed: ${JSON.stringify({
      new_items: [{ entry_id: 7, rule_id: 12, rule_name: '規則乙', amount: '1',
        window_start: '2026-02-16', window_end: '2026-03-15' },
      { entry_id: 7, rule_id: 13, rule_name: '規則丙', amount: '5',
        window_start: '2026-02-16', window_end: '2026-03-15' }],
      adjustments: [{ accrual_id: 41, entry_id: 19, rule_id: 12, rule_name: '規則乙',
        window_start: '2026-02-16', window_end: '2026-03-15', before: '8', after: '4' }], total: '2', first_reward_token: '0000-transfer-plan',
    })}` }, { status: 409, statusText: 'Conflict' });
    settle();
    const dialog = el.querySelector('.first-reward-dialog')!;
    expect(dialog.textContent).toContain('新增回饋');
    expect(dialog.textContent).toContain('既有回饋調整');
    expect(dialog.textContent).toContain('記錄 #19・規則乙（#12，2026-02-16～2026-03-15）：8 → 4');
    expect(dialog.textContent).toContain('淨變動：2');
    (dialog.querySelector('.first-reward-confirm') as HTMLButtonElement).click();
    settle();
    const second = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/transfers/g-7');
    expect(second.request.body).toEqual(body);
    expect(second.request.params.get('confirm_first_reward')).toBe('true');
    expect(second.request.params.get('first_reward_token')).toBe('0000-transfer-plan');
    second.flush({});
    settle();
    expect(left()).toBe(true);
  });

  for (const action of ['cancel', 'confirm'] as const) {
    it(`reopens a transfer first-reward dialog on an updated preview and ${action === 'cancel' ? 'sends nothing on cancel' : 'resends only the new token on confirm'} (#585)`, async () => {
      const { el, left } = await open('/accounting/entries/8/edit');
      const inLeg = makeEntryDetail({ id: 8, kind: 'transfer_in', account_id: 2, amount: '1000.0000',
        category_id: 40, transfer_group_id: 'g-7',
        transfer_counterpart: makeEntry({ id: 7, kind: 'transfer_out', account_id: 1 }) });
      respond('/api/accounting/entries/8', inLeg);
      respond('/api/accounting/entries/7', { ...inLeg, id: 7, kind: 'transfer_out', account_id: 1, amount: '-1000.0000' });
      respondTransferCategories();
      const preview = (before: string, total: string, token: string) => ({
        message: `first_reward_unconfirmed: ${JSON.stringify({
          new_items: [
            { entry_id: 7, rule_id: 12, rule_name: '規則乙', amount: '1', window_start: '2026-02-16', window_end: '2026-03-15' },
            { entry_id: 7, rule_id: 13, rule_name: '規則丙', amount: '5', window_start: '2026-02-16', window_end: '2026-03-15' },
          ],
          adjustments: [{ accrual_id: 41, entry_id: 19, rule_id: 12, rule_name: '規則乙',
            window_start: '2026-02-16', window_end: '2026-03-15', before, after: '4' }],
          total,
          first_reward_token: token,
        })}`,
      });

      (el.querySelector('button.save') as HTMLButtonElement).click();
      settle();
      const first = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/transfers/g-7');
      const body = structuredClone(first.request.body);
      first.flush(preview('8', '2', '0000-transfer-a'), { status: 409, statusText: 'Conflict' });
      settle();

      (el.querySelector('.first-reward-confirm') as HTMLButtonElement).click();
      settle();
      const second = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/transfers/g-7');
      expect(second.request.body).toEqual(body);
      expect(second.request.params.get('confirm_first_reward')).toBe('true');
      expect(second.request.params.getAll('first_reward_token')).toEqual(['0000-transfer-a']);
      second.flush(preview('7', '3', '0000-transfer-b'), { status: 409, statusText: 'Conflict' });
      settle();

      expect(el.querySelector('.form-error')).toBeNull();
      const reopened = el.querySelector('.first-reward-dialog')!;
      expect(reopened).not.toBeNull();
      expect(reopened.textContent).toContain('記錄 #19・規則乙（#12，2026-02-16～2026-03-15）：7 → 4');
      expect(reopened.textContent).toContain('淨變動：3');

      if (action === 'cancel') {
        (reopened.querySelector('.first-reward-cancel') as HTMLButtonElement).click();
        settle();
        expect(el.querySelector('.first-reward-dialog')).toBeNull();
        httpMock.expectNone(r => r.url === '/api/accounting/transfers/g-7');
        expect(left()).toBe(false);
        return;
      }

      (reopened.querySelector('.first-reward-confirm') as HTMLButtonElement).click();
      settle();
      expect(el.querySelector('.first-reward-dialog')).toBeNull();
      const third = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/transfers/g-7');
      expect(third.request.body).toEqual(body);
      expect(third.request.params.get('confirm_first_reward')).toBe('true');
      expect(third.request.params.getAll('first_reward_token')).toEqual(['0000-transfer-b']);
      third.flush({});
      settle();
      expect(left()).toBe(true);
    });
  }

  it('saves a transfer with a stored fee and discount again after a failed save, with the same fields, and clears the error', async () => {
    const { el, left } = await open('/accounting/entries/8/edit');
    const inLeg = makeEntryDetail({
      id: 8, kind: 'transfer_in', account_id: 2, amount: '5000.0000', category_id: 40, transfer_group_id: 'g-7',
      transfer_counterpart: makeEntry({ id: 7, kind: 'transfer_out', account_id: 1 }),
      children: [makeEntry({ id: 81, kind: 'discount', account_id: 2, amount: '20.0000', parent_entry_id: 8 })],
    });
    respond('/api/accounting/entries/8', inLeg);
    respond('/api/accounting/entries/7', {
      ...inLeg, id: 7, kind: 'transfer_out', account_id: 1, amount: '-5000.0000',
      children: [makeEntry({ id: 71, kind: 'fee', account_id: 1, amount: '-15.0000', parent_entry_id: 7 })],
    });
    respondTransferCategories();

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const first = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/transfers/g-7');
    expect(first.request.params.keys()).toEqual([]);
    expect(first.request.body).toMatchObject({
      out_fee: { amount: '15', name: '手續費' }, out_discount: null, in_fee: null, in_discount: { amount: '20', name: '折扣' },
    });
    first.flush({ code: 'conflict', message: 'retry: leg 7 changed', trace_id: 't-1' }, { status: 409, statusText: 'Conflict' });
    settle();
    expect(text(el.querySelector('.form-error'))).toBe('記錄剛被更新，請重新載入後再試');
    expect(left()).toBe(false);

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const second = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/transfers/g-7');
    expect(el.querySelector('.form-error')).toBeNull();
    expect(second.request.params.keys()).toEqual([]);
    expect(second.request.body).toEqual(first.request.body);
    second.flush({});
    settle();
    expect(left()).toBe(true);
  });

  it('saves a fee changed through the fee sheet on an entry with a stored fee, without confirming a drop (#396)', async () => {
    const { el, left } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({
      id: 9, account_id: 2, category_id: 12, amount: '-170.0000',
      children: [makeEntry({ id: 10, kind: 'fee', account_id: 2, amount: '-5.0000', parent_entry_id: 9 })],
    }));
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    expect(text(el.querySelector('.chip.fee'))).toContain('手續費');

    (el.querySelector('.fee-open') as HTMLButtonElement).click();
    settle();
    expect((el.querySelector('app-fee-sheet .fee-amount') as HTMLInputElement).value).toBe('5');
    typeInto(el, 'app-fee-sheet .fee-amount', '8');
    (el.querySelector('app-fee-sheet .sheet-confirm') as HTMLButtonElement).click();
    settle();
    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();

    const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9');
    expect(put.request.params.keys()).toEqual([]);
    expect(put.request.body).toMatchObject({ account_id: 2, amount: '170', fee: { amount: '8', name: null }, discount: null });
    put.flush(makeEntryDetail({ id: 9 }));
    settle();
    expect(left()).toBe(true);
  });

  it('confirms the drop of a stored fee and discount that a move to another currency cleared (#396)', async () => {
    const { el, left } = await open('/accounting/entries/9/edit', 'phone', FX_ACCOUNTS);
    respond('/api/accounting/entries/9', makeEntryDetail({
      id: 9, account_id: 2, category_id: 12, amount: '-170.0000',
      children: [
        makeEntry({ id: 10, kind: 'fee', account_id: 2, amount: '-5.0000', parent_entry_id: 9 }),
        makeEntry({ id: 11, kind: 'discount', account_id: 2, amount: '3.0000', parent_entry_id: 9 }),
      ],
    }));
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    chooseAccount(el, 4);
    expect(text(el.querySelector('.form-notice'))).toBe('已清除手續費與折扣（帳戶幣別變更）');
    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();

    const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9');
    expect(put.request.params.get('drop_children')).toBe('true');
    expect(put.request.params.keys()).toEqual(['drop_children']);
    expect(put.request.body).toMatchObject({ account_id: 4, amount: '170', fee: null, discount: null });
    put.flush(makeEntryDetail({ id: 9, account_id: 4 }));
    settle();
    expect(left()).toBe(true);
  });

  it('refuses to save an edited transfer leg whose counterpart is missing', async () => {
    const { el } = await open('/accounting/entries/8/edit');
    respond(
      '/api/accounting/entries/8',
      makeEntryDetail({ id: 8, kind: 'transfer_in', account_id: 2, amount: '5000.0000', transfer_group_id: 'g-7' }),
    );
    respondTransferCategories();

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    httpMock.expectNone(r => r.method === 'POST' || r.method === 'PUT');
    expect(el.querySelector('.form-error')?.textContent).toContain('找不到轉帳的另一筆');
  });

  it('offers ＋ to convert an editable single entry, but not one the server would refuse', async () => {
    const { el } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, category_id: 12, amount: '-250.0000' }));
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    expect((el.querySelector('.strip .add') as HTMLButtonElement).disabled).toBe(false);

    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    await harness.navigateByUrl('/accounting/entries/10/edit');
    settle();
    respond('/api/accounting/entries/10', makeEntryDetail({
      id: 10, account_id: 2, category_id: 12, settled_by: [makeEntryDetail({ id: 11, is_settlement: true })],
    }));
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    expect(el.querySelector('.strip .add')).toBeNull();
    expect(text(el.querySelector('.bubble-hint'))).toBe('此記錄不能拆帳');
    expect(form.children()[0].protected).toBe(false);
  });
  it('＋ adds a child with the main grid open; Esc from that unselected grid asks about the dirty draft', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    (el.querySelector('.strip .add') as HTMLButtonElement).click();
    settle();
    // The inherited account's settings were already read in this navigation.
    httpMock.expectNone('/api/accounting/accounts/2');
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.children()).toHaveLength(2);
    expect(form.children()[1]).toMatchObject({ kind: 'expense', accountId: 2, categoryId: null });
    expect(el.querySelector('app-category-picker .grid')).not.toBeNull();

    el.querySelector('app-category-picker .grid .cat')!
      .dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    settle();
    expect(text(el.querySelector('.discard-strip'))).toContain('放棄未儲存的內容？');
    expect(left()).toBe(false);
    expect(harness.routeNativeElement?.querySelector('.entry-form')).not.toBeNull();
  });

  it('forgets the split group when a reload finds the entry no longer in one', async () => {
    const { el } = await open('/accounting/entries/7/edit');
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    respond('/api/accounting/entries/7', SPLIT_SEVEN);
    respond('/api/accounting/entries/8', SPLIT_EIGHT);
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    expect(form.groupId()).toBe(4);

    form.reload();
    settle();
    respond('/api/accounting/entries/7', { ...SPLIT_SEVEN, group: null, group_members: [] });
    expect(form.groupId()).toBeNull();
    expect(form.children().map(child => child.id)).toEqual([7]);

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const put = httpMock.expectOne(r => r.method === 'PUT');
    expect(put.request.url).toBe('/api/accounting/entries/7');
    put.flush(makeEntryDetail({ id: 7 }));
    settle();
  });
  // ---- C1: the FX state follows the account currency ------------------------------------------------------------

  /** Opens the 幣種 sheet on the current account, picks JPY (online rate flushed), types ¥5,390 and `field`. */
  function convertYen(el: HTMLElement, field: '.fx-converted' | '.fx-rate', value: string): void {
    (el.querySelector('button.cur') as HTMLButtonElement).click();
    settle();
    const currency = el.querySelector('.fx-currency') as HTMLSelectElement;
    currency.value = 'JPY';
    currency.dispatchEvent(new Event('change'));
    settle();
    httpMock
      .expectOne(r => r.url === '/api/accounting/fx-rate')
      .flush({ date: '2026-10-02', base: 'JPY', quote: 'TWD', rate: '0.2163000000', source: 'cache' });
    settle();
    for (const [selector, text] of [['.fx-original', '5390'], [field, value]]) {
      const input = el.querySelector(selector) as HTMLInputElement;
      input.value = text;
      input.dispatchEvent(new Event('input'));
      settle();
    }
    (el.querySelector('.fx-confirm') as HTMLButtonElement).click();
    settle();
  }

  function chooseAccount(el: HTMLElement, id: number): void {
    pick(el, id);
    respond(`/api/accounting/accounts/${id}`, makeAccountDetail({ id }));
  }


  it('drops a fixed FX conversion (and the fee) when the account moves to the original currency', async () => {
    const { el } = await open('/accounting/entry', 'phone', FX_ACCOUNTS);
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    convertYen(el, '.fx-converted', '1166');
    form.fee.set({ amount: '30', name: null });
    settle();

    chooseAccount(el, 4);

    expect(form.fx()).toBeNull();
    expect(text(el.querySelector('.amount-value'))).toBe('5,390');
    expect(text(el.querySelector('.form-notice'))).toBe('已清除手續費與折扣（帳戶幣別變更）');
    keys(el, '✓');
    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(req.request.body).toMatchObject({
      account_id: 4,
      amount: '5390',
      original_amount: null,
      original_currency: null,
      fx_rate: null,
      fee: null,
      discount: null,
    });
    req.flush(makeEntryDetail({ id: 99 }));
    settle();
  });

  it('resets a manual FX rate to the online rate when the account moves to a third currency', async () => {
    const { el } = await open('/accounting/entry', 'phone', FX_ACCOUNTS);
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    convertYen(el, '.fx-rate', '0.25');

    chooseAccount(el, 5);
    // The reset conversion is online: the child's reconciler asks for the display quote of the new pair.
    respond('/api/accounting/fx-rate', { date: '2026-10-02', base: 'JPY', quote: 'USD', rate: '0.0067', source: 'cache' });

    expect(text(el.querySelector('.form-notice'))).toBe('已重設匯率（帳戶幣別變更）');
    expect(text(el.querySelector('button.cur'))).toBe('JPY');
    keys(el, '✓');
    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(req.request.body).toMatchObject({
      account_id: 5,
      amount: null,
      original_amount: '5390',
      original_currency: 'JPY',
      fx_rate: null,
    });
    req.flush(makeEntryDetail({ id: 99 }));
    settle();
    // Quick amounts are remembered in the typed (original) currency, never mixed into the account's USD.
    expect(JSON.parse(localStorage.getItem('hh.accounting.amounts.12.JPY')!)).toEqual([5390]);
    expect(localStorage.getItem('hh.accounting.amounts.12.USD')).toBeNull();
  });

  it('applies the same FX reset when a category pick moves the account', async () => {
    const { el } = await open('/accounting/entry', 'phone', FX_ACCOUNTS);
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    respond('/api/accounting/categories', [{ ...FOOD, children: [LUNCH, STEAK] }]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    convertYen(el, '.fx-converted', '1166');

    tap(el, '.cat', '飲食');
    tap(el, '.cat', '牛排');
    respond('/api/accounting/accounts/5', makeAccountDetail({ id: 5 }));
    respond('/api/accounting/fx-rate', { date: '2026-10-02', base: 'JPY', quote: 'USD', rate: '0.0067', source: 'cache' });

    expect(form.accountId()).toBe(5);
    expect(text(el.querySelector('.form-notice'))).toBe('已重設匯率（帳戶幣別變更）');
    expect(text(el.querySelector('button.cur'))).toBe('JPY');
    keys(el, '✓');
    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(req.request.body).toMatchObject({
      account_id: 5,
      category_id: 14,
      amount: null,
      original_amount: '5390',
      original_currency: 'JPY',
      fx_rate: null,
    });
    req.flush(makeEntryDetail({ id: 99 }));
    settle();
  });

  it('drops the conversion when a category pick moves the account to the original currency', async () => {
    const { el } = await open('/accounting/entry', 'phone', FX_ACCOUNTS);
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    respond('/api/accounting/categories', [{ ...FOOD, children: [LUNCH, RAMEN] }]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    convertYen(el, '.fx-converted', '1166');

    tap(el, '.cat', '飲食');
    tap(el, '.cat', '拉麵');
    respond('/api/accounting/accounts/4', makeAccountDetail({ id: 4 }));

    expect(form.accountId()).toBe(4);
    expect(form.fx()).toBeNull();
    keys(el, '✓');
    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(req.request.body).toMatchObject({
      account_id: 4,
      category_id: 13,
      amount: '5390',
      original_amount: null,
      original_currency: null,
      fx_rate: null,
    });
    req.flush(makeEntryDetail({ id: 99 }));
    settle();
  });
  // ---- C2: editing a split member -------------------------------------------------------------------------------

  it('edits split member 2 keeping the group fields, member order and stable ids, then lands on its id', async () => {
    const group = { ...SPLIT_GROUP, name: '聚餐', merchant: '鼎泰豐', description: '週五聚餐' };
    const members = [makeGroupMember({ id: 7 }), makeGroupMember({ id: 8 })];
    const shared = { entry_date: '2026-09-30', entry_time: '19:00:00', posted_date: '2026-09-30', group, group_members: members };
    const seven = { ...SPLIT_SEVEN, ...shared, merchant: '鼎泰豐' };
    const eight = makeEntryDetail({
      ...shared,
      id: 8,
      kind: 'receivable',
      account_id: 2,
      category_id: 12,
      name: null,
      amount: '-100.0000',
      counterparty: 'Alan',
      counterparty_id: 5,
      description: '代墊 Alan',
    });
    const { el } = await open('/accounting/entries/8/edit');
    respond('/api/accounting/entries/8', eight);
    respond('/api/accounting/entries/7', seven);
    respond('/api/accounting/categories', [makeCategory({ id: 50, kind: 'receivable', name: '應收款項' })]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    form.counterparties.set([{ id: 5, name: 'Alan', open_amounts: [], moze_id: null } as never]);
    keys(el, '⌫', '⌫', '⌫', '1', '2', '0');

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/splits/4');
    expect(put.request.body).toMatchObject({
      name: '聚餐',
      merchant: '鼎泰豐',
      description: '週五聚餐',
      entry_date: '2026-09-30',
      entry_time: '19:00:00',
    });
    const body = put.request.body.members;
    expect(body.map((line: { id: number }) => line.id)).toEqual([7, 8]);
    expect(body.map((line: { amount: string }) => line.amount)).toEqual(['200', '120']);
    expect(body[1]).toMatchObject({
      kind: 'receivable', counterparty_id: 5, description: '代墊 Alan', entry_date: '2026-09-30', entry_time: '19:00:00',
    });
    expect(form.isDirty()).toBe(true);
    const cleared = pendingClose();
    put.flush({ group_id: 4, member_ids: [7, 8], members: form.children().map(child => ({ id: child.id!, client_key: child.key })) });
    settle();
    cleared();
    expect(form.isDirty()).toBe(false);
    await Promise.all(navigate!.mock.results.map(result => result.value));

    expectNavigatedTo('/accounting/entries/8', { replaceUrl: true, queryParams: {}, state: { closeTo: 'list' } });
    expect(TestBed.inject(Router).url).toBe('/accounting/entries/8');
    expect(TestBed.inject(Location).back).not.toHaveBeenCalled();
  });

  it('closes the saved split member detail to the timeline, not back to the edit page', async () => {
    TestBed.inject(Router).resetConfig(
      ROUTES.map(route => (route.path === 'accounting/entries/:id' ? { ...route, component: EntryDetailComponent } : route)),
    );
    const group = { ...SPLIT_GROUP, name: '聚餐' };
    const members = [makeGroupMember({ id: 7 }), makeGroupMember({ id: 8 })];
    const { el } = await open('/accounting/entries/8/edit');
    respond('/api/accounting/entries/8', { ...SPLIT_EIGHT, group, group_members: members });
    respond('/api/accounting/entries/7', { ...SPLIT_SEVEN, group, group_members: members });
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/splits/4')
      .flush({ group_id: 4, member_ids: [7, 8], members: form.children().map(child => ({ id: child.id!, client_key: child.key })) });
    settle();
    await Promise.all(navigate!.mock.results.map(result => result.value));
    expect(TestBed.inject(Router).url).toBe('/accounting/entries/8');
    settle();
    respond('/api/accounting/entries/8', { ...SPLIT_EIGHT, group, group_members: members });
    httpMock.match(r => r.method === 'GET' && r.url === '/api/accounting/accounts').forEach(request => request.flush(ACCOUNTS));
    settle();

    (harness.routeNativeElement!.querySelector('.close') as HTMLButtonElement).click();
    await Promise.all(navigate!.mock.results.map(result => result.value));

    expect(TestBed.inject(Location).back).not.toHaveBeenCalled();
    expect(TestBed.inject(Router).url).toBe('/accounting');
  });

  it('uses the parent date for every member when the owner changed it, deriving an equal posting date', async () => {
    const group = { ...SPLIT_GROUP, name: '聚餐', merchant: null, description: null };
    const members = [makeGroupMember({ id: 7 }), makeGroupMember({ id: 8 })];
    const shared = { entry_date: '2026-09-30', entry_time: null, posted_date: '2026-09-30', group, group_members: members };
    const { el } = await open('/accounting/entries/8/edit');
    respond('/api/accounting/entries/8', { ...SPLIT_EIGHT, ...shared });
    respond('/api/accounting/entries/7', { ...SPLIT_SEVEN, ...shared });
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    // A split child has no date tile: the dates are the parent's.
    expect(el.querySelector('.date-input')).toBeNull();
    (el.querySelector('[data-bubble="parent"]') as HTMLButtonElement).click();
    settle();
    const date = el.querySelector('[aria-label="整筆日期"]') as HTMLInputElement;
    date.value = '2026-09-29';
    date.dispatchEvent(new Event('change'));
    settle();

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/splits/4');
    expect(put.request.body.entry_date).toBe('2026-09-29');
    expect(put.request.body.members.map((line: { entry_date: string }) => line.entry_date)).toEqual(['2026-09-29', '2026-09-29']);
    expect(put.request.body.members.map((line: { posted_date: string | null }) => line.posted_date)).toEqual([null, null]);
    expect(put.request.body.members.map((line: { amount: string }) => line.amount)).toEqual(['200', '100']);
    put.flush({ group_id: 4, member_ids: [7, 8], members: form.children().map(child => ({ id: child.id!, client_key: child.key })) });
    settle();
    // Saved as the parent: the group view of the split replaces the form, not a member's detail.
    await vi.waitFor(() => expect(TestBed.inject(Router).url).toBe('/accounting/entries/7/group'));
  });
  it('shows the effective rate and 固定 for a fixed converted amount, and 重新換算 goes back online', async () => {
    const { el } = await open('/accounting/entries/9/edit');
    respond(
      '/api/accounting/entries/9',
      makeEntryDetail({
        id: 9,
        account_id: 2,
        category_id: 12,
        amount: '-1166.0000',
        original_amount: '-5390.0000',
        original_currency: 'JPY',
        fx_rate: '0.2163265306',
        fx_source: 'manual',
      }),
    );
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    expect(text(el.querySelector('.foot'))).toBe('¥5,390 × 0.2163 = $1,166');
    expect(el.querySelector('.fx-fixed')).toBeNull();

    keys(el, 'C', '6', '0', '0', '0');
    expect(text(el.querySelector('.foot'))).toBe('¥6,000 × 0.1943 = $1,166 固定重新換算');
    expect(text(el.querySelector('.fx-fixed'))).toBe('固定');

    (el.querySelector('.fx-recompute') as HTMLButtonElement).click();
    settle();
    const rate = httpMock.expectOne(r => r.url === '/api/accounting/fx-rate');
    expect(rate.request.params.get('base')).toBe('JPY');
    rate.flush({ date: '2026-10-02', base: 'JPY', quote: 'TWD', rate: '0.2163000000', source: 'cache' });
    settle();
    expect(text(el.querySelector('.foot'))).toBe('¥6,000 × 0.2163 = $1,298');

    (el.querySelector('button.save') as HTMLButtonElement).click();
    settle();
    const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9');
    expect(put.request.body).toMatchObject({ amount: null, original_amount: '6000', original_currency: 'JPY', fx_rate: null });
    put.flush(makeEntryDetail({ id: 9 }));
    settle();
  });
  it('shows fee and discount in the account currency on the chips and in the footer', async () => {
    const { el } = await open('/accounting/entry');
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    keys(el, '1', '1', '6', '6');
    form.fee.set({ amount: '30', name: null });
    form.discount.set({ amount: '1000', name: '折價券' });
    settle();

    const chips = Array.from(el.querySelectorAll('.chips .chip:not(.rule-chip)')).map(chip => text(chip));
    expect(chips).toEqual(['手續費 −$30', '折價券 +$1,000']);
    expect(text(el.querySelector('.foot'))).toBe('手續費 −$30 · 折扣 +$1,000 · 總額 −$196');
  });
  for (const mode of ['phone', 'sheet', 'panes'] as const) {
    it(`draws one ✕ at the header's top-right, a 44px target, in the ${mode} layout`, async () => {
      const { el, left } = await open('/accounting/entry', mode);
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      const topbar = el.querySelector<HTMLElement>('.topbar')!;
      const closes = Array.from(el.querySelectorAll('button')).filter(button => text(button) === '✕');
      expect(closes).toEqual([topbar.querySelector('.cancel')]);
      const cancel = closes[0] as HTMLButtonElement;
      // The header's last cell, drawn after ✓ (CSS order); still the form's first control in the DOM.
      expect(cancel.parentElement).toBe(topbar.lastElementChild);
      expect(cancel.parentElement!.classList).toContain('topbar-end');
      expect(getComputedStyle(cancel).order).toBe('1');
      expect(getComputedStyle(cancel.parentElement!.querySelector('.save')!).order).not.toBe('1');
      expect(getComputedStyle(cancel).width).toBe('44px');
      expect(getComputedStyle(cancel).height).toBe('44px');
      // Sticky: it stays in reach while the pane / sheet scrolls.
      expect(getComputedStyle(topbar).position).toBe('sticky');
      cancel.click(); settle();
      expect(left()).toBe(true);
    });
  }
  it('still shows 入帳日 for a new single entry and sends posted_date', async () => {
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    keys(el, '1', '7', '0');
    const posted = el.querySelector('.event-type ~ .schedule-block .posted-input') as HTMLInputElement;
    expect(posted).not.toBeNull();
    posted.value = '2026-10-05';
    posted.dispatchEvent(new Event('change'));
    settle();
    keys(el, '✓');
    const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(req.request.body).toMatchObject({ entry_date: '2026-10-02', posted_date: '2026-10-05' });
    req.flush(makeEntryDetail({ id: 99, amount: '-170.0000', account_id: 2, category_id: 12 }));
    settle();
  });

  it.each(['週期', '分期'])('normalizes %s to 單次 when switching to system and saves a balance adjustment', async eventType => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.event-tab', eventType);
    const anchor = el.querySelector<HTMLInputElement>(eventType === '分期' ? '.sched-first' : '.sched-start')!;
    anchor.value = eventType === '分期' ? '2026-11-19' : '2026-10-15';
    anchor.dispatchEvent(new Event('change')); settle();
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    form.fieldErrors.set({ times: '分期至少 2 期' });
    form.error.set('排程欄位有誤'); settle();
    tap(el, '.kind-tab', '系統');
    const tabs = Array.from(el.querySelectorAll<HTMLButtonElement>('.event-tab'));
    expect(tabs.map(tab => tab.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false']);
    expect(tabs.map(tab => tab.getAttribute('aria-disabled'))).toEqual([null, 'true', 'true']);
    expect(tabs.map(tab => tab.getAttribute('tabindex'))).toEqual(['0', '-1', '-1']);
    expect(form.scheduleDraft().tab).toBe('single');
    expect(form.scheduleDraft().dayOfMonth).toBe(eventType === '分期' ? 2 : 15);
    expect(form.fieldErrors()).toEqual({});
    expect(el.querySelector('.form-error')).toBeNull();
    expect(el.querySelector('app-schedule-tabs')).toBeNull();
    keys(el, '2', '5', '0', '✓');
    const write = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/balance-adjustments');
    expect(write.request.body).toEqual({ account_id: 1, target_balance: '250', entry_date: '2026-10-02', entry_time: '14:42', description: null });
    httpMock.expectNone(r => r.url === '/api/accounting/schedules/definitions');
    const cleared = pendingClose();
    write.flush(makeEntryDetail({ id: 99, kind: 'balance_adjustment', account_id: 1, category_id: null }));
    settle(); cleared(); expect(left()).toBe(true);
  });

  it.each([false, true])('renders the shared system tile in component editing state %s without adding schedule fields', async editing => {
    const { el } = await open('/accounting/entry?kind=system');
    for (const request of httpMock.match(r => r.url === '/api/accounting/categories')) if (!request.cancelled) request.flush([]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    form.editing.set(editing); settle();
    const tabs = Array.from(el.querySelectorAll<HTMLButtonElement>('.event-tab'));
    expect(tabs.map(text)).toEqual(['單次', '週期', '分期']);
    expect(tabs.map(tab => tab.getAttribute('aria-disabled'))).toEqual([null, 'true', 'true']);
    tabs[1].click(); settle();
    expect(tabs[0].getAttribute('aria-selected')).toBe('true');
    expect(el.querySelector('app-schedule-tabs')).toBeNull();
    expect(el.querySelector('.posted-input')).toBeNull();
    expect(el.querySelectorAll('.event-type').length).toBe(1);
    expect(text(el.querySelector('.event-hint'))).toBe(editing ? '要改週期／分期，請到提醒中心的排程管理' : '');
  });

  it('preserves the unsupported balance_adjustment edit route and refuses a write', async () => {
    const { el } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, kind: 'balance_adjustment', account_id: 1, category_id: null }));
    for (const request of httpMock.match(r => r.url === '/api/accounting/categories')) if (!request.cancelled) request.flush([]);
    settle();
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.unsupported()).toBe('餘額調整請在明細頁處理');
    expect(el.querySelector('.target-tile')).toBeNull();
    form.save(false); settle();
    expect(text(el.querySelector('.form-error'))).toBe('餘額調整請在明細頁處理');
    httpMock.expectNone(r => r.method === 'POST' || r.method === 'PUT');
  });

  describe('unsaved input', () => {
    it('keeps a dirty draft when only the calendar month/day query changes, but restarts on a kind change', async () => {
      const { el } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
      typeInto(el, '.name-input', '午餐');
      expect(form.isDirty()).toBe(true);
      const startSpy = vi.spyOn(form as unknown as { start(...args: unknown[]): unknown }, 'start');

      await TestBed.inject(Router).navigate([], { queryParams: { month: '2026-10', day: '2026-10-05' }, queryParamsHandling: 'merge', replaceUrl: true });
      settle();
      expect(startSpy).not.toHaveBeenCalled();
      expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('午餐');
      expect(form.isDirty()).toBe(true);

      await TestBed.inject(Router).navigate([], { queryParams: { kind: 'income' }, queryParamsHandling: 'merge', replaceUrl: true });
      settle();
      expect(startSpy).toHaveBeenCalledTimes(1);
      httpMock.match(r => r.method === 'GET').forEach(request => request.flush([]));
    });

    it('is clean after load, dirty after typing a name, clean again after save-and-continue and after save', async () => {
      const { el, left } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
      expect(form.isDirty()).toBe(false);

      typeInto(el, '.name-input', '午餐');
      expect(form.isDirty()).toBe(true);

      tap(el, '.cat', '飲食');
      tap(el, '.cat', '午餐');
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
      keys(el, '1', '7', '0');
      form.save(true);
      settle();
      httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries')
        .flush(makeEntryDetail({ id: 99, amount: '-170.0000', account_id: 2, category_id: 12 }));
      settle();
      expect(left()).toBe(false);
      expect(form.isDirty()).toBe(false);

      typeInto(el, '.name-input', '晚餐');
      keys(el, '2', '0', '0');
      expect(form.isDirty()).toBe(true);
      form.save(false);
      settle();
      httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries')
        .flush(makeEntryDetail({ id: 100, amount: '-200.0000', account_id: 2, category_id: 12 }));
      settle();
      expect(left()).toBe(true);
      expect(form.isDirty()).toBe(false);
    });

    it('is clean right after an edit loads, even once its category and account detail arrive', async () => {
      const { el } = await open('/accounting/entries/9/edit');
      respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, category_id: 12, amount: '-170.0000' }));
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
      const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
      expect(form.isDirty()).toBe(false);
      typeInto(el, '.name-input', '改名');
      expect(form.isDirty()).toBe(true);
    });

    it('is clean after a transfer form loads and dirty once an amount is typed', async () => {
      const { el } = await open('/accounting/entry?kind=transfer');
      respondTransferCategories();
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
      expect(form.isDirty()).toBe(false);
      typeInto(el, 'app-transfer-panel .out-amount', '3000');
      expect(form.isDirty()).toBe(true);
    });
  });

  it('keeps an existing transfer clean when its categories arrive late, but tracks a category-only choice', async () => {
    const { el } = await open('/accounting/entries/8/edit');
    const inLeg = makeEntryDetail({ id: 8, kind: 'transfer_in', account_id: 2, amount: '5000.0000', category_id: 40,
      transfer_group_id: 'g-7', transfer_counterpart: makeEntry({ id: 7, kind: 'transfer_out', account_id: 1 }) });
    respond('/api/accounting/entries/8', inLeg);
    respond('/api/accounting/entries/7', { ...inLeg, id: 7, kind: 'transfer_out', account_id: 1, amount: '-5000.0000' });
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.isDirty()).toBe(false);
    respond('/api/accounting/categories', [makeCategory({ id: 40, kind: 'transfer_out', name: '轉帳' }),
      makeCategory({ id: 41, kind: 'transfer_out', name: '儲蓄' })]);
    expect(form.isDirty()).toBe(false);
    tap(el, 'app-transfer-panel .cat', '儲蓄');
    expect(form.isDirty()).toBe(true);
    form.save(false); settle();
    const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/transfers/g-7');
    expect(put.request.body.category_id).toBe(41);
    const cleared = pendingClose();
    put.flush({}); settle();
    cleared();
    expect(form.isDirty()).toBe(false);
  });

  it('excludes a new transfer category default arriving after the clean snapshot', async () => {
    await open('/accounting/entry?kind=transfer');
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.isDirty()).toBe(false);
    respondTransferCategories();
    expect(form.isDirty()).toBe(false);
  });

  it('keeps unsaved input dirty after a write fails', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食'); tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    keys(el, '1', '7', '0');
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.isDirty()).toBe(true);
    form.save(false); settle();
    httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries')
      .flush({}, { status: 500, statusText: 'Failed' }); settle();
    expect(form.isDirty()).toBe(true);
    expect(left()).toBe(false);
  });

    it('asks before ✕ or Esc drops a dirty draft on a phone; 留下 keeps it, 放棄 leaves', async () => {
      const { el, left } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      typeInto(el, '.name-input', '午餐');

      el.querySelector('.entry-form')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      settle();
      const strip = el.querySelector('.discard-strip')!;
      expect(text(strip)).toContain('放棄未儲存的內容？');
      expect(strip.getAttribute('role')).toBe('alertdialog');
      expect(document.activeElement).toBe(el.querySelector('.discard-stay'));
      expect(left()).toBe(false);

      (el.querySelector('.discard-stay') as HTMLButtonElement).click();
      settle();
      expect(el.querySelector('.discard-strip')).toBeNull();
      expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('午餐');

      (el.querySelector('.topbar .cancel') as HTMLButtonElement).click();
      settle();
      expect(el.querySelector('.discard-strip')).not.toBeNull();
      (el.querySelector('.discard-leave') as HTMLButtonElement).click();
      settle();
      expect(left()).toBe(true);
    });

    it('leaves without asking after save-and-continue', async () => {
      const { el, left } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      tap(el, '.cat', '飲食');
      tap(el, '.cat', '午餐');
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
      keys(el, '1', '7', '0');
      el.querySelector('.entry-form')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true }));
      settle();
      const cleared = pendingClose();
      httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries')
        .flush(makeEntryDetail({ id: 99, amount: '-170.0000', account_id: 2, category_id: 12 }));
      settle();

      cleared();
      el.querySelector('.entry-form')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      settle();
      expect(el.querySelector('.discard-strip')).toBeNull();
      expect(left()).toBe(true);
    });

    it('shows the strip when the layout asks to close the sheet over a dirty draft', async () => {
      const { el } = await open('/accounting/entry', 'sheet');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      typeInto(el, '.name-input', '午餐');
      const run = vi.fn();

      TestBed.inject(DirtyFormRegistry).requestClose(run);
      settle();
      expect(el.querySelector('.discard-strip')).not.toBeNull();
      expect(run).not.toHaveBeenCalled();
      (el.querySelector('.discard-leave') as HTMLButtonElement).click();
      settle();
      expect(run).toHaveBeenCalledTimes(1);
    });

    it('does not prompt when the pane moves to another record, and the new record starts clean', async () => {
      const { el, left } = await open('/accounting/entries/9/edit', 'sheet');
      respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, category_id: 12, amount: '-170.0000' }));
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
      typeInto(el, '.name-input', '改名');
      const pending = vi.fn();
      TestBed.inject(DirtyFormRegistry).requestClose(pending); settle();
      expect(el.querySelector('.discard-strip')).not.toBeNull();

      await harness.navigateByUrl('/accounting/entries/10/edit');
      settle();
      respond('/api/accounting/entries/10', makeEntryDetail({ id: 10, account_id: 2, category_id: 12, amount: '-80.0000' }));
      httpMock.match(r => r.url === '/api/accounting/accounts/2').forEach(req => req.flush(makeAccountDetail({ id: 2 })));
      settle();

      const current = harness.routeDebugElement!.componentInstance as EntryFormComponent;
      expect(harness.routeNativeElement!.querySelector('.discard-strip')).toBeNull();
      expect(left()).toBe(false);
      expect(current.isDirty()).toBe(false);
      expect(TestBed.inject(DirtyFormRegistry).promptOpen()).toBe(false);
      TestBed.inject(DirtyFormRegistry).confirmDiscard();
      expect(pending).not.toHaveBeenCalled();
    });

  it('guards a category-only edit of an existing transfer: stay retains the choice and discard leaves', async () => {
    const { el, left } = await open('/accounting/entries/8/edit');
    const inLeg = makeEntryDetail({ id: 8, kind: 'transfer_in', account_id: 2, amount: '5000.0000', category_id: 40,
      transfer_group_id: 'g-7', transfer_counterpart: makeEntry({ id: 7, kind: 'transfer_out', account_id: 1 }) });
    respond('/api/accounting/entries/8', inLeg);
    respond('/api/accounting/entries/7', { ...inLeg, id: 7, kind: 'transfer_out', account_id: 1, amount: '-5000.0000' });
    respond('/api/accounting/categories', [makeCategory({ id: 40, kind: 'transfer_out', name: '轉帳' }),
      makeCategory({ id: 41, kind: 'transfer_out', name: '儲蓄' })]);
    tap(el, 'app-transfer-panel .cat', '儲蓄');
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.isDirty()).toBe(true);
    (el.querySelector('.topbar .cancel') as HTMLButtonElement).click(); settle();
    expect(el.querySelector('.discard-strip')).not.toBeNull();
    expect(left()).toBe(false);
    (el.querySelector('.discard-stay') as HTMLButtonElement).click(); settle();
    expect(el.querySelector('app-transfer-panel .cat.on')?.textContent).toContain('儲蓄');
    expect(form.isDirty()).toBe(true);
    (el.querySelector('.topbar .cancel') as HTMLButtonElement).click(); settle();
    (el.querySelector('.discard-leave') as HTMLButtonElement).click(); settle();
    expect(left()).toBe(true);
  });

  it('clears a pending close and the snapshot after creating split entries', async () => {
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]); respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食'); tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 })); keys(el, '1', '7', '0');
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    form.addChild(); settle();
    tap(el, '.cat', '飲食'); tap(el, '.cat', '午餐'); keys(el, '5', '0');
    form.save(false); settle();
    const cleared = pendingClose();
    const post = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/splits');
    expect(post.request.body.members.map((member: { amount: string }) => member.amount)).toEqual(['170', '50']);
    post.flush({ group_id: 6, member_ids: [31, 32], members: form.children().map((child, i) => ({ id: 31 + i, client_key: child.key })) });
    settle(); cleared();
  });

    for (const overlay of [
      { name: 'fee', open: '.fee-open', host: 'app-fee-sheet' },
      { name: 'fx', open: 'button.cur', host: 'app-fx-sheet' },
    ]) {
      it(`Esc closes only the ${overlay.name} sheet; the next Esc asks about the dirty draft`, async () => {
        const { el, left } = await open('/accounting/entry');
        respond('/api/accounting/categories', [FOOD]);
        respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
        typeInto(el, '.name-input', '午餐');
        const opener = el.querySelector(overlay.open) as HTMLButtonElement;
        opener.focus(); opener.click();
        settle();
        expect(el.querySelector(overlay.host)).not.toBeNull();

        el.querySelector(`${overlay.host} .sheet`)!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
        settle();
        expect(el.querySelector(overlay.host)).toBeNull();
        expect(el.querySelector('.discard-strip')).toBeNull();
        expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('午餐');
        expect(left()).toBe(false);

        expect(document.activeElement).toBe(opener);
        document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
        settle();
        expect(el.querySelector('.discard-strip')).not.toBeNull();
        expect(left()).toBe(false);
        (el.querySelector('.discard-leave') as HTMLButtonElement).click();
        settle();
        expect(left()).toBe(true);
      });
    }

    it('with a clean draft, Esc closes the fee sheet and the next Esc cancels the form', async () => {
      const { el, left } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      const opener = el.querySelector('.fee-open') as HTMLButtonElement; opener.focus(); opener.click();
      settle();
      el.querySelector('app-fee-sheet .sheet')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      settle();
      expect(left()).toBe(false);
      expect(document.activeElement).toBe(opener);
      document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      settle();
      expect(left()).toBe(true);
    });

  for (const overlay of [
    { name: 'delete group', route: '/accounting/entries/7/edit', opener: '.delete-group', host: '.entry-form', modal: '.delete-group-dialog' },
    { name: 'transfer fee', route: '/accounting/entry?kind=transfer', opener: 'app-transfer-panel .out-tile .plus', host: 'app-transfer-panel', modal: '.overlay' },
  ]) {
    it(`contains Tab in ${overlay.name}, restores its opener, and sends the next Esc to the dirty form`, async () => {
      const { el, left } = await open(overlay.route);
      if (overlay.name === 'delete group') {
        respond('/api/accounting/entries/7', SPLIT_SEVEN);
        respond('/api/accounting/entries/8', SPLIT_EIGHT);
        respond('/api/accounting/categories', [FOOD]);
        respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
        (el.querySelector('[data-bubble="parent"]') as HTMLButtonElement).click(); settle();
        typeInto(el, '[aria-label="整筆名稱"]', '未儲存');
      } else {
        respondTransferCategories();
        respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
        typeInto(el, '.name-input', '未儲存');
      }
      const opener = el.querySelector<HTMLButtonElement>(overlay.opener)!;
      opener.focus(); opener.click(); settle();
      const modal = el.querySelector(`${overlay.host} ${overlay.modal}`)!;
      expect(modal.hasAttribute('data-overlay')).toBe(true);
      const controls = Array.from(modal.querySelectorAll<HTMLElement>('button, input, select')).filter(control => !(control as HTMLButtonElement).disabled);
      controls.at(-1)!.focus();
      const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
      document.activeElement!.dispatchEvent(tab); settle();
      expect(tab.defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(controls[0]);
      const back = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true });
      document.activeElement!.dispatchEvent(back); settle();
      expect(back.defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(controls.at(-1));
      document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })); settle();
      expect(el.querySelector(`${overlay.host} ${overlay.modal}`)).toBeNull();
      expect(document.activeElement).toBe(opener);
      expect(el.querySelector('.discard-strip')).toBeNull();
      document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })); settle();
      expect(el.querySelector('.discard-strip')).not.toBeNull();
      expect(left()).toBe(false);
      (el.querySelector('.discard-leave') as HTMLButtonElement).click(); settle();
      expect(left()).toBe(true);
    });
  }

  it('restores fee sheet focus to the first form control when the opener is removed', async () => {
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]); respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    const opener = el.querySelector<HTMLButtonElement>('.fee-open')!;
    opener.focus(); opener.click(); settle(); opener.remove();
    document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })); settle();
    expect(document.activeElement).toBe(el.querySelector('.topbar .cancel'));
    expect(el.querySelector('app-fee-sheet')).toBeNull();
  });

  it('留下 restores the original prompt opener across repeated close requests; subsequent Tab/Esc starts inside the form', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]); respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    typeInto(el, '.name-input', '未儲存');
    const opener = el.querySelector<HTMLInputElement>('.name-input')!; opener.focus();
    const registry = TestBed.inject(DirtyFormRegistry);
    const pending = vi.fn(); registry.requestClose(pending); settle();
    expect(document.activeElement).toBe(el.querySelector('.discard-stay'));
    registry.requestClose(pending); settle();
    (document.activeElement as HTMLButtonElement).click(); settle();
    expect(registry.promptOpen()).toBe(false);
    expect(document.activeElement).toBe(opener);
    expect(opener.value).toBe('未儲存');
    registry.confirmDiscard(); expect(pending).not.toHaveBeenCalled();
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    const keys = vi.spyOn(form, 'onKeydown');
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
    document.activeElement!.dispatchEvent(tab); settle();
    expect(keys).toHaveBeenCalledWith(tab);
    expect(tab.target).toBe(opener);
    document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })); settle();
    expect(el.querySelector('.discard-strip')).not.toBeNull();
    expect(left()).toBe(false);
    (el.querySelector('.discard-stay') as HTMLButtonElement).click(); settle();
    expect(document.activeElement).toBe(opener);
  });

  it('留下 falls back to the first form control when the saved opener was removed', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]); respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    typeInto(el, '.name-input', '未儲存');
    const opener = el.querySelector<HTMLInputElement>('.name-input')!; opener.focus();
    TestBed.inject(DirtyFormRegistry).requestClose(vi.fn()); settle(); opener.remove();
    (document.activeElement as HTMLButtonElement).click(); settle();
    expect(document.activeElement).toBe(el.querySelector('.topbar .cancel'));
    document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })); settle();
    expect(el.querySelector('.discard-strip')).not.toBeNull(); expect(left()).toBe(false);
    (el.querySelector('.discard-leave') as HTMLButtonElement).click(); settle(); expect(left()).toBe(true);
  });

  it('an edited record stays clean when a reward rule is turned off then on in a different ID order', async () => {
    const rules = [makeRule({ id: 11, account_id: 2, name: '規則 A' }), makeRule({ id: 12, account_id: 2, name: '規則 B' })];
    const { el } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, amount: '-170.0000', rules }));
    respond('/api/accounting/categories', [FOOD]); respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2, reward_rules: rules }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.isDirty()).toBe(false);
    tap(el, '.rule-chip', '規則 A'); expect(form.isDirty()).toBe(true);
    tap(el, '.rule-chip', '規則 A');
    expect(form.ruleIds()).toEqual([12, 11]);
    expect(form.isDirty()).toBe(false);
  });

  it('saves a rules-only edit link-only, leaving the fee child alone (#293)', async () => {
    const rules = [makeRule({ id: 11, account_id: 2, name: '規則 A' }), makeRule({ id: 12, account_id: 2, name: '規則 B' })];
    const fee = makeEntry({ id: 10, kind: 'fee', account_id: 2, amount: '-5.0000', parent_entry_id: 9 });
    const { el, left } = await open('/accounting/entries/9/edit');
    respond('/api/accounting/entries/9', makeEntryDetail({ id: 9, account_id: 2, amount: '-170.0000', rules, children: [fee] }));
    respond('/api/accounting/categories', [FOOD]); respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2, reward_rules: rules }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    tap(el, '.rule-chip', '規則 A');
    form.save(false);
    settle();

    httpMock.expectNone(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9');
    const cleared = pendingClose();
    const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9/reward-rules');
    expect(put.request.body).toEqual({ reward_rule_ids: [12] });
    put.flush(makeEntryDetail({ id: 9, account_id: 2, rules: [rules[1]], children: [fee] }));
    settle();
    cleared();
    expect(left()).toBe(true);
  });

  // #509: a purchase MOZE already booked a reward for keeps that rule; the form says so with count and total.
  describe('a purchase with a MOZE-era reward (#509)', () => {
    const POINTS = makeAccount({ id: 6, name: '測試點數' });
    const rules = [makeRule({ id: 11, account_id: 2, name: '規則甲' }), makeRule({ id: 12, account_id: 2, name: '規則乙' })];
    const reward = makeEntry({ id: 71, kind: 'reward', account_id: 6, account_name: '測試點數', amount: '200.0000', name: '測試回饋' });
    const notice = (el: HTMLElement) => el.querySelector<HTMLElement>('.moze-rule-notice');
    const BOOKED = '這筆消費在 MOZE 已經入帳回饋 1 筆，共 200 測試點數（規則甲 200 測試點數）。' +
      '要換規則，請先到這筆消費的明細，從回饋卡片打開那筆回饋記錄並刪除。';

    const HELD = '「規則甲」在 MOZE 已經入帳回饋（1 筆，共 200 測試點數），取消後無法儲存；要換規則，請先刪除那筆回饋記錄。';

    async function openPurchase(fields: Record<string, unknown> = {}) {
      const opened = await open('/accounting/entries/9/edit', 'phone', [...ACCOUNTS, POINTS]);
      respond('/api/accounting/entries/9', makeEntryDetail({
        id: 9, account_id: 2, amount: '-3000.0000', rules: [rules[0]], rewards: [reward],
        moze_rewards: [{ entry_id: 71, rule_id: 11 }], ...fields,
      }));
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2, reward_rules: rules }));
      return { ...opened, form: harness.routeDebugElement!.componentInstance as EntryFormComponent };
    }

    it('says nothing while the rules are as stored', async () => {
      const { el } = await openPurchase();
      expect(notice(el)).toBeNull();
    });

    it('reminds that a rule added beside the booked one earns a second reward, and still saves it', async () => {
      const { el, form, left } = await openPurchase();
      tap(el, '.rule-chip', '規則乙');
      expect(text(notice(el))).toBe('這筆消費已有 MOZE 入帳的回饋，新加的規則會另外再算一筆。');
      expect(notice(el)!.classList.contains('blocked')).toBe(false);

      form.save(false);
      settle();
      const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9/reward-rules');
      expect(put.request.body).toEqual({ reward_rule_ids: [11, 12] });
      put.flush(makeEntryDetail({ id: 9, account_id: 2, rules }));
      settle();
      expect(left()).toBe(true);
    });

    it('says how many rewards and how much stand in the way once the booked rule is unticked', async () => {
      const { el } = await openPurchase();
      tap(el, '.rule-chip', '規則甲');
      expect(text(notice(el))).toBe(HELD);
      expect(notice(el)!.classList.contains('blocked')).toBe(true);
      tap(el, '.rule-chip', '規則甲');
      expect(notice(el)).toBeNull();
    });

    it('shows the refusal of a rule swap with the count and total, and stays on the form', async () => {
      const { el, form, left } = await openPurchase();
      tap(el, '.rule-chip', '規則甲');
      tap(el, '.rule-chip', '規則乙');
      form.save(false);
      settle();
      const put = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9/reward-rules');
      expect(put.request.body).toEqual({ reward_rule_ids: [12] });
      put.flush(
        { code: 409, message: 'moze_reward_booked: {"rewards": [{"entry_id": 71, "rule_id": 11}]}', trace_id: 't-1' },
        { status: 409, statusText: 'Conflict' },
      );
      settle();

      expect(text(el.querySelector('.form-error'))).toBe(BOOKED);
      expect(text(notice(el))).toBe(HELD);
      expect(left()).toBe(false);
      expect(form.saving()).toBe(false);
    });

    it('counts a booked row the detail did not load, without inventing its amount', async () => {
      const { el } = await openPurchase({ rewards: [] });
      tap(el, '.rule-chip', '規則甲');
      expect(text(notice(el))).toContain('「規則甲」在 MOZE 已經入帳回饋（1 筆）');
    });

    it('holds nothing for a reward booked under a rule the entry is no longer linked to', async () => {
      // legal state: the purchase is linked only to 規則乙, the MOZE reward was booked under 規則甲
      const { el, form } = await openPurchase({ rules: [rules[1]] });
      expect(form.ruleIds()).toEqual([12]);
      expect(notice(el)).toBeNull();           // opened unchanged: the API's removed set is empty
      tap(el, '.rule-chip', '規則乙');           // unticking the stored rule removes no booked link either
      expect(notice(el)).toBeNull();
      tap(el, '.rule-chip', '規則乙');
      expect(notice(el)).toBeNull();
    });

    it('does not promise a second reward for ticking the rule MOZE booked under', async () => {
      const { el, form } = await openPurchase({ rules: [rules[1]] });
      tap(el, '.rule-chip', '規則甲');           // the engine keeps skipping 規則甲 for this purchase
      expect(form.ruleIds()).toEqual([12, 11]);
      expect(notice(el)).toBeNull();
    });

    it('a purchase without a MOZE-era reward gets neither line', async () => {
      const { el } = await openPurchase({ moze_rewards: [], rewards: [] });
      tap(el, '.rule-chip', '規則乙');
      expect(notice(el)).toBeNull();
      tap(el, '.rule-chip', '規則甲');
      expect(notice(el)).toBeNull();
    });

    it('opens the confirm dialog on 409 first_reward_unconfirmed and resends with confirm_first_reward=true (#585)', async () => {
      const { el, form, left } = await openPurchase();
      tap(el, '.rule-chip', '規則乙');
      form.save(false);
      settle();

      const first = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9/reward-rules');
      expect(first.request.params.has('confirm_first_reward')).toBe(false);
      expect(first.request.body).toEqual({ reward_rule_ids: [11, 12] });
      first.flush(
        {
          code: 'CONFLICT',
          message: firstRewardMessage(),
          trace_id: 't-585-1',
        },
        { status: 409, statusText: 'Conflict' },
      );
      settle();

      const dialog = el.querySelector('.first-reward-dialog');
      expect(dialog).not.toBeNull();
      expect(text(dialog!.querySelector('.first-reward-heading'))).toBe(
        '這筆消費已有 MOZE 匯入的回饋，確定要記錄這次引擎回饋嗎？',
      );
      expect(Array.from(dialog!.querySelectorAll('.first-reward-rows .first-reward-section')).map(text)).toEqual([
        '新增回饋',
        '既有回饋調整',
      ]);
      expect(Array.from(dialog!.querySelectorAll('.first-reward-rows li')).map(text)).toEqual([
        '記錄 #9・規則乙（#12，2026-02-16～2026-03-15）：30',
      ]);
      expect(text(dialog!.querySelector('.first-reward-rows .first-reward-empty'))).toBe('無');
      expect(text(dialog!.querySelector('.first-reward-net'))).toBe('淨變動：30');
      expect(left()).toBe(false);

      // Confirm resends the same request with confirm_first_reward=true
      (dialog!.querySelector('.first-reward-confirm') as HTMLButtonElement).click();
      settle();
      expect(el.querySelector('.first-reward-dialog')).toBeNull();

      const second = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9/reward-rules');
      expect(second.request.params.get('confirm_first_reward')).toBe('true');
      expect(second.request.params.get('first_reward_token')).toBe('0000-plan');
      expect(second.request.body).toEqual({ reward_rule_ids: [11, 12] });
      second.flush(makeEntryDetail({ id: 9, account_id: 2, rules }));
      settle();
      expect(left()).toBe(true);
    });

    it('cancelling the first_reward_unconfirmed dialog sends no second request and keeps the form open (#585)', async () => {
      const { el, form, left } = await openPurchase();
      form.amountExpr.set('3200');
      settle();
      form.save(false);
      settle();

      const first = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9');
      expect(first.request.params.has('confirm_first_reward')).toBe(false);
      first.flush(
        {
          code: 'CONFLICT',
          message: firstRewardMessage(9, '32'),
          trace_id: 't-585-2',
        },
        { status: 409, statusText: 'Conflict' },
      );
      settle();

      const dialog = el.querySelector('.first-reward-dialog');
      expect(dialog).not.toBeNull();
      (dialog!.querySelector('.first-reward-cancel') as HTMLButtonElement).click();
      settle();

      expect(el.querySelector('.first-reward-dialog')).toBeNull();
      expect(left()).toBe(false);
      httpMock.expectNone(r => r.url === '/api/accounting/entries/9');
    });

    it('shows the error if the confirmed resend is refused (#585)', async () => {
      const { el, form, left } = await openPurchase();
      form.amountExpr.set('3200');
      settle();
      form.save(false);
      settle();

      const first = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9');
      first.flush(
        {
          code: 'CONFLICT',
          message: firstRewardMessage(9, '32'),
          trace_id: 't-585-3',
        },
        { status: 409, statusText: 'Conflict' },
      );
      settle();

      (el.querySelector('.first-reward-confirm') as HTMLButtonElement).click();
      settle();

      const second = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9');
      expect(second.request.params.get('confirm_first_reward')).toBe('true');
      expect(second.request.params.get('first_reward_token')).toBe('0000-plan');
      second.flush({ code: 'FORBIDDEN', message: 'scope', trace_id: 't-585-4' }, { status: 403, statusText: 'Forbidden' });
      settle();

      expect(el.querySelector('.first-reward-dialog')).toBeNull();
      expect(text(el.querySelector('.form-error'))).toBe('scope');
      expect(left()).toBe(false);
    });

    async function openSplitWithNewCounterparty() {
      const opened = await open('/accounting/entries/7/edit', 'phone', [...ACCOUNTS, POINTS]);
      respond('/api/accounting/entries/7', {
        ...SPLIT_SEVEN,
        rules: [rules[0]],
        rewards: [reward],
        moze_rewards: [{ entry_id: 71, rule_id: 11 }],
      });
      respond('/api/accounting/entries/8', SPLIT_EIGHT);
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2, reward_rules: rules }));
      const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;

      // Add a second rule on the MOZE-era member and switch the other member to receivable with a new counterparty.
      tap(opened.el, '.rule-chip', '規則乙');
      form.selectBubble(form.children()[1].key);
      settle();
      form.kind.set('receivable');
      settle();
      httpMock
        .expectOne(r => r.method === 'GET' && r.url === '/api/accounting/categories' && r.params.get('kind') === 'receivable')
        .flush([]);
      settle();
      form.counterpartyName.set('測試新對象');
      settle();
      return { ...opened, form };
    }

    it('replays the identical split PUT without recreating a new counterparty on 409 confirm (#585)', async () => {
      const { el, form } = await openSplitWithNewCounterparty();
      // Replace the second member with a new request-local row.
      form.children.update(rows => rows.map((row, index) => index === 1 ? { ...row, id: null } : row));
      form.save(false);
      settle();

      // Exactly one counterparty creation call across the whole flow.
      const createParty = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/counterparties');
      expect(createParty.request.body).toEqual({ name: '測試新對象' });
      createParty.flush({ id: 55, name: '測試新對象', open_amounts: [], moze_id: null });
      settle();

      const first = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/splits/4');
      expect(first.request.params.has('confirm_first_reward')).toBe(false);
      const firstBody = structuredClone(first.request.body);
      expect(firstBody.members[1].counterparty_id).toBe(55);
      expect(firstBody.members[1].id).toBeUndefined();
      first.flush(
        {
          code: 'CONFLICT',
          message: firstRewardMessage(7, '20', true),
          trace_id: 't-585-split-1',
        },
        { status: 409, statusText: 'Conflict' },
      );
      settle();

      expect(el.querySelector('.first-reward-dialog')!.textContent).toContain('新增第 2 項（2026-03-10）「測試新增項目」');
      // Counterparty stays alive while the confirmation dialog is open; nothing deleted or recreated.
      httpMock.expectNone(r => r.url.startsWith('/api/accounting/counterparties'));
      const dialog = el.querySelector('.first-reward-dialog');
      expect(dialog).not.toBeNull();

      (dialog!.querySelector('.first-reward-confirm') as HTMLButtonElement).click();
      settle();

      // No second counterparty create; the second PUT carries the identical body with confirm_first_reward=true.
      httpMock.expectNone(r => r.method === 'POST' && r.url === '/api/accounting/counterparties');
      const second = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/splits/4');
      expect(second.request.params.get('confirm_first_reward')).toBe('true');
      expect(second.request.params.get('first_reward_token')).toBe('0000-plan');
      expect(second.request.body).toEqual(firstBody);
      second.flush({
        group_id: 4,
        member_ids: [7, 18],
        members: [
          { id: 7, client_key: firstBody.members[0].client_key },
          { id: 18, client_key: firstBody.members[1].client_key },
        ],
      });
      settle();
    });

    it('cancelling a split 409 dialog discards the created counterparty and sends no second PUT or create (#585)', async () => {
      const { el, form, left } = await openSplitWithNewCounterparty();
      form.save(false);
      settle();

      const createParty = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/counterparties');
      createParty.flush({ id: 55, name: '測試新對象', open_amounts: [], moze_id: null });
      settle();

      const first = httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/splits/4');
      first.flush(
        {
          code: 'CONFLICT',
          message: firstRewardMessage(7, '20'),
          trace_id: 't-585-split-2',
        },
        { status: 409, statusText: 'Conflict' },
      );
      settle();

      (el.querySelector('.first-reward-cancel') as HTMLButtonElement).click();
      settle();

      // Cancelling discards the created counterparty and sends neither a second PUT nor a second create.
      const cleanup = httpMock.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/counterparties/55');
      cleanup.flush(null);
      settle();
      httpMock.expectNone(r => r.method === 'POST' && r.url === '/api/accounting/counterparties');
      httpMock.expectNone(r => r.method === 'PUT' && r.url === '/api/accounting/splits/4');
      expect(el.querySelector('.first-reward-dialog')).toBeNull();
      expect(left()).toBe(false);
      expect(form.counterparties()).toEqual([]);
    });

    it('caps height and scrolls long first-reward previews while keeping heading, net and buttons reachable (#585)', async () => {
      const { el, form } = await openPurchase();
      tap(el, '.rule-chip', '規則乙');
      form.save(false);
      settle();

      const longLabel = '測試超長拆帳項目名稱'.repeat(5);
      const manyItems = Array.from({ length: 50 }, (_, index) =>
        index === 0
          ? { entry_id: 9, rule_id: 12, rule_name: '規則乙', amount: '1', window_start: '2026-02-16', window_end: '2026-03-15' }
          : {
              request_key: `members.${index}`,
              entry_date: '2026-03-10',
              entry_name: `${longLabel}${index + 1}`,
              rule_id: 12,
              rule_name: '規則乙',
              amount: '1',
              window_start: '2026-02-16',
              window_end: '2026-03-15',
            },
      );
      httpMock.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/entries/9/reward-rules').flush(
        {
          code: 'CONFLICT',
          message: `first_reward_unconfirmed: ${JSON.stringify({
            new_items: manyItems,
            adjustments: [],
            total: '50',
            first_reward_token: '0000-many-rows',
          })}`,
          trace_id: 't-585-long',
        },
        { status: 409, statusText: 'Conflict' },
      );
      settle();

      const dialog = el.querySelector<HTMLElement>('.first-reward-dialog')!;
      const rows = dialog.querySelector<HTMLElement>('.first-reward-rows')!;
      const heading = dialog.querySelector<HTMLElement>('.first-reward-heading')!;
      const net = dialog.querySelector<HTMLElement>('.first-reward-net')!;
      const cancel = dialog.querySelector<HTMLButtonElement>('.first-reward-cancel')!;
      const confirm = dialog.querySelector<HTMLButtonElement>('.first-reward-confirm')!;

      const dialogStyle = getComputedStyle(dialog);
      expect(dialogStyle.maxHeight).toMatch(/^80d?vh$/);
      expect(dialogStyle.top).toBe('50%');
      expect(dialogStyle.display).toBe('flex');
      expect(dialogStyle.flexDirection).toBe('column');
      expect(dialogStyle.overflowY).toBe('auto');
      expect(getComputedStyle(rows).overflowY).toBe('auto');

      const renderedRows = Array.from(rows.querySelectorAll('li')).map(text);
      expect(renderedRows).toHaveLength(50);
      expect(renderedRows[0]).toBe('記錄 #9・規則乙（#12，2026-02-16～2026-03-15）：1');
      expect(renderedRows[49]).toBe(`新增第 50 項（2026-03-10）「${longLabel}50」・規則乙（#12，2026-02-16～2026-03-15）：1`);
      expect(text(heading)).toBe('這筆消費已有 MOZE 匯入的回饋，確定要記錄這次引擎回饋嗎？');
      expect(text(net)).toBe('淨變動：50');
      expect(text(cancel)).toBe('取消');
      expect(text(confirm)).toBe('確定');
      expect(rows.contains(heading)).toBe(false);
      expect(rows.contains(net)).toBe(false);
      expect(rows.contains(cancel)).toBe(false);
      expect(rows.contains(confirm)).toBe(false);

      cancel.click();
      settle();
      expect(el.querySelector('.first-reward-dialog')).toBeNull();
    });
  });

  it('preserves the new-form distinction between automatic basic rules and a manual selection', async () => {
    const rules = [makeRule({ id: 11, name: '規則 A', is_basic: true }), makeRule({ id: 12, name: '規則 B', is_basic: true })];
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]); respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1, reward_rules: rules }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.ruleIds()).toEqual([11, 12]); expect(form.isDirty()).toBe(false);
    tap(el, '.rule-chip', '規則 A'); tap(el, '.rule-chip', '規則 A');
    expect(form.ruleIds()).toEqual([12, 11]);
    expect(form.isDirty()).toBe(true);
  });
  function pickerValue(el: HTMLElement, selector = '.account-picker'): string | null {
    return el.querySelector(`${selector} .acct-trigger`)!.getAttribute('data-value');
  }

  function pick(el: HTMLElement, id: number, selector = '.account-picker'): void {
    (el.querySelector(`${selector} .acct-trigger`) as HTMLButtonElement).click();
    settle();
    (el.querySelector(`${selector} .acct-option[data-account-id="${id}"]`) as HTMLElement).click();
    settle();
  }
  it('passes the open accounts and the chosen account to the picker, and its choice moves the record', async () => {
    const { el } = await open('/accounting/entry', 'panes');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    const picker = harness.routeDebugElement!.query(By.css('app-account-picker.account-picker')).componentInstance as AccountPickerComponent;
    expect(picker.accounts().map(account => account.id)).toEqual([1, 2]);
    expect(picker.value()).toBe(1);
    expect(picker.label()).toBe('帳戶');
    expect(picker.allowArchived()).toBe(false);

    picker.choose(2);
    settle();
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    expect(form.accountId()).toBe(2);
    expect(pickerValue(el)).toBe('2');
  });

  it('uses the picker for the 餘額調整 account too', async () => {
    const { el } = await open('/accounting/entry?kind=system');
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    expect(el.querySelector('.account-picker.system-account')).not.toBeNull();
    pick(el, 2, '.system-account');
    const initialCategories = httpMock.match(r => r.url === '/api/accounting/categories');
    expect(initialCategories).toHaveLength(1);
    expect(initialCategories[0].cancelled).toBe(true);
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    expect(text(el.querySelector('.current-balance'))).toContain('−$27,218');
  });

  it('remembers the saved account as recent', async () => {
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    keys(el, '1', '7', '0', '✓');
    const request = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
    expect(request.request.body.account_id).toBe(2);
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    form.accountId.set(1); settle();
    // Account 1's settings were read when the form opened (once per navigation).
    httpMock.expectNone('/api/accounting/accounts/1');
    request.flush(makeEntryDetail({ id: 99, amount: '-170.0000', account_id: 2, category_id: 12 }));
    settle();
    expect(JSON.parse(localStorage.getItem(RECENT_ACCOUNTS_KEY)!)).toEqual([2]);
  });

  it('still saves when storage is blocked', async () => {
    const { el, left } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.cat', '飲食');
    tap(el, '.cat', '午餐');
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    keys(el, '1', '7', '0', '✓');
    httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries')
      .flush(makeEntryDetail({ id: 99, amount: '-170.0000', account_id: 2, category_id: 12 }));
    settle();
    expect(left()).toBe(true);
  });
  describe('picker Esc order', () => {
    function escape(target: Element): KeyboardEvent {
      const event = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
      target.dispatchEvent(event);
      settle();
      return event;
    }

    it('Esc closes only the picker; the next Esc asks about a dirty draft, and only 放棄 leaves', async () => {
      const { el, left } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      typeInto(el, '.name-input', '午餐');
      (el.querySelector('.account-picker .acct-trigger') as HTMLButtonElement).click();
      settle();

      escape(el.querySelector('.account-picker .acct-panel')!);
      expect(el.querySelector('.account-picker .acct-panel')).toBeNull();
      expect(el.querySelector('.discard-strip')).toBeNull();
      expect((el.querySelector('.name-input') as HTMLInputElement).value).toBe('午餐');
      expect(left()).toBe(false);

      expect(document.activeElement).toBe(el.querySelector('.account-picker .acct-trigger'));
      escape(document.activeElement!);
      expect(text(el.querySelector('.discard-strip'))).toContain('放棄未儲存的內容？');
      expect(left()).toBe(false);
      (el.querySelector('.discard-leave') as HTMLButtonElement).click();
      settle();
      expect(left()).toBe(true);
    });

    it('with a clean draft, Esc closes the picker and the next Esc cancels the form', async () => {
      const { el, left } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      (el.querySelector('.account-picker .acct-trigger') as HTMLButtonElement).click();
      settle();
      escape(el.querySelector('.account-picker .acct-panel')!);
      expect(left()).toBe(false);
      expect(document.activeElement).toBe(el.querySelector('.account-picker .acct-trigger'));
      escape(document.activeElement!);
      expect(left()).toBe(true);
    });

    it('⏎ on a picker row chooses the account and never saves the entry', async () => {
      const { el, left } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      tap(el, '.cat', '飲食');
      tap(el, '.cat', '午餐');
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
      keys(el, '1', '7', '0');
      (el.querySelector('.account-picker .acct-trigger') as HTMLButtonElement).click();
      settle();
      const row = el.querySelector('.account-picker .acct-option[data-account-id="1"]') as HTMLElement;
      row.focus();
      row.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      settle();
      // Account 1's settings were read when the form opened (once per navigation).
      httpMock.expectNone('/api/accounting/accounts/1');
      httpMock.expectNone(r => r.method === 'POST');
      expect(left()).toBe(false);
      expect(el.querySelector('.account-picker .acct-trigger')!.getAttribute('data-value')).toBe('1');
    });

    it('from a split child account tile: picker first, then the discard prompt', async () => {
      const { el, left } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
      tap(el, '.cat', '飲食');
      tap(el, '.cat', '午餐'); // a picked category makes the draft dirty
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
      (el.querySelector('.strip .add') as HTMLButtonElement).click();
      settle();
      const trigger = el.querySelector('.account-tile .acct-trigger') as HTMLButtonElement;
      trigger.focus();
      trigger.click();
      settle();

      escape(el.querySelector('.account-tile .acct-panel')!);
      expect(el.querySelector('.account-tile .acct-panel')).toBeNull();
      expect(document.activeElement).toBe(trigger);
      expect(el.querySelector('.discard-strip')).toBeNull();
      const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
      expect(form.children()).toHaveLength(2);
      expect(form.children()[0].categoryId).toBe(12);

      escape(document.activeElement!);
      expect(text(el.querySelector('.discard-strip'))).toContain('放棄未儲存的內容？');
      expect(left()).toBe(false);
    });
  });

  it('remembers the submitted balance-adjustment account despite state changing during its write', async () => {
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    tap(el, '.kind-tab', '系統');
    keys(el, '2', '5', '0', '✓');
    const request = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/balance-adjustments');
    expect(request.request.body.account_id).toBe(1);
    const form = harness.routeDebugElement!.componentInstance as EntryFormComponent;
    form.accountId.set(2); settle();
    respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2 }));
    request.flush(makeEntryDetail({ id: 99, kind: 'balance_adjustment', account_id: 1, category_id: null }));
    settle();
    expect(JSON.parse(localStorage.getItem(RECENT_ACCOUNTS_KEY)!)).toEqual([1]);
  });

  it('shows the notification bell in the header on phone only', async () => {
    const layoutMode = TestBed.inject(LayoutModeService);
    layoutMode.set('phone');
    const { el } = await open('/accounting/entry');
    respond('/api/accounting/categories', [FOOD]);
    respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));
    expect(el.querySelector('header a.header-bell')).not.toBeNull();
    layoutMode.set('panes');
    settle();
    expect(el.querySelector('header a.header-bell')).toBeNull();
  });

  describe('date/time captions, seconds step and default category icon', () => {
    it('shows visible 日期 and 時間 captions in the non-split form and puts merchant on a wide tile', async () => {
      const { el } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

      const merchantTile = el.querySelector('.merchant-input')!.closest('.tile')!;
      const dateTile = el.querySelector('.date-input')!.closest('.tile')!;
      const timeTile = el.querySelector('.time-input')!.closest('.tile')!;
      expect(merchantTile.classList.contains('wide')).toBe(true);
      // 2026-10-02 is a Friday: the weekday sits under the caption and follows the date field.
      expect(dateTile.querySelector('.cap')?.textContent?.trim()).toBe('日期週五');
      expect(dateTile.querySelector('.cap-weekday')?.textContent?.trim()).toBe('週五');
      const dateInput = el.querySelector<HTMLInputElement>('.date-input')!;
      dateInput.value = '2026-10-04';
      dateInput.dispatchEvent(new Event('change'));
      settle();
      expect(dateTile.querySelector('.cap-weekday')?.textContent?.trim()).toBe('週日');
      dateInput.value = '';
      dateInput.dispatchEvent(new Event('change'));
      settle();
      expect(dateTile.querySelector('.cap-weekday')).toBeNull();
      expect(dateTile.querySelector('.cap')?.textContent?.trim()).toBe('日期');
      expect(timeTile.querySelector('.cap')?.textContent?.trim()).toBe('時間');
    });

    it('uses step="60" and an HH:mm default value on a new entry', async () => {
      const { el } = await open('/accounting/entry');
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

      const timeInput = el.querySelector<HTMLInputElement>('.time-input')!;
      expect(timeInput.getAttribute('step')).toBe('60');
      expect(timeInput.value).toBe('14:42');
    });

    it('keeps step="1" and the stored value when loading an entry with non-zero seconds', async () => {
      const { el } = await open('/accounting/entries/42/edit');
      httpMock.expectOne('/api/accounting/entries/42').flush(
        makeEntryDetail({ id: 42, account_id: 1, category_id: 12, entry_time: '10:20:35', amount: '-150.0000' }),
      );
      settle();
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

      const timeInput = el.querySelector<HTMLInputElement>('.time-input')!;
      expect(timeInput.getAttribute('step')).toBe('1');
      expect(timeInput.value).toBe('10:20:35');
    });

    it('uses step="60" for a stored time whose seconds are zero', async () => {
      const { el } = await open('/accounting/entries/42/edit');
      httpMock.expectOne('/api/accounting/entries/42').flush(
        makeEntryDetail({ id: 42, account_id: 1, category_id: 12, entry_time: '10:20:00', amount: '-150.0000' }),
      );
      settle();
      respond('/api/accounting/categories', [FOOD]);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1 }));

      expect(el.querySelector<HTMLInputElement>('.time-input')!.getAttribute('step')).toBe('60');
    });

    it('maps 對帳待分類 to 🗂️ and keeps 其他 at 📦', () => {
      expect(defaultCategoryIcon('對帳待分類', 'expense')).toBe('🗂️');
      expect(defaultCategoryIcon('其他', 'expense')).toBe('📦');
    });
  });

  describe('excluded categories on basic reward rules', () => {
    const TEST_CARD = makeAccount({ id: 1, name: 'Test Card', is_credit: true });
    const LIFE = makeCategory({ id: 51, parent_id: 50, name: '壽險' });
    const INSURANCE = makeCategory({ id: 50, name: '保險', children: [LIFE] });
    const TAX = makeCategory({ id: 60, name: '稅金' });
    const DINING = makeCategory({ id: 70, name: '餐飲' });
    const CATEGORIES = [INSURANCE, TAX, DINING];
    const BASIC = makeRule({ id: 11, account_id: 1, name: '基本 1%', rate: '1.0000', is_basic: true, excluded_category_ids: [50, 60] });
    const CARD_DETAIL = makeAccountDetail({ id: 1, name: 'Test Card', is_credit: true, reward_rules: [BASIC] });

    async function openWithCard() {
      const { el } = await open('/accounting/entry', 'phone', [TEST_CARD]);
      respond('/api/accounting/categories', CATEGORIES);
      respond('/api/accounting/accounts/1', CARD_DETAIL);
      return el;
    }

    const chip = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('.rule-chip')!;
    const hint = (el: HTMLElement) => el.querySelector<HTMLElement>('.rule-excluded-hint');
    const reopenCategories = (el: HTMLElement) => {
      el.querySelector<HTMLElement>('.strip .sel')!.click();
      settle();
    };

    it('(a) picking an excluded category leaves the basic rule unticked and shows the hint', async () => {
      const el = await openWithCard();
      expect(chip(el).getAttribute('aria-pressed')).toBe('true');

      tap(el, '.cat', '稅金');
      expect(chip(el).getAttribute('aria-pressed')).toBe('false');
      expect(text(hint(el))).toBe('基本回饋「基本 1%」不適用這個類別，沒有自動勾選');
    });

    it('(b) picking a sub-category of an excluded main category leaves it unticked and shows the hint', async () => {
      const el = await openWithCard();
      tap(el, '.cat', '保險');
      tap(el, '.cat', '壽險');
      expect(chip(el).getAttribute('aria-pressed')).toBe('false');
      expect(text(hint(el))).toBe('基本回饋「基本 1%」不適用這個類別，沒有自動勾選');
    });

    it('(c) picking a non-excluded category keeps it ticked with no hint', async () => {
      const el = await openWithCard();
      tap(el, '.cat', '餐飲');
      expect(chip(el).getAttribute('aria-pressed')).toBe('true');
      expect(hint(el)).toBeNull();
    });

    it('(d) changing from an excluded category to a non-excluded one ticks the basic rule again', async () => {
      const el = await openWithCard();
      tap(el, '.cat', '稅金');
      expect(chip(el).getAttribute('aria-pressed')).toBe('false');
      expect(hint(el)).not.toBeNull();

      reopenCategories(el);
      tap(el, '.cat', '餐飲');
      expect(chip(el).getAttribute('aria-pressed')).toBe('true');
      expect(hint(el)).toBeNull();
    });

    it('(e) ticking by hand under an excluded category preserves the owner choice across category changes', async () => {
      const el = await openWithCard();
      tap(el, '.cat', '稅金');
      chip(el).click();
      settle();
      expect(chip(el).getAttribute('aria-pressed')).toBe('true');
      expect(hint(el)).toBeNull();

      reopenCategories(el);
      tap(el, '.cat', '餐飲');
      expect(chip(el).getAttribute('aria-pressed')).toBe('true');
      expect(hint(el)).toBeNull();

      reopenCategories(el);
      tap(el, '.cat', '稅金');
      expect(chip(el).getAttribute('aria-pressed')).toBe('true');
      expect(hint(el)).toBeNull();
    });

    it('(f) saving under an excluded category sends reward_rule_ids: []', async () => {
      const el = await openWithCard();
      tap(el, '.cat', '稅金');
      keys(el, '5', '0', '0', '✓');
      const req = httpMock.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/entries');
      expect(req.request.body.reward_rule_ids).toEqual([]);
      req.flush(makeEntryDetail({ id: 90, account_id: 1, category_id: 60, amount: '-500.0000' }));
      settle();
    });

    it('(g) a loaded entry in an excluded category keeps its stored rule and shows no hint', async () => {
      const { el } = await open('/accounting/entries/88/edit', 'phone', [TEST_CARD]);
      httpMock.expectOne('/api/accounting/entries/88').flush(
        makeEntryDetail({ id: 88, account_id: 1, category_id: 60, amount: '-500.0000', rules: [BASIC] }),
      );
      settle();
      respond('/api/accounting/categories', CATEGORIES);
      respond('/api/accounting/accounts/1', CARD_DETAIL);

      expect(chip(el).getAttribute('aria-pressed')).toBe('true');
      expect(hint(el)).toBeNull();
    });

    it('(h) switching to the card with an excluded category already chosen leaves its basic rule unticked', async () => {
      const WALLET = makeAccount({ id: 2, name: 'Test Wallet' });
      const { el } = await open('/accounting/entry', 'phone', [WALLET, TEST_CARD]);
      respond('/api/accounting/categories', CATEGORIES);
      respond('/api/accounting/accounts/2', makeAccountDetail({ id: 2, name: 'Test Wallet', reward_rules: [] }));
      tap(el, '.cat', '稅金');
      expect(el.querySelector('.rule-chip')).toBeNull();
      expect(hint(el)).toBeNull();

      pick(el, 1);
      respond('/api/accounting/accounts/1', CARD_DETAIL);
      expect(chip(el).getAttribute('aria-pressed')).toBe('false');
      expect(text(hint(el))).toBe('基本回饋「基本 1%」不適用這個類別，沒有自動勾選');
    });

    it('(i) a bonus rule on the same card is never named by the hint and never ticked by default', async () => {
      const BONUS = makeRule({ id: 12, account_id: 1, name: '加碼 3%', rate: '3.0000' });
      const { el } = await open('/accounting/entry', 'phone', [TEST_CARD]);
      respond('/api/accounting/categories', CATEGORIES);
      respond('/api/accounting/accounts/1', makeAccountDetail({ id: 1, name: 'Test Card', is_credit: true, reward_rules: [BASIC, BONUS] }));
      const pressed = () => Array.from(el.querySelectorAll('.rule-chip')).map(c => c.getAttribute('aria-pressed'));

      tap(el, '.cat', '餐飲');
      expect(pressed()).toEqual(['true', 'false']);
      expect(hint(el)).toBeNull();

      reopenCategories(el);
      tap(el, '.cat', '稅金');
      expect(pressed()).toEqual(['false', 'false']);
      expect(text(hint(el))).toBe('基本回饋「基本 1%」不適用這個類別，沒有自動勾選');
    });
  });

});
