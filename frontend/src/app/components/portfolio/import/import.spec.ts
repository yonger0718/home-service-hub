import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, ParamMap, Router, convertToParamMap, provideRouter } from '@angular/router';
import { HttpErrorResponse } from '@angular/common/http';
import { Confirmation, ConfirmationService } from 'primeng/api';
import { BehaviorSubject, Observable, of, Subject, throwError } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { ImportHistoryService } from '../../../services/import-history.service';
import { ToastService } from '../../../services/toast.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { PortfolioService } from '../../../services/portfolio.service';
import { BrokerCsvImportResult, FirstradeImportCheck, ImportResult, ImportRow } from '../../../models/portfolio.model';
import { NotificationCenterService } from '../../../services/notification-center.service';
import { NO_TASKS, NotifSourceKey } from '../../notifications/notif-task';
import { CathayView, cathayView } from '../../notifications/sources/cathay';
import { FuturesView, futuresView } from '../../notifications/sources/sinopac-futures';
import { CARD_ARRIVED_MS, PortfolioImportComponent } from './import';

const preview: ImportResult = { parsed: 1, created: 1, skipped_duplicates: 0, dry_run: true, errors: [], created_ids: [], rows: [] };
const brokerPreview: BrokerCsvImportResult = {
  detected_broker: 'schwab', dry_run: true,
  transactions: [{ row_index: 2, fingerprint: 'a', payload: { symbol: 'AAPL' } }],
  cash_flows: [{ row_index: 3, fingerprint: 'b', payload: { amount: '10' } }],
  counts: { created: 2, skipped: 0, rejected: 0 }, errors: [],
};

const UNRESOLVED = { name: '台灣50正2', occurrences: 3, sample_dates: ['10/21', '10/14', '09/30'] };
const csvRow = (row_index: number, payload: Record<string, string>, status?: ImportRow['status']): ImportRow =>
  ({ row_index, fingerprint: `fp-${row_index}`, payload, ...(status ? { status } : {}) });
/** Wire-shaped generic dry-run (no row status): 41 parsed, 3 duplicates, 1 error. */
const genericPreview: ImportResult = {
  ...preview, parsed: 41, created: 0, skipped_duplicates: 3, would_insert: 0, would_skip_duplicate: 0, csv_format: 'generic',
  errors: [{ row_index: 4, message: '價格欄位為空' }],
  unresolved_names: [UNRESOLVED],
  rows: [
    csvRow(2, { trade_date: '2026-10-20', name: '台積電', symbol: '2330', type: 'BUY', quantity: '100', price: '1075.00' }),
    csvRow(3, { trade_date: '2026-10-21', name: '台灣50正2', type: 'BUY', quantity: '1000', price: '285.30' }),
    csvRow(4, { trade_date: '2026-10-08', name: '元大高股息', symbol: '0056', type: 'SELL', quantity: '2000', price: '' }),
  ],
};
/** Nested-payload broker response as the real API returns it (`/imports/csv` dry-run). */
const brokerNested: BrokerCsvImportResult = {
  detected_broker: 'SCHWAB', dry_run: true,
  transactions: [
    { row_index: 2, fingerprint: 't2', status: 'new', payload: { symbol: 'MSFT', quantity: '2', price: '321.50', type: 'BUY', trade_date: '2026-06-05', broker: 'SCHWAB' } },
    { row_index: 4, fingerprint: 't4', status: 'duplicate', payload: { symbol: 'AAPL', quantity: '1', price: '190.50', type: 'SELL', trade_date: '2026-06-01', broker: 'SCHWAB' } },
  ],
  cash_flows: [{ row_index: 3, fingerprint: 'c3', status: 'new', payload: { date: '2026-06-05', broker: 'SCHWAB', cash_flow_type: 'deposit', amount: '2500.00', currency: 'USD' } }],
  counts: { created: 2, skipped: 1, rejected: 0 }, errors: [],
};

describe('Portfolio import controls', () => {
  const service = {
    uploadCsv: vi.fn(), uploadBrokerCsv: vi.fn(), getRecalcStatus: vi.fn(), triggerRecalc: vi.fn(), verifyOverrideSymbol: vi.fn(),
    getFuturesSummary: vi.fn(),
  };
  let query$: BehaviorSubject<ParamMap>;
  let fragment$: BehaviorSubject<string | null>;
  let navigate: ReturnType<typeof vi.spyOn>;
  /**
   * The notification centre's reads: the 國泰 card's answered as "before the first round" (the card shows 讀取中…),
   * the phone header bell's as nothing to do.
   */
  const center = {
    summary: signal(NO_TASKS),
    badges: signal({}),
    cathay: signal<CathayView | null>(null),
    futures: signal<FuturesView | null>(null),
    loaded: signal(false),
    loading: signal(false),
    round: signal(0),
    settledRound: signal(0),
    failedSources: signal<readonly NotifSourceKey[]>([]),
    refresh: vi.fn(),
    invalidate: vi.fn(() => 1),
  };

  function setup(query: Record<string, string> = {}, fragment: string | null = null) {
    query$ = new BehaviorSubject(convertToParamMap(query));
    fragment$ = new BehaviorSubject<string | null>(fragment);
    TestBed.configureTestingModule({
      imports: [PortfolioImportComponent],
      providers: [
        provideRouter([]),
        { provide: PortfolioService, useValue: service },
        { provide: NotificationCenterService, useValue: center },
        {
          provide: ActivatedRoute,
          useValue: {
            queryParamMap: query$,
            fragment: fragment$,
            get snapshot() { return { queryParamMap: query$.value, fragment: fragment$.value }; },
          },
        },
      ],
    });
    navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    const fixture = TestBed.createComponent(PortfolioImportComponent);
    fixture.detectChanges();
    return fixture;
  }

  const el = (fixture: { nativeElement: HTMLElement }) => fixture.nativeElement as HTMLElement;
  const text = (fixture: { nativeElement: HTMLElement }) => el(fixture).textContent ?? '';
  const typeButton = (fixture: { nativeElement: HTMLElement }, label: string) =>
    Array.from(el(fixture).querySelectorAll<HTMLButtonElement>('[aria-label="匯入類型"] button'))
      .find(b => b.textContent?.trim() === label)!;
  const selectedType = (fixture: { nativeElement: HTMLElement }) =>
    el(fixture).querySelector('[role="radiogroup"][aria-label="匯入類型"] [aria-checked="true"]')?.textContent?.trim();
  const headerCheckbox = (fixture: { nativeElement: HTMLElement }) =>
    Array.from(el(fixture).querySelectorAll('label')).find(l => l.textContent?.includes('首列為欄位名稱'));
  const headerSwitch = (fixture: { nativeElement: HTMLElement }) =>
    el(fixture).querySelector<HTMLButtonElement>('label.header-check [role="switch"]');
  const button = (fixture: { nativeElement: HTMLElement }, label: string) =>
    Array.from(el(fixture).querySelectorAll<HTMLButtonElement>('button')).find(b => b.textContent?.trim() === label);
  const activeStep = (fixture: { nativeElement: HTMLElement }) =>
    el(fixture).querySelector('ol[aria-label="匯入步驟"] li[aria-current="step"]')?.textContent ?? '';
  /** The 匯入並重算 section (step 3) holding the recalc panel. */
  const recalcCard = (fixture: { nativeElement: HTMLElement }) => el(fixture).querySelector<HTMLElement>('app-bento.recalc-card');
  const recalcText = (fixture: { nativeElement: HTMLElement }) => recalcCard(fixture)?.textContent ?? '';

  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
    center.cathay.set(null);
    center.futures.set(null);
    center.failedSources.set([]);
    service.getFuturesSummary.mockReturnValue(of({ as_of: '2026-10-29', value: null, latest_daily: null, month: null }));
    service.uploadCsv.mockReturnValue(of(preview));
    service.uploadBrokerCsv.mockReturnValue(of(brokerPreview));
    service.getRecalcStatus.mockReturnValue(of({ state: 'idle' }));
  });
  afterEach(() => {
    TestBed.inject(LayoutModeService).set(null);
    localStorage.clear();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('switches the selected file to dividend parsing with fresh overrides and displays dividend columns', () => {
    const fixture = setup();
    const component = fixture.componentInstance;
    const file = new File(['symbol,amount,ex_dividend_date\n2330,25,2026-09-04'], 'dividend.csv');
    component.onSelect({ files: [file] });
    component.setOverride('old name', '9999');
    fixture.detectChanges();
    typeButton(fixture, '股利').click();
    fixture.detectChanges();
    expect(service.uploadCsv).toHaveBeenLastCalledWith('dividends', file, true, true, {}, []);
    expect(component.nameOverrides()).toEqual({});
    expect(component.type()).toBe('dividends');
    expect(navigate).toHaveBeenCalledWith([], { queryParams: { type: 'dividends' }, replaceUrl: true });
  });

  it('invalidates remote verification and confirmation when an override code changes', () => {
    const component = setup().componentInstance;
    component.result.set({ ...preview, override_validations: [{ name: 'company', code: '2330', status: 'verified' }] });
    component.toggleConfirm('company', true);
    component.setOverride('company', '0050');
    expect(component.validationFor('company')).toBeNull();
    expect(component.confirmedOverrides().has('company')).toBe(false);
  });

  it('prevents duplicate recalc submissions while a request is pending', () => {
    const response = new Subject<unknown>();
    service.triggerRecalc.mockReturnValue(response);
    const component = setup().componentInstance;
    component.retryRecalc(); component.retryRecalc();
    expect(service.triggerRecalc).toHaveBeenCalledTimes(1);
    response.next({}); response.complete();
    expect(component.recalcSubmitting()).toBe(false);
  });

  it('shows deferred historical amount and dates alongside quote success', () => {
    service.getRecalcStatus.mockReturnValue(of({
      state: 'partial', kind: 'import', quote_refresh: { state: 'completed', kind: 'quotes' },
      steps: [{ name: 'dividend_auto_record', status: 'partial', detail: {
        source_errors: [{ source: 'TWT49U', symbol: '9802', year: 2026, reason: 'detail unavailable' }],
        deferred_events: [{ symbol: '9802', ex_date: '2026-09-10', cash_dividend_per_share: '3.100000',
          payment_date: null, reason: 'retrieved; recording deferred—payment accounting unsupported' }],
      } }],
    }));
    const fixture = setup();
    expect(recalcCard(fixture)?.querySelector('h2')?.textContent?.trim()).toBe('匯入並重算');
    const content = recalcText(fixture);
    expect(content).toContain('匯入重算：部分完成');
    expect(content).toContain('報價更新（不含股利）：完成');
    expect(content).toContain('歷史股利核對：部分完成');
    expect(content).toContain('9802');
    expect(content).toContain('2026-09-10');
    expect(content).toContain('3.100000');
    expect(content).toContain('發放日：未知');
    expect(content).toContain('recording deferred');
    expect(content).toContain('detail unavailable');
    expect(content).not.toContain('2026-10-15');
  });

  it('does not label a quote-only run as completed import reconciliation', () => {
    service.getRecalcStatus.mockReturnValue(of({ state: 'completed', kind: 'quotes', quote_refresh: { state: 'completed' } }));
    expect(recalcText(setup())).toContain('匯入重算：閒置');
  });

  it('an unknown future step renders its raw name with the status label, raw values in title', () => {
    service.getRecalcStatus.mockReturnValue(of({
      kind: 'import', state: 'partial', quote_refresh: { state: 'completed', steps: [{ name: 'future_quote_step', status: 'skipped' }] },
      steps: [{ name: 'future_step', status: 'ok' }, { name: 'networth_backfill', status: 'failed', error: 'boom' }],
    }));
    const fixture = setup();
    const content = recalcText(fixture);
    expect(content).toContain('future_step：完成');
    expect(content).toContain('淨值回補：失敗 boom');
    expect(content).toContain('future_quote_step：略過');
    const card = recalcCard(fixture)!;
    expect(card.querySelector('.recalc-state')?.getAttribute('title')).toBe('partial');
    expect(card.querySelector('.recalc-step span[title="networth_backfill"]')?.textContent?.trim()).toBe('淨值回補');
  });

  it('an unknown recalc state renders raw without throwing', () => {
    const fixture = setup();
    const component = fixture.componentInstance;
    component.committed.set(true);
    component.recalcStatus.set({ kind: 'import', state: 'weird' as never, steps: [{ name: 'future_step', status: 'odd' as never }] });
    fixture.detectChanges();
    expect(recalcText(fixture)).toContain('匯入重算：weird');
    expect(recalcText(fixture)).toContain('future_step：odd');
    expect(recalcCard(fixture)?.querySelector('.recalc-state')?.getAttribute('title')).toBe('weird');
  });

  it('updates running quote status without losing a partial import', () => {
    vi.useFakeTimers();
    service.getRecalcStatus.mockReturnValue(of({ state: 'partial', kind: 'import', quote_refresh: { state: 'running' } }));
    const fixture = setup();
    service.getRecalcStatus.mockReturnValue(of({ state: 'partial', kind: 'import', quote_refresh: { state: 'completed' } }));
    vi.advanceTimersByTime(5000);
    fixture.detectChanges();
    expect(recalcText(fixture)).toContain('匯入重算：部分完成');
    expect(recalcText(fixture)).toContain('報價更新（不含股利）：完成');
    fixture.destroy();
  });

  describe('step 3: 匯入並重算', () => {
    for (const state of ['running', 'failed', 'partial'] as const) {
      it(`on load with a ${state} import recalc the panel shows without a file`, () => {
        vi.useFakeTimers();
        service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state }));
        const fixture = setup();
        expect(fixture.componentInstance.file()).toBeNull();
        expect(fixture.componentInstance.step()).toBe(1);
        expect(recalcText(fixture)).toContain(`匯入重算：${({ running: '執行中', failed: '失敗', partial: '部分完成' })[state]}`);
        fixture.destroy();
      });
    }

    it('after a commit the panel renders in 匯入並重算 with steps, deferred dividends, quote status and the 重算資料 guard', () => {
      vi.useFakeTimers();
      const fixture = setup();
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      expect(recalcCard(fixture)).toBeNull();
      service.uploadCsv.mockReturnValue(of({ ...preview, dry_run: false, recalc_scheduled: true }));
      service.getRecalcStatus.mockReturnValue(of({
        kind: 'import', state: 'running', started_at: '2026-10-23T10:00:00Z', quote_refresh: { state: 'running', steps: [{ name: 'networth_backfill', status: 'ok' }] },
        steps: [
          { name: 'symbol_map_backfill', status: 'ok' },
          { name: 'dividend_auto_record', status: 'partial', detail: {
            deferred_events: [{ symbol: '2330', ex_date: '2026-09-18', cash_dividend_per_share: '5.0', payment_date: '2026-10-09', reason: 'deferred' }],
          } },
        ],
      }));
      fixture.componentInstance.commit();
      fixture.detectChanges();
      expect(activeStep(fixture)).toContain('匯入並重算');
      const card = recalcCard(fixture)!;
      expect(card.querySelector('h2')?.textContent?.trim()).toBe('匯入並重算');
      const content = recalcText(fixture);
      expect(content).toContain('匯入重算：執行中');
      expect(content).toContain('最近匯入重算：2026-10-23T10:00:00Z');
      expect(content).toContain('代號對照補齊：完成');
      expect(content).toContain('歷史股利核對：部分完成');
      expect(card.querySelector('.deferred-dividend')?.textContent).toContain('2330');
      expect(content).toContain('發放日：2026-10-09');
      expect(content).toContain('報價更新（不含股利）：執行中');
      expect(content).toContain('淨值回補：完成');
      const rerun = Array.from(card.querySelectorAll<HTMLButtonElement>('button')).find(b => b.textContent?.trim() === '重算資料')!;
      expect(rerun.disabled).toBe(true);
      // The side cards come after the 匯入並重算 section in sheet / phone.
      const side = el(fixture).querySelector('aside[aria-label="匯入後會發生什麼"]')!;
      expect(card.compareDocumentPosition(side) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      fixture.destroy();
    });

    it('a commit landing after destroy records history but never starts polling', () => {
      vi.useFakeTimers();
      const commit$ = new Subject<ImportResult>();
      const fixture = setup();
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'late.csv')] });
      service.uploadCsv.mockReturnValue(commit$);
      fixture.componentInstance.commit();
      fixture.destroy();
      service.getRecalcStatus.mockClear();
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
      commit$.next({ ...preview, dry_run: false, recalc_scheduled: true }); commit$.complete();
      vi.advanceTimersByTime(60_000);
      expect(service.getRecalcStatus).not.toHaveBeenCalled();
      expect(TestBed.inject(ImportHistoryService).attempts()[0]?.file).toBe('late.csv');
    });

    const toast = () => TestBed.inject(ToastService).current();
    function partialAfterRunning(steps: unknown[]) {
      vi.useFakeTimers();
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
      const fixture = setup();
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'partial', steps }));
      vi.advanceTimersByTime(5000);
      return fixture;
    }
    const deferredEvent = { symbol: '2330', ex_date: '2026-09-18', cash_dividend_per_share: '5.0', payment_date: '2026-10-09', reason: 'deferred' };

    it('a partial recalc toast lists the failed steps by label', () => {
      const fixture = partialAfterRunning([
        { name: 'symbol_map_backfill', status: 'ok' },
        { name: 'networth_backfill', status: 'failed' },
      ]);
      expect(toast()).toMatchObject({ kind: 'error', text: '資料重算尚未完成（失敗步驟：淨值回補）', action: { label: '重試' } });
      service.triggerRecalc.mockReturnValue(new Subject());
      toast()!.action!.run();
      expect(service.triggerRecalc).toHaveBeenCalledTimes(1);
      fixture.destroy();
    });

    it('partial with a failed step and deferred events keeps the step list and 重試', () => {
      const fixture = partialAfterRunning([
        { name: 'networth_backfill', status: 'failed' },
        { name: 'dividend_auto_record', status: 'partial', detail: { deferred_events: [deferredEvent] } },
      ]);
      expect(toast()).toMatchObject({
        kind: 'error',
        text: '資料重算尚未完成（失敗步驟：淨值回補）；歷史股利權益已記錄，請至股利頁確認實際收款',
        action: { label: '重試' },
      });
      fixture.destroy();
    });

    it('partial with only deferred events: 失敗 without 重試', () => {
      const fixture = partialAfterRunning([
        { name: 'dividend_auto_record', status: 'partial', detail: { deferred_events: [deferredEvent] } },
      ]);
      expect(toast()).toMatchObject({
        kind: 'error',
        text: '資料重算尚未完成：歷史股利權益已記錄。請至股利頁確認實際收款；重算不會自動入帳。',
        action: null,
      });
      fixture.destroy();
    });

    it('a failed 重算資料 toast reads the shared body message', () => {
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed', steps: [{ name: 'dividend_auto_record', status: 'failed', error: 'x' }] }));
      service.triggerRecalc.mockReturnValue(throwError(() => ({ status: 409, message: 'Http failure', error: { code: 409, message: 'recalc in progress', trace_id: null } })));
      const fixture = setup();
      fixture.componentInstance.retryRecalc();
      expect(toast()).toMatchObject({ kind: 'error', text: '重算觸發失敗：recalc in progress', action: null });
    });

    it('a 503 recalc trigger offers 重試', () => {
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed', steps: [{ name: 'dividend_auto_record', status: 'failed', error: 'x' }] }));
      service.triggerRecalc.mockReturnValue(throwError(() => new HttpErrorResponse({ status: 503 })));
      const fixture = setup();
      fixture.componentInstance.retryRecalc();
      expect(toast()?.kind).toBe('error');
      expect(toast()?.action?.label).toBe('重試');
    });

    describe('toast lifetime', () => {
      function committed(result: Partial<ImportResult>) {
        service.uploadCsv.mockReturnValue(of({ ...preview, dry_run: false, ...result }));
        const fixture = setup();
        fixture.componentInstance.onSelect({ files: [new File(['x'], '範例券商_202610.csv')] });
        fixture.componentInstance.commit();
        return fixture;
      }

      it('a clean commit with a recalc shows one 進行中 toast with the counts', () => {
        vi.useFakeTimers();
        service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
        const fixture = committed({ recalc_scheduled: true, parsed: 3, created: 3 });
        expect(toast()).toMatchObject({ kind: 'progress', action: null });
        expect(toast()!.text).toBe('匯入完成：已解析 3 筆；已新增 3 筆；重複略過 0 筆；錯誤 0 筆；資料重算執行中…');
        fixture.destroy();
      });

      it('a commit with row errors shows 失敗 with the counts and no 進行中', () => {
        vi.useFakeTimers();
        service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
        const fixture = committed({ recalc_scheduled: true, errors: [{ row_index: 2, message: '價格欄位為空' }] });
        expect(toast()?.kind).toBe('error');
        expect(toast()?.text).toContain('匯入完成：');
        expect(toast()?.text).toContain('錯誤 1 筆');
        expect(toast()?.text).not.toContain('資料重算執行中');
        fixture.destroy();
      });

      it('running → completed replaces the 進行中 toast with 資料重算完成', () => {
        vi.useFakeTimers();
        service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
        const fixture = committed({ recalc_scheduled: true });
        service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'completed' }));
        vi.advanceTimersByTime(5000);
        expect(toast()).toMatchObject({ kind: 'done', text: '資料重算完成' });
        fixture.destroy();
      });

      it('a first poll that is already settled dismisses the page\'s 進行中 toast', () => {
        vi.useFakeTimers();
        const status$ = new Subject<unknown>();
        service.getRecalcStatus.mockReturnValue(status$);
        const fixture = committed({ recalc_scheduled: true });
        expect(toast()?.kind).toBe('progress');
        status$.next({ kind: 'import', state: 'idle' });
        expect(toast()).toBeNull();
        fixture.destroy();
      });

      it('a 500 commit offers 重試, which uploads the same file again', () => {
        service.uploadCsv.mockReturnValue(throwError(() => new HttpErrorResponse({ status: 500 })));
        const fixture = setup();
        fixture.componentInstance.onSelect({ files: [new File(['x'], '範例券商_202610.csv')] });
        fixture.componentInstance.commit();
        expect(toast()).toMatchObject({ kind: 'error', action: { label: '重試' } });
        expect(toast()!.text).toMatch(/^匯入失敗：/);
        service.uploadCsv.mockClear();
        toast()!.action!.run();
        expect(service.uploadCsv).toHaveBeenCalledTimes(1);
        expect(service.uploadCsv.mock.calls[0][1].name).toBe('範例券商_202610.csv');
        expect(service.uploadCsv.mock.calls[0][2]).toBe(false);
      });

      it('a 400 commit offers no 重試', () => {
        service.uploadCsv.mockReturnValue(throwError(() => new HttpErrorResponse({ status: 400, error: { message: 'bad csv' } })));
        const fixture = setup();
        fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
        fixture.componentInstance.commit();
        expect(toast()).toMatchObject({ kind: 'error', action: null });
      });

      it('a status read failure shows 無法取得重算狀態 with 重試, which reads the status again', () => {
        service.getRecalcStatus.mockReturnValue(throwError(() => new HttpErrorResponse({ status: 500 })));
        const fixture = setup();
        expect(toast()).toMatchObject({ kind: 'error', text: '無法取得重算狀態', action: { label: '重試' } });
        service.getRecalcStatus.mockClear();
        service.getRecalcStatus.mockReturnValue(of({ state: 'idle' }));
        toast()!.action!.run();
        expect(service.getRecalcStatus).toHaveBeenCalledTimes(1);
        fixture.destroy();
      });

      it('leaving the page after 無法取得重算狀態 keeps the toast without 重試', () => {
        service.getRecalcStatus.mockReturnValue(throwError(() => new HttpErrorResponse({ status: 500 })));
        const fixture = setup();
        fixture.destroy();
        expect(toast()).toMatchObject({ kind: 'error', text: '無法取得重算狀態', action: null });
      });

      it('leaving while 進行中 removes it', () => {
        vi.useFakeTimers();
        service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
        const fixture = committed({ recalc_scheduled: true });
        expect(toast()?.kind).toBe('progress');
        fixture.destroy();
        expect(toast()).toBeNull();
      });

      it('a status response arriving after destroy shows nothing', () => {
        const status$ = new Subject<unknown>();
        service.getRecalcStatus.mockReturnValue(status$);
        const fixture = setup();
        fixture.destroy();
        service.getRecalcStatus.mockClear();
        status$.next({ kind: 'import', state: 'failed', steps: [{ name: 'networth_backfill', status: 'failed', error: 'x' }] });
        expect(toast()).toBeNull();
        expect(service.getRecalcStatus).not.toHaveBeenCalled();
      });

      it('a recalc POST answering after destroy raises no 進行中 and starts no poll', () => {
        vi.useFakeTimers();
        service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed', steps: [{ name: 'networth_backfill', status: 'failed', error: 'x' }] }));
        const post$ = new Subject<unknown>();
        service.triggerRecalc.mockReturnValue(post$);
        const fixture = setup();
        fixture.componentInstance.retryRecalc();
        fixture.destroy();
        service.getRecalcStatus.mockClear();
        post$.next({ recalc_scheduled: true }); post$.complete();
        vi.advanceTimersByTime(60_000);
        expect(toast()).toBeNull();
        expect(service.getRecalcStatus).not.toHaveBeenCalled();
      });

      it('a commit answering after destroy shows 完成 without action and starts no poll (controller ruling)', () => {
        vi.useFakeTimers();
        const commit$ = new Subject<ImportResult>();
        const fixture = setup();
        fixture.componentInstance.onSelect({ files: [new File(['x'], '範例券商_202610.csv')] });
        service.uploadCsv.mockReturnValue(commit$);
        fixture.componentInstance.commit();
        fixture.destroy();
        service.getRecalcStatus.mockClear();
        commit$.next({ ...preview, dry_run: false, recalc_scheduled: true }); commit$.complete();
        expect(toast()).toMatchObject({ kind: 'done', action: null });
        expect(toast()!.text).toContain('匯入完成：');
        vi.advanceTimersByTime(60_000);
        expect(service.getRecalcStatus).not.toHaveBeenCalled();
      });

      describe('fix round 1', () => {
        const err500 = () => throwError(() => new HttpErrorResponse({ status: 500 }));

        function failedCommit(name = '範例券商_202610.csv') {
          service.uploadCsv.mockReturnValue(err500());
          const fixture = setup();
          const original = new File(['x'], name);
          fixture.componentInstance.onSelect({ files: [original] });
          fixture.componentInstance.commit();
          return { fixture, original };
        }

        it('重試 re-sends the captured file and type after another file was picked', () => {
          const { fixture, original } = failedCommit();
          const retry = toast()!.action!;
          // The page's file changes without a new toast (a toast would replace the 失敗 one).
          fixture.componentInstance.file.set(new File(['y'], '另一份.csv'));
          service.uploadCsv.mockClear();
          service.uploadCsv.mockReturnValue(new Subject());
          retry.run();
          expect(service.uploadCsv).toHaveBeenCalledTimes(1);
          const args = service.uploadCsv.mock.calls[0];
          expect(args[0]).toBe('transactions');
          expect(args[1]).toBe(original);
          expect(args[2]).toBe(false);
        });

        it('a retry result does not overwrite the preview of the newly picked file', () => {
          const { fixture } = failedCommit();
          const retry = toast()!.action!;
          fixture.componentInstance.file.set(new File(['y'], '另一份.csv'));
          fixture.componentInstance.result.set({ ...preview, parsed: 77 });
          const retried$ = new Subject<ImportResult>();
          service.uploadCsv.mockReturnValue(retried$);
          retry.run();
          retried$.next({ ...preview, dry_run: false, parsed: 5, created: 5 }); retried$.complete();
          expect(fixture.componentInstance.result()?.parsed).toBe(77);
          expect(fixture.componentInstance.committed()).toBe(false);
          expect(fixture.componentInstance.file()?.name).toBe('另一份.csv');
          expect(toast()).toMatchObject({ kind: 'done' });
        });

        it('重試 still sends the captured request after the file was cleared', () => {
          const { fixture, original } = failedCommit();
          const retry = toast()!.action!;
          fixture.componentInstance.onClear();
          service.uploadCsv.mockClear();
          service.uploadCsv.mockReturnValue(new Subject());
          retry.run();
          expect(service.uploadCsv).toHaveBeenCalledTimes(1);
          expect(service.uploadCsv.mock.calls[0][1]).toBe(original);
          expect(toast()?.text).not.toBe('請先選擇 CSV');
        });

        it('a retried dry run stays a dry run', () => {
          service.uploadCsv.mockReturnValue(err500());
          const fixture = setup();
          fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
          expect(toast()?.action?.label).toBe('重試');
          service.uploadCsv.mockClear();
          service.uploadCsv.mockReturnValue(new Subject());
          toast()!.action!.run();
          expect(service.uploadCsv.mock.calls[0][2]).toBe(true);
        });

        it('重試 does not start a second upload while one is running', () => {
          const { fixture } = failedCommit();
          const retry = toast()!.action!;
          service.uploadCsv.mockClear();
          service.uploadCsv.mockReturnValue(new Subject());
          fixture.componentInstance.commit();
          expect(service.uploadCsv).toHaveBeenCalledTimes(1);
          retry.run();
          expect(service.uploadCsv).toHaveBeenCalledTimes(1);
        });

        it('重試 on a stale recalc failure does not POST once the status is completed, and a later status dismisses the toast', () => {
          vi.useFakeTimers();
          const fixture = partialAfterRunning([{ name: 'networth_backfill', status: 'failed' }]);
          expect(toast()?.action?.label).toBe('重試');
          const retry = toast()!.action!;
          service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'completed' }));
          (fixture.componentInstance as unknown as { startPolling(): void }).startPolling();
          expect(toast()).toBeNull();
          retry.run();
          expect(service.triggerRecalc).not.toHaveBeenCalled();
          fixture.destroy();
        });

        describe('an unresolved recalc failure across status polls', () => {
          const failedX = [{ name: 'networth_backfill', status: 'failed' }];
          const poll = (fixture: { componentInstance: unknown }) => (fixture.componentInstance as { startPolling(): void }).startPolling();

          it('a quote-refresh poll that reads the same partial keeps the same toast, and 重試 still works', () => {
            vi.useFakeTimers();
            service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
            const fixture = setup();
            const partial = { kind: 'import', state: 'partial', steps: failedX, quote_refresh: { state: 'running' } };
            service.getRecalcStatus.mockReturnValue(of(partial));
            vi.advanceTimersByTime(5000);
            const first = toast();
            expect(first?.action?.label).toBe('重試');
            vi.advanceTimersByTime(5000);
            expect(service.getRecalcStatus.mock.calls.length).toBeGreaterThanOrEqual(3);
            expect(toast()).toBe(first);
            service.triggerRecalc.mockReturnValue(new Subject());
            toast()!.action!.run();
            expect(service.triggerRecalc).toHaveBeenCalledTimes(1);
            fixture.destroy();
          });

          it('a later completed status dismisses it', () => {
            vi.useFakeTimers();
            const fixture = partialAfterRunning(failedX);
            expect(toast()?.kind).toBe('error');
            service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'completed' }));
            poll(fixture);
            expect(toast()).toBeNull();
            fixture.destroy();
          });

          it('a toast the user closed does not come back on an identical poll', () => {
            vi.useFakeTimers();
            const fixture = partialAfterRunning(failedX);
            TestBed.inject(ToastService).dismiss(toast()!.id);
            expect(toast()).toBeNull();
            poll(fixture);
            expect(toast()).toBeNull();
            fixture.destroy();
          });

          it('a different failure replaces the toast with the new one', () => {
            vi.useFakeTimers();
            const fixture = partialAfterRunning(failedX);
            const first = toast();
            service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'partial', steps: [{ name: 'symbol_map_backfill', status: 'failed' }] }));
            poll(fixture);
            expect(toast()).not.toBe(first);
            expect(toast()?.text).toContain('失敗步驟：');
            expect(toast()?.text).not.toBe(first?.text);
            expect(toast()?.action?.label).toBe('重試');
            fixture.destroy();
          });
        });

        it('重試 while the recalc is running shows 進行中 again', () => {
          vi.useFakeTimers();
          service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
          const fixture = setup();
          fixture.componentInstance.retryRecalc();
          expect(toast()).toMatchObject({ kind: 'progress', text: '資料重算執行中…' });
          expect(service.triggerRecalc).not.toHaveBeenCalled();
          fixture.destroy();
        });

        it('a restart during an in-flight status read keeps polling afterwards', () => {
          vi.useFakeTimers();
          const first$ = new Subject<unknown>();
          service.getRecalcStatus.mockReturnValue(first$);
          const fixture = setup();
          expect(service.getRecalcStatus).toHaveBeenCalledTimes(1);
          (fixture.componentInstance as unknown as { startPolling(): void }).startPolling();
          expect(service.getRecalcStatus).toHaveBeenCalledTimes(1);
          service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
          first$.next({ state: 'idle' }); first$.complete();
          expect(service.getRecalcStatus).toHaveBeenCalledTimes(2);
          vi.advanceTimersByTime(5000);
          expect(service.getRecalcStatus).toHaveBeenCalledTimes(3);
          fixture.destroy();
        });

        it('partial with no retryable step and no deferred events keeps a neutral 失敗 text', () => {
          for (const steps of [[], [{ name: 'a', status: 'ok' }, { name: 'b', status: 'skipped' }]]) {
            TestBed.resetTestingModule();
            const fixture = partialAfterRunning(steps);
            expect(toast()?.text).toBe('資料重算尚未完成（失敗步驟：未知）');
            expect(toast()?.text).not.toContain('歷史股利權益已記錄');
            fixture.destroy();
          }
        });

        it('verifyOverrideSymbol is cancelled on destroy', () => {
          const verify$ = new Subject<unknown>();
          service.verifyOverrideSymbol.mockReturnValue(verify$);
          const fixture = setup();
          fixture.componentInstance.setOverride('台灣50正2', '0050');
          fixture.componentInstance.verifyName('台灣50正2', ['10/21']);
          expect(verify$.observed).toBe(true);
          fixture.destroy();
          expect(verify$.observed).toBe(false);
        });

        it('a late upload error after destroy shows 失敗 without 重試', () => {
          const commit$ = new Subject<ImportResult>();
          const fixture = setup();
          fixture.componentInstance.onSelect({ files: [new File(['x'], 'late.csv')] });
          service.uploadCsv.mockReturnValue(commit$);
          fixture.componentInstance.commit();
          fixture.destroy();
          commit$.error(new HttpErrorResponse({ status: 500 }));
          expect(toast()).toMatchObject({ kind: 'error', action: null });
          expect(toast()!.text).toMatch(/^匯入失敗：/);
        });
      });

      it('renders no p-toast', () => {
        const fixture = setup();
        expect(el(fixture).querySelector('p-toast')).toBeNull();
        fixture.destroy();
      });
    });

    it('重算資料 is enabled once the recalc settles and triggers one recalc', () => {
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed', steps: [{ name: 'dividend_auto_record', status: 'failed', error: 'x' }] }));
      service.triggerRecalc.mockReturnValue(new Subject());
      const fixture = setup();
      const rerun = Array.from(recalcCard(fixture)!.querySelectorAll<HTMLButtonElement>('button')).find(b => b.textContent?.trim() === '重算資料')!;
      expect(rerun.disabled).toBe(false);
      rerun.click(); rerun.click();
      expect(service.triggerRecalc).toHaveBeenCalledTimes(1);
    });
  });

  describe('type from the query', () => {
    it('?type=broker selects 券商對帳單, hides the header checkbox and shows the broker hint', () => {
      const fixture = setup({ type: 'broker' });
      expect(fixture.componentInstance.type()).toBe('broker');
      expect(selectedType(fixture)).toBe('券商對帳單');
      expect(headerCheckbox(fixture)).toBeUndefined();
      expect(text(fixture)).toContain('券商對帳單（交易＋現金流）');
      expect(text(fixture)).not.toContain('支援自動偵測：國泰證券');
      expect(navigate).not.toHaveBeenCalled();
    });

    it('?type=dividends selects 股利 with the generic hint and the header checkbox', () => {
      const fixture = setup({ type: 'dividends' });
      expect(fixture.componentInstance.type()).toBe('dividends');
      expect(selectedType(fixture)).toBe('股利');
      expect(headerCheckbox(fixture)).toBeDefined();
      expect(text(fixture)).toContain('通用欄位格式（日期、名稱、買賣、股數、價格）');
      expect(text(fixture)).toContain('支援自動偵測：國泰證券');
    });

    it('an unknown ?type= falls back to 交易', () => {
      const fixture = setup({ type: 'x' });
      expect(fixture.componentInstance.type()).toBe('transactions');
      expect(selectedType(fixture)).toBe('交易');
    });

    it('a later query change switches the type without reloading or writing the param back', () => {
      const fixture = setup();
      const component = fixture.componentInstance;
      query$.next(convertToParamMap({ type: 'dividends' }));
      fixture.detectChanges();
      expect(component.type()).toBe('dividends');
      expect(selectedType(fixture)).toBe('股利');
      query$.next(convertToParamMap({}));
      fixture.detectChanges();
      expect(component.type()).toBe('transactions');
      expect(navigate).not.toHaveBeenCalled();
    });

    it('a query change with a file re-previews on the new endpoint', () => {
      const fixture = setup();
      const file = new File(['x'], 'a.csv');
      fixture.componentInstance.onSelect({ files: [file] });
      query$.next(convertToParamMap({ type: 'broker' }));
      expect(service.uploadBrokerCsv).toHaveBeenLastCalledWith(file, true);
      expect(fixture.componentInstance.file()).toBe(file);
    });
  });

  describe('commit and type changes', () => {
    it('commit() holds step 3 while the request is pending and after it lands', () => {
      const commit$ = new Subject<ImportResult>();
      const fixture = setup();
      const component = fixture.componentInstance;
      component.onSelect({ files: [new File(['x'], 'a.csv')] });
      service.uploadCsv.mockReturnValue(commit$);
      component.commit();
      fixture.detectChanges();
      expect(service.uploadCsv).toHaveBeenLastCalledWith('transactions', expect.any(File), false, true, {}, []);
      expect(component.committing()).toBe(true);
      expect(component.step()).toBe(3);
      expect(activeStep(fixture)).toContain('匯入並重算');
      commit$.next({ ...preview, dry_run: false }); commit$.complete();
      fixture.detectChanges();
      expect(component.committing()).toBe(false);
      expect(component.committed()).toBe(true);
      expect(component.step()).toBe(3);
    });

    it('a failed commit leaves committing without marking it committed', () => {
      const fixture = setup({ type: 'broker' });
      const component = fixture.componentInstance;
      component.onSelect({ files: [new File(['x'], 'a.csv')] });
      service.uploadBrokerCsv.mockReturnValue(throwError(() => ({ status: 500, error: { detail: 'boom' } })));
      component.commit();
      expect(service.uploadBrokerCsv).toHaveBeenLastCalledWith(expect.any(File), false);
      expect(component.committing()).toBe(false);
      expect(component.committed()).toBe(false);
      expect(component.step()).toBe(2);
    });

    it('a ?type= change during a dry-run cancels the stale preview and re-previews on the new endpoint', () => {
      const stale$ = new Subject<ImportResult>();
      service.uploadCsv.mockReturnValue(stale$);
      const fixture = setup();
      const component = fixture.componentInstance;
      const file = new File(['x'], 'a.csv');
      component.onSelect({ files: [file] });
      expect(component.busy()).toBe(true);
      query$.next(convertToParamMap({ type: 'broker' }));
      stale$.next(preview);
      expect(component.result()).toBeNull();
      expect(service.uploadBrokerCsv).toHaveBeenCalledWith(file, true);
      expect(component.brokerResult()).toEqual(brokerPreview);
      expect(component.type()).toBe('broker');
    });

    it('a ?type= change ignored during a commit writes the current type back once the commit settles', () => {
      const commit$ = new Subject<ImportResult>();
      const fixture = setup();
      const component = fixture.componentInstance;
      component.onSelect({ files: [new File(['x'], 'a.csv')] });
      service.uploadCsv.mockReturnValue(commit$);
      component.commit();
      query$.next(convertToParamMap({ type: 'dividends' }));
      expect(component.type()).toBe('transactions');
      expect(navigate).not.toHaveBeenCalled();
      commit$.next({ ...preview, dry_run: false }); commit$.complete();
      expect(component.type()).toBe('transactions');
      expect(component.committed()).toBe(true);
      expect(navigate).toHaveBeenCalledWith([], { queryParams: { type: 'transactions' }, replaceUrl: true });
    });
  });

  describe('the 通知 centre after a write (the 匯入 task and dot follow at once)', () => {
    it('pure reads never invalidate: a dry-run preview, a running → running poll', () => {
      vi.useFakeTimers();
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
      const fixture = setup();
      const component = fixture.componentInstance;
      component.onSelect({ files: [new File(['x'], '測試匯入.csv')] });
      component.preview();
      vi.advanceTimersByTime(5000);
      vi.advanceTimersByTime(5000);
      expect(service.getRecalcStatus.mock.calls.length).toBeGreaterThanOrEqual(3);
      expect(center.invalidate).not.toHaveBeenCalled();
      fixture.destroy();
    });

    it('opening the page on a failed recalc (a read) does not invalidate', () => {
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed' }));
      setup();
      expect(service.getRecalcStatus).toHaveBeenCalled();
      expect(center.invalidate).not.toHaveBeenCalled();
    });

    it('a commit settling invalidates once: not before its answer, once on success, once on an error', () => {
      const commit$ = new Subject<ImportResult>();
      const fixture = setup();
      const component = fixture.componentInstance;
      component.onSelect({ files: [new File(['x'], '測試匯入.csv')] });
      service.uploadCsv.mockReturnValue(commit$);
      component.commit();
      expect(center.invalidate).not.toHaveBeenCalled();
      commit$.next({ ...preview, dry_run: false, recalc_scheduled: true }); commit$.complete();
      expect(center.invalidate).toHaveBeenCalledTimes(1);

      service.uploadCsv.mockReturnValue(of(preview));
      component.onSelect({ files: [new File(['y'], '測試匯入.csv')] });
      expect(center.invalidate).toHaveBeenCalledTimes(1);
      service.uploadCsv.mockReturnValue(throwError(() => new HttpErrorResponse({ status: 500 })));
      component.commit();
      expect(center.invalidate).toHaveBeenCalledTimes(2);
    });

    it('starting the recalc invalidates once when the trigger settles, ok or error', () => {
      const fixture = setup();
      const component = fixture.componentInstance;
      const trigger$ = new Subject<unknown>();
      service.triggerRecalc.mockReturnValueOnce(trigger$).mockReturnValueOnce(throwError(() => new HttpErrorResponse({ status: 500 })));
      component.retryRecalc();
      expect(center.invalidate).not.toHaveBeenCalled();
      trigger$.next({}); trigger$.complete();
      expect(center.invalidate).toHaveBeenCalledTimes(1);

      component.retryRecalc();
      expect(center.invalidate).toHaveBeenCalledTimes(2);
    });

    it('the polled recalc leaving running invalidates once; the polls after it add nothing', () => {
      vi.useFakeTimers();
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
      const fixture = setup();
      vi.advanceTimersByTime(5000);
      expect(center.invalidate).not.toHaveBeenCalled();
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed', quote_refresh: { state: 'running' } }));
      vi.advanceTimersByTime(5000);
      expect(center.invalidate).toHaveBeenCalledTimes(1);
      // Still polling for the quotes: the same failed import state again is not a change.
      vi.advanceTimersByTime(5000);
      vi.advanceTimersByTime(5000);
      expect(center.invalidate).toHaveBeenCalledTimes(1);
      fixture.destroy();
    });
  });

  describe('steps strip', () => {
    it('shows step 1 before a file, 2 after a dry-run result and 3 while committing or committed', () => {
      const fixture = setup();
      const component = fixture.componentInstance;
      const steps = el(fixture).querySelectorAll('ol[aria-label="匯入步驟"] li');
      expect(Array.from(steps).map(s => s.textContent?.replace(/\s+/g, ''))).toEqual([
        expect.stringContaining('選擇檔案'), expect.stringContaining('預覽與確認'), expect.stringContaining('匯入並重算寫入後自動重算'),
      ]);
      expect(activeStep(fixture)).toContain('選擇檔案');
      component.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      expect(component.step()).toBe(2);
      expect(activeStep(fixture)).toContain('預覽與確認');
      expect(el(fixture).querySelector('ol[aria-label="匯入步驟"] li.done')?.textContent).toContain('選擇檔案');
      component.committing.set(true);
      fixture.detectChanges();
      expect(activeStep(fixture)).toContain('匯入並重算');
      expect(el(fixture).querySelectorAll('ol[aria-label="匯入步驟"] li.done').length).toBe(2);
      component.committing.set(false);
      component.committed.set(true);
      fixture.detectChanges();
      expect(component.step()).toBe(3);
    });
  });

  describe('檔案 card', () => {
    it('a 交易 file posts a dry-run with the header flag and shows the chip with the Cathay format', () => {
      service.uploadCsv.mockReturnValue(of({ ...preview, parsed: 42, csv_format: 'cathay' }));
      const fixture = setup();
      const file = new File(['x'], 'cathay.csv');
      fixture.componentInstance.onSelect({ files: [file] });
      fixture.detectChanges();
      expect(service.uploadCsv).toHaveBeenCalledWith('transactions', file, true, true, {}, []);
      expect(service.uploadBrokerCsv).not.toHaveBeenCalled();
      expect(el(fixture).querySelector('app-file-chip')?.textContent).toContain('cathay.csv');
      expect(text(fixture)).toContain('42 列 · 偵測格式：國泰證券');
      expect(el(fixture).querySelector('select')).toBeNull();
    });

    it('a 券商對帳單 file posts uploadBrokerCsv without overrides and shows the detected broker', () => {
      const fixture = setup({ type: 'broker' });
      const file = new File(['x'], 'ft.csv');
      fixture.componentInstance.onSelect({ files: [file] });
      fixture.detectChanges();
      expect(service.uploadBrokerCsv).toHaveBeenCalledWith(file, true);
      expect(service.uploadCsv).not.toHaveBeenCalled();
      expect(fixture.componentInstance.brokerResult()).toEqual(brokerPreview);
      expect(text(fixture)).toContain('2 列 · 偵測格式：SCHWAB');
      expect(text(fixture)).not.toContain('將以通用手動 CSV 解析');
    });

    it('an unknown broker header shows manual with the generic-CSV warning', () => {
      service.uploadBrokerCsv.mockReturnValue(of({ ...brokerPreview, detected_broker: null }));
      const fixture = setup({ type: 'broker' });
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'm.csv')] });
      fixture.detectChanges();
      expect(text(fixture)).toContain('偵測格式：manual');
      expect(text(fixture)).toContain('將以通用手動 CSV 解析');
    });

    it('switching type with a file re-previews on the new endpoint and clears overrides', () => {
      const fixture = setup();
      const component = fixture.componentInstance;
      const file = new File(['x'], 'a.csv');
      component.onSelect({ files: [file] });
      component.setOverride('台積電', '2330');
      fixture.detectChanges();
      typeButton(fixture, '券商對帳單').click();
      fixture.detectChanges();
      expect(service.uploadBrokerCsv).toHaveBeenLastCalledWith(file, true);
      expect(component.nameOverrides()).toEqual({});
      expect(component.result()).toBeNull();
      expect(component.brokerResult()).toEqual(brokerPreview);
      expect(navigate).toHaveBeenCalledWith([], { queryParams: { type: 'broker' }, replaceUrl: true });
      typeButton(fixture, '交易').click();
      fixture.detectChanges();
      expect(service.uploadCsv).toHaveBeenLastCalledWith('transactions', file, true, true, {}, []);
      expect(component.brokerResult()).toBeNull();
    });

    it('unchecking 首列為欄位名稱 re-previews with has_header=false', () => {
      const fixture = setup();
      const file = new File(['x'], 'a.csv');
      fixture.componentInstance.onSelect({ files: [file] });
      fixture.detectChanges();
      headerSwitch(fixture)!.click();
      fixture.detectChanges();
      expect(service.uploadCsv).toHaveBeenLastCalledWith('transactions', file, true, false, {}, []);
    });

    it('renders 首列為欄位名稱 as a switch that is on by default and disabled while busy', () => {
      const pending$ = new Subject<ImportResult>();
      service.uploadCsv.mockReturnValue(pending$);
      const fixture = setup();
      expect(el(fixture).querySelector('label.header-check [role="switch"][aria-checked="true"]')).not.toBeNull();
      expect(headerSwitch(fixture)!.disabled).toBe(false);
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] }); // preview in flight, never flushed
      fixture.detectChanges();
      expect(fixture.componentInstance.busy()).toBe(true);
      expect(headerSwitch(fixture)!.disabled).toBe(true);
    });

    it('hides the switch for 券商對帳單', () => {
      const fixture = setup();
      typeButton(fixture, '券商對帳單').click();
      fixture.detectChanges();
      expect(el(fixture).querySelector('label.header-check')).toBeNull();
    });

    it('renders no footer before a file is chosen', () => {
      const fixture = setup();
      expect(el(fixture).querySelector('.imp-footer')).toBeNull();
      expect(button(fixture, '確認匯入')).toBeUndefined();
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      expect(el(fixture).querySelector('.imp-footer')).not.toBeNull();
    });

    it('更換檔案 opens the native file input', () => {
      const fixture = setup();
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      const input = el(fixture).querySelector<HTMLInputElement>('input[type="file"]')!;
      const click = vi.spyOn(input, 'click').mockImplementation(() => undefined);
      button(fixture, '更換檔案')!.click();
      expect(click).toHaveBeenCalledTimes(1);
    });

    it('移除檔案 clears the file, results and overrides', () => {
      const fixture = setup({ type: 'broker' });
      const component = fixture.componentInstance;
      component.onSelect({ files: [new File(['x'], 'a.csv')] });
      component.committed.set(true);
      fixture.detectChanges();
      el(fixture).querySelector<HTMLButtonElement>('button[aria-label="移除檔案"]')!.click();
      fixture.detectChanges();
      expect(component.file()).toBeNull();
      expect(component.brokerResult()).toBeNull();
      expect(component.result()).toBeNull();
      expect(component.committed()).toBe(false);
      expect(el(fixture).querySelector('app-file-chip')).toBeNull();
      expect(el(fixture).querySelector('.dropzone')).not.toBeNull();
      expect(component.step()).toBe(1);
    });

    it('a broker HTTP error keeps the file and surfaces the row errors', () => {
      service.uploadBrokerCsv.mockReturnValue(throwError(() => ({ status: 422, error: { errors: [{ row_index: 4, reason: 'bad date' }] } })));
      const fixture = setup({ type: 'broker' });
      const file = new File(['x'], 'a.csv');
      fixture.componentInstance.onSelect({ files: [file] });
      fixture.detectChanges();
      expect(fixture.componentInstance.file()).toBe(file);
      expect(fixture.componentInstance.uploadErrors()).toEqual([{ row_index: 4, reason: 'bad date' }]);
      expect(text(fixture)).toContain('bad date');
    });
  });

  describe('預覽 / 需要修正的列 / 確認股票代號 / footer', () => {
    const card = (fixture: { nativeElement: HTMLElement }, cls: string) => el(fixture).querySelector<HTMLElement>(`app-bento.${cls}`);
    const norm = (t: string | null | undefined) => (t ?? '').replace(/\s+/g, ' ').trim();
    const cells = (tr: Element | null | undefined) => Array.from(tr?.querySelectorAll('td') ?? []).map(td => norm(td.textContent));
    const heads = (table: Element | null | undefined) => Array.from(table?.querySelectorAll('th') ?? []).map(th => norm(th.textContent));
    const commitButton = (fixture: { nativeElement: HTMLElement }) =>
      Array.from(el(fixture).querySelectorAll<HTMLButtonElement>('.imp-footer button')).find(b => norm(b.textContent).startsWith('確認匯入'))!;
    function withFile(result: ImportResult, query: Record<string, string> = {}) {
      service.uploadCsv.mockReturnValue(of(result));
      const fixture = setup(query);
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      return fixture;
    }
    function withBrokerFile(result: BrokerCsvImportResult) {
      service.uploadBrokerCsv.mockReturnValue(of(result));
      const fixture = setup({ type: 'broker' });
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'ft.csv')] });
      fixture.detectChanges();
      return fixture;
    }

    it('renders the 預覽 card with the wire-rule count tags, the 交易 grid and per-row results', () => {
      const fixture = withFile(genericPreview);
      const preview = card(fixture, 'preview-card')!;
      expect(norm(preview.querySelector('h2')?.textContent)).toBe('預覽');
      expect(Array.from(preview.querySelectorAll('.count-tags app-tag')).map(t => norm(t.textContent))).toEqual(['解析 41', '重複 3', '錯誤 1']);
      expect(heads(preview.querySelector('table'))).toEqual(['日期', '股票', '買賣', '股數', '價格', '結果']);
      const rows = Array.from(preview.querySelectorAll('tbody tr'));
      expect(rows.length).toBe(3);
      expect(cells(rows[0])).toEqual(['2026-10-20', '台積電2330', '買進', '100', '1075.00', '新增']);
      expect(norm(rows[0].querySelector('.c-stock small')?.textContent)).toBe('2330');
      expect(cells(rows[1])[1]).toBe('台灣50正2');
      expect(rows[1].querySelector('.c-stock small')).toBeNull();
      expect(norm(rows[0].querySelector('app-side-tag')?.textContent)).toBe('買進');
      expect(norm(rows[2].querySelector('app-side-tag')?.textContent)).toBe('賣出');
      expect(rows.map(r => norm(r.querySelector('td:last-child app-tag')?.textContent))).toEqual(['新增', '代號待確認', '錯誤']);
      expect(rows[1].querySelector('app-tag .tag-warning')).not.toBeNull();
      expect(rows[2].querySelector('app-tag .tag-danger')).not.toBeNull();
      // Without row statuses nothing is a duplicate, so nothing is dimmed (an error row is not).
      expect(preview.querySelector('.dimmed')).toBeNull();
      expect(norm(commitButton(fixture).textContent)).toBe('確認匯入 38 筆');
    });

    it('股利 swaps 買賣 / 股數 / 價格 for 股利金額 / 入帳日', () => {
      const fixture = withFile({ ...preview, rows: [csvRow(2, { ex_dividend_date: '2026-09-04', symbol: '2330', amount: '25', received_date: '2026-10-09' })] }, { type: 'dividends' });
      const table = card(fixture, 'preview-card')!.querySelector('table');
      expect(heads(table)).toEqual(['日期', '股票', '股利金額', '入帳日', '結果']);
      expect(cells(table?.querySelector('tbody tr'))).toEqual(['2026-09-04', '2330', '25', '2026-10-09', '新增']);
    });

    it('a Cathay dry-run reads would_insert / would_skip_duplicate', () => {
      const fixture = withFile({ ...genericPreview, csv_format: 'cathay', skipped_duplicates: 0, would_insert: 38, would_skip_duplicate: 3 });
      expect(Array.from(card(fixture, 'preview-card')!.querySelectorAll('.count-tags app-tag')).map(t => norm(t.textContent)))
        .toEqual(['解析 41', '重複 3', '錯誤 1']);
      expect(norm(commitButton(fixture).textContent)).toBe('確認匯入 38 筆');
    });

    function dryRunToast(query: Record<string, string>): string {
      const fixture = setup(query);
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      return String(TestBed.inject(ToastService).current()?.text);
    }

    it('a Cathay dry-run toast reads the preview counts, not created / skipped_duplicates', () => {
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, csv_format: 'cathay', created: 0, skipped_duplicates: 0, would_insert: 38, would_skip_duplicate: 3 }));
      const detail = dryRunToast({});
      expect(detail).toContain('預覽完成：');
      expect(detail).toContain('可新增 38；重複 3；錯誤 1');
      expect(detail).not.toContain('可新增 0');
    });

    it('a broker dry-run toast counts the row statuses, not the wire counts', () => {
      service.uploadBrokerCsv.mockReturnValue(of({ ...brokerNested, counts: { created: 0, skipped: 0, rejected: 0 } }));
      expect(dryRunToast({ type: 'broker' })).toBe('預覽完成：可新增 2；重複 1；錯誤 0');
    });

    it('rows with status: duplicates are dimmed and counted, N is the number of new rows', () => {
      const fixture = withFile({
        ...genericPreview, skipped_duplicates: 9, unresolved_names: [],
        rows: [
          csvRow(2, { name: 'A', type: 'BUY' }, 'new'), csvRow(3, { name: 'B', type: 'BUY' }, 'new'),
          csvRow(4, { name: 'C', type: 'BUY' }, 'duplicate'), csvRow(5, { name: 'D', type: 'BUY' }, 'unresolved'), csvRow(6, { name: 'E', type: 'BUY' }, 'error'),
        ],
      });
      const preview = card(fixture, 'preview-card')!;
      expect(norm(preview.querySelectorAll('.count-tags app-tag')[1].textContent)).toBe('重複 1');
      const rows = Array.from(preview.querySelectorAll('tbody tr'));
      expect(rows.map(r => norm(r.querySelector('td:last-child')?.textContent))).toEqual(['新增', '新增', '重複 · 略過', '代號待確認', '錯誤']);
      expect(rows.map(r => r.classList.contains('dimmed'))).toEqual([false, false, true, false, false]);
      expect(norm(commitButton(fixture).textContent)).toBe('確認匯入 2 筆');
    });

    it('a Cathay preview with rehash rows shows 更新 (not dimmed, with the hint), an 更新 tag, and N excludes them', () => {
      const fixture = withFile({
        ...genericPreview, csv_format: 'cathay', parsed: 4, skipped_duplicates: 0, would_insert: 1, would_skip_duplicate: 1, would_rehash: 2,
        errors: [], unresolved_names: [],
        rows: [
          csvRow(2, { name: 'A', type: 'BUY' }, 'new'), csvRow(3, { name: 'B', type: 'BUY' }, 'duplicate'),
          csvRow(4, { name: 'C', type: 'BUY' }, 'rehash'), csvRow(5, { name: 'D', type: 'SELL' }, 'rehash'),
        ],
      });
      const preview = card(fixture, 'preview-card')!;
      expect(Array.from(preview.querySelectorAll('.count-tags app-tag')).map(t => norm(t.textContent)))
        .toEqual(['解析 4', '重複 1', '更新 2', '錯誤 0']);
      const rows = Array.from(preview.querySelectorAll('tbody tr'));
      expect(rows.map(r => norm(r.querySelector('td:last-child app-tag')?.textContent))).toEqual(['新增', '重複 · 略過', '更新', '更新']);
      expect(rows.map(r => r.classList.contains('dimmed'))).toEqual([false, true, false, false]);
      const hint = '既有交易原地更新：指紋、多空、當沖標記與現金腳';
      expect(rows[2].querySelector('td:last-child app-tag')?.getAttribute('title')).toBe(hint);
      expect(norm(rows[2].querySelector('td:last-child .sr-only')?.textContent)).toContain(hint);
      expect(rows[0].querySelector('td:last-child app-tag')?.hasAttribute('title')).toBe(false);
      expect(rows[0].querySelector('td:last-child .sr-only')).toBeNull();
      expect(norm(commitButton(fixture).textContent)).toBe('確認匯入 1 筆');
    });

    it('a preview without rehash rows shows no 更新 tag', () => {
      const fixture = withFile({ ...genericPreview, csv_format: 'cathay', skipped_duplicates: 0, would_insert: 38, would_skip_duplicate: 3, would_rehash: 0 });
      const tags = Array.from(card(fixture, 'preview-card')!.querySelectorAll('.count-tags app-tag')).map(t => norm(t.textContent));
      expect(tags).toEqual(['解析 41', '重複 3', '錯誤 1']);
      expect(tags.some(t => t.startsWith('更新'))).toBe(false);
    });

    it('券商 dry-run renders the transactions and 現金流 tables from the nested payload without a created count', () => {
      const fixture = withBrokerFile(brokerNested);
      const preview = card(fixture, 'preview-card')!;
      const tables = preview.querySelectorAll('table');
      expect(tables.length).toBe(2);
      expect(heads(tables[0])).toEqual(['日期', '股票', '買賣', '股數', '價格', '結果']);
      expect(heads(tables[1])).toEqual(['日期', '類型', '金額', '幣別']);
      const tx = tables[0].querySelectorAll('tbody tr');
      expect(cells(tx[0])).toEqual(['2026-06-05', 'MSFT', '買進', '2', '321.50', '新增']);
      expect(tx[0].classList.contains('dimmed')).toBe(false);
      expect(tx[1].classList.contains('dimmed')).toBe(true);
      expect(norm(tx[1].textContent)).toContain('重複 · 略過');
      expect(cells(tables[1].querySelector('tbody tr'))).toEqual(['2026-06-05', 'deposit', '2500.00', 'USD']);
      expect(Array.from(preview.querySelectorAll('.count-tags app-tag')).map(t => norm(t.textContent))).toEqual(['解析 3', '重複 1', '錯誤 0']);
      expect(norm(preview.textContent)).not.toMatch(/可新增|已新增/);
      expect(norm(commitButton(fixture).textContent)).toBe('確認匯入 2 筆');
      expect(text(fixture)).not.toContain('確認股票代號');
    });

    it('需要修正的列 lists the 200-body errors and keeps the file', () => {
      const fixture = withBrokerFile({ ...brokerNested, errors: [{ row_index: 3, reason: 'missing FX rate for 2026-06-02 USD' }] });
      const fix = card(fixture, 'fix-card')!;
      expect(norm(fix.querySelector('h2')?.textContent)).toBe('需要修正的列');
      expect(Array.from(fix.querySelectorAll('.fix-line')).map(l => norm(l.textContent)))
        .toEqual(['第 3 列 · missing FX rate for 2026-06-02 USD · 此列會被略過']);
      expect(fixture.componentInstance.file()).not.toBeNull();
    });

    it('需要修正的列 lists the errors of an HTTP error body and keeps the file', () => {
      service.uploadBrokerCsv.mockReturnValue(throwError(() => ({ status: 422, error: { errors: [{ row_index: 3, reason: 'missing FX rate for 2026-06-02 USD' }] } })));
      const fixture = setup({ type: 'broker' });
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'cs.csv')] });
      fixture.detectChanges();
      expect(Array.from(card(fixture, 'fix-card')!.querySelectorAll('.fix-line')).map(l => norm(l.textContent)))
        .toEqual(['第 3 列 · missing FX rate for 2026-06-02 USD · 此列會被略過']);
      expect(fixture.componentInstance.file()).not.toBeNull();
    });

    it('a string detail in the HTTP error body is shown under 需要修正的列 and keeps the file', () => {
      service.uploadCsv.mockReturnValue(throwError(() => ({ status: 400, error: { detail: 'CSV 編碼不是 UTF-8' } })));
      const fixture = setup();
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      expect(norm(card(fixture, 'fix-card')?.textContent)).toContain('CSV 編碼不是 UTF-8');
      expect(fixture.componentInstance.file()).not.toBeNull();
    });

    it('a shared {code, message, trace_id} body from 預覽 is shown under 需要修正的列 without a row prefix; file and chip stay', () => {
      service.uploadCsv.mockReturnValue(throwError(() => ({ status: 400, error: { code: 400, message: 'missing column trade_date', trace_id: null } })));
      const fixture = setup();
      const file = new File(['x'], 'a.csv');
      fixture.componentInstance.onSelect({ files: [file] });
      fixture.detectChanges();
      expect(Array.from(card(fixture, 'fix-card')!.querySelectorAll('.fix-line')).map(l => norm(l.textContent)))
        .toEqual(['missing column trade_date']);
      expect(fixture.componentInstance.file()).toBe(file);
      expect(el(fixture).querySelector('app-file-chip')).not.toBeNull();
    });

    it('a pydantic 422 detail array is one reason line, never 第 0 列 rows', () => {
      service.uploadCsv.mockReturnValue(throwError(() => ({ status: 422, error: { detail: [{ loc: ['body', 'file'], msg: 'Field required', type: 'missing' }] } })));
      const fixture = setup();
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      expect(fixture.componentInstance.uploadErrors()).toEqual([]);
      expect(Array.from(card(fixture, 'fix-card')!.querySelectorAll('.fix-line')).map(l => norm(l.textContent)))
        .toEqual(['Field required']);
    });

    it('a whole-batch Cathay commit error (row_index 0) renders the reason alone', () => {
      const fixture = withFile(genericPreview);
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, dry_run: false, created: 0, errors: [{ row_index: 0, message: 'IntegrityError: duplicate key' }] }));
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(Array.from(card(fixture, 'fix-card')!.querySelectorAll('.fix-line')).map(l => norm(l.textContent)))
        .toEqual(['IntegrityError: duplicate key']);
    });

    it('確認匯入 is disabled right after a commit that keeps the file; 重新預覽 returns to step 2 and re-arms it with the new N', () => {
      const rows = (a: ImportRow['status'], b: ImportRow['status']) => [csvRow(2, { name: 'A', type: 'BUY' }, a), csvRow(3, { name: 'B', type: 'BUY' }, b)];
      const fixture = withFile({ ...preview, rows: rows('new', 'new') });
      expect(norm(commitButton(fixture).textContent)).toBe('確認匯入 2 筆');
      service.uploadCsv.mockReturnValue(of({
        ...preview, dry_run: false, created: 1, errors: [{ row_index: 3, message: 'bad' }], rows: rows('new', 'error'),
      }));
      commitButton(fixture).click();
      fixture.detectChanges();
      const component = fixture.componentInstance;
      expect(component.file()).not.toBeNull();
      expect(component.committed()).toBe(true);
      expect(activeStep(fixture)).toContain('匯入並重算');
      expect(commitButton(fixture).disabled).toBe(true);
      service.uploadCsv.mockReturnValue(of({ ...preview, rows: rows('duplicate', 'new') }));
      button(fixture, '重新預覽')!.click();
      fixture.detectChanges();
      expect(component.committed()).toBe(false);
      expect(component.step()).toBe(2);
      expect(activeStep(fixture)).toContain('預覽與確認');
      expect(el(fixture).querySelectorAll('ol[aria-label="匯入步驟"] li.done').length).toBe(1);
      expect(commitButton(fixture).disabled).toBe(false);
      expect(norm(commitButton(fixture).textContent)).toBe('確認匯入 1 筆');
    });

    it('the commit toast says 更新 {rehashed} 筆', () => {
      const fixture = withFile(genericPreview);
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, dry_run: false, created: 1, errors: [], rehashed: 2 }));
      commitButton(fixture).click();
      const detail = String(TestBed.inject(ToastService).current()?.text);
      expect(detail).toContain('更新 2 筆');
      expect(detail).not.toContain('重算指紋');
    });

    it('the commit toast lists 對帳單已涵蓋 {covered} 筆 when > 0', () => {
      const fixture = withFile(genericPreview);
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, dry_run: false, created: 1, errors: [], covered: 4 }));
      commitButton(fixture).click();
      const detail = String(TestBed.inject(ToastService).current()?.text);
      expect(detail).toContain('對帳單已涵蓋 4 筆');
    });

    it('確認股票代號 renders one block per name with meta, 驗證代號 and the confirmation checkbox', async () => {
      service.verifyOverrideSymbol.mockReturnValue(of({ status: 'name_mismatch', expected_name: '台灣50正2', fetched_name: '元大台灣50正2' }));
      const fixture = withFile(genericPreview);
      const component = fixture.componentInstance;
      const block = card(fixture, 'override-card')!.querySelector('.override-block')!;
      expect(norm(block.querySelector('.ov-name b')?.textContent)).toBe('台灣50正2 的股票代號');
      expect(norm(block.querySelector('.ov-name small')?.textContent)).toBe('3 筆 · 10/21、10/14、09/30');
      const input = block.querySelector<HTMLInputElement>('input[aria-label="台灣50正2 的股票代號"]')!;
      input.value = '00631L';
      input.dispatchEvent(new Event('input'));
      fixture.detectChanges();
      expect(component.nameOverrides()).toEqual({ 台灣50正2: '00631L' });
      Array.from(block.querySelectorAll<HTMLButtonElement>('button')).find(b => norm(b.textContent) === '驗證代號')!.click();
      fixture.detectChanges();
      expect(service.verifyOverrideSymbol).toHaveBeenCalledWith('台灣50正2', '00631L', '09/30');
      expect(norm(block.textContent)).toContain('名稱不符：元大台灣50正2');
      await fixture.whenStable();
      const confirm = Array.from(block.querySelectorAll('label')).find(l => l.textContent?.includes('確認使用此代號'))!.querySelector('input')!;
      confirm.click();
      fixture.detectChanges();
      expect(component.confirmedOverrides().has('台灣50正2')).toBe(true);
    });

    it('確認匯入 stays enabled with pending overrides and commits straight away when none is unverified', () => {
      const fixture = withFile(genericPreview);
      expect(fixture.componentInstance.pendingOverrideCount()).toBe(1);
      const commit = commitButton(fixture);
      expect(commit.disabled).toBe(false);
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, dry_run: false }));
      commit.click();
      expect(service.uploadCsv).toHaveBeenLastCalledWith('transactions', expect.any(File), false, true, {}, []);
    });

    it('an unverified override opens the 尚有代號未驗證 dialog and accepting submits the commit', () => {
      const fixture = withFile(genericPreview);
      const confirmation = fixture.debugElement.injector.get(ConfirmationService);
      const confirm = vi.spyOn(confirmation, 'confirm').mockImplementation((c: Confirmation) => { c.accept?.(); return confirmation; });
      fixture.componentInstance.setOverride('台灣50正2', '00631L');
      fixture.detectChanges();
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, dry_run: false }));
      commitButton(fixture).click();
      expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ header: '尚有代號未驗證' }));
      expect(service.uploadCsv).toHaveBeenLastCalledWith('transactions', expect.any(File), false, true, { 台灣50正2: '00631L' }, []);
    });

    it('確認匯入 is disabled without a result and while busy', () => {
      const pending$ = new Subject<ImportResult>();
      service.uploadCsv.mockReturnValue(pending$);
      const fixture = setup();
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      expect(commitButton(fixture).disabled).toBe(true);
      pending$.next(genericPreview); pending$.complete();
      fixture.detectChanges();
      expect(commitButton(fixture).disabled).toBe(false);
    });

    it('取消 clears the chip, detected format, preview, errors and symbol blocks', () => {
      const fixture = withFile(genericPreview);
      expect(card(fixture, 'preview-card')).not.toBeNull();
      expect(card(fixture, 'fix-card')).not.toBeNull();
      expect(card(fixture, 'override-card')).not.toBeNull();
      button(fixture, '取消')!.click();
      fixture.detectChanges();
      expect(el(fixture).querySelector('app-file-chip')).toBeNull();
      expect(text(fixture)).not.toContain('偵測格式');
      expect(card(fixture, 'preview-card')).toBeNull();
      expect(card(fixture, 'fix-card')).toBeNull();
      expect(card(fixture, 'override-card')).toBeNull();
      expect(el(fixture).querySelector('.imp-footer')).toBeNull();
      expect(fixture.componentInstance.step()).toBe(1);
    });

    it('a successful 券商 commit shows created / skipped / rejected, clears the file and keeps the result', () => {
      const fixture = withBrokerFile(brokerNested);
      service.uploadBrokerCsv.mockReturnValue(of({ ...brokerNested, detected_broker: 'IB', dry_run: false, counts: { created: 2, skipped: 1, rejected: 0 } }));
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(service.uploadBrokerCsv).toHaveBeenLastCalledWith(expect.any(File), false);
      expect(norm(card(fixture, 'preview-card')?.querySelector('.commit-counts')?.textContent)).toBe('已新增 2；重複 1；錯誤 0');
      expect(fixture.componentInstance.file()).toBeNull();
      expect(fixture.componentInstance.brokerResult()).not.toBeNull();
      expect(el(fixture).querySelector('app-file-chip')).toBeNull();
      expect(fixture.componentInstance.step()).toBe(3);
      expect(fixture.componentInstance.committed()).toBe(true);
      expect(activeStep(fixture)).toContain('匯入並重算');
      expect(recalcCard(fixture)).not.toBeNull();
    });

    it('券商: a parser row error lists row index and reason under 需要修正的列 and keeps the file (broker spec)', () => {
      service.uploadBrokerCsv.mockReturnValue(throwError(() => ({ status: 422, error: { errors: [{ row_index: 3, reason: 'missing FX rate for 2026-06-02 USD' }] } })));
      const fixture = setup({ type: 'broker' });
      const file = new File(['x'], 'ft.csv');
      fixture.componentInstance.onSelect({ files: [file] });
      fixture.detectChanges();
      const fix = card(fixture, 'fix-card')!;
      expect(norm(fix.querySelector('h2')?.textContent)).toBe('需要修正的列');
      expect(Array.from(fix.querySelectorAll('.fix-line')).map(l => norm(l.textContent)))
        .toEqual(['第 3 列 · missing FX rate for 2026-06-02 USD · 此列會被略過']);
      expect(fixture.componentInstance.file()).toBe(file);
      expect(el(fixture).querySelector('app-file-chip')).not.toBeNull();
    });

    it('a 券商 commit with row errors keeps the file', () => {
      const fixture = withBrokerFile(brokerNested);
      service.uploadBrokerCsv.mockReturnValue(of({ ...brokerNested, dry_run: false, counts: { created: 1, skipped: 1, rejected: 1 }, errors: [{ row_index: 3, reason: 'bad' }] }));
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(fixture.componentInstance.file()).not.toBeNull();
      expect(norm(card(fixture, 'preview-card')?.querySelector('.commit-counts')?.textContent)).toBe('已新增 1；重複 1；錯誤 1');
      expect(Array.from(card(fixture, 'fix-card')!.querySelectorAll('.fix-line')).map(l => norm(l.textContent))).toEqual(['第 3 列 · bad · 此列會被略過']);
    });

    it('a commit response with row statuses keeps 重複 · 略過 and .dimmed in the kept grid', () => {
      const fixture = withFile({ ...preview, rows: [csvRow(2, { name: 'A', type: 'BUY' }, 'new'), csvRow(3, { name: 'B', type: 'BUY' }, 'duplicate')] });
      service.uploadCsv.mockReturnValue(of({
        ...preview, dry_run: false, created: 1, skipped_duplicates: 1,
        rows: [csvRow(2, { name: 'A', type: 'BUY' }, 'new'), csvRow(3, { name: 'B', type: 'BUY' }, 'duplicate')],
      }));
      commitButton(fixture).click();
      fixture.detectChanges();
      const rows = Array.from(card(fixture, 'preview-card')!.querySelectorAll('tbody tr'));
      expect(rows.map(r => norm(r.querySelector('td:last-child')?.textContent))).toEqual(['新增', '重複 · 略過']);
      expect(rows.map(r => r.classList.contains('dimmed'))).toEqual([false, true]);
      expect(fixture.componentInstance.committed()).toBe(true);
    });

    it('a clean 交易 commit clears the file and hides 確認股票代號', () => {
      const fixture = withFile({ ...genericPreview, errors: [] });
      fixture.componentInstance.setOverride('台灣50正2', '00631L');
      fixture.componentInstance.localValidations.set(new Map([['台灣50正2', { status: 'verified' as const }]]));
      fixture.detectChanges();
      expect(card(fixture, 'override-card')).not.toBeNull();
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, dry_run: false, created: 38, errors: [], unresolved_names: [] }));
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(fixture.componentInstance.file()).toBeNull();
      expect(card(fixture, 'override-card')).toBeNull();
      expect(card(fixture, 'preview-card')).not.toBeNull();
    });

    it('keeps the footer with 取消 after a clean commit', () => {
      const fixture = withFile({ ...genericPreview, errors: [] });
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, dry_run: false, created: 38, errors: [], unresolved_names: [] }));
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(fixture.componentInstance.file()).toBeNull();
      expect(el(fixture).querySelector('.imp-footer')).not.toBeNull();
      expect(button(fixture, '取消')!.disabled).toBe(false);
      expect(commitButton(fixture).disabled).toBe(true);
      expect(button(fixture, '重新預覽')!.disabled).toBe(true);
      button(fixture, '取消')!.click();
      fixture.detectChanges();
      expect(el(fixture).querySelector('.imp-footer')).toBeNull();
      expect(fixture.componentInstance.result()).toBeNull();
    });

    it('a CSV commit with skipped_unresolved keeps the file and the 確認股票代號 card', () => {
      const fixture = withFile({ ...genericPreview, errors: [] });
      service.uploadCsv.mockReturnValue(of({ ...genericPreview, dry_run: false, created: 37, errors: [], skipped_unresolved: 3 }));
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(fixture.componentInstance.file()).not.toBeNull();
      expect(card(fixture, 'override-card')).not.toBeNull();
    });

    it('empty page: 重新預覽 is disabled without a file and 確認匯入 without a result', () => {
      const fixture = setup();
      expect(fixture.componentInstance.file()).toBeNull();
      service.uploadCsv.mockReturnValue(throwError(() => ({ status: 400, error: { detail: 'CSV 編碼不是 UTF-8' } })));
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      fixture.detectChanges();
      expect(fixture.componentInstance.file()).not.toBeNull();
      expect(fixture.componentInstance.activeResult()).toBeNull();
      expect(button(fixture, '重新預覽')!.disabled).toBe(false);
      expect(commitButton(fixture).disabled).toBe(true);
    });

    it('確認匯入 is disabled while a re-preview is in flight with a result shown', () => {
      const fixture = withFile(genericPreview);
      expect(commitButton(fixture).disabled).toBe(false);
      const again$ = new Subject<ImportResult>();
      service.uploadCsv.mockReturnValue(again$);
      button(fixture, '重新預覽')!.click();
      fixture.detectChanges();
      expect(fixture.componentInstance.activeResult()).not.toBeNull();
      expect(commitButton(fixture).disabled).toBe(true);
      again$.next(genericPreview); again$.complete();
      fixture.detectChanges();
      expect(commitButton(fixture).disabled).toBe(false);
    });
  });
  describe('banner, recent imports, side column', () => {
    const norm = (t: string | null | undefined) => (t ?? '').replace(/\s+/g, ' ').trim();
    const bannerText = (b: Element | null | undefined) =>
      b ? `${norm(b.querySelector('.banner-title')?.textContent)} / ${norm(b.querySelector('.banner-detail')?.textContent)}` : '';
    const banner = (fixture: { nativeElement: HTMLElement }) => bannerText(el(fixture).querySelector('app-banner.import-banner'));
    const history = () => TestBed.inject(ImportHistoryService);
    const NOW = new Date(2026, 9, 21, 22, 10);

    function commitWith(response: Observable<ImportResult>, name = 'a.csv') {
      vi.useFakeTimers({ toFake: ['Date'] });
      vi.setSystemTime(NOW);
      const fixture = setup();
      const component = fixture.componentInstance;
      component.onSelect({ files: [new File(['x'], name)] });
      service.uploadCsv.mockReturnValue(response);
      component.commit();
      fixture.detectChanges();
      return fixture;
    }

    it('a commit HTTP 500 records a failed attempt with the reason and shows banner (a)', () => {
      const fixture = commitWith(throwError(() => ({ status: 500, error: { detail: '伺服器錯誤' } })));
      expect(history().attempts()[0]).toMatchObject({ ok: false, file: 'a.csv', type: 'transactions', reason: '伺服器錯誤' });
      expect(banner(fixture)).toBe('最近一次匯入失敗 / 10/21 22:10 · a.csv · 伺服器錯誤，沒有寫入任何資料。');
    });

    it('a 200 commit with created 0 and one row error shows banner (a) with 有 1 列錯誤', () => {
      const fixture = commitWith(of({ ...preview, dry_run: false, created: 0, errors: [{ row_index: 4, message: '價格欄位為空' }] }));
      expect(history().attempts()[0]).toMatchObject({ ok: false, created: 0, errors: 1 });
      expect(banner(fixture)).toBe('最近一次匯入失敗 / 10/21 22:10 · a.csv · 有 1 列錯誤，沒有寫入任何資料。');
    });

    it('a partial commit (created 18 with 2 row errors) is a success: no banner, head ok', () => {
      const fixture = commitWith(of({
        ...preview, dry_run: false, created: 18,
        errors: [{ row_index: 4, message: 'x' }, { row_index: 5, message: 'y' }],
      }));
      expect(history().attempts()[0]).toMatchObject({ ok: true, created: 18, errors: 2 });
      expect(el(fixture).querySelector('.import-banner')).toBeNull();
      expect(text(fixture)).not.toContain('整批未寫入');
    });

    it('the next successful commit clears banner (a)', () => {
      const fixture = commitWith(throwError(() => ({ status: 500, error: { detail: 'boom' } })));
      expect(banner(fixture)).toContain('最近一次匯入失敗');
      service.uploadCsv.mockReturnValue(of({ ...preview, dry_run: false, created: 3 }));
      fixture.componentInstance.commit();
      fixture.detectChanges();
      expect(history().attempts().map(a => a.ok)).toEqual([true, false]);
      expect(el(fixture).querySelector('.import-banner')).toBeNull();
    });

    it('created 0 with no errors (all duplicates) records a success without a banner', () => {
      const fixture = commitWith(of({ ...preview, dry_run: false, created: 0, skipped_duplicates: 5, errors: [] }));
      expect(history().attempts()[0]).toMatchObject({ ok: true, created: 0 });
      expect(el(fixture).querySelector('.import-banner')).toBeNull();
    });

    it('a dry-run is not recorded', () => {
      const fixture = setup();
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
      expect(history().attempts()).toEqual([]);
    });

    it('a 券商 commit failure is recorded with the broker type', () => {
      const fixture = setup({ type: 'broker' });
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'ft.csv')] });
      service.uploadBrokerCsv.mockReturnValue(throwError(() => ({ status: 502 })));
      fixture.componentInstance.commit();
      expect(history().attempts()[0]).toMatchObject({ ok: false, file: 'ft.csv', type: 'broker', reason: 'HTTP 502' });
    });

    it('a 券商 200 commit records {ok: true, type: broker, created: counts.created} as the head attempt', () => {
      const fixture = setup({ type: 'broker' });
      fixture.componentInstance.onSelect({ files: [new File(['x'], 'ft.csv')] });
      service.uploadBrokerCsv.mockReturnValue(of({ ...brokerPreview, dry_run: false, counts: { created: 6, skipped: 1, rejected: 0 } }));
      fixture.componentInstance.commit();
      fixture.detectChanges();
      expect(history().attempts()[0]).toMatchObject({ ok: true, file: 'ft.csv', type: 'broker', created: 6, errors: 0 });
      expect(el(fixture).querySelector('.import-banner')).toBeNull();
    });

    const FAILED_HEAD = { at: NOW.toISOString(), file: 'a.csv', type: 'transactions', ok: false, created: 0, errors: 1, reason: null };

    it('a failed head attempt seeded in localStorage shows banner (a) on first load', () => {
      localStorage.setItem('hh-import-history', JSON.stringify([FAILED_HEAD]));
      const fixture = setup();
      expect(history().attempts()[0]).toMatchObject({ ok: false, file: 'a.csv' });
      expect(el(fixture).querySelectorAll('app-banner.import-banner').length).toBe(1);
      expect(banner(fixture)).toBe('最近一次匯入失敗 / 10/21 22:10 · a.csv · 有 1 列錯誤，沒有寫入任何資料。');
    });

    it('a failed head attempt and a failed recalc show two banners, (a) first', () => {
      localStorage.setItem('hh-import-history', JSON.stringify([FAILED_HEAD]));
      service.getRecalcStatus.mockReturnValue(of({
        kind: 'import', state: 'failed', steps: [{ name: 'dividend_auto_record', status: 'failed', error: 'TWSE timeout' }],
      }));
      const banners = Array.from(el(setup()).querySelectorAll('app-banner.import-banner')).map(b => bannerText(b));
      expect(banners).toEqual([
        '最近一次匯入失敗 / 10/21 22:10 · a.csv · 有 1 列錯誤，沒有寫入任何資料。',
        '最近一次匯入的重算失敗 / TWSE timeout',
      ]);
    });

    it('a failed recalc alone shows banner (b) with the reason and no nothing-written sentence', () => {
      service.getRecalcStatus.mockReturnValue(of({
        kind: 'import', state: 'failed', current_step: 'dividend_auto_record',
        steps: [{ name: 'dividend_auto_record', status: 'failed', error: 'TWSE timeout' }],
      }));
      const fixture = setup();
      const banners = el(fixture).querySelectorAll('app-banner.import-banner');
      expect(banners.length).toBe(1);
      expect(bannerText(banners[0])).toBe('最近一次匯入的重算失敗 / TWSE timeout');
      expect(text(fixture)).not.toContain('整批未寫入');
      expect(text(fixture)).not.toContain('沒有寫入任何資料');
      expect(text(fixture)).toContain('匯入重算：失敗');
    });

    it('a failed recalc without a step error names the current step label', () => {
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed', current_step: 'networth_backfill', steps: [] }));
      const banners = Array.from(el(setup()).querySelectorAll('app-banner.import-banner')).map(b => bannerText(b));
      expect(banners).toEqual(['最近一次匯入的重算失敗 / 淨值回補']);
    });

    it('both import banners are 錯誤: role alert, no close, no action', () => {
      localStorage.setItem('hh-import-history', JSON.stringify([FAILED_HEAD]));
      service.getRecalcStatus.mockReturnValue(of({
        kind: 'import', state: 'failed', steps: [{ name: 'dividend_auto_record', status: 'failed', error: 'TWSE timeout' }],
      }));
      const banners = Array.from(el(setup()).querySelectorAll('app-banner.import-banner'));
      expect(banners.length).toBe(2);
      for (const b of banners) {
        expect(b.querySelector('.banner--error')).not.toBeNull();
        expect(b.querySelector('[role="alert"]')).not.toBeNull();
        expect(b.querySelector('.banner-close')).toBeNull();
        expect(b.querySelector('.banner-action')).toBeNull();
      }
    });

    it('a failed quote-only refresh shows no banner', () => {
      service.getRecalcStatus.mockReturnValue(of({ kind: 'quotes', state: 'failed' }));
      expect(el(setup()).querySelector('.import-banner')).toBeNull();
    });

    it('the recalc panel is hidden on load with an idle status and no file, shown while running', () => {
      expect(text(setup())).not.toContain('匯入重算：');
      TestBed.resetTestingModule();
      vi.useFakeTimers();
      service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'running' }));
      const fixture = setup();
      expect(text(fixture)).toContain('匯入重算：執行中');
      fixture.destroy();
    });

    describe('side column', () => {
      const aside = (fixture: { nativeElement: HTMLElement }) =>
        el(fixture).querySelector<HTMLElement>('aside[aria-label="匯入後會發生什麼"]');
      const at = (d: number, h: number, mi: number) => new Date(2026, 9, d, h, mi).toISOString();
      const pair = (r: Element) => [norm(r.querySelector('b')?.textContent), norm(r.querySelector('small')?.textContent)];

      function inMode(mode: 'panes' | 'sheet' | 'phone') {
        const fixture = setup();
        TestBed.inject(LayoutModeService).set(mode);
        fixture.detectChanges();
        return fixture;
      }
      function inModeWithFile(mode: 'panes' | 'sheet' | 'phone') {
        const fixture = inMode(mode);
        fixture.componentInstance.onSelect({ files: [new File(['x'], 'a.csv')] });
        fixture.detectChanges();
        return fixture;
      }

      it('panes: 匯入後自動執行 with the three rows verbatim beside the main column', () => {
        const fixture = inMode('panes');
        const side = aside(fixture)!;
        expect(side.parentElement?.classList).toContain('imp-layout');
        const after = side.querySelector('app-bento.after-card')!;
        expect(norm(after.querySelector('h2')?.textContent)).toBe('匯入後自動執行');
        expect(Array.from(after.querySelectorAll('.after-row')).map(pair)).toEqual([
          ['重算持股與損益', '依新交易重建成本、已實現損益與當沖標記'],
          ['抓取除權息事件', '新股票的除權息會記為待收股利，需到股利頁確認收款'],
          ['更新報價', '回補收盤價，不含股利'],
        ]);
      });

      it('panes: 最近匯入 lists the attempts newest first with ok / failed dots', () => {
        const fixture = setup();
        history().record({ at: at(12, 20, 5), file: '國泰證券_股利_2026Q3.csv', type: 'dividends', ok: true, created: 4 });
        history().record({ at: at(1, 21, 42), file: '元大_對帳單_202609.csv', type: 'broker', ok: true, created: 18 });
        history().record({ at: at(21, 22, 10), file: '元大證券_成交明細_202610.csv', type: 'transactions', ok: false, created: 0, errors: 1 });
        TestBed.inject(LayoutModeService).set('panes');
        fixture.detectChanges();
        const recent = aside(fixture)!.querySelector('app-bento.recent-card')!;
        expect(norm(recent.querySelector('h2')?.textContent)).toBe('最近匯入');
        const rows = Array.from(recent.querySelectorAll('.recent-row'));
        expect(rows.map(pair)).toEqual([
          ['元大證券_成交明細_202610.csv', '10/21 22:10 · 失敗 · 1 列錯誤'],
          ['元大_對帳單_202609.csv', '10/01 21:42 · 成功 · 新增 18 筆'],
          ['國泰證券_股利_2026Q3.csv', '10/12 20:05 · 成功 · 新增 4 筆'],
        ]);
        expect(rows.map(r => r.querySelector('.dot')?.classList.contains('failed'))).toEqual([true, false, false]);
        expect(rows.map(r => r.querySelector('.dot')?.classList.contains('ok'))).toEqual([false, true, true]);
      });

      it('尚無匯入紀錄 when the device has no attempts', () => {
        const recent = aside(inMode('panes'))!.querySelector('app-bento.recent-card')!;
        expect(recent.querySelectorAll('.recent-row').length).toBe(0);
        expect(norm(recent.textContent)).toContain('尚無匯入紀錄');
      });

      for (const mode of ['sheet', 'phone'] as const) {
        it(`${mode}: the four side cards (two bentos, the 國泰 and 永豐期貨 cards) render under the footer in the main column`, () => {
          const fixture = inModeWithFile(mode);
          const side = aside(fixture)!;
          const footer = el(fixture).querySelector('.imp-footer')!;
          expect(side.parentElement).toBe(footer.parentElement);
          expect(footer.compareDocumentPosition(side) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
          expect(el(fixture).querySelector('.imp-layout > aside')).toBeNull();
          expect(side.querySelectorAll(':scope > app-bento').length).toBe(2);
          expect(side.querySelectorAll(':scope > app-cathay-status-card').length).toBe(1);
          expect(side.querySelectorAll(':scope > app-futures-status-card').length).toBe(1);
        });

        it(`${mode}: with the recalc card visible the order is footer → 匯入並重算 → side cards`, () => {
          service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed' }));
          const fixture = inModeWithFile(mode);
          const footer = el(fixture).querySelector('.imp-footer')!;
          const card = recalcCard(fixture)!;
          const side = aside(fixture)!;
          expect(card).not.toBeNull();
          expect(footer.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
          expect(card.compareDocumentPosition(side) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
          expect(side.contains(card)).toBe(false);
        });
      }

      for (const mode of ['panes', 'sheet', 'phone'] as const) {
        it(`${mode}: the 國泰每日對帳單 card is the side column's third card, after 最近匯入, then the 永豐期貨對帳單 card`, () => {
          const fixture = inModeWithFile(mode);
          const side = aside(fixture)!;
          const cards = Array.from(side.children).map(c =>
            c.tagName === 'APP-CATHAY-STATUS-CARD' ? 'cathay' : c.tagName === 'APP-FUTURES-STATUS-CARD' ? 'futures' : c.classList.contains('recent-card') ? 'recent' : c.classList.contains('after-card') ? 'after' : c.tagName);
          expect(cards).toEqual(['after', 'recent', 'cathay', 'futures']);
          expect(norm(side.querySelector('app-cathay-status-card app-bento h2')?.textContent)).toBe('國泰每日對帳單');
          expect(norm(side.querySelector('app-futures-status-card app-bento h2')?.textContent)).toBe('永豐期貨對帳單');
          expect(side.parentElement?.classList.contains('imp-layout')).toBe(mode === 'panes');
        });
      }

      it('panes: the recalc card stays in the main column, not in the side column', () => {
        service.getRecalcStatus.mockReturnValue(of({ kind: 'import', state: 'failed' }));
        const fixture = inMode('panes');
        const card = recalcCard(fixture)!;
        expect(card).not.toBeNull();
        expect(card.closest('.imp-main')).not.toBeNull();
        expect(aside(fixture)!.contains(card)).toBe(false);
        expect(aside(fixture)!.parentElement?.classList).toContain('imp-layout');
      });
    });
  });
  describe('a Firstrade file (import_check)', () => {
    const norm = (t: string | null | undefined) => (t ?? '').replace(/\s+/g, ' ').trim();
    const query = (fixture: { nativeElement: HTMLElement }, selector: string) => el(fixture).querySelector<HTMLElement>(selector);
    const commitButton = (fixture: { nativeElement: HTMLElement }) =>
      Array.from(el(fixture).querySelectorAll<HTMLButtonElement>('.imp-footer button')).find(b => norm(b.textContent).startsWith('確認匯入'))!;
    const previewButton = (fixture: { nativeElement: HTMLElement }) => button(fixture, '重新預覽')!;
    const fixText = (fixture: { nativeElement: HTMLElement }) => norm(query(fixture, 'app-bento.fix-card .fix-list')?.textContent);
    const tags = (fixture: { nativeElement: HTMLElement }) =>
      Array.from(el(fixture).querySelectorAll('.count-tags app-tag')).map(t => norm(t.textContent)).join(' ');
    const none = { new: 0, duplicate: 0, held: 0, flagged: 0, unsupported: 0, error: 0 };
    const file = new File(['x'], 'ft.csv');

    function answer(over: Partial<FirstradeImportCheck> = {}): BrokerCsvImportResult {
      return {
        detected_broker: 'FIRSTRADE', dry_run: true, cash_flows: [],
        transactions: [
          { row_index: 1, fingerprint: 'a', status: 'new', payload: { symbol: 'ZZZT', type: 'BUY', trade_date: '2026-03-02' } },
          { row_index: 2, fingerprint: 'b', status: 'held', payload: { symbol: 'YYYT', type: 'BUY', trade_date: '2026-03-10' } },
          { row_index: 3, fingerprint: 'c', status: 'flagged', payload: { symbol: 'XXXT', type: 'BUY', trade_date: '2026-03-03' } },
        ],
        counts: { created: 0, skipped: 0, rejected: 0 }, errors: [],
        import_check: {
          file_sha256: 'f', held_from: '2026-03-10', coverage_start: '2026-03-02', coverage_end: '2026-03-06',
          counts: { ...none, new: 4, held: 2 }, warnings: [], confirmation: 'value-1', ...over,
        },
      };
    }

    function previewed(result = answer()) {
      service.uploadBrokerCsv.mockReturnValue(of(result));
      const fixture = setup({ type: 'broker' });
      fixture.componentInstance.onSelect({ files: [file] });
      fixture.detectChanges();
      return fixture;
    }

    const refuse = (detail: string, message = 'english text') =>
      service.uploadBrokerCsv.mockReturnValue(
        throwError(() => new HttpErrorResponse({ status: 409, error: { code: 409, message, detail } })));

    it('shows 新增, the outcomes that have rows, the coverage and why rows are held', () => {
      const fixture = previewed();
      expect(tags(fixture)).toBe('新增 4 扣住 2');
      expect(norm(query(fixture, '.check-coverage')?.textContent)).toBe('涵蓋日期：2026/03/02 – 2026/03/06');
      expect(norm(query(fixture, '.check-held')?.textContent))
        .toBe('扣住 2 筆（2026/03/10 起）：最近兩個交易日的資料先扣住，等下次檔案再匯入');
      expect(query(fixture, '.check-gap')).toBeNull();
      const results = Array.from(el(fixture).querySelectorAll('.preview-table tbody tr')).map(r => norm(r.querySelector('td:last-child')?.textContent));
      expect(results).toEqual(['新增', '扣住', '需要檢查']);
      expect(el(fixture).querySelectorAll('.preview-table tr.dimmed')).toHaveLength(1);
    });

    it('shows all six outcomes when all have rows, and 新增 0 when none is new', () => {
      const all = previewed(answer({ counts: { new: 1, duplicate: 2, held: 3, flagged: 4, unsupported: 5, error: 6 } }));
      expect(tags(all)).toBe('新增 1 重複 2 扣住 3 需要檢查 4 不支援 5 無法讀取 6');
      TestBed.resetTestingModule();
      const nothing = previewed(answer({ counts: { ...none, held: 1 }, coverage_start: null, coverage_end: null }));
      expect(tags(nothing)).toBe('新增 0 扣住 1');
      expect(norm(query(nothing, '.check-coverage')?.textContent)).toContain('沒有');
    });

    it('says how many of the rows are tax rows and until when the preview can be imported', () => {
      const fixture = previewed({
        ...answer({ withholding: { rows: 2, new: 1, new_amount: '9.00', currency: 'USD' }, valid_until: '2026-03-12T04:00:00+00:00' }),
        cash_flows: [
          { row_index: 4, fingerprint: 'd', status: 'new', payload: { date: '2026-03-04', cash_flow_type: 'dividend_cash', amount: '30.00', currency: 'USD' } },
          { row_index: 4, fingerprint: 'e', status: 'new', payload: { date: '2026-03-04', cash_flow_type: 'fee', withholding: 'True', amount: '-9.00', currency: 'USD', note: 'TAX WITHHELD ON: ZZZT' } },
        ],
      });
      expect(norm(query(fixture, '.check-lines .check-withholding')?.textContent))
        .toBe('其中扣稅 2 筆（本次新增 1 筆，合計 US$9.00）：有預扣稅的股息會分成股息與扣稅兩筆，所以筆數會比檔案列數多');
      expect(norm(query(fixture, '.check-lines .check-deadline')?.textContent)).toBe('最晚到台北 3/12 12:00 前匯入有效；期間帳本有變動也會失效');
      const kinds = Array.from(el(fixture).querySelectorAll('.preview-table')).at(-1)!.querySelectorAll('tbody tr td:nth-child(2)');
      expect(Array.from(kinds).map(td => norm(td.textContent))).toEqual(['dividend_cash', '預扣稅']);
    });

    it('an answer without tax rows or a deadline shows neither line', () => {
      const older = previewed();
      expect(query(older, '.check-withholding')).toBeNull();
      expect(query(older, '.check-deadline')).toBeNull();
      TestBed.resetTestingModule();
      const noTax = previewed(answer({ withholding: { rows: 0, new: 0, new_amount: '0.00', currency: 'USD' } }));
      expect(query(noTax, '.check-withholding')).toBeNull();
    });

    it('warns about a gap with both days', () => {
      const fixture = previewed(answer({ warnings: [{ code: 'coverage_gap', previous_end: '2026-03-06', first_day: '2026-03-16' }] }));
      const gap = norm(query(fixture, 'app-banner.check-gap')?.textContent);
      expect(gap).toContain('2026/03/06');
      expect(gap).toContain('2026/03/16');
    });

    it('sends one import with the value of the preview', () => {
      const fixture = previewed();
      service.uploadBrokerCsv.mockClear();
      service.uploadBrokerCsv.mockReturnValue(of({ ...answer(), dry_run: false, counts: { created: 4, skipped: 0, rejected: 0 } }));
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(service.uploadBrokerCsv.mock.calls).toEqual([[file, false, 'value-1']]);
      expect(norm(query(fixture, '.commit-counts')?.textContent)).toBe('已新增 4；重複 0；錯誤 0；扣住 2');
    });

    it('an outcome without rows is left out', () => {
      expect(tags(previewed(answer({ counts: { ...none, new: 2 } })))).toBe('新增 2');
    });

    it('新增 is shown even at zero', () => {
      expect(tags(previewed(answer({ counts: { ...none, duplicate: 3 } })))).toBe('新增 0 重複 3');
    });

    it('a Firstrade file under 交易 sends the value too', () => {
      service.uploadCsv.mockReturnValue(of({
        ...preview, csv_format: 'FIRSTRADE', rows: [csvRow(1, { symbol: 'ZZZT' }, 'new')], import_check: answer().import_check,
      }));
      const fixture = setup();
      fixture.componentInstance.onSelect({ files: [file] });
      fixture.detectChanges();
      expect(tags(fixture)).toBe('新增 4 扣住 2');
      commitButton(fixture).click();
      expect(service.uploadCsv).toHaveBeenLastCalledWith('transactions', file, false, true, {}, [], 'value-1');
    });

    it('another file drops the value: its import waits for its own preview', () => {
      const fixture = previewed();
      const second = new Subject<BrokerCsvImportResult>();
      service.uploadBrokerCsv.mockClear();
      service.uploadBrokerCsv.mockReturnValue(second);
      const other = new File(['y'], 'other.csv');
      fixture.componentInstance.onSelect({ files: [other] });
      fixture.detectChanges();
      expect(commitButton(fixture).disabled).toBe(true);
      second.next(answer({ confirmation: 'value-2' }));
      second.complete();
      fixture.detectChanges();
      service.uploadBrokerCsv.mockReturnValue(of(answer()));
      commitButton(fixture).click();
      expect(service.uploadBrokerCsv.mock.calls).toEqual([[other, true], [other, false, 'value-2']]);
    });

    it('a Firstrade answer without a value cannot be imported', () => {
      const fixture = previewed({ ...answer(), import_check: undefined });
      expect(commitButton(fixture).disabled).toBe(true);
      service.uploadBrokerCsv.mockClear();
      fixture.componentInstance.commit();
      expect(service.uploadBrokerCsv).not.toHaveBeenCalled();
    });

    it.each(['preview_changed', 'confirmation_required'])('%s: says so, sends nothing again and waits for a new preview', detail => {
      const fixture = previewed();
      service.uploadBrokerCsv.mockClear();
      refuse(detail);
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(service.uploadBrokerCsv).toHaveBeenCalledTimes(1);
      expect(fixText(fixture)).toBe('預覽之後帳本或檔案有變動，沒有寫入任何資料。請重新預覽。');
      expect(query(fixture, '.preview-card')).toBeNull();
      expect(fixture.componentInstance.file()).toBe(file);
      expect(commitButton(fixture).disabled).toBe(true);
      expect(TestBed.inject(ToastService).current()?.action ?? null).toBeNull();
      expect(norm(query(fixture, 'app-banner.import-banner .banner-detail')?.textContent))
        .toMatch(/ft\.csv · 預覽之後帳本或檔案有變動，沒有寫入任何資料。$/);

      service.uploadBrokerCsv.mockReturnValue(of(answer({ confirmation: 'value-2' })));
      previewButton(fixture).click();
      fixture.detectChanges();
      expect(commitButton(fixture).disabled).toBe(false);
      expect(fixText(fixture)).toBe('');
      commitButton(fixture).click();
      expect(service.uploadBrokerCsv).toHaveBeenLastCalledWith(file, false, 'value-2');
    });

    it.each([
      ['write_failed', 'row 3 of the file cannot be written; no ledger entries were written', '檔案第 3 列無法寫入，沒有寫入任何資料。'],
      ['fx_missing', 'english text', '找不到需要的匯率，沒有寫入任何資料。請稍後再試。'],
      ['ledger_busy', 'english text', 'english text'],
    ])('%s is shown as a message and the preview stays', (detail, message, shown) => {
      const fixture = previewed();
      service.uploadBrokerCsv.mockClear();
      refuse(detail, message);
      commitButton(fixture).click();
      fixture.detectChanges();
      expect(service.uploadBrokerCsv).toHaveBeenCalledTimes(1);
      expect(fixText(fixture)).toBe(shown);
      expect(query(fixture, '.check-counts')).not.toBeNull();
      expect(commitButton(fixture).disabled).toBe(false);
    });

    it('a file of another broker shows the old counts, is importable at once and sends no value', () => {
      const fixture = previewed(brokerNested);
      expect(query(fixture, '.check-counts')).toBeNull();
      expect(tags(fixture)).toBe('解析 3 重複 1 錯誤 0');
      expect(commitButton(fixture).disabled).toBe(false);
      commitButton(fixture).click();
      expect(service.uploadBrokerCsv.mock.calls.at(-1)).toEqual([file, false]);
    });
  });

  describe('#cathay (查看 on a 國泰 row of 通知)', () => {
    /** A healthy 國泰 answer (the card shows its run line). */
    const ANSWER = cathayView(
      { items: [], total: 0, truncated: false },
      { latest: { run_at: '2026-10-28T22:41:00Z', result: 'ok', code: null, files_seen: 1, posted: 1 }, latest_ok: null },
      new Date('2026-10-29T02:00:00Z'),
    );
    const card = (fixture: { nativeElement: HTMLElement }) => el(fixture).querySelector<HTMLElement>('app-cathay-status-card');

    function spyScroll() {
      const proto = Element.prototype as { scrollIntoView?: unknown };
      const original = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView');
      // A plain mock, not vi.spyOn: vitest re-applies a prototype spy's saved value after this cleanup ran (#440).
      const spy = vi.fn<(arg?: boolean | ScrollIntoViewOptions) => void>();
      proto.scrollIntoView = spy;
      onTestFinished(() => {
        if (original) {
          Object.defineProperty(Element.prototype, 'scrollIntoView', original);
        } else {
          delete proto.scrollIntoView;
        }
      });
      return spy;
    }
    const rendered = async (fixture: { detectChanges(): void; whenStable(): Promise<unknown> }) => {
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();
    };

    it('the card is the fragment target: id cathay, tabindex -1, a region named 國泰每日對帳單', () => {
      const host = card(setup())!;
      expect(host.id).toBe('cathay');
      expect(host.getAttribute('tabindex')).toBe('-1');
      expect(host.getAttribute('role')).toBe('region');
      expect(host.getAttribute('aria-label')).toBe('國泰每日對帳單');
    });

    it('opened with #cathay: once the 國泰 answer is shown the card scrolls into view and takes focus, once', async () => {
      const scroll = spyScroll();
      center.cathay.set(ANSWER);
      const fixture = setup({}, 'cathay');
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(scroll).toHaveBeenCalledTimes(1);
      });
      const host = card(fixture)!;
      expect(scroll.mock.contexts[0]).toBe(host);
      expect(scroll.mock.calls[0][0]).toEqual({ block: 'start' });
      expect(document.activeElement).toBe(host);
      host.blur();

      // A new 國泰 answer (a later round) and the same fragment again: no second scroll, no focus taken.
      center.cathay.set({ ...ANSWER });
      fragment$.next('cathay');
      await rendered(fixture);
      await new Promise<void>(r => setTimeout(r));
      await rendered(fixture);
      expect(scroll).toHaveBeenCalledTimes(1);
      expect(document.activeElement).not.toBe(host);
      fixture.nativeElement.remove();
    });

    it('opened with #cathay: the 國泰 card is outlined on arrival too', async () => {
      spyScroll();
      center.cathay.set(ANSWER);
      const fixture = setup({}, 'cathay');
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(card(fixture)!.classList.contains('card-arrived')).toBe(true);
      });
      fixture.nativeElement.remove();
    });

    it('the fragment cleared or changed while the outline shows: the old card loses it at once', async () => {
      spyScroll();
      center.cathay.set(ANSWER);
      const fixture = setup({}, 'cathay');
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(card(fixture)!.classList.contains('card-arrived')).toBe(true);
      });
      fragment$.next(null);
      await rendered(fixture);
      expect(card(fixture)!.classList.contains('card-arrived')).toBe(false);
      fixture.nativeElement.remove();
    });

    it('leaving the page before the outline fades: no timer outlives the page', async () => {
      spyScroll();
      center.cathay.set(ANSWER);
      const fixture = setup({}, 'cathay');
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(card(fixture)!.classList.contains('card-arrived')).toBe(true);
      });
      const clear = vi.spyOn(globalThis, 'clearTimeout');
      fixture.destroy();
      expect(clear).toHaveBeenCalled();
      clear.mockRestore();
    });

    it('#cathay before the 國泰 answer: nothing until it lands (or the source fails), then scroll and focus', async () => {
      const scroll = spyScroll();
      const fixture = setup({}, 'cathay');
      await rendered(fixture);
      await new Promise<void>(r => setTimeout(r));
      await rendered(fixture);
      expect(scroll).not.toHaveBeenCalled();

      center.failedSources.set(['cathay']);
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(scroll).toHaveBeenCalledTimes(1);
      });
      expect(document.activeElement).toBe(card(fixture));
    });

    // The answer can take seconds (up to the 20 s limit): a user who starts using the page keeps their place.
    it.each([
      ['a key press', () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }))],
      ['a press', () => document.dispatchEvent(new Event('pointerdown', { bubbles: true }))],
      ['a wheel scroll', () => document.dispatchEvent(new Event('wheel', { bubbles: true }))],
      ['a touch scroll', () => document.dispatchEvent(new Event('touchmove', { bubbles: true }))],
    ])('#cathay, then %s before the 國泰 answer: the late answer or failure neither scrolls nor takes focus', async (_name, act) => {
      for (const land of [() => center.cathay.set(ANSWER), () => center.failedSources.set(['cathay'])]) {
        const scroll = spyScroll();
        const fixture = setup({}, 'cathay');
        await rendered(fixture);
        const other = el(fixture).querySelector<HTMLElement>('button, input, a')!;
        act();
        other.focus();
        expect(document.activeElement).toBe(other);

        land();
        await rendered(fixture);
        await new Promise<void>(r => setTimeout(r));
        await rendered(fixture);
        expect(scroll).not.toHaveBeenCalled();
        expect(document.activeElement).toBe(other);

        // Still once per fragment: a later answer does not jump either.
        center.cathay.set({ ...ANSWER });
        await rendered(fixture);
        await new Promise<void>(r => setTimeout(r));
        expect(scroll).not.toHaveBeenCalled();
        scroll.mockRestore();
        center.cathay.set(null);
        center.failedSources.set([]);
        fixture.destroy();
        fixture.nativeElement.remove();
        TestBed.resetTestingModule();
      }
    });

    it('#cathay, focus moved to a control without any key or press: the late answer leaves focus and scroll alone', async () => {
      const scroll = spyScroll();
      const fixture = setup({}, 'cathay');
      await rendered(fixture);
      const other = el(fixture).querySelector<HTMLElement>('button, input, a')!;
      other.focus();
      center.cathay.set(ANSWER);
      await rendered(fixture);
      await new Promise<void>(r => setTimeout(r));
      await rendered(fixture);
      expect(scroll).not.toHaveBeenCalled();
      expect(document.activeElement).toBe(other);
      fixture.nativeElement.remove();
    });

    it('a key press AFTER the jump does not matter, and the listeners are gone once the answer landed', async () => {
      const added = vi.spyOn(document, 'addEventListener');
      const scroll = spyScroll();
      const fixture = setup({}, 'cathay');
      await rendered(fixture);
      const signals = added.mock.calls.filter(c => c[0] === 'keydown').map(c => (c[2] as AddEventListenerOptions).signal!);
      expect(signals.length).toBe(1);
      expect(signals[0].aborted).toBe(false);
      center.cathay.set(ANSWER);
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(scroll).toHaveBeenCalledTimes(1);
      });
      expect(signals[0].aborted).toBe(true);
      added.mockRestore();
      fixture.nativeElement.remove();
    });

    it('without the fragment (or another one) nothing scrolls and focus stays', async () => {
      const scroll = spyScroll();
      center.cathay.set(ANSWER);
      const before = document.activeElement;
      const fixture = setup({}, null);
      await rendered(fixture);
      await new Promise<void>(r => setTimeout(r));
      await rendered(fixture);
      fragment$.next('other');
      await rendered(fixture);
      await new Promise<void>(r => setTimeout(r));
      await rendered(fixture);
      expect(scroll).not.toHaveBeenCalled();
      expect(document.activeElement).toBe(before);
    });
  });

  describe('#sinopac-futures (查看 on a 永豐期貨 row of 通知)', () => {
    const ANSWER = futuresView(
      { items: [], total: 0, truncated: false },
      { latest: { run_at: '2026-10-28T22:46:00Z', result: 'ok', code: null, files_seen: 1, posted: 1 }, latest_ok: null },
      new Date('2026-10-29T02:00:00Z'),
    );
    const card = (fixture: { nativeElement: HTMLElement }) => el(fixture).querySelector<HTMLElement>('app-futures-status-card');
    const rendered = async (fixture: { detectChanges(): void; whenStable(): Promise<unknown> }) => {
      fixture.detectChanges();
      await fixture.whenStable();
      fixture.detectChanges();
    };
    function spyScroll() {
      const proto = Element.prototype as { scrollIntoView?: unknown };
      const original = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView');
      // A plain mock, not vi.spyOn: vitest re-applies a prototype spy's saved value after this cleanup ran (#440).
      const spy = vi.fn<(arg?: boolean | ScrollIntoViewOptions) => void>();
      proto.scrollIntoView = spy;
      onTestFinished(() => {
        if (original) {
          Object.defineProperty(Element.prototype, 'scrollIntoView', original);
        } else {
          delete proto.scrollIntoView;
        }
      });
      return spy;
    }

    it('the card is the fragment target: id sinopac-futures, tabindex -1, a region named 永豐期貨對帳單', () => {
      const host = card(setup())!;
      expect(host.id).toBe('sinopac-futures');
      expect(host.getAttribute('tabindex')).toBe('-1');
      expect(host.getAttribute('role')).toBe('region');
      expect(host.getAttribute('aria-label')).toBe('永豐期貨對帳單');
    });

    it('opened with #sinopac-futures: the card is outlined in the primary colour on arrival, and the outline fades after a few seconds', async () => {
      spyScroll();
      center.futures.set(ANSWER);
      const fixture = setup({}, 'sinopac-futures');
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(card(fixture)!.classList.contains('card-arrived')).toBe(true);
      });
      expect(CARD_ARRIVED_MS).toBeGreaterThanOrEqual(2000);
      await vi.waitFor(() => expect(card(fixture)!.classList.contains('card-arrived')).toBe(false), { timeout: CARD_ARRIVED_MS + 1500 });
      fixture.nativeElement.remove();
    });

    it('opened with #sinopac-futures: nothing before the futures answer (the 國泰 one does not count), then scroll and focus once', async () => {
      const scroll = spyScroll();
      center.cathay.set(cathayView({ items: [], total: 0, truncated: false }, { latest: null, latest_ok: null }, new Date('2026-10-29T02:00:00Z')));
      const fixture = setup({}, 'sinopac-futures');
      await rendered(fixture);
      await new Promise<void>(r => setTimeout(r));
      await rendered(fixture);
      expect(scroll).not.toHaveBeenCalled();

      center.futures.set(ANSWER);
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(scroll).toHaveBeenCalledTimes(1);
      });
      const host = card(fixture)!;
      expect(scroll.mock.contexts[0]).toBe(host);
      expect(document.activeElement).toBe(host);
      host.blur();

      center.futures.set({ ...ANSWER });
      await rendered(fixture);
      await new Promise<void>(r => setTimeout(r));
      expect(scroll).toHaveBeenCalledTimes(1);
      fixture.nativeElement.remove();
    });

    it('#sinopac-futures with the source failed: the card still takes focus', async () => {
      const scroll = spyScroll();
      const fixture = setup({}, 'sinopac-futures');
      await rendered(fixture);
      center.failedSources.set(['sinopac_futures']);
      await vi.waitFor(async () => {
        await rendered(fixture);
        expect(scroll).toHaveBeenCalledTimes(1);
      });
      expect(document.activeElement).toBe(card(fixture));
      fixture.nativeElement.remove();
    });
  });
});
