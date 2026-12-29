import { EnvironmentInjector, createEnvironmentInjector, signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { HttpErrorResponse, provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { ConfirmationService } from 'primeng/api';
import { DatePicker } from 'primeng/datepicker';
import { Paginator } from 'primeng/paginator';
import { of, Subject, throwError } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { NotificationCenterService } from '../../../services/notification-center.service';
import { NO_TASKS } from '../../notifications/notif-task';
import { PortfolioService } from '../../../services/portfolio.service';
import { ToastService } from '../../../services/toast.service';
import { PortfolioDividendListComponent } from './dividend-list';
import { Dividend, DividendMatchLine, DividendQuery, ExDividendRecord, Paged, PagedDividends } from '../../../models/portfolio.model';
import { abbrInk, holdingAbbr } from '../dashboard/dashboard-math';
import { squareToken } from '../square';

const shown = () => TestBed.inject(ToastService).current();
/**
 * The notification centre: the page calls only `invalidate()` (after a write that can change the 股利 task); the phone
 * header's bell reads the rest as nothing to do.
 */
const center = {
  summary: signal(NO_TASKS),
  badges: signal({}),
  loaded: signal(true),
  loading: signal(false),
  round: signal(1),
  settledRound: signal(1),
  failedSources: signal([]),
  refresh: vi.fn(),
  invalidate: vi.fn(() => 1),
};
const centerProvider = { provide: NotificationCenterService, useValue: center };
const clearToast = () => {
  const toast = shown();
  if (toast) TestBed.inject(ToastService).dismiss(toast.id);
};

const pending: Dividend = { id: 1, symbol: '9802', amount: 3090, ex_dividend_date: '2026-09-10',
  receipt_status: 'pending', revision: 3, cash_dividend_per_share: 3.1, payment_date: null };
describe('Dividend receipt confirmation', () => {
  const service = { getDividends: vi.fn(), getSymbolNames: vi.fn(), getUpcomingExDividends: vi.fn(), getAccounts: vi.fn(), getSummary: vi.fn(), confirmDividendReceipt: vi.fn() };
  beforeEach(() => {
    vi.clearAllMocks();
    service.getDividends.mockReturnValue(of({ items: [pending, { ...pending, id: 2, receipt_status: 'legacy_unknown' }], total: 2 }));
    service.getSymbolNames.mockReturnValue(of({}));
    service.getUpcomingExDividends.mockReturnValue(of([]));
    service.getAccounts.mockReturnValue(of({ items: [{ id: 7, nickname: 'Synthetic TWD', currency: 'TWD', is_active: true }] }));
    service.getSummary.mockReturnValue(of({ total_dividends: 400 }));
    TestBed.configureTestingModule({ imports: [PortfolioDividendListComponent], providers: [provideRouter([]), { provide: PortfolioService, useValue: service }, centerProvider] });
  });
  it('shows persistent pending and unknown legacy states without counting paid income', () => {
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    fixture.detectChanges();
    const tags = Array.from((fixture.nativeElement as HTMLElement).querySelectorAll('.div-row app-tag')).map(t => t.textContent?.trim());
    expect(tags).toEqual(['待收', '舊資料 · 未核實']);
    expect(fixture.nativeElement.textContent).not.toContain('未知');
    expect(fixture.componentInstance.summary()?.confirmed).toBe(0);
    fixture.destroy();
  });
  it('renders each mixed receipt fixture once with accurate filter-wide totals and pending-only action', () => {
    const rows: Dividend[] = [
      { ...pending, id: 101, symbol: 'SYNLEGACY', amount: 100, receipt_status: 'legacy_unknown' },
      { ...pending, id: 102, symbol: 'SYNPENDING', amount: 200, payment_date: '2026-10-01' },
      { ...pending, id: 103, symbol: 'SYNCONFIRMED', amount: 300, receipt_status: 'confirmed', receipt_date: '2026-10-02' },
      { ...pending, id: 104, symbol: 'SYNUNRESOLVED', amount: 400, receipt_status: 'unresolved', review_reason: 'Synthetic review reason' },
    ];
    service.getDividends.mockReturnValue(of({ items: rows, total: 70 }));
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    for (const row of rows) {
      // Count visible text, so a duplicate presentation outside the list also fails.
      expect((root.textContent ?? '').split(row.symbol).length - 1).toBe(1);
      expect(root.querySelectorAll('[data-row-id="' + row.id + '"]')).toHaveLength(1);
    }
    expect(root.querySelector('[data-row-id="102"]')?.textContent).toContain('預定 10/01');
    expect(root.querySelector('[data-row-id="103"]')?.textContent).toContain('收款 10/02');
    expect(root.querySelector('[data-row-id="104"] .div-notes')?.textContent).toContain('Synthetic review reason');
    expect(root.textContent).not.toContain('未知');
    expect(root.textContent).not.toContain('未確認');
    expect(root.textContent).not.toContain('符合篩選紀錄筆數');
    expect(root.querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 70 筆');
    const values = Array.from(root.querySelectorAll('.kpi-card .value')).map(el => el.textContent?.trim());
    expect(values).toEqual(['$300', '$200', '$100', '$400']);
    const buttons = Array.from(root.querySelectorAll('button')).filter(b => b.textContent?.trim() === '確認收款');
    expect(buttons).toHaveLength(1);
    expect(buttons[0].closest('[data-row-id]')?.getAttribute('data-row-id')).toBe('102');
    buttons[0].click();
    expect(fixture.componentInstance.openReceiptId()).toBe(102);
    fixture.destroy();
  });
  it('preserves the full ex-date and a payment date in another year for rows with the same day in different years', () => {
    service.getDividends.mockReturnValue(of({ items: [
      { ...pending, id: 201, ex_dividend_date: '2024-03-16', payment_date: '2025-04-10' },
      { ...pending, id: 202, ex_dividend_date: '2025-03-16', payment_date: '2025-04-10' },
    ], total: 2 }));
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(root.querySelector('[data-row-id="201"] .c-ex')?.textContent?.trim()).toBe('2024/03/16');
    expect(root.querySelector('[data-row-id="202"] .c-ex')?.textContent?.trim()).toBe('2025/03/16');
    expect(root.querySelector('[data-row-id="201"] .c-pay')?.textContent).toContain('預定 2025/04/10');
    expect(root.querySelector('[data-row-id="202"] .c-pay')?.textContent).toContain('預定 04/10');
    fixture.destroy();
  });
  it('preserves meaningful four-decimal per-share precision, including without quantity', () => {
    service.getDividends.mockReturnValue(of({ items: [
      { ...pending, id: 201, cash_dividend_per_share: 0.0420, quantity_at_record_date: 1000 },
      { ...pending, id: 202, cash_dividend_per_share: 0.0421, quantity_at_record_date: 1000 },
      { ...pending, id: 203, cash_dividend_per_share: 0.0001, quantity_at_record_date: null },
    ], total: 3 }));
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    const qty = (id: number) => root.querySelector(`[data-row-id="${id}"] .c-qty div`)?.textContent?.trim();
    expect(qty(201)).toBe('0.042 × 1,000');
    expect(qty(202)).toBe('0.0421 × 1,000');
    expect(qty(203)).toBe('0.0001');
    fixture.destroy();
  });
  it('preserves query filters, sorting and pagination', () => {
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.onSourceChange('csv');
    component.onDateRangeChange([new Date(2026, 0, 1), new Date(2026, 11, 31)]);
    component.onSortChange('symbol:asc');
    component.onPageChange({ first: 25, rows: 25 });
    expect(service.getDividends).toHaveBeenLastCalledWith({
      offset: 25, limit: 25, sort: 'symbol:asc', source: 'csv',
      date_from: '2026-01-01', date_to: '2026-12-31',
    });
    component.onSearchInput('synthetic');
    expect(component.query()).toMatchObject({ symbol: 'SYNTHETIC', offset: 0 });
    component.clearFilters();
    expect(service.getDividends).toHaveBeenLastCalledWith({ offset: 0, limit: 25, sort: 'ex_dividend_date:desc' });
    fixture.destroy();
  });
  it('keeps loading, empty and error feedback visible', () => {
    const response = new Subject<{ items: Dividend[]; total: number }>();
    service.getDividends.mockReturnValue(response);
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('查詢中');
    expect(fixture.nativeElement.textContent).not.toContain('無股利紀錄');
    response.next({ items: [], total: 0 });
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('無股利紀錄');
    service.getDividends.mockReturnValue(throwError(() => new Error('Synthetic failure')));
    fixture.componentInstance.fetch();
    fixture.detectChanges();
    expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '查詢失敗，請檢查篩選條件' }));
    fixture.destroy();
  });
  it('requires explicit date and account, sends revision, and guards duplicate submits', () => {
    const response = new Subject<Dividend>();
    service.confirmDividendReceipt.mockReturnValue(response);
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    root.querySelector<HTMLButtonElement>('[data-row-id="1"] .c-actions app-btn button')!.click();
    fixture.detectChanges();
    const submit = () => Array.from(root.querySelectorAll<HTMLButtonElement>('.receipt-form button')).find(b => b.textContent?.trim() === '確認已收到並入帳')!;
    expect(submit().disabled).toBe(true);
    fixture.componentInstance.confirmReceipt();
    expect(service.confirmDividendReceipt).not.toHaveBeenCalled();

    const date = root.querySelector<HTMLInputElement>('.receipt-form input[aria-label="實際收款日"]')!;
    date.value = '2026-09-11';
    date.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(submit().disabled).toBe(true);
    const account = root.querySelector<HTMLSelectElement>('.receipt-form select[aria-label="收款帳戶"]')!;
    account.value = '7';
    account.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    expect(submit().disabled).toBe(false);

    submit().click(); submit().click();
    expect(service.confirmDividendReceipt).toHaveBeenCalledTimes(1);
    expect(service.confirmDividendReceipt).toHaveBeenCalledWith(1, { receipt_date: '2026-09-11', account_id: 7, revision: 3 });
    fixture.detectChanges();
    expect(submit().disabled).toBe(true);
    response.next({ ...pending, receipt_status: 'confirmed' }); response.complete();
    expect(fixture.componentInstance.receiptBusy()).toBe(false);
    expect(fixture.componentInstance.openReceiptId()).toBeNull();
    fixture.destroy();
  });
  it('does not offer confirmation for legacy or confirmed rows', () => {
    service.getDividends.mockReturnValue(of({ items: [
      { ...pending, id: 2, receipt_status: 'legacy_unknown' },
      { ...pending, id: 3, receipt_status: 'confirmed', receipt_date: '2026-09-12' },
    ], total: 2 }));
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    fixture.detectChanges();
    const root: HTMLElement = fixture.nativeElement;
    expect(Array.from(root.querySelectorAll('button')).filter(b => b.textContent?.trim() === '確認收款')).toHaveLength(0);
    fixture.componentInstance.openReceipt({ ...pending, receipt_status: 'legacy_unknown' });
    fixture.componentInstance.openReceipt({ ...pending, receipt_status: 'confirmed' });
    fixture.detectChanges();
    expect(fixture.componentInstance.openReceiptId()).toBeNull();
    expect(root.querySelector('.receipt-form')).toBeNull();
    // Only the one load on init.
    expect(service.getAccounts).toHaveBeenCalledTimes(1);
    fixture.destroy();
  });
});

/** An element's child texts joined by one space (the template drops whitespace between elements), or its own text. */
function lines(node: Element | null): string {
  if (!node) return '';
  const parts = node.children.length ? Array.from(node.children).map(child => child.textContent ?? '') : [node.textContent ?? ''];
  return parts.map(part => part.replace(/\s+/g, ' ').trim()).filter(Boolean).join(' ');
}

interface Call {
  query: DividendQuery;
  response: Subject<PagedDividends>;
}

function respond(call: Call, value: PagedDividends): void {
  call.response.next(value);
  call.response.complete();
}

describe('Dividend filter-wide summary', () => {
  let listCalls: Call[];
  let summaryCalls: Call[];
  let inFetch: boolean;
  let service: Record<string, ReturnType<typeof vi.fn>>;

  const confirmed: Dividend = { id: 11, symbol: '00878', amount: 37578, ex_dividend_date: '2026-08-17', receipt_status: 'confirmed', receipt_date: '2026-09-10' };
  const legacy: Dividend = { id: 12, symbol: '2330', amount: 21342, ex_dividend_date: '2026-06-12', receipt_status: 'legacy_unknown' };
  const due: Dividend = { id: 13, symbol: '0056', amount: 14600, ex_dividend_date: '2026-10-17', receipt_status: 'pending', revision: 2 };

  beforeEach(() => {
    listCalls = [];
    summaryCalls = [];
    inFetch = false;
    service = {
      getSymbolNames: vi.fn(() => of({ '00878': '國泰永續高股息' })),
      getUpcomingExDividends: vi.fn(() => of([])),
      getAccounts: vi.fn(() => of({ items: [{ id: 7, nickname: '元大交割戶', currency: 'TWD', is_active: true }] })),
      getSummary: vi.fn(() => of({ total_dividends: 58920 })),
      getDividends: vi.fn((query: DividendQuery) => {
        const response = new Subject<PagedDividends>();
        // The list page is the one request `fetch()` makes synchronously; everything else is the filter-wide set,
        // so a list page of 100 is still told apart from the set's pages of 100.
        (inFetch ? listCalls : summaryCalls).push({ query, response });
        return response;
      }),
      confirmDividendReceipt: vi.fn(),
      createDividend: vi.fn(() => of({})),
    };
    center.invalidate.mockClear();
    TestBed.configureTestingModule({ imports: [PortfolioDividendListComponent], providers: [provideRouter([]), { provide: PortfolioService, useValue: service }, centerProvider] });
  });

  afterEach(() => {
    vi.useRealTimers();
    TestBed.inject(LayoutModeService).set(null);
  });

  function create(): ComponentFixture<PortfolioDividendListComponent> {
    const fixture = TestBed.createComponent(PortfolioDividendListComponent);
    const component = fixture.componentInstance;
    const fetch = component.fetch.bind(component);
    vi.spyOn(component, 'fetch').mockImplementation((...args) => {
      inFetch = true;
      try {
        fetch(...args);
      } finally {
        inFetch = false;
      }
    });
    fixture.detectChanges();
    return fixture;
  }

  function el(fixture: ComponentFixture<PortfolioDividendListComponent>): HTMLElement {
    return fixture.nativeElement as HTMLElement;
  }

  function cards(fixture: ComponentFixture<PortfolioDividendListComponent>): HTMLElement[] {
    return Array.from(el(fixture).querySelectorAll<HTMLElement>('.kpi-card'));
  }

  function rowIds(fixture: ComponentFixture<PortfolioDividendListComponent>): number[] {
    return Array.from(el(fixture).querySelectorAll('[data-row-id]')).map(row => Number(row.getAttribute('data-row-id')));
  }

  function paginator(fixture: ComponentFixture<PortfolioDividendListComponent>): Paginator | null {
    return fixture.debugElement.query(By.directive(Paginator))?.componentInstance ?? null;
  }

  function selectStatus(fixture: ComponentFixture<PortfolioDividendListComponent>, label: string): void {
    const button = Array.from(el(fixture).querySelectorAll<HTMLButtonElement>('app-seg-toggle button')).find(b => b.textContent?.trim() === label);
    button!.click();
    fixture.detectChanges();
  }

  /** `count` pending rows with ids from `firstId`, for client paging. */
  function pendingRows(count: number, firstId = 500): Dividend[] {
    return Array.from({ length: count }, (_, i) => ({ ...due, id: firstId + i }));
  }

  it('loads every row of the active filter by 100 and totals it, not the list page', () => {
    const fixture = create();
    expect(summaryCalls).toHaveLength(1);
    expect(summaryCalls[0].query).toEqual({ sort: 'ex_dividend_date:desc', limit: 100, offset: 0 });
    respond(listCalls[0], { items: [confirmed], total: 3 });
    respond(summaryCalls[0], { items: [confirmed, legacy, due], total: 3 });
    fixture.detectChanges();

    const summary = fixture.componentInstance.summary();
    expect(summary).toMatchObject({ confirmed: 37578, pending: 14600, legacy: 21342, recorded: 58920, foreignWithoutFx: 0 });
    expect(fixture.componentInstance.summaryRows()).toEqual([confirmed, legacy, due]);
    const values = cards(fixture).map(card => card.querySelector('.value')?.textContent?.trim());
    expect(values).toEqual(['$37,578', '$14,600', '$21,342', '$58,920']);
    fixture.destroy();
  });

  it('shows — in the cards while the filter-wide set loads', () => {
    service['getSummary'].mockReturnValueOnce(new Subject());
    const fixture = create();
    respond(listCalls[0], { items: [confirmed], total: 3 });
    fixture.detectChanges();

    expect(fixture.componentInstance.summary()).toBeNull();
    for (const card of cards(fixture)) {
      expect(card.querySelector('.value')?.textContent?.trim()).toBe('—');
      expect(card.querySelector('.meta')?.textContent?.trim()).toBe('—');
    }
    fixture.destroy();
  });

  it('cancels the list request on destroy and ignores a late response', () => {
    const fixture = create();
    const list = listCalls[0].response;
    expect(list.observed).toBe(true);
    fixture.destroy();

    expect(list.observed).toBe(false);
    list.next({ items: [confirmed], total: 1 });
    list.error(new Error('late'));
    expect(fixture.componentInstance.dividends()).toEqual([]);
    expect(shown()).toBeNull();
  });

  it('cancels the previous list request when fetching again', () => {
    const fixture = create();
    const first = listCalls[0].response;
    fixture.componentInstance.fetch();

    expect(first.observed).toBe(false);
    expect(listCalls[1].response.observed).toBe(true);
    fixture.destroy();
  });

  it('reloads the filter-wide set once per filter change, with the filter', () => {
    const fixture = create();
    const component = fixture.componentInstance;

    component.onSourceChange('csv');
    expect(summaryCalls).toHaveLength(2);
    expect(summaryCalls[1].query).toEqual({ source: 'csv', sort: 'ex_dividend_date:desc', limit: 100, offset: 0 });

    component.onDateRangeChange([new Date(2026, 0, 1), new Date(2026, 11, 31)]);
    expect(summaryCalls).toHaveLength(3);
    expect(summaryCalls[2].query).toEqual({ source: 'csv', date_from: '2026-01-01', date_to: '2026-12-31', sort: 'ex_dividend_date:desc', limit: 100, offset: 0 });
    fixture.destroy();
  });

  it('reloads the filter-wide set after the debounced search, not on every keystroke', () => {
    vi.useFakeTimers();
    const fixture = create();

    fixture.componentInstance.onSearchInput('005');
    fixture.componentInstance.onSearchInput('0056');
    expect(summaryCalls).toHaveLength(1);

    vi.advanceTimersByTime(300);
    expect(summaryCalls).toHaveLength(2);
    expect(summaryCalls[1].query.symbol).toBe('0056');
    fixture.destroy();
  });

  it('reloads the filter-wide set with the new sort on a sort change', () => {
    const fixture = create();

    fixture.componentInstance.onSortChange('symbol:asc');

    expect(summaryCalls).toHaveLength(2);
    expect(summaryCalls[1].query).toEqual({ sort: 'symbol:asc', limit: 100, offset: 0 });
    fixture.destroy();
  });

  it('does not reload the filter-wide set on a page change', () => {
    const fixture = create();
    respond(listCalls[0], { items: [confirmed], total: 60 });
    respond(summaryCalls[0], { items: [confirmed, legacy, due], total: 3 });

    fixture.componentInstance.onPageChange({ first: 25, rows: 25 });
    fixture.componentInstance.onPageChange({ first: 0, rows: 50 });

    expect(listCalls).toHaveLength(3);
    expect(service['getDividends']).toHaveBeenCalledTimes(4);
    expect(summaryCalls).toHaveLength(1);
    fixture.destroy();
  });

  it('drops an older filter-wide response that lands after a newer one', () => {
    const fixture = create();
    fixture.componentInstance.onSourceChange('csv');
    expect(summaryCalls[0].response.observed).toBe(false);

    respond(summaryCalls[1], { items: [due], total: 1 });
    respond(summaryCalls[0], { items: [confirmed, legacy, due], total: 3 });
    fixture.detectChanges();

    expect(fixture.componentInstance.summary()).toMatchObject({ confirmed: 0, pending: 14600, legacy: 0, recorded: 0 });
    expect(fixture.componentInstance.summaryRows()).toEqual([due]);
    fixture.destroy();
  });

  it('hides the cards when the filter-wide load fails, keeps the list page and raises no toast', () => {
    const fixture = create();
    respond(listCalls[0], { items: [confirmed], total: 3 });
    summaryCalls[0].response.error(new Error('Synthetic failure'));
    fixture.detectChanges();

    expect(fixture.componentInstance.summaryFailed()).toBe(true);
    expect(fixture.componentInstance.summary()).toBeNull();
    expect(fixture.componentInstance.summaryRows()).toBeNull();
    expect(el(fixture).querySelector('.kpi-row')).toBeNull();
    expect(cards(fixture)).toHaveLength(0);
    expect(el(fixture).querySelector('[data-row-id="11"]')).not.toBeNull();
    expect(shown()).toBeNull();
    fixture.destroy();
  });

  it('notes the 5,000-row cap and foreign rows without fx', () => {
    const fixture = create();
    respond(listCalls[0], { items: [confirmed], total: 6000 });
    for (let page = 0; page < 50; page++) {
      const row: Dividend = page === 0
        ? { ...due, id: 1000, currency: 'USD', fx_rate_to_twd: null }
        : { ...confirmed, id: 1000 + page };
      respond(summaryCalls[page], { items: [row], total: 6000 });
    }
    fixture.detectChanges();

    expect(summaryCalls).toHaveLength(50);
    expect(fixture.componentInstance.summaryCapped()).toBe(true);
    expect(el(fixture).querySelector('.summary-note')?.textContent?.trim()).toBe('不含外幣 1 筆 · ⋯ 僅載入前 5,000 筆');
    fixture.destroy();
  });

  it('reloads the filter-wide set after a receipt confirmation, on success and on error', () => {
    const fixture = create();
    const component = fixture.componentInstance;
    respond(listCalls[0], { items: [due], total: 1 });
    service['confirmDividendReceipt'].mockReturnValueOnce(of({ ...due, receipt_status: 'confirmed' }))
      .mockReturnValueOnce(throwError(() => ({ error: { detail: 'Synthetic stale revision' } })));

    component.openReceipt(due);
    component.receiptDate.set('2026-11-18'); component.receiptAccountId.set(7);
    component.confirmReceipt();
    expect(summaryCalls).toHaveLength(2);

    component.openReceipt(due);
    component.receiptDate.set('2026-11-18'); component.receiptAccountId.set(7);
    component.confirmReceipt();
    expect(summaryCalls).toHaveLength(3);
    fixture.destroy();
  });

  it('reloads the filter-wide set after a dividend is saved', () => {
    const fixture = create();

    fixture.componentInstance.openNew();
    fixture.componentInstance.saveDividend();

    expect(summaryCalls).toHaveLength(2);
    fixture.destroy();
  });

  describe('the 通知 centre after a write (the 股利 task and dot follow at once)', () => {
    const boom = () => throwError(() => new HttpErrorResponse({ status: 500 }));
    const acceptConfirm = (fixture: ComponentFixture<PortfolioDividendListComponent>) =>
      vi.spyOn(fixture.debugElement.injector.get(ConfirmationService), 'confirm')
        .mockImplementation(options => { options.accept?.(); return fixture.debugElement.injector.get(ConfirmationService); });

    it('a pure read (open, filter, sort, page, the reloads answering with many rows) never invalidates', () => {
      const fixture = create();
      respond(listCalls[0], { items: [due], total: 1 });
      respond(summaryCalls[0], { items: pendingRows(150), total: 150 });
      fixture.componentInstance.onSourceChange('csv');
      fixture.componentInstance.onSortChange('symbol:asc');
      fixture.componentInstance.onPageChange({ first: 25, rows: 25 });
      fixture.detectChanges();
      expect(center.invalidate).not.toHaveBeenCalled();
      fixture.destroy();
    });

    it('確認收款 settling invalidates once (not before the answer, not per reloaded row), on success and on error', () => {
      const fixture = create();
      const component = fixture.componentInstance;
      respond(listCalls[0], { items: [due], total: 1 });
      const answer = new Subject<Dividend>();
      service['confirmDividendReceipt'].mockReturnValueOnce(answer).mockReturnValueOnce(boom());

      component.openReceipt(due);
      component.receiptDate.set('2026-11-18'); component.receiptAccountId.set(7);
      component.confirmReceipt();
      expect(center.invalidate).not.toHaveBeenCalled();
      answer.next({ ...due, receipt_status: 'confirmed' });
      answer.complete();
      expect(center.invalidate).toHaveBeenCalledTimes(1);
      // The page's own reloads answering (many rows) add nothing: no invalidate → read → invalidate loop.
      respond(listCalls[listCalls.length - 1], { items: [due, ...pendingRows(29)], total: 30 });
      respond(summaryCalls[summaryCalls.length - 1], { items: [due, ...pendingRows(29)], total: 30 });
      expect(center.invalidate).toHaveBeenCalledTimes(1);

      // An error may have committed: it invalidates too.
      component.openReceipt(due);
      component.receiptDate.set('2026-11-18'); component.receiptAccountId.set(7);
      component.confirmReceipt();
      expect(center.invalidate).toHaveBeenCalledTimes(2);
      fixture.destroy();
    });

    it('a create, an update and a delete each invalidate once when they settle, success or error (404 delete = done)', () => {
      service['createDividend'].mockReturnValueOnce(of({})).mockReturnValueOnce(boom());
      service['updateDividend'] = vi.fn().mockReturnValueOnce(of({})).mockReturnValueOnce(boom());
      service['deleteDividend'] = vi.fn()
        .mockReturnValueOnce(of({}))
        .mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 404 })))
        .mockReturnValueOnce(boom());
      const fixture = create();
      const component = fixture.componentInstance;
      respond(listCalls[0], { items: [due], total: 1 });
      acceptConfirm(fixture);
      const steps: [string, () => void][] = [
        ['create ok', () => { component.openNew(); component.saveDividend(); }],
        ['create 500', () => { component.openNew(); component.saveDividend(); }],
        ['update ok', () => { component.editDividend(due); component.saveDividend(); }],
        ['update 500', () => { component.editDividend(due); component.saveDividend(); }],
        ['delete ok', () => component.deleteDividend(due)],
        ['delete 404', () => component.deleteDividend(due)],
        ['delete 500', () => component.deleteDividend(due)],
      ];
      steps.forEach(([name, run], i) => {
        run();
        expect(center.invalidate, name).toHaveBeenCalledTimes(i + 1);
      });
      component.showDialog.set(false);
      fixture.detectChanges();
      fixture.destroy();
    });
  });

  it('cancels a running filter-wide load on destroy', () => {
    const fixture = create();
    respond(listCalls[0], { items: [confirmed], total: 3 });
    fixture.destroy();

    expect(summaryCalls[0].response.observed).toBe(false);
  });

  it('labels the manual-add fee 匯費, in the field and the gross preview', () => {
    const fixture = create();
    const component = fixture.componentInstance;
    component.openNew();
    fixture.detectChanges();

    const labels = Array.from(document.body.querySelectorAll('.portfolio-form-dialog label')).map(l => l.textContent?.trim());
    expect(labels).toEqual(['股票代號', '股利金額', '除息日期', '匯費', '補充保費']);
    component.newDividend = { ...component.newDividend, quantity_at_record_date: 1000, cash_dividend_per_share: 1, fee: 10 };
    expect(component.grossHint()).toBe('配息 $1,000 (匯費 −$10)');
    component.newDividend = { ...component.newDividend, currency: 'USD', quantity_at_record_date: 24.48, cash_dividend_per_share: 1, fee: 0.1 };
    expect(component.grossHint()).toBe('配息 24.48 USD (匯費 −0.10 USD)');
    component.showDialog.set(false);
    fixture.detectChanges();
    fixture.destroy();
  });

  const NOTE = '有效待收股利會納入「預估含息損益」，但不計入可用現金；待釐清的金額不納入預估。舊資料的收款未經核實。';

  describe('cards, note and header', () => {
    it('renders the four cards in order with values, footnotes, colours and the dashed swatch', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 3 });
      respond(summaryCalls[0], { items: [confirmed, legacy, due], total: 3 });
      fixture.detectChanges();

      const all = cards(fixture);
      expect(all.map(card => card.querySelector('.label')?.textContent?.trim())).toEqual(['已確認收款', '有效待收', '舊資料帳面', '已記錄股利']);
      expect(all.map(card => card.querySelector('.value')?.textContent?.trim())).toEqual(['$37,578', '$14,600', '$21,342', '$58,920']);
      expect(all.map(card => card.querySelector('.meta')?.textContent?.trim()))
        .toEqual(['1 筆 · 已寫入現金帳', '1 筆 · 納入預估含息損益', '1 筆 · 收款未核實', '全部期間 · 不隨篩選']);
      expect(all[1].querySelector('.value')?.classList).toContain('primary');
      expect(all[3].querySelector('.value')?.classList).toContain('dividend');
      expect(all[2].querySelector('.label .swatch.dashed')).not.toBeNull();
      expect(all[0].querySelector('.swatch')).toBeNull();
      fixture.destroy();
    });

    it('omits 舊資料帳面 once the totals are known and legacy is 0', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 2 });
      respond(summaryCalls[0], { items: [confirmed, due], total: 2 });
      fixture.detectChanges();

      expect(cards(fixture).map(card => card.querySelector('.label')?.textContent?.trim())).toEqual(['已確認收款', '有效待收', '已記錄股利']);
      fixture.destroy();
    });

    it('renders the four cards while the summary is still loading', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 2 });
      fixture.detectChanges();

      expect(cards(fixture)).toHaveLength(4);
      fixture.destroy();
    });

    it('keeps the 即將除權息提醒 row with 近期沒有即將除權息 when the list is empty (#171)', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 2 });
      respond(summaryCalls[0], { items: [confirmed, due], total: 2 });
      fixture.detectChanges();

      const strip = el(fixture).querySelector('.upcoming-strip');
      expect(strip).not.toBeNull();
      expect(strip?.querySelector('.upcoming-note')?.textContent?.trim()).toBe('近期沒有即將除權息');
      expect(strip?.querySelectorAll('.upcoming-item')).toHaveLength(0);
      expect(strip?.getAttribute('aria-busy')).toBeNull();
      fixture.destroy();
    });

    it('renders the explanation note verbatim instead of the interim summary row', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 3 });
      respond(summaryCalls[0], { items: [confirmed], total: 1 });
      fixture.detectChanges();

      expect(el(fixture).querySelector('.div-note')?.textContent?.trim()).toBe(NOTE);
      expect(el(fixture).querySelector('.summary-row')).toBeNull();
      expect(el(fixture).querySelector('.receipt-note')).toBeNull();
      expect(el(fixture).textContent).not.toContain('符合篩選紀錄筆數');
      fixture.destroy();
    });

    it('shows the period and the server total in the subtitle, with 新增股利 as the only, soft action', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 3 });
      fixture.detectChanges();
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 3 筆');

      fixture.componentInstance.onDateRangeChange([new Date(2026, 0, 1), new Date(2026, 11, 31)]);
      respond(listCalls[1], { items: [confirmed], total: 2 });
      fixture.detectChanges();
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('2026/01/01 – 2026/12/31 · 共 2 筆');

      const actions = Array.from(el(fixture).querySelectorAll('app-page-header .page-actions button'));
      expect(actions.map(b => b.textContent?.trim())).toEqual(['新增股利']);
      expect(actions[0].classList).toContain('btn-soft');
      expect(actions[0].querySelector('i.pi-plus')).not.toBeNull();
      fixture.destroy();
    });

    function openPanel(fixture: ComponentFixture<PortfolioDividendListComponent>): void {
      el(fixture).querySelector<HTMLButtonElement>('.filter-toggle')!.click();
      fixture.detectChanges();
    }

    it('shows chips and 清除全部 for the secondary filters; a status alone shows none', () => {
      const fixture = create();
      const component = fixture.componentInstance;
      respond(summaryCalls[0], { items: [confirmed, due], total: 2 });
      fixture.detectChanges();
      const toggle = () => el(fixture).querySelector('.filter-toggle')?.textContent?.trim();
      const chips = () => Array.from(el(fixture).querySelectorAll('.filter-chip')).map(c => c.firstChild?.textContent?.trim());

      component.onStatusChange('pending');
      fixture.detectChanges();
      expect(el(fixture).querySelector('.filter-chips')).toBeNull();
      expect(toggle()).toBe('篩選');

      component.onSourceChange('manual');
      fixture.detectChanges();
      expect(toggle()).toBe('篩選 1');
      expect(chips()).toEqual(['來源：手動']);

      component.onDateRangeChange([new Date(2026, 0, 1), new Date(2026, 11, 31)]);
      fixture.detectChanges();
      expect(toggle()).toBe('篩選 2');
      expect(chips()).toContain('日期：2026-01-01 – 2026-12-31');
      el(fixture).querySelector<HTMLButtonElement>('.clear-all')!.click();
      fixture.detectChanges();
      const q = component.query();
      expect(q.symbol ?? null).toBeNull();
      expect(q.date_from ?? null).toBeNull();
      expect(q.date_to ?? null).toBeNull();
      expect(q.source ?? null).toBeNull();
      expect(component.status()).toBe('all');
      fixture.destroy();
    });

    it('removing the 來源 chip clears the source and closes an open receipt form', () => {
      const fixture = create();
      const component = fixture.componentInstance;
      const pendingRow: Dividend = { ...due, id: 21, payment_date: '2026-11-18' };
      respond(listCalls[0], { items: [pendingRow], total: 1 });
      respond(summaryCalls[0], { items: [pendingRow], total: 1 });
      fixture.detectChanges();
      el(fixture).querySelector<HTMLButtonElement>('[data-row-id="21"] .c-actions app-btn button')!.click();
      fixture.detectChanges();
      expect(el(fixture).querySelector('.receipt-form')).not.toBeNull();

      component.onSourceChange('manual');
      fixture.detectChanges();
      el(fixture).querySelector<HTMLButtonElement>('.chip-remove[aria-label="移除 來源：手動"]')!.click();
      fixture.detectChanges();
      // Replay the last query through the real service: the wire request carries no `source` param at all.
      const lastQuery = service['getDividends'].mock.calls.at(-1)![0] as DividendQuery;
      const wire = createEnvironmentInjector(
        [provideHttpClient(), provideHttpClientTesting(), PortfolioService],
        TestBed.inject(EnvironmentInjector),
      );
      try {
        wire.get(PortfolioService).getDividends(lastQuery).subscribe();
        const req = wire.get(HttpTestingController).expectOne(r => r.url === '/api/portfolio/dividends');
        expect(req.request.params.has('source')).toBe(false);
        req.flush({ items: [], total: 0 });
      } finally {
        wire.destroy();
      }
      expect(component.query().source ?? null).toBeNull();
      expect(el(fixture).querySelector('.receipt-form')).toBeNull();
      fixture.destroy();
    });

    it('renders search and the status toggle inline; 日期範圍, 股利來源 and 排序 only behind 篩選', () => {
      const fixture = create();
      const row = el(fixture).querySelector('.filter-bar-row')!;
      expect(row.querySelector('.search-wrap input')).not.toBeNull();
      expect(row.querySelector('[role="radiogroup"][aria-label="收款狀態"]')).not.toBeNull();
      expect(el(fixture).querySelector('p-datepicker')).toBeNull();
      expect(el(fixture).querySelector('select[aria-label="股利來源"]')).toBeNull();
      expect(el(fixture).querySelector('select[aria-label="排序"]')).toBeNull();

      openPanel(fixture);
      const panel = el(fixture).querySelector('.filter-panel')!;
      expect(panel.querySelector('p-datepicker')).not.toBeNull();
      expect(panel.querySelector('select[aria-label="股利來源"]')).not.toBeNull();
      expect(panel.querySelector('select[aria-label="排序"]')).not.toBeNull();
      expect(fixture.debugElement.query(By.directive(DatePicker)).componentInstance.baseZIndex).toBe(1200);

      fixture.componentInstance.onSourceChange('manual');
      expect(service['getDividends']).toHaveBeenLastCalledWith(expect.objectContaining({ source: 'manual' }));
      fixture.destroy();
    });

    it('opens the panel as a sheet on a phone', () => {
      TestBed.inject(LayoutModeService).set('phone');
      const fixture = create();
      openPanel(fixture);
      expect(el(fixture).querySelector('.filter-panel.sheet')).not.toBeNull();
      expect(Array.from(el(fixture).querySelectorAll('.panel-actions button')).map(b => b.textContent?.trim())).toEqual(['重設', '套用']);
      fixture.destroy();
    });

    it('重設 with no secondary filter set issues no request', () => {
      const fixture = create();
      fixture.detectChanges();
      openPanel(fixture);
      const before = service['getDividends'].mock.calls.length;
      el(fixture).querySelector<HTMLButtonElement>('.panel-reset')!.click();
      fixture.detectChanges();
      expect(service['getDividends'].mock.calls.length).toBe(before);
      fixture.destroy();
    });
  });

  describe('status filter', () => {
    const due2: Dividend = { ...due, id: 14, symbol: '00919' };
    const due3: Dividend = { ...due, id: 15, symbol: '0050' };
    const missing: Dividend = { ...legacy, id: 16, receipt_status: undefined };
    const unresolved: Dividend = { ...due, id: 17, receipt_status: 'unresolved' };
    const set = [confirmed, legacy, due, due2, due3, missing, unresolved];

    it('offers 全部 / 待收 / 已收款 / 舊資料 with 全部 selected', () => {
      const fixture = create();
      const buttons = Array.from(el(fixture).querySelectorAll('app-seg-toggle button'));
      expect(buttons.map(b => b.textContent?.trim())).toEqual(['全部', '待收', '已收款', '舊資料']);
      expect(buttons[0].getAttribute('aria-checked')).toBe('true');
      fixture.destroy();
    });

    describe('?status= query param', () => {
      const p9901: Dividend = { ...due, id: 9901, symbol: '9901' };
      const p9902: Dividend = { ...confirmed, id: 9902, symbol: '9902' };

      function openWith(params: Record<string, string>): ComponentFixture<PortfolioDividendListComponent> {
        TestBed.overrideProvider(ActivatedRoute, { useValue: { snapshot: { queryParamMap: convertToParamMap(params) } } });
        const fixture = create();
        respond(listCalls[0], { items: [p9901, p9902], total: 2 });
        respond(summaryCalls[0], { items: [p9901, p9902], total: 2 });
        fixture.detectChanges();
        return fixture;
      }

      const checked = (fixture: ComponentFixture<PortfolioDividendListComponent>) =>
        Array.from(el(fixture).querySelectorAll('app-seg-toggle button'))
          .find(b => b.getAttribute('aria-checked') === 'true')?.textContent?.trim();

      it('?status=pending opens on 待收: the toggle\'s value is pending and only the pending row is listed', () => {
        const fixture = openWith({ status: 'pending' });
        expect(fixture.componentInstance.status()).toBe('pending');
        expect(checked(fixture)).toBe('待收');
        expect(rowIds(fixture)).toEqual([9901]);
        fixture.destroy();
      });

      it.each(['confirmed', 'legacy'])('?status=%s is honoured', value => {
        const fixture = openWith({ status: value });
        expect(fixture.componentInstance.status()).toBe(value);
        fixture.destroy();
      });

      it.each<Record<string, string>>([{}, { status: 'nonsense' }, { status: 'all' }, { status: '' }])('no param, or ?status=nonsense, opens on 全部 (%j)', params => {
        const fixture = openWith(params);
        expect(fixture.componentInstance.status()).toBe('all');
        expect(checked(fixture)).toBe('全部');
        expect(rowIds(fixture)).toEqual([9901, 9902]);
        fixture.destroy();
      });

      it('the toggle still works after opening with the param', () => {
        const fixture = openWith({ status: 'pending' });
        selectStatus(fixture, '全部');
        expect(rowIds(fixture)).toEqual([9901, 9902]);
        fixture.destroy();
      });
    });

    it('lists only the pending rows of the filter-wide set with their count, without calling the API', () => {
      const fixture = create();
      respond(listCalls[0], { items: [due], total: 7 });
      respond(summaryCalls[0], { items: set, total: 7 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual([13]);
      const calls = service['getDividends'].mock.calls.length;

      selectStatus(fixture, '待收');
      expect(rowIds(fixture)).toEqual([13, 14, 15]);
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 3 筆');
      expect(service['getDividends'].mock.calls.length).toBe(calls);
      fixture.destroy();
    });

    it('lists 已收款 as confirmed rows and 舊資料 as legacy or missing-status rows; unresolved rows only under 全部', () => {
      const fixture = create();
      respond(listCalls[0], { items: set, total: 7 });
      respond(summaryCalls[0], { items: set, total: 7 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toContain(17);

      selectStatus(fixture, '已收款');
      expect(rowIds(fixture)).toEqual([11]);
      selectStatus(fixture, '舊資料');
      expect(rowIds(fixture)).toEqual([12, 16]);
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 2 筆');
      fixture.destroy();
    });

    it('pages the status set client-side honouring the limit, and never calls the API on a page change', () => {
      const fixture = create();
      respond(listCalls[0], { items: [], total: 0 });
      respond(summaryCalls[0], { items: pendingRows(30), total: 30 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');
      const calls = service['getDividends'].mock.calls.length;

      expect(rowIds(fixture)).toEqual(pendingRows(25).map(d => d.id));
      expect(paginator(fixture)).toMatchObject({ totalRecords: 30, rows: 25, first: 0 });

      fixture.componentInstance.onPageChange({ first: 25, rows: 25 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual([525, 526, 527, 528, 529]);
      expect(paginator(fixture)).toMatchObject({ totalRecords: 30, first: 25 });

      fixture.componentInstance.onPageChange({ first: 0, rows: 50 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toHaveLength(30);
      expect(paginator(fixture)).toBeNull();
      expect(service['getDividends'].mock.calls.length).toBe(calls);
      fixture.destroy();
    });

    it('resets the status page to the start on a status or filter change', () => {
      const fixture = create();
      const component = fixture.componentInstance;
      respond(summaryCalls[0], { items: pendingRows(30), total: 30 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');
      component.onPageChange({ first: 25, rows: 25 });
      selectStatus(fixture, '已收款');
      selectStatus(fixture, '待收');
      expect(rowIds(fixture)[0]).toBe(500);

      component.onPageChange({ first: 25, rows: 25 });
      component.onSourceChange('csv');
      respond(summaryCalls[1], { items: pendingRows(30), total: 30 });
      fixture.detectChanges();
      expect(rowIds(fixture)[0]).toBe(500);
      expect(paginator(fixture)).toMatchObject({ first: 0 });
      fixture.destroy();
    });

    it('restarts the status list at its first page whenever the filter-wide set reloads, also when it shrinks then grows', () => {
      const fixture = create();
      const component = fixture.componentInstance;
      respond(summaryCalls[0], { items: pendingRows(30), total: 30 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');
      component.onPageChange({ first: 25, rows: 25 });

      component.openNew();
      component.saveDividend();
      respond(summaryCalls[1], { items: pendingRows(20), total: 20 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual(pendingRows(20).map(d => d.id));
      expect(el(fixture).textContent).not.toContain('無股利紀錄');

      component.saveDividend();
      respond(summaryCalls[2], { items: pendingRows(30), total: 30 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual(pendingRows(25).map(d => d.id));
      expect(paginator(fixture)).toMatchObject({ first: 0, totalRecords: 30 });
      fixture.destroy();
    });

    it('waits for the filter-wide set instead of listing the unfiltered page', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 1 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');

      expect(rowIds(fixture)).toEqual([]);
      expect(el(fixture).textContent).toContain('查詢中...');
      expect(el(fixture).textContent).not.toContain('無股利紀錄');
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 — 筆');
      fixture.destroy();
    });

    it('notes the 5,000-row cap on the list in status mode', () => {
      const fixture = create();
      respond(listCalls[0], { items: [], total: 6000 });
      for (let page = 0; page < 50; page++) respond(summaryCalls[page], { items: [{ ...due, id: 1000 + page }], total: 6000 });
      fixture.detectChanges();
      expect(el(fixture).querySelector('.list-note')).toBeNull();

      selectStatus(fixture, '待收');
      expect(el(fixture).querySelector('.list-note')?.textContent?.trim()).toBe('⋯ 僅載入前 5,000 筆');
      fixture.destroy();
    });

    it('keeps the server page with the list error when the filter-wide set fails in status mode', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 30 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');
      summaryCalls[0].response.error(new Error('Synthetic failure'));
      fixture.detectChanges();

      expect(rowIds(fixture)).toEqual([11]);
      expect(el(fixture).querySelector('.list-error')?.textContent?.trim()).toBe('查詢失敗，請檢查篩選條件');
      expect(el(fixture).textContent).not.toContain('無股利紀錄');
      expect(paginator(fixture)).toMatchObject({ totalRecords: 30 });
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 30 筆');

      selectStatus(fixture, '全部');
      expect(el(fixture).querySelector('.list-error')).toBeNull();
      fixture.destroy();
    });

    it('keeps the previous status list while the set reloads and drops it when the reload fails', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 30 });
      respond(summaryCalls[0], { items: set, total: 7 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');
      fixture.componentInstance.openNew();
      fixture.componentInstance.saveDividend();
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual([13, 14, 15]);
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 3 筆');

      summaryCalls[1].response.error(new Error('Synthetic failure'));
      respond(listCalls[1], { items: [confirmed], total: 30 });
      fixture.detectChanges();
      expect(fixture.componentInstance.summaryRows()).toBeNull();
      expect(rowIds(fixture)).toEqual([11]);
      expect(el(fixture).querySelector('.list-error')).not.toBeNull();
      fixture.destroy();
    });

    it('clamps the status page to the last page when a reloaded set is shorter', () => {
      const fixture = create();
      const component = fixture.componentInstance;
      respond(summaryCalls[0], { items: pendingRows(26), total: 26 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');
      component.openNew();
      component.saveDividend();
      component.onPageChange({ first: 25, rows: 25 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual([525]);

      respond(summaryCalls[1], { items: pendingRows(25), total: 25 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual(pendingRows(25).map(d => d.id));
      expect(el(fixture).textContent).not.toContain('無股利紀錄');

      component.onPageChange({ first: 0, rows: 10 });
      component.saveDividend();
      component.onPageChange({ first: 20, rows: 10 });
      respond(summaryCalls[2], { items: pendingRows(15), total: 15 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual([510, 511, 512, 513, 514]);
      expect(paginator(fixture)).toMatchObject({ first: 10, totalRecords: 15 });
      fixture.destroy();
    });

    it('returns to server paging at offset 0 with the server total on 全部', () => {
      const fixture = create();
      const component = fixture.componentInstance;
      respond(listCalls[0], { items: [due], total: 60 });
      respond(summaryCalls[0], { items: pendingRows(30), total: 30 });
      component.onPageChange({ first: 25, rows: 25 });
      respond(listCalls[1], { items: [due], total: 60 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');
      component.onPageChange({ first: 25, rows: 25 });
      expect(listCalls).toHaveLength(2);

      selectStatus(fixture, '全部');
      expect(listCalls).toHaveLength(3);
      expect(listCalls[2].query).toMatchObject({ offset: 0, limit: 25 });
      respond(listCalls[2], { items: [due], total: 60 });
      fixture.detectChanges();
      expect(paginator(fixture)).toMatchObject({ totalRecords: 60, first: 0 });
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 60 筆');
      expect(summaryCalls).toHaveLength(1);
      fixture.destroy();
    });
  });

  describe('rows', () => {
    const tw: Dividend = { id: 21, symbol: '00878', amount: 9600, ex_dividend_date: '2026-10-17', receipt_status: 'pending', revision: 1,
      cash_dividend_per_share: 0.48, quantity_at_record_date: 20000, fee: 10, tax: 202, payment_date: '2026-11-18', payment_date_source: 'TWSE 公告' };
    const usd: Dividend = { id: 22, symbol: 'AAPL', amount: 7.8, currency: 'USD', fx_rate_to_twd: '30.80', ex_dividend_date: '2026-08-11',
      receipt_status: 'confirmed', receipt_date: '2026-08-14', receipt_account_id: 7, cash_dividend_per_share: 0.26, quantity_at_record_date: 30 };
    const usdNoFx: Dividend = { id: 23, symbol: 'MSFT', amount: 7.8, currency: 'USD', fx_rate_to_twd: null, ex_dividend_date: '2026-05-14', receipt_status: 'legacy_unknown' };
    const review: Dividend = { id: 24, symbol: '2330', amount: 4000, ex_dividend_date: '2026-06-12', receipt_status: 'unresolved',
      review_reason: 'Synthetic review reason', source_correction: { amount: 1 } };

    function rendered(rows: Dividend[]): ComponentFixture<PortfolioDividendListComponent> {
      const fixture = create();
      respond(listCalls[0], { items: rows, total: rows.length });
      respond(summaryCalls[0], { items: rows, total: rows.length });
      fixture.detectChanges();
      return fixture;
    }

    function cell(fixture: ComponentFixture<PortfolioDividendListComponent>, id: number, selector: string): string {
      return lines(el(fixture).querySelector(`[data-row-id="${id}"] ${selector}`));
    }

    it('renders the column heads and a grid row: square, name + code, dates, per-share × qty with deductions, amount, tag', () => {
      const fixture = rendered([tw]);
      expect(Array.from(el(fixture).querySelectorAll('.div-head span')).map(h => h.textContent?.trim()))
        .toEqual(['股票', '除息日', '發放 / 收款', '每股 × 股數', '淨額', '狀態']);
      expect(el(fixture).querySelector('app-timeline')).toBeNull();
      expect(el(fixture).querySelector('.div-head')?.getAttribute('aria-hidden')).toBe('true');
      expect(el(fixture).querySelector('.div-list > .visually-hidden')?.textContent?.trim())
        .toBe('股利紀錄，欄位：股票、除息日、發放 / 收款、每股 × 股數、淨額、狀態');

      const square = el(fixture).querySelector<HTMLElement>('[data-row-id="21"] .div-square')!;
      const token = squareToken('00878');
      expect(square.textContent?.trim()).toBe(holdingAbbr('00878', '國泰永續高股息'));
      expect(square.style.background).toBe(`var(${token})`);
      expect(square.classList).toContain(abbrInk(token) === 'dark' ? 'ink-dark' : 'ink-light');
      expect(cell(fixture, 21, '.primary-name')).toBe('國泰永續高股息 00878');
      expect(cell(fixture, 21, '.c-ex')).toBe('2026/10/17');
      expect(cell(fixture, 21, '.c-pay')).toBe('預定 11/18 TWSE 公告');
      expect(cell(fixture, 21, '.c-qty')).toBe('0.48 × 20,000 匯費 10 · 補充保費 202');
      expect(cell(fixture, 21, '.c-net .net')).toBe('+9,600');
      expect(cell(fixture, 21, '.c-status')).toBe('待收');
      expect(el(fixture).querySelector('[data-row-id="21"] .c-status .tag')?.classList).toContain('tag-primary');
      fixture.destroy();
    });

    it('colours pending amounts primary and the others dividend, with every status tag', () => {
      const fixture = rendered([tw, usd, usdNoFx, review]);
      const net = (id: number) => el(fixture).querySelector(`[data-row-id="${id}"] .net`)!.classList;
      expect(net(21)).toContain('primary');
      expect(net(21)).not.toContain('dividend');
      for (const id of [22, 23, 24]) {
        expect(net(id)).toContain('dividend');
        expect(net(id)).not.toContain('primary');
      }
      expect([21, 22, 23, 24].map(id => cell(fixture, id, '.c-status'))).toEqual(['待收', '已收款', '舊資料 · 未核實', '待人工釐清']);
      fixture.destroy();
    });

    it('shows a foreign row in TWD over its native amount, and the native amount over — without fx', () => {
      const fixture = rendered([usd, usdNoFx]);
      expect(cell(fixture, 22, '.c-net')).toBe('+240 7.80 USD · 匯率 30.80');
      expect(cell(fixture, 22, '.c-pay')).toBe('收款 08/14 元大交割戶');
      expect(cell(fixture, 22, '.c-qty')).toBe('0.26 USD × 30');
      expect(cell(fixture, 23, '.c-net')).toBe('+7.80 USD —');
      expect(cell(fixture, 23, '.c-pay')).toBe('—');
      fixture.destroy();
    });

    it('keeps the review reason and the source-correction sentence under the row', () => {
      const fixture = rendered([review, tw]);
      expect(cell(fixture, 24, '.div-notes')).toBe('Synthetic review reason 來源資料已變更；已確認金額及現金帳不變，需人工釐清。');
      expect(el(fixture).querySelector('[data-row-id="21"] .div-notes')).toBeNull();
      fixture.destroy();
    });

    it('offers 確認收款 on pending rows only and the ⋯ menu on every row, also in status mode', () => {
      const fixture = create();
      const component = fixture.componentInstance;
      const menu = vi.spyOn(component, 'showMenu').mockImplementation(() => undefined);
      respond(listCalls[0], { items: [usd], total: 2 });
      respond(summaryCalls[0], { items: [tw, usd], total: 2 });
      fixture.detectChanges();
      selectStatus(fixture, '待收');

      const confirm = Array.from(el(fixture).querySelectorAll('button')).filter(b => b.textContent?.trim() === '確認收款');
      expect(confirm.map(b => b.closest('[data-row-id]')?.getAttribute('data-row-id'))).toEqual(['21']);
      expect(confirm[0].getAttribute('aria-label')).toBe('確認收款 國泰永續高股息 00878');
      confirm[0].click();
      expect(component.openReceiptId()).toBe(21);

      el(fixture).querySelector<HTMLButtonElement>('[data-row-id="21"] .row-action')!.click();
      expect(menu).toHaveBeenCalledWith(expect.any(MouseEvent), tw);
      fixture.destroy();
    });

    it('reserves the upcoming strip row with 讀取中 while the events load (#171)', () => {
      const pending = new Subject<ExDividendRecord[]>();
      service['getUpcomingExDividends'].mockReturnValue(pending);
      const fixture = rendered([tw]);
      const strip = el(fixture).querySelector('.upcoming-strip');
      expect(strip?.getAttribute('aria-busy')).toBe('true');
      expect(strip?.querySelector('.upcoming-note')?.textContent?.trim()).toBe('讀取中');
      expect(strip?.querySelectorAll('.upcoming-item')).toHaveLength(0);
      pending.next([{ symbol: '0056', name: '元大高股息', ex_dividend_date: '2026-10-21', cash_dividend: '0.866' }]);
      pending.complete();
      fixture.detectChanges();
      expect(el(fixture).querySelector('.upcoming-strip')?.getAttribute('aria-busy')).toBeNull();
      expect(el(fixture).querySelector('.upcoming-note')).toBeNull();
      expect(el(fixture).querySelectorAll('.upcoming-item')).toHaveLength(1);
      fixture.destroy();
    });

    it('keeps the upcoming strip and swaps 讀取中 for 近期沒有即將除權息 once the events load empty (#171)', () => {
      const pending = new Subject<ExDividendRecord[]>();
      service['getUpcomingExDividends'].mockReturnValue(pending);
      const fixture = rendered([tw]);
      expect(el(fixture).querySelector('.upcoming-note')?.textContent?.trim()).toBe('讀取中');
      pending.next([]);
      pending.complete();
      fixture.detectChanges();
      const strip = el(fixture).querySelector('.upcoming-strip');
      expect(strip).not.toBeNull();
      expect(strip?.getAttribute('aria-busy')).toBeNull();
      expect(strip?.querySelector('.upcoming-note')?.textContent?.trim()).toBe('近期沒有即將除權息');
      fixture.destroy();
    });

    it('keeps the upcoming strip with 讀取失敗 when the events fetch fails (#171)', () => {
      service['getUpcomingExDividends'].mockReturnValue(throwError(() => new Error('boom')));
      const fixture = rendered([tw]);
      const strip = el(fixture).querySelector('.upcoming-strip');
      expect(strip).not.toBeNull();
      expect(strip?.getAttribute('aria-busy')).toBeNull();
      const note = strip?.querySelector('.upcoming-note');
      expect(note?.textContent?.trim()).toBe('讀取失敗');
      expect(note?.getAttribute('role')).toBe('status');
      expect(strip?.querySelectorAll('.upcoming-item')).toHaveLength(0);
      fixture.destroy();
    });

    it('keeps the upcoming ex-dividend strip above the list', () => {
      service['getUpcomingExDividends'].mockReturnValue(of([{ symbol: '0056', name: '元大高股息', ex_dividend_date: '2026-10-21', cash_dividend: '0.866' }]));
      const fixture = rendered([tw]);
      const strip = el(fixture).querySelector('.upcoming-strip');
      expect(strip?.textContent).toContain('即將除權息提醒');
      expect(strip?.textContent).toContain('元大高股息');
      expect(el(fixture).textContent).not.toContain('目前沒有即將除權息提醒');
      expect(strip!.compareDocumentPosition(el(fixture).querySelector('.div-list')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      fixture.destroy();
    });
  });

  describe('inline receipt form', () => {
    const WARNING = '只在核對過實際入帳後確認。預定發放日不是收款證明；確認後會寫入現金帳，無法直接編輯撤銷。';
    const tw: Dividend = { id: 21, symbol: '00878', amount: 9600, ex_dividend_date: '2026-10-17', receipt_status: 'pending', revision: 4,
      cash_dividend_per_share: 0.48, quantity_at_record_date: 20000, payment_date: '2026-11-18' };
    const twPaid: Dividend = { ...tw, receipt_status: 'confirmed', receipt_date: '2026-11-18', receipt_account_id: 7, revision: 5 };
    const noRevision: Dividend = { id: 31, symbol: '0050', amount: 500, ex_dividend_date: '2026-07-16', receipt_status: 'pending' };
    const accounts = [
      { id: 7, nickname: '元大交割戶', currency: 'TWD', is_active: true },
      { id: 8, nickname: 'Synthetic closed TWD', currency: 'TWD', is_active: false },
      { id: 9, nickname: 'Synthetic USD', currency: 'USD', is_active: true },
    ];

    beforeEach(() => {
      service['getAccounts'].mockImplementation(() => of({ items: accounts }));
    });

    function rendered(rows: Dividend[]): ComponentFixture<PortfolioDividendListComponent> {
      const fixture = create();
      respond(listCalls[0], { items: rows, total: rows.length });
      respond(summaryCalls[0], { items: rows, total: rows.length });
      fixture.detectChanges();
      return fixture;
    }

    function forms(fixture: ComponentFixture<PortfolioDividendListComponent>): HTMLElement[] {
      return Array.from(el(fixture).querySelectorAll<HTMLElement>('.receipt-form'));
    }

    function open(fixture: ComponentFixture<PortfolioDividendListComponent>, id: number): void {
      el(fixture).querySelector<HTMLButtonElement>(`[data-row-id="${id}"] .c-actions app-btn button`)!.click();
      fixture.detectChanges();
    }

    function formButton(fixture: ComponentFixture<PortfolioDividendListComponent>, label: string): HTMLButtonElement {
      return Array.from(el(fixture).querySelectorAll<HTMLButtonElement>('.receipt-form button')).find(b => b.textContent?.trim() === label)!;
    }

    function fill(fixture: ComponentFixture<PortfolioDividendListComponent>, date: string | null, accountId: string | null): void {
      if (date !== null) {
        const input = el(fixture).querySelector<HTMLInputElement>('.receipt-form input[aria-label="實際收款日"]')!;
        input.value = date;
        input.dispatchEvent(new Event('input'));
      }
      if (accountId !== null) {
        const select = el(fixture).querySelector<HTMLSelectElement>('.receipt-form select[aria-label="收款帳戶"]')!;
        select.value = accountId;
        select.dispatchEvent(new Event('change'));
      }
      fixture.detectChanges();
    }

    function pendingCard(fixture: ComponentFixture<PortfolioDividendListComponent>): string | undefined {
      return cards(fixture)[1].querySelector('.value')?.textContent?.trim();
    }

    it('opens a form under the pending row: title, verbatim warning, date input, active TWD accounts, 取消 and a disabled 確認已收到並入帳', () => {
      const fixture = rendered([tw, legacy]);
      expect(forms(fixture)).toHaveLength(0);
      expect(el(fixture).querySelector('[data-row-id="12"] .c-actions app-btn')).toBeNull();

      open(fixture, 21);
      const [form] = forms(fixture);
      expect(forms(fixture)).toHaveLength(1);
      expect(form.previousElementSibling?.getAttribute('data-row-id')).toBe('21');
      expect(form.querySelector('.receipt-title')?.textContent?.trim()).toBe('確認實際收款 · 國泰永續高股息 +9,600');
      expect(form.getAttribute('aria-label')).toBe('確認實際收款 · 國泰永續高股息 +9,600');
      expect(form.querySelector('.receipt-warning')?.textContent?.trim()).toBe(WARNING);
      const labels = Array.from(form.querySelectorAll('label')).map(label => label.firstChild?.textContent?.trim());
      expect(labels).toEqual(['實際收款日', '收款帳戶']);
      expect(form.querySelector('input[aria-label="實際收款日"]')?.getAttribute('type')).toBe('date');
      const options = Array.from(form.querySelectorAll<HTMLOptionElement>('select[aria-label="收款帳戶"] option'));
      expect(options.map(o => [o.value, o.textContent?.trim()])).toEqual([['', '請選擇帳戶'], ['7', '元大交割戶']]);
      expect(Array.from(form.querySelectorAll('app-btn button')).map(b => b.textContent?.trim())).toEqual(['取消', '確認已收到並入帳']);
      expect(formButton(fixture, '確認已收到並入帳').disabled).toBe(true);
      // The one load made on init serves both the 收款 names and the form.
      expect(service['getAccounts']).toHaveBeenCalledTimes(1);
      expect(service['getAccounts']).toHaveBeenCalledWith({ include_inactive: true });
      fixture.destroy();
    });

    it('enables 確認已收到並入帳 only once both fields are set; 取消 closes and a reopened form starts empty', () => {
      const fixture = rendered([tw]);
      open(fixture, 21);
      fill(fixture, '2026-11-18', null);
      expect(formButton(fixture, '確認已收到並入帳').disabled).toBe(true);
      fill(fixture, '', '7');
      expect(formButton(fixture, '確認已收到並入帳').disabled).toBe(true);
      fill(fixture, '2026-11-18', null);
      expect(formButton(fixture, '確認已收到並入帳').disabled).toBe(false);

      formButton(fixture, '取消').click();
      fixture.detectChanges();
      expect(forms(fixture)).toHaveLength(0);
      expect(fixture.componentInstance.openReceiptId()).toBeNull();

      open(fixture, 21);
      expect(el(fixture).querySelector<HTMLInputElement>('.receipt-form input[aria-label="實際收款日"]')!.value).toBe('');
      expect(formButton(fixture, '確認已收到並入帳').disabled).toBe(true);
      expect(service['confirmDividendReceipt']).not.toHaveBeenCalled();
      fixture.destroy();
    });

    it('keeps one form open: 確認收款 on another row closes the first', () => {
      const fixture = rendered([tw, due]);
      open(fixture, 21);
      fill(fixture, '2026-11-18', '7');
      open(fixture, 13);

      expect(forms(fixture)).toHaveLength(1);
      expect(forms(fixture)[0].previousElementSibling?.getAttribute('data-row-id')).toBe('13');
      expect(forms(fixture)[0].querySelector('.receipt-title')?.textContent?.trim()).toBe('確認實際收款 · 0056 +14,600');
      expect(formButton(fixture, '確認已收到並入帳').disabled).toBe(true);
      fixture.destroy();
    });

    it('submits the date, account and revision (1 for a row without one) once, ignoring a second press and another row while busy', () => {
      const response = new Subject<Dividend>();
      service['confirmDividendReceipt'].mockReturnValue(response);
      const fixture = rendered([tw, noRevision]);
      open(fixture, 31);
      fill(fixture, '2026-11-18', '7');

      formButton(fixture, '確認已收到並入帳').click();
      formButton(fixture, '確認已收到並入帳').click();
      expect(service['confirmDividendReceipt']).toHaveBeenCalledTimes(1);
      expect(service['confirmDividendReceipt']).toHaveBeenCalledWith(31, { receipt_date: '2026-11-18', account_id: 7, revision: 1 });
      fixture.detectChanges();
      expect(fixture.componentInstance.receiptBusy()).toBe(true);
      expect(formButton(fixture, '確認已收到並入帳').disabled).toBe(true);
      open(fixture, 21);
      expect(fixture.componentInstance.openReceiptId()).toBe(31);
      fixture.destroy();
    });

    it('on success closes the form, reloads the page and the filter-wide set, shows 已收款 and drops 有效待收 by 9,600', () => {
      service['confirmDividendReceipt'].mockReturnValue(of(twPaid));
      const fixture = rendered([tw, due]);
      expect(pendingCard(fixture)).toBe('$24,200');
      open(fixture, 21);
      fill(fixture, '2026-11-18', '7');

      formButton(fixture, '確認已收到並入帳').click();
      fixture.detectChanges();
      expect(service['confirmDividendReceipt']).toHaveBeenCalledWith(21, { receipt_date: '2026-11-18', account_id: 7, revision: 4 });
      expect(forms(fixture)).toHaveLength(0);
      expect(fixture.componentInstance.receiptBusy()).toBe(false);
      expect(listCalls).toHaveLength(2);
      expect(summaryCalls).toHaveLength(2);

      respond(listCalls[1], { items: [twPaid, due], total: 2 });
      respond(summaryCalls[1], { items: [twPaid, due], total: 2 });
      fixture.detectChanges();
      expect(lines(el(fixture).querySelector('[data-row-id="21"] .c-status'))).toBe('已收款');
      expect(el(fixture).querySelector('[data-row-id="21"] .c-actions app-btn')).toBeNull();
      expect(pendingCard(fixture)).toBe('$14,600');
      fixture.destroy();
    });

    it('on error closes the form, toasts the server detail (or the fallback), reloads both sets and keeps the row pending', () => {
      service['confirmDividendReceipt']
        .mockReturnValueOnce(throwError(() => ({ status: 409, error: { detail: 'Synthetic stale revision' } })))
        .mockReturnValueOnce(throwError(() => ({ status: 500 })))
        .mockReturnValueOnce(throwError(() => ({ status: 422, error: { detail: [{ loc: ['body', 'receipt_date'], msg: 'Synthetic invalid date' }] } })));
      const fixture = rendered([tw]);
      open(fixture, 21);
      fill(fixture, '2026-11-18', '7');

      formButton(fixture, '確認已收到並入帳').click();
      fixture.detectChanges();
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '收款確認未完成：Synthetic stale revision' }));
      expect(forms(fixture)).toHaveLength(0);
      expect(fixture.componentInstance.receiptBusy()).toBe(false);
      expect(listCalls).toHaveLength(2);
      expect(summaryCalls).toHaveLength(2);
      respond(listCalls[1], { items: [tw], total: 1 });
      respond(summaryCalls[1], { items: [tw], total: 1 });
      fixture.detectChanges();
      expect(lines(el(fixture).querySelector('[data-row-id="21"] .c-status'))).toBe('待收');
      expect(el(fixture).querySelector('[data-row-id="21"] .c-actions app-btn')).not.toBeNull();

      open(fixture, 21);
      fill(fixture, '2026-11-18', '7');
      formButton(fixture, '確認已收到並入帳').click();
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '收款確認未完成：請重新載入後核對' }));
      expect(listCalls).toHaveLength(3);
      expect(summaryCalls).toHaveLength(3);

      // A 422 validation array is not a reason to show: the fallback, never [object Object].
      respond(listCalls[2], { items: [tw], total: 1 });
      respond(summaryCalls[2], { items: [tw], total: 1 });
      fixture.detectChanges();
      open(fixture, 21);
      fill(fixture, '2026-11-18', '7');
      formButton(fixture, '確認已收到並入帳').click();
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '收款確認未完成：請重新載入後核對' }));
      fixture.destroy();
    });

    describe('save feedback', () => {
      const serverError = () => throwError(() => new HttpErrorResponse({ status: 500 }));

      it('a receipt confirmation answered 500 shows 重試, which re-sends the captured body once; a 422 shows none', () => {
        service['confirmDividendReceipt']
          .mockReturnValueOnce(serverError())
          .mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 422 })));
        const fixture = rendered([tw]);
        open(fixture, 21);
        fill(fixture, '2026-11-18', '7');
        formButton(fixture, '確認已收到並入帳').click();
        const body = service['confirmDividendReceipt'].mock.calls[0][1];
        expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '收款確認未完成：請重新載入後核對' }));
        expect(shown()?.action?.label).toBe('重試');

        shown()!.action!.run();
        expect(service['confirmDividendReceipt']).toHaveBeenCalledTimes(2);
        expect(service['confirmDividendReceipt'].mock.calls[1]).toEqual([21, body]);
        expect(shown()?.action).toBeNull();
        fixture.destroy();
      });

      it('a receipt 重試 that succeeds after another row\'s form was opened leaves that form open and reloads', () => {
        service['confirmDividendReceipt']
          .mockReturnValueOnce(serverError())
          .mockReturnValueOnce(of(tw));
        const fixture = rendered([tw, due]);
        open(fixture, 21);
        fill(fixture, '2026-11-18', '7');
        formButton(fixture, '確認已收到並入帳').click();
        fixture.detectChanges();
        expect(forms(fixture)).toHaveLength(0);
        open(fixture, 13);
        expect(fixture.componentInstance.openReceiptId()).toBe(13);
        const loads = listCalls.length;

        shown()!.action!.run();
        fixture.detectChanges();
        expect(fixture.componentInstance.openReceiptId()).toBe(13);
        expect(forms(fixture)).toHaveLength(1);
        expect(listCalls.length).toBeGreaterThan(loads);
        // A confirmed receipt has no 完成 toast of its own; the 失敗 toast is gone.
        expect(shown()).toBeNull();
        fixture.destroy();
      });

      it('with the server down the reload that follows a failed receipt confirmation is silent: the visible toast stays the save\'s 失敗 with 重試', () => {
        service['confirmDividendReceipt'].mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 0 })));
        const fixture = rendered([tw]);
        open(fixture, 21);
        fill(fixture, '2026-11-18', '7');
        formButton(fixture, '確認已收到並入帳').click();
        const failure = shown();
        expect(failure).toEqual(expect.objectContaining({ kind: 'error', text: '收款確認未完成：請重新載入後核對' }));
        expect(failure?.action?.label).toBe('重試');

        listCalls[1].response.error(new HttpErrorResponse({ status: 0 }));
        summaryCalls[1].response.error(new HttpErrorResponse({ status: 0 }));
        fixture.detectChanges();
        expect(shown()).toBe(failure);
        expect(fixture.componentInstance.loading()).toBe(false);
        fixture.destroy();
      });

      it('a receipt 重試 pressed while a fresh confirmation is in flight sends nothing and keeps the toast', () => {
        const pendingAnswer = new Subject<Dividend>();
        service['confirmDividendReceipt']
          .mockReturnValueOnce(serverError())
          .mockReturnValueOnce(pendingAnswer);
        const fixture = rendered([tw]);
        open(fixture, 21);
        fill(fixture, '2026-11-18', '7');
        formButton(fixture, '確認已收到並入帳').click();
        respond(listCalls[1], { items: [tw], total: 1 });
        respond(summaryCalls[1], { items: [tw], total: 1 });
        fixture.detectChanges();
        const retry = shown()!.action!;
        open(fixture, 21);
        fill(fixture, '2026-11-18', '7');
        formButton(fixture, '確認已收到並入帳').click();
        expect(service['confirmDividendReceipt']).toHaveBeenCalledTimes(2);

        retry.run();
        expect(service['confirmDividendReceipt']).toHaveBeenCalledTimes(2);
        expect(shown()?.action?.label).toBe('重試');
        fixture.destroy();
      });

      it('a retried delete answered 404 counts as done: reload and 完成', () => {
        service['deleteDividend'] = vi.fn()
          .mockReturnValueOnce(serverError())
          .mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 404 })));
        const fixture = rendered([due]);
        vi.spyOn(fixture.debugElement.injector.get(ConfirmationService), 'confirm')
          .mockImplementation(options => { options.accept?.(); return fixture.debugElement.injector.get(ConfirmationService); });
        fixture.componentInstance.deleteDividend(due);
        const loads = listCalls.length;

        shown()!.action!.run();
        expect(shown()).toEqual(expect.objectContaining({ kind: 'done', text: '紀錄已刪除' }));
        expect(listCalls.length).toBeGreaterThan(loads);
        fixture.destroy();
      });

      it('a delete answered 404 on the first attempt counts as done too: reload and 完成', () => {
        service['deleteDividend'] = vi.fn().mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 404 })));
        const fixture = rendered([due]);
        vi.spyOn(fixture.debugElement.injector.get(ConfirmationService), 'confirm')
          .mockImplementation(options => { options.accept?.(); return fixture.debugElement.injector.get(ConfirmationService); });
        const loads = listCalls.length;
        fixture.componentInstance.deleteDividend(due);
        expect(shown()).toEqual(expect.objectContaining({ kind: 'done', text: '紀錄已刪除' }));
        expect(listCalls.length).toBeGreaterThan(loads);
        fixture.destroy();
      });

      it('a create answered 500 shows 重試 that re-sends the captured record after the dialog was closed', () => {
        service['createDividend'].mockReturnValueOnce(serverError());
        const fixture = rendered([tw]);
        const component = fixture.componentInstance;
        component.openNew();
        component.newDividend.symbol = '0056';
        component.saveDividend();
        expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '新增失敗，請檢查欄位' }));
        const first = service['createDividend'].mock.calls[0][0];
        component.showDialog.set(false);
        component.newDividend.symbol = '2330';

        shown()!.action!.run();
        expect(service['createDividend']).toHaveBeenCalledTimes(2);
        expect(service['createDividend'].mock.calls[1][0]).toEqual(first);
        expect(first.symbol).toBe('0056');
        fixture.destroy();
      });

      it('an update answered 500 shows 重試 for the same id; a 422 shows none', () => {
        service['updateDividend'] = vi.fn()
          .mockReturnValueOnce(serverError())
          .mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 422 })));
        const fixture = rendered([due]);
        const component = fixture.componentInstance;
        component.editDividend(due);
        component.saveDividend();
        expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '更新失敗，請檢查欄位' }));
        const [id, payload] = service['updateDividend'].mock.calls[0];
        expect(id).toBe(due.id);

        shown()!.action!.run();
        expect(service['updateDividend'].mock.calls[1]).toEqual([id, payload]);
        expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '更新失敗，請檢查欄位', action: null }));
        fixture.destroy();
      });

      it('a delete answered 500 shows 重試 that deletes the same record once', () => {
        service['deleteDividend'] = vi.fn().mockReturnValueOnce(serverError()).mockReturnValueOnce(of({}));
        const fixture = rendered([due]);
        vi.spyOn(fixture.debugElement.injector.get(ConfirmationService), 'confirm')
          .mockImplementation(options => { options.accept?.(); return fixture.debugElement.injector.get(ConfirmationService); });
        fixture.componentInstance.deleteDividend(due);
        expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '刪除失敗，請稍後再試' }));

        shown()!.action!.run();
        expect(service['deleteDividend'].mock.calls).toEqual([[due.id], [due.id]]);
        expect(shown()).toEqual(expect.objectContaining({ kind: 'done', text: '紀錄已刪除' }));
        fixture.destroy();
      });
    });

    it('with 待收 selected keeps the previous list while the set reloads, then drops the row that came back confirmed', () => {
      service['confirmDividendReceipt'].mockReturnValue(of(twPaid));
      const fixture = rendered([tw, due]);
      selectStatus(fixture, '待收');
      expect(rowIds(fixture)).toEqual([21, 13]);
      open(fixture, 21);
      fill(fixture, '2026-11-18', '7');
      formButton(fixture, '確認已收到並入帳').click();
      fixture.detectChanges();

      expect(rowIds(fixture)).toEqual([21, 13]);
      expect(forms(fixture)).toHaveLength(0);
      expect(el(fixture).textContent).toContain('查詢中...');
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 2 筆');

      respond(listCalls[1], { items: [twPaid, due], total: 2 });
      respond(summaryCalls[1], { items: [twPaid, due], total: 2 });
      fixture.detectChanges();
      expect(rowIds(fixture)).toEqual([13]);
      expect(el(fixture).textContent).not.toContain('查詢中...');
      expect(el(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('全部期間 · 共 1 筆');
      expect(pendingCard(fixture)).toBe('$14,600');
      fixture.destroy();
    });

    it('closes the form, clearing its fields, on a filter, sort, status, page or clear change', () => {
      const fixture = rendered([tw, due]);
      const component = fixture.componentInstance;
      const changes: [string, () => void][] = [
        ['source', () => component.onSourceChange('csv')],
        ['sort', () => component.onSortChange('symbol:asc')],
        ['status', () => selectStatus(fixture, '待收')],
        ['page', () => component.onPageChange({ first: 0, rows: 50 })],
        ['clear', () => component.clearFilters()],
      ];
      for (const [name, change] of changes) {
        open(fixture, 21);
        fill(fixture, '2026-11-18', '7');
        expect(forms(fixture), name).toHaveLength(1);
        change();
        fixture.detectChanges();
        expect(forms(fixture), name).toHaveLength(0);
        expect(component.openReceiptId(), name).toBeNull();
        expect(component.receiptDate(), name).toBe('');
        expect(component.receiptAccountId(), name).toBeNull();
        expect(rowIds(fixture), name).toContain(21);
      }
      fixture.destroy();
    });

    it('submits the live row with its reloaded revision', () => {
      service['confirmDividendReceipt'].mockReturnValue(new Subject<Dividend>());
      const fixture = rendered([tw, due]);
      const component = fixture.componentInstance;
      open(fixture, 21);
      fill(fixture, '2026-11-18', '7');
      component.openNew();
      component.saveDividend();
      respond(listCalls[1], { items: [{ ...tw, revision: 6 }, due], total: 2 });
      respond(summaryCalls[1], { items: [{ ...tw, revision: 6 }, due], total: 2 });
      fixture.detectChanges();
      expect(forms(fixture)).toHaveLength(1);
      formButton(fixture, '確認已收到並入帳').click();
      expect(service['confirmDividendReceipt']).toHaveBeenCalledWith(21, { receipt_date: '2026-11-18', account_id: 7, revision: 6 });
      fixture.destroy();
    });

    it('submits nothing and closes the form once its row is no longer pending', () => {
      const gone = rendered([tw, due]);
      open(gone, 13);
      fill(gone, '2026-11-18', '7');
      gone.componentInstance.saveDividend();
      respond(listCalls[1], { items: [tw, { ...due, receipt_status: 'confirmed', receipt_date: '2026-10-20' }], total: 2 });
      gone.detectChanges();
      expect(forms(gone)).toHaveLength(0);
      gone.componentInstance.confirmReceipt();
      expect(service['confirmDividendReceipt']).not.toHaveBeenCalled();
      expect(gone.componentInstance.openReceiptId()).toBeNull();
      gone.destroy();
    });

    it('raises a late accounts failure only while the form is rendered', () => {
      const accountsResponse = new Subject<{ items: typeof accounts }>();
      service['getAccounts'].mockImplementation(() => accountsResponse);
      const fixture = rendered([tw, due]);
      open(fixture, 21);
      fixture.componentInstance.saveDividend();
      respond(listCalls[1], { items: [due], total: 1 });
      fixture.detectChanges();
      expect(forms(fixture)).toHaveLength(0);
      accountsResponse.error(new Error('Synthetic failure'));
      expect(shown()?.text).not.toBe('無法取得收款帳戶');

      service['getAccounts'].mockImplementation(() => throwError(() => new Error('Synthetic failure')));
      open(fixture, 13);
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '無法取得收款帳戶' }));
      fixture.destroy();
    });

    it('focuses 實際收款日 on open and returns focus to the row button on 取消 and after a submit settles, with aria-expanded', () => {
      service['confirmDividendReceipt'].mockReturnValue(throwError(() => ({ error: { detail: 'Synthetic stale revision' } })));
      const fixture = rendered([tw, due]);
      const button = (id: number) => el(fixture).querySelector<HTMLButtonElement>(`[data-row-id="${id}"] .c-actions app-btn button`);
      expect(button(21)?.getAttribute('aria-expanded')).toBe('false');

      open(fixture, 21);
      expect(document.activeElement).toBe(el(fixture).querySelector('.receipt-form input[aria-label="實際收款日"]'));
      expect(button(21)?.getAttribute('aria-expanded')).toBe('true');
      expect(button(13)?.getAttribute('aria-expanded')).toBe('false');

      formButton(fixture, '取消').click();
      fixture.detectChanges();
      expect(document.activeElement).toBe(button(21));
      expect(button(21)?.getAttribute('aria-expanded')).toBe('false');

      open(fixture, 13);
      fill(fixture, '2026-11-18', '7');
      formButton(fixture, '確認已收到並入帳').click();
      fixture.detectChanges();
      expect(forms(fixture)).toHaveLength(0);
      expect(document.activeElement).toBe(button(13));
      fixture.destroy();
    });

    it('cancels the receipt request on destroy: a late response neither throws nor reloads nor toasts', () => {
      try {
        const response = new Subject<Dividend>();
        service['confirmDividendReceipt'].mockReturnValue(response);
        const fixture = rendered([tw]);
        open(fixture, 21);
        fill(fixture, '2026-11-18', '7');
        formButton(fixture, '確認已收到並入帳').click();
        expect(response.observed).toBe(true);
        const calls = service['getDividends'].mock.calls.length;
        clearToast();

        fixture.destroy();
        expect(response.observed).toBe(false);
        expect(() => response.next(twPaid)).not.toThrow();
        expect(() => response.error({ error: { detail: 'Synthetic late failure' } })).not.toThrow();
        expect(service['getDividends'].mock.calls.length).toBe(calls);
        expect(shown()).toBeNull();
      } finally {
        clearToast();
      }
    });

    it('moves no focus once destroyed (取消 after destroy does not throw NG0911)', () => {
      const fixture = rendered([tw]);
      open(fixture, 21);
      const component = fixture.componentInstance;
      fixture.destroy();
      expect(() => component.cancelReceipt()).not.toThrow();
      expect(() => component.openReceipt(tw)).not.toThrow();
    });

    it('toasts 無法取得收款帳戶 when the accounts cannot be loaded, retrying the init load when the form opens', () => {
      try {
        service['getAccounts'].mockImplementation(() => throwError(() => new Error('Synthetic failure')));
        const fixture = rendered([tw]);
        expect(shown()).toBeNull();

        open(fixture, 21);
        expect(service['getAccounts']).toHaveBeenCalledTimes(2);
        expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '無法取得收款帳戶' }));
        expect(Array.from(el(fixture).querySelectorAll('.receipt-form option')).map(o => o.textContent?.trim())).toEqual(['請選擇帳戶']);

        clearToast();
        service['getAccounts'].mockImplementation(() => of({ items: accounts }));
        formButton(fixture, '取消').click();
        open(fixture, 21);
        expect(service['getAccounts']).toHaveBeenCalledTimes(3);
        expect(shown()).toBeNull();
        expect(Array.from(el(fixture).querySelectorAll('.receipt-form option')).map(o => o.textContent?.trim())).toEqual(['請選擇帳戶', '元大交割戶']);
        open(fixture, 21);
        expect(service['getAccounts']).toHaveBeenCalledTimes(3);
        fixture.destroy();
      } finally {
        clearToast();
      }
    });
  });

  describe('修改扣款 inline form', () => {
    const NOTE = '淨額會重新計算';
    const CASH_NOTE = '淨額會重新計算，現金帳的股利入帳也會一併更新';
    const tw: Dividend = { market: 'TW', currency: 'TWD', id: 21, symbol: '00878', amount: 9590, fee: 10, tax: 0, ex_dividend_date: '2026-10-17', receipt_status: 'pending',
      revision: 2, cash_dividend_per_share: 0.48, quantity_at_record_date: 20000 };
    const twPaid: Dividend = { market: 'TW', currency: 'TWD', id: 22, symbol: '0056', amount: 14590, fee: 10, tax: 0, ex_dividend_date: '2026-07-16', receipt_status: 'confirmed',
      receipt_date: '2026-08-12', receipt_account_id: 7, revision: 5 };
    const usd: Dividend = { id: 23, symbol: 'AAPL', amount: 7.8, fee: 0, tax: 0, currency: 'USD', market: 'US', fx_rate_to_twd: '30.80',
      ex_dividend_date: '2026-08-11', receipt_status: 'pending', revision: 1 };
    const unresolved: Dividend = { id: 24, symbol: '2330', amount: 4000, ex_dividend_date: '2026-06-12', receipt_status: 'unresolved' };
    const noRevision: Dividend = { market: 'TW', currency: 'TWD', id: 31, symbol: '0050', amount: 500, fee: 10, tax: 0, ex_dividend_date: '2026-07-16', receipt_status: 'pending' };

    function rendered(rows: Dividend[]): ComponentFixture<PortfolioDividendListComponent> {
      const fixture = create();
      respond(listCalls[0], { items: rows, total: rows.length });
      respond(summaryCalls[0], { items: rows, total: rows.length });
      fixture.detectChanges();
      return fixture;
    }

    function menuFor(fixture: ComponentFixture<PortfolioDividendListComponent>, row: Dividend): string[] {
      const component = fixture.componentInstance;
      vi.spyOn(component.menu, 'toggle').mockImplementation(() => undefined);
      component.menuItems = [];
      component.showMenu(new MouseEvent('click'), row);
      return component.menuItems.map(item => (item.separator ? '—' : item.label ?? ''));
    }

    function openDeductions(fixture: ComponentFixture<PortfolioDividendListComponent>, row: Dividend): void {
      menuFor(fixture, row);
      fixture.componentInstance.menuItems.find(item => item.label === '修改扣款')!.command!({} as never);
      fixture.detectChanges();
    }

    function forms(fixture: ComponentFixture<PortfolioDividendListComponent>): HTMLElement[] {
      return Array.from(el(fixture).querySelectorAll<HTMLElement>('.deductions-form'));
    }

    function receiptForms(fixture: ComponentFixture<PortfolioDividendListComponent>): HTMLElement[] {
      return Array.from(el(fixture).querySelectorAll<HTMLElement>('.receipt-form:not(.deductions-form)'));
    }

    function input(fixture: ComponentFixture<PortfolioDividendListComponent>, label: '匯費' | '補充保費'): HTMLInputElement {
      return el(fixture).querySelector<HTMLInputElement>(`.deductions-form input[aria-label="${label}"]`)!;
    }

    function type(fixture: ComponentFixture<PortfolioDividendListComponent>, label: '匯費' | '補充保費', value: string): void {
      const field = input(fixture, label);
      field.value = value;
      field.dispatchEvent(new Event('input'));
      fixture.detectChanges();
    }

    function button(fixture: ComponentFixture<PortfolioDividendListComponent>, label: string): HTMLButtonElement {
      return Array.from(el(fixture).querySelectorAll<HTMLButtonElement>('.deductions-form button')).find(b => b.textContent?.trim() === label)!;
    }

    function rowAction(fixture: ComponentFixture<PortfolioDividendListComponent>, id: number): HTMLButtonElement | null {
      return el(fixture).querySelector<HTMLButtonElement>(`[data-row-id="${id}"] button.row-action`);
    }

    it('menus: pending TW 編輯 / 修改扣款 / 刪除; confirmed TW 修改扣款 only; pending foreign 編輯 / 刪除; legacy and unresolved the info toast', () => {
      const fixture = rendered([tw, twPaid, usd, legacy, unresolved]);

      expect(menuFor(fixture, tw)).toEqual(['編輯', '修改扣款', '—', '刪除']);
      expect(menuFor(fixture, twPaid)).toEqual(['修改扣款']);
      expect(menuFor(fixture, usd)).toEqual(['編輯', '—', '刪除']);
      expect(shown()).toBeNull();

      for (const row of [legacy, unresolved]) {
        clearToast();
        expect(menuFor(fixture, row)).toEqual([]);
        expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '需人工釐清，不可直接改寫已收款或舊資料' }));
      }
      fixture.destroy();
    });

    it('requires an exact TW market and TWD currency: a row missing either gets no 修改扣款', () => {
      const pendingNoMarket: Dividend = { ...tw, id: 41, market: undefined };
      const pendingNoCurrency: Dividend = { ...tw, id: 42, currency: undefined };
      const confirmedNoMarket: Dividend = { ...twPaid, id: 43, market: undefined };
      const fixture = rendered([pendingNoMarket, pendingNoCurrency, confirmedNoMarket]);

      expect(menuFor(fixture, pendingNoMarket)).toEqual(['編輯', '—', '刪除']);
      expect(menuFor(fixture, pendingNoCurrency)).toEqual(['編輯', '—', '刪除']);
      expect(shown()).toBeNull();
      expect(menuFor(fixture, confirmedNoMarket)).toEqual([]);
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '需人工釐清，不可直接改寫已收款或舊資料' }));
      fixture.componentInstance.openDeductions(pendingNoMarket);
      expect(fixture.componentInstance.openDeductionsId()).toBeNull();
      fixture.destroy();
    });

    it('a confirmed row with zero net gets the info toast, not 修改扣款 (it has no cash leg to update)', () => {
      const zeroNet: Dividend = { ...twPaid, id: 44, amount: '0.0000' as never, stock_dividend_shares: 100 };
      const fixture = rendered([zeroNet]);

      expect(menuFor(fixture, zeroNet)).toEqual([]);
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '需人工釐清，不可直接改寫已收款或舊資料' }));
      fixture.componentInstance.openDeductions(zeroNet);
      expect(fixture.componentInstance.openDeductionsId()).toBeNull();
      fixture.destroy();
    });

    it('sends the revision captured when the form opened, even after a reload bumped it', () => {
      service['updateDividendDeductions'] = vi.fn(() => new Subject<Dividend>());
      const fixture = rendered([tw]);
      const component = fixture.componentInstance;
      openDeductions(fixture, tw);
      type(fixture, '匯費', '0');

      component.openNew();
      component.saveDividend();
      respond(listCalls[1], { items: [{ ...tw, revision: 3 }], total: 1 });
      respond(summaryCalls[1], { items: [{ ...tw, revision: 3 }], total: 1 });
      fixture.detectChanges();
      expect(forms(fixture)).toHaveLength(1);

      button(fixture, '儲存').click();
      expect(service['updateDividendDeductions']).toHaveBeenCalledWith(21, { fee: 0, tax: 0, revision: 2 });
      fixture.destroy();
    });

    it('編輯 and 刪除 from the menu close an open inline form', () => {
      const fixture = rendered([tw, twPaid]);
      const component = fixture.componentInstance;
      for (const label of ['編輯', '刪除']) {
        openDeductions(fixture, tw);
        expect(forms(fixture), label).toHaveLength(1);
        menuFor(fixture, tw);
        component.menuItems.find(item => item.label === label)!.command!({} as never);
        fixture.detectChanges();
        expect(forms(fixture), label).toHaveLength(0);
        expect(component.openDeductionsId(), label).toBeNull();

        component.openReceipt(tw);
        fixture.detectChanges();
        expect(receiptForms(fixture), label).toHaveLength(1);
        menuFor(fixture, tw);
        component.menuItems.find(item => item.label === label)!.command!({} as never);
        fixture.detectChanges();
        expect(receiptForms(fixture), label).toHaveLength(0);
        component.showDialog.set(false);
      }
      fixture.destroy();
    });

    it('renders one form under the pending row: title, prefilled 匯費 / 補充保費, step 0.01, the note, 取消 / 儲存', () => {
      const fixture = rendered([tw, twPaid]);
      openDeductions(fixture, tw);

      const [form] = forms(fixture);
      expect(forms(fixture)).toHaveLength(1);
      expect(form.classList).toContain('receipt-form');
      expect(form.previousElementSibling?.getAttribute('data-row-id')).toBe('21');
      expect(form.querySelector('.receipt-title')?.textContent?.trim()).toBe('修改扣款 · 國泰永續高股息 +9,590');
      expect(form.getAttribute('aria-label')).toBe('修改扣款 · 國泰永續高股息 +9,590');
      const labels = Array.from(form.querySelectorAll('.receipt-fields label')).map(label => label.firstChild?.textContent?.trim());
      expect(labels).toEqual(['匯費', '補充保費']);
      for (const label of ['匯費', '補充保費'] as const) {
        const field = input(fixture, label);
        expect(field.getAttribute('type')).toBe('number');
        expect(field.getAttribute('min')).toBe('0');
        expect(field.getAttribute('step')).toBe('0.01');
      }
      expect(input(fixture, '匯費').value).toBe('10');
      expect(input(fixture, '補充保費').value).toBe('0');
      expect(form.querySelector('.deductions-note')?.textContent?.trim()).toBe(NOTE);
      expect(Array.from(form.querySelectorAll('app-btn button')).map(b => b.textContent?.trim())).toEqual(['取消', '儲存']);
      expect(button(fixture, '儲存').disabled).toBe(false);
      fixture.destroy();
    });

    it('a confirmed row adds the cash sentence to the note and prefills from the row (string decimals too)', () => {
      const served: Dividend = { ...twPaid, fee: '10.00' as never, tax: '202.50' as never };
      const fixture = rendered([served]);
      openDeductions(fixture, served);

      expect(forms(fixture)[0].querySelector('.deductions-note')?.textContent?.trim()).toBe(CASH_NOTE);
      expect(input(fixture, '匯費').value).toBe('10');
      expect(input(fixture, '補充保費').value).toBe('202.5');
      fixture.destroy();
    });

    it('disables 儲存 when a field is empty, negative or has more than 2 decimal places, and while busy', () => {
      service['updateDividendDeductions'] = vi.fn(() => new Subject<Dividend>());
      const fixture = rendered([tw]);
      openDeductions(fixture, tw);

      type(fixture, '匯費', '');
      expect(button(fixture, '儲存').disabled).toBe(true);
      type(fixture, '匯費', '-1');
      expect(button(fixture, '儲存').disabled).toBe(true);
      type(fixture, '匯費', '0');
      type(fixture, '補充保費', '');
      expect(button(fixture, '儲存').disabled).toBe(true);
      type(fixture, '補充保費', '-0.01');
      expect(button(fixture, '儲存').disabled).toBe(true);
      type(fixture, '補充保費', '0');
      expect(button(fixture, '儲存').disabled).toBe(false);
      type(fixture, '匯費', '0.005');
      expect(button(fixture, '儲存').disabled).toBe(true);
      type(fixture, '匯費', '1e1');
      expect(button(fixture, '儲存').disabled).toBe(true);
      type(fixture, '匯費', '0.01');
      expect(button(fixture, '儲存').disabled).toBe(false);

      button(fixture, '儲存').click();
      button(fixture, '儲存').click();
      fixture.detectChanges();
      expect(service['updateDividendDeductions']).toHaveBeenCalledTimes(1);
      expect(service['updateDividendDeductions']).toHaveBeenCalledWith(21, { fee: 0.01, tax: 0, revision: 2 });
      expect(fixture.componentInstance.deductionsBusy()).toBe(true);
      expect(button(fixture, '儲存').disabled).toBe(true);
      fixture.destroy();
    });

    it('submits { fee, tax, revision } and on success closes the form and reloads both sets', () => {
      service['updateDividendDeductions'] = vi.fn(() => of({ ...tw, fee: 0, amount: 9600, revision: 3 }));
      const fixture = rendered([tw]);
      openDeductions(fixture, tw);
      type(fixture, '匯費', '0');

      button(fixture, '儲存').click();
      fixture.detectChanges();
      expect(service['updateDividendDeductions']).toHaveBeenCalledWith(21, { fee: 0, tax: 0, revision: 2 });
      expect(forms(fixture)).toHaveLength(0);
      expect(fixture.componentInstance.openDeductionsId()).toBeNull();
      expect(fixture.componentInstance.deductionsBusy()).toBe(false);
      expect(listCalls).toHaveLength(2);
      expect(summaryCalls).toHaveLength(2);
      fixture.destroy();
    });

    it('sends revision 1 for a row without one', () => {
      service['updateDividendDeductions'] = vi.fn(() => of(noRevision));
      const fixture = rendered([noRevision]);
      openDeductions(fixture, noRevision);
      type(fixture, '補充保費', '12.5');

      button(fixture, '儲存').click();
      expect(service['updateDividendDeductions']).toHaveBeenCalledWith(31, { fee: 10, tax: 12.5, revision: 1 });
      fixture.destroy();
    });

    it('with the server down the reload that follows a failed deductions update is silent: the visible toast stays the save\'s 失敗 with 重試', () => {
      service['updateDividendDeductions'] = vi.fn().mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 0 })));
      const fixture = rendered([tw]);
      openDeductions(fixture, tw);
      button(fixture, '儲存').click();
      const failure = shown();
      expect(failure).toEqual(expect.objectContaining({ kind: 'error', text: '扣款更新未完成：請重新載入後核對' }));
      expect(failure?.action?.label).toBe('重試');

      listCalls[1].response.error(new HttpErrorResponse({ status: 0 }));
      summaryCalls[1].response.error(new HttpErrorResponse({ status: 0 }));
      fixture.detectChanges();
      expect(shown()).toBe(failure);
      fixture.destroy();
    });

    it('on error closes the form, reloads both sets and toasts 扣款更新未完成 with the server message, a string detail, or the fallback', () => {
      service['updateDividendDeductions'] = vi.fn()
        .mockReturnValueOnce(throwError(() => ({ status: 409, error: { code: 409, message: 'entitlement changed; reload before editing', trace_id: null } })))
        .mockReturnValueOnce(throwError(() => ({ status: 409, error: { detail: 'Synthetic string detail' } })))
        .mockReturnValueOnce(throwError(() => ({ status: 422, error: { detail: [{ loc: ['body', 'fee'], msg: 'Synthetic invalid fee' }] } })));
      const fixture = rendered([tw]);
      const attempt = (call: number) => {
        respond(listCalls[call], { items: [tw], total: 1 });
        respond(summaryCalls[call], { items: [tw], total: 1 });
        fixture.detectChanges();
        openDeductions(fixture, tw);
        button(fixture, '儲存').click();
        fixture.detectChanges();
      };

      openDeductions(fixture, tw);
      button(fixture, '儲存').click();
      fixture.detectChanges();
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '扣款更新未完成：entitlement changed; reload before editing' }));
      expect(forms(fixture)).toHaveLength(0);
      expect(fixture.componentInstance.deductionsBusy()).toBe(false);
      expect(listCalls).toHaveLength(2);
      expect(summaryCalls).toHaveLength(2);

      attempt(1);
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '扣款更新未完成：Synthetic string detail' }));
      attempt(2);
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '扣款更新未完成：請重新載入後核對' }));
      fixture.destroy();
    });

    it('the 收款確認 toast shows the served `message` and falls back on a pydantic detail array', () => {
      service['confirmDividendReceipt']
        .mockReturnValueOnce(throwError(() => ({ status: 409, error: { code: 409, message: 'Synthetic served message', trace_id: null } })))
        .mockReturnValueOnce(throwError(() => ({ status: 422, error: { detail: [{ loc: ['body', 'receipt_date'], msg: 'Synthetic invalid date' }] } })));
      const fixture = rendered([tw]);
      const confirmOnce = () => {
        el(fixture).querySelector<HTMLButtonElement>('[data-row-id="21"] .c-actions app-btn button')!.click();
        fixture.detectChanges();
        const date = el(fixture).querySelector<HTMLInputElement>('.receipt-form input[aria-label="實際收款日"]')!;
        date.value = '2026-10-20';
        date.dispatchEvent(new Event('input'));
        const select = el(fixture).querySelector<HTMLSelectElement>('.receipt-form select[aria-label="收款帳戶"]')!;
        select.value = '7';
        select.dispatchEvent(new Event('change'));
        fixture.detectChanges();
        Array.from(el(fixture).querySelectorAll<HTMLButtonElement>('.receipt-form button')).find(b => b.textContent?.trim() === '確認已收到並入帳')!.click();
        fixture.detectChanges();
      };

      confirmOnce();
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '收款確認未完成：Synthetic served message' }));
      respond(listCalls[1], { items: [tw], total: 1 });
      respond(summaryCalls[1], { items: [tw], total: 1 });
      fixture.detectChanges();
      confirmOnce();
      expect(shown()).toEqual(expect.objectContaining({ kind: 'error', text: '收款確認未完成：請重新載入後核對' }));
      fixture.destroy();
    });

    it('opening 修改扣款 closes an open 確認收款 form and vice versa', () => {
      const fixture = rendered([tw, twPaid]);
      el(fixture).querySelector<HTMLButtonElement>('[data-row-id="21"] .c-actions app-btn button')!.click();
      fixture.detectChanges();
      expect(receiptForms(fixture)).toHaveLength(1);

      openDeductions(fixture, twPaid);
      expect(receiptForms(fixture)).toHaveLength(0);
      expect(fixture.componentInstance.openReceiptId()).toBeNull();
      expect(forms(fixture)).toHaveLength(1);
      expect(forms(fixture)[0].previousElementSibling?.getAttribute('data-row-id')).toBe('22');

      el(fixture).querySelector<HTMLButtonElement>('[data-row-id="21"] .c-actions app-btn button')!.click();
      fixture.detectChanges();
      expect(forms(fixture)).toHaveLength(0);
      expect(fixture.componentInstance.openDeductionsId()).toBeNull();
      expect(receiptForms(fixture)).toHaveLength(1);
      fixture.destroy();
    });

    it('ignores opens while the 修改扣款 submit is busy', () => {
      service['updateDividendDeductions'] = vi.fn(() => new Subject<Dividend>());
      service['confirmDividendReceipt'].mockReturnValue(new Subject<Dividend>());
      const fixture = rendered([tw, twPaid]);
      const component = fixture.componentInstance;

      openDeductions(fixture, tw);
      button(fixture, '儲存').click();
      fixture.detectChanges();
      expect(component.deductionsBusy()).toBe(true);
      component.openDeductions(twPaid);
      component.openReceipt(tw);
      expect(component.openDeductionsId()).toBe(21);
      expect(component.openReceiptId()).toBeNull();
      fixture.destroy();
    });

    it('ignores 修改扣款 opens while a receipt confirmation is busy', () => {
      service['confirmDividendReceipt'].mockReturnValue(new Subject<Dividend>());
      const fixture = rendered([tw, twPaid]);
      const component = fixture.componentInstance;
      component.openReceipt(tw);
      component.receiptDate.set('2026-10-20');
      component.receiptAccountId.set(7);
      component.confirmReceipt();
      expect(component.receiptBusy()).toBe(true);

      component.openDeductions(twPaid);
      expect(component.openDeductionsId()).toBeNull();
      expect(component.openReceiptId()).toBe(21);
      fixture.destroy();
    });

    it('closes on a filter, sort, status, page or clear change', () => {
      const fixture = rendered([tw, twPaid]);
      const component = fixture.componentInstance;
      const changes: [string, () => void][] = [
        ['source', () => component.onSourceChange('csv')],
        ['sort', () => component.onSortChange('symbol:asc')],
        ['status', () => selectStatus(fixture, '待收')],
        ['page', () => component.onPageChange({ first: 0, rows: 50 })],
        ['clear', () => component.clearFilters()],
      ];
      for (const [name, change] of changes) {
        openDeductions(fixture, tw);
        expect(forms(fixture), name).toHaveLength(1);
        change();
        fixture.detectChanges();
        expect(forms(fixture), name).toHaveLength(0);
        expect(component.openDeductionsId(), name).toBeNull();
      }
      fixture.destroy();
    });

    it('focuses 匯費 on open and the row ⋯ button on 取消 and after a settled submit', () => {
      service['updateDividendDeductions'] = vi.fn(() => throwError(() => ({ status: 409, error: { message: 'Synthetic conflict' } })));
      const fixture = rendered([tw, twPaid]);

      openDeductions(fixture, tw);
      expect(document.activeElement).toBe(input(fixture, '匯費'));
      button(fixture, '取消').click();
      fixture.detectChanges();
      expect(forms(fixture)).toHaveLength(0);
      expect(document.activeElement).toBe(rowAction(fixture, 21));

      openDeductions(fixture, twPaid);
      expect(document.activeElement).toBe(input(fixture, '匯費'));
      button(fixture, '儲存').click();
      fixture.detectChanges();
      expect(forms(fixture)).toHaveLength(0);
      expect(document.activeElement).toBe(rowAction(fixture, 22));
      fixture.destroy();
    });

    it('cancels the request on destroy: a late response neither throws nor reloads nor toasts', () => {
      try {
        const response = new Subject<Dividend>();
        service['updateDividendDeductions'] = vi.fn(() => response);
        const fixture = rendered([tw]);
        const component = fixture.componentInstance;
        openDeductions(fixture, tw);
        button(fixture, '儲存').click();
        expect(response.observed).toBe(true);
        const calls = service['getDividends'].mock.calls.length;
        clearToast();

        fixture.destroy();
        expect(response.observed).toBe(false);
        expect(() => response.error({ error: { message: 'Synthetic late failure' } })).not.toThrow();
        expect(service['getDividends'].mock.calls.length).toBe(calls);
        expect(shown()).toBeNull();
        expect(() => component.cancelDeductions()).not.toThrow();
      } finally {
        clearToast();
      }
    });

    it('stacks the fields under the row in the compact phone list via .receipt-fields', () => {
      TestBed.inject(LayoutModeService).set('phone');
      const fixture = rendered([twPaid]);
      openDeductions(fixture, twPaid);

      const form = el(fixture).querySelector('.div-list.compact .deductions-form');
      expect(form?.previousElementSibling?.getAttribute('data-row-id')).toBe('22');
      expect(form?.querySelector('.receipt-fields input[aria-label="匯費"]')).not.toBeNull();
      expect(form?.querySelector('.receipt-fields input[aria-label="補充保費"]')).not.toBeNull();
      fixture.destroy();
    });
  });

  describe('phone and sheet widths', () => {
    it('shows only the 已確認收款 and 有效待收 cards', () => {
      TestBed.inject(LayoutModeService).set('phone');
      const fixture = create();
      respond(summaryCalls[0], { items: [confirmed, legacy, due], total: 3 });
      fixture.detectChanges();
      expect(cards(fixture).map(card => card.querySelector('.label')?.textContent?.trim())).toEqual(['已確認收款', '有效待收']);
      fixture.destroy();
    });

    it('collapses rows: square, name + tag, per-share line, the amount with the 除息 / 發放 line beneath, no column heads', () => {
      TestBed.inject(LayoutModeService).set('phone');
      const fixture = create();
      const tw: Dividend = { ...due, id: 21, symbol: '00878', amount: 9600, cash_dividend_per_share: 0.48, quantity_at_record_date: 20000, payment_date: '2026-11-18' };
      const paid: Dividend = { ...confirmed, id: 25, ex_dividend_date: '2026-07-16', receipt_date: '2026-08-12' };
      respond(listCalls[0], { items: [tw, paid], total: 2 });
      fixture.detectChanges();
      const row = el(fixture).querySelector('[data-row-id="21"]')!;
      const text = (selector: string) => lines(row.querySelector(selector));

      expect(el(fixture).querySelector('.div-list.compact')).not.toBeNull();
      expect(el(fixture).querySelector('.div-head')).toBeNull();
      expect(row.querySelector('.div-square')).not.toBeNull();
      expect(text('.name-line')).toBe('國泰永續高股息 00878 待收');
      expect(text('.c-stock .sub')).toBe('0.48 × 20,000');
      expect(text('.c-net')).toBe('+9,600 除息 2026/10/17 · 預定 11/18');
      expect(lines(el(fixture).querySelector('[data-row-id="25"] .c-net'))).toBe('+37,578 除息 2026/07/16 · 收款 08/12');
      expect(row.querySelector('.c-ex')).toBeNull();
      expect(row.querySelector('.c-pay')).toBeNull();
      expect(row.querySelector('.c-status')).toBeNull();
      fixture.destroy();
    });

    it('gives a long compact name the line: the status tag wraps beneath it, the amount takes at most 45 %', () => {
      TestBed.inject(LayoutModeService).set('phone');
      service['getSymbolNames'].mockReturnValue(of({ '00631L': '元大台灣50正2' }));
      const fixture = create();
      respond(listCalls[0], { items: [{ ...due, id: 31, symbol: '00631L' }], total: 1 });
      fixture.detectChanges();
      const row = el(fixture).querySelector('[data-row-id="31"]')!;

      expect(lines(row.querySelector('.name-line'))).toBe('元大台灣50正2 00631L 待收');
      const name = getComputedStyle(row.querySelector('.primary-name')!);
      expect(name.flexBasis).toBe('100%'); // the component stylesheet is applied
      expect(name.flexGrow).toBe('1');
      expect(name.flexShrink).toBe('1');
      expect(getComputedStyle(row.querySelector('.c-net')!).maxWidth).toBe('45%');
      expect(getComputedStyle(row.querySelector('.name-line app-tag')!).flex).toMatch(/^0 0 auto|^none$/);
      fixture.destroy();
    });

    it('collapses rows at sheet width too, keeping all four cards', () => {
      TestBed.inject(LayoutModeService).set('sheet');
      const fixture = create();
      respond(listCalls[0], { items: [due], total: 1 });
      respond(summaryCalls[0], { items: [confirmed, legacy, due], total: 3 });
      fixture.detectChanges();
      const row = el(fixture).querySelector('[data-row-id="13"]')!;

      expect(el(fixture).querySelector('.div-list.compact')).not.toBeNull();
      expect(el(fixture).querySelector('.div-head')).toBeNull();
      expect(row.querySelector('.name-line app-tag')?.textContent?.trim()).toBe('待收');
      expect(row.querySelector('.c-ex')).toBeNull();
      expect(row.querySelector('.c-status')).toBeNull();
      expect(cards(fixture).map(card => card.querySelector('.label')?.textContent?.trim())).toEqual(['已確認收款', '有效待收', '舊資料帳面', '已記錄股利']);
      fixture.destroy();
    });

    it('keeps the column grid at panes width', () => {
      TestBed.inject(LayoutModeService).set('panes');
      const fixture = create();
      respond(listCalls[0], { items: [due], total: 1 });
      respond(summaryCalls[0], { items: [confirmed, legacy, due], total: 3 });
      fixture.detectChanges();
      const row = el(fixture).querySelector('[data-row-id="13"]')!;

      expect(el(fixture).querySelector('.div-list.compact')).toBeNull();
      expect(el(fixture).querySelector('.div-head')).not.toBeNull();
      expect(row.querySelector('.name-line app-tag')).toBeNull();
      expect(row.querySelector('.c-ex')).not.toBeNull();
      expect(row.querySelector('.c-status app-tag')?.textContent?.trim()).toBe('待收');
      expect(cards(fixture)).toHaveLength(4);
      fixture.destroy();
    });

    it('keeps the receipt form fields under the row in the compact list', () => {
      TestBed.inject(LayoutModeService).set('phone');
      const fixture = create();
      respond(listCalls[0], { items: [due], total: 1 });
      fixture.detectChanges();
      el(fixture).querySelector<HTMLButtonElement>('[data-row-id="13"] .c-actions app-btn button')!.click();
      fixture.detectChanges();

      const form = el(fixture).querySelector('.div-list.compact .receipt-form');
      expect(form?.previousElementSibling?.getAttribute('data-row-id')).toBe('13');
      expect(form?.querySelector('input[type="date"][aria-label="實際收款日"]')).not.toBeNull();
      expect(form?.querySelector('select[aria-label="收款帳戶"]')).not.toBeNull();
      expect(Array.from(form!.querySelectorAll('app-btn button')).map(b => b.textContent?.trim())).toEqual(['取消', '確認已收到並入帳']);
      fixture.destroy();
    });
  });

  describe('foreign dividend match lines', () => {
    function matchLine(overrides: Partial<DividendMatchLine>): DividendMatchLine {
      return {
        state: 'matched',
        counted: true,
        rate_source: 'broker',
        broker: 'FIRSTRADE',
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        day: '2026-04-20',
        paid_date: '2026-04-20',
        ex_date: '2026-04-10',
        amount: '8.77',
        estimate: '10.00',
        gross: '10.00',
        tax: '1.23',
        net: '8.77',
        ...overrides,
      };
    }

    function renderMatch(rows: Dividend[]): ComponentFixture<PortfolioDividendListComponent> {
      const fixture = create();
      respond(listCalls[0], { items: rows, total: rows.length });
      respond(summaryCalls[0], { items: rows, total: rows.length });
      fixture.detectChanges();
      return fixture;
    }

    it('renders matched TWD net on top with native, rate, tax, gross and 已對上 tag without 舊資料 · 未核實', () => {
      const row: Dividend = {
        id: 701,
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        amount: 100,
        fx_rate_to_twd: '31.20',
        ex_dividend_date: '2026-04-10',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({
          gross: '100.00',
          tax: '30.00',
          net: '70.00',
          amount: '70.00',
          broker_currency: 'USD',
          fx_rate_to_twd: '32',
          amount_twd: '2240.00',
        })],
      };
      const fixture = renderMatch([row]);
      const node = el(fixture).querySelector('[data-row-id="701"]')!;

      expect(node.textContent).not.toContain('舊資料 · 未核實');
      expect(node.querySelector('.c-net .net')?.textContent?.trim()).toBe('+2,240');
      const detail = node.querySelector('.c-net .match-detail')!;
      expect(detail.textContent?.trim()).toBe('70.00 USD · 匯率 32.00 · 扣稅 30.00 · 稅前 100.00 USD');
      expect(detail.getAttribute('aria-label')).toBe('70.00 USD · 匯率 32.00 · 扣稅 30.00 · 稅前 100.00 USD');
      const parts = Array.from(detail.querySelectorAll('.match-detail-part'));
      expect(parts.map(part => part.textContent?.trim())).toEqual(['70.00 USD', '匯率 32.00', '扣稅 30.00', '稅前 100.00 USD']);
      for (const part of parts) expect(getComputedStyle(part).whiteSpace).toBe('nowrap');
      expect(node.querySelector('.c-status app-tag')?.textContent?.trim()).toBe('已對上');
      expect(node.querySelector('.c-pay')?.textContent?.trim()).toBe('入帳 04/20');
      expect(node.querySelector('.c-stock .match-broker')?.textContent?.trim()).toBe('Firstrade');
      expect(node.querySelector('button.row-action')).toBeNull();
      fixture.destroy();
    });

    it('renders a GBp estimate matched by a GBP broker row with TWD main, GBP broker_currency caption, and hides zero tax', () => {
      const gbpWithTax: Dividend = {
        id: 711,
        symbol: 'ZZE',
        market: 'LSE',
        currency: 'GBp',
        amount: 1250,
        cash_dividend_per_share: 12.5,
        quantity_at_record_date: 100,
        ex_dividend_date: '2026-04-10',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({
          state: 'matched',
          counted: true,
          broker: 'IB',
          symbol: 'ZZE',
          market: 'LSE',
          currency: 'GBp',
          broker_currency: 'GBP',
          fx_rate_to_twd: '41',
          amount_twd: '435.42',
          estimate: '1250',
          gross: '12.50',
          tax: '1.88',
          net: '10.62',
          amount: '1062.00',
          paid_date: '2026-04-28',
        })],
      };
      const gbpZeroTax: Dividend = {
        id: 712,
        symbol: 'ZZF',
        market: 'LSE',
        currency: 'GBp',
        amount: 1250,
        ex_dividend_date: '2026-05-10',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({
          state: 'matched',
          counted: true,
          broker: 'IB',
          symbol: 'ZZF',
          market: 'LSE',
          currency: 'GBp',
          broker_currency: 'GBP',
          fx_rate_to_twd: '41',
          amount_twd: '512.50',
          estimate: '1250',
          gross: '12.50',
          tax: '0.00',
          net: '12.50',
          amount: '1250.00',
          paid_date: '2026-05-22',
        })],
      };
      const fixture = renderMatch([gbpWithTax, gbpZeroTax]);

      const withTaxNode = el(fixture).querySelector('[data-row-id="711"]')!;
      expect(withTaxNode.querySelector('.c-net .net')?.textContent?.trim()).toBe('+435');
      expect(withTaxNode.querySelector('.c-net .match-detail')?.textContent?.trim())
        .toBe('10.62 GBP · 匯率 41.00 · 扣稅 1.88 · 稅前 12.50 GBP');
      expect(withTaxNode.querySelector('.c-net')?.textContent).not.toContain('GBp');
      expect(withTaxNode.querySelector('.c-status app-tag')?.textContent?.trim()).toBe('已對上');

      const zeroTaxNode = el(fixture).querySelector('[data-row-id="712"]')!;
      expect(zeroTaxNode.querySelector('.c-net .net')?.textContent?.trim()).toBe('+513');
      expect(zeroTaxNode.querySelector('.c-net .match-detail')?.textContent?.trim()).toBe('12.50 GBP · 匯率 41.00');
      expect(zeroTaxNode.textContent).not.toContain('扣稅');
      expect(zeroTaxNode.textContent).not.toContain('稅前');
      fixture.destroy();
    });

    it('keeps native amount as main without multiplying when amount_twd is null and marks uncounted lines 未計入', () => {
      const row: Dividend = {
        id: 713,
        symbol: 'ZZG',
        market: 'US',
        currency: 'USD',
        amount: 10,
        ex_dividend_date: '2026-04-10',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({
          state: 'matched',
          counted: false,
          rate_source: 'none',
          symbol: 'ZZG',
          gross: '10.00',
          tax: '1.23',
          net: '8.77',
          amount: '8.77',
          broker_currency: 'USD',
          fx_rate_to_twd: null,
          amount_twd: null,
        })],
      };
      const fixture = renderMatch([row]);
      const node = el(fixture).querySelector('[data-row-id="713"]')!;

      expect(node.querySelector('.c-net .net')?.textContent?.trim()).toBe('8.77 USD');
      expect(node.querySelector('.c-net .net')?.classList).toContain('muted');
      expect(node.querySelector('.c-net .match-detail')?.textContent?.trim()).toBe('扣稅 1.23 · 稅前 10.00 USD · 未計入');
      expect(node.querySelector('.c-status app-tag')?.textContent?.trim()).toBe('已對上');
      fixture.destroy();
    });

    it('renders zero-tax match lines with no tax text and omits the ⋯ button only on rows with match lines', () => {
      const foreignWithMatch: Dividend = {
        id: 714,
        symbol: 'ZZH',
        market: 'US',
        currency: 'USD',
        amount: 9,
        ex_dividend_date: '2026-04-10',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({ symbol: 'ZZH', gross: '9.00', tax: '0.00', net: '9.00', amount: '9.00' })],
      };
      const foreignWithoutMatch: Dividend = {
        id: 715,
        symbol: 'ZZI',
        market: 'US',
        currency: 'USD',
        amount: 5,
        ex_dividend_date: '2026-04-12',
        receipt_status: 'legacy_unknown',
      };
      const fixture = renderMatch([foreignWithMatch, foreignWithoutMatch]);

      const withMatch = el(fixture).querySelector('[data-row-id="714"]')!;
      expect(withMatch.querySelector('.c-net .net')?.textContent?.trim()).toBe('+9.00 USD');
      expect(withMatch.textContent).not.toContain('扣稅');
      expect(withMatch.querySelector('button.row-action')).toBeNull();

      const withoutMatch = el(fixture).querySelector('[data-row-id="715"]')!;
      expect(withoutMatch.querySelector('button.row-action')).not.toBeNull();
      fixture.destroy();
    });

    it('renders estimated, overdue, and ambiguous lines with pre-tax labels and Chinese reason text', () => {
      const estRow: Dividend = {
        id: 702,
        symbol: 'ZZB',
        market: 'US',
        currency: 'USD',
        amount: 12,
        ex_dividend_date: '2026-05-05',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({ state: 'estimated', broker: 'SCHWAB', symbol: 'ZZB', estimate: '12.00', amount: '12.00', gross: null, tax: null, net: null, paid_date: null })],
      };
      const overRow: Dividend = {
        id: 703,
        symbol: 'ZZC',
        market: 'US',
        currency: 'USD',
        amount: 6.5,
        ex_dividend_date: '2026-02-01',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({ state: 'overdue', broker: 'IB', symbol: 'ZZC', estimate: '6.50', amount: '6.50', gross: null, tax: null, net: null, paid_date: null })],
      };
      const ambRow: Dividend = {
        id: 704,
        symbol: 'ZZD',
        market: 'US',
        currency: 'USD',
        amount: 15,
        ex_dividend_date: '2026-03-01',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({ state: 'ambiguous', reason: 'amount_mismatch', counted: false, broker: 'FIRSTRADE', symbol: 'ZZD', estimate: '15.00', amount: '15.00', gross: null, tax: null, net: null, paid_date: null })],
      };
      const fixture = renderMatch([estRow, overRow, ambRow]);

      const est = el(fixture).querySelector('[data-row-id="702"]')!;
      expect(est.querySelector('.c-net .net')?.textContent?.trim()).toBe('+12.00 USD');
      expect(est.querySelector('.c-net .match-detail')?.textContent).toContain('稅前估算');
      expect(est.querySelector('.c-status app-tag')?.textContent?.trim()).toBe('估算中');
      expect(est.textContent).not.toContain('舊資料 · 未核實');

      const over = el(fixture).querySelector('[data-row-id="703"]')!;
      expect(over.querySelector('.c-net .net')?.textContent?.trim()).toBe('+6.50 USD');
      expect(over.querySelector('.c-net .match-detail')?.textContent).toContain('稅前估算');
      expect(over.querySelector('.c-status app-tag')?.textContent?.trim()).toBe('逾期');

      const amb = el(fixture).querySelector('[data-row-id="704"]')!;
      expect(amb.querySelector('.c-status app-tag')?.textContent?.trim()).toBe('待確認');
      expect(amb.querySelector('.c-status .match-reason')?.textContent?.trim()).toBe('入帳金額與估算差距過大');
      fixture.destroy();
    });

    it('renders each broker line separately without blending for a multi-broker dividend and leaves Taiwan rows unchanged', () => {
      const multiRow: Dividend = {
        id: 705,
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        amount: 30,
        ex_dividend_date: '2026-06-10',
        receipt_status: 'legacy_unknown',
        match_lines: [
          matchLine({ state: 'matched', broker: 'FIRSTRADE', estimate: '20.00', gross: '20.00', tax: '6.00', net: '14.00', amount: '14.00', paid_date: '2026-06-22' }),
          matchLine({ state: 'estimated', broker: 'IB', estimate: '10.00', amount: '10.00', gross: null, tax: null, net: null, paid_date: null }),
        ],
      };
      const twRow: Dividend = {
        id: 706,
        symbol: '0000T1',
        market: 'TW',
        currency: 'TWD',
        amount: 4200,
        ex_dividend_date: '2026-06-12',
        receipt_status: 'confirmed',
        receipt_date: '2026-07-08',
        receipt_account_id: 7,
      };
      const fixture = renderMatch([multiRow, twRow]);

      const multi = el(fixture).querySelector('[data-row-id="705"]')!;
      expect(multi.textContent).not.toContain('舊資料 · 未核實');
      expect(multi.textContent).not.toContain('24.00 USD');
      const linesEls = Array.from(multi.querySelectorAll('.match-line'));
      expect(linesEls).toHaveLength(2);
      expect(linesEls[0].textContent).toContain('Firstrade');
      expect(linesEls[0].textContent).toContain('+14.00 USD');
      expect(linesEls[0].textContent).toContain('扣稅 6.00');
      expect(linesEls[0].textContent).toContain('已對上');
      expect(linesEls[1].textContent).toContain('IB');
      expect(linesEls[1].textContent).toContain('+10.00 USD');
      expect(linesEls[1].textContent).toContain('稅前估算');
      expect(linesEls[1].textContent).toContain('估算中');

      const tw = el(fixture).querySelector('[data-row-id="706"]')!;
      expect(tw.querySelector('.c-net .net')?.textContent?.trim()).toBe('+4,200');
      expect(tw.querySelector('.c-status app-tag')?.textContent?.trim()).toBe('已收款');
      expect(tw.querySelectorAll('.match-line')).toHaveLength(0);
      fixture.destroy();
    });

    it('uses horizontal table columns for match lines at 820px sheet width and two-line layout on phone without legacy tags', () => {
      TestBed.inject(LayoutModeService).set('sheet');
      const row: Dividend = {
        id: 707,
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        amount: 10,
        ex_dividend_date: '2026-04-10',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({
          broker_currency: 'USD',
          fx_rate_to_twd: '32',
          amount_twd: '280.64',
        })],
      };
      const fixture = renderMatch([row]);
      const list = el(fixture).querySelector('.div-list')!;
      expect(list.classList).toContain('compact');
      expect(list.classList).not.toContain('phone');
      const sheetNode = el(fixture).querySelector('[data-row-id="707"]')!;
      expect(sheetNode.querySelector('.match-col-pay')?.textContent?.trim()).toBe('入帳 04/20');
      const sheetDetail = sheetNode.querySelector('.match-col-detail .match-detail')!;
      expect(sheetDetail.textContent?.trim())
        .toBe('8.77 USD · 匯率 32.00 · 扣稅 1.23 · 稅前 10.00 USD');
      expect(sheetDetail.getAttribute('aria-label')).toBe('8.77 USD · 匯率 32.00 · 扣稅 1.23 · 稅前 10.00 USD');
      expect(Array.from(sheetDetail.querySelectorAll('.match-detail-part')).map(part => part.textContent?.trim()))
        .toEqual(['8.77 USD', '匯率 32.00', '扣稅 1.23', '稅前 10.00 USD']);
      expect(sheetNode.querySelector('.match-col-amount')?.textContent?.trim()).toBe('+281');
      expect(sheetNode.querySelector('.match-col-state app-tag')?.textContent?.trim()).toBe('已對上');

      TestBed.inject(LayoutModeService).set('phone');
      fixture.detectChanges();
      expect(list.classList).toContain('phone');
      const node = el(fixture).querySelector('[data-row-id="707"]')!;
      expect(node.textContent).not.toContain('舊資料 · 未核實');
      expect(node.querySelectorAll('.match-line')).toHaveLength(1);
      expect(node.querySelector('.match-col-pay')).toBeNull();
      expect(node.querySelector('.match-col-broker')?.textContent).toContain('Firstrade');
      expect(node.querySelector('.match-col-broker')?.textContent).toContain('入帳 04/20');
      expect(node.querySelector('.match-col-amount')?.textContent?.trim()).toBe('+281');
      expect(node.querySelector('.match-col-detail')?.textContent?.trim())
        .toBe('8.77 USD · 匯率 32.00 · 扣稅 1.23 · 稅前 10.00 USD');
      expect(node.querySelectorAll('.match-col-detail .match-detail-part')).toHaveLength(0);
      expect(node.querySelector('.match-col-state app-tag')?.textContent?.trim()).toBe('已對上');
      fixture.destroy();
    });

    it('counts only rows without match lines in the 舊資料帳面 card and lists only them under the 舊資料 filter', () => {
      const matchedRow: Dividend = {
        id: 721,
        symbol: 'ZZA',
        market: 'US',
        currency: 'USD',
        amount: 100,
        fx_rate_to_twd: '32',
        ex_dividend_date: '2026-04-10',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({
          state: 'matched',
          symbol: 'ZZA',
          gross: '100.00',
          tax: '30.00',
          net: '70.00',
          amount: '70.00',
          broker_currency: 'USD',
          fx_rate_to_twd: '32',
          amount_twd: '2240.00',
        })],
      };
      const estimatedRow: Dividend = {
        id: 722,
        symbol: 'ZZB',
        market: 'US',
        currency: 'USD',
        amount: 20,
        fx_rate_to_twd: '31',
        ex_dividend_date: '2026-04-12',
        receipt_status: 'legacy_unknown',
        match_lines: [matchLine({
          state: 'estimated',
          symbol: 'ZZB',
          estimate: '20.00',
          amount: '20.00',
          gross: null,
          tax: null,
          net: null,
          paid_date: null,
          fx_rate_to_twd: '31',
          amount_twd: '620.00',
        })],
      };
      const legacyForeignRow: Dividend = {
        id: 723,
        symbol: 'ZZC',
        market: 'US',
        currency: 'USD',
        amount: 10,
        fx_rate_to_twd: '30',
        ex_dividend_date: '2026-04-05',
        receipt_status: 'legacy_unknown',
      };
      const twRow: Dividend = {
        id: 724,
        symbol: '0000T1',
        market: 'TW',
        currency: 'TWD',
        amount: 4200,
        ex_dividend_date: '2026-04-01',
        receipt_status: 'confirmed',
        receipt_date: '2026-04-18',
        receipt_account_id: 7,
      };
      const fixture = renderMatch([matchedRow, estimatedRow, legacyForeignRow, twRow]);

      const legacyCard = cards(fixture).find(card => card.querySelector('.label')?.textContent?.trim() === '舊資料帳面')!;
      expect(legacyCard.querySelector('.value')?.textContent?.trim()).toBe('$300');
      expect(legacyCard.querySelector('.meta')?.textContent?.trim()).toBe('1 筆 · 收款未核實');

      // Under 全部, all four rows appear.
      expect(rowIds(fixture)).toEqual([721, 722, 723, 724]);

      // Under 舊資料, only the legacy row without match_lines appears.
      selectStatus(fixture, '舊資料');
      expect(rowIds(fixture)).toEqual([723]);

      // Under 已收款, only the confirmed Taiwan row appears.
      selectStatus(fixture, '已收款');
      expect(rowIds(fixture)).toEqual([724]);
      fixture.destroy();
    });
  });

  describe('API total_dividends card', () => {
    it('takes 已記錄股利 from GET /api/portfolio/summary rather than summing rows in the browser', () => {
      service['getSummary'].mockReturnValueOnce(of({ total_dividends: '44321.40' }));
      const fixture = create();
      respond(listCalls[0], { items: [confirmed, legacy], total: 2 });
      respond(summaryCalls[0], { items: [confirmed, legacy], total: 2 });
      fixture.detectChanges();

      const recordedCard = cards(fixture).find(card => card.querySelector('.label')?.textContent?.trim() === '已記錄股利')!;
      expect(recordedCard.querySelector('.value')?.textContent?.trim()).toBe('$44,321');
      expect(recordedCard.querySelector('.meta')?.textContent?.trim()).toBe('全部期間 · 不隨篩選');
      fixture.destroy();
    });

    it('keeps 已記錄股利 unchanged when a filter or search is applied', () => {
      vi.useFakeTimers();
      service['getSummary'].mockReturnValueOnce(of({ total_dividends: '44321.40' }));
      const fixture = create();
      const component = fixture.componentInstance;
      respond(listCalls[0], { items: [confirmed, legacy], total: 2 });
      respond(summaryCalls[0], { items: [confirmed, legacy], total: 2 });
      fixture.detectChanges();

      const recordedValue = () =>
        cards(fixture).find(card => card.querySelector('.label')?.textContent?.trim() === '已記錄股利')?.querySelector('.value')?.textContent?.trim();
      const recordedMeta = () =>
        cards(fixture).find(card => card.querySelector('.label')?.textContent?.trim() === '已記錄股利')?.querySelector('.meta')?.textContent?.trim();

      expect(recordedValue()).toBe('$44,321');
      expect(recordedMeta()).toBe('全部期間 · 不隨篩選');

      component.onSourceChange('manual');
      respond(listCalls[listCalls.length - 1], { items: [{ ...confirmed, id: 801, amount: 500 }], total: 1 });
      respond(summaryCalls[summaryCalls.length - 1], { items: [{ ...confirmed, id: 801, amount: 500 }], total: 1 });
      fixture.detectChanges();
      expect(recordedValue()).toBe('$44,321');
      expect(recordedMeta()).toBe('全部期間 · 不隨篩選');

      component.onSearchInput('ZZA');
      vi.advanceTimersByTime(300);
      respond(listCalls[listCalls.length - 1], { items: [], total: 0 });
      respond(summaryCalls[summaryCalls.length - 1], { items: [], total: 0 });
      fixture.detectChanges();
      expect(recordedValue()).toBe('$44,321');
      expect(recordedMeta()).toBe('全部期間 · 不隨篩選');
      expect(service['getSummary']).toHaveBeenCalledTimes(1);
      fixture.destroy();
    });

    it('shows — while loading and — with 讀取失敗 when summary fails, never a browser sum', () => {
      const summaryStream = new Subject<{ total_dividends: number }>();
      service['getSummary'].mockReturnValueOnce(summaryStream);
      const fixture = create();
      respond(listCalls[0], { items: [confirmed, legacy], total: 2 });
      respond(summaryCalls[0], { items: [confirmed, legacy], total: 2 });
      fixture.detectChanges();

      const recordedCard = () => cards(fixture).find(card => card.querySelector('.label')?.textContent?.trim() === '已記錄股利')!;
      expect(recordedCard().querySelector('.value')?.textContent?.trim()).toBe('—');
      expect(recordedCard().querySelector('.meta')?.textContent?.trim()).toBe('—');

      summaryStream.error(new Error('Synthetic summary failure'));
      fixture.detectChanges();
      expect(recordedCard().querySelector('.value')?.textContent?.trim()).toBe('—');
      expect(recordedCard().querySelector('.meta')?.textContent?.trim()).toBe('讀取失敗');
      fixture.destroy();
    });
  });

  describe('broker_only_lines block', () => {
    it('renders nothing when broker_only_lines is empty or absent', () => {
      const fixture = create();
      respond(listCalls[0], { items: [confirmed], total: 1, broker_only_lines: [] });
      respond(summaryCalls[0], { items: [confirmed], total: 1, broker_only_lines: [] });
      fixture.detectChanges();

      expect(el(fixture).querySelector('.broker-only-section')).toBeNull();
      expect(el(fixture).textContent).not.toContain('券商入帳、未對上估算');
      fixture.destroy();
    });

    it('renders received_no_estimate, no_symbol, and tax_without_dividend lines with tags, reasons, and counted labels', () => {
      const brokerOnly: DividendMatchLine[] = [
        {
          state: 'received_no_estimate',
          counted: true,
          rate_source: 'broker',
          broker: 'FIRSTRADE',
          symbol: 'ZZB',
          market: 'US',
          currency: 'USD',
          day: '2026-05-12',
          amount: '7.00',
          gross: '10.00',
          tax: '3.00',
          net: '7.00',
        },
        {
          state: 'no_symbol',
          counted: false,
          rate_source: 'broker',
          broker: 'IB',
          symbol: null,
          currency: 'USD',
          day: '2026-05-14',
          amount: '4.50',
          gross: '4.50',
          tax: '0.00',
          net: '4.50',
        },
        {
          state: 'tax_without_dividend',
          reason: 'no_dividend_row',
          counted: false,
          rate_source: 'broker',
          broker: 'FIRSTRADE',
          symbol: 'ZZC',
          currency: 'USD',
          day: '2026-05-16',
          amount: '-1.50',
          gross: null,
          tax: '1.50',
          net: null,
        },
      ];
      const fixture = create();
      respond(listCalls[0], { items: [], total: 0, broker_only_lines: brokerOnly });
      respond(summaryCalls[0], { items: [], total: 0, broker_only_lines: brokerOnly });
      fixture.detectChanges();

      const section = el(fixture).querySelector('.broker-only-section')!;
      expect(section).not.toBeNull();
      expect(section.querySelector('.broker-only-title')?.textContent?.trim()).toBe('券商入帳、未對上估算');
      const rows = Array.from(section.querySelectorAll('.broker-only-row'));
      expect(rows).toHaveLength(3);

      expect(rows[0].textContent).toContain('2026/05/12');
      expect(rows[0].textContent).toContain('ZZB');
      expect(rows[0].textContent).toContain('Firstrade');
      expect(rows[0].textContent).toContain('10.00 USD');
      expect(rows[0].textContent).toContain('3.00 USD');
      expect(rows[0].textContent).toContain('+7.00 USD');
      expect(rows[0].querySelector('app-tag')?.textContent?.trim()).toBe('有入帳無估算');
      expect(rows[0].textContent).toContain('計入合計');

      expect(rows[1].textContent).toContain('2026/05/14');
      expect(rows[1].textContent).toContain('無代號');
      expect(rows[1].textContent).toContain('IB');
      expect(rows[1].textContent).toContain('4.50 USD');
      expect(rows[1].textContent).not.toContain('+4.50 USD');
      expect(rows[1].textContent).not.toContain('0.00 USD');
      expect(rows[1].querySelector('app-tag')?.textContent?.trim()).toBe('無代號');
      expect(rows[1].textContent).toContain('未計入');

      expect(rows[2].textContent).toContain('2026/05/16');
      expect(rows[2].textContent).toContain('ZZC');
      expect(rows[2].textContent).toContain('1.50 USD');
      expect(rows[2].querySelector('app-tag')?.textContent?.trim()).toBe('只有扣稅');
      expect(rows[2].textContent).toContain('同日查無對應股利入帳');
      expect(rows[2].textContent).toContain('未計入');
      fixture.destroy();
    });

    it('renders broker_only_lines cleanly in phone compact mode', () => {
      TestBed.inject(LayoutModeService).set('phone');
      const brokerOnly: DividendMatchLine[] = [
        {
          state: 'received_no_estimate',
          counted: true,
          rate_source: 'broker',
          broker: 'FIRSTRADE',
          symbol: 'ZZB',
          currency: 'USD',
          day: '2026-05-12',
          amount: '7.00',
          gross: '10.00',
          tax: '3.00',
          net: '7.00',
        },
      ];
      const fixture = create();
      respond(listCalls[0], { items: [], total: 0, broker_only_lines: brokerOnly });
      respond(summaryCalls[0], { items: [], total: 0, broker_only_lines: brokerOnly });
      fixture.detectChanges();

      const section = el(fixture).querySelector('.broker-only-section')!;
      expect(section.querySelector('.broker-only-list.compact')).not.toBeNull();
      expect(section.querySelector('.broker-only-compact')?.textContent).toContain('ZZB');
      expect(section.querySelector('.broker-only-compact')?.textContent).toContain('稅前 10.00 USD');
      expect(section.querySelector('.broker-only-compact')?.textContent).toContain('扣稅 3.00 USD');
      expect(section.querySelector('.broker-only-compact')?.textContent).toContain('淨額 +7.00 USD');
      expect(section.querySelector('.broker-only-compact app-tag')?.textContent?.trim()).toBe('有入帳無估算');
      expect(section.querySelector('.broker-only-compact')?.textContent).toContain('計入合計');
      fixture.destroy();
    });

    it('renders counted tax_without_dividend with negative TWD over negative native in 淨額 and keeps — when uncounted', () => {
      const brokerOnly: DividendMatchLine[] = [
        {
          state: 'tax_without_dividend',
          reason: 'several_dividend_rows',
          counted: true,
          rate_source: 'broker',
          broker: 'FIRSTRADE',
          symbol: 'ZZD',
          currency: 'USD',
          broker_currency: 'USD',
          fx_rate_to_twd: '31',
          amount_twd: '-93.00',
          day: '2026-05-18',
          amount: '-3.00',
          gross: null,
          tax: '3.00',
          net: null,
        },
        {
          state: 'tax_without_dividend',
          reason: 'no_dividend_row',
          counted: false,
          rate_source: 'broker',
          broker: 'FIRSTRADE',
          symbol: 'ZZC',
          currency: 'USD',
          broker_currency: 'USD',
          fx_rate_to_twd: '31',
          amount_twd: '-46.50',
          day: '2026-05-16',
          amount: '-1.50',
          gross: null,
          tax: '1.50',
          net: null,
        },
      ];
      const fixture = create();
      respond(listCalls[0], { items: [], total: 0, broker_only_lines: brokerOnly });
      respond(summaryCalls[0], { items: [], total: 0, broker_only_lines: brokerOnly });
      fixture.detectChanges();

      const rows = Array.from(el(fixture).querySelectorAll('.broker-only-row'));
      expect(rows).toHaveLength(2);

      // Counted tax-only row: negative TWD on top, negative native + rate beneath.
      const countedNetCell = rows[0].querySelectorAll('.broker-only-grid > div')[5];
      expect(countedNetCell.querySelector('.net')?.textContent?.trim()).toBe('−93');
      expect(countedNetCell.querySelector('.sub')?.textContent?.trim()).toBe('−3.00 USD · 匯率 31.00');
      expect(rows[0].textContent).toContain('計入合計');

      // Uncounted tax-only row: keeps — in 淨額.
      const uncountedNetCell = rows[1].querySelectorAll('.broker-only-grid > div')[5];
      expect(uncountedNetCell.querySelector('.net')?.textContent?.trim()).toBe('—');
      expect(uncountedNetCell.querySelector('.sub')).toBeNull();
      expect(rows[1].textContent).toContain('未計入');

      // Phone compact layout shows the same negative TWD and native caption for the counted tax-only row.
      TestBed.inject(LayoutModeService).set('phone');
      fixture.detectChanges();
      const compactRows = Array.from(el(fixture).querySelectorAll('.broker-only-compact'));
      expect(compactRows[0].textContent).toContain('淨額 −93');
      expect(compactRows[0].textContent).toContain('−3.00 USD · 匯率 31.00');
      expect(compactRows[0].textContent).not.toContain('稅前 —');
      expect(compactRows[1].textContent).toContain('淨額 —');
      fixture.destroy();
    });

    it('renders the broker-only block once and keeps it on page 2 of the list', () => {
      const brokerOnly: DividendMatchLine[] = [
        {
          state: 'received_no_estimate',
          counted: true,
          rate_source: 'broker',
          broker: 'FIRSTRADE',
          symbol: 'ZZJ',
          market: 'US',
          currency: 'USD',
          day: '2026-06-02',
          amount: '6.30',
          gross: '9.00',
          tax: '2.70',
          net: '6.30',
        },
      ];
      const page1Items = Array.from({ length: 25 }, (_, i) => ({ ...confirmed, id: 900 + i }));
      const page2Items = Array.from({ length: 10 }, (_, i) => ({ ...confirmed, id: 925 + i }));
      const fixture = create();
      respond(listCalls[0], { items: page1Items, total: 35, broker_only_lines: brokerOnly });
      respond(summaryCalls[0], { items: [...page1Items, ...page2Items], total: 35, broker_only_lines: brokerOnly });
      fixture.detectChanges();

      expect(el(fixture).querySelectorAll('.broker-only-section')).toHaveLength(1);
      expect(el(fixture).querySelectorAll('.broker-only-row')).toHaveLength(1);
      expect(el(fixture).querySelector('.broker-only-row')?.textContent).toContain('ZZJ');

      fixture.componentInstance.onPageChange({ first: 25, rows: 25 });
      respond(listCalls[listCalls.length - 1], { items: page2Items, total: 35, broker_only_lines: brokerOnly });
      fixture.detectChanges();

      expect(el(fixture).querySelectorAll('.broker-only-section')).toHaveLength(1);
      expect(el(fixture).querySelectorAll('.broker-only-row')).toHaveLength(1);
      expect(el(fixture).querySelector('.broker-only-row')?.textContent).toContain('ZZJ');
      fixture.destroy();
    });
  });
});

describe('PortfolioService.updateDividendDeductions', () => {
  it('PATCHes /api/portfolio/dividends/{id}/deductions with { fee, tax, revision }', () => {
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting(), PortfolioService] });
    const http = TestBed.inject(HttpTestingController);
    let result: Dividend | undefined;
    TestBed.inject(PortfolioService).updateDividendDeductions(21, { fee: 0, tax: 12.5, revision: 2 }).subscribe(d => (result = d));

    const req = http.expectOne('/api/portfolio/dividends/21/deductions');
    expect(req.request.method).toBe('PATCH');
    expect(req.request.body).toEqual({ fee: 0, tax: 12.5, revision: 2 });
    req.flush({ id: 21 });
    expect(result?.id).toBe(21);
    http.verify();
  });
});
