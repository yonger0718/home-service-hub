import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, TestRequest, provideHttpClientTesting } from '@angular/common/http/testing';
import { Provider, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { Location } from '@angular/common';
import { Router, provideRouter } from '@angular/router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DailySummary, LedgerAccount, LedgerEntry, MonthSummary, Preference, ScheduleInstance } from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { LayoutMode, LayoutModeService } from '../../../services/layout-mode.service';
import { AccountingLayoutComponent } from '../accounting-layout/accounting-layout';
import { currentMonth } from '../dates';
import { AccountingOverviewService } from '../month-overview/overview.service';
import { EMPTY_CALENDAR_DATA, CalendarDataService, CalendarMonthData } from '../calendar-month/calendar-data.service';
import { makeAccount, makeCategory, makeEntry, makeInstance, makePreference } from '../testing/fixtures';
import { FALLBACK_COLOR } from './category-distribution';
import { CalendarPaneService } from '../calendar-month/calendar-pane.service';
import { EinvoiceTarget, InboxEinvoice } from '../inbox/einvoice.model';
import { FilterBarComponent } from '../../ui/filter-bar/filter-bar';
import { LedgerTimelineComponent, buildDays, schedulePills } from './timeline';

const VIEW_KEY = 'hh.accounting.timelineView';

const ACCOUNTS = [makeAccount({ id: 1, name: '玉山 UNI' }), makeAccount({ id: 7, name: '富邦 J卡' })];

describe('LedgerTimelineComponent', () => {
  let httpMock: HttpTestingController | null = null;
  // The calendar's breakdown/inbox reads are CalendarDataService's own concern; the timeline tests drive its `data`.
  /** What `render` answers the 今天 read with. */
  let todayItems: LedgerEntry[] = [];
  let fakeCalendarData = { month: signal<string | null>(null), wide: signal(false), data: signal<CalendarMonthData>(EMPTY_CALENDAR_DATA) };

  beforeEach(() => {
    todayItems = [];
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 9, 2, 12, 0, 0));
    fakeCalendarData = { month: signal<string | null>(null), wide: signal(false), data: signal<CalendarMonthData>(EMPTY_CALENDAR_DATA) };
  });

  afterEach(() => {
    localStorage.removeItem(VIEW_KEY);
    // The business-day calendar is read once per session and never gates the page; tests that do not care leave it.
    for (const request of httpMock?.match(r => r.url === '/api/accounting/calendar/business-days') ?? []) {
      request.flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
    }
    // 日曆 reads the category colours once; tests that do not care leave them.
    for (const request of httpMock?.match(r => r.url === '/api/accounting/categories') ?? []) {
      request.flush([]);
    }
    for (const request of httpMock?.match(r => r.url === '/api/accounting/projects') ?? []) {
      request.flush([]);
    }
    flushTodayRead();
    httpMock?.verify();
    httpMock = null;
    vi.useRealTimers();
  });

  function render(
    mode: LayoutMode = 'phone',
    preference: Preference = makePreference(),
    providers: Provider[] = [],
    accounts: LedgerAccount[] = ACCOUNTS,
    queue: ScheduleInstance[] = [],
  ) {
    TestBed.configureTestingModule({
      imports: [LedgerTimelineComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        { provide: CalendarDataService, useValue: fakeCalendarData },
        ...providers,
      ],
    });
    httpMock = TestBed.inject(HttpTestingController);
    TestBed.inject(LayoutModeService).set(mode);
    const fixture = TestBed.createComponent(LedgerTimelineComponent);
    fixture.detectChanges();
    httpMock.expectOne('/api/accounting/preference').flush(preference);
    httpMock.expectOne('/api/accounting/accounts').flush(accounts);
    flushQueue(queue);
    fixture.detectChanges();
    flushTodayRead(todayItems);
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  /** The 今天 card's read (every 日曆 of the current month — panes, sheet and phone): up to three of one day's entries. */
  function isTodayRead(r: { url: string; params: { get(name: string): string | null } }): boolean {
    return r.url === '/api/accounting/entries' && r.params.get('limit') === '3' && r.params.get('date_from') === r.params.get('date_to');
  }

  /** Answer the pending 今天 reads (any number) with these entries; tests that do not care leave them empty. */
  function flushTodayRead(items: LedgerEntry[] = []): number {
    const requests = httpMock?.match(isTodayRead) ?? [];
    for (const request of requests) {
      request.flush({ items, total: items.length, limit: 3, offset: 0 });
    }
    return requests.length;
  }

  /** The 待完成交易 queue (feeds the overview's due list): read on init and again after every entry or account write. */
  function flushQueue(queue: ScheduleInstance[] = []): void {
    const req = httpMock!.expectOne(r => r.url === '/api/accounting/schedules/instances');
    expect(req.request.params.get('queue')).toBe('true');
    req.flush(queue);
  }

  function flushSummary(month: string, body?: Partial<MonthSummary>): void {
    const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary');
    expect(req.request.params.get('month')).toBe(month);
    req.flush({ month, currency: 'TWD', expense: '0', income: '0', net: '0', missing_rates: [], ...body });
  }

  function flushEntries(items: LedgerEntry[], total = items.length): TestRequest {
    const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
    req.flush({ items, total, limit: 50, offset: Number(req.request.params.get('offset')) });
    return req;
  }

  function flushDaily(month: string, body?: Partial<DailySummary>): TestRequest {
    const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary/daily');
    expect(req.request.params.get('month')).toBe(month);
    req.flush({ month, currency: 'TWD', days: [], missing_rates: [], ...body });
    return req;
  }

  function expectNoEntryPage(): void {
    httpMock!.expectNone(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
  }

  function viewButton(el: HTMLElement, label: string): HTMLButtonElement {
    return Array.from(el.querySelectorAll<HTMLButtonElement>('.view-toggle button')).find(button => text(button) === label)!;
  }

  function text(node: Element | null | undefined): string {
    return node?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
  }

  it('omits its page header when embedded', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    flushEntries([]);
    expect(el.querySelector('app-page-header')).not.toBeNull();
    fixture.componentRef.setInput('embedded', true);
    fixture.detectChanges();
    expect(el.querySelector('app-page-header')).toBeNull();
  });

  it('opens the month and filters named in the URL (報表 drill-through)', async () => {
    TestBed.configureTestingModule({
      imports: [LedgerTimelineComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([{ path: '**', children: [] }])],
    });
    httpMock = TestBed.inject(HttpTestingController);
    TestBed.inject(LayoutModeService).set('phone');
    await TestBed.inject(Router).navigateByUrl('/accounting?month=2026-09&category_id=5&merchant=全聯&tag=家用&account_id=2&no_project=1');
    const fixture = TestBed.createComponent(LedgerTimelineComponent);
    fixture.detectChanges();
    httpMock.expectOne('/api/accounting/preference').flush(makePreference());
    httpMock.expectOne('/api/accounting/accounts').flush(ACCOUNTS);
    flushQueue();
    fixture.detectChanges();

    flushSummary('2026-09');
    const req = flushEntries([], 0);
    expect(req.request.params.get('date_from')).toBe('2026-09-01');
    expect(req.request.params.getAll('category_id')).toEqual(['5']);
    expect(req.request.params.get('merchant')).toBe('全聯');
    expect(req.request.params.getAll('tag')).toEqual(['家用']);
    expect(req.request.params.getAll('account_id')).toEqual(['2']);
    expect(req.request.params.get('no_project')).toBe('true'); // 報表 專案與預算 無專案 link (#261)
    expect(req.request.params.has('project_id')).toBe(false);
    // The category / project options are read at once so the chip can name the category.
    for (const options of httpMock.match(r => r.url === '/api/accounting/categories')) options.flush([]);
    httpMock.expectOne('/api/accounting/projects').flush([]);
    fixture.detectChanges();
    expect(fixture.componentInstance.filtersActive()).toBe(true);
    expect(text(fixture.nativeElement.querySelector('.month-label, .month-title, h2'))).toContain('9 月');
  });

  it('shows the converted amount with the original ¥ amount and rate beneath it at 390px', () => {
    const { fixture, el } = render('phone');
    flushSummary('2026-10');
    flushEntries([
      makeEntry({
        id: 31,
        name: 'Uniqlo 外套',
        merchant: 'Uniqlo 心齋橋',
        amount: '-1166.0000',
        original_amount: '-5390.0000',
        original_currency: 'JPY',
        fx_rate: '0.2163000000',
        fx_source: 'manual',
        project: '2026 大阪',
        account_id: 7,
        account_name: '富邦 J卡',
        category: '購物/衣物',
        category_icon: '🛍️',
        category_color: '#cc7676',
      }),
    ]);
    fixture.detectChanges();

    const row = el.querySelector('.entry-row')!;
    const amount = row.querySelector('.amt')!;
    expect(text(amount)).toContain('−$1,166');
    expect(text(amount.querySelector('small.fx'))).toBe('¥5,390 @ 0.2163');
    expect(amount.hasAttribute('title')).toBe(false);
    expect(amount.classList).toContain('neg');
    expect(text(row.querySelector('.name'))).toBe('Uniqlo 外套');
    expect(text(row.querySelector('.sub'))).toBe('Uniqlo 心齋橋');
    expect(text(row.querySelector('.ico'))).toBe('🛍️');
    expect(Array.from(row.querySelectorAll('.pill')).map(text)).toEqual(['2026 大阪', '富邦 J卡']);
  });

  it('moves to September and shows its totals from the summary endpoint', () => {
    const { fixture, el } = render('phone');
    flushSummary('2026-10');
    flushEntries([]);
    fixture.detectChanges();

    (el.querySelector('.month-prev') as HTMLButtonElement).click();
    fixture.detectChanges();
    flushSummary('2026-09', { expense: '-18420', income: '62000', net: '43580' });
    const req = flushEntries([makeEntry({ id: 5, entry_date: '2026-09-30', name: '電費', amount: '-2569.0000' })]);
    fixture.detectChanges();

    expect(req.request.params.get('date_from')).toBe('2026-09-01');
    expect(req.request.params.get('date_to')).toBe('2026-09-30');
    expect(text(el.querySelector('.month-label'))).toBe('2026 年 9 月');
    expect(text(el.querySelector('.sum-expense'))).toBe('−$18,420');
    expect(text(el.querySelector('.sum-income'))).toBe('+$62,000');
    expect(text(el.querySelector('.sum-net'))).toBe('+$43,580');
    expect(text(el.querySelector('.day span'))).toBe('09/30 週三');
  });

  it('uses group name or 多類別 and preserves one row and count', () => {
    const group = { id: 4, kind: 'split' as const, name: null, merchant: null, description: null, count: 2, total: '-30', currency: 'TWD' };
    const rows = [makeEntry({ id: 7, group }), makeEntry({ id: 8, group })];
    const days = buildDays(rows, 'TWD', false);
    expect(days.flatMap(d => d.rows)).toHaveLength(1);
    expect(days[0].rows[0]).toMatchObject({ title: '多類別', groupCount: 2 });
    rows[0].group = { ...group, name: '旅遊' };
    expect(buildDays(rows, 'TWD', false)[0].rows[0].title).toBe('旅遊');
    // Other group kinds keep their member-title fallback.
    const installment = { ...group, kind: 'installment' as const };
    expect(buildDays([makeEntry({ id: 9, name: '手機', group: installment })], 'TWD', false)[0].rows[0].title).toBe('手機');
  });

  it('shows a split group as one row with its count badge and total', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    const group = { id: 4, kind: 'split' as const, name: '聚餐', merchant: null, description: null, count: 2, total: '-410.0000', currency: 'TWD' };
    flushEntries([
      makeEntry({ id: 40, name: '午餐', amount: '-230.0000', group }),
      makeEntry({ id: 41, kind: 'receivable', name: '代付', amount: '-180.0000', counterparty: 'Alan', group }),
      makeEntry({ id: 42, name: '捷運', amount: '-20.0000' }),
    ]);
    fixture.detectChanges();

    const rows = Array.from(el.querySelectorAll('.entry-row'));
    expect(rows.length).toBe(2);
    expect(text(rows[0].querySelector('.name'))).toBe('聚餐');
    expect(rows[0].querySelector('.name .badge')).toBeNull();
    expect(text(rows[0].querySelector('app-split-folder .badge'))).toBe('2');
    expect(text(rows[0].querySelector('.amt'))).toBe('−$410');
  });

  it('draws a split row as a folder of its loaded members, +N for the rest and a badge of the full count', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    const split = { id: 4, kind: 'split' as const, name: null, merchant: null, description: null, count: 5, total: '-500.0000', currency: 'TWD' };
    const installment = { ...split, id: 5, kind: 'installment' as const, count: 12 };
    const reward = { ...split, id: 6, kind: 'reward_claim' as const, count: 2 };
    // Two of the split's five members are on this page.
    flushEntries([
      makeEntry({ id: 40, group: split, category_icon: '🍜', category_color: '#f0cd92' }),
      makeEntry({ id: 41, group: split, category_icon: '🚕', category_color: '#4a90e2' }),
      makeEntry({ id: 50, name: '手機', group: installment, category_icon: '📱', category_color: '#cc7676' }),
      makeEntry({ id: 60, kind: 'reward', amount: '12.0000', group: reward, category_icon: '🎁', category_color: '#7ac29a' }),
    ], 60);
    fixture.detectChanges();

    const rows = Array.from(el.querySelectorAll<HTMLElement>('.entry-row'));
    expect(rows.length).toBe(3);
    const folder = rows[0].querySelector<HTMLElement>('app-split-folder.folder.compact')!;
    const cells = Array.from(folder.querySelectorAll<HTMLElement>('.cell'));
    expect(cells.map(cell => cell.textContent)).toEqual(['🍜', '🚕', '+3']);
    expect(cells.slice(0, 2).map(cell => cell.style.background)).toEqual(['rgb(240, 205, 146)', 'rgb(74, 144, 226)']);
    expect(text(folder.querySelector('.badge'))).toBe('5');
    expect(rows[0].querySelector(':scope > .ico')).toBeNull();
    expect(text(rows[0].querySelector('.name'))).toBe('多類別');
    expect(rows[0].querySelector('.name .badge')).toBeNull();

    for (const [row, icon, count] of [[rows[1], '📱', '12'], [rows[2], '🎁', '2']] as const) {
      expect(row.querySelector('app-split-folder')).toBeNull();
      expect(text(row.querySelector(':scope > .ico'))).toBe(icon);
      expect(text(row.querySelector('.name .badge'))).toBe(count);
    }
  });

  it('reads a split row\'s full member count from screen-reader text outside the hidden folder', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    const split = { id: 4, kind: 'split' as const, name: null, merchant: null, description: null, count: 5, total: '-500.0000', currency: 'TWD' };
    const installment = { ...split, id: 5, kind: 'installment' as const, count: 12 };
    flushEntries([
      makeEntry({ id: 40, group: split, category_icon: '🍜', category_color: '#f0cd92' }),
      makeEntry({ id: 50, name: '手機', group: installment, category_icon: '📱', category_color: '#cc7676' }),
    ], 50);
    fixture.detectChanges();

    const [row, plain] = Array.from(el.querySelectorAll<HTMLElement>('.entry-row'));
    const label = row.querySelector<HTMLElement>(':scope > .sr-only')!;
    expect(text(label)).toBe('共 5 項');
    expect(label.closest('[aria-hidden="true"]')).toBeNull();
    expect(row.textContent).toContain('共 5 項');
    expect(row.querySelector('app-split-folder')?.getAttribute('aria-hidden')).toBe('true');
    expect(row.querySelector('.name .badge')).toBeNull();
    expect(plain.querySelector('.sr-only')).toBeNull();
    expect(text(plain.querySelector('.name .badge'))).toBe('12');
  });

  it('nets each day in the main currency and shows a transfer pair as one neutral row', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    flushEntries([
      makeEntry({ id: 1, amount: '-170.0000' }),
      makeEntry({ id: 2, amount: '-1166.0000' }),
      makeEntry({ id: 3, kind: 'transfer_out', amount: '-10000.0000', account_name: '國泰主帳戶', transfer_group_id: 'g-1', category: null, category_icon: null, category_color: null }),
      makeEntry({ id: 4, kind: 'transfer_in', amount: '10000.0000', account_name: 'Line Bank', transfer_group_id: 'g-1', category: null, category_icon: null, category_color: null }),
      makeEntry({ id: 5, kind: 'expense', amount: '-500.0000', currency: 'JPY', account_name: '日幣現金' }),
    ]);
    fixture.detectChanges();

    expect(text(el.querySelector('.day b'))).toBe('−$1,336');
    // The ¥500 row is not in the day net: the header says so.
    expect(text(el.querySelector('.day .net-hint'))).toBe('僅計主幣種');
    const transfer = Array.from(el.querySelectorAll('.entry-row')).find(row => text(row.querySelector('.sub')).includes('→'))!;
    expect(text(transfer.querySelector('.sub'))).toBe('國泰主帳戶 → Line Bank');
    expect(text(transfer.querySelector('.amt'))).toBe('$10,000');
    expect(transfer.querySelector('.amt')!.classList.contains('neg')).toBe(false);
    expect(Array.from(transfer.querySelectorAll('.pill')).map(text)).toEqual(['轉帳']);
    expect(el.querySelectorAll('.entry-row').length).toBe(4);
  });

  it('asks the server to hide rewards and drops any that still arrive', () => {
    const { fixture, el } = render('phone', makePreference({ hide_rewards_on_timeline: true }));
    flushSummary('2026-10');
    const req = flushEntries([
      makeEntry({ id: 1, name: '午餐' }),
      makeEntry({ id: 2, kind: 'reward', name: '紅利回饋 · 網購 3%', amount: '124.0000' }),
    ]);
    fixture.detectChanges();

    expect(req.request.params.get('hide_rewards')).toBe('true');
    expect(Array.from(el.querySelectorAll('.entry-row .name')).map(text)).toEqual(['午餐']);
  });

  it('opens the entry detail on tap and highlights the selected entry', () => {
    const layout = { selectedEntryId: signal<number | null>(2) };
    localStorage.setItem(VIEW_KEY, 'list');
    const { fixture, el } = render('panes', makePreference(), [{ provide: AccountingLayoutComponent, useValue: layout }]);
    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 1, name: '午餐' }), makeEntry({ id: 2, name: '捷運' })]);
    fixture.detectChanges();
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);

    const rows = Array.from(el.querySelectorAll<HTMLButtonElement>('.entry-row'));
    expect(rows.map(row => row.classList.contains('sel'))).toEqual([false, true]);
    expect(rows.map(row => row.getAttribute('aria-current'))).toEqual([null, 'true']);
    rows[0].click();

    expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 1], {});
  });

  it('opens the 多類別 group view from a split row (the list noted as its origin); installment and reward rows open the detail', () => {
    localStorage.setItem(VIEW_KEY, 'list');
    const { fixture, el } = render();
    flushSummary('2026-10');
    const split = { id: 4, kind: 'split' as const, name: null, merchant: null, description: null, count: 2, total: '-300.0000', currency: 'TWD' };
    const installment = { ...split, id: 5, kind: 'installment' as const, count: 12 };
    const reward = { ...split, id: 6, kind: 'reward_claim' as const, count: 2 };
    flushEntries([
      makeEntry({ id: 40, group: split }),
      makeEntry({ id: 41, group: split }),
      makeEntry({ id: 50, name: '手機', group: installment }),
      makeEntry({ id: 60, kind: 'reward', amount: '12.0000', group: reward }),
    ]);
    fixture.detectChanges();
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigate').mockResolvedValue(true);
    const url = vi.spyOn(router, 'url', 'get').mockReturnValue('/accounting?month=2026-10');

    const rows = Array.from(el.querySelectorAll<HTMLButtonElement>('.entry-row'));
    expect(rows.map(row => row.hasAttribute('data-split'))).toEqual([true, false, false]);
    rows[0].click();
    expect(navigate).toHaveBeenLastCalledWith(['/accounting/entries', 40, 'group'], { state: { groupDepth: 1 } });
    // Two-pane layout with a page open on the right: that page, not the list, is below the group view (no depth).
    for (const open of ['/accounting/entries/9', '/accounting/entries/43', '/accounting/entries/52/group']) {
      url.mockReturnValue(open);
      rows[0].click();
      expect(navigate).toHaveBeenLastCalledWith(['/accounting/entries', 40, 'group'], {});
    }
    rows[1].click();
    expect(navigate).toHaveBeenLastCalledWith(['/accounting/entries', 50], {});
    rows[2].click();
    expect(navigate).toHaveBeenLastCalledWith(['/accounting/entries', 60], {});
  });

  it('marks the first row once its entry is opened, and moves the mark with the routed entry', () => {
    const layout = { selectedEntryId: signal<number | null>(null) };
    localStorage.setItem(VIEW_KEY, 'list');
    const { fixture, el } = render('panes', makePreference(), [{ provide: AccountingLayoutComponent, useValue: layout }]);
    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 1, name: '午餐' }), makeEntry({ id: 2, name: '捷運' }), makeEntry({ id: 3, name: '早餐' })]);
    fixture.detectChanges();
    const current = () => Array.from(el.querySelectorAll('.entry-row')).map(row => row.getAttribute('aria-current'));

    expect(current()).toEqual([null, null, null]);
    layout.selectedEntryId.set(1);
    fixture.detectChanges();
    expect(current()).toEqual(['true', null, null]);
    expect(el.querySelector('.entry-row')!.classList).toContain('sel');
    layout.selectedEntryId.set(3);
    fixture.detectChanges();
    expect(current()).toEqual([null, null, 'true']);
  });

  it('marks a group row when the routed entry is any of its members on the page; single rows stay by id', () => {
    const group = { id: 4, kind: 'split' as const, name: null, merchant: null, description: null, count: 3, total: '-30', currency: 'TWD' };
    const layout = { selectedEntryId: signal<number | null>(null) };
    localStorage.setItem(VIEW_KEY, 'list');
    const { fixture, el } = render('panes', makePreference(), [{ provide: AccountingLayoutComponent, useValue: layout }]);
    flushSummary('2026-10');
    // Newest first: the group's row takes its first-seen member (9) as `entryId`; 7 and 8 come later on the page.
    flushEntries([
      makeEntry({ id: 9, group }),
      makeEntry({ id: 5, name: '午餐' }),
      makeEntry({ id: 8, group }),
      makeEntry({ id: 7, group }),
    ]);
    fixture.detectChanges();
    const rows = () => Array.from(el.querySelectorAll<HTMLElement>('.entry-row'));
    expect(rows().map(row => row.dataset['entryId'])).toEqual(['9', '5']);
    // ↑ / ↓ in the layout find the current row through these, as the highlight does.
    expect(rows().map(row => row.dataset['memberIds'])).toEqual(['9 8 7', '5']);

    for (const member of [9, 8, 7]) {
      layout.selectedEntryId.set(member);
      fixture.detectChanges();
      expect(rows().map(row => row.getAttribute('aria-current'))).toEqual(['true', null]);
      expect(rows()[0].classList).toContain('sel');
    }
    layout.selectedEntryId.set(5);
    fixture.detectChanges();
    expect(rows().map(row => row.getAttribute('aria-current'))).toEqual([null, 'true']);
    // A member not on the page (the group has 3 here; any other id) marks nothing.
    layout.selectedEntryId.set(6);
    fixture.detectChanges();
    expect(rows().map(row => row.getAttribute('aria-current'))).toEqual([null, null]);
  });

  it('gives group rows the ids of their members on the page and single / transfer rows their own id', () => {
    const group = { id: 4, kind: 'split' as const, name: null, merchant: null, description: null, count: 5, total: '-30', currency: 'TWD' };
    const rows = buildDays(
      [
        makeEntry({ id: 9, group }),
        makeEntry({ id: 5 }),
        makeEntry({ id: 3, kind: 'transfer_out', amount: '-10.0000', transfer_group_id: 't-1' }),
        makeEntry({ id: 4, kind: 'transfer_in', amount: '10.0000', transfer_group_id: 't-1' }),
        makeEntry({ id: 8, group }),
      ],
      'TWD',
      false,
    ).flatMap(day => day.rows);
    expect(rows.map(row => [row.entryId, row.memberIds])).toEqual([[9, [9, 8]], [5, [5]], [3, [3]]]);
  });

  it('loads the next page from the 載入更多 fallback', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    flushEntries(Array.from({ length: 50 }, (_, i) => makeEntry({ id: i + 1 })), 60);
    fixture.detectChanges();

    (el.querySelector('button.more') as HTMLButtonElement).click();
    const req = flushEntries(Array.from({ length: 10 }, (_, i) => makeEntry({ id: 51 + i })), 60);
    fixture.detectChanges();

    expect(req.request.params.get('offset')).toBe('50');
    expect(el.querySelector('button.more')).toBeNull();
  });

  it('renders the filter bar with search and 帳戶 inline at sheet width, no ⌕ toggle', () => {
    const { fixture, el } = render('sheet');
    flushSummary('2026-10');
    flushEntries([]);
    fixture.detectChanges();
    expect(el.querySelector('.search-toggle')).toBeNull();
    expect(el.querySelector('.filter-bar-row .filter-q')).not.toBeNull();
    expect(el.querySelector('.filter-bar-row .filter-account')).not.toBeNull();
    expect(el.querySelector('.filter-kind')).toBeNull();

    (el.querySelector('.filter-toggle') as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(el.querySelector('.filter-panel .filter-kind')).not.toBeNull();
    httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');

    const select = el.querySelector('.filter-account') as HTMLSelectElement;
    select.value = '7';
    select.dispatchEvent(new Event('change'));
    fixture.detectChanges();

    const req = flushEntries([]);
    expect(req.request.params.getAll('account_id')).toEqual(['7']);
  });
  it('places the filter bar below the month summary and directly above the results', () => {
    const { fixture, el } = render('sheet');
    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 1 })]);
    fixture.detectChanges();
    fixture.componentInstance.setKind('expense');
    fixture.detectChanges();
    flushEntries([makeEntry({ id: 1 })], 1);
    fixture.detectChanges();
    const follows = (a: Element | null, b: Element | null) =>
      !!a && !!b && !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const sum = el.querySelector('.sum');
    const bar = el.querySelector('app-filter-bar');
    const row = el.querySelector('.match-row');
    const entry = el.querySelector('.entry-row');
    expect(follows(sum, bar)).toBe(true);
    expect(follows(bar, row)).toBe(true);
    expect(follows(row, entry)).toBe(true);
  });
  it('notes the currencies left out of the month totals', () => {
    const { fixture, el } = render();
    flushSummary('2026-10', { missing_rates: ['JPY', 'USD'] });
    flushEntries([]);
    fixture.detectChanges();
    expect(text(el.querySelector('.missing-rates'))).toBe('部分外幣未換算 (JPY, USD)');

    (el.querySelector('.month-prev') as HTMLButtonElement).click();
    fixture.detectChanges();
    flushSummary('2026-09');
    flushEntries([]);
    fixture.detectChanges();
    expect(el.querySelector('.missing-rates')).toBeNull();
  });

  it('re-reads the preference after it is saved and reloads with the new reward setting', () => {
    const { fixture } = render();
    flushSummary('2026-10');
    expect(flushEntries([]).request.params.get('hide_rewards')).toBe('false');

    TestBed.inject(AccountingService).updatePreference(makePreference({ hide_rewards_on_timeline: true })).subscribe();
    httpMock!.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/preference').flush(makePreference({ hide_rewards_on_timeline: true }));
    fixture.detectChanges();

    flushSummary('2026-10');
    expect(flushEntries([]).request.params.get('hide_rewards')).toBe('true');
  });

  it('replaces the rows with the skeleton while another month loads', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 1, name: '午餐' })]);
    fixture.detectChanges();

    (el.querySelector('.month-next') as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(el.querySelectorAll('.entry-row').length).toBe(0);
    expect(el.querySelector('app-skeleton')).not.toBeNull();
    expect(el.querySelector('.empty')).toBeNull();

    flushSummary('2026-11');
    flushEntries([makeEntry({ id: 2, entry_date: '2026-11-01', name: '捷運' })]);
    fixture.detectChanges();
    expect(Array.from(el.querySelectorAll('.entry-row .name')).map(text)).toEqual(['捷運']);
    expect(el.querySelector('app-skeleton')).toBeNull();
  });

  it('keeps the current rows on screen while the same month refreshes after an entry write', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 1, name: '午餐' })]);
    fixture.detectChanges();

    TestBed.inject(AccountingService).deleteEntry(99).subscribe();
    httpMock!.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/entries/99').flush(null);
    fixture.detectChanges();
    flushQueue();
    expect(Array.from(el.querySelectorAll('.entry-row .name')).map(text)).toEqual(['午餐']);
    expect(el.querySelector('app-skeleton')).toBeNull();

    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 3, name: '晚餐' })]);
    fixture.detectChanges();
    expect(Array.from(el.querySelectorAll('.entry-row .name')).map(text)).toEqual(['晚餐']);
  });
  it('shows 記錄讀取失敗 with 重試 instead of rows or empty text, and 重試 reloads page 1', () => {
    const { fixture, el } = render();
    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 1, name: '午餐' })]);
    fixture.detectChanges();

    (el.querySelector('.month-next') as HTMLButtonElement).click();
    fixture.detectChanges();
    flushSummary('2026-11');
    httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();

    expect(el.querySelectorAll('.entry-row').length).toBe(0);
    expect(text(el.querySelector('.load-error'))).toBe('記錄讀取失敗');
    expect(el.querySelector('.empty')).toBeNull();
    expect(el.querySelector('app-skeleton')).toBeNull();

    (el.querySelector('.list-retry') as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(el.querySelector('app-skeleton')).not.toBeNull();
    const req = flushEntries([makeEntry({ id: 2, entry_date: '2026-11-01', name: '捷運' })]);
    fixture.detectChanges();
    expect(req.request.params.get('offset')).toBe('0');
    expect(el.querySelector('.load-error')).toBeNull();
    expect(Array.from(el.querySelectorAll('.entry-row .name')).map(text)).toEqual(['捷運']);
  });
  it('shows the skeleton, not the empty text, while the first page loads', () => {
    const { fixture, el } = render();
    const skeleton = el.querySelector('app-skeleton');
    expect(skeleton).not.toBeNull();
    expect(skeleton!.getAttribute('aria-busy')).toBe('true');
    expect(skeleton!.getAttribute('aria-label')).toBe('載入中');
    expect(el.querySelector('.empty')).toBeNull();

    flushSummary('2026-10');
    flushEntries([]);
    fixture.detectChanges();
    expect(el.querySelector('app-skeleton')).toBeNull();
    expect(text(el.querySelector('.empty'))).toBe('這個月沒有記錄');
  });

  it('says 沒有符合條件的記錄 with 清除篩選 when the filters match nothing', () => {
    const { fixture, el } = render('sheet');
    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 1 })]);
    fixture.detectChanges();
    fixture.componentInstance.setKind('income');
    fixture.detectChanges();
    flushEntries([], 0);
    fixture.detectChanges();

    expect(text(el.querySelector('.empty'))).toBe('沒有符合條件的記錄');
    expect(el.querySelector('.empty-filtered .clear-filters')).not.toBeNull();
  });

  it('ignores a late page for the previous filters and shows the empty text only for the current ones', () => {
    const { fixture, el } = render('sheet');
    flushSummary('2026-10');
    flushEntries([makeEntry({ id: 1 })]);
    fixture.detectChanges();

    fixture.componentInstance.setKind('income');
    fixture.detectChanges();
    const stale = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
    fixture.componentInstance.setKind('expense');
    fixture.detectChanges();
    const current = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
    expect(current.request.params.get('kind')).toBe('expense');

    stale.flush({ items: [], total: 0, limit: 50, offset: 0 });
    fixture.detectChanges();
    expect(el.querySelector('.empty')).toBeNull();
    expect(el.querySelector('app-skeleton')).not.toBeNull();
    expect(text(el.querySelector('.match-count'))).toBe('符合條件 — 筆');

    current.flush({ items: [], total: 0, limit: 50, offset: 0 });
    fixture.detectChanges();
    expect(text(el.querySelector('.empty'))).toBe('沒有符合條件的記錄');
    expect(text(el.querySelector('.match-count'))).toBe('符合條件 0 筆');
  });
  it('shows an unknown match count when pagination fails', () => {
    const { fixture, el } = render('sheet');
    flushSummary('2026-10'); flushEntries([]); fixture.detectChanges();
    fixture.componentInstance.setKind('expense'); fixture.detectChanges();
    flushEntries([makeEntry({ id: 1 })], 100); fixture.detectChanges();
    fixture.componentInstance.loadMore();
    httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    expect(text(el.querySelector('.match-count'))).toBe('符合條件 — 筆');
    expect(el.querySelector('.entry-row')).toBeNull();
  });

  describe('filters and month totals', () => {
    it('labels the totals 全月 · 未套篩選 and shows the filtered match count while a filter is active', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10', { expense: '-5000', net: '-5000' });
      flushEntries([makeEntry({ id: 1 })]);
      fixture.detectChanges();
      expect(el.querySelector('.sum-scope')).toBeNull();
      expect(el.querySelector('.match-row')).toBeNull();

      fixture.componentInstance.setKind('expense');
      fixture.detectChanges();
      expect(text(el.querySelector('.sum-scope'))).toBe('全月 · 未套篩選');
      // In flight: never the previous filters' count.
      expect(text(el.querySelector('.match-count'))).toBe('符合條件 — 筆');

      flushEntries([makeEntry({ id: 1 }), makeEntry({ id: 2 })], 12);
      fixture.detectChanges();
      expect(text(el.querySelector('.match-count'))).toBe('符合條件 12 筆');
      expect(text(el.querySelector('.sum-expense'))).toBe('−$5,000');
      expect(el.querySelector('.clear-filters')!.getAttribute('aria-label')).toBe('清除篩選');
    });

    it('shows — as the match count when the filtered page fails', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([makeEntry({ id: 1 })], 1);
      fixture.detectChanges();

      fixture.componentInstance.setQuery('午餐');
      fixture.detectChanges();
      httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(text(el.querySelector('.match-count'))).toBe('符合條件 — 筆');
    });

    it('sends the category, project, tag, merchant and amount filters and clears them from 清除篩選', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();

      const timeline = fixture.componentInstance;
      timeline.setCategory('5');
      timeline.setProject('2');
      timeline.setTag('#公司、午餐 ,#午餐');  // the entry form's rule: # stripped, 、/,/space split, duplicates dropped
      timeline.setMerchant('鼎泰');
      timeline.setAmountMin('-500');
      timeline.setAmountMax('abc');
      fixture.detectChanges();
      const req = flushEntries([], 0);
      expect(req.request.params.getAll('category_id')).toEqual(['5']);
      expect(req.request.params.get('project_id')).toBe('2');
      expect(req.request.params.getAll('tag')).toEqual(['公司', '午餐']);
      expect(req.request.params.get('merchant')).toBe('鼎泰');
      expect(req.request.params.get('amount_min')).toBe('-500');
      expect(req.request.params.has('amount_max')).toBe(false);
      fixture.detectChanges();
      expect(timeline.filtersActive()).toBe(true);

      // #261: （無專案） sends no_project=true instead of a project_id and reads 專案：無專案 as a chip.
      timeline.setProject('none');
      fixture.detectChanges();
      const none = flushEntries([], 0);
      expect(none.request.params.get('no_project')).toBe('true');
      expect(none.request.params.has('project_id')).toBe(false);
      expect(timeline.filterChips().map(c => c.label)).toContain('專案：無專案');
      fixture.detectChanges();

      (el.querySelector('.clear-filters') as HTMLButtonElement).click();
      fixture.detectChanges();
      const cleared = flushEntries([]);
      for (const key of ['category_id', 'project_id', 'no_project', 'tag', 'merchant', 'amount_min', 'amount_max']) {
        expect(cleared.request.params.has(key)).toBe(false);
      }
      fixture.detectChanges();
      expect(timeline.filtersActive()).toBe(false);
    });

    const openPanel = (fixture: { detectChanges(): void }, el: HTMLElement) => {
      (el.querySelector('.filter-toggle') as HTMLButtonElement).click();
      fixture.detectChanges();
    };
    const chipLabels = (el: HTMLElement) => Array.from(el.querySelectorAll('.filter-chip')).map(c => text(c).replace(/\s*[×✕x]$/, '').trim());

    it('loads category and project options once when the panel opens, keeps nested names, drops archived projects, single-flights and retries', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      httpMock!.expectNone(r => r.url === '/api/accounting/categories');
      httpMock!.expectNone('/api/accounting/projects');

      openPanel(fixture, el);
      // The real response: roots with nested children (settings_service.list_categories), never a flat list.
      httpMock!.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'expense').flush([
        { id: 1, kind: 'expense', parent_id: null, name: '餐飲', children: [{ id: 2, kind: 'expense', parent_id: 1, name: '午餐', children: [] }] },
      ]);
      httpMock!.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'income').flush([]);
      httpMock!.expectOne('/api/accounting/projects').flush([
        { id: 9, name: '日本', is_archived: false, sort_order: 0 },
        { id: 10, name: '舊案', is_archived: true, sort_order: 1 },
      ]);
      fixture.detectChanges();

      const categories = Array.from(el.querySelectorAll<HTMLOptionElement>('.filter-category option')).map(o => o.textContent?.trim());
      expect(categories).toEqual(['全部類別', '餐飲', '餐飲 › 午餐']);
      const projects = Array.from(el.querySelectorAll<HTMLOptionElement>('.filter-project option')).map(o => o.textContent?.trim());
      expect(projects).toEqual(['全部專案', '（無專案）', '日本']);

      el.querySelector<HTMLSelectElement>('.filter-project')!.dispatchEvent(new Event('focus'));
      httpMock!.expectNone(r => r.url === '/api/accounting/categories');

      // A nested child is selectable and reaches the request as category_id.
      const select = el.querySelector<HTMLSelectElement>('.filter-category')!;
      select.value = '2';
      select.dispatchEvent(new Event('change'));
      fixture.detectChanges();
      expect(flushEntries([], 0).request.params.getAll('category_id')).toEqual(['2']);
    });

    it('does not fetch the choices twice while the first fetch is pending, and retries after a failure', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      openPanel(fixture, el);
      el.querySelector<HTMLSelectElement>('.filter-category')!.dispatchEvent(new Event('focus'));  // pending: no second set
      el.querySelector<HTMLSelectElement>('.filter-project')!.dispatchEvent(new Event('focus'));
      const expense = httpMock!.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'expense');
      httpMock!.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'income').flush([]);
      httpMock!.expectOne('/api/accounting/projects').flush([]);
      expense.flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(el.querySelectorAll('.filter-category option').length).toBe(1);

      openPanel(fixture, el);  // close
      openPanel(fixture, el);  // reopen: after a failure the next open tries again
      httpMock!.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'expense').flush([]);
      httpMock!.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'income').flush([]);
      httpMock!.expectOne('/api/accounting/projects').flush([{ id: 9, name: '日本', is_archived: false, sort_order: 0 }]);
      fixture.detectChanges();
      expect(el.querySelectorAll('.filter-project option').length).toBe(3); // 全部專案 + （無專案） + the fetched one
    });

    it('keeps the typed merchant and bounds when the sheet is closed and reopened, and 清除全部 empties them', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      expect(el.querySelector('.filter-merchant')).toBeNull();
      expect(el.querySelector('.filter-amount-min')).toBeNull();

      openPanel(fixture, el);
      httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');
      const merchant = el.querySelector<HTMLInputElement>('.filter-merchant')!;
      merchant.value = '全聯';
      merchant.dispatchEvent(new Event('change'));
      const min = el.querySelector<HTMLInputElement>('.filter-amount-min')!;
      min.value = '-500';
      min.dispatchEvent(new Event('change'));
      fixture.detectChanges();
      flushEntries([], 0);
      fixture.detectChanges();

      (el.querySelector('.panel-apply') as HTMLButtonElement).click();
      fixture.detectChanges();
      expect(el.querySelector('.filter-merchant')).toBeNull();
      expect(el.querySelector('.filter-amount-min')).toBeNull();
      openPanel(fixture, el);  // reopen: the recreated inputs show the live filters
      expect(el.querySelector<HTMLInputElement>('.filter-merchant')!.value).toBe('全聯');
      expect(el.querySelector<HTMLInputElement>('.filter-amount-min')!.value).toBe('-500');
      expect(chipLabels(el)).toEqual(['商家：全聯', '金額 ≥ -500']);
      expect(text(el.querySelector('.filter-toggle'))).toContain('篩選 2');

      (el.querySelector('.clear-all') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(el.querySelector<HTMLInputElement>('.filter-merchant')!.value).toBe('');
      expect(el.querySelector<HTMLInputElement>('.filter-amount-min')!.value).toBe('');
      expect(el.querySelector('.filter-chip')).toBeNull();
    });

    it('reads 篩選 2 with a 類別 and a 商家 chip; removing the 商家 chip drops merchant from the request', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      openPanel(fixture, el);
      httpMock!.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'expense').flush([
        { id: 1, kind: 'expense', parent_id: null, name: '餐飲', children: [{ id: 2, kind: 'expense', parent_id: 1, name: '午餐', children: [] }] },
      ]);
      httpMock!.expectOne(r => r.url === '/api/accounting/categories' && r.params.get('kind') === 'income').flush([]);
      httpMock!.expectOne('/api/accounting/projects').flush([]);
      fixture.detectChanges();

      fixture.componentInstance.setCategory('2');
      fixture.componentInstance.setMerchant('全聯');
      fixture.detectChanges();
      flushEntries([], 0);
      fixture.detectChanges();
      expect(text(el.querySelector('.filter-toggle'))).toContain('篩選 2');
      expect(chipLabels(el)).toEqual(['類別：餐飲 › 午餐', '商家：全聯']);

      (el.querySelector('.chip-remove[aria-label="移除 商家：全聯"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      const req = flushEntries([], 0);
      expect(req.request.params.has('merchant')).toBe(false);
      fixture.detectChanges();
      expect(chipLabels(el)).toEqual(['類別：餐飲 › 午餐']);
    });

    it('clears the account, kind and query filters from 清除篩選', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();

      const timeline = fixture.componentInstance;
      timeline.setAccount('7');
      timeline.setKind('expense');
      timeline.setQuery('午餐');
      fixture.detectChanges();
      flushEntries([], 0);
      fixture.detectChanges();

      (el.querySelector('.clear-filters') as HTMLButtonElement).click();
      fixture.detectChanges();
      const req = flushEntries([]);
      expect(req.request.params.has('account_id')).toBe(false);
      expect(req.request.params.has('kind')).toBe(false);
      expect(req.request.params.has('q')).toBe(false);
      fixture.detectChanges();
      expect(timeline.filtersActive()).toBe(false);
      expect(el.querySelector('.match-row')).toBeNull();
      expect(el.querySelector('.sum-scope')).toBeNull();
    });

    it('shows the scope label and 清除篩選 without a count in the calendar view', () => {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushDaily('2026-10');
      fixture.componentInstance.setKind('expense');
      fixture.detectChanges();

      expect(text(el.querySelector('.sum-scope'))).toBe('全月 · 未套篩選');
      expect(el.querySelector('.match-count')).toBeNull();
      expect(el.querySelector('.match-row--calendar .clear-filters')).not.toBeNull();
    });
  });

    it('cancels pending search at composition start and debounces only the committed composition', () => {
      vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
      const { fixture, el } = render('sheet');
      flushSummary('2026-10'); flushEntries([]); fixture.detectChanges();
      const input = el.querySelector<HTMLInputElement>('.filter-q')!;
      input.value = '午'; input.dispatchEvent(new InputEvent('input'));
      vi.advanceTimersByTime(200);
      input.dispatchEvent(new CompositionEvent('compositionstart'));
      vi.advanceTimersByTime(400); fixture.detectChanges();
      expectNoEntryPage();
      input.value = '午ㄘ';
      input.dispatchEvent(new InputEvent('input', { isComposing: true }));
      for (const key of ['Enter', 'Escape']) {
        input.dispatchEvent(new KeyboardEvent('keydown', { key, isComposing: true, bubbles: true, cancelable: true }));
      }
      vi.advanceTimersByTime(400); fixture.detectChanges();
      expectNoEntryPage();
      expect(input.value).toBe('午ㄘ');
      input.value = '午餐 ';
      input.dispatchEvent(new CompositionEvent('compositionend', { data: '餐' }));
      vi.advanceTimersByTime(299); fixture.detectChanges();
      expectNoEntryPage();
      vi.advanceTimersByTime(1); fixture.detectChanges();
      expect(flushEntries([]).request.params.get('q')).toBe('午餐');
      vi.advanceTimersByTime(300); fixture.detectChanges();
      expectNoEntryPage();
      expect(input.value).toBe('午餐 ');
    });

    it('cancels a pending timer when a composing input arrives without compositionstart', () => {
      vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
      const { fixture, el } = render('sheet');
      flushSummary('2026-10'); flushEntries([]); fixture.detectChanges();
      const input = el.querySelector<HTMLInputElement>('.filter-q')!;
      input.value = '午'; input.dispatchEvent(new InputEvent('input'));
      vi.advanceTimersByTime(200);
      input.value = '午ㄘ'; input.dispatchEvent(new InputEvent('input', { isComposing: true }));
      vi.advanceTimersByTime(400); fixture.detectChanges();
      expectNoEntryPage();
      expect(fixture.componentInstance.query()).toBe('');
    });

    it('preserves raw search text and caret after committing the trimmed query', () => {
      vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
      const { fixture, el } = render('sheet');
      flushSummary('2026-10'); flushEntries([]); fixture.detectChanges();
      const input = el.querySelector<HTMLInputElement>('.filter-q')!;
      input.value = ' 午餐 '; input.setSelectionRange(2, 2);
      input.dispatchEvent(new InputEvent('input'));
      vi.advanceTimersByTime(300); fixture.detectChanges();
      expect(flushEntries([]).request.params.get('q')).toBe('午餐');
      fixture.detectChanges();
      expect(input.value).toBe(' 午餐 ');
      expect(input.selectionStart).toBe(2);
      expect(input.selectionEnd).toBe(2);
      el.querySelector<HTMLButtonElement>('.clear-filters')!.click(); fixture.detectChanges();
      flushEntries([]); fixture.detectChanges();
      expect(input.value).toBe('');
    });

    it('searches 300 ms after the last keystroke and at once on Enter', () => {
      vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
      vi.setSystemTime(new Date(2026, 9, 2, 12, 0, 0));
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      const input = el.querySelector('.filter-q') as HTMLInputElement;

      input.value = '午';
      input.dispatchEvent(new Event('input'));
      vi.advanceTimersByTime(200);
      input.value = '午餐 ';
      input.dispatchEvent(new Event('input'));
      vi.advanceTimersByTime(299);
      fixture.detectChanges();
      expectNoEntryPage();
      vi.advanceTimersByTime(1);
      fixture.detectChanges();
      expect(flushEntries([]).request.params.get('q')).toBe('午餐');

      input.value = '拉麵';
      input.dispatchEvent(new Event('input'));
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      fixture.detectChanges();
      expect(flushEntries([]).request.params.get('q')).toBe('拉麵');
      vi.advanceTimersByTime(300);
      fixture.detectChanges();
      expectNoEntryPage();
    });

    it('asks for invoice item hits only with a search', () => {
      const { fixture } = render('sheet');
      flushSummary('2026-10');
      expect(flushEntries([]).request.params.has('include_invoice_items')).toBe(false);
      fixture.detectChanges();
      fixture.componentInstance.setQuery('衛生紙');
      fixture.detectChanges();
      expect(flushEntries([]).request.params.get('include_invoice_items')).toBe('true');
      fixture.componentInstance.setQuery('');
      fixture.detectChanges();
      expect(flushEntries([]).request.params.has('include_invoice_items')).toBe(false);
    });

    it('shows the matched invoice item names under the title, and nothing without hits', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([
        makeEntry({ id: 41, name: '全聯', invoice_item_hits: ['衛生紙', '牙膏'] }),
        makeEntry({ id: 42, name: '午餐' }),
        makeEntry({ id: 43, name: '早餐', invoice_item_hits: [] }),
      ]);
      fixture.detectChanges();
      const row = (id: number) => el.querySelector(`.entry-row[data-entry-id="${id}"]`)!;
      expect(text(row(41).querySelector('.invoice-hits'))).toBe('發票：衛生紙、牙膏');
      expect(row(42).querySelector('.invoice-hits')).toBeNull();
      expect(row(43).querySelector('.invoice-hits')).toBeNull();
    });

    it('clears a typed search on Esc without letting the key reach the page, and lets Esc through when empty', () => {
      const { fixture, el } = render('sheet');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      fixture.componentInstance.setQuery('午餐');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      const outer = vi.fn();
      document.addEventListener('keydown', outer);
      const input = el.querySelector('.filter-q') as HTMLInputElement;
      input.value = '午餐';

      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      fixture.detectChanges();
      expect(outer).not.toHaveBeenCalled();
      expect(input.value).toBe('');
      expect(flushEntries([]).request.params.has('q')).toBe(false);

      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      expect(outer).toHaveBeenCalledTimes(1);
      document.removeEventListener('keydown', outer);
    });

  it('keeps the totals block with — while the summary loads and offers 重試 when it fails', () => {
    const { fixture, el } = render();
    flushEntries([]);
    fixture.detectChanges();
    const sum = el.querySelector('.sum')!;
    expect(sum.getAttribute('aria-busy')).toBe('true');
    expect([text(el.querySelector('.sum-expense')), text(el.querySelector('.sum-income')), text(el.querySelector('.sum-net'))]).toEqual(['—', '—', '—']);

    httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary').flush('boom', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    expect(el.querySelector('.sum')).not.toBeNull();
    expect(text(el.querySelector('.sum-error'))).toContain('摘要讀取失敗');
    expect(el.querySelector('.empty')).not.toBeNull();

    (el.querySelector('.sum-retry') as HTMLButtonElement).click();
    fixture.detectChanges();
    flushSummary('2026-10', { expense: '-100' });
    fixture.detectChanges();
    expect(el.querySelector('.sum-error')).toBeNull();
    expect(text(el.querySelector('.sum-expense'))).toBe('−$100');
  });

  it('never clips the three summary figures; they may wrap instead', () => {
    const { fixture, el } = render('phone');
    flushSummary('2026-10', { expense: '-1234567', income: '7654321', net: '6419754' });
    flushEntries([]);
    fixture.detectChanges();
    const figure = el.querySelector('.sum-expense')!;
    const style = getComputedStyle(figure);
    expect(style.whiteSpace).toBe('nowrap'); // the component stylesheet is applied
    expect(style.overflow).toBe('visible');
    expect(style.textOverflow).not.toBe('ellipsis');
    expect(getComputedStyle(el.querySelector('.sum small')!).fontSize).toBe('var(--fs-micro)');
  });

  describe('calendar view', () => {
    it('offers 重試 when the daily figures fail, without touching the day list', () => {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary/daily').flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(text(el.querySelector('.daily-error'))).toContain('每日摘要讀取失敗');

      (el.querySelector('.daily-retry') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushDaily('2026-10', OCT);
      fixture.detectChanges();
      expect(el.querySelector('.daily-error')).toBeNull();
      expect(text(el.querySelector('button.cell[data-date="2026-10-02"] .net'))).toBe('−734');
    });

    it('shows busy daily placeholders and drops previous month figures while ignoring late summary responses', () => {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const { fixture, el } = render('phone');
      expect(el.querySelector('app-calendar-month')!.getAttribute('aria-busy')).toBe('true');
      expect(el.querySelectorAll('.daily-placeholder').length).toBeGreaterThan(0);
      flushSummary('2026-10'); flushDaily('2026-10', OCT); fixture.detectChanges();
      fixture.componentInstance.moveMonth(1); fixture.detectChanges();
      const oldSummary = httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary');
      const oldDaily = httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary/daily');
      // the net is hidden on future days, so previous-month figures are checked through the accessible names
      expect(Array.from(el.querySelectorAll('button.cell')).some(c => c.getAttribute('aria-label')!.includes('支出'))).toBe(false);
      expect(el.querySelectorAll('.daily-placeholder').length).toBeGreaterThan(0);
      fixture.componentInstance.moveMonth(1); fixture.detectChanges();
      flushSummary('2026-12', { expense: '-900' });
      flushDaily('2026-12', { days: [{ date: '2026-12-02', expense: '-900', income: '0', count: 1 }] });
      oldSummary.flush('boom', { status: 500, statusText: 'Server Error' });
      oldDaily.flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(text(el.querySelector('.sum-expense'))).toBe('−$900');
      expect(el.querySelector('button.cell[data-date="2026-12-02"]')!.getAttribute('aria-label')).toContain('支出 $900');
      expect(el.querySelector('.daily-error')).toBeNull();
      expect(el.querySelector('.sum-error')).toBeNull();
      expect(el.querySelector('.daily-placeholder')).toBeNull();
    });

    it('keeps same-month daily numbers with 更新中 until a fresh daily summary arrives', () => {
      const { fixture, el } = renderCalendar();
      TestBed.inject(AccountingService).deleteEntry(99).subscribe();
      httpMock!.expectOne(r => r.method === 'DELETE' && r.url === '/api/accounting/entries/99').flush(null);
      fixture.detectChanges(); flushQueue();
      expect(text(el.querySelector('button.cell[data-date="2026-10-02"] .net'))).toBe('−734');
      expect(text(el.querySelector('.daily-updating'))).toBe('更新中');
      expect(el.querySelector('app-calendar-month')!.getAttribute('aria-busy')).toBe('true');
      expect(el.querySelector('.daily-placeholder')).toBeNull();
      flushSummary('2026-10'); flushDaily('2026-10'); fixture.detectChanges();
      expect(el.querySelector('.daily-updating')).toBeNull();
      expect(el.querySelector('app-calendar-month')!.getAttribute('aria-busy')).toBeNull();
    });

    it('shows the day skeleton, then 這天沒有記錄 or 這天沒有符合條件的記錄', () => {
      const { fixture, el } = renderCalendar();
      (el.querySelector('button.cell[data-date="2026-10-01"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      expect(el.querySelector('app-calendar-day-panel app-skeleton')).not.toBeNull();
      flushEntries([]);
      fixture.detectChanges();
      expect(text(el.querySelector('app-calendar-day-panel .dp-empty'))).toBe('這天沒有記錄');

      fixture.componentInstance.setKind('expense');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(text(el.querySelector('app-calendar-day-panel .dp-empty'))).toBe('這天沒有符合條件的記錄');
    });

    it('shows 記錄讀取失敗 with 重試 for a failed day and reloads that day', () => {
      const { fixture, el } = renderCalendar();
      (el.querySelector('button.cell[data-date="2026-10-05"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(text(el.querySelector('app-calendar-day-panel .dp-error'))).toBe('記錄讀取失敗');
      expect(el.querySelector('app-calendar-day-panel .dp-empty')).toBeNull();

      (el.querySelector('app-calendar-day-panel .dp-retry') as HTMLButtonElement).click();
      fixture.detectChanges();
      const req = flushEntries([makeEntry({ id: 9, entry_date: '2026-10-05' })]);
      fixture.detectChanges();
      expect(req.request.params.get('date_from')).toBe('2026-10-05');
      expect(el.querySelectorAll('app-calendar-day-panel .dp-row').length).toBe(1);
    });

    const OCT: Partial<DailySummary> = {
      days: [
        { date: '2026-10-02', expense: '-1234.0000', income: '500.0000', count: 3 },
        { date: '2026-10-05', expense: '0.0000', income: '50042.0000', count: 2 },
      ],
    };

    function renderCalendar(preference: Preference = makePreference()) {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const rendered = render('phone', preference);
      flushSummary('2026-10');
      flushDaily('2026-10', OCT);
      expectNoEntryPage();
      rendered.fixture.detectChanges();
      return rendered;
    }

    describe('calendar data', () => {
      it('tells CalendarDataService the month in 日曆 and null in 清單 or on destroy', () => {
        const { fixture, el } = renderCalendar();
        expect(fakeCalendarData.month()).toBe('2026-10');
        viewButton(el, '清單').click();
        fixture.detectChanges();
        flushEntries([]);
        expect(fakeCalendarData.month()).toBeNull();
        viewButton(el, '日曆').click();
        fixture.detectChanges();
        flushDaily('2026-10');
        expect(fakeCalendarData.month()).toBe('2026-10');
        fixture.destroy();
        expect(fakeCalendarData.month()).toBeNull();
      });

      it('colours the dots from the category list and falls back for an unknown key', () => {
        const { fixture, el } = renderCalendar();
        const kinds = httpMock!.match(r => r.url === '/api/accounting/categories');
        expect(kinds.length).toBe(2);
        for (const req of kinds) {
          req.flush(req.request.params.get('kind') === 'expense' ? [makeCategory({ id: 3, color: '#abc' })] : []);
        }
        httpMock!.expectOne('/api/accounting/projects').flush([]);
        fakeCalendarData.data.set({
          ...EMPTY_CALENDAR_DATA,
          dots: new Map([['2026-10-02', [{ key: '3' }, { key: '99' }] as never]]),
          dotsState: 'ready',
        });
        fixture.detectChanges();
        const dots = [...el.querySelectorAll<HTMLElement>('button.cell[data-date="2026-10-02"] .dot')];
        expect(dots.length).toBe(2);
        expect(dots[0].style.background).toBe('rgb(170, 187, 204)');
        expect(dots[1].style.background).toBe(FALLBACK_COLOR);
      });

      it('colours a dot as the month distribution shows its category, before the category list is consulted', () => {
        localStorage.setItem(VIEW_KEY, 'calendar');
        const { fixture, el } = render('phone', makePreference());
        const root = (category_id: number, expense: string, color: string | null = null) => ({ category_id, name: `類別${category_id}`, color, expense });
        flushSummary('2026-10', {
          expense: '-2700.0000',
          net: '-2700.0000',
          by_category: [root(1, '-700'), root(2, '-600', '#d0864a'), root(3, '-500'), root(4, '-400'), root(5, '-300'), root(6, '-200')],
        });
        flushDaily('2026-10', OCT);
        expectNoEntryPage();
        fixture.detectChanges();
        for (const req of httpMock!.match(r => r.url === '/api/accounting/categories')) {
          req.flush(req.request.params.get('kind') === 'expense' ? [makeCategory({ id: 1, color: null }), makeCategory({ id: 7, color: '#abc' })] : []);
        }
        httpMock!.expectOne('/api/accounting/projects').flush([]);
        fakeCalendarData.data.set({
          ...EMPTY_CALENDAR_DATA,
          dots: new Map([['2026-10-02', [{ key: '1' }, { key: '2' }, { key: '3' }, { key: '6' }, { key: '7' }, { key: '99' }] as never]]),
          dotsState: 'ready',
        });
        fixture.detectChanges();
        const dots = [...el.querySelectorAll<HTMLElement>('button.cell[data-date="2026-10-02"] .dot')];
        // The grid draws at most three dots; the colour list itself carries all six.
        expect(dots.slice(0, 3).map(dot => dot.style.background)).toEqual(['var(--app-series-1)', 'rgb(208, 134, 74)', 'var(--app-series-3)']);
        expect(fixture.componentInstance.calendarDots().get('2026-10-02')).toEqual([
          'var(--app-series-1)',
          '#d0864a',
          'var(--app-series-3)',
          'var(--app-category-other)',
          '#abc',
          FALLBACK_COLOR,
        ]);
      });

      it('passes invoice days to the grid', () => {
        const { fixture, el } = renderCalendar();
        fakeCalendarData.data.set({ ...EMPTY_CALENDAR_DATA, invoiceDays: new Map([['2026-10-22', 1]]), invoiceState: 'ready' });
        fixture.detectChanges();
        expect(el.querySelector('button.cell[data-date="2026-10-22"] .inv-dot')).not.toBeNull();
        expect(el.querySelector('button.cell[data-date="2026-10-23"] .inv-dot')).toBeNull();
      });

      it('shows 發票待對帳 in the two-pane layout', () => {
        localStorage.setItem(VIEW_KEY, 'calendar');
        const { fixture, el } = render('panes');
        flushSummary('2026-10');
        flushDaily('2026-10');
        fakeCalendarData.data.set({ ...EMPTY_CALENDAR_DATA, invoiceDays: new Map([['2026-10-22', 1]]), invoiceState: 'ready' });
        fixture.detectChanges();
        expect(el.querySelector('button.cell[data-date="2026-10-22"] .inv-mark')).not.toBeNull();
      });

      it('renders the grid without dots when the breakdown failed', () => {
        const { fixture, el } = renderCalendar();
        fakeCalendarData.data.set({ ...EMPTY_CALENDAR_DATA, dotsState: 'error' });
        fixture.detectChanges();
        expect(el.querySelectorAll('button.cell').length).toBe(31);
        expect(el.querySelector('.dot')).toBeNull();
        expect(el.querySelector('.load-error')).toBeNull();
      });
    });

    it('switches to 日曆 from the radio toggle and remembers it', () => {
      const { fixture, el } = render();
      flushSummary('2026-10');
      flushEntries([makeEntry({ id: 1, name: '午餐' })]);
      fixture.detectChanges();
      const group = el.querySelector('.view-toggle')!;
      expect(group.getAttribute('role')).toBe('radiogroup');
      expect(group.getAttribute('aria-label')).toBe('檢視模式');
      expect(viewButton(el, '清單').getAttribute('aria-checked')).toBe('true');

      viewButton(el, '日曆').click();
      fixture.detectChanges();
      flushDaily('2026-10', OCT);
      fixture.detectChanges();

      expect(localStorage.getItem(VIEW_KEY)).toBe('calendar');
      expect(viewButton(el, '日曆').getAttribute('aria-checked')).toBe('true');
      expect(viewButton(el, '清單').getAttribute('aria-checked')).toBe('false');
      expect(el.querySelector('app-calendar-month')).not.toBeNull();
      expect(el.querySelectorAll('.entry-row').length).toBe(0);
      expect(el.querySelector('.day')).toBeNull();
    });

    it('restores 日曆 on init and loads the daily summary instead of an entry page', () => {
      const { el } = renderCalendar();
      expect(viewButton(el, '日曆').getAttribute('aria-checked')).toBe('true');
      expect(el.querySelectorAll('app-calendar-month button.cell').length).toBe(31);
      expect(text(el.querySelector('button.cell[data-date="2026-10-02"] .net'))).toBe('−734');
      expect(el.querySelector('.sentinel')).toBeNull();
      expect(el.querySelector('button.more')).toBeNull();
    });

    it('defaults to 日曆 in the two-pane layout when nothing is stored', () => {
      const { fixture, el } = render('panes');
      flushSummary('2026-10');
      flushDaily('2026-10');
      expectNoEntryPage();
      fixture.detectChanges();
      expect(viewButton(el, '日曆').getAttribute('aria-checked')).toBe('true');
      expect(el.querySelector('app-calendar-month')).not.toBeNull();
      expect(localStorage.getItem(VIEW_KEY)).toBeNull();
    });

    it('defaults to 清單 on a phone when nothing is stored', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      expect(viewButton(el, '清單').getAttribute('aria-checked')).toBe('true');
      expect(el.querySelector('app-calendar-month')).toBeNull();
    });

    it('keeps a stored 清單 in the two-pane layout and ignores later resizes', () => {
      localStorage.setItem(VIEW_KEY, 'list');
      const { fixture, el } = render('panes');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      expect(viewButton(el, '清單').getAttribute('aria-checked')).toBe('true');

      TestBed.inject(LayoutModeService).set('phone');
      fixture.detectChanges();
      TestBed.inject(LayoutModeService).set('panes');
      fixture.detectChanges();
      expect(viewButton(el, '清單').getAttribute('aria-checked')).toBe('true');
    });

    it('falls back to the list for an unknown stored view', () => {
      localStorage.setItem(VIEW_KEY, 'agenda');
      const { fixture, el } = render();
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      expect(viewButton(el, '清單').getAttribute('aria-checked')).toBe('true');
    });

    it("loads a tapped day's entries under the grid with the list's row markup", () => {
      const { fixture, el } = renderCalendar(makePreference({ hide_rewards_on_timeline: true }));
      const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);

      (el.querySelector('button.cell[data-date="2026-10-02"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
      expect(req.request.params.get('date_from')).toBe('2026-10-02');
      expect(req.request.params.get('date_to')).toBe('2026-10-02');
      expect(req.request.params.get('limit')).toBe('500');
      expect(req.request.params.get('offset')).toBe('0');
      expect(req.request.params.get('hide_rewards')).toBe('true');
      req.flush({
        items: [
          makeEntry({ id: 11, name: '午餐', amount: '-1234.0000' }),
          makeEntry({ id: 12, kind: 'income', name: '退款', amount: '500.0000' }),
        ],
        total: 2,
        limit: 500,
        offset: 0,
      });
      fixture.detectChanges();

      expect(el.querySelector('button.cell[data-date="2026-10-02"]')!.getAttribute('aria-pressed')).toBe('true');
      expect(text(el.querySelector('app-calendar-day-panel .dp-sub'))).toBe('2 筆 · −$734');
      expect(el.querySelector('app-calendar-day-panel .net-hint')).toBeNull();
      const rows = Array.from(el.querySelectorAll<HTMLButtonElement>('app-calendar-day-panel .dp-row'));
      expect(rows.map(row => row.getAttribute('data-entry-id'))).toEqual(['11', '12']);
      expect(text(rows[0].querySelector('.amt'))).toBe('−$1,234');
      expect(rows[0].querySelector('.amt')!.classList).toContain('neg');
      rows[1].click();
      expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 12], { queryParams: {} });

      (el.querySelector('button.cell[data-date="2026-10-02"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      expect(el.querySelector('app-calendar-day-panel')).toBeNull();
      expect(el.querySelector('button.cell[data-date="2026-10-02"]')!.getAttribute('aria-pressed')).toBe('false');
    });

    it('applies the account filter to the day entries', () => {
      const { fixture, el } = renderCalendar();
      (el.querySelector('button.cell[data-date="2026-10-05"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushEntries([]);

      fixture.componentInstance.setAccount('7');
      fixture.detectChanges();
      const req = flushEntries([]);
      expect(req.request.params.getAll('account_id')).toEqual(['7']);
      expect(req.request.params.get('date_from')).toBe('2026-10-05');
    });

    it('clears the selected day when the month changes', () => {
      const { fixture, el } = renderCalendar();
      (el.querySelector('button.cell[data-date="2026-10-05"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushEntries([makeEntry({ id: 1, entry_date: '2026-10-05' })]);
      fixture.detectChanges();

      (el.querySelector('.month-next') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushSummary('2026-11');
      flushDaily('2026-11');
      expectNoEntryPage();
      fixture.detectChanges();
      expect(el.querySelector('app-calendar-day-panel')).toBeNull();
      expect(el.querySelector('button.cell.sel')).toBeNull();
    });

    it('re-reads the daily summary and the open day after an entry write', () => {
      const { fixture, el } = renderCalendar();
      (el.querySelector('button.cell[data-date="2026-10-05"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushEntries([]);

      TestBed.inject(AccountingService).deleteEntry(3).subscribe();
      httpMock!.expectOne(r => r.method === 'DELETE').flush(null);
      fixture.detectChanges();
      flushQueue();

      flushSummary('2026-10');
      flushDaily('2026-10');
      const req = flushEntries([]);
      expect(req.request.params.get('date_from')).toBe('2026-10-05');
    });

    it('notes the currencies the daily figures leave out', () => {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const { fixture, el } = render();
      flushSummary('2026-10');
      flushDaily('2026-10', { missing_rates: ['JPY'] });
      fixture.detectChanges();
      expect(text(el.querySelector('.missing-rates'))).toBe('部分外幣未換算 (JPY)');
    });

    it('drops a late daily summary for the previous month', () => {
      const { fixture, el } = render();
      flushSummary('2026-10');
      flushEntries([]);
      viewButton(el, '日曆').click();
      fixture.detectChanges();
      const late = httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary/daily');

      (el.querySelector('.month-next') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushSummary('2026-11');
      flushDaily('2026-11');
      late.flush({ month: '2026-10', currency: 'TWD', days: OCT.days, missing_rates: [] });
      fixture.detectChanges();
      expect(el.querySelector('button.cell[data-date="2026-10-02"]')).toBeNull();
      expect(el.querySelectorAll('app-calendar-month .fig').length).toBe(0);
    });

    it('nets the selected day from the rows shown when a filter is active', () => {
      const { fixture, el } = renderCalendar();
      fixture.componentInstance.setKind('expense');
      fixture.detectChanges();
      (el.querySelector('button.cell[data-date="2026-10-02"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      const req = flushEntries([
        makeEntry({ id: 11, name: '午餐', amount: '-200.0000' }),
        makeEntry({ id: 12, name: '咖啡', amount: '-80.0000' }),
        makeEntry({ id: 13, name: '車票', amount: '-900.0000', currency: 'JPY' }),
      ]);
      fixture.detectChanges();

      expect(req.request.params.get('kind')).toBe('expense');
      // The summary says −1,234 / +500 for the day; the filtered TWD rows sum to −280.
      expect(text(el.querySelector('app-calendar-day-panel .dp-sub'))).toContain('−$280');
      expect(text(el.querySelector('app-calendar-day-panel .net-hint'))).toBe('僅計主幣種');
    });

    it('drops a late response for a previously tapped day', () => {
      const { fixture, el } = renderCalendar();
      (el.querySelector('button.cell[data-date="2026-10-02"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      const first = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
      (el.querySelector('button.cell[data-date="2026-10-03"]') as HTMLButtonElement).click();
      fixture.detectChanges();
      const second = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
      expect(second.request.params.get('date_from')).toBe('2026-10-03');

      second.flush({ items: [makeEntry({ id: 5, entry_date: '2026-10-03', name: '薪水' })], total: 1, limit: 500, offset: 0 });
      first.flush({ items: [makeEntry({ id: 2, entry_date: '2026-10-02', name: '午餐' })], total: 1, limit: 500, offset: 0 });
      fixture.detectChanges();
      expect(Array.from(el.querySelectorAll('app-calendar-day-panel .dp-row .name')).map(text)).toEqual(['薪水']);
    });

    it('re-requests the daily summary after a preference save', () => {
      const { fixture } = renderCalendar();
      TestBed.inject(AccountingService).updatePreference(makePreference({ hide_rewards_on_timeline: true })).subscribe();
      httpMock!.expectOne(r => r.method === 'PUT' && r.url === '/api/accounting/preference').flush(makePreference({ hide_rewards_on_timeline: true }));
      fixture.detectChanges();

      flushSummary('2026-10');
      flushDaily('2026-10');
      expectNoEntryPage();
    });

    it("moves today's outline when the date changes and the tab becomes visible again", () => {
      const { fixture, el } = renderCalendar();
      const current = () => el.querySelector('button.cell[aria-current="date"]')?.getAttribute('data-date');
      expect(current()).toBe('2026-10-02');

      fixture.componentInstance.today.set('2026-10-05');
      fixture.detectChanges();
      expect(current()).toBe('2026-10-05');

      vi.setSystemTime(new Date(2026, 9, 3, 0, 5, 0));
      const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
      document.dispatchEvent(new Event('visibilitychange'));
      fixture.detectChanges();
      visibility.mockRestore();
      expect(current()).toBe('2026-10-03');
    });

    it('loads page 1 of the list when switching back to 清單', () => {
      const { fixture, el } = renderCalendar();
      viewButton(el, '清單').click();
      fixture.detectChanges();

      const req = flushEntries([makeEntry({ id: 1, name: '午餐' })]);
      fixture.detectChanges();
      expect(req.request.params.get('offset')).toBe('0');
      expect(req.request.params.get('limit')).toBe('50');
      expect(localStorage.getItem(VIEW_KEY)).toBe('list');
      expect(el.querySelector('app-calendar-month')).toBeNull();
      expect(Array.from(el.querySelectorAll('.entry-row .name')).map(text)).toEqual(['午餐']);
    });
  });

  it('reloads the account filter options after an account write', () => {
    localStorage.setItem(VIEW_KEY, 'list');
    const { fixture, el } = render('panes');
    flushSummary('2026-10');
    flushEntries([]);
    fixture.detectChanges();

    TestBed.inject(AccountingService).createAccount({ name: '新卡' } as never).subscribe();
    httpMock!.expectOne(r => r.method === 'POST' && r.url === '/api/accounting/accounts').flush(makeAccount({ id: 9, name: '新卡' }));
    fixture.detectChanges();
    httpMock!.expectOne(r => r.method === 'GET' && r.url === '/api/accounting/accounts').flush([...ACCOUNTS, makeAccount({ id: 9, name: '新卡' })]);
    flushQueue();
    fixture.detectChanges();

    const options = Array.from(el.querySelectorAll('.filter-account option')).map(text);
    expect(options).toEqual(['全部帳戶', '玉山 UNI', '富邦 J卡', '新卡']);
  });

  describe('day in the URL', () => {
    async function openAt(url: string, stored: string | null = null) {
      if (stored) {
        localStorage.setItem(VIEW_KEY, stored);
      }
      TestBed.configureTestingModule({
        imports: [LedgerTimelineComponent],
        providers: [
          provideHttpClient(),
          provideHttpClientTesting(),
          provideRouter([{ path: '**', children: [] }]),
          { provide: CalendarDataService, useValue: fakeCalendarData },
        ],
      });
      httpMock = TestBed.inject(HttpTestingController);
      TestBed.inject(LayoutModeService).set('phone');
      const router = TestBed.inject(Router);
      await router.navigateByUrl(url);
      const fixture = TestBed.createComponent(LedgerTimelineComponent);
      fixture.detectChanges();
      httpMock.expectOne('/api/accounting/preference').flush(makePreference());
      httpMock.expectOne('/api/accounting/accounts').flush(ACCOUNTS);
      flushQueue();
      fixture.detectChanges();
      return { fixture, el: fixture.nativeElement as HTMLElement, router };
    }

    /** Answer whatever month / day / list requests are pending with empty bodies. */
    function drain(): void {
      for (const req of httpMock!.match(r => r.url === '/api/accounting/entries/summary')) {
        req.flush({ month: req.request.params.get('month'), currency: 'TWD', expense: '0', income: '0', net: '0', missing_rates: [] });
      }
      for (const req of httpMock!.match(r => r.url === '/api/accounting/entries/summary/daily')) {
        req.flush({ month: req.request.params.get('month'), currency: 'TWD', days: [], missing_rates: [] });
      }
      for (const req of httpMock!.match(r => r.url === '/api/accounting/entries')) {
        req.flush({ items: [], total: 0, limit: 50, offset: 0 });
      }
      for (const req of httpMock!.match(r => ['/api/accounting/categories', '/api/accounting/projects'].includes(r.url))) {
        req.flush([]);
      }
    }

    async function settle(fixture: { detectChanges(): void; whenStable(): Promise<unknown> }): Promise<void> {
      fixture.detectChanges();
      await fixture.whenStable();
      drain();
      fixture.detectChanges();
    }

    const cellAt = (el: HTMLElement, date: string) => el.querySelector<HTMLButtonElement>(`button.cell[data-date="${date}"]`)!;

    it('opens a row from the calendar with month and day in the query', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10&day=2026-10-21');
      flushSummary('2026-10');
      flushDaily('2026-10');
      httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush({ items: [makeEntry({ id: 1, name: '午餐' })], total: 1, limit: 500, offset: 0 });
      fixture.detectChanges();
      const navigate = vi.spyOn(router, 'navigate').mockResolvedValue(true);
      el.querySelector<HTMLButtonElement>('.entry-row')!.click();
      expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 1], { queryParams: { month: '2026-10', day: '2026-10-21' } });
    });

    it('keeps the selected day while a pane route without calendar params is open, and drops it on the list URL', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10&day=2026-10-21');
      flushSummary('2026-10');
      flushDaily('2026-10');
      httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush({ items: [], total: 0, limit: 500, offset: 0 });
      fixture.detectChanges();
      expect(cellAt(el, '2026-10-21').classList).toContain('sel');
      await router.navigateByUrl('/accounting/entry');
      await settle(fixture);
      expect(fixture.componentInstance.selectedDay()).toBe('2026-10-21');
      expect(cellAt(el, '2026-10-21').classList).toContain('sel');
      await router.navigateByUrl('/accounting');
      await settle(fixture);
      expect(fixture.componentInstance.selectedDay()).toBeNull();
    });

    it('setView(list) with no day in the URL writes nothing', async () => {
      const { fixture, router } = await openAt('/accounting?month=2026-10', 'calendar');
      drain();
      const navigate = vi.spyOn(router, 'navigate');
      fixture.componentInstance.setView('list');
      expect(navigate).not.toHaveBeenCalled();
    });

    it('selects the day named in the URL and forces 日曆 without storing it', async () => {
      const { fixture, el } = await openAt('/accounting?month=2026-10&day=2026-10-21');
      flushSummary('2026-10');
      flushDaily('2026-10');
      const day = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
      expect(day.request.params.get('date_from')).toBe('2026-10-21');
      expect(day.request.params.get('date_to')).toBe('2026-10-21');
      day.flush({ items: [], total: 0, limit: 500, offset: 0 });
      fixture.detectChanges();
      expect(cellAt(el, '2026-10-21').classList).toContain('sel');
      expect(localStorage.getItem(VIEW_KEY)).toBeNull();
    });

    it('a day outside month wins', async () => {
      const { fixture, el } = await openAt('/accounting?month=2026-09&day=2026-10-21');
      flushSummary('2026-10');
      flushDaily('2026-10');
      drain();
      fixture.detectChanges();
      expect(text(el.querySelector('.month-label'))).toBe('2026 年 10 月');
    });

    it('writes month and day with replaceUrl, merged into the drill-through query', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10&category_id=12', 'calendar');
      const navigate = vi.spyOn(router, 'navigate');
      drain();
      fixture.detectChanges();
      cellAt(el, '2026-10-21').click();
      await settle(fixture);
      expect(router.url).toBe('/accounting?month=2026-10&category_id=12&day=2026-10-21');
      expect(navigate).toHaveBeenCalledWith([], expect.objectContaining({ queryParamsHandling: 'merge', replaceUrl: true }));
    });

    it('clears day when the selected day is tapped again and when the month navigator moves', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10', 'calendar');
      drain();
      fixture.detectChanges();
      cellAt(el, '2026-10-21').click();
      await settle(fixture);
      expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-21');
      cellAt(el, '2026-10-21').click();
      await settle(fixture);
      expect(router.url).toBe('/accounting?month=2026-10');
      cellAt(el, '2026-10-21').click();
      await settle(fixture);
      el.querySelector<HTMLButtonElement>('.month-next')!.click();
      await settle(fixture);
      expect(router.url).toBe('/accounting?month=2026-11');
    });

    it('stepDay crosses the month edge', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10', 'calendar');
      drain();
      fixture.detectChanges();
      cellAt(el, '2026-10-31').click();
      await settle(fixture);
      fixture.componentInstance.stepDay(1);
      await settle(fixture);
      expect(router.url).toBe('/accounting?month=2026-11&day=2026-11-01');
      expect(fixture.componentInstance.selectedDay()).toBe('2026-11-01');
    });

    it('[ and ] on the grid step the day in the URL', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10', 'calendar');
      drain();
      fixture.detectChanges();
      cellAt(el, '2026-10-21').click();
      await settle(fixture);
      const press = async (key: string) => {
        el.querySelector('.cal')!.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
        await settle(fixture);
      };
      await press(']');
      expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-22');
      await press('[');
      await press('[');
      expect(router.url).toBe('/accounting?month=2026-10&day=2026-10-20');
    });

    it('follows Back to a URL without day', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10', 'calendar');
      drain();
      fixture.detectChanges();
      cellAt(el, '2026-10-21').click();
      await settle(fixture);
      expect(el.querySelector('button.cell.sel')).not.toBeNull();
      await router.navigateByUrl('/accounting?month=2026-10');
      await settle(fixture);
      expect(el.querySelector('button.cell.sel')).toBeNull();
      expect(el.querySelector('app-calendar-day-panel')).toBeNull();
      expect(viewButton(el, '日曆').getAttribute('aria-checked')).toBe('true');
    });

    it('a day link does not overwrite a stored 清單: the list returns when day leaves the URL', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10&day=2026-10-21', 'list');
      drain();
      fixture.detectChanges();
      expect(viewButton(el, '日曆').getAttribute('aria-checked')).toBe('true');
      expect(localStorage.getItem(VIEW_KEY)).toBe('list');
      await router.navigateByUrl('/accounting?month=2026-10');
      await settle(fixture);
      expect(viewButton(el, '清單').getAttribute('aria-checked')).toBe('true');
    });

    it('清單 removes day and stores 清單', async () => {
      const { fixture, el, router } = await openAt('/accounting?month=2026-10', 'calendar');
      drain();
      fixture.detectChanges();
      cellAt(el, '2026-10-21').click();
      await settle(fixture);
      viewButton(el, '清單').click();
      await settle(fixture);
      expect(router.url).toBe('/accounting?month=2026-10');
      expect(localStorage.getItem(VIEW_KEY)).toBe('list');
      expect(viewButton(el, '清單').getAttribute('aria-checked')).toBe('true');
    });

    it('openUpcoming writes month and day and stores 日曆', async () => {
      const { fixture, router } = await openAt('/accounting?month=2026-10', 'list');
      drain();
      fixture.detectChanges();
      Object.defineProperty(fixture.componentInstance, 'upcomingBills', { value: () => [{ date: '2026-11-04' }] });
      fixture.componentInstance.openUpcoming();
      await settle(fixture);
      expect(router.url).toBe('/accounting?month=2026-11&day=2026-11-04');
      expect(localStorage.getItem(VIEW_KEY)).toBe('calendar');
    });
  });

  describe('narrow calendar (#318 D6)', () => {
    const TODAY = '2026-10-02';

    /** Opens 日曆 at `url` (phone unless told) with the month's summary and daily figures answered. */
    async function openNarrow(url: string, mode: LayoutMode = 'phone', daily: Partial<DailySummary> = {}) {
      localStorage.setItem(VIEW_KEY, 'calendar');
      TestBed.configureTestingModule({
        imports: [LedgerTimelineComponent],
        providers: [
          provideHttpClient(),
          provideHttpClientTesting(),
          provideRouter([{ path: '**', children: [] }]),
          { provide: CalendarDataService, useValue: fakeCalendarData },
        ],
      });
      httpMock = TestBed.inject(HttpTestingController);
      TestBed.inject(LayoutModeService).set(mode);
      const router = TestBed.inject(Router);
      await router.navigateByUrl(url);
      const fixture = TestBed.createComponent(LedgerTimelineComponent);
      fixture.detectChanges();
      httpMock.expectOne('/api/accounting/preference').flush(makePreference());
      httpMock.expectOne('/api/accounting/accounts').flush(ACCOUNTS);
      flushQueue();
      fixture.detectChanges();
      flushTodayRead(todayItems);
      const month = url.match(/month=(\d{4}-\d{2})/)?.[1] ?? '2026-10';
      flushSummary(month, { expense: '-1250.0000', income: '1000.0000', net: '-250.0000' });
      flushDaily(month, daily);
      fixture.detectChanges();
      const navigate = vi.spyOn(router, 'navigate').mockResolvedValue(true);
      return { fixture, el: fixture.nativeElement as HTMLElement, router, navigate };
    }

    const cells = (el: HTMLElement) => el.querySelectorAll('button.cell');
    const cell = (el: HTMLElement, date: string) => el.querySelector<HTMLButtonElement>(`button.cell[data-date="${date}"]`)!;

    it('narrow 日曆 shows one line of figures under the navigator and no summary card', async () => {
      const { el } = await openNarrow('/accounting?month=2026-10');
      const figures = el.querySelector('.cal-figures')!;
      expect(figures.getAttribute('aria-label')).toBe('本月摘要');
      expect(text(figures)).toContain('支出−$1,250');
      expect(text(figures)).toContain('收入+$1,000');
      expect(text(figures)).toContain('結餘−$250');
      expect(el.querySelector('.sum')).toBeNull();
      expect(el.querySelector('.monthbar-figures')).toBeNull();
    });

    it('narrow 日曆 puts the figures right under the navigator, above the filter bar; 清單 keeps .sum there (F1)', async () => {
      const { el } = await openNarrow('/accounting?month=2026-10');
      const before = (a: Element, b: Element) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
      const row = el.querySelector('.cal-figures-row')!;
      expect(row.previousElementSibling).toBe(el.querySelector('.monthbar'));
      expect(before(row, el.querySelector('app-filter-bar')!)).toBe(true);
      expect(before(row, el.querySelector('app-calendar-month')!)).toBe(true);
    });

    it('清單 below 1024 has .sum directly after the navigator (F1)', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      expect(el.querySelector('.sum')!.previousElementSibling).toBe(el.querySelector('.monthbar'));
    });

    it('narrow 日曆 figures show the error line with 重試', async () => {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const { fixture, el } = render('phone');
      httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary').flush('boom', { status: 500, statusText: 'Server Error' });
      flushDaily('2026-10');
      fixture.detectChanges();
      expect(text(el.querySelector('.cal-figures'))).toContain('摘要讀取失敗');
      el.querySelector<HTMLButtonElement>('.cal-figures .sum-retry')!.click();
      fixture.detectChanges();
      flushSummary('2026-10');
    });

    it('narrow 日曆 keeps the 全月 · 未套篩選 hint when filters are active (Review Focus 5)', async () => {
      const { fixture, el } = await openNarrow('/accounting?month=2026-10');
      expect(el.querySelector('.cal-figures-row .sum-scope')).toBeNull();
      fixture.componentInstance.setKind('expense');
      fixture.detectChanges();
      expect(text(el.querySelector('.cal-figures-row .sum-scope'))).toBe('全月 · 未套篩選');
    });

    it('清單 below 1024 still shows the summary card', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      expect(el.querySelector('.sum')).not.toBeNull();
      expect(el.querySelector('.cal-figures')).toBeNull();
    });

    it('phone default: 31 cells with dots and a 「今天 · 3 筆 … −$250」 bar, no rows (spec Phone default)', async () => {
      todayItems = [makeEntry({ id: 1, name: '早餐' }), makeEntry({ id: 2, name: '捷運' }), makeEntry({ id: 3, name: '咖啡' })];
      fakeCalendarData.data.set({ ...EMPTY_CALENDAR_DATA, dots: new Map([['2026-10-01', [{ key: '3' }, { key: '99' }] as never]]), dotsState: 'ready' });
      const { el } = await openNarrow('/accounting?month=2026-10', 'phone', {
        days: [{ date: TODAY, expense: '-1250.0000', income: '1000.0000', count: 3 }],
      });
      expect(cells(el).length).toBe(31);
      expect(el.querySelectorAll('button.cell[data-date="2026-10-01"] .dot').length).toBe(2);
      const bar = text(el.querySelector('app-calendar-today-bar'));
      expect(bar).toContain('今天 · 3 筆');
      expect(bar).toContain('早餐、捷運、咖啡');
      expect(bar).toContain('−$250');
      expect(el.querySelector('.dp-row')).toBeNull();
      expect(el.querySelector('app-calendar-day-panel')).toBeNull();
    });

    it('tapping the 今天 bar selects today', async () => {
      const { el, navigate } = await openNarrow('/accounting?month=2026-10');
      el.querySelector<HTMLButtonElement>('app-calendar-today-bar .today-bar')!.click();
      expect(navigate).toHaveBeenCalledWith([], expect.objectContaining({ queryParams: { month: '2026-10', day: TODAY }, replaceUrl: true }));
    });

    it('in another month the bar reads 回到今天 and writes month and day to today (spec 回到今天; Review Focus 4)', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-09');
      expect(text(el.querySelector('app-calendar-today-bar'))).toContain('回到今天');
      el.querySelector<HTMLButtonElement>('app-calendar-today-bar .today-bar')!.click();
      fixture.detectChanges();
      expect(navigate).toHaveBeenCalledWith([], expect.objectContaining({ queryParams: { month: '2026-10', day: TODAY }, replaceUrl: true }));
      flushSummary('2026-10');
      flushDaily('2026-10');
      fixture.detectChanges();
      expect(cells(el).length).toBe(7);
      expect(cell(el, TODAY).classList).toContain('sel');
      flushTodayRead(todayItems);
      flushEntries([makeEntry({ id: 5, name: '午餐', entry_date: TODAY })]);
      fixture.detectChanges();
      expect(Array.from(el.querySelectorAll('app-calendar-day-panel .dp-row .name')).map(text)).toEqual(['午餐']);
    });

    it('picking a day collapses the grid to its week without dots and shows 展開整月', async () => {
      fakeCalendarData.data.set({ ...EMPTY_CALENDAR_DATA, dots: new Map([['2026-10-01', [{ key: '3' }] as never]]), dotsState: 'ready' });
      const { fixture, el } = await openNarrow('/accounting?month=2026-10', 'phone', {
        days: [{ date: '2026-10-21', expense: '-100.0000', income: '0.0000', count: 1 }],
      });
      expect(el.querySelectorAll('button.cell[data-date="2026-10-01"] .dot').length).toBe(1);
      cell(el, '2026-10-21').click();
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect([...cells(el)].map(c => c.getAttribute('data-date'))).toEqual([
        '2026-10-18', '2026-10-19', '2026-10-20', '2026-10-21', '2026-10-22', '2026-10-23', '2026-10-24',
      ]);
      expect(el.querySelector('.dot')).toBeNull();
      const expand = el.querySelector<HTMLButtonElement>('button.expand-month')!;
      expect(expand.getAttribute('aria-label')).toBe('展開整月，回到整月日曆');
      expect(text(expand)).toBe('展開整月');
      expect(el.querySelector('app-calendar-today-bar')).toBeNull();
    });

    it('展開整月 clears the day and restores the month grid', async () => {
      const { fixture, el } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([]);
      fixture.detectChanges();
      expect(cells(el).length).toBe(7);
      el.querySelector<HTMLButtonElement>('button.expand-month')!.click();
      fixture.detectChanges();
      expect(cells(el).length).toBe(31);
      expect(el.querySelector('button.expand-month')).toBeNull();
      expect(el.querySelector('app-calendar-today-bar')).not.toBeNull();
    });

    describe('keyboard focus (F2)', () => {
      const focusedDate = () => (document.activeElement as HTMLElement | null)?.getAttribute('data-date');

      it('展開整月 focuses the cell of the day that was open', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
        flushEntries([]);
        fixture.detectChanges();
        const expand = el.querySelector<HTMLButtonElement>('button.expand-month')!;
        expand.focus();
        expand.click();
        fixture.detectChanges();
        await fixture.whenStable();
        expect(cells(el).length).toBe(31);
        expect(document.activeElement).toBe(cell(el, '2026-10-21'));
      });

      it('activating the 今天 bar focuses today in the strip', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10');
        const bar = el.querySelector<HTMLButtonElement>('app-calendar-today-bar .today-bar')!;
        bar.focus();
        bar.click();
        fixture.detectChanges();
        flushEntries([]);
        fixture.detectChanges();
        await fixture.whenStable();
        expect(cells(el).length).toBe(7);
        expect(document.activeElement).toBe(cell(el, TODAY));
      });

      it('] across a week boundary keeps focus on the newly selected cell, and a second ] keeps working', async () => {
        const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-24');
        flushEntries([]);
        fixture.detectChanges();
        const saturday = cell(el, '2026-10-24');
        saturday.focus();
        saturday.dispatchEvent(new KeyboardEvent('keydown', { key: ']', bubbles: true, cancelable: true }));
        fixture.detectChanges();
        flushEntries([]);
        fixture.detectChanges();
        await fixture.whenStable();
        expect(navigate).toHaveBeenLastCalledWith([], dayWrite('2026-10', '2026-10-25'));
        expect(focusedDate()).toBe('2026-10-25');
        (document.activeElement as HTMLElement).dispatchEvent(new KeyboardEvent('keydown', { key: ']', bubbles: true, cancelable: true }));
        fixture.detectChanges();
        flushEntries([]);
        fixture.detectChanges();
        await fixture.whenStable();
        expect(navigate).toHaveBeenLastCalledWith([], dayWrite('2026-10', '2026-10-26'));
        expect(focusedDate()).toBe('2026-10-26');
      });

      it('a swipe on the day area does not pull focus into the grid', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10&day=2026-10-24');
        flushEntries([]);
        fixture.detectChanges();
        (document.activeElement as HTMLElement | null)?.blur();
        swipe(el.querySelector('.day-area')!, [200, 300], [120, 305]);
        fixture.detectChanges();
        flushEntries([]);
        fixture.detectChanges();
        await fixture.whenStable();
        expect(document.activeElement === document.body || !el.querySelector('app-calendar-month')!.contains(document.activeElement)).toBe(true);
      });
    });

    it('tapping a neighbour-month day in the strip selects it and month follows (Review Focus 1)', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-01');
      flushEntries([]);
      fixture.detectChanges();
      cell(el, '2026-09-28').click();
      expect(navigate).toHaveBeenCalledWith([], expect.objectContaining({ queryParams: { month: '2026-09', day: '2026-09-28' }, replaceUrl: true }));
    });

    it('sheet mode (760–1023) gets the same narrow calendar', async () => {
      const { el } = await openNarrow('/accounting?month=2026-10', 'sheet');
      expect(el.querySelector('.cal-figures')).not.toBeNull();
      expect(el.querySelector('app-calendar-today-bar')).not.toBeNull();
      expect(el.querySelector('.sum')).toBeNull();
    });

    /** A pointer gesture the way the swipe directive reads it: pointerdown on `el`, pointerup on `el` (events bubble to the host). */
    function swipe(el: Element, from: [number, number], to: [number, number]): void {
      const ptr = (type: string, x: number, y: number) => {
        const ev = new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true });
        Object.defineProperty(ev, 'pointerId', { value: 1 });
        Object.defineProperty(ev, 'isPrimary', { value: true });
        el.dispatchEvent(ev);
      };
      ptr('pointerdown', from[0], from[1]);
      ptr('pointerup', to[0], to[1]);
    }

    const panel = (el: HTMLElement) => el.querySelector('app-calendar-day-panel')!;
    const dayWrite = (month: string, day: string) => expect.objectContaining({ queryParams: { month, day }, replaceUrl: true });

    it('picking 10/21 lists its rows under 「10/21 週三」 with the count and net (spec Picking a day on a phone)', async () => {
      const { fixture, el } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([
        makeEntry({ id: 1, name: '午餐', amount: '-1000.0000', entry_date: '2026-10-21' }),
        makeEntry({ id: 2, name: '咖啡', amount: '-96.0000', entry_date: '2026-10-21' }),
        makeEntry({ id: 3, name: '晚餐', amount: '-2000.0000', entry_date: '2026-10-21' }),
      ]);
      fixture.detectChanges();
      expect(text(panel(el).querySelector('.dp-label'))).toBe('10/21 週三');
      expect(text(panel(el).querySelector('.dp-sub'))).toBe('3 筆 · −$3,096');
      expect(panel(el).querySelectorAll('.dp-row').length).toBe(3);
      expect(panel(el).querySelector('.dp-summary')).toBeNull();
    });

    it('the day panel shows the skeleton, the empty / future / filtered copy (bill lines: the billing hints describes)', async () => {
      const { fixture, el } = await openNarrow('/accounting?month=2026-10&day=2026-10-01');
      expect(panel(el).querySelector('app-skeleton')).not.toBeNull();
      flushEntries([]);
      fixture.detectChanges();
      expect(text(panel(el).querySelector('.dp-empty'))).toBe('這天沒有記錄');
      fixture.componentInstance.setKind('expense');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(text(panel(el).querySelector('.dp-empty'))).toBe('這天沒有符合條件的記錄');
    });

    it('a future day reads 還沒到這天 (new on narrow screens)', async () => {
      const { fixture, el } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([]);
      fixture.detectChanges();
      expect(text(panel(el).querySelector('.dp-empty'))).toBe('還沒到這天');
    });

    it('a failed day shows 記錄讀取失敗 with 重試, which reads that day again', async () => {
      const { fixture, el } = await openNarrow('/accounting?month=2026-10&day=2026-10-01');
      httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(text(panel(el).querySelector('.dp-error'))).toBe('記錄讀取失敗');
      panel(el).querySelector<HTMLButtonElement>('.dp-retry')!.click();
      fixture.detectChanges();
      const req = flushEntries([makeEntry({ id: 4, entry_date: '2026-10-01' })]);
      fixture.detectChanges();
      expect(req.request.params.get('date_from')).toBe('2026-10-01');
      expect(panel(el).querySelectorAll('.dp-row').length).toBe(1);
    });

    it('a row opens the entry route with month and day', async () => {
      const { fixture, el, router } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([makeEntry({ id: 7, name: '午餐', entry_date: '2026-10-21' })]);
      fixture.detectChanges();
      const navigate = vi.spyOn(router, 'navigate').mockResolvedValue(true);
      panel(el).querySelector<HTMLButtonElement>('.dp-row')!.click();
      expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 7], { queryParams: { month: '2026-10', day: '2026-10-21' } });
    });

    it('a swipe that ends on a row navigates once (Review Focus 6)', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([makeEntry({ id: 7, name: '午餐', entry_date: '2026-10-21' })]);
      fixture.detectChanges();
      const row = panel(el).querySelector<HTMLButtonElement>('.dp-row')!;
      swipe(row, [200, 300], [120, 305]);
      row.click();
      expect(navigate).toHaveBeenCalledTimes(1);
      expect(navigate).toHaveBeenCalledWith([], dayWrite('2026-10', '2026-10-22'));
    });

    it('＋ 在這天記一筆 opens the form dated that day with month and day', async () => {
      const { fixture, el, router } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([]);
      fixture.detectChanges();
      const navigate = vi.spyOn(router, 'navigate').mockResolvedValue(true);
      panel(el).querySelector<HTMLButtonElement>('.dp-add')!.click();
      expect(navigate).toHaveBeenCalledWith(['/accounting/entry'], { queryParams: { date: '2026-10-21', month: '2026-10', day: '2026-10-21' } });
    });

    it('swiping the day area right to left selects the next day (spec Swiping to the next day)', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([]);
      fixture.detectChanges();
      swipe(el.querySelector('.day-area')!, [200, 300], [120, 305]);
      expect(navigate).toHaveBeenCalledTimes(1);
      expect(navigate).toHaveBeenCalledWith([], dayWrite('2026-10', '2026-10-22'));
      fixture.detectChanges();
      flushEntries([makeEntry({ id: 9, name: '早餐', entry_date: '2026-10-22' })]);
      fixture.detectChanges();
      expect(text(panel(el).querySelector('.dp-label'))).toBe('10/22 週四');
      expect(Array.from(panel(el).querySelectorAll('.dp-row .name')).map(text)).toEqual(['早餐']);
    });

    it('swiping the day area left to right selects the previous day', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([]);
      fixture.detectChanges();
      swipe(el.querySelector('.day-area')!, [120, 300], [200, 296]);
      expect(navigate).toHaveBeenCalledWith([], dayWrite('2026-10', '2026-10-20'));
    });

    it('a vertical drag on the day area does not change the day (Review Focus 2)', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([]);
      fixture.detectChanges();
      const area = el.querySelector<HTMLElement>('.day-area')!;
      swipe(area, [200, 300], [205, 180]);
      expect(navigate).not.toHaveBeenCalled();
      expect(area.style.touchAction).toBe('pan-y');
    });

    it('swiping the week strip moves seven days and keeps the weekday; month follows at the edge (Review Focus 3)', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-28');
      flushEntries([]);
      fixture.detectChanges();
      swipe(el.querySelector('.strip-area')!, [200, 30], [120, 34]);
      expect(navigate).toHaveBeenCalledWith([], dayWrite('2026-11', '2026-11-04'));

    });

    it('swiping the day area on 10/31 selects 11/01 and month follows (Review Focus 3)', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-31');
      flushEntries([]);
      fixture.detectChanges();
      swipe(el.querySelector('.day-area')!, [200, 300], [120, 305]);
      expect(navigate).toHaveBeenCalledWith([], dayWrite('2026-11', '2026-11-01'));
    });

    it('a swipe on the month grid with no day selected does nothing', async () => {
      const { el, navigate } = await openNarrow('/accounting?month=2026-10');
      expect(el.querySelector<HTMLElement>('.strip-area')!.style.touchAction || '').toBe('');
      expect(el.querySelector('.day-area')).toBeNull();
      swipe(cell(el, '2026-10-14'), [200, 30], [120, 34]);
      expect(navigate).not.toHaveBeenCalled();
    });

    it('[ and ] from the day panel step the day', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-21');
      flushEntries([]);
      fixture.detectChanges();
      panel(el).dispatchEvent(new KeyboardEvent('keydown', { key: ']', bubbles: true }));
      expect(navigate).toHaveBeenCalledWith([], dayWrite('2026-10', '2026-10-22'));
    });

    it('wide 日曆 is unchanged: no .cal-figures, no today bar, no weekOf', async () => {
      const { fixture, el } = await openNarrow('/accounting?month=2026-10&day=2026-10-21', 'panes');
      flushEntries([]);
      fixture.detectChanges();
      expect(cells(el).length).toBe(31);
      expect(el.querySelector('.monthbar-figures')).not.toBeNull();
      expect(el.querySelector('.cal-figures')).toBeNull();
      expect(el.querySelector('app-calendar-today-bar')).toBeNull();
      expect(el.querySelector('button.expand-month')).toBeNull();
    });

    it('wide 日曆 has an inert .strip-area wrapper: no .day-area, no touch-action, a swipe does nothing', async () => {
      const { fixture, el, navigate } = await openNarrow('/accounting?month=2026-10&day=2026-10-21', 'panes');
      flushEntries([]);
      fixture.detectChanges();
      expect(el.querySelector('.day-area, app-calendar-day-panel')).toBeNull();
      const strip = el.querySelector<HTMLElement>('.strip-area')!;
      expect(strip.style.touchAction || '').toBe('');
      swipe(cell(el, '2026-10-21'), [200, 30], [120, 34]);
      expect(navigate).not.toHaveBeenCalled();
      expect(strip.querySelectorAll('button.cell').length).toBe(31);
    });

    it('the calendar grid instance survives a day pick and 展開整月, keeping focus on a cell', async () => {
      const { fixture, el } = await openNarrow('/accounting?month=2026-10');
      const grid = el.querySelector('app-calendar-month')!;
      const target = cell(el, '2026-10-21');
      target.focus();
      target.click();
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(grid.isConnected).toBe(true);
      expect(el.querySelector('app-calendar-month')).toBe(grid);
      expect(cell(el, '2026-10-21')).toBe(target);
      expect(document.activeElement).toBe(target);
      expect(document.activeElement!.matches('button.cell')).toBe(true);

      el.querySelector<HTMLButtonElement>('button.expand-month')!.click();
      fixture.detectChanges();
      expect(el.querySelector('app-calendar-month')).toBe(grid);
      expect(grid.isConnected).toBe(true);
    });

    describe('< 1024 px search and filter behind a title-row button (Task 5)', () => {
      const toggle = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('app-page-header .cal-filters-toggle');
      const row = (el: HTMLElement) => el.querySelector<HTMLElement>('.filter-bar-row')!;
      const rowShown = (el: HTMLElement) => !row(el).hasAttribute('hidden');
      const dropOptionReads = () => httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');

      it('phone 日曆: the header has the toggle (collapsed) and the row is hidden; clicking opens it with .filter-q focused, again hides it', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10');
        document.body.appendChild(el);
        try {
          const button = toggle(el)!;
          expect(button.getAttribute('aria-label')).toBe('搜尋與篩選');
          expect(button.getAttribute('aria-expanded')).toBe('false');
          expect(button.classList.contains('has-active')).toBe(false);
          expect(rowShown(el)).toBe(false);
          button.click();
          fixture.detectChanges();
          await fixture.whenStable();
          fixture.detectChanges();
          expect(button.getAttribute('aria-expanded')).toBe('true');
          expect(rowShown(el)).toBe(true);
          expect(document.activeElement).toBe(el.querySelector('.filter-q'));
          button.click();
          fixture.detectChanges();
          expect(button.getAttribute('aria-expanded')).toBe('false');
          expect(rowShown(el)).toBe(false);
        } finally {
          el.remove();
        }
      });

      it('the toggle sits inside .page-actions, before the gear slot', async () => {
        const { el } = await openNarrow('/accounting?month=2026-10');
        expect(el.querySelector('app-page-header .page-actions .cal-filters-toggle')).not.toBeNull();
      });

      it('a search text marks the toggle has-active', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10');
        fixture.componentInstance.setQuery('全聯');
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(toggle(el)!.classList.contains('has-active')).toBe(true);
      });

      it('entering 日曆 with a filter active starts expanded', async () => {
        localStorage.setItem(VIEW_KEY, 'list');
        const { fixture, el } = await openNarrow('/accounting?month=2026-10&merchant=%E5%85%A8%E8%81%AF');
        // openNarrow sets the stored view first; the URL carries the filter, so 日曆 opens with it active.
        expect(fixture.componentInstance.filtersActive()).toBe(true);
        expect(toggle(el)!.getAttribute('aria-expanded')).toBe('true');
        expect(rowShown(el)).toBe(true);
      });

      it('with the row collapsed and a filter active the chips stay and × removes the filter', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10&merchant=%E5%85%A8%E8%81%AF');
        toggle(el)!.click();
        fixture.detectChanges();
        expect(rowShown(el)).toBe(false);
        expect(el.querySelector('.filter-chips')).not.toBeNull();
        (el.querySelector('.chip-remove[aria-label="移除 商家：全聯"]') as HTMLButtonElement).click();
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(fixture.componentInstance.merchantFilter()).toBe('');
      });

      it('清單 has no toggle and always shows the row on sheet width', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10', 'sheet');
        viewButton(el, '清單').click();
        fixture.detectChanges();
        httpMock!.match(() => true);
        fixture.detectChanges();
        expect(toggle(el)).toBeNull();
        expect(rowShown(el)).toBe(true);
      });

      it('panes → phone with a search text active: the row is expanded and .filter-q holds the text', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10', 'panes');
        fixture.componentInstance.setQuery('全聯');
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(rowShown(el)).toBe(false);
        TestBed.inject(LayoutModeService).set('phone');
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(TestBed.inject(AccountingOverviewService).calendarFiltersOpen()).toBe(true);
        expect(rowShown(el)).toBe(true);
        expect(el.querySelector<HTMLInputElement>('.filter-q')!.value).toBe('全聯');
      });

      it('panes → phone with the anchored panel open: the panel is closed', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10', 'panes');
        TestBed.inject(CalendarPaneService).commands()!.toggleFilters(document.body);
        fixture.detectChanges();
        dropOptionReads();
        expect(el.querySelector('.filter-panel')).not.toBeNull();
        TestBed.inject(LayoutModeService).set('phone');
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(el.querySelector('.filter-panel')).toBeNull();
      });

      it('phone → panes with the row open: no row is shown and the pane box holds the text', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10');
        fixture.componentInstance.setQuery('全聯');
        fixture.detectChanges();
        httpMock!.match(() => true);
        toggle(el)!.click();
        fixture.detectChanges();
        expect(rowShown(el)).toBe(true);
        TestBed.inject(LayoutModeService).set('panes');
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(rowShown(el)).toBe(false);
        expect(TestBed.inject(CalendarPaneService).search()).toBe('全聯');
      });

      it('collapsing the row with the panel open closes the panel', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10');
        toggle(el)!.click();
        fixture.detectChanges();
        TestBed.inject(CalendarPaneService).commands()!.toggleFilters(document.body);
        fixture.detectChanges();
        dropOptionReads();
        expect(el.querySelector('.filter-panel')).not.toBeNull();
        toggle(el)!.click();
        fixture.detectChanges();
        httpMock!.match(() => true);
        fixture.detectChanges();
        expect(rowShown(el)).toBe(false);
        expect(el.querySelector('.filter-panel')).toBeNull();
      });

      it('leaving 日曆 closes the row state; coming back with nothing active starts collapsed', async () => {
        const { fixture, el } = await openNarrow('/accounting?month=2026-10');
        toggle(el)!.click();
        fixture.detectChanges();
        expect(TestBed.inject(AccountingOverviewService).calendarFiltersOpen()).toBe(true);
        viewButton(el, '清單').click();
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(TestBed.inject(AccountingOverviewService).calendarFiltersOpen()).toBe(false);
        viewButton(el, '日曆').click();
        fixture.detectChanges();
        httpMock!.match(() => true);
        fixture.detectChanges();
        expect(toggle(el)!.getAttribute('aria-expanded')).toBe('false');
      });

      it('a 5-week month renders 5 .week rows and the today bar directly follows .strip-area (no filter row between month bar and grid)', async () => {
        const { el } = await openNarrow('/accounting?month=2026-11');
        expect(el.querySelectorAll('.week').length).toBe(5);
        expect(el.querySelector('.strip-area')!.nextElementSibling!.tagName.toLowerCase()).toBe('app-calendar-today-bar');
        expect(rowShown(el)).toBe(false);
        expect(el.querySelector('.filter-chips')).toBeNull();
      });
    });
  });

  describe('billing hints', () => {
    // Closing day 15, due 20 days later: the 08/16 – 09/15 statement is due on 10/05, the 10/15 one on 11/04.
    const CARD = makeAccount({
      id: 9,
      name: '玉山 UNI',
      is_credit: true,
      closing_day: 15,
      due_rule: 'days_after_closing',
      due_value: 20,
    });
    // `paidTo`: payments count from the closing through the day before the next closing, capped at today (10/02).
    const SEPT = { start: '2026-08-16', end: '2026-09-15', due: '2026-10-05', paidTo: '2026-10-02' };
    const OCT_CYCLE = { start: '2026-09-16', end: '2026-10-15', due: '2026-11-04', paidTo: '2026-10-15' };

    function billRequests(cycle = SEPT, paidTo = cycle.paidTo): { summary: TestRequest; payments: TestRequest } {
      const summary = httpMock!.expectOne(
        r => r.url === '/api/accounting/accounts/9/summary' && r.params.get('date_to') === cycle.end,
      );
      expect(summary.request.params.get('date_from')).toBe(cycle.start);
      const payments = httpMock!.expectOne(
        r => r.url === '/api/accounting/accounts/9/entries' && r.params.get('date_from') === cycle.end,
      );
      expect(payments.request.params.get('kind')).toBe('transfer_in');
      expect(payments.request.params.get('date_to')).toBe(paidTo);
      return { summary, payments };
    }

    function answerBill(
      requests: { summary: TestRequest; payments: TestRequest }, spend: string, payments: string[] = [], statementTotal: string | null = null,
    ): void {
      requests.summary.flush({
        account_id: 9,
        currency: 'TWD',
        date_from: '',
        date_to: '',
        spend,
        income: '0',
        rewards: '0',
        net: spend,
        end_balance: spend,
        count: 4,
        charges: spend,
        statement_total: statementTotal,
      });
      requests.payments.flush({
        items: payments.map((amount, index) => makeEntry({ id: 40 + index, kind: 'transfer_in', account_id: 9, amount })),
        total: payments.length,
        limit: 100,
        offset: 0,
      });
    }

    function flushBill(spend: string, payments: string[] = [], cycle = SEPT, paidTo = cycle.paidTo): void {
      answerBill(billRequests(cycle, paidTo), spend, payments);
    }

    function expectNoBillRequest(): void {
      httpMock!.expectNone(r => r.url.startsWith('/api/accounting/accounts/9/'));
    }

    function flushDayEntries(): void {
      httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush({ items: [], total: 0, limit: 500, offset: 0 });
    }

    function renderCalendarWith(accounts = [...ACCOUNTS, CARD], mode: LayoutMode = 'panes', summary?: Partial<MonthSummary>) {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const rendered = render(mode, makePreference(), [], accounts);
      flushSummary('2026-10', summary);
      flushDaily('2026-10');
      rendered.fixture.detectChanges();
      return rendered;
    }

    function renderListWith(accounts = [...ACCOUNTS, CARD], mode: LayoutMode = 'sheet') {
      const rendered = render(mode, makePreference(), [], accounts);
      flushSummary('2026-10');
      flushEntries([]);
      rendered.fixture.detectChanges();
      return rendered;
    }

    function selectDay(fixture: { detectChanges(): void }, el: HTMLElement, date: string): void {
      (el.querySelector(`button.cell[data-date="${date}"]`) as HTMLButtonElement).click();
      fixture.detectChanges();
      flushDayEntries();
      fixture.detectChanges();
    }

    /** At panes the day's rows are published to the right pane; the narrow day panel needs the narrow layout. */
    function showDayRowsInList(fixture: { detectChanges(): void }): void {
      TestBed.inject(LayoutModeService).set('phone');
      fixture.detectChanges();
    }

    const cell = (el: HTMLElement, date: string) => el.querySelector(`button.cell[data-date="${date}"]`)!;

    it('renders the monthbar figures and no .sum / day panel in 日曆 at panes', () => {
      const { fixture, el } = renderCalendarWith(ACCOUNTS);
      selectDay(fixture, el, '2026-10-05');
      const figures = el.querySelector('.monthbar .monthbar-figures')!;
      expect(figures.getAttribute('aria-label')).toBe('本月摘要');
      expect(text(figures)).toContain('支出');
      expect(text(figures)).toContain('收入');
      expect(text(figures)).toContain('結餘');
      expect(el.querySelector('.sum')).toBeNull();
      expect(el.querySelector('.day-area')).toBeNull();
    });

    it('renders each monthbar amount as a full span plus an aria-hidden abbreviated twin, with the full text as title', () => {
      const { fixture, el } = renderCalendarWith(ACCOUNTS, 'panes', { expense: '-29626', income: '72000', net: '42374' });
      selectDay(fixture, el, '2026-10-05');
      const figures = el.querySelector('.monthbar .monthbar-figures')!;
      const read = (cls: string) => {
        const dd = figures.querySelector(cls)!;
        return [
          text(dd.querySelector('.fig-full')),
          text(dd.querySelector('.fig-short')),
          dd.getAttribute('title'),
          dd.querySelector('.fig-short')!.getAttribute('aria-hidden'),
          dd.querySelector('.fig-full')!.getAttribute('aria-hidden'),
        ];
      };
      expect(read('.sum-expense')).toEqual(['−$29,626', '−$29.6k', '−$29,626', 'true', null]);
      expect(read('.sum-income')).toEqual(['+$72,000', '+$72k', '+$72,000', 'true', null]);
      expect(read('.sum-net')).toEqual(['+$42,374', '+$42.4k', '+$42,374', 'true', null]);
    });

    it('keeps the — placeholder in both spans while the summary has not arrived', () => {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const { fixture, el } = render('panes', makePreference(), [], ACCOUNTS);
      flushDaily('2026-10');
      fixture.detectChanges();
      const dd = el.querySelector('.monthbar-figures .sum-expense')!;
      expect([text(dd.querySelector('.fig-full')), text(dd.querySelector('.fig-short'))]).toEqual(['—', '—']);
      expect(dd.hasAttribute('title')).toBe(false);
      flushSummary('2026-10');
    });

    it('abbreviates large month figures in the short twin only', () => {
      const { fixture, el } = renderCalendarWith(ACCOUNTS, 'panes', { expense: '-1234567', income: '999900', net: '-234667' });
      selectDay(fixture, el, '2026-10-05');
      const pair = (cls: string) => [text(el.querySelector(`.monthbar-figures ${cls} .fig-full`)), text(el.querySelector(`.monthbar-figures ${cls} .fig-short`))];
      expect(pair('.sum-expense')).toEqual(['−$1,234,567', '−$1.23M']);
      expect(pair('.sum-income')).toEqual(['+$999,900', '+$999.9k']);
      expect(pair('.sum-net')).toEqual(['−$234,667', '−$234.7k']);
      expect(el.querySelector('.monthbar-figures .sum-expense')!.getAttribute('title')).toBe('−$1,234,567');
    });

    it('keeps .cal-figures and the day panel in 日曆 at phone width', () => {
      const { fixture, el } = renderCalendarWith(ACCOUNTS, 'phone');
      selectDay(fixture, el, '2026-10-05');
      expect(el.querySelector('.monthbar-figures')).toBeNull();
      expect(el.querySelector('.cal-figures')).not.toBeNull();
      expect(el.querySelector('.sum')).toBeNull();
      expect(el.querySelector('.day-area app-calendar-day-panel')).not.toBeNull();
    });

    it('prints the bank statement total without the 估算 mark once the statement is imported', () => {
      const { fixture, el } = renderCalendarWith();
      answerBill(billRequests(), '-12345.0000', [], '12000.0000');
      fixture.detectChanges();

      selectDay(fixture, el, '2026-10-05');
      showDayRowsInList(fixture);
      expect(text(el.querySelector('app-calendar-day-panel .bill'))).toBe('玉山 UNI 帳單 $12,000 · 到期');
    });

    it('badges an unpaid statement only once it is resolved and shows its line on the due day', () => {
      const { fixture, el } = renderCalendarWith();
      const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
      const requests = billRequests();
      expect(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid')).toBeNull();
      expect(cell(el, '2026-10-15').classList).toContain('closing');

      answerBill(requests, '-12345.0000');
      fixture.detectChanges();
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('帳單');
      expect(cell(el, '2026-10-05').getAttribute('aria-label')).toBe('10 月 5 日 週一，1 張卡繳費到期');

      selectDay(fixture, el, '2026-10-05');
      showDayRowsInList(fixture);
      expectNoBillRequest();
      const line = el.querySelector<HTMLButtonElement>('app-calendar-day-panel .bill')!;
      expect(text(line)).toBe('玉山 UNI 帳單 $12,345（估算） · 到期');
      expect(line.querySelector('i.pi-credit-card[aria-hidden="true"]')).not.toBeNull();
      expect(line.compareDocumentPosition(el.querySelector('app-calendar-day-panel .dp-empty')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      line.click();
      expect(navigate).toHaveBeenCalledWith(['/accounting/accounts', 9]);
    });

    it('draws the compact bill dot (not the 帳單 word) on a due day on a phone', () => {
      const { fixture, el } = renderCalendarWith([...ACCOUNTS, CARD], 'phone');
      answerBill(billRequests(), '-12345.0000');
      fixture.detectChanges();
      expect(cell(el, '2026-10-05').querySelector('.bill-dot')).not.toBeNull();
      expect(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid')).toBeNull();
    });

    it('hides a zero statement everywhere and keeps it resolved across a view switch', () => {
      const { fixture, el } = renderListWith();
      flushBill('0.0000');
      fixture.detectChanges();
      expect(el.querySelector('.bill-banner')).toBeNull();

      viewButton(el, '日曆').click();
      fixture.detectChanges();
      flushDaily('2026-10');
      expectNoBillRequest();
      fixture.detectChanges();
      expect(el.querySelectorAll('.week .tag-bill, .week .tag-paid, .bill-dot').length).toBe(0);
      expect(cell(el, '2026-10-15').classList).toContain('closing');

      selectDay(fixture, el, '2026-10-05');
      expect(el.querySelector('.bill')).toBeNull();
    });

    it('marks a fully paid statement 已繳 and lists no line', () => {
      const { fixture, el } = renderCalendarWith();
      flushBill('-800.0000', ['500.0000', '300.0000']);
      fixture.detectChanges();
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('已繳');
      selectDay(fixture, el, '2026-10-05');
      expect(el.querySelector('.bill')).toBeNull();
    });

    it('passes paid due days: a fully paid statement reads 已繳, a day with one open card reads 帳單', () => {
      const CARD2 = makeAccount({ id: 10, name: '富邦 J卡', is_credit: true, closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });
      const CARD3 = makeAccount({ id: 11, name: '國泰', is_credit: true, closing_day: 22, due_rule: 'days_after_closing', due_value: 20 });
      const { fixture, el } = renderCalendarWith([...ACCOUNTS, CARD, CARD2, CARD3]);
      const answer = (id: number, spend: string, paid: string[], start = SEPT.start, end = SEPT.end, to = SEPT.paidTo) => {
        const summary = httpMock!.expectOne(r => r.url === `/api/accounting/accounts/${id}/summary` && r.params.get('date_to') === end);
        const payments = httpMock!.expectOne(r => r.url === `/api/accounting/accounts/${id}/entries` && r.params.get('date_from') === end);
        expect(summary.request.params.get('date_from')).toBe(start);
        expect(payments.request.params.get('date_to')).toBe(to);
        answerBill({ summary, payments }, spend, paid);
      };
      answer(9, '-800.0000', ['800.0000']);
      answer(10, '-500.0000', []);
      // CARD3 closes on the 22nd: its 09/22 statement is due 10/12.
      answer(11, '-300.0000', ['300.0000'], '2026-08-23', '2026-09-22', '2026-10-02');
      fixture.detectChanges();
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('帳單');
      expect(text(cell(el, '2026-10-12').querySelector('.tag-bill, .tag-paid'))).toBe('已繳');
    });

    it('never reads 已繳 while a same-day card is unresolved or failed (a paid sibling does not settle it)', () => {
      const CARD2 = makeAccount({ id: 10, name: '富邦 J卡', is_credit: true, closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });
      const { fixture, el } = renderCalendarWith([...ACCOUNTS, CARD, CARD2]);
      const requests = (id: number) => ({
        summary: httpMock!.expectOne(r => r.url === `/api/accounting/accounts/${id}/summary`),
        payments: httpMock!.expectOne(r => r.url === `/api/accounting/accounts/${id}/entries`),
      });
      const paid = requests(9);
      const pending = requests(10);
      answerBill(paid, '-800.0000', ['800.0000']);
      fixture.detectChanges();
      // CARD2 is still in flight: the day is a 帳單 day, not 已繳.
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('帳單');
      pending.summary.flush('boom', { status: 500, statusText: 'Server Error' });
      pending.payments.flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      // CARD2 failed: unknown is never 已繳.
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('帳單');
    });

    it('draws no mark for a zero or refund-heavy statement, and a zero beside a paid card reads 已繳', () => {
      const CARD2 = makeAccount({ id: 10, name: '富邦 J卡', is_credit: true, closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });
      const CARD3 = makeAccount({ id: 11, name: '國泰', is_credit: true, closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });
      const { fixture, el } = renderCalendarWith([...ACCOUNTS, CARD, CARD2, CARD3]);
      const answer = (id: number, spend: string, paid: string[]) => {
        const summary = httpMock!.expectOne(r => r.url === `/api/accounting/accounts/${id}/summary`);
        const payments = httpMock!.expectOne(r => r.url === `/api/accounting/accounts/${id}/entries`);
        answerBill({ summary, payments }, spend, paid);
      };
      answer(9, '0.0000', []);
      answer(10, '500.0000', []);
      answer(11, '-800.0000', ['800.0000']);
      fixture.detectChanges();
      expect(el.querySelectorAll('.bill-dot').length).toBe(0);
      expect(el.querySelectorAll('.week .tag-bill, .week .tag-paid').length).toBe(1);
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('已繳');
    });

    it('draws nothing for a lone refund-heavy statement', () => {
      const { fixture, el } = renderCalendarWith();
      flushBill('500.0000');
      fixture.detectChanges();
      expect(el.querySelectorAll('.week .tag-bill, .week .tag-paid, .bill-dot').length).toBe(0);
    });

    it('hides a statement that cannot be read', () => {
      const { fixture, el } = renderCalendarWith();
      const requests = billRequests();
      requests.summary.flush('boom', { status: 500, statusText: 'Server Error' });
      requests.payments.flush({ items: [], total: 0, limit: 100, offset: 0 });
      fixture.detectChanges();
      expect(el.querySelectorAll('.week .tag-bill, .week .tag-paid').length).toBe(0);
    });

    it('shows what was paid and what remains on a partly paid statement', () => {
      const { fixture, el } = renderCalendarWith();
      flushBill('-12345.0000', ['5000.0000']);
      fixture.detectChanges();
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('帳單');

      selectDay(fixture, el, '2026-10-05');
      showDayRowsInList(fixture);
      const line = el.querySelector('app-calendar-day-panel .bill')!;
      expect(text(line)).toBe('玉山 UNI 帳單 $12,345（估算） · 到期 已繳 $5,000 · 剩餘 $7,345');
      expect(line.querySelector('i.pi-credit-card[aria-hidden="true"]')).not.toBeNull();
      expect(line.classList).toContain('partial');
    });

    it('re-resolves after an entry write, keeping the badge until the new figures land', () => {
      const { fixture, el } = renderCalendarWith();
      flushBill('-12345.0000');
      fixture.detectChanges();

      TestBed.inject(AccountingService).deleteEntry(3).subscribe();
      httpMock!.expectOne(r => r.method === 'DELETE').flush(null);
      fixture.detectChanges();
      flushQueue();
      flushSummary('2026-10');
      flushDaily('2026-10');
      const requests = billRequests();
      fixture.detectChanges();
      expect(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid')).not.toBeNull();

      answerBill(requests, '-12345.0000', ['12345.0000']);
      fixture.detectChanges();
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('已繳');
    });

    it('resolves each statement once while moving between months', () => {
      const { fixture, el } = renderCalendarWith();
      flushBill('-100.0000');
      fixture.detectChanges();

      (el.querySelector('.month-next') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushSummary('2026-11');
      flushDaily('2026-11');
      flushBill('-200.0000', [], OCT_CYCLE);
      fixture.detectChanges();
      expect(cell(el, '2026-11-04').querySelector('.tag-bill, .tag-paid')).not.toBeNull();

      (el.querySelector('.month-prev') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushSummary('2026-10');
      flushDaily('2026-10');
      expectNoBillRequest();
      fixture.detectChanges();
      expect(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid')).not.toBeNull();
    });

    it('announces the unpaid due days of the next 7 days in the list and opens the first in the calendar', () => {
      const { fixture, el } = renderListWith();
      flushBill('-12345.0000');
      fixture.detectChanges();

      const banner = el.querySelector<HTMLButtonElement>('.bill-banner')!;
      expect(text(banner)).toBe('近 7 天有 1 筆繳費到期');
      banner.click();
      fixture.detectChanges();
      flushDaily('2026-10');
      flushDayEntries();
      expectNoBillRequest();
      fixture.detectChanges();

      expect(viewButton(el, '日曆').getAttribute('aria-checked')).toBe('true');
      expect(cell(el, '2026-10-05').getAttribute('aria-pressed')).toBe('true');
      expect(text(el.querySelector('app-calendar-day-panel .bill'))).toBe('玉山 UNI 帳單 $12,345（估算） · 到期');
      expect(el.querySelector('app-calendar-day-panel .bill i.pi-credit-card[aria-hidden="true"]')).not.toBeNull();
      expect(el.querySelector('.bill-banner')).toBeNull();
    });

    it("resolves next month's statement for the banner and moves there on tap", () => {
      vi.setSystemTime(new Date(2026, 9, 30, 12, 0, 0));
      const { fixture, el } = renderListWith();
      flushBill('-100.0000', ['100.0000'], SEPT, '2026-10-14');
      flushBill('-200.0000', [], OCT_CYCLE, '2026-10-30');
      fixture.detectChanges();
      expect(text(el.querySelector('.bill-banner'))).toBe('近 7 天有 1 筆繳費到期');

      el.querySelector<HTMLButtonElement>('.bill-banner')!.click();
      fixture.detectChanges();
      flushSummary('2026-11');
      flushDaily('2026-11');
      flushDayEntries();
      expectNoBillRequest();
      fixture.detectChanges();

      expect(text(el.querySelector('.month-label'))).toBe('2026 年 11 月');
      expect(cell(el, '2026-11-04').getAttribute('aria-pressed')).toBe('true');
      expect(text(el.querySelector('app-calendar-day-panel .bill'))).toBe('玉山 UNI 帳單 $200（估算） · 到期');
      expect(el.querySelector('app-calendar-day-panel .bill i.pi-credit-card[aria-hidden="true"]')).not.toBeNull();
    });

    it('no bell link in the month bar on the wide layout', () => {
      const { fixture, el } = renderCalendarWith(ACCOUNTS, 'panes');
      expect(el.querySelector('.monthbar .bell, .monthbar a[href="/notifications"]')).toBeNull();
      expect(el.querySelector('.bell-count, .notif-count')).toBeNull();
      fixture.detectChanges();
    });

    it('no month-bar bell below 760 px', () => {
      const { el } = renderListWith(ACCOUNTS);
      expect(el.querySelector('.bell')).toBeNull();
    });

    it('the timeline reads neither the counterparties nor the reconciliation inbox', () => {
      const { fixture } = renderListWith(ACCOUNTS);
      httpMock!.expectNone('/api/accounting/counterparties');
      httpMock!.expectNone(r => r.url === '/api/accounting/reconciliation/inbox');
      TestBed.inject(AccountingService).deleteEntry(3).subscribe();
      httpMock!.expectOne(r => r.method === 'DELETE').flush(null);
      fixture.detectChanges();
      flushSummary('2026-10');
      flushEntries([]);
      flushQueue();
      httpMock!.expectNone('/api/accounting/counterparties');
      httpMock!.expectNone(r => r.url === '/api/accounting/reconciliation/inbox');
    });

    it('a write still reloads the queue', () => {
      const { fixture } = renderListWith(ACCOUNTS);
      TestBed.inject(AccountingService).deleteEntry(3).subscribe();
      httpMock!.expectOne(r => r.method === 'DELETE').flush(null);
      fixture.detectChanges();
      flushSummary('2026-10');
      flushEntries([]);
      const req = httpMock!.expectOne(r => r.url === '/api/accounting/schedules/instances');
      expect(req.request.params.get('queue')).toBe('true');
      req.flush([]);
    });

    it('badges the due day of a card whose statement is the calendar month', () => {
      const monthly = makeAccount({ id: 9, name: '月結卡', is_credit: true, closing_day: null, due_rule: 'fixed_day', due_value: 5 });
      const { fixture, el } = renderCalendarWith([...ACCOUNTS, monthly]);
      flushBill('-500.0000', [], { start: '2026-09-01', end: '2026-09-30', due: '2026-10-05', paidTo: '2026-10-02' });
      fixture.detectChanges();
      expect(text(cell(el, '2026-10-05').querySelector('.tag-bill, .tag-paid'))).toBe('帳單');
      expect(cell(el, '2026-10-31').classList).toContain('closing');
    });

    it("badges only the master card, with its combined cards' spend in the statement", () => {
      const child = makeAccount({ id: 21, name: '玉山 UNI 副卡', is_credit: true, closing_day: 15, due_rule: 'days_after_closing', due_value: 20, combined_account_id: 9 });
      const { fixture, el } = renderCalendarWith([...ACCOUNTS, CARD, child]);
      const requests = billRequests();
      const childSummary = httpMock!.expectOne(r => r.url === '/api/accounting/accounts/21/summary');
      expect(childSummary.request.params.get('date_to')).toBe(SEPT.end);
      // The 副卡's payments are read with the master's (#196); none here.
      httpMock!.expectOne(r => r.url === '/api/accounting/accounts/21/entries').flush({ items: [], total: 0, limit: 100, offset: 0 });
      answerBill(requests, '-1000.0000');
      childSummary.flush({
        account_id: 21, currency: 'TWD', date_from: '', date_to: '', spend: '-234.0000', income: '0', rewards: '0',
        net: '0', end_balance: '0', count: 1,
      });
      fixture.detectChanges();

      expect(el.querySelectorAll('.week .tag-bill, .week .tag-paid').length).toBe(1);
      expect(cell(el, '2026-10-05').getAttribute('aria-label')).toBe('10 月 5 日 週一，1 張卡繳費到期');
      selectDay(fixture, el, '2026-10-05');
      showDayRowsInList(fixture);
      expect(Array.from(el.querySelectorAll('app-calendar-day-panel .bill')).map(text)).toEqual(['玉山 UNI 帳單 $1,234（估算） · 到期']);
      expect(el.querySelectorAll('app-calendar-day-panel .bill i.pi-credit-card').length).toBe(1);
    });

    it('renders nothing and asks for no statement without credit cards', () => {
      const { fixture, el } = renderListWith(ACCOUNTS);
      httpMock!.expectNone(r => r.url.includes('/accounts/') && r.url.includes('/summary'));
      expect(el.querySelector('.bill-banner')).toBeNull();

      viewButton(el, '日曆').click();
      fixture.detectChanges();
      flushDaily('2026-10');
      fixture.detectChanges();
      expect(el.querySelectorAll('.week .tag, .cell.closing').length).toBe(0);
      selectDay(fixture, el, '2026-10-05');
      expect(el.querySelector('.bill')).toBeNull();
    });
  });

  describe('支出類別分佈 bar', () => {
    /** Canvas AccountingDesktop `:93-107`: five roots + the tail folded into 其他 7,460 (Σ = 38,460). */
    const CANVAS_SUMMARY: Partial<MonthSummary> = {
      expense: '-38460.0000',
      income: '62000.0000',
      net: '23540.0000',
      by_category: [
        { category_id: 1, name: '餐飲', color: '#d0864a', expense: '-9820.0000' },
        { category_id: 2, name: '居家', color: '#4f8f8a', expense: '-8150.0000' },
        { category_id: 3, name: '日用', color: '#4f9a72', expense: '-6930.0000' },
        { category_id: 4, name: '交通', color: '#5f86c9', expense: '-3240.0000' },
        { category_id: 5, name: '娛樂', color: '#8a7cc4', expense: '-2860.0000' },
        { category_id: 6, name: '飲料', color: '#a88a5c', expense: '-2460.0000' },
        { category_id: 7, name: '搬家', color: '#7d889c', expense: '-2800.0000' },
        { category_id: null, name: '未分類', color: null, expense: '-2200.0000' },
      ],
    };
    const CANVAS_ARIA = '支出類別分佈：餐飲 9,820、居家 8,150、日用 6,930、交通 3,240、娛樂 2,860、其他 7,460';

    afterEach(() => {
      TestBed.inject(LayoutModeService).set(null);
    });

    function renderWith(mode: LayoutMode, body?: Partial<MonthSummary>) {
      const rendered = render(mode);
      flushSummary('2026-10', body);
      flushEntries([]);
      rendered.fixture.detectChanges();
      return rendered;
    }

    /** Accessible text of each legend row: `&ngsp;` keeps a space between the name and the amount (`餐飲 9,820`). */
    function legend(el: HTMLElement): string[] {
      return Array.from(el.querySelectorAll('.dist-list .dist-row')).map(row => row.textContent ?? '');
    }

    function segments(el: HTMLElement): HTMLElement[] {
      return Array.from(el.querySelectorAll<HTMLElement>('.dist-bar > span'));
    }

    it('hides the category distribution while the overview is visible', () => {
      const { el, fixture } = renderWith('sheet', CANVAS_SUMMARY);
      const overview = TestBed.inject(AccountingOverviewService);
      expect(el.querySelector('.dist')).not.toBeNull();
      overview.visible.set(true);
      fixture.detectChanges();
      expect(el.querySelector('.dist')).toBeNull();
      expect(el.querySelector('.sum-expense')).not.toBeNull();
      overview.visible.set(false);
      fixture.detectChanges();
      expect(el.querySelector('.dist')).not.toBeNull();
    });

    it('renders six segments weighted by the raw amounts, the aria text and the wrapping legend at the sheet layout', () => {
      const { el } = renderWith('sheet', CANVAS_SUMMARY);
      const bar = el.querySelector('.sum .dist .dist-bar')!;
      expect(bar.getAttribute('role')).toBe('img');
      expect(bar.getAttribute('aria-label')).toBe(CANVAS_ARIA);

      const spans = segments(el);
      expect(spans.map(s => s.style.flexGrow)).toEqual(['9820', '8150', '6930', '3240', '2860', '7460']);
      expect(spans.map(s => s.style.background)).toEqual([
        'rgb(208, 134, 74)',
        'rgb(79, 143, 138)',
        'rgb(79, 154, 114)',
        'rgb(95, 134, 201)',
        'rgb(138, 124, 196)',
        'var(--app-category-other)',
      ]);

      const rows = Array.from(el.querySelectorAll('.dist-list .dist-row'));
      expect(legend(el)).toEqual(['餐飲 9,820', '居家 8,150', '日用 6,930', '交通 3,240', '娛樂 2,860', '其他 7,460']);
      expect(rows.map(row => text(row.querySelector('.dist-name')))).toEqual(['餐飲', '居家', '日用', '交通', '娛樂', '其他']);
      expect(rows.map(row => text(row.querySelector('b')))).toEqual(['9,820', '8,150', '6,930', '3,240', '2,860', '7,460']);
      expect(rows.every(row => row.querySelector('.dist-swatch')!.getAttribute('aria-hidden') === 'true')).toBe(true);
      expect((rows[5].querySelector('.dist-swatch') as HTMLElement).style.background).toBe('var(--app-category-other)');
    });

    it('keeps the three figures and puts the bar after them inside .sum', () => {
      const { el } = renderWith('sheet', CANVAS_SUMMARY);
      expect(text(el.querySelector('.sum-expense'))).toBe('−$38,460');
      expect(text(el.querySelector('.sum-income'))).toBe('+$62,000');
      expect(text(el.querySelector('.sum-net'))).toBe('+$23,540');
      const children = Array.from(el.querySelector('.sum')!.children);
      expect(children.at(-1)!.classList).toContain('dist');
      expect(children.findIndex(c => c.querySelector('.sum-net'))).toBeLessThan(children.length - 1);
    });

    it('applies the canvas sizes: 10 px bar with 2 px gaps, 13 px legend and 8 px swatches', () => {
      const { el } = renderWith('sheet', CANVAS_SUMMARY);
      const bar = getComputedStyle(el.querySelector('.dist-bar')!);
      expect(bar.height).toBe('10px');
      expect(bar.gap).toBe('2px');
      expect(bar.overflow).toBe('hidden');
      expect(getComputedStyle(el.querySelector('.dist-list')!).flexWrap).toBe('wrap');
      expect(getComputedStyle(el.querySelector('.dist-row')!).fontSize).toBe('var(--fs-xs)'); // 13 px; jsdom keeps the expression
      expect(getComputedStyle(el.querySelector('.dist-row b')!).fontSize).toBe('var(--fs-xs)'); // not the 0.95rem figure size
      expect(getComputedStyle(el.querySelector('.sum .dist')!).flexBasis).toBe('100%');
      expect(getComputedStyle(el.querySelector('.sum .dist')!).marginTop).toBe('4px'); // + the 4 px .sum row gap ≈ 8 px
      const swatch = getComputedStyle(el.querySelector('.dist-swatch')!);
      expect([swatch.width, swatch.height, swatch.borderRadius]).toEqual(['8px', '8px', '3px']);
    });

    it('shows the bar without the legend on phone (the aria text is its legend)', () => {
      const { el } = renderWith('phone', CANVAS_SUMMARY);
      expect(el.querySelector('.dist-bar')!.getAttribute('aria-label')).toBe(CANVAS_ARIA);
      expect(segments(el)).toHaveLength(6);
      expect(el.querySelector('.dist-list')).toBeNull();
      expect(getComputedStyle(el.querySelector('.dist-bar')!).height).toBe('8px');
    });

    it('shows the legend in the 清單 at the panes layout', () => {
      localStorage.setItem(VIEW_KEY, 'list');
      const { fixture, el } = render('panes');
      flushSummary('2026-10', CANVAS_SUMMARY);
      flushEntries([]);
      fixture.detectChanges();
      expect(segments(el)).toHaveLength(6);
      expect(el.querySelectorAll('.dist-list .dist-row')).toHaveLength(6);
    });

    it('follows a layout change between phone and sheet', () => {
      const { fixture, el } = renderWith('phone', CANVAS_SUMMARY);
      expect(el.querySelector('.dist-list')).toBeNull();
      TestBed.inject(LayoutModeService).set('sheet');
      fixture.detectChanges();
      expect(el.querySelectorAll('.dist-list .dist-row')).toHaveLength(6);
    });

    it('keeps a user root named 其他 apart from the 其他 tail segment', () => {
      const { el } = renderWith('sheet', {
        expense: '-1000.0000',
        net: '-1000.0000',
        by_category: [
          { category_id: 1, name: '餐飲', color: '#d0864a', expense: '-400.0000' },
          { category_id: 9, name: '其他', color: '#4f8f8a', expense: '-300.0000' },
          { category_id: 2, name: '居家', color: '#4f9a72', expense: '-100.0000' },
          { category_id: 3, name: '日用', color: '#5f86c9', expense: '-80.0000' },
          { category_id: 4, name: '交通', color: '#8a7cc4', expense: '-70.0000' },
          { category_id: 5, name: '娛樂', color: '#a88a5c', expense: '-50.0000' },
        ],
      });
      expect(legend(el)).toEqual(['餐飲 400', '其他 300', '居家 100', '日用 80', '交通 70', '其他 50']);
      expect(segments(el)).toHaveLength(6);
    });

    it('draws real amounts in the bar and adds a legend-only 退款 line without a swatch', () => {
      const { el } = renderWith('sheet', {
        expense: '-700.0000',
        net: '-700.0000',
        by_category: [
          { category_id: 1, name: '餐飲', color: '#d0864a', expense: '-800.0000' },
          { category_id: 2, name: '居家', color: '#4f8f8a', expense: '-200.0000' },
          { category_id: 4, name: '交通', color: '#5f86c9', expense: '300.0000' },
        ],
      });
      expect(segments(el).map(s => Number(s.style.flexGrow))).toEqual([800, 200]);
      expect(legend(el)).toEqual(['餐飲 800', '居家 200', '退款 300']);
      expect(el.querySelector('.dist-bar')!.getAttribute('aria-label')).toBe('支出類別分佈：餐飲 800、居家 200、退款 300');

      const rows = Array.from(el.querySelectorAll('.dist-list .dist-row'));
      expect(rows.map(row => row.classList.contains('dist-row--refund'))).toEqual([false, false, true]);
      expect(rows.map(row => row.querySelectorAll('.dist-swatch').length)).toEqual([1, 1, 0]);
      expect(text(rows[2].querySelector('.dist-name'))).toBe('退款');
      expect(text(rows[2].querySelector('b'))).toBe('300');
    });

    it('renders no bar in a net-refund month (expense ≥ 0)', () => {
      const { el } = renderWith('sheet', {
        expense: '200.0000',
        net: '200.0000',
        by_category: [
          { category_id: 1, name: '餐飲', color: '#d0864a', expense: '-100.0000' },
          { category_id: 4, name: '交通', color: '#5f86c9', expense: '300.0000' },
        ],
      });
      expect(el.querySelector('.dist')).toBeNull();
      expect(el.querySelector('.sum-expense')).not.toBeNull();
    });

    it('paints a root without a colour with the series colour of its rank in the bar and the legend', () => {
      const { el } = renderWith('sheet', {
        expense: '-300.0000',
        net: '-300.0000',
        by_category: [
          { category_id: 1, name: '餐飲', color: '#d0864a', expense: '-200.0000' },
          { category_id: null, name: '未分類', color: null, expense: '-100.0000' },
        ],
      });
      expect(segments(el).map(s => s.style.background)).toEqual(['rgb(208, 134, 74)', 'var(--app-series-2)']);
      expect((el.querySelectorAll('.dist-swatch')[1] as HTMLElement).style.background).toBe('var(--app-series-2)');
    });

    it('renders no bar for a month without spending', () => {
      const { el } = renderWith('sheet', { expense: '0', by_category: [] });
      expect(el.querySelector('.dist')).toBeNull();
      expect(el.querySelector('.sum-expense')).not.toBeNull();
    });

    it('renders no bar when the API sends no by_category (older API)', () => {
      const { el } = renderWith('sheet', { expense: '-500', net: '-500' });
      expect(el.querySelector('.dist')).toBeNull();
      expect(text(el.querySelector('.sum-expense'))).toBe('−$500');
    });

    it('renders no bar while the summary loads or after it fails, and shows it after 重試', () => {
      const { fixture, el } = render('sheet');
      flushEntries([]);
      fixture.detectChanges();
      expect(el.querySelector('.sum')!.getAttribute('aria-busy')).toBe('true');
      expect(el.querySelector('.dist-bar')).toBeNull();

      httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary').flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(el.querySelector('.sum-error')).not.toBeNull();
      expect(el.querySelector('.dist-bar')).toBeNull();

      (el.querySelector('.sum-retry') as HTMLButtonElement).click();
      fixture.detectChanges();
      flushSummary('2026-10', CANVAS_SUMMARY);
      fixture.detectChanges();
      expect(segments(el)).toHaveLength(6);
    });

    it('drops the previous month bar while the next month loads', () => {
      const { fixture, el } = renderWith('sheet', CANVAS_SUMMARY);
      expect(segments(el)).toHaveLength(6);
      fixture.componentInstance.moveMonth(1);
      fixture.detectChanges();
      expect(el.querySelector('.dist-bar')).toBeNull();
      flushSummary('2026-11');
      flushEntries([]);
      fixture.detectChanges();
      expect(el.querySelector('.dist-bar')).toBeNull();
    });

    it('keeps the full-month bar under 全月 · 未套篩選 while a filter is active', () => {
      const { fixture, el } = renderWith('sheet', CANVAS_SUMMARY);
      fixture.componentInstance.setKind('income');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      httpMock!.expectNone(r => r.url === '/api/accounting/entries/summary');

      const sum = el.querySelector('.sum')!;
      expect(sum.firstElementChild!.classList).toContain('sum-scope');
      expect(text(sum.firstElementChild)).toBe('全月 · 未套篩選');
      expect(el.querySelector('.dist-bar')!.getAttribute('aria-label')).toBe(CANVAS_ARIA);
      expect(segments(el)).toHaveLength(6);
    });
  });

  describe('overview publishing', () => {
    afterEach(() => {
      TestBed.inject(LayoutModeService).set(null);
    });

    it('publishes month, summary and due items to AccountingOverviewService', () => {
      const queue = [makeInstance({ id: 1, due_date: '2026-10-05' })];
      const { fixture } = render('sheet', makePreference(), [], ACCOUNTS, queue);
      flushSummary('2026-10', { expense: '-100.0000' });
      flushEntries([]);
      fixture.detectChanges();
      const overview = TestBed.inject(AccountingOverviewService);
      expect(overview.month()).toBe(fixture.componentInstance.month());
      expect(overview.summary()).toBe(fixture.componentInstance.summary());
      expect(overview.summary()?.expense).toBe('-100.0000');
      expect(overview.dueItems()[0].kind).toBe('schedule');
    });

    it('clears the overview on destroy', () => {
      const queue = [makeInstance({ id: 1, due_date: '2026-10-05' })];
      const { fixture } = render('sheet', makePreference(), [], ACCOUNTS, queue);
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      const overview = TestBed.inject(AccountingOverviewService);
      expect(overview.summary()).not.toBeNull();
      fixture.componentInstance.moveMonth(1);
      fixture.detectChanges();
      expect(overview.month()).not.toBe(currentMonth());
      flushSummary('2026-11');
      flushEntries([]);
      fixture.destroy();
      expect(overview.summary()).toBeNull();
      expect(overview.dueItems()).toEqual([]);
      expect(overview.month()).toBe(currentMonth());
    });

    it('publishes summaryState loading -> ready, loading again on a month switch, and error on a failed read', () => {
      const { fixture } = render('sheet');
      const overview = TestBed.inject(AccountingOverviewService);
      expect(overview.summaryState()).toBe('loading');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      expect(overview.summaryState()).toBe('ready');
      fixture.componentInstance.moveMonth(1);
      fixture.detectChanges();
      expect(overview.summaryState()).toBe('loading');
      httpMock!.expectOne(r => r.url === '/api/accounting/entries/summary').flush('boom', { status: 500, statusText: 'Server Error' });
      flushEntries([]);
      fixture.detectChanges();
      expect(overview.summaryState()).toBe('error');
    });

    it('publishes dueState ready once the queue has answered, and resets on destroy', () => {
      const { fixture } = render('sheet');
      const overview = TestBed.inject(AccountingOverviewService);
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      expect(overview.dueState()).toBe('ready');
      fixture.destroy();
      expect(overview.dueState()).toBe('loading');
      expect(overview.summaryState()).toBe('loading');
    });

    it('resets the published summary while a new month loads', () => {
      const { fixture } = render('sheet');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      const overview = TestBed.inject(AccountingOverviewService);
      fixture.componentInstance.moveMonth(1);
      fixture.detectChanges();
      expect(overview.summary()).toBeNull();
      flushSummary('2026-11');
      flushEntries([]);
    });
  });

  // #304: an engine reward batch folds into one row that expands in place.
  const batchReward = (id: number, amount: string) => makeEntry({
    id, kind: 'reward', amount, name: `回饋 ${id}`, reward_batch: {
      rule_id: 301, rule_name: '測試規則', window_start: '2026-09-07', window_end: '2026-10-06', entry_date: '2026-10-02',
      count: 2, total: '5.0000', currency: 'TWD' } });

  it('expands a batch in place and opens a member\'s detail', () => {
    localStorage.setItem(VIEW_KEY, 'list');
    const { fixture, el } = render();
    flushSummary('2026-10');
    flushEntries([batchReward(1, '2.0000'), batchReward(2, '3.0000')]);
    fixture.detectChanges();
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);

    const head = el.querySelector<HTMLButtonElement>('.entry-row[data-batch]')!;
    expect(head.getAttribute('aria-expanded')).toBe('false');
    expect(el.querySelectorAll('.entry-row.batch-member').length).toBe(0);
    head.click();
    fixture.detectChanges();
    expect(head.getAttribute('aria-expanded')).toBe('true');
    const members = Array.from(el.querySelectorAll<HTMLButtonElement>('.entry-row.batch-member'));
    expect(members.map(member => text(member.querySelector('.name')))).toEqual(['回饋 1', '回饋 2']);
    expect(navigate).not.toHaveBeenCalled();
    members[1].click();
    expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 2], {});
    head.click();
    fixture.detectChanges();
    expect(el.querySelectorAll('.entry-row.batch-member').length).toBe(0);
  });
  describe('calendar pane publishing', () => {
    const CARD = makeAccount({ id: 9, name: '玉山 UNI', is_credit: true, closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });

    const pane = () => TestBed.inject(CalendarPaneService);

    function renderPanes(accounts = ACCOUNTS) {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const rendered = render('panes', makePreference(), [], accounts);
      flushSummary('2026-10');
      flushDaily('2026-10', { days: [{ date: '2026-10-02', expense: '-734.0000', income: '0.0000', count: 2 }] });
      rendered.fixture.detectChanges();
      return rendered;
    }

    function pickDay(fixture: { detectChanges(): void }, el: HTMLElement, date: string, items: LedgerEntry[] = []): void {
      el.querySelector<HTMLButtonElement>(`button.cell[data-date="${date}"]`)!.click();
      fixture.detectChanges();
      flushEntries(items);
      fixture.detectChanges();
    }

    it("publishes the month's invoices and sets CalendarDataService.wide from the layout mode", () => {
      const { fixture } = renderPanes();
      expect(fakeCalendarData.wide()).toBe(true);
      expect(pane().invoices()).toEqual([]);
      fakeCalendarData.data.set({
        ...EMPTY_CALENDAR_DATA,
        invoices: [{ id: 1, issue_date: '2026-10-03' }, { id: 2, issue_date: '2026-10-22' }] as never,
        invoiceState: 'ready',
      });
      fixture.detectChanges();
      expect(pane().invoices().length).toBe(2);
    });

    it('hides the filter row, chips and 清除篩選 row in 日曆 with filters active; 清單 still shows them', () => {
      const { fixture, el } = renderPanes();
      el.querySelector<HTMLButtonElement>('.filter-toggle')!.click();
      fixture.detectChanges();
      httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');
      const select = el.querySelector<HTMLSelectElement>('.filter-account')!;
      select.value = '7';
      select.dispatchEvent(new Event('change'));
      fixture.detectChanges();
      httpMock!.match(() => true).forEach(r => !r.cancelled && r.flush(r.request.url.includes('daily') ? { days: [] } : []));
      fixture.detectChanges();
      expect(pane().chips().length).toBe(1);
      expect(el.querySelector('.filter-bar-row')!.hasAttribute('hidden')).toBe(true);
      expect(el.querySelector('.filter-chips')).toBeNull();
      expect(el.querySelector('.match-row')).toBeNull();
      viewButton(el, '清單').click();
      fixture.detectChanges();
      flushEntries([]);
      httpMock!.match(() => true);
      fixture.detectChanges();
      expect(el.querySelector('.filter-bar-row')!.hasAttribute('hidden')).toBe(false);
      expect(el.querySelector('.match-row')).not.toBeNull();
    });

    describe('account filter in 日曆', () => {
      const openPanelNow = (fixture: { detectChanges(): void }, el: HTMLElement) => {
        el.querySelector<HTMLButtonElement>('.filter-toggle')!.click();
        fixture.detectChanges();
        httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');
      };
      const chooseAccount = (fixture: { detectChanges(): void }, el: HTMLElement, id: string) => {
        const select = el.querySelector<HTMLSelectElement>('.filter-account')!;
        select.value = id;
        select.dispatchEvent(new Event('change'));
        fixture.detectChanges();
        httpMock!.match(() => true).forEach(r => !r.cancelled && r.flush(r.request.url.includes('daily') ? { days: [] } : []));
        fixture.detectChanges();
      };
      const chipTexts = (el: HTMLElement) => Array.from(el.querySelectorAll('.filter-chip')).map(c => text(c).replace(/\s*[×✕x]$/, '').trim());

      it('puts the account select first in the opened panel, not in the primary slot', () => {
        const { fixture, el } = renderPanes();
        expect(el.querySelector('.slot-primary .filter-account')).toBeNull();
        expect(el.querySelector('.filter-account')).toBeNull();
        openPanelNow(fixture, el);
        const first = el.querySelector('.filter-panel .slot-secondary .hub-filter-field');
        expect(first?.querySelector('.filter-account')).not.toBeNull();
        expect(text(first!.querySelector('.field-label'))).toBe('帳戶');
      });

      it('adds the 帳戶 chip and 篩選 1 when an account is chosen; 重設 clears it; the pane gets the chip', () => {
        const { fixture, el } = renderPanes();
        openPanelNow(fixture, el);
        chooseAccount(fixture, el, '7');
        expect(chipTexts(el)).toEqual([]);
        expect(text(el.querySelector('.filter-toggle'))).toBe('篩選 1');
        expect(pane().chips().map(c => c.label)).toEqual(['帳戶：富邦 J卡']);
        el.querySelector<HTMLButtonElement>('.panel-reset')!.click();
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(pane().chips()).toEqual([]);
      });

      it('pane commands.removeFilter("account") clears the account', () => {
        const { fixture, el } = renderPanes();
        openPanelNow(fixture, el);
        chooseAccount(fixture, el, '7');
        pane().commands()!.removeFilter('account');
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(pane().chips()).toEqual([]);
      });

      it('commands.toggleFilters opens the panel anchored to the given button, reading the filter bar at call time', () => {
        const { fixture, el } = renderPanes();
        const anchor = document.createElement('button');
        document.body.appendChild(anchor);
        pane().commands()!.toggleFilters(anchor);
        fixture.detectChanges();
        httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');
        expect(el.querySelector('.filter-panel.popover')).not.toBeNull();
        anchor.remove();
      });

      it("publishes the open filter panel's id (null while closed) for the right pane's 篩選 button", () => {
        const { fixture, el } = renderPanes();
        expect(pane().filterPanel()).toBeNull();
        const anchor = document.createElement('button');
        document.body.appendChild(anchor);
        pane().commands()!.toggleFilters(anchor);
        fixture.detectChanges();
        httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');
        const panel = el.querySelector('.filter-panel.popover')!;
        expect(panel.id).not.toBe('');
        expect(pane().filterPanel()).toBe(panel.id);
        pane().commands()!.toggleFilters(anchor);
        fixture.detectChanges();
        expect(pane().filterPanel()).toBeNull();
        anchor.remove();
      });

      it('a view change (日曆 → 清單) closes an anchored panel without focusing its anchor', () => {
        const { fixture, el } = renderPanes();
        const anchor = document.createElement('button');
        document.body.appendChild(anchor);
        const focus = vi.spyOn(anchor, 'focus');
        pane().commands()!.toggleFilters(anchor);
        fixture.detectChanges();
        httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');
        expect(el.querySelector('.filter-panel')).not.toBeNull();
        viewButton(el, '清單').click();
        fixture.detectChanges();
        httpMock!.match(() => true);
        fixture.detectChanges();
        expect(el.querySelector('.filter-panel')).toBeNull();
        expect(focus).not.toHaveBeenCalled();
        expect(pane().filterPanel()).toBeNull();
        anchor.remove();
      });

      it('keeps the account in 清單 inline without a chip, and keeps the filter across 日曆 to 清單 to 日曆', () => {
        const { fixture, el } = renderPanes();
        openPanelNow(fixture, el);
        chooseAccount(fixture, el, '7');
        viewButton(el, '清單').click();
        fixture.detectChanges();
        flushEntries([]);
        httpMock!.match(() => true);
        fixture.detectChanges();
        expect(el.querySelector('.slot-primary .filter-account')).not.toBeNull();
        expect((el.querySelector('.filter-account') as HTMLSelectElement).value).toBe('7');
        expect(el.querySelector('.filter-chip')).toBeNull();
        viewButton(el, '日曆').click();
        fixture.detectChanges();
        httpMock!.match(() => true);
        expect(pane().chips().map(c => c.label)).toEqual(['帳戶：富邦 J卡']);
        if (!el.querySelector('.filter-panel')) openPanelNow(fixture, el);
        expect(el.querySelector<HTMLSelectElement>('.filter-panel .filter-account')!.value).toBe('7');
      });
    });

    it('publishes the 日曆 view and the month to the pane services', () => {
      const { fixture, el } = renderPanes();
      expect(TestBed.inject(AccountingOverviewService).calendar()).toBe(true);
      expect(pane().month()).toBe('2026-10');
      expect(pane().today()).toBe('2026-10-02');
      viewButton(el, '清單').click();
      fixture.detectChanges();
      flushEntries([]);
      expect(TestBed.inject(AccountingOverviewService).calendar()).toBe(false);
    });

    it('publishes the selected day, its rows with time, net and bill lines', () => {
      const { fixture, el } = renderPanes();
      el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-21"]')!.click();
      fixture.detectChanges();
      expect(pane().selectedDay()).toBe('2026-10-21');
      expect(pane().dayState()).toBe('loading');
      flushEntries([makeEntry({ id: 5, entry_date: '2026-10-21', entry_time: '12:30:00', amount: '-120.0000' })]);
      fixture.detectChanges();
      expect(pane().dayRows().length).toBe(1);
      expect(pane().dayRows()[0].time).toBe('12:30');
      expect(pane().dayNet()!.text).toBe('−$120');
      expect(pane().dayState()).toBe('ready');
      expect(pane().billLines()).toEqual([]);

      el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-22"]')!.click();
      fixture.detectChanges();
      httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(pane().dayState()).toBe('error');
    });

    it('gives a row without a time a null time', () => {
      const { fixture, el } = renderPanes();
      pickDay(fixture, el, '2026-10-21', [makeEntry({ id: 5, entry_date: '2026-10-21', entry_time: null })]);
      expect(pane().dayRows()[0].time).toBeNull();
    });

    it('publishes the month dues', () => {
      const { fixture } = renderPanes([...ACCOUNTS, CARD]);
      // Closing day 15 + 20 days: the 08/16 - 09/15 statement is due 10/05.
      const summary = httpMock!.expectOne(r => r.url === '/api/accounting/accounts/9/summary' && r.params.get('date_to') === '2026-09-15');
      const payments = httpMock!.expectOne(r => r.url === '/api/accounting/accounts/9/entries' && r.params.get('date_from') === '2026-09-15');
      summary.flush({ account_id: 9, currency: 'TWD', date_from: '', date_to: '', spend: '-12345.0000', income: '0', rewards: '0', net: '-12345.0000', end_balance: '-12345.0000', count: 4 });
      payments.flush({ items: [], total: 0, limit: 100, offset: 0 });
      fixture.detectChanges();
      expect(pane().monthDues()).toEqual([{ key: expect.any(String), accountId: 9, name: '玉山 UNI', date: '2026-10-05', amountText: '$12,345（估算）' }]);
    });

    it('publishes no month due for a fully paid statement', () => {
      const { fixture } = renderPanes([...ACCOUNTS, CARD]);
      const summary = httpMock!.expectOne(r => r.url === '/api/accounting/accounts/9/summary' && r.params.get('date_to') === '2026-09-15');
      const payments = httpMock!.expectOne(r => r.url === '/api/accounting/accounts/9/entries' && r.params.get('date_from') === '2026-09-15');
      summary.flush({ account_id: 9, currency: 'TWD', date_from: '', date_to: '', spend: '-500.0000', income: '0', rewards: '0', net: '-500.0000', end_balance: '-500.0000', count: 1 });
      payments.flush({ items: [makeEntry({ id: 40, kind: 'transfer_in', account_id: 9, amount: '500.0000' })], total: 1, limit: 100, offset: 0 });
      fixture.detectChanges();
      expect(pane().monthDues()).toEqual([]);
    });

    describe('near the end of the month', () => {
      // Closing day 15, due 20 days later: the 10/15 statement is due 11/04 — inside today + 6 when today is 10/29.
      beforeEach(() => vi.setSystemTime(new Date(2026, 9, 29, 12, 0, 0)));

      function answerCycle(end: string, start: string, paidTo: string, spend: string): void {
        httpMock!.expectOne(r => r.url === '/api/accounting/accounts/9/summary' && r.params.get('date_to') === end)
          .flush({ account_id: 9, currency: 'TWD', date_from: start, date_to: end, spend, income: '0', rewards: '0', net: spend, end_balance: spend, count: 2 });
        httpMock!.expectOne(r => r.url === '/api/accounting/accounts/9/entries' && r.params.get('date_from') === end && r.params.get('date_to') === paidTo)
          .flush({ items: [], total: 0, limit: 100, offset: 0 });
      }

      it('adds near-term dues from next month in the current month only', () => {
        localStorage.setItem(VIEW_KEY, 'calendar');
        const { fixture } = render('panes', makePreference(), [], [...ACCOUNTS, CARD]);
        flushSummary('2026-10');
        flushDaily('2026-10');
        answerCycle('2026-10-15', '2026-09-16', '2026-10-29', '-800.0000');
        fixture.detectChanges();
        expect(pane().monthDues().map(due => due.date)).toContain('2026-11-04');

        fixture.componentInstance.moveMonth(-1);
        fixture.detectChanges();
        flushSummary('2026-09');
        flushDaily('2026-09');
        for (const request of httpMock!.match(r => r.url.startsWith('/api/accounting/accounts/9/'))) {
          request.flush(request.request.url.endsWith('/summary')
            ? { account_id: 9, currency: 'TWD', date_from: '', date_to: '', spend: '0', income: '0', rewards: '0', net: '0', end_balance: '0', count: 0 }
            : { items: [], total: 0, limit: 100, offset: 0 });
        }
        fixture.detectChanges();
        expect(pane().monthDues().map(due => due.date)).not.toContain('2026-11-04');
      });

      it('never adds a due outside today + 6', () => {
        const card = makeAccount({ id: 9, name: '玉山 UNI', is_credit: true, closing_day: 21, due_rule: 'days_after_closing', due_value: 20 });
        localStorage.setItem(VIEW_KEY, 'calendar');
        const { fixture } = render('panes', makePreference(), [], [...ACCOUNTS, card]);
        flushSummary('2026-10');
        flushDaily('2026-10');
        // closing 10/21 + 20 days = 11/10, beyond 11/04: no statement is read for the near-term window.
        for (const request of httpMock!.match(r => r.url.startsWith('/api/accounting/accounts/9/'))) {
          request.flush(request.request.url.endsWith('/summary')
            ? { account_id: 9, currency: 'TWD', date_from: '', date_to: '', spend: '-900.0000', income: '0', rewards: '0', net: '-900.0000', end_balance: '-900.0000', count: 1 }
            : { items: [], total: 0, limit: 100, offset: 0 });
        }
        fixture.detectChanges();
        expect(pane().monthDues().map(due => due.date)).not.toContain('2026-11-10');
      });
    });

    it('publishes a 今天 card for the current month only', () => {
      todayItems = [makeEntry({ id: 1, name: '早餐' }), makeEntry({ id: 2, name: '捷運' })];
      const { fixture } = renderPanes();
      expect(pane().todayCard()).toEqual({ date: '2026-10-02', count: 2, names: '早餐、捷運', netText: '−$734', net: -734 });

      fixture.componentInstance.moveMonth(-1);
      fixture.detectChanges();
      flushSummary('2026-09');
      flushDaily('2026-09');
      expect(pane().todayCard()).toBeNull();
      expect(flushTodayRead()).toBe(0);
    });

    it('publishes the main currency and whether a search or list filter is active', () => {
      localStorage.setItem(VIEW_KEY, 'calendar');
      const { fixture } = render('panes', makePreference({ main_currency: 'USD' }));
      flushSummary('2026-10');
      flushDaily('2026-10');
      fixture.detectChanges();
      expect(pane().mainCurrency()).toBe('USD');
      expect(pane().filtered()).toBe(false);
      fixture.componentInstance.setKind('expense');
      fixture.detectChanges();
      expect(pane().filtered()).toBe(true);
      fixture.componentInstance.clearFilters();
      fixture.detectChanges();
      expect(pane().filtered()).toBe(false);
    });

    it('registers retryDay, which reads the selected day again after a failure', () => {
      const { fixture, el } = renderPanes();
      el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-21"]')!.click();
      fixture.detectChanges();
      httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
      fixture.detectChanges();
      expect(pane().dayState()).toBe('error');
      pane().commands()!.retryDay();
      const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
      expect(req.request.params.get('date_from')).toBe('2026-10-21');
      req.flush({ items: [makeEntry({ id: 5, entry_date: '2026-10-21' })], total: 1, limit: 500, offset: 0 });
      fixture.detectChanges();
      expect(pane().dayState()).toBe('ready');
      expect(pane().dayRows().length).toBe(1);
    });

    it('registers setQuery, which sets the filter-bar query like the debounce does', () => {
      const { fixture } = renderPanes();
      pane().commands()!.setQuery('  咖啡 ');
      expect(fixture.componentInstance.query()).toBe('咖啡');
      fixture.detectChanges();
      flushEntries([]); // 日曆 + a search reads the month's matches
      expect(pane().search()).toBe('咖啡');
    });

    describe('本月摘要 search', () => {
      const search = (el: HTMLElement) => el.querySelector<HTMLInputElement>('input.filter-q')!;

      it('a 本月摘要 search loads the month list with q and publishes the result days', () => {
        const { fixture } = renderPanes();
        pane().commands()!.setQuery('全聯');
        fixture.detectChanges();
        expect(pane().search()).toBe('全聯');
        expect(pane().searchState()).toBe('loading');
        const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
        expect(req.request.params.get('q')).toBe('全聯');
        expect(req.request.params.get('date_from')).toBe('2026-10-01');
        expect(req.request.params.get('date_to')).toBe('2026-10-31');
        req.flush({
          items: [makeEntry({ id: 1, name: '全聯', entry_date: '2026-10-05' }), makeEntry({ id: 2, name: '全聯福利中心', entry_date: '2026-10-05' })],
          total: 2, limit: 50, offset: 0,
        });
        fixture.detectChanges();
        expect(pane().searchDays().length).toBe(1);
        expect(pane().searchDays()[0].rows.length).toBe(2);
        expect(pane().searchState()).toBe('ready');
      });

      it('publishes whether the month has more matches; loadMore reads the next page and the result days grow', () => {
        const { fixture } = renderPanes();
        pane().commands()!.setQuery('全聯');
        fixture.detectChanges();
        const first = Array.from({ length: 50 }, (_, i) => makeEntry({ id: i + 1, name: '全聯', entry_date: '2026-10-05' }));
        flushEntries(first, 60);
        fixture.detectChanges();
        expect(pane().searchHasMore()).toBe(true);
        expect(pane().searchDays().flatMap(day => day.rows).length).toBe(50);

        pane().commands()!.loadMore();
        const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
        expect(req.request.params.get('offset')).toBe('50');
        expect(req.request.params.get('q')).toBe('全聯');
        expect(pane().searchState()).toBe('ready');
        const rest = Array.from({ length: 10 }, (_, i) => makeEntry({ id: 51 + i, name: '全聯', entry_date: '2026-10-04' }));
        req.flush({ items: rest, total: 60, limit: 50, offset: 50 });
        fixture.detectChanges();
        expect(pane().searchHasMore()).toBe(false);
        expect(pane().searchDays().map(day => [day.date, day.rows.length])).toEqual([['2026-10-05', 50], ['2026-10-04', 10]]);
      });

      it('registers retrySearch, which reads the month matches again after a failure', () => {
        const { fixture } = renderPanes();
        pane().commands()!.setQuery('全聯');
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
        fixture.detectChanges();
        expect(pane().searchState()).toBe('error');
        expect(pane().searchHasMore()).toBe(false);
        pane().commands()!.retrySearch();
        fixture.detectChanges();
        expect(pane().searchState()).toBe('loading');
        const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
        expect([req.request.params.get('q'), req.request.params.get('offset')]).toEqual(['全聯', '0']);
        req.flush({ items: [makeEntry({ id: 1, name: '全聯', entry_date: '2026-10-05' })], total: 1, limit: 50, offset: 0 });
        fixture.detectChanges();
        expect(pane().searchState()).toBe('ready');
      });

      it('clearing the search drops the result list and empties both boxes', () => {
        const { fixture, el } = renderPanes();
        pane().commands()!.setQuery('全聯');
        fixture.detectChanges();
        flushEntries([makeEntry({ id: 1, name: '全聯', entry_date: '2026-10-05' })]);
        fixture.detectChanges();
        expect(search(el).value).toBe('全聯');
        pane().commands()!.setQuery('');
        fixture.detectChanges();
        expect(pane().searchDays()).toEqual([]);
        expect(pane().searchState()).toBe('ready');
        expect(pane().search()).toBe('');
        expect(search(el).value).toBe('');
        expectNoEntryPage();
      });

      it('typing in the 本月摘要 box updates the filter-bar input (and not while the filter bar is focused)', () => {
        const { fixture, el } = renderPanes();
        document.body.appendChild(el);
        try {
          pane().commands()!.setQuery('全聯');
          fixture.detectChanges();
          flushEntries([]);
          expect(search(el).value).toBe('全聯');
          search(el).focus();
          expect(document.activeElement).toBe(search(el));
          pane().commands()!.setQuery('x');
          fixture.detectChanges();
          flushEntries([]);
          expect(fixture.componentInstance.query()).toBe('x');
          expect(search(el).value).toBe('全聯');
        } finally {
          el.remove();
        }
      });

      it("a selected day's rows use the 本月摘要 search as q (Review Focus 2)", () => {
        const { fixture, el } = renderPanes();
        pane().commands()!.setQuery('全聯');
        fixture.detectChanges();
        flushEntries([makeEntry({ id: 1, name: '全聯', entry_date: '2026-10-21' })]);
        fixture.detectChanges();
        el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-21"]')!.click();
        fixture.detectChanges();
        const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
        expect(req.request.params.get('q')).toBe('全聯');
        expect(req.request.params.get('date_from')).toBe('2026-10-21');
        req.flush({ items: [], total: 0, limit: 500, offset: 0 });
      });
    });

    it('publishes the day rows with reward batches unfolded (one row per entry)', () => {
      const { fixture, el } = renderPanes();
      pickDay(fixture, el, '2026-10-21', [batchReward(1, '2.0000'), batchReward(2, '3.0000')]);
      expect(pane().dayRows().map(row => [row.entryId, row.batch ?? null])).toEqual([[1, null], [2, null]]);
    });

    describe('openInvoice', () => {
      const target = (kind: 'entry' | 'group', id: number): EinvoiceTarget => ({
        kind, id, account_name: '測試卡', date: '2026-10-21', amount: '-120.0000', currency: 'TWD', category: null, name: null,
      });
      const invoice = (candidates: EinvoiceTarget[]): InboxEinvoice => ({
        id: 3, number: 'AB00000001', issue_date: '2026-10-21', seller_name: '測試商店', seller_tax_id: '00000000',
        total_amount: '120', status_raw: '', state: 'ambiguous', items: [], candidates, offer_mute: false,
      });
      const split = { id: 40, kind: 'split' as const, name: null, merchant: null, description: null, count: 2, total: '-300.0000', currency: 'TWD' };

      /** Opens the invoice, waits for the day write, then answers the day read with `items`. */
      async function openWith(candidates: EinvoiceTarget[], items: LedgerEntry[]) {
        const { fixture } = renderPanes();
        const navigate = vi.spyOn(TestBed.inject(Router), 'navigate');
        pane().commands()!.openInvoice(invoice(candidates));
        await fixture.whenStable();
        expect(pane().selectedDay()).toBe('2026-10-21');
        expect(navigate).toHaveBeenCalledTimes(1);
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        flushEntries(items);
        fixture.detectChanges();
        return navigate;
      }

      it('openInvoice selects the invoice day and opens its single entry candidate', async () => {
        const navigate = await openWith([target('entry', 5)], [makeEntry({ id: 5, entry_date: '2026-10-21' })]);
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 5], { queryParams: { month: '2026-10', day: '2026-10-21' } });
      });

      it('openInvoice opens the group of a split candidate through a member row', async () => {
        const navigate = await openWith([target('group', 40)], [
          makeEntry({ id: 8, entry_date: '2026-10-21' }),
          makeEntry({ id: 41, entry_date: '2026-10-21', group: split }),
          makeEntry({ id: 42, entry_date: '2026-10-21', group: split }),
        ]);
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 41, 'group'], { queryParams: { month: '2026-10', day: '2026-10-21' } });
      });

      it('openInvoice only selects the day when the group has no member row on that day (Review Focus 3)', async () => {
        const navigate = await openWith([target('group', 40)], [makeEntry({ id: 8, entry_date: '2026-10-21' })]);
        expect(navigate).not.toHaveBeenCalled();
        expect(pane().selectedDay()).toBe('2026-10-21');
      });

      it('openInvoice retries a failed read of the already selected day and opens the candidate once it answers', async () => {
        const { fixture, el } = renderPanes();
        el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-21"]')!.click();
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
        fixture.detectChanges();
        await fixture.whenStable();
        expect(pane().dayState()).toBe('error');
        const navigate = vi.spyOn(TestBed.inject(Router), 'navigate');
        pane().commands()!.openInvoice(invoice([target('entry', 5)]));
        await fixture.whenStable();
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        const retry = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
        expect(retry.request.params.get('date_from')).toBe('2026-10-21');
        expect(navigate).not.toHaveBeenCalled();
        retry.flush({ items: [makeEntry({ id: 5, entry_date: '2026-10-21' })], total: 1, limit: 500, offset: 0 });
        fixture.detectChanges();
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 5], { queryParams: { month: '2026-10', day: '2026-10-21' } });
      });

      it("an old day's read resolving after openInvoice wrote the invoice day does not cancel the pending invoice (M12)", async () => {
        const { fixture, el } = renderPanes();
        el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-19"]')!.click();
        fixture.detectChanges();
        await fixture.whenStable();
        // 10/19's read is still in flight when the invoice line of 10/21 is picked.
        const stale = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-19');
        const navigate = vi.spyOn(TestBed.inject(Router), 'navigate');
        pane().commands()!.openInvoice(invoice([target('entry', 5)]));
        expect(fixture.componentInstance.selectedDay()).toBe('2026-10-21');
        stale.flush({ items: [makeEntry({ id: 8, entry_date: '2026-10-19' })], total: 1, limit: 500, offset: 0 });
        await fixture.whenStable();
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-21')
          .flush({ items: [makeEntry({ id: 5, entry_date: '2026-10-21' })], total: 1, limit: 500, offset: 0 });
        fixture.detectChanges();
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 5], { queryParams: { month: '2026-10', day: '2026-10-21' } });
      });

      it("an old day's read failing after openInvoice wrote the invoice day keeps the pending invoice and shows no error for the invoice day", async () => {
        const { fixture, el } = renderPanes();
        el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-19"]')!.click();
        fixture.detectChanges();
        await fixture.whenStable();
        const stale = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-19');
        const navigate = vi.spyOn(TestBed.inject(Router), 'navigate');
        pane().commands()!.openInvoice(invoice([target('entry', 5)]));
        expect(fixture.componentInstance.selectedDay()).toBe('2026-10-21');
        // 10/19's read fails before the effects start 10/21's: that failure is not 10/21's.
        stale.flush('boom', { status: 500, statusText: 'Server Error' });
        expect(fixture.componentInstance.dayError()).toBe(false);
        await fixture.whenStable();
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-21')
          .flush({ items: [makeEntry({ id: 5, entry_date: '2026-10-21' })], total: 1, limit: 500, offset: 0 });
        fixture.detectChanges();
        expect(fixture.componentInstance.dayError()).toBe(false);
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 5], { queryParams: { month: '2026-10', day: '2026-10-21' } });
      });

      it('openInvoice only selects the day with two candidates', async () => {
        const navigate = await openWith([target('entry', 5), target('entry', 6)], [
          makeEntry({ id: 5, entry_date: '2026-10-21' }),
          makeEntry({ id: 6, entry_date: '2026-10-21' }),
        ]);
        expect(navigate).not.toHaveBeenCalled();
      });
    });

    describe('stepEntry', () => {
      // The daily summary counts spend / income only: 10/20 (a card payment, a transfer) is 0 there but has rows.
      const DAYS = [
        { date: '2026-10-21', expense: '-300.0000', income: '0.0000', count: 3 },
        { date: '2026-10-20', expense: '0.0000', income: '0.0000', count: 0 },
        { date: '2026-10-19', expense: '-200.0000', income: '0.0000', count: 2 },
      ];
      const entry = (id: number, date: string, extra: Partial<LedgerEntry> = {}) => makeEntry({ id, entry_date: date, ...extra });
      const page = (items: LedgerEntry[], limit = 500) => ({ items, total: items.length, limit, offset: 0 });
      /** The drawer's neighbour-day read: the rest of the month on one side of the day, newest first. */
      const isProbe = (r: { url: string; params: { get(name: string): string | null } }) =>
        r.url === '/api/accounting/entries' && r.params.get('date_from') !== r.params.get('date_to');

      /** Calendar at panes width with `date` selected (rows 5, 4, 3 unless `rows`) and entry `selected` open in the drawer. */
      async function stepSetup(selected: number, date = '2026-10-21', preference = makePreference(), rows?: LedgerEntry[]) {
        localStorage.setItem(VIEW_KEY, 'calendar');
        const layout = { selectedEntryId: signal<number | null>(selected) };
        const rendered = render('panes', preference, [{ provide: AccountingLayoutComponent, useValue: layout }], ACCOUNTS);
        flushSummary('2026-10');
        flushDaily('2026-10', { days: DAYS });
        rendered.fixture.detectChanges();
        rendered.el.querySelector<HTMLButtonElement>(`button.cell[data-date="${date}"]`)!.click();
        rendered.fixture.detectChanges();
        await rendered.fixture.whenStable();
        flushEntries(rows ?? [entry(5, date), entry(4, date), entry(3, date)]);
        rendered.fixture.detectChanges();
        // Calls through, so the day write lands in the URL; callers mock the entry navigation once the day write is done.
        const navigate = vi.spyOn(TestBed.inject(Router), 'navigate');
        return { ...rendered, navigate };
      }
      /** A step opens in place of the drawer's page (history unchanged), with the state `stepState` derives from it. */
      const withDay = (day: string, state: object = {}) => ({ queryParams: { month: '2026-10', day }, state, replaceUrl: true });
      /** The drawer's page state as history holds it (a child of a group view opened from the list). */
      const CHILD = { groupDepth: 2, viaGroup: true };

      it('stepEntry(1) opens the next row of the day', async () => {
        const { navigate } = await stepSetup(5);
        navigate.mockResolvedValue(true);
        pane().commands()!.stepEntry(1);
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 4], withDay('2026-10-21'));
      });

      it('stepEntry(1) onto a split row opens its group view in place, one entry above the list', async () => {
        const split = { id: 9, kind: 'split' as const, name: null, merchant: null, description: null, count: 2, total: '-400.0000', currency: 'TWD' };
        const day = '2026-10-21';
        const { navigate } = await stepSetup(5, day, makePreference(), [
          entry(5, day), entry(4, day, { group: split }), entry(6, day, { group: split }), entry(3, day),
        ]);
        navigate.mockResolvedValue(true);
        pane().commands()!.stepEntry(1);
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 4, 'group'], withDay(day, { groupDepth: 1 }));
      });

      it('a step from a child of a group view keeps its depth, so ✕ on the stepped page still goes back to the list', async () => {
        const { navigate } = await stepSetup(5);
        vi.spyOn(TestBed.inject(Location), 'getState').mockReturnValue({ navigationId: 4, ...CHILD });
        navigate.mockResolvedValue(true);
        pane().commands()!.stepEntry(1);
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 4], withDay('2026-10-21', CHILD));
      });

      it("a step across days keeps the depth read before the day write (that write drops the history entry's state)", async () => {
        const { fixture, navigate } = await stepSetup(3);
        const getState = vi.spyOn(TestBed.inject(Location), 'getState').mockReturnValue({ navigationId: 4, ...CHILD });
        pane().commands()!.stepEntry(1);
        httpMock!.expectOne(isProbe).flush(page([entry(2, '2026-10-19')], 1));
        await fixture.whenStable();
        getState.mockReturnValue({ navigationId: 5 });
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush(page([entry(2, '2026-10-19'), entry(1, '2026-10-19')]));
        fixture.detectChanges();
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 2], withDay('2026-10-19', CHILD));
      });

      it('stepEntry(-1) opens the previous row of the day', async () => {
        const { navigate } = await stepSetup(3);
        navigate.mockResolvedValue(true);
        pane().commands()!.stepEntry(-1);
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 4], withDay('2026-10-21'));
      });

      it("stepEntry(1) at the day's last row reads the nearest earlier entry, moves to its day and opens that day's newest row", async () => {
        const { fixture, navigate } = await stepSetup(3);
        pane().commands()!.stepEntry(1);
        const probe = httpMock!.expectOne(isProbe);
        expect(probe.request.params.get('date_from')).toBe('2026-10-01');
        expect(probe.request.params.get('date_to')).toBe('2026-10-20');
        expect(probe.request.params.get('limit')).toBe('1');
        expect(navigate).not.toHaveBeenCalled();
        probe.flush(page([entry(2, '2026-10-19')], 1));
        await fixture.whenStable();
        expect(navigate).toHaveBeenCalledExactlyOnceWith([], expect.objectContaining({
          queryParams: { month: '2026-10', day: '2026-10-19' }, queryParamsHandling: 'merge', replaceUrl: true,
        }));
        expect(pane().selectedDay()).toBe('2026-10-19');
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        const req = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r));
        expect(req.request.params.get('date_from')).toBe('2026-10-19');
        expect(navigate).not.toHaveBeenCalled();
        req.flush(page([entry(2, '2026-10-19'), entry(1, '2026-10-19')]));
        fixture.detectChanges();
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 2], withDay('2026-10-19'));
      });

      it('stepEntry(-1) at the first row reads the rest of the month and opens the last row of the earliest later day', async () => {
        const { fixture, navigate } = await stepSetup(5);
        pane().commands()!.stepEntry(-1);
        const probe = httpMock!.expectOne(isProbe);
        expect(probe.request.params.get('date_from')).toBe('2026-10-22');
        expect(probe.request.params.get('date_to')).toBe('2026-10-31');
        // The API has no ascending order: the newest-first page's last item is the earliest later entry.
        expect(probe.request.params.get('limit')).toBe('500');
        probe.flush(page([entry(9, '2026-10-25'), entry(8, '2026-10-23')]));
        await fixture.whenStable();
        expect(pane().selectedDay()).toBe('2026-10-23');
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush(page([entry(8, '2026-10-23'), entry(7, '2026-10-23')]));
        fixture.detectChanges();
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 7], withDay('2026-10-23'));
      });

      it('stepEntry reaches a transfer-only day the daily summary counts as 0', async () => {
        const { fixture, navigate } = await stepSetup(3);
        pane().commands()!.stepEntry(1);
        const payment = entry(11, '2026-10-20', { kind: 'transfer_out', amount: '-5000.0000', transfer_group_id: 'pay-1' });
        httpMock!.expectOne(isProbe).flush(page([payment], 1));
        await fixture.whenStable();
        expect(pane().selectedDay()).toBe('2026-10-20');
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush(page([
          payment, entry(12, '2026-10-20', { kind: 'transfer_in', amount: '5000.0000', account_id: 7, transfer_group_id: 'pay-1' }),
        ]));
        fixture.detectChanges();
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 11], withDay('2026-10-20'));
      });

      it('stepEntry reads the neighbour day with the list filters, so a day whose rows the filters hide is skipped', async () => {
        localStorage.setItem(VIEW_KEY, 'calendar');
        const layout = { selectedEntryId: signal<number | null>(3) };
        const { fixture, el } = render('panes', makePreference({ hide_rewards_on_timeline: true }), [{ provide: AccountingLayoutComponent, useValue: layout }], ACCOUNTS);
        flushSummary('2026-10');
        flushDaily('2026-10', { days: DAYS });
        fixture.detectChanges();
        const timeline = fixture.componentInstance;
        timeline.setAccount('1');
        timeline.setKind('expense');
        timeline.setTag('旅行');
        timeline.setQuery('咖啡');
        fixture.detectChanges();
        // 日曆 + a search reads the month's matches for the right pane's results.
        flushEntries([]);
        el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-21"]')!.click();
        fixture.detectChanges();
        await fixture.whenStable();
        flushEntries([entry(3, '2026-10-21')]);
        fixture.detectChanges();

        pane().commands()!.stepEntry(1);
        const probe = httpMock!.expectOne(isProbe);
        const params = probe.request.params;
        expect([params.get('date_from'), params.get('date_to'), params.get('limit')]).toEqual(['2026-10-01', '2026-10-20', '1']);
        expect(params.getAll('account_id')).toEqual(['1']);
        expect(params.get('kind')).toBe('expense');
        expect(params.get('q')).toBe('咖啡');
        expect(params.getAll('tag')).toEqual(['旅行']);
        expect(params.get('hide_rewards')).toBe('true');
        // The server skips 10/20 and 10/19 (nothing there passes the filters): the nearest kept entry is on 10/12.
        probe.flush(page([entry(1, '2026-10-12')], 1));
        await fixture.whenStable();
        expect(pane().selectedDay()).toBe('2026-10-12');
        fixture.detectChanges();
        flushEntries([]);
      });

      it('stepEntry does nothing when no entry is left on that side of the month (Review Focus 4)', async () => {
        const { fixture, navigate } = await stepSetup(5);
        pane().commands()!.stepEntry(-1);
        httpMock!.expectOne(isProbe).flush(page([]));
        await fixture.whenStable();
        expect(navigate).not.toHaveBeenCalled();
        expect(pane().selectedDay()).toBe('2026-10-21');
        httpMock!.expectNone(r => r.url === '/api/accounting/entries');
      });

      it("stepEntry does nothing past the month's first or last day, without a read", async () => {
        const first = await stepSetup(3, '2026-10-01');
        first.navigate.mockResolvedValue(true);
        pane().commands()!.stepEntry(1);
        await first.fixture.whenStable();
        expect(first.navigate).not.toHaveBeenCalled();
        httpMock!.expectNone(r => r.url === '/api/accounting/entries');
        TestBed.resetTestingModule();

        const last = await stepSetup(5, '2026-10-31');
        pane().commands()!.stepEntry(-1);
        await last.fixture.whenStable();
        expect(last.navigate).not.toHaveBeenCalled();
        expect(pane().selectedDay()).toBe('2026-10-31');
        httpMock!.expectNone(r => r.url === '/api/accounting/entries');
      });

      it('stepEntry does nothing when the open entry is not on the day panel', async () => {
        const { navigate } = await stepSetup(99);
        navigate.mockResolvedValue(true);
        pane().commands()!.stepEntry(1);
        expect(navigate).not.toHaveBeenCalled();
        httpMock!.expectNone(r => r.url === '/api/accounting/entries');
      });

      it('stepEntry drops the pending open when the day read fails', async () => {
        const { fixture, navigate } = await stepSetup(3);
        pane().commands()!.stepEntry(1);
        httpMock!.expectOne(isProbe).flush(page([entry(2, '2026-10-19')], 1));
        await fixture.whenStable();
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush('boom', { status: 500, statusText: 'Server Error' });
        fixture.detectChanges();
        expect(pane().dayState()).toBe('error');
        pane().commands()!.openInvoice({ id: 1, issue_date: '2026-10-19', candidates: [] } as unknown as InboxEinvoice);
        await fixture.whenStable();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && !isTodayRead(r)).flush(page([entry(2, '2026-10-19')]));
        fixture.detectChanges();
        expect(navigate.mock.calls.filter(call => call[0][0] === '/accounting/entries')).toEqual([]);
      });

      it("an old day's read resolving after stepEntry wrote the new day does not cancel the pending open (M12)", async () => {
        const { fixture, navigate } = await stepSetup(3);
        // A refresh of 10/21 is in flight when ↓ crosses the day edge.
        fixture.componentInstance.retryDay();
        const stale = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-21');
        pane().commands()!.stepEntry(1);
        httpMock!.expectOne(isProbe).flush(page([entry(2, '2026-10-19')], 1));
        expect(fixture.componentInstance.selectedDay()).toBe('2026-10-19');
        // Zoneless: the old day's answer lands before the effects start the new day's read.
        stale.flush(page([entry(5, '2026-10-21'), entry(4, '2026-10-21'), entry(3, '2026-10-21')]));
        await fixture.whenStable();
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-19')
          .flush(page([entry(2, '2026-10-19'), entry(1, '2026-10-19')]));
        fixture.detectChanges();
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 2], withDay('2026-10-19'));
      });

      it("an old day's read failing after stepEntry wrote the new day keeps the pending open and shows no error for the new day", async () => {
        const { fixture, navigate } = await stepSetup(3);
        // A refresh of 10/21 is in flight when ↓ crosses the day edge.
        fixture.componentInstance.retryDay();
        const stale = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-21');
        pane().commands()!.stepEntry(1);
        httpMock!.expectOne(isProbe).flush(page([entry(2, '2026-10-19')], 1));
        expect(fixture.componentInstance.selectedDay()).toBe('2026-10-19');
        // Zoneless: the old day's failure lands before the effects start the new day's read.
        stale.flush('boom', { status: 500, statusText: 'Server Error' });
        expect(fixture.componentInstance.dayError()).toBe(false);
        await fixture.whenStable();
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-19')
          .flush(page([entry(2, '2026-10-19'), entry(1, '2026-10-19')]));
        fixture.detectChanges();
        expect(fixture.componentInstance.dayError()).toBe(false);
        expect(navigate).toHaveBeenCalledExactlyOnceWith(['/accounting/entries', 2], withDay('2026-10-19'));
      });

      it('a pending open is dropped once another day is picked before it settles', async () => {
        const { fixture, el, navigate } = await stepSetup(3);
        pane().commands()!.stepEntry(1);
        httpMock!.expectOne(isProbe).flush(page([entry(2, '2026-10-19')], 1));
        await fixture.whenStable();
        fixture.detectChanges();
        const step = httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-19');
        navigate.mockClear();
        navigate.mockResolvedValue(true);
        el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-25"]')!.click();
        // 10/19's answer lands after the owner picked 10/25 (before 10/25's read starts): nothing opens.
        step.flush(page([entry(2, '2026-10-19')]));
        await fixture.whenStable();
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-25').flush(page([]));
        fixture.detectChanges();
        // Back on 10/19 later: nothing opens by itself either.
        el.querySelector<HTMLButtonElement>('button.cell[data-date="2026-10-19"]')!.click();
        await fixture.whenStable();
        fixture.detectChanges();
        httpMock!.expectOne(r => r.url === '/api/accounting/entries' && r.params.get('date_from') === '2026-10-19')
          .flush(page([entry(2, '2026-10-19')]));
        fixture.detectChanges();
        expect(navigate.mock.calls.filter(call => call[0][0] === '/accounting/entries')).toEqual([]);
      });
    });

    it('clears the pane services when destroyed', () => {
      const { fixture, el } = renderPanes();
      pickDay(fixture, el, '2026-10-21', [makeEntry({ id: 5, entry_date: '2026-10-21' })]);
      expect(pane().selectedDay()).toBe('2026-10-21');
      fixture.destroy();
      expect(pane().selectedDay()).toBeNull();
      expect(pane().dayRows()).toEqual([]);
      expect(pane().commands()).toBeNull();
      expect(TestBed.inject(AccountingOverviewService).calendar()).toBe(false);
    });
  });

  describe('phone list view', () => {
    const DUE_CARD = makeAccount({ id: 9, name: '測試卡', is_credit: true, closing_day: 15, due_rule: 'days_after_closing', due_value: 20 });

    it('shows the search and filter icon buttons only on phone + list', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();

      expect(el.querySelector('.monthbar .list-search-btn')).not.toBeNull();
      expect(el.querySelector('.monthbar .list-filter-btn')).not.toBeNull();

      // Phone + calendar: buttons disappear
      viewButton(el, '日曆').click();
      fixture.detectChanges();
      httpMock!.match(() => true);
      fixture.detectChanges();
      expect(el.querySelector('.monthbar .list-search-btn')).toBeNull();
      expect(el.querySelector('.monthbar .list-filter-btn')).toBeNull();

      // Desktop (panes) + list: buttons absent
      viewButton(el, '清單').click();
      TestBed.inject(LayoutModeService).set('panes');
      fixture.detectChanges();
      httpMock!.match(() => true);
      fixture.detectChanges();
      expect(el.querySelector('.monthbar .list-search-btn')).toBeNull();
      expect(el.querySelector('.monthbar .list-filter-btn')).toBeNull();
    });

    it('hides the search row until 搜尋 is pressed, focuses the input, and keeps the query when closed again', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();

      const searchBtn = el.querySelector<HTMLButtonElement>('.list-search-btn')!;
      const row = el.querySelector<HTMLElement>('.filter-bar-row')!;
      const input = el.querySelector<HTMLInputElement>('.filter-q')!;
      expect(row.hidden).toBe(true);
      expect(searchBtn.getAttribute('aria-expanded')).toBe('false');
      expect(searchBtn.classList.contains('has-active')).toBe(false);

      searchBtn.click();
      fixture.detectChanges();
      expect(row.hidden).toBe(false);
      // The open row is the search alone: 篩選 lives in the monthbar on the phone list.
      expect(row.querySelector<HTMLElement>('.filter-toggle')!.hidden).toBe(true);
      expect(searchBtn.getAttribute('aria-expanded')).toBe('true');
      expect(document.activeElement).toBe(input);

      fixture.componentInstance.setQuery('拉麵');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(searchBtn.classList.contains('has-active')).toBe(true);

      searchBtn.click();
      fixture.detectChanges();
      expect(row.hidden).toBe(true);
      expect(searchBtn.getAttribute('aria-expanded')).toBe('false');
      expect(fixture.componentInstance.query()).toBe('拉麵');
      expect(searchBtn.classList.contains('has-active')).toBe(true);
    });

    it('starts with the search row open (without moving focus) when entering phone list with a non-empty query', () => {
      localStorage.setItem(VIEW_KEY, 'list');
      const { fixture, el } = render('panes');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();

      fixture.componentInstance.setQuery('超商');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();

      const input = el.querySelector<HTMLInputElement>('.filter-q')!;
      const focusSpy = vi.spyOn(input, 'focus');
      TestBed.inject(LayoutModeService).set('phone');
      fixture.detectChanges();

      expect(el.querySelector<HTMLElement>('.filter-bar-row')!.hidden).toBe(false);
      expect(focusSpy).not.toHaveBeenCalled();
    });

    it('moves the account select into the panel on phone list and keeps it in the row on desktop list', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();

      expect(el.querySelector('.filter-bar-row .filter-account')).toBeNull();
      fixture.componentInstance.setAccount('7');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(el.querySelector('.list-filter-btn')!.classList.contains('has-active')).toBe(true);
      expect(text(el.querySelector('.filter-chip'))).toContain('帳戶：富邦 J卡');

      TestBed.inject(LayoutModeService).set('panes');
      fixture.detectChanges();
      expect(el.querySelector('.filter-bar-row .filter-account')).not.toBeNull();
      expect(el.querySelector<HTMLElement>('.filter-bar-row .filter-toggle')!.hidden).toBe(false);
    });

    it('marks 搜尋 only for a query and 篩選 only for the other filters', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();
      const active = (selector: string) => el.querySelector(selector)!.classList.contains('has-active');

      fixture.componentInstance.setAccount('7');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(active('.list-search-btn')).toBe(false);
      expect(active('.list-filter-btn')).toBe(true);

      fixture.componentInstance.clearFilters();
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(active('.list-search-btn')).toBe(false);
      expect(active('.list-filter-btn')).toBe(false);

      fixture.componentInstance.setQuery('拉麵');
      fixture.detectChanges();
      flushEntries([]);
      fixture.detectChanges();
      expect(active('.list-search-btn')).toBe(true);
      expect(active('.list-filter-btn')).toBe(false);
    });

    it('篩選 calls the filter bar toggle with the button', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();

      const bar = fixture.debugElement.query(By.directive(FilterBarComponent)).componentInstance as FilterBarComponent;
      const toggleSpy = vi.spyOn(bar, 'toggle');
      const filterBtn = el.querySelector<HTMLButtonElement>('.list-filter-btn')!;
      filterBtn.click();
      fixture.detectChanges();
      httpMock!.match(r => r.url === '/api/accounting/categories' || r.url === '/api/accounting/projects');

      expect(toggleSpy).toHaveBeenCalledWith(filterBtn);
      expect(filterBtn.getAttribute('aria-expanded')).toBe('true');
      expect(filterBtn.getAttribute('aria-controls')).toBe(bar.panelId);
    });

    it('replaces .bill-banner with .bill-line inside .sum on phone list and keeps .bill-banner on desktop list', () => {
      const { fixture, el } = render('phone', makePreference(), [], [...ACCOUNTS, DUE_CARD]);
      flushSummary('2026-10');
      flushEntries([]);
      httpMock!.expectOne(r => r.url === '/api/accounting/accounts/9/summary').flush({
        account_id: 9, currency: 'TWD', date_from: '', date_to: '', spend: '-4500.0000', income: '0', rewards: '0', net: '-4500.0000', end_balance: '-4500.0000', count: 2,
      });
      httpMock!.expectOne(r => r.url === '/api/accounting/accounts/9/entries').flush({ items: [], total: 0, limit: 100, offset: 0 });
      fixture.detectChanges();

      expect(el.querySelector('.bill-banner')).toBeNull();
      const line = el.querySelector<HTMLButtonElement>('.sum .bill-line')!;
      expect(line).not.toBeNull();
      expect(text(line)).toBe('1 筆繳費 7 天內到期 ›');

      TestBed.inject(LayoutModeService).set('panes');
      fixture.detectChanges();
      expect(el.querySelector('.sum .bill-line')).toBeNull();
      expect(text(el.querySelector('.bill-banner'))).toBe('近 7 天有 1 筆繳費到期');
    });

    it('resets phoneSearchOpen when switching to 日曆', () => {
      const { fixture, el } = render('phone');
      flushSummary('2026-10');
      flushEntries([]);
      fixture.detectChanges();

      el.querySelector<HTMLButtonElement>('.list-search-btn')!.click();
      fixture.detectChanges();
      expect(fixture.componentInstance.phoneSearchOpen()).toBe(true);

      viewButton(el, '日曆').click();
      fixture.detectChanges();
      httpMock!.match(() => true);
      fixture.detectChanges();
      expect(fixture.componentInstance.phoneSearchOpen()).toBe(false);
    });
  });
});

describe('buildDays', () => {
  const group = (total: string | null, currency = 'TWD') => ({
    id: 4, kind: 'split' as const, name: '旅行', merchant: null, description: null, count: 2, total, currency,
  });

  const link = (overrides: Record<string, unknown>) =>
    ({ definition_id: 3, instance_id: 9, kind: 'installment', seq: 5, times: 36, name: '分期', is_partial: false, acted_by: 'auto',
       posted_entry_ids: [1], ...overrides }) as LedgerEntry['schedule'];

  it('puts the schedule pill first, in MOZE wording', () => {
    // Spec "Installment pill", "Unlimited recurring pill".
    const [installment] = buildDays([makeEntry({ id: 1, schedule: link({}) })], 'TWD', false);
    expect(installment.rows[0].pills[0]).toEqual({ label: '分期 #5/36', tone: '' });
    expect(schedulePills(makeEntry({ schedule: link({ kind: 'recurring', seq: 25, times: null }) }))).toEqual([
      { label: '週期 #25', tone: '' },
    ]);
    const transfer = buildDays(
      [makeEntry({ id: 3, kind: 'transfer_out', amount: '-15000.0000', transfer_group_id: 't-9', schedule: link({ kind: 'recurring', seq: 2, times: 12 }) })],
      'TWD',
      false,
    );
    expect(transfer[0].rows[0].pills.map(pill => pill.label)).toEqual(['週期 #2/12', '轉帳']);
  });

  it('adds 部分 to a partial period', () => {
    expect(schedulePills(makeEntry({ schedule: link({ seq: 1, is_partial: true }) }))).toEqual([
      { label: '分期 #1/36', tone: '' },
      { label: '部分', tone: 'review' },
    ]);
  });

  it('shows — for a group without a total and leaves it out of the day net', () => {
    const days = buildDays(
      [
        makeEntry({ id: 1, amount: '-100.0000', group: group(null, 'JPY') }),
        makeEntry({ id: 2, amount: '-50.0000' }),
      ],
      'TWD',
      false,
    );
    expect(days[0].rows[0]).toMatchObject({ amountText: '—', tone: 'neutral', groupCount: 2 });
    expect(days[0].net).toBe(-50);
    expect(days[0].excluded).toBe(true);
  });

  it('flags a day only when a non-zero row outside the main currency was left out of the net', () => {
    const net = (entries: LedgerEntry[]) => buildDays(entries, 'TWD', false)[0];
    expect(net([makeEntry({ id: 1, amount: '-50.0000' })]).excluded).toBe(false);
    // A foreign-currency transfer adds nothing to any net: no hint.
    expect(
      net([
        makeEntry({ id: 1, amount: '-50.0000' }),
        makeEntry({ id: 2, kind: 'transfer_out', amount: '-10.0000', currency: 'USD', transfer_group_id: 't-1' }),
      ]).excluded,
    ).toBe(false);
    expect(net([makeEntry({ id: 1, amount: '-500.0000', currency: 'JPY' })])).toMatchObject({ net: 0, excluded: true });
    expect(net([makeEntry({ id: 1, amount: '-100.0000', group: group('-100.0000', 'JPY') })]).excluded).toBe(true);
  });

  it('keeps one row per split group across pages and per transfer pair, leaving transfers out of the net', () => {
    const page1 = [
      makeEntry({ id: 1, amount: '-300.0000', group: group('-410.0000') }),
      makeEntry({ id: 3, kind: 'transfer_out', amount: '-1000.0000', transfer_group_id: 't-1', account_name: '錢包' }),
    ];
    const page2 = [
      makeEntry({ id: 2, amount: '-110.0000', group: group('-410.0000') }),
      makeEntry({ id: 4, kind: 'transfer_in', amount: '1000.0000', transfer_group_id: 't-1', account_name: '玉山' }),
    ];
    const days = buildDays([...page1, ...page2], 'TWD', false);

    expect(days[0].rows.map(row => row.key)).toEqual(['g4', 'tt-1']);
    expect(days[0].rows[1]).toMatchObject({ sub: '錢包 → 玉山', tone: 'neutral' });
    expect(days[0].net).toBe(-410);
  });

  it('gives a split row the icons of every loaded member and the group count, and other rows no folder', () => {
    const big = { ...group('-900.0000'), count: 6 };
    const installment = { ...group('-300.0000'), id: 5, kind: 'installment' as const };
    const days = buildDays([
      makeEntry({ id: 1, group: big, category_icon: '🍜', category_color: '#f0cd92' }),
      makeEntry({ id: 7, group: installment }),
      makeEntry({ id: 2, group: big, category_icon: null, category_color: null, category: null }),
      makeEntry({ id: 8, amount: '-20.0000' }),
    ], 'TWD', false);
    const [split, plan, plain] = days[0].rows;
    expect(split.folder).toEqual({
      icons: [{ icon: '🍜', color: '#f0cd92' }, { icon: expect.any(String), color: 'var(--app-surface-soft)' }],
      count: 6,
    });
    expect(plan).toMatchObject({ key: 'g5', folder: null, icon: '🍜' });
    expect(plain.folder).toBeNull();
  });

  it('drops rewards when hideRewards is on', () => {
    const entries = [makeEntry({ id: 1, kind: 'reward', amount: '12.0000' }), makeEntry({ id: 2, amount: '-80.0000' })];
    expect(buildDays(entries, 'TWD', true)[0].rows.map(row => row.entryId)).toEqual([2]);
    expect(buildDays(entries, 'TWD', false)[0].rows.map(row => row.entryId)).toEqual([1, 2]);
    expect(buildDays(entries, 'TWD', true)[0].net).toBe(-80);
  });

  describe('reward batches (#304)', () => {
    const batch = {
      rule_id: 301, rule_name: '測試規則', window_start: '2026-09-07', window_end: '2026-10-06', entry_date: '2026-10-02',
      count: 3, total: '10.0000', currency: 'TWD',
    };
    const reward = (id: number, amount: string, b: typeof batch | null = batch) =>
      makeEntry({ id, kind: 'reward', amount, name: `回饋 ${id}`, account_name: '測試點數', reward_batch: b });

    it('folds a batch into one row with its whole count, window and total', () => {
      const days = buildDays([reward(1, '2.0000'), makeEntry({ id: 9, amount: '-50.0000' }), reward(2, '3.0000')], 'TWD', false);
      const [row, plain] = days[0].rows;
      expect([row.title, row.sub, row.amountText, row.tone]).toEqual(['測試規則', '3 筆 · 9/07–10/06', '+$10', 'in']);
      expect(row.memberIds).toEqual([1, 2]);
      expect(row.batch!.members.map(member => [member.entryId, member.title])).toEqual([[1, '回饋 1'], [2, '回饋 2']]);
      expect(plain.entryId).toBe(9);
      expect(days[0].net).toBe(-40);
    });

    it('does not fold under a filter that may cut a batch, so the day net counts only the rows shown', () => {
      const days = buildDays([reward(1, '2.0000'), reward(2, '3.0000')], 'TWD', false, false);
      expect(days[0].rows.map(row => row.key)).toEqual(['e1', 'e2']);
      expect(days[0].net).toBe(5);
    });

    it('keeps a lone member a plain row and hides the whole batch with the rewards', () => {
      const lone = { ...batch, rule_id: 302 };
      expect(buildDays([reward(1, '2.0000'), reward(3, '4.0000', lone), reward(2, '3.0000')], 'TWD', false)[0].rows
        .map(row => [row.key, row.batch ? row.batch.members.length : null]))
        .toEqual([['b301|2026-09-07|2026-10-06|2026-10-02', 2], ['e3', null]]);
      expect(buildDays([reward(1, '2.0000'), reward(2, '3.0000')], 'TWD', true)).toEqual([]);
    });

  });
  describe('month bar styles (#370)', () => {
    const css = readFileSync(join(process.cwd(), 'src/app/components/accounting/timeline/timeline.scss'), 'utf8');

    it('never wraps the month label', () => {
      const block = css.match(/\.monthbar \{[\s\S]*?\n  b \{([^}]*)\}/)?.[1] ?? '';
      expect(block).toContain('white-space: nowrap');
    });

    it('moves the figures as a whole onto their own row when the bar itself is narrow', () => {
      expect(css).toMatch(/\.monthbar \{[^}]*container: monthbar \/ inline-size/);
      const query = css.match(/@container monthbar \(max-width: 603\.98px\) \{([\s\S]*?\n\})/)?.[1] ?? '';
      expect(query).toContain('.monthbar-figures');
      expect(query).toContain('flex-basis: 100%');
      expect(query).toContain('order: 3');
      expect(css.match(/\.monthbar-figures \{([^}]*)\}/)?.[1]).toContain('flex-wrap: nowrap');
    });

    it('shows the full amounts by default and hides only the abbreviated twin (tier 1)', () => {
      const figures = css.match(/\.monthbar-figures \{[\s\S]*?\n\}/)?.[0] ?? '';
      expect(figures).toMatch(/\.fig-short \{\s*display: none;/);
      expect(figures).not.toMatch(/\.fig-full \{/);
    });

    it('abbreviates on the same row between 604 and 699px and keeps the full text visually hidden (tier 2)', () => {
      const query = css.match(/@container monthbar \(min-width: 604px\) and \(max-width: 699\.98px\) \{([\s\S]*?\n\})/)?.[1] ?? '';
      expect(query).toMatch(/\.fig-short \{\s*display: inline;/);
      const full = query.match(/\.fig-full \{([^}]*)\}/)?.[1] ?? '';
      expect(full).toContain('clip: rect(0 0 0 0)');
      expect(full).toContain('position: absolute');
      expect(full).toContain('width: 1px');
      expect(full).not.toContain('display: none');
      expect(query).not.toContain('flex-basis');
    });

    it('does not abbreviate below 604px; the tier 3 query leaves both spans at their tier 1 state', () => {
      const query = css.match(/@container monthbar \(max-width: 603\.98px\) \{([\s\S]*?\n\})/)?.[1] ?? '';
      expect(query).not.toContain('.fig-');
    });
  });
});
