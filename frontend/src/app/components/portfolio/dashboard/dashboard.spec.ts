import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Component, Input } from '@angular/core';
import { CommonModule } from '@angular/common';
import { DeferBlockBehavior, DeferBlockState, TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { provideRouter, RouterLink } from '@angular/router';
import { Subject, of, throwError } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Dividend, PortfolioSummary, StockHolding } from '../../../models/portfolio.model';
import { PortfolioService } from '../../../services/portfolio.service';
import { AppearanceService } from '../../../services/appearance.service';
import { ToastService } from '../../../services/toast.service';
import { DASHBOARD_CLOCK, PortfolioDashboardComponent, formatPeriodStart } from './dashboard';
import { FuturesCardComponent } from './futures-card/futures-card';
import { hoverGuidePlugin } from './chart-guide.plugin';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { BannerComponent } from '../../ui/banner/banner';
import { BtnComponent } from '../../ui/btn/btn';
import { PageHeaderComponent } from '../../shell/page-header/page-header';
import { SegToggleComponent } from '../../ui/seg-toggle/seg-toggle';
import { BentoComponent } from '../../ui/bento/bento';
import { AmountBadgeComponent } from '../../ui/amount-badge/amount-badge';
import { PctBadgeComponent } from '../../ui/pct-badge/pct-badge';
import { Tooltip, TooltipModule } from 'primeng/tooltip';
import { SkeletonModule } from 'primeng/skeleton';
import { NativeAmountPipe } from '../../../pipes/native-amount.pipe';

@Component({
  selector: 'p-chart',
  standalone: true,
  template: '',
})
class ChartStubComponent {
  @Input() type = '';
  @Input() data: unknown;
  @Input() options: unknown;
  @Input() plugins: unknown;
  chart = {
    update: vi.fn(),
    setActiveElements: vi.fn(),
    tooltip: { setActiveElements: vi.fn(), getActiveElements: vi.fn((): { index: number }[] => []) },
    getDatasetMeta: vi.fn(() => ({ data: [{ x: 10, y: 20 }, { x: 30, y: 40 }] })),
  };
}

describe('PortfolioDashboardComponent', () => {
  function buildHolding(): StockHolding {
    return {
      symbol: '2330',
      market: 'TW',
      name: '台積電',
      total_quantity: 10,
      avg_cost: 500,
      current_price: 650,
      market_value: 6500,
      unrealized_pnl: 1500,
      unrealized_pnl_percent: 30,
      day_change_amount: 5,
      day_change_percent: 0.77,
      day_pnl: 50,
      total_dividends: 100,
      total_pnl_with_dividend: 1600,
      native_close: 650,
      native_currency: 'TWD',
      live_fx_rate_to_twd: null,
    avg_cost_native: null,
    market_value_native: null,
    unrealized_pnl_native: null,
    unrealized_pnl_percent_native: null,
    total_dividends_native: null,
    total_pnl_with_dividend_native: null,
      xirr: 0.5,
      xirr_1m: 0.01,
      xirr_3m: 0.0321,
      xirr_1y: 0.1234,
      xirr_ytd: 0.04,
      period_return_1m: 0.01,
      period_return_3m: 0.0321,
      period_return_ytd: 0.04,
    };
  }

  function buildSummary(overrides: Partial<PortfolioSummary> = {}): PortfolioSummary {
    return {
      total_market_value: 1000,
      total_cash_twd: '250',
      total_assets_twd: '1250',
      total_cost: 900,
      total_unrealized_pnl: 100,
      total_unrealized_pnl_percent: 11.11,
      total_day_pnl: 10,
      total_dividends: 20,
      total_realized_pnl: 0,
      portfolio_xirr: 0.5,
      portfolio_xirr_1m: 0.01,
      portfolio_xirr_3m: 0.0321,
      portfolio_xirr_1y: 0.1234,
      portfolio_xirr_ytd: 0.04,
      portfolio_period_return_1m: 0.01,
      portfolio_period_return_3m: 0.0321,
      portfolio_period_return_ytd: 0.04,
      portfolio_period_return_start_1m: null,
      portfolio_period_return_start_3m: null,
      portfolio_period_return_start_ytd: null,
      holdings: [buildHolding()],
      ...overrides,
    };
  }

  let portfolioService: {
    refreshQuotes: ReturnType<typeof vi.fn>;
    getRecalcStatus: ReturnType<typeof vi.fn>;
    getSummary: ReturnType<typeof vi.fn>;
    getFuturesSummary: ReturnType<typeof vi.fn>;
    getUpcomingExDividends: ReturnType<typeof vi.fn>;
    getNetworthHistory: ReturnType<typeof vi.fn>;
    getDividends: ReturnType<typeof vi.fn>;
    getSymbolNames: ReturnType<typeof vi.fn>;
    cashLedgerChanged$: import('rxjs').Observable<void>;
  };
  let appearance: AppearanceService;
  /** What DASHBOARD_CLOCK returns; tests may move it. */
  let now: Date;
  /** Appearance state on the shared root and storage, restored after each test (AppearanceService writes it). */
  let saved: { gainLoss: string | null; attr: string | null; dark: boolean };

  beforeEach(async () => {
    const root = document.documentElement;
    saved = {
      gainLoss: localStorage.getItem('hh-gainloss'),
      attr: root.getAttribute('data-gainloss'),
      dark: root.classList.contains('app-dark-mode'),
    };
    vi.useFakeTimers();
    // Thu 13:00 Taipei: inside the TW session.
    now = new Date('2026-10-22T05:00:00Z');
    const { NEVER } = await import('rxjs');
    portfolioService = {
      refreshQuotes: vi.fn().mockReturnValue(of(null)),
      getRecalcStatus: vi.fn().mockReturnValue(of(null)),
      getSummary: vi.fn().mockReturnValue(of(buildSummary())),
      getFuturesSummary: vi.fn().mockReturnValue(of({ as_of: '2026-11-23', value: null, latest_daily: null, month: null })),
      getUpcomingExDividends: vi.fn().mockReturnValue(of([])),
      getNetworthHistory: vi.fn().mockReturnValue(of([
        { date: '2026-01-01', total_market_value: '100', total_cash_twd: '40', total_assets_twd: '140', total_cost: '80', total_unrealized_pnl: '20', total_dividends: '0', total_realized_pnl: '0', portfolio_xirr: null },
        { date: '2026-05-01', total_market_value: '120', total_cash_twd: '60', total_assets_twd: '180', total_cost: '80', total_unrealized_pnl: '40', total_dividends: '0', total_realized_pnl: '0', portfolio_xirr: null },
      ])),
      getDividends: vi.fn().mockReturnValue(of({ items: [], total: 0 })),
      getSymbolNames: vi.fn().mockReturnValue(of({})),
      cashLedgerChanged$: NEVER,
    };

    await TestBed.configureTestingModule({
      imports: [PortfolioDashboardComponent],
      providers: [
        { provide: PortfolioService, useValue: portfolioService },
        provideRouter([]),
        { provide: DASHBOARD_CLOCK, useValue: () => now },
      ],
      deferBlockBehavior: DeferBlockBehavior.Manual,
    })
      .overrideComponent(PortfolioDashboardComponent, {
        set: {
          imports: [
            CommonModule,
            RouterLink,
            ChartStubComponent,
            BannerComponent,
            BtnComponent,
            PageHeaderComponent,
            SegToggleComponent,
            BentoComponent,
            PctBadgeComponent,
            AmountBadgeComponent,
            TooltipModule,
            FuturesCardComponent,
            SkeletonModule,
            NativeAmountPipe,
          ],
        },
      })
      .compileComponents();

    appearance = TestBed.inject(AppearanceService);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    const root = document.documentElement;
    if (saved.gainLoss == null) localStorage.removeItem('hh-gainloss');
    else localStorage.setItem('hh-gainloss', saved.gainLoss);
    if (saved.attr == null) root.removeAttribute('data-gainloss');
    else root.setAttribute('data-gainloss', saved.attr);
    root.classList.toggle('app-dark-mode', saved.dark);
  });

  function footnote(root: HTMLElement, index: number): string {
    return root.querySelectorAll('.kpi-card')[index].querySelector('.meta')?.textContent?.trim() ?? '';
  }

  function createFixture() {
    const fixture = TestBed.createComponent(PortfolioDashboardComponent);
    fixture.detectChanges();
    vi.advanceTimersByTime(2000);
    fixture.detectChanges();
    portfolioService.refreshQuotes.mockClear();
    portfolioService.getRecalcStatus.mockClear();
    portfolioService.getSummary.mockClear();
    portfolioService.getNetworthHistory.mockClear();
    return fixture;
  }

  it('renders the rest of the dashboard when the futures summary fails', () => {
    portfolioService.getFuturesSummary.mockReturnValue(throwError(() => new Error('boom')));
    const fixture = createFixture();
    const root = fixture.nativeElement as HTMLElement;

    expect(root.querySelector('app-futures-card')?.textContent).toContain('期貨資料載入失敗');
    expect(root.querySelectorAll('.kpi-card').length).toBeGreaterThan(0);
  });

  it('reloads the futures card with loadSummary, not twice on first load', () => {
    const fixture = createFixture();
    expect(portfolioService.getFuturesSummary).toHaveBeenCalledTimes(1);
    fixture.componentInstance.loadSummary();
    fixture.detectChanges();
    expect(portfolioService.getFuturesSummary).toHaveBeenCalledTimes(2);
  });

  describe('the futures card outside the portfolio gate', () => {
    const emptySummary = (overrides: Partial<PortfolioSummary> = {}) => buildSummary({
      holdings: [],
      total_market_value: 0,
      total_cash_twd: '0',
      futures_equity_twd: '0',
      total_assets_twd: '0',
      total_dividends: 0,
      total_pending_dividends_net: 0,
      ...overrides,
    });
    const futuresWith = (equity: string) => ({
      as_of: '2026-11-23',
      value: { total_equity: equity, balance: equity, source_date: '2026-11-23', source_kind: 'daily', positions_open: false, frozen: false },
      latest_daily: null,
      month: { month: '2026-11', pnl: null, pnl_complete: false, pnl_reason: 'no_baseline', futures_realized: '0' },
    });

    it('shows the populated view and the card for offsetting parts (no holdings, cash 100, futures −100, total "0")', () => {
      portfolioService.getSummary.mockReturnValue(of(emptySummary({ total_cash_twd: '100', futures_equity_twd: '-100' })));
      portfolioService.getFuturesSummary.mockReturnValue(of(futuresWith('-100')));
      const root = createFixture().nativeElement as HTMLElement;

      expect(root.querySelector('.empty')).toBeNull();
      expect(root.querySelector('.hero .hero-total')?.textContent?.trim()).toBe('$0');
      const card = root.querySelectorAll('app-futures-card');
      expect(card.length).toBe(1);
      expect(card[0].querySelector('[data-testid="futures-equity"]')?.textContent?.trim()).toBe('−$100');
      expect(card[0].querySelector('.futures-grid')).not.toBeNull();
    });

    it('keeps the empty view for an entirely empty portfolio and adds the card in its empty state below it', () => {
      portfolioService.getSummary.mockReturnValue(of(emptySummary()));
      const root = createFixture().nativeElement as HTMLElement;

      const empty = root.querySelector('.empty');
      expect(empty?.querySelector('h4')?.textContent?.trim()).toBe('尚未建立投資組合');
      expect(root.querySelector('.kpi-card')).toBeNull();
      const card = root.querySelectorAll('app-futures-card');
      expect(card.length).toBe(1);
      expect(card[0].textContent).toContain('尚無期貨對帳單');
      expect(empty!.compareDocumentPosition(card[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it('shows futures data under the empty view when only the futures summary has some', () => {
      portfolioService.getSummary.mockReturnValue(of(emptySummary()));
      portfolioService.getFuturesSummary.mockReturnValue(of(futuresWith('300')));
      const root = createFixture().nativeElement as HTMLElement;

      expect(root.querySelector('.empty h4')?.textContent?.trim()).toBe('尚未建立投資組合');
      expect(root.querySelector('app-futures-card [data-testid="futures-equity"]')?.textContent?.trim()).toBe('$300');
      // The narrow empty-portfolio host needs no input: the card's container query keeps it one column.
      const host = root.querySelector('app-futures-card.empty-futures')!;
      expect(host.querySelector('.futures-grid')).not.toBeNull();
      expect(host.hasAttribute('ng-reflect-stacked')).toBe(false);
    });

    it('shows the card error state under the empty view', () => {
      portfolioService.getSummary.mockReturnValue(of(emptySummary()));
      portfolioService.getFuturesSummary.mockReturnValue(throwError(() => new Error('boom')));
      const root = createFixture().nativeElement as HTMLElement;

      expect(root.querySelector('.empty')).not.toBeNull();
      expect(root.querySelector('app-futures-card')?.textContent).toContain('期貨資料載入失敗');
    });

    it.each([
      ['cash only', { total_cash_twd: '100', total_assets_twd: '100' }],
      ['futures only with a total of "0"', { futures_equity_twd: '50', total_assets_twd: '0' }],
      ['pending dividends only', { total_pending_dividends_net: '5' }],
    ])('treats any non-zero asset part as populated (%s)', (_name, overrides) => {
      portfolioService.getSummary.mockReturnValue(of(emptySummary(overrides as Partial<PortfolioSummary>)));
      const root = createFixture().nativeElement as HTMLElement;
      expect(root.querySelector('.empty')).toBeNull();
      expect(root.querySelectorAll('.kpi-card').length).toBe(4);
      expect(root.querySelectorAll('app-futures-card').length).toBe(1);
    });
  });

  it('opening the page reads the summary once and sends neither refreshQuotes nor getRecalcStatus', () => {
    const fixture = TestBed.createComponent(PortfolioDashboardComponent);
    fixture.detectChanges();
    vi.advanceTimersByTime(2000);
    fixture.detectChanges();

    expect(portfolioService.refreshQuotes).not.toHaveBeenCalled();
    expect(portfolioService.getSummary).toHaveBeenCalledTimes(1);
    expect(portfolioService.getRecalcStatus).not.toHaveBeenCalled();
  });

  it('refreshes quotes, polls until completed, then reloads summary', () => {
    portfolioService.refreshQuotes.mockReturnValue(of({
      refresh_scheduled: true,
      date: '2026-05-18',
      touched_symbols: ['2330'],
    }));
    portfolioService.getRecalcStatus.mockReturnValue(of({ state: 'completed' }));
    const fixture = createFixture();

    fixture.nativeElement.querySelector('button').click();
    vi.advanceTimersByTime(1000);

    expect(portfolioService.refreshQuotes).toHaveBeenCalledTimes(1);
    expect(portfolioService.getRecalcStatus).toHaveBeenCalled();
    expect(portfolioService.getSummary).toHaveBeenCalled();
  });

  it('continues quote polling while the separate import remains partial', () => {
    portfolioService.refreshQuotes.mockReturnValue(of({ refresh_scheduled: true }));
    const fixture = createFixture();
    portfolioService.getRecalcStatus.mockReturnValue(of({ state: 'partial', quote_refresh: { state: 'running' } }));
    fixture.nativeElement.querySelector('button').click();
    vi.advanceTimersByTime(1000);
    expect(portfolioService.getSummary).not.toHaveBeenCalled();
    portfolioService.getRecalcStatus.mockReturnValue(of({ state: 'partial', quote_refresh: { state: 'completed' } }));
    vi.advanceTimersByTime(1000);
    expect(portfolioService.getSummary).toHaveBeenCalledTimes(1);
  });

  it('刷新行情 answered 409 shows 失敗 另一筆重算進行中，稍候再試; opening the page sends no refresh', () => {
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
    portfolioService.refreshQuotes.mockReturnValue(throwError(() => ({ status: 409 })));
    const fixture = createFixture();
    const toasts = TestBed.inject(ToastService);

    expect(warnSpy).not.toHaveBeenCalled();
    expect(toasts.current()).toBeNull();

    fixture.nativeElement.querySelector('button').click();

    expect(portfolioService.refreshQuotes).toHaveBeenCalledTimes(1);
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'error', text: '另一筆重算進行中，稍候再試', action: null }));
    expect(portfolioService.getSummary).toHaveBeenCalled();
  });

  it('uses 1Y as the default range and updates XIRR when 3M is selected', () => {
    const fixture = createFixture();

    expect(fixture.componentInstance.range()).toBe('1Y');
    expect(fixture.nativeElement.textContent).toContain('12.3%');

    const rangeButtons = Array.from(fixture.nativeElement.querySelectorAll('.range-tabs button')) as HTMLButtonElement[];
    rangeButtons.find(button => button.textContent?.trim() === '3M')!.click();
    fixture.detectChanges();

    expect(fixture.componentInstance.range()).toBe('3M');
    expect(fixture.nativeElement.textContent).toContain('3.2%');
  });

  describe('window XIRR withheld for incomplete data (#604)', () => {
    const incomplete3m = {
      opening_date: '2026-02-28',
      unpriced: [{ symbol: '033747', market: 'TW', reason: 'no_close_yet' as const }],
    };
    const note3m = '期初日（2026-02-28）有持股查不到收盤價或匯率，這段期間的報酬率不顯示：033747。';
    const xirrCard = (root: HTMLElement) => root.querySelectorAll('.kpi-card')[2] as HTMLElement;
    const toggle = (root: HTMLElement) => root.querySelector('[data-testid="xirr-incomplete-toggle"]') as HTMLButtonElement | null;
    const detail = (root: HTMLElement) => root.querySelector('[data-testid="xirr-incomplete-detail"]') as HTMLElement | null;

    function flagged3m(extra: Partial<PortfolioSummary> = {}) {
      portfolioService.getSummary.mockReturnValue(
        of(buildSummary({ portfolio_xirr_3m: null, portfolio_xirr_incomplete: { '3m': incomplete3m }, ...extra })),
      );
      const fixture = createFixture();
      return { fixture, root: fixture.nativeElement as HTMLElement };
    }

    function select(fixture: ReturnType<typeof createFixture>, range: string): void {
      fixture.componentInstance.selectRange(range);
      fixture.detectChanges();
    }

    it('shows 「—」 and a 資料不完整 button for the listed window, and the figure for the others', () => {
      const { fixture, root } = flagged3m();

      expect(xirrCard(root).querySelector('.value')?.textContent?.trim()).toBe('12.3%');
      expect(footnote(root, 2)).toBe('1Y · 股票 · 全市場');
      expect(toggle(root)).toBeNull();

      select(fixture, '3M');

      const withheld = xirrCard(root).querySelector('.xirr-withheld') as HTMLElement;
      expect(withheld.textContent?.trim()).toBe('—');
      expect(withheld.getAttribute('role')).toBe('img');
      expect(withheld.getAttribute('aria-label')).toBe('資料不完整，不顯示報酬率');
      expect(xirrCard(root).querySelector('.value')?.textContent).not.toContain('%');
      expect(footnote(root, 2)).toBe('3M · 股票 · 全市場 · 資料不完整');
      // The visible note is a real button inside the card, collapsed to begin with.
      const button = toggle(root)!;
      expect(button.tagName).toBe('BUTTON');
      expect(button.type).toBe('button');
      expect(button.textContent?.trim()).toBe('資料不完整');
      expect(button.getAttribute('aria-expanded')).toBe('false');
      expect(xirrCard(root).contains(button)).toBe(true);
      expect(detail(root)).toBeNull();
    });

    it('has no tooltip on the withheld figure: nothing can cover the card title', () => {
      const { fixture } = flagged3m();
      select(fixture, '3M');

      const withheld = fixture.debugElement.query(By.css('.kpi-card .xirr-withheld'));
      expect(withheld.injector.get(Tooltip, null)).toBeNull();
      expect(withheld.nativeElement.hasAttribute('tabindex')).toBe(false);
      expect(fixture.debugElement.query(By.css('[data-testid="xirr-incomplete-toggle"]')).injector.get(Tooltip, null)).toBeNull();
    });

    it('opens the reason inside the card on a click and closes it on the next', () => {
      const { fixture, root } = flagged3m();
      select(fixture, '3M');

      toggle(root)!.click();
      fixture.detectChanges();

      const opened = detail(root)!;
      expect(opened.textContent?.trim()).toBe(note3m);
      expect(xirrCard(root).contains(opened)).toBe(true);
      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('true');
      expect(toggle(root)!.getAttribute('aria-controls')).toBe(opened.id);
      expect(opened.id).toBe('xirr-incomplete-detail');
      expect(footnote(root, 2)).toBe('3M · 股票 · 全市場 · 資料不完整');

      toggle(root)!.click();
      fixture.detectChanges();

      expect(detail(root)).toBeNull();
      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
    });

    it('names five symbols at most in the opened reason and counts the rest', () => {
      const unpriced = ['A1', 'A2', 'A3', 'A4', 'A5', 'A6', 'A7'].map(symbol => ({ symbol, market: 'US', reason: 'no_close_yet' as const }));
      const { fixture, root } = flagged3m({ portfolio_xirr_incomplete: { '3m': { opening_date: '2026-02-28', unpriced } } });
      select(fixture, '3M');

      toggle(root)!.click();
      fixture.detectChanges();

      expect(detail(root)!.textContent?.trim()).toBe(
        '期初日（2026-02-28）有持股查不到收盤價或匯率，這段期間的報酬率不顯示：A1、A2、A3、A4、A5 等 7 檔。',
      );
    });

    it('closes the reason when the range changes, also to another listed window and back', () => {
      const { fixture, root } = flagged3m({
        portfolio_xirr_1m: null,
        portfolio_xirr_incomplete: { '3m': incomplete3m, '1m': { ...incomplete3m, opening_date: '2026-04-29' } },
      });
      select(fixture, '3M');
      toggle(root)!.click();
      fixture.detectChanges();
      expect(detail(root)).not.toBeNull();

      select(fixture, '1M');

      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
      expect(detail(root)).toBeNull();

      select(fixture, '3M');

      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
      expect(detail(root)).toBeNull();
    });

    it('closes the reason when the note goes away, and it is closed when the note comes back', () => {
      const { fixture, root } = flagged3m();
      select(fixture, '3M');
      toggle(root)!.click();
      fixture.detectChanges();

      select(fixture, '1Y');

      expect(toggle(root)).toBeNull();
      expect(detail(root)).toBeNull();

      select(fixture, '3M');

      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
      expect(detail(root)).toBeNull();
    });

    it('keeps an open reason open across a reload that leaves the note as it is', () => {
      const { fixture, root } = flagged3m();
      select(fixture, '3M');
      toggle(root)!.click();
      fixture.detectChanges();
      const before = portfolioService.getSummary.mock.calls.length;

      // 刷新行情: a new summary object with the same listing.
      portfolioService.getSummary.mockReturnValue(
        of(buildSummary({ portfolio_xirr_3m: null, portfolio_xirr_incomplete: { '3m': { ...incomplete3m } } })),
      );
      fixture.componentInstance.loadSummary();
      vi.advanceTimersByTime(2000);
      fixture.detectChanges();

      expect(portfolioService.getSummary.mock.calls.length).toBeGreaterThan(before);
      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('true');
      expect(detail(root)!.textContent?.trim()).toBe(note3m);
    });

    it('hides a figure the API still sent for a listed window', () => {
      const { fixture } = flagged3m({ portfolio_xirr_3m: 0.9 });
      select(fixture, '3M');

      expect(xirrCard(fixture.nativeElement).querySelector('.value')?.textContent?.trim()).toBe('—');
      expect(fixture.componentInstance.selectedPortfolioXirr()).toBeNull();
    });

    it('keeps the ordinary gap text and its tooltip for a window that is null without a listing (API without the field)', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ portfolio_xirr_3m: null, portfolio_period_return_3m: null })));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      select(fixture, '3M');

      const placeholder = xirrCard(root).querySelector('.xirr-placeholder') as HTMLElement;
      expect(placeholder.textContent?.trim()).toBe('—');
      expect(placeholder.getAttribute('aria-label')).toBe('缺少此期間的期間報酬資料說明');
      // The older tooltip is as it was.
      const tooltip = fixture.debugElement.query(By.css('.kpi-card .xirr-placeholder')).injector.get(Tooltip);
      expect(tooltip.tooltipEvent).toBe('hover');
      expect(tooltip.content).toBe(fixture.componentInstance.xirrGapTooltip);
      expect(footnote(root, 2)).toBe('3M · 股票 · 全市場');
      expect(toggle(root)).toBeNull();
      expect(detail(root)).toBeNull();
      expect(xirrCard(root).querySelector('.xirr-withheld')).toBeNull();
    });
  });

  describe('period return on short windows (#609)', () => {
    const returnCard = (root: HTMLElement) => root.querySelectorAll('.kpi-card')[2] as HTMLElement;

    function select(fixture: ReturnType<typeof createFixture>, range: string): void {
      fixture.componentInstance.selectRange(range);
      fixture.detectChanges();
    }

    it('shows 期間報酬, the period value, and 自 MM/DD in meta for a same-year 3M start, and 年化報酬率 XIRR for 1Y', () => {
      portfolioService.getSummary.mockReturnValue(
        of(buildSummary({
          portfolio_xirr_3m: -0.469,
          portfolio_period_return_3m: -0.1475,
          portfolio_period_return_start_3m: '2026-09-24',
          portfolio_xirr_1y: 0.184,
        })),
      );
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      expect(returnCard(root).querySelector('.label')?.textContent?.trim()).toBe('年化報酬率 XIRR');
      expect(returnCard(root).querySelector('.value')?.textContent?.trim()).toBe('18.4%');
      expect(footnote(root, 2)).toBe('1Y · 股票 · 全市場');

      select(fixture, '3M');

      expect(returnCard(root).querySelector('.label')?.textContent?.trim()).toBe('期間報酬');
      expect(returnCard(root).querySelector('.value')?.textContent?.trim()).toBe('−14.8%');
      expect(returnCard(root).querySelector('.value')?.classList.contains('down')).toBe(true);
      expect(footnote(root, 2)).toBe('3M · 自 09/24 · 股票 · 全市場');
    });

    it('shows the year (自 YYYY/MM/DD) when the period start is in a different Taipei calendar year', () => {
      expect(formatPeriodStart('2026-09-24', new Date('2026-10-22T05:00:00Z'))).toBe('自 09/24');
      expect(formatPeriodStart('2025-12-20', new Date('2026-01-15T05:00:00Z'))).toBe('自 2025/12/20');
      // 2026-12-31T16:30:00Z is already 2027-01-01 00:30 in Asia/Taipei.
      expect(formatPeriodStart('2026-12-31', new Date('2026-12-31T16:30:00Z'))).toBe('自 2026/12/31');

      now = new Date('2026-01-15T05:00:00Z');
      portfolioService.getSummary.mockReturnValue(
        of(buildSummary({
          portfolio_period_return_3m: 0.062,
          portfolio_period_return_start_3m: '2025-10-15',
        })),
      );
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      select(fixture, '3M');

      expect(footnote(root, 2)).toBe('3M · 自 2025/10/15 · 股票 · 全市場');
    });

    it('shows — with 期間報酬 placeholder aria-label for YTD when period return is null', () => {
      portfolioService.getSummary.mockReturnValue(
        of(buildSummary({
          portfolio_xirr_ytd: null,
          portfolio_period_return_ytd: null,
          portfolio_period_return_start_ytd: null,
        })),
      );
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      select(fixture, 'YTD');

      expect(returnCard(root).querySelector('.label')?.textContent?.trim()).toBe('期間報酬');
      const placeholder = returnCard(root).querySelector('.xirr-placeholder') as HTMLElement;
      expect(placeholder.textContent?.trim()).toBe('—');
      expect(placeholder.getAttribute('aria-label')).toBe('缺少此期間的期間報酬資料說明');
      expect(footnote(root, 2)).toBe('YTD · 股票 · 全市場');
    });

    it.each([
      ['without a start date on 1 January Taipei', new Date('2027-01-01T02:00:00Z'), null],
      ['with today as the start date on 1 January Taipei', new Date('2026-12-31T16:30:00Z'), '2027-01-01'],
    ])('shows 今年剛開始，明天起顯示 and no 請重算 anywhere in the card for 0-day YTD (%s)', (_label, clockDate, startDate) => {
      now = clockDate;
      portfolioService.getSummary.mockReturnValue(
        of(buildSummary({
          portfolio_xirr_ytd: null,
          portfolio_period_return_ytd: null,
          portfolio_period_return_start_ytd: startDate,
        })),
      );
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      select(fixture, 'YTD');

      const card = returnCard(root);
      expect(card.querySelector('.label')?.textContent?.trim()).toBe('期間報酬');
      const dash = card.querySelector('.xirr-zero-day') as HTMLElement;
      expect(dash).not.toBeNull();
      expect(dash.textContent?.trim()).toBe('—');
      expect(dash.getAttribute('aria-label')).toBe('今年剛開始，明天起顯示');
      const tooltip = fixture.debugElement.query(By.css('.kpi-card .xirr-zero-day')).injector.get(Tooltip);
      expect(tooltip.content).toBe('今年剛開始，明天起顯示');
      expect(card.querySelector('.xirr-placeholder')).toBeNull();
      expect(card.querySelector('.xirr-withheld')).toBeNull();

      expect(footnote(root, 2)).toBe('YTD · 今年剛開始，明天起顯示 · 股票 · 全市場');
      expect(card.textContent).not.toContain('請重算');
      const ariaLabels = Array.from(card.querySelectorAll('[aria-label]')).map(el => el.getAttribute('aria-label') ?? '');
      expect(ariaLabels.some(label => label.includes('請重算'))).toBe(false);
      expect(String(tooltip.content ?? '')).not.toContain('請重算');
    });

    it('shows — and 資料不完整 toggle that expands the holdings list for an incomplete 3M window, never the period return', () => {
      portfolioService.getSummary.mockReturnValue(
        of(buildSummary({
          portfolio_xirr_3m: null,
          portfolio_period_return_3m: 0.25,
          portfolio_period_return_start_3m: '2026-07-20',
          portfolio_xirr_incomplete: {
            '3m': {
              opening_date: '2026-07-20',
              unpriced: [{ symbol: '0000Z1', market: 'TW', reason: 'no_close_yet' }],
            },
          },
        })),
      );
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      select(fixture, '3M');

      expect(returnCard(root).querySelector('.label')?.textContent?.trim()).toBe('期間報酬');
      expect(returnCard(root).querySelector('.xirr-withheld')?.textContent?.trim()).toBe('—');
      expect(returnCard(root).querySelector('.value')?.textContent).not.toContain('25');
      const button = root.querySelector('[data-testid="xirr-incomplete-toggle"]') as HTMLButtonElement;
      expect(button.textContent?.trim()).toBe('資料不完整');
      expect(footnote(root, 2)).toBe('3M · 股票 · 全市場 · 資料不完整');

      button.click();
      fixture.detectChanges();
      const opened = root.querySelector('[data-testid="xirr-incomplete-detail"]') as HTMLElement;
      expect(opened).not.toBeNull();
      expect(opened.textContent).toContain('0000Z1');
    });

    it('wraps every footer segment in the no-wrap .seg class so words cannot break mid-word', () => {
      portfolioService.getSummary.mockReturnValue(
        of(buildSummary({
          portfolio_period_return_3m: 0.08,
          portfolio_period_return_start_3m: '2026-09-24',
          portfolio_xirr_incomplete: {
            '1m': {
              opening_date: '2026-09-22',
              unpriced: [{ symbol: '0000Z2', market: 'TW', reason: 'no_close_yet' }],
            },
          },
        })),
      );
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      select(fixture, '3M');
      const segs3m = Array.from(returnCard(root).querySelectorAll('.kpi-card-footer .meta .seg')).map(el => el.textContent?.trim());
      expect(segs3m).toEqual(['3M', '自 09/24', '股票', '全市場']);

      select(fixture, '1M');
      const segs1m = Array.from(returnCard(root).querySelectorAll('.kpi-card-footer .meta .seg')).map(el => el.textContent?.trim());
      expect(segs1m).toEqual(['1M', '股票', '全市場', '資料不完整']);

      const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/dashboard/dashboard.scss'), 'utf8');
      expect(css).toMatch(/\.kpi-card-footer\s+\.meta\s+\.seg\s*\{[^}]*white-space:\s*nowrap/s);
    });

    it('shows 期間報酬 on an expanded holding card for 1M and XIRR for 5Y', () => {
      const holding: StockHolding = {
        ...buildHolding(),
        symbol: 'ZZA',
        name: 'ZZA',
        xirr: 0.42,
        xirr_1m: 0.9,
        period_return_1m: 0.055,
      };
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ holdings: [holding] })));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      (root.querySelector('.stock-row') as HTMLElement).click();
      fixture.detectChanges();

      const lastDetail = () => {
        const cells = Array.from(root.querySelectorAll('.detail-panel .d')) as HTMLElement[];
        return cells[cells.length - 1];
      };

      select(fixture, '1M');
      expect(lastDetail().querySelector('small')?.textContent?.trim()).toBe('期間報酬');
      expect(lastDetail().querySelector('div')?.textContent?.trim()).toBe('5.5%');

      select(fixture, '5Y');
      expect(lastDetail().querySelector('small')?.textContent?.trim()).toBe('XIRR');
      expect(lastDetail().querySelector('div')?.textContent?.trim()).toBe('42.0%');
    });
  });

  describe('the owner\'s remark beside the lifetime XIRR (portfolio_xirr_note)', () => {
    // An invented sentence: the real one is a setting on the host.
    const remark = '示範註記：某券商的期初部位以成本入帳，全期報酬率略為高估。';
    const xirrCard = (root: HTMLElement) => root.querySelectorAll('.kpi-card')[2] as HTMLElement;
    const toggle = (root: HTMLElement) => root.querySelector('[data-testid="xirr-note-toggle"]') as HTMLButtonElement | null;
    const detail = (root: HTMLElement) => root.querySelector('[data-testid="xirr-note-detail"]') as HTMLElement | null;
    const incompleteToggle = (root: HTMLElement) => root.querySelector('[data-testid="xirr-incomplete-toggle"]') as HTMLButtonElement | null;

    function withNote(extra: Partial<PortfolioSummary> = {}) {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ portfolio_xirr_note: remark, ...extra })));
      const fixture = createFixture();
      return { fixture, root: fixture.nativeElement as HTMLElement };
    }

    function select(fixture: ReturnType<typeof createFixture>, range: string): void {
      fixture.componentInstance.selectRange(range);
      fixture.detectChanges();
    }

    it('renders nothing without a note: the card is as it was on every range', () => {
      for (const note of [undefined, null, '', '   ']) {
        portfolioService.getSummary.mockReturnValue(of(buildSummary({ portfolio_xirr_note: note })));
        const fixture = createFixture();
        const root = fixture.nativeElement as HTMLElement;
        select(fixture, '5Y');

        expect(xirrCard(root).querySelector('.value')?.textContent?.trim()).toBe('50.0%');
        expect(footnote(root, 2)).toBe('5Y · 股票 · 全市場');
        expect(toggle(root)).toBeNull();
        expect(detail(root)).toBeNull();
        fixture.destroy();
      }
    });

    it('shows a closed 註記 button on 5Y, inside the card, and the figure stays', () => {
      const { fixture, root } = withNote();
      select(fixture, '5Y');

      expect(xirrCard(root).querySelector('.value')?.textContent?.trim()).toBe('50.0%');
      expect(footnote(root, 2)).toBe('5Y · 股票 · 全市場 · 註記');
      const button = toggle(root)!;
      expect(button.tagName).toBe('BUTTON');
      expect(button.type).toBe('button');
      expect(button.textContent?.trim()).toBe('註記');
      expect(button.getAttribute('aria-expanded')).toBe('false');
      expect(button.hasAttribute('aria-controls')).toBe(false);
      expect(xirrCard(root).contains(button)).toBe(true);
      expect(detail(root)).toBeNull();
      // No tooltip: the text opens inside the card.
      expect(fixture.debugElement.query(By.css('[data-testid="xirr-note-toggle"]')).injector.get(Tooltip, null)).toBeNull();
    });

    it('opens the remark inside the card on a click and closes it on the next', () => {
      const { fixture, root } = withNote();
      select(fixture, '5Y');

      toggle(root)!.click();
      fixture.detectChanges();

      const opened = detail(root)!;
      expect(opened.textContent?.trim()).toBe(remark);
      expect(opened.id).toBe('xirr-note-detail');
      expect(xirrCard(root).contains(opened)).toBe(true);
      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('true');
      expect(toggle(root)!.getAttribute('aria-controls')).toBe('xirr-note-detail');

      toggle(root)!.click();
      fixture.detectChanges();

      expect(detail(root)).toBeNull();
      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
    });

    it('does not show the button on the window ranges', () => {
      const { fixture, root } = withNote();

      for (const range of ['1M', '3M', 'YTD', '1Y']) {
        select(fixture, range);
        expect(toggle(root)).toBeNull();
        expect(detail(root)).toBeNull();
        expect(footnote(root, 2)).toBe(`${range} · 股票 · 全市場`);
      }
    });

    it('closes the remark when the range changes, and it is closed on the way back', () => {
      const { fixture, root } = withNote();
      select(fixture, '5Y');
      toggle(root)!.click();
      fixture.detectChanges();
      expect(detail(root)).not.toBeNull();

      select(fixture, '1Y');
      expect(toggle(root)).toBeNull();
      expect(detail(root)).toBeNull();

      select(fixture, '5Y');
      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
      expect(detail(root)).toBeNull();
    });

    it('keeps an open remark open across a reload with the same text and closes it when the text changes', () => {
      const { fixture, root } = withNote();
      select(fixture, '5Y');
      toggle(root)!.click();
      fixture.detectChanges();

      portfolioService.getSummary.mockReturnValue(of(buildSummary({ portfolio_xirr_note: remark })));
      fixture.componentInstance.loadSummary();
      vi.advanceTimersByTime(2000);
      fixture.detectChanges();
      expect(detail(root)!.textContent?.trim()).toBe(remark);

      portfolioService.getSummary.mockReturnValue(of(buildSummary({ portfolio_xirr_note: '示範註記：另一句。' })));
      fixture.componentInstance.loadSummary();
      vi.advanceTimersByTime(2000);
      fixture.detectChanges();
      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
      expect(detail(root)).toBeNull();
    });

    it('prints the remark as text: markup in it is shown, not run', () => {
      const { fixture, root } = withNote({ portfolio_xirr_note: '<b>bold</b> <img src=x onerror="alert(1)"> & more' });
      select(fixture, '5Y');
      toggle(root)!.click();
      fixture.detectChanges();

      const opened = detail(root)!;
      expect(opened.textContent?.trim()).toBe('<b>bold</b> <img src=x onerror="alert(1)"> & more');
      expect(opened.children.length).toBe(0);
    });

    it('shows no button when there is no lifetime figure to remark on', () => {
      const { fixture, root } = withNote({ portfolio_xirr: undefined });
      select(fixture, '5Y');

      expect(xirrCard(root).querySelector('.value')?.textContent?.trim()).toBe('—');
      expect(toggle(root)).toBeNull();
    });

    it('is never on the card together with 資料不完整: a listed window shows that one, 5Y shows the remark', () => {
      const { fixture, root } = withNote({
        portfolio_xirr_3m: null,
        portfolio_xirr_incomplete: { '3m': { opening_date: '2026-02-28', unpriced: [{ symbol: '0000T1', market: 'TW', reason: 'no_close_yet' }] } },
      });

      select(fixture, '3M');
      expect(incompleteToggle(root)).not.toBeNull();
      expect(toggle(root)).toBeNull();
      expect(footnote(root, 2)).toBe('3M · 股票 · 全市場 · 資料不完整');
      incompleteToggle(root)!.click();
      fixture.detectChanges();
      expect(detail(root)).toBeNull();

      select(fixture, '5Y');
      expect(incompleteToggle(root)).toBeNull();
      expect(root.querySelector('[data-testid="xirr-incomplete-detail"]')).toBeNull();
      expect(toggle(root)!.getAttribute('aria-expanded')).toBe('false');
      toggle(root)!.click();
      fixture.detectChanges();
      expect(detail(root)!.textContent?.trim()).toBe(remark);
      expect(root.querySelector('[data-testid="xirr-incomplete-detail"]')).toBeNull();
    });
  });

  describe('page header', () => {
    function header(fixture: ReturnType<typeof createFixture>): HTMLElement {
      return (fixture.nativeElement as HTMLElement).querySelector('app-page-header')!;
    }

    it('shows 資料讀取於 with the summary read time from the injected clock on open', () => {
      const fixture = TestBed.createComponent(PortfolioDashboardComponent);
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:00 · 盤中');
      expect(portfolioService.getRecalcStatus).not.toHaveBeenCalled();
    });

    it('shows no quote time line when the initial summary request fails', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      portfolioService.getSummary.mockReturnValue(throwError(() => ({ status: 500 })));
      const fixture = createFixture();

      expect(header(fixture).querySelector('.page-subtitle')).toBeNull();
      expect(header(fixture).querySelector('h1')).not.toBeNull();
    });

    it('shows 行情更新於 after a click whose refreshQuotes returns directly without scheduling', () => {
      const fixture = createFixture();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:00 · 盤中');

      now = new Date('2026-10-22T05:10:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of(null));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:10 · 盤中');
    });

    it('shows 行情更新於 after a click whose scheduled poll completes', () => {
      const fixture = createFixture();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:00 · 盤中');

      now = new Date('2026-10-22T05:15:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of({ refresh_scheduled: true }));
      portfolioService.getRecalcStatus.mockReturnValue(of({
        state: 'idle',
        quote_refresh: { state: 'completed' },
      }));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      vi.advanceTimersByTime(1000);
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:15 · 盤中');
    });

    it.each(['partial', 'failed'] as const)(
      'shows 資料讀取於 when a scheduled poll ends %s',
      (finalState) => {
        const fixture = createFixture();
        // Start from a refreshed header so this also verifies the label reverts to 資料讀取於.
        now = new Date('2026-10-22T05:05:00Z');
        portfolioService.refreshQuotes.mockReturnValue(of(null));
        (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
        fixture.detectChanges();
        expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:05 · 盤中');

        now = new Date('2026-10-22T05:15:00Z');
        portfolioService.refreshQuotes.mockReturnValue(of({ refresh_scheduled: true }));
        portfolioService.getRecalcStatus.mockReturnValue(of({
          state: 'idle',
          quote_refresh: { state: finalState },
        }));
        (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
        vi.advanceTimersByTime(1000);
        fixture.detectChanges();

        expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:15 · 盤中');
      },
    );

    it('shows 資料讀取於 when a scheduled poll times out', () => {
      const fixture = createFixture();
      now = new Date('2026-10-22T05:05:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of(null));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:05 · 盤中');

      now = new Date('2026-10-22T05:15:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of({ refresh_scheduled: true }));
      portfolioService.getRecalcStatus.mockReturnValue(of({
        state: 'idle',
        quote_refresh: { state: 'running' },
      }));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      vi.advanceTimersByTime(30_000);
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:15 · 盤中');
    });

    it('shows 資料讀取於 when a scheduled poll errors', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const fixture = createFixture();
      now = new Date('2026-10-22T05:05:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of(null));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:05 · 盤中');

      now = new Date('2026-10-22T05:15:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of({ refresh_scheduled: true }));
      portfolioService.getRecalcStatus.mockReturnValue(throwError(() => ({ status: 500 })));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      vi.advanceTimersByTime(1000);
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:15 · 盤中');
    });

    it.each([
      ['409', { status: 409 }],
      ['HTTP 500', { status: 500 }],
    ] as const)('shows 資料讀取於 when refreshQuotes fails with %s', (_label, error) => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const fixture = createFixture();
      now = new Date('2026-10-22T05:05:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of(null));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:05 · 盤中');

      now = new Date('2026-10-22T05:15:00Z');
      portfolioService.refreshQuotes.mockReturnValue(throwError(() => error));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:15 · 盤中');
    });

    it('turns 行情更新於 back to 資料讀取於 with the newer time after a summary-error retry read', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      now = new Date('2026-10-22T05:10:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of(null));
      root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:10 · 盤中');

      // A later summary read fails: the earlier 行情更新於 stays until the retry succeeds.
      now = new Date('2026-10-22T05:15:00Z');
      portfolioService.getSummary.mockReturnValue(throwError(() => ({ status: 500 })));
      fixture.componentInstance.reloadSummary();
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:10 · 盤中');

      now = new Date('2026-10-22T05:25:00Z');
      portfolioService.getSummary.mockReturnValue(of(buildSummary()));
      root.querySelector<HTMLButtonElement>('.summary-reload-error .banner-action')!.click();
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:25 · 盤中');
    });

    it('does not let an older in-flight refresh turn the label to 行情更新於 after a newer failing refresh', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const first$ = new Subject<unknown>();
      const second$ = new Subject<unknown>();
      const fixture = createFixture();
      portfolioService.refreshQuotes.mockReturnValueOnce(first$).mockReturnValueOnce(second$);

      fixture.componentInstance.loadSummary();
      fixture.componentInstance.loadSummary();
      now = new Date('2026-10-22T05:15:00Z');
      second$.error({ status: 500 });
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:15 · 盤中');

      now = new Date('2026-10-22T05:20:00Z');
      first$.next(null);
      first$.complete();
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:15 · 盤中');
    });

    it('keeps the earlier quote time line when a later summary read fails', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const fixture = createFixture();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:00 · 盤中');

      now = new Date('2026-10-22T05:15:00Z');
      portfolioService.getSummary.mockReturnValue(throwError(() => ({ status: 500 })));
      fixture.componentInstance.reloadSummary();
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:00 · 盤中');
    });

    it('re-tags the quote line as the clock passes the session close', () => {
      now = new Date('2026-10-22T05:20:00Z');
      const fixture = createFixture();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:20 · 盤中');

      now = new Date('2026-10-22T05:31:00Z');
      vi.advanceTimersByTime(60_000);
      fixture.detectChanges();

      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:20 · 台股收盤');
    });

    it('dates the quote line as MM/DD HH:mm when the read was on an earlier Taipei day, for both 資料讀取於 and 行情更新於', () => {
      now = new Date('2026-10-21T05:30:00Z');
      const fixture = createFixture();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 13:30 · 台股收盤');

      now = new Date('2026-10-22T05:00:00Z');
      vi.advanceTimersByTime(60_000);
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('資料讀取於 10/21 13:30 · 盤中');

      // Refresh on 10/21 at 13:30, then view on 10/22 at 13:00 Taipei.
      now = new Date('2026-10-21T05:30:00Z');
      portfolioService.refreshQuotes.mockReturnValue(of(null));
      (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 13:30 · 台股收盤');

      now = new Date('2026-10-22T05:00:00Z');
      vi.advanceTimersByTime(60_000);
      fixture.detectChanges();
      expect(header(fixture).querySelector('.page-subtitle')?.textContent?.trim()).toBe('行情更新於 10/21 13:30 · 盤中');
    });

    it('falls back to 全部 when the filtered market disappears after a reload', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        holdings: [buildHolding(), { ...buildHolding(), symbol: 'AAPL', market: 'US', native_currency: 'USD' }],
      })));
      const fixture = createFixture();
      fixture.componentInstance.selectMarketFilter('US');
      fixture.detectChanges();

      portfolioService.getSummary.mockReturnValue(of(buildSummary()));
      fixture.componentInstance.loadSummary();
      fixture.detectChanges();

      expect(fixture.componentInstance.marketFilter()).toBe('ALL');
      expect((fixture.nativeElement as HTMLElement).querySelector('.hero')).not.toBeNull();
    });

    const twoMarkets = () => portfolioService.getSummary.mockReturnValue(of(buildSummary({
      holdings: [buildHolding(), { ...buildHolding(), symbol: 'AAPL', market: 'US', native_currency: 'USD' }],
    })));

    it('phone: the market toggle renders under the header at full width and the header holds a ⋯ menu', () => {
      TestBed.inject(LayoutModeService).set('phone');
      try {
        twoMarkets();
        const fixture = createFixture();
        const root = fixture.nativeElement as HTMLElement;
        const toggle = root.querySelector('.portfolio-dashboard > .market-toggle-row app-seg-toggle.block');

        expect(header(fixture).querySelector('.market-toggle')).toBeNull();
        expect(toggle).not.toBeNull();
        expect(header(fixture).nextElementSibling).toBe(toggle!.parentElement);
        expect(header(fixture).querySelector('.header-more')).not.toBeNull();
        expect(Array.from(header(fixture).querySelectorAll('a')).some(a => a.textContent?.includes('匯入券商'))).toBe(false);
        expect(Array.from(header(fixture).querySelectorAll('app-btn')).some(b => b.textContent?.includes('刷新行情'))).toBe(false);
        expect(header(fixture).classList).not.toContain('actions-below');
      } finally {
        TestBed.inject(LayoutModeService).set(null);
      }
    });

    it('phone: the ⋯ menu lists 匯入券商 (link) and 刷新行情 (runs the refresh, disabled while it loads, KPI skeleton shown)', () => {
      TestBed.inject(LayoutModeService).set('phone');
      try {
        const refresh$ = new Subject<unknown>();
        const fixture = createFixture();
        portfolioService.refreshQuotes.mockReturnValue(refresh$);
        const root = fixture.nativeElement as HTMLElement;
        const open = () => {
          (header(fixture).querySelector('.header-more') as HTMLButtonElement).click();
          fixture.detectChanges();
          return Array.from(header(fixture).querySelectorAll('.header-menu-item')) as HTMLElement[];
        };

        let items = open();
        expect(items.map(i => i.textContent?.trim())).toEqual(['匯入券商', '刷新行情']);
        expect(items[0].getAttribute('href')).toContain('/portfolio/import?type=broker');

        items[1].click();
        fixture.detectChanges();
        expect(portfolioService.refreshQuotes).toHaveBeenCalledTimes(1);
        expect(header(fixture).querySelector('.header-menu')).toBeNull();
        expect(root.querySelector('.kpi-row p-skeleton')).not.toBeNull();

        items = open();
        expect(items[1].getAttribute('aria-disabled')).toBe('true');
        items[1].click();
        fixture.detectChanges();
        expect(portfolioService.refreshQuotes).toHaveBeenCalledTimes(1);

        portfolioService.getRecalcStatus.mockReturnValue(of({ state: 'completed' }));
        refresh$.next({ refresh_scheduled: true });
        refresh$.complete();
        vi.advanceTimersByTime(2000);
        fixture.detectChanges();
        expect(root.querySelector('.kpi-row p-skeleton')).toBeNull();
        // The menu stayed open across the release; the item is enabled again in place.
        expect(header(fixture).querySelector('.header-menu')).not.toBeNull();
        expect(header(fixture).querySelectorAll('.header-menu-item')[1].getAttribute('aria-disabled')).toBeNull();
      } finally {
        TestBed.inject(LayoutModeService).set(null);
      }
    });

    it('phone: single market — no toggle row at all', () => {
      TestBed.inject(LayoutModeService).set('phone');
      try {
        const fixture = createFixture();

        expect((fixture.nativeElement as HTMLElement).querySelector('.market-toggle-row')).toBeNull();
      } finally {
        TestBed.inject(LayoutModeService).set(null);
      }
    });

    it('links 匯入券商 to the unified import page with the broker type', () => {
      const fixture = createFixture();
      const link = Array.from(header(fixture).querySelectorAll('a')).find(a => a.textContent?.includes('匯入券商'));

      expect(link?.getAttribute('href')).toBe('/portfolio/import?type=broker');
      expect(link?.classList.contains('hub-link-btn')).toBe(true);
    });

    it('puts the market toggle in the header with Chinese labels', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        holdings: [buildHolding(), { ...buildHolding(), symbol: 'AAPL', market: 'US', native_currency: 'USD' }],
      })));
      const fixture = createFixture();
      const toggle = header(fixture).querySelector('.market-toggle');

      expect(toggle).not.toBeNull();
      expect(toggle!.querySelector('[role="radiogroup"]')?.getAttribute('aria-label')).toBe('市場');
      expect(Array.from(toggle!.querySelectorAll('button')).map(b => b.textContent?.trim())).toEqual(['全部', '台股', '美股']);
      expect((fixture.nativeElement as HTMLElement).querySelector('.holdings .market-tabs, .holdings app-seg-toggle')).toBeNull();
    });

    it('hides the market toggle when holdings and market totals hold one market', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        market_totals: {
          TW: { currency: 'TWD', cost: 900, market_value: 1000, unrealized_pnl: 100, recorded_dividends: 20,
            pending_dividends_net: 0, estimated_pnl_with_dividends: 120, estimated_pnl_percent: 13.33 },
        },
      })));
      const fixture = createFixture();

      expect(header(fixture).querySelector('.market-toggle')).toBeNull();
    });
  });

  describe('總資產 hero', () => {
    function hero(fixture: ReturnType<typeof createFixture>): HTMLElement | null {
      return (fixture.nativeElement as HTMLElement).querySelector('.hero');
    }

    it('shows the total, today and the composition bar before the KPI cards', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ total_pending_dividends_net: 14600 })));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      const el = hero(fixture)!;

      expect(el).not.toBeNull();
      expect(el.compareDocumentPosition(root.querySelector('.kpi-card')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(el.querySelector('.hero-label')?.textContent?.trim()).toBe('總資產 · TWD');
      expect(el.querySelector('.hero-total')?.textContent?.trim()).toBe('$1,250');

      const today = el.querySelector('.hero-today')!;
      expect(today.querySelector('.hero-today-label')?.textContent?.trim()).toBe('今日');
      expect(today.querySelector('.hero-today-amount')?.textContent?.trim()).toBe('+$10');
      expect(today.querySelector('.hero-today-amount')?.classList).toContain('up');
      expect(today.querySelector('app-pct-badge')?.textContent?.trim()).toBe('+0.8%');

      const bar = el.querySelector('.composition-bar')!;
      expect(bar.getAttribute('role')).toBe('img');
      expect(bar.getAttribute('aria-label')).toBe('資產組成：股票 80.0%，現金 20.0%');
      expect(Array.from(bar.querySelectorAll<HTMLElement>('span')).map(s => s.style.flexGrow)).toEqual(['80', '20']);

      const legend = Array.from(el.querySelectorAll<HTMLElement>('.legend-item')).map(item => [
        item.querySelector('.legend-label')?.textContent?.trim(),
        item.querySelector('.legend-value')?.textContent?.trim(),
      ]);
      expect(legend).toEqual([['股票市值', '$1,000'], ['交割戶現金', '$250'], ['待收股利', '$14,600']]);
      expect(el.querySelectorAll('.legend-item')[2].querySelector('.swatch.dashed')).not.toBeNull();
    });

    it('shows a falling day in the down colour', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ total_day_pnl: -10 })));
      const fixture = createFixture();
      const today = hero(fixture)!.querySelector('.hero-today')!;

      expect(today.querySelector('.hero-today-amount')?.textContent?.trim()).toBe('−$10');
      expect(today.querySelector('.hero-today-amount')?.classList).toContain('down');
      expect(today.querySelector('app-pct-badge')?.textContent?.trim()).toBe('−0.8%');
    });

    it('gives a day change that rounds to $0 neither trend colour', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ total_day_pnl: -0.4 })));
      const fixture = createFixture();
      const amount = hero(fixture)!.querySelector('.hero-today-amount')!;

      expect(amount.textContent?.trim()).toBe('$0');
      expect(amount.classList).not.toContain('up');
      expect(amount.classList).not.toContain('down');
    });

    it('shows a dash for the day percent when the assets before today are not positive', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ total_day_pnl: 10, total_assets_twd: '10',
        total_market_value: 10, total_cash_twd: '0' })));
      const fixture = createFixture();
      const today = hero(fixture)!.querySelector('.hero-today')!;

      expect(today.querySelector('.hero-today-amount')?.textContent?.trim()).toBe('+$10');
      expect(today.querySelector('app-pct-badge')?.textContent?.trim()).toBe('—');
    });

    it('keeps a negative cash balance out of the bar but shows it in the legend', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ total_cash_twd: '-200', total_assets_twd: '800' })));
      const fixture = createFixture();
      const el = hero(fixture)!;
      const bar = el.querySelector('.composition-bar')!;

      expect(bar.getAttribute('aria-label')).toBe('資產組成：股票 100%，現金 0.0%');
      expect(Array.from(bar.querySelectorAll<HTMLElement>('span')).map(s => s.style.flexGrow)).toEqual(['100', '0']);
      expect(el.querySelectorAll('.legend-value')[1].textContent?.trim()).toBe('−$200');
    });

    it('shows the zero-futures hero exactly as before: two segments, no futures legend entry', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ futures_equity_twd: '0.0000' })));
      const el = hero(createFixture())!;
      expect(el.querySelectorAll('.composition-bar span').length).toBe(2);
      expect(el.querySelector('.composition-bar')!.getAttribute('aria-label')).toBe('資產組成：股票 80.0%，現金 20.0%');
      expect(Array.from(el.querySelectorAll('.legend-label')).map(l => l.textContent?.trim())).toEqual(['股票市值', '交割戶現金', '待收股利']);
    });

    it('uses a present total for the hero total, even "0"', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ total_assets_twd: '0', futures_equity_twd: '-1250' })));
      expect(hero(createFixture())!.querySelector('.hero-total')?.textContent?.trim()).toBe('$0');
    });

    it('adds a 期貨權益 segment and legend entry when futures equity is not zero', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        total_market_value: 600, total_cash_twd: '200', futures_equity_twd: '200', total_assets_twd: '1000',
      })));
      const el = hero(createFixture())!;
      const bar = el.querySelector('.composition-bar')!;
      expect(Array.from(bar.querySelectorAll<HTMLElement>('span')).map(s => s.style.flexGrow)).toEqual(['60', '20', '20']);
      expect(bar.getAttribute('aria-label')).toBe('資產組成：股票 60.0%，現金 20.0%，期貨權益 20.0%');
      expect(Array.from(el.querySelectorAll('.legend-label')).map(l => l.textContent?.trim()))
        .toEqual(['股票市值', '交割戶現金', '期貨權益', '待收股利']);
      expect(el.querySelectorAll('.legend-value')[2].textContent?.trim()).toBe('$200');
    });

    it('keeps a negative futures equity out of the bar but shows it with its sign in the legend', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        total_market_value: 1000, total_cash_twd: '250', futures_equity_twd: '-100', total_assets_twd: '1150',
      })));
      const el = hero(createFixture())!;
      const bar = el.querySelector('.composition-bar')!;
      expect(Array.from(bar.querySelectorAll<HTMLElement>('span')).map(s => s.style.flexGrow)).toEqual(['80', '20']);
      expect(el.querySelector('.hero-total')?.textContent?.trim()).toBe('$1,150');
      expect(el.querySelectorAll('.legend-value')[2].textContent?.trim()).toBe('−$100');
    });

    describe('期貨權益 stale mark', () => {
      const futuresSummary = (positionsOpen: boolean, prev: string | null | undefined) => ({
        as_of: '2026-11-23',
        value: { total_equity: '200', balance: '200', source_date: '2026-11-16', source_kind: 'daily', positions_open: positionsOpen, frozen: false },
        latest_daily: null,
        month: { month: '2026-11', pnl: '0', pnl_complete: true, pnl_reason: null, futures_realized: '0' },
        ...(prev === undefined ? {} : { prev_trading_day: prev }),
      });
      const withFutures = () => buildSummary({
        total_market_value: 600, total_cash_twd: '200', futures_equity_twd: '200', total_assets_twd: '1000',
      });
      const futuresItem = (el: HTMLElement) =>
        Array.from(el.querySelectorAll('.legend-item')).find(i => i.querySelector('.legend-label')?.textContent?.includes('期貨權益'))!;

      it('shows 「停在 MM/DD」 under 期貨權益 when the card reports stale data', () => {
        portfolioService.getSummary.mockReturnValue(of(withFutures()));
        portfolioService.getFuturesSummary.mockReturnValue(of(futuresSummary(true, '2026-11-23')));
        const el = hero(createFixture())!;
        const item = futuresItem(el);
        const chip = item.querySelector('[data-testid="futures-legend-stale"]')!;
        expect(chip.textContent!.replace(/\s+/g, ' ').trim()).toBe('停在 11/16');
        expect(chip.querySelector('.pi-exclamation-triangle')!.getAttribute('aria-hidden')).toBe('true');
        expect(item.querySelector('.legend-value')!.compareDocumentPosition(chip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
        expect(el.querySelectorAll('[data-testid="futures-legend-stale"]').length).toBe(1);
      });

      it.each([
        ['current data', true, '2026-11-16'],
        ['no prev_trading_day', true, undefined],
        ['a null prev_trading_day', true, null],
        ['沒有留倉', false, '2026-11-23'],
      ] as const)('has no mark for %s', (_name, open, prev) => {
        portfolioService.getSummary.mockReturnValue(of(withFutures()));
        portfolioService.getFuturesSummary.mockReturnValue(of(futuresSummary(open, prev)));
        const el = hero(createFixture())!;
        expect(futuresItem(el)).toBeDefined();
        expect(el.querySelector('[data-testid="futures-legend-stale"]')).toBeNull();
      });

      it('has no mark when the futures summary fails', () => {
        portfolioService.getSummary.mockReturnValue(of(withFutures()));
        portfolioService.getFuturesSummary.mockReturnValue(throwError(() => new Error('boom')));
        expect(hero(createFixture())!.querySelector('[data-testid="futures-legend-stale"]')).toBeNull();
      });

      it('clears the mark when a reload reports current data', () => {
        portfolioService.getSummary.mockReturnValue(of(withFutures()));
        portfolioService.getFuturesSummary.mockReturnValue(of(futuresSummary(true, '2026-11-23')));
        const fixture = createFixture();
        expect(hero(fixture)!.querySelector('[data-testid="futures-legend-stale"]')).not.toBeNull();
        portfolioService.getFuturesSummary.mockReturnValue(of(futuresSummary(true, '2026-11-16')));
        fixture.componentInstance.loadSummary();
        fixture.detectChanges();
        expect(hero(fixture)!.querySelector('[data-testid="futures-legend-stale"]')).toBeNull();
      });
    });

    it('is hidden while a market filter is active', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        holdings: [buildHolding(), { ...buildHolding(), symbol: 'AAPL', market: 'US', native_currency: 'USD' }],
      })));
      const fixture = createFixture();
      expect(hero(fixture)).not.toBeNull();

      fixture.componentInstance.selectMarketFilter('US');
      fixture.detectChanges();

      expect(hero(fixture)).toBeNull();
    });
  });

  it('renders total assets equal to market value when cash is zero', () => {
    portfolioService.getSummary.mockReturnValue(of(buildSummary({
      total_market_value: 500000,
      total_cash_twd: '0',
      total_assets_twd: '500000',
    })));
    const fixture = createFixture();
    const root = fixture.nativeElement as HTMLElement;

    const totalAssetsCard = Array.from(root.querySelectorAll<HTMLElement>('app-bento')).find(card =>
      card.textContent?.includes('總資產'),
    );

    expect(totalAssetsCard?.textContent).toContain('$500,000');
  });

  it('builds 帳戶總值 and 持股淨值 datasets', () => {
    const fixture = createFixture();
    const chartData = fixture.componentInstance.chartData as any;
    const chartOptions = fixture.componentInstance.chartOptions as any;

    expect(chartData.datasets).toHaveLength(2);
    expect(chartData.datasets[0]).toMatchObject({
      label: '帳戶總值',
      data: [140, 180],
      fill: '+1',
    });
    expect(chartData.datasets[1]).toMatchObject({
      label: '持股淨值',
      data: [100, 120],
      fill: true,
    });
    expect(chartOptions.scales.y.stacked).toBe(false);
    expect(chartOptions.scales.y.ticks.callback(3_450_000, 1, [{ value: 3_400_000 }, { value: 3_450_000 }])).toBe('3.45M');
  });

  it('collapses total assets onto total market value when backfill has not populated cash', () => {
    portfolioService.getNetworthHistory.mockReturnValue(of([
      { date: '2026-01-01', total_market_value: '100', total_cash_twd: '0', total_assets_twd: '100', total_cost: '80', total_unrealized_pnl: '20', total_dividends: '0', total_realized_pnl: '0', portfolio_xirr: null },
      { date: '2026-05-01', total_market_value: '120', total_cash_twd: '0', total_assets_twd: '120', total_cost: '80', total_unrealized_pnl: '40', total_dividends: '0', total_realized_pnl: '0', portfolio_xirr: null },
    ]));
    const fixture = createFixture();
    const chartData = fixture.componentInstance.chartData as any;

    expect(chartData.datasets).toHaveLength(2);
    expect(chartData.datasets[0].data).toEqual([100, 120]);
    expect(chartData.datasets[1].data).toEqual([100, 120]);
  });

  it('preserves the two-line chart layout when switching ranges', () => {
    const fixture = createFixture();

    const rangeButtons = Array.from(fixture.nativeElement.querySelectorAll('.range-tabs button')) as HTMLButtonElement[];
    rangeButtons.find(button => button.textContent?.trim() === '3M')!.click();
    fixture.detectChanges();

    expect((fixture.componentInstance.chartData as any).datasets).toHaveLength(2);
    expect((fixture.componentInstance.chartOptions as any).scales.y.stacked).toBe(false);
  });

  it('sets chart animation false and updates the chart on convention changes', async () => {
    const fixture = createFixture();
    const [deferBlock] = await fixture.getDeferBlocks();
    await deferBlock.render(DeferBlockState.Complete);
    fixture.detectChanges();
    const chart = fixture.debugElement.query(By.directive(ChartStubComponent)).componentInstance as ChartStubComponent;

    expect((fixture.componentInstance.chartOptions as any).animation).toBe(false);

    appearance.setGainLoss('western');
    fixture.detectChanges();

    expect(chart.chart.update).toHaveBeenCalledWith('none');
  });
  it('renders estimated main/holding amounts and breakdown from the summary response', () => {
    const holding = { ...buildHolding(), pending_dividends_net: 3090,
      estimated_pnl_with_dividends: 4690, estimated_pnl_percent: 93.8 };
    portfolioService.getSummary.mockReturnValue(of(buildSummary({
      holdings: [holding], estimated_pnl_with_dividends: 4690,
      estimated_pnl_percent: 93.8, total_unrealized_pnl: 1500, total_dividends: 100,
      total_pending_dividends_net: 3090,
    })));
    const fixture = createFixture();
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelector('.estimated-total')?.textContent).toContain('+$4,690');
    expect(root.querySelector('.stock-pnl')?.textContent).toContain('+$4,690');
    expect(root.querySelector('.stock-pnl')?.textContent).toContain('+93.8%');
    expect(root.querySelector('details')).toBeNull();
    const f = fixture.componentInstance;
    expect(footnote(root, 1)).toBe('股票 · 價差 +$1,500 · 股利 $100 · 待收 $3,090');
    (root.querySelector('.stock-row') as HTMLElement).click();
    fixture.detectChanges();
    expect(root.querySelector('.detail-panel')?.textContent).toContain('待收股利');
    expect(root.querySelector('.detail-panel')?.textContent).toContain('$3,090');
    expect(root.textContent).toContain('已記錄股利');
    expect(root.textContent).not.toContain('已入帳現金');
  });

  it('keeps closed TW receivables in TW filter and out of same-symbol US totals', () => {
    const us = { ...buildHolding(), market: 'US' as const, native_currency: 'USD',
      estimated_pnl_with_dividends_native: 25, estimated_pnl_percent_native: 5 };
    portfolioService.getSummary.mockReturnValue(of(buildSummary({ holdings: [us], market_totals: {
      TW: {currency: 'TWD', cost: 0, market_value: 0, unrealized_pnl: 0, recorded_dividends: 100,
        pending_dividends_net: 3090, estimated_pnl_with_dividends: 3190, estimated_pnl_percent: null},
      US: {currency: 'USD', cost: 500, market_value: 520, unrealized_pnl: 20, recorded_dividends: 5,
        pending_dividends_net: 0, estimated_pnl_with_dividends: 25, estimated_pnl_percent: 5},
    }})));
    const fixture = createFixture();
    const root = fixture.nativeElement as HTMLElement;
    for (const [market, amount] of [['TW', '+$3,190'], ['US', '+25.00 USD']]) {
      const label = market === 'TW' ? '台股' : '美股';
      const button = Array.from(root.querySelectorAll<HTMLButtonElement>('app-page-header .market-toggle button'))
        .find(b => b.textContent?.trim() === label)!;
      button.click(); fixture.detectChanges();
      expect(root.querySelector('.estimated-total')?.textContent).toContain(amount);
      expect(root.querySelectorAll('.stock-row')).toHaveLength(market === 'TW' ? 0 : 1);
    }
    expect(footnote(root, 1)).not.toContain('3,090');
    expect(footnote(root, 1)).toContain('待收 0.00 USD');
  });

  describe('market filter card titles', () => {
    const pick = (fixture: ReturnType<typeof createFixture>, label: string) => {
      const root = fixture.nativeElement as HTMLElement;
      Array.from(root.querySelectorAll<HTMLButtonElement>('app-page-header .market-toggle button'))
        .find(b => b.textContent?.trim() === label)!.click();
      fixture.detectChanges();
      return root;
    };
    const totals = (currency: string) => ({ currency, cost: 500, market_value: 520, unrealized_pnl: 20,
      recorded_dividends: 5, pending_dividends_net: 2, estimated_pnl_with_dividends: 27, estimated_pnl_percent: 5 });
    const holding = (market: 'US' | 'LSE', currency: string) => ({ ...buildHolding(), market, native_currency: currency });

    it.each([['TW', '台股'], ['US', '美股'], ['LSE', '英股']] as const)('titles the %s filter cards with %s, not the code', (code, name) => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        holdings: [buildHolding(), holding('US', 'USD'), holding('LSE', 'GBp')],
        market_totals: { TW: totals('TWD'), US: totals('USD'), LSE: totals('GBp') },
      })));
      const fixture = createFixture();
      const root = pick(fixture, name);
      const labels = Array.from(root.querySelectorAll<HTMLElement>('.kpi-card .label')).map(l => l.textContent?.replace(/\s+/g, ' ').trim());
      expect(labels[0]).toBe(`股票市值 · ${name}`);
      expect(labels[1]).toBe(`預估含息損益 · ${name}`);
      expect(labels[3]).toBe(`已記錄股利 · ${name}`);
      expect(root.querySelector('.kpi-row')?.textContent).not.toContain(`· ${code}`);
    });

    it('pins the LSE native dividend figure: the GBp bucket amount, printed as GBp', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        holdings: [buildHolding(), holding('LSE', 'GBp')],
        market_totals: { TW: totals('TWD'), LSE: { ...totals('GBp'), recorded_dividends: 1234.5, pending_dividends_net: 40 } },
      })));
      const fixture = createFixture();
      const root = pick(fixture, '英股');
      const card = Array.from(root.querySelectorAll<HTMLElement>('.kpi-card')).find(c => c.textContent?.includes('已記錄股利'))!;
      expect(card.querySelector('.value')?.textContent?.trim()).toBe('1,234.50 GBp');
      expect(card.querySelector('.value')?.classList).toContain('foreign');
    });
  });

  it('gives KPI values the foreign clamp only when the market filter selects a non-TWD market', () => {
    const us = { ...buildHolding(), market: 'US' as const, native_currency: 'USD' };
    portfolioService.getSummary.mockReturnValue(of(buildSummary({ holdings: [us], market_totals: {
      US: {currency: 'USD', cost: 500, market_value: 520, unrealized_pnl: 20, recorded_dividends: 5,
        pending_dividends_net: 2, estimated_pnl_with_dividends: 27, estimated_pnl_percent: 5},
    }})));
    const fixture = createFixture();
    const root = fixture.nativeElement as HTMLElement;
    const total = () => root.querySelector('.kpi-row .kpi-card .value') as HTMLElement;
    expect(total().classList).not.toContain('foreign');
    fixture.componentInstance.selectMarketFilter('US');
    fixture.detectChanges();
    expect(total().classList).toContain('foreign');
    expect(root.querySelector('.estimated-total')?.classList).toContain('foreign');
    fixture.componentInstance.selectMarketFilter('ALL');
    fixture.detectChanges();
    expect(total().classList).not.toContain('foreign');
  });

  it('shows unavailable estimated valuation/ratio instead of zero or pending-only profit', () => {
    portfolioService.getSummary.mockReturnValue(of(buildSummary({
      estimated_pnl_with_dividends: null, estimated_pnl_percent: null,
      total_pending_dividends_net: 3090,
      holdings: [{...buildHolding(), estimated_pnl_with_dividends: null, estimated_pnl_percent: null}],
    })));
    const fixture = createFixture();
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelector('.estimated-total')?.textContent?.trim()).toBe('—');
    expect(root.querySelector('.stock-pnl')?.textContent).not.toContain('30.00%');
    expect(footnote(root, 1)).toContain('待收 $3,090');
  });

  it('shows a dash when pending dividends are unavailable', () => {
    portfolioService.getSummary.mockReturnValue(of(buildSummary({
      total_pending_dividends_net: undefined,
    })));
    const fixture = createFixture();
    const root = fixture.nativeElement as HTMLElement;
    expect(footnote(root, 1)).toMatch(/待收 —$/);
  });

  it.each([
    [false, 1500], [true, 1500], [false, 0], [true, 0], [false, -1500], [true, -1500],
  ])('preserves price-only values with null estimates (grouped=%s, price=%s)', (grouped, price) => {
    const tw = { ...buildHolding(), unrealized_pnl: Number(price),
      estimated_pnl_with_dividends: null, estimated_pnl_percent: null };
    const holdings = grouped
      ? [tw, { ...buildHolding(), market: 'US' as const, native_currency: 'USD' }]
      : [tw];
    portfolioService.getSummary.mockReturnValue(of(buildSummary({
      total_unrealized_pnl: Number(price), estimated_pnl_with_dividends: null,
      estimated_pnl_percent: null, holdings,
    })));
    const fixture = createFixture();
    const root = fixture.nativeElement as HTMLElement;
    const formatted = price === 0 ? '$0' : price > 0 ? '+$1,500' : '−$1,500';
    expect(footnote(root, 1)).toContain('股票 · 價差 ' + formatted);
    expect(root.querySelector('.estimated-total')?.textContent?.trim()).toBe('—');
    expect(root.querySelector('[aria-label="預估含息損益率無法計算"]')).not.toBeNull();
    (root.querySelector('.stock-row') as HTMLElement).click();
    fixture.detectChanges();
    const priceDetail = Array.from(root.querySelectorAll('.detail-panel .d'))
      .find(element => element.querySelector('small')?.textContent === '未實現價差');
    const estimateDetail = Array.from(root.querySelectorAll('.detail-panel .d'))
      .find(element => element.querySelector('small')?.textContent === '預估含息損益');
    expect(priceDetail?.querySelector('div')?.textContent?.trim()).toBe(formatted);
    expect(estimateDetail?.querySelector('div')?.textContent?.trim()).toBe('—');
    expect(root.querySelector('.stock-pnl')?.textContent).not.toContain('30.00%');
  });

  describe('holding rows take trend colour from the displayed value', () => {
    function open(overrides: Partial<StockHolding>) {
      const holding = { ...buildHolding(), ...overrides };
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ holdings: [holding] })));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      (root.querySelector('.stock-row') as HTMLElement).click();
      fixture.detectChanges();
      return root;
    }
    const detail = (root: HTMLElement, label: string) =>
      Array.from(root.querySelectorAll('.detail-panel .d')).find(e => e.querySelector('small')?.textContent === label)!
        .querySelector('div') as HTMLElement;
    const neutral = (el: Element | null) => {
      expect(el?.classList.contains('up')).toBe(false);
      expect(el?.classList.contains('down')).toBe(false);
    };

    it('leaves a holding estimate of -0.4 TWD (prints $0) uncoloured', () => {
      const root = open({ estimated_pnl_with_dividends: -0.4, estimated_pnl_percent: 0 });
      expect(root.querySelector('.stock-pnl .pnl-amt')?.textContent?.trim()).toBe('$0');
      neutral(root.querySelector('.stock-pnl'));
    });

    it('still colours a visible holding estimate', () => {
      const root = open({ estimated_pnl_with_dividends: -40, estimated_pnl_percent: -1 });
      expect(root.querySelector('.stock-pnl')?.classList.contains('down')).toBe(true);
    });

    it('leaves an exact $0 TW 未實現價差 uncoloured and keeps a gain up', () => {
      neutral(detail(open({ unrealized_pnl: 0 }), '未實現價差'));
      expect(detail(open({ unrealized_pnl: 0 }), '未實現價差').textContent?.trim()).toBe('$0');
      expect(detail(open({ unrealized_pnl: 1500 }), '未實現價差').classList.contains('up')).toBe(true);
    });

    it('takes foreign 未實現價差 colour from the printed value and strips the sign from a rounded zero', () => {
      const foreign = (unrealized_pnl_native: number): Partial<StockHolding> => ({
        symbol: 'TEST',
        name: 'Test Corp',
        market: 'US',
        native_currency: 'USD',
        live_fx_rate_to_twd: 30,
        unrealized_pnl_native,
      });

      const exactZero = detail(open(foreign(0)), '未實現價差');
      expect(exactZero.textContent?.trim()).toBe('0.00 USD');
      neutral(exactZero);

      const tinyNegative = detail(open(foreign(-0.001)), '未實現價差');
      expect(tinyNegative.textContent?.trim()).toBe('0.00 USD');
      expect(tinyNegative.textContent).not.toContain('-');
      expect(tinyNegative.textContent).not.toContain('−');
      neutral(tinyNegative);

      const gain = detail(open(foreign(200)), '未實現價差');
      expect(gain.textContent?.trim()).toBe('200.00 USD');
      expect(gain.classList.contains('up')).toBe(true);
      expect(gain.classList.contains('down')).toBe(false);

      const loss = detail(open(foreign(-200)), '未實現價差');
      expect(loss.textContent?.trim()).toBe('-200.00 USD');
      expect(loss.classList.contains('down')).toBe(true);
      expect(loss.classList.contains('up')).toBe(false);
    });

    it('leaves a holding XIRR of -0.0004 (prints 0.0%) uncoloured', () => {
      const root = open({ xirr: -0.0004, xirr_1y: -0.0004 });
      const cell = detail(root, 'XIRR');
      expect(cell.textContent?.trim()).toBe('0.0%');
      neutral(cell);
      expect(detail(open({ xirr: 0.5, xirr_1y: 0.5 }), 'XIRR').classList.contains('up')).toBe(true);
    });

    it('formats per-share day change with the shared minus sign, grouping and displayed-value colour', () => {
      const dayEl = (overrides: Partial<StockHolding>) => {
        const root = open({ symbol: '9998', name: '測試股', ...overrides });
        return root.querySelector('.stock-day') as HTMLElement;
      };
      const text = (el: HTMLElement) => el.textContent?.replace(/\s+/g, ' ').trim() ?? '';

      const negative = dayEl({ day_change_amount: -5, day_change_percent: -0.77 });
      expect(text(negative)).toBe('−5.00 (−0.8%)');
      expect(text(negative)).not.toContain('-');
      expect(negative.classList.contains('down')).toBe(true);
      expect(negative.classList.contains('up')).toBe(false);

      const positive = dayEl({ day_change_amount: 5, day_change_percent: 0.77 });
      expect(text(positive)).toBe('+5.00 (+0.8%)');
      expect(positive.classList.contains('up')).toBe(true);
      expect(positive.classList.contains('down')).toBe(false);

      const zero = dayEl({ day_change_amount: 0, day_change_percent: 0 });
      expect(text(zero)).toBe('0.00 (0.0%)');
      neutral(zero);

      const roundedZero = dayEl({ day_change_amount: -0.004, day_change_percent: -0.04 });
      expect(text(roundedZero)).toBe('0.00 (0.0%)');
      neutral(roundedZero);

      const grouped = dayEl({ day_change_amount: -1250, day_change_percent: -2.5 });
      expect(text(grouped)).toBe('−1,250.00 (−2.5%)');
      expect(text(grouped)).not.toContain('-');
      expect(grouped.classList.contains('down')).toBe(true);
    });

    describe('the price and the PnL a phone shows: the currency symbol, no ISO code (#162)', () => {
      const flat = (text: string | null | undefined) => (text ?? '').replace(/\s+/g, ' ').trim();
      /**
       * The collapsed row of one holding as rendered in the given layout: a detached copy, because the live row
       * follows the layout mode and would re-render when the mode is put back.
       */
      const rowOf = (overrides: Partial<StockHolding>, mode: 'phone' | null) => {
        TestBed.inject(LayoutModeService).set(mode);
        try {
          const root = open({ symbol: '9998', name: '測試股', ...overrides });
          return (root.querySelector('.stock-row') as HTMLElement).cloneNode(true) as HTMLElement;
        } finally {
          TestBed.inject(LayoutModeService).set(null);
        }
      };
      /** What the price shows: its text without the visually hidden part. */
      const shown = (row: HTMLElement) => {
        const price = row.querySelector('.stock-price')!.cloneNode(true) as HTMLElement;
        price.querySelectorAll('.visually-hidden').forEach(e => e.remove());
        return flat(price.textContent);
      };
      /** The name the `role="button"` row takes from its content: its text without the aria-hidden parts. */
      const name = (row: HTMLElement) => {
        const copy = row.cloneNode(true) as HTMLElement;
        copy.querySelectorAll('[aria-hidden="true"]').forEach(e => e.remove());
        return flat(copy.textContent);
      };
      const price = (overrides: Partial<StockHolding>, mode: 'phone' | null) => shown(rowOf(overrides, mode));
      const us: Partial<StockHolding> = { market: 'US', native_currency: 'USD', native_close: 412.35 };
      const pence: Partial<StockHolding> = { market: 'LSE', native_currency: 'GBp', native_close: 8050 };
      const home: Partial<StockHolding> = { market: 'TW', native_currency: 'TWD', current_price: 1085 };

      it('drops the code and keeps the symbol on a phone', () => {
        expect(price(us, 'phone')).toBe('US$412.35');
        expect(price(pence, 'phone')).toBe('8050.0000p');
      });

      it('keeps the code of a currency without a symbol on a phone', () => {
        expect(price({ market: 'LSE', native_currency: 'CHF', native_close: 12 }, 'phone')).toBe('12.00 CHF');
      });

      it('leaves a home-currency price as it is, on a phone and on a wide screen', () => {
        expect(price(home, 'phone')).toBe('1,085.00');
        expect(price(home, null)).toBe('1,085.00');
      });

      it('leaves the wide-screen price as it is: the number and the code', () => {
        expect(price(us, null)).toBe('412.35 USD');
        expect(price(pence, null)).toBe('8050.0000 GBp');
      });

      it('keeps the row\'s name: the short price is hidden from it and the full price stays in hidden text', () => {
        for (const [holding, full] of [[us, '412.35 USD'], [pence, '8050.0000 GBp'], [home, '1,085.00']] as const) {
          const phone = rowOf(holding, 'phone');
          const wide = rowOf(holding, null);
          expect(name(wide)).toContain(full);
          expect(name(phone)).toBe(name(wide));
        }
        expect(name(rowOf(us, 'phone'))).not.toContain('US$');
        expect(name(rowOf(pence, 'phone'))).not.toContain('8050.0000p');
        const price = rowOf(us, 'phone').querySelector('.stock-price')!;
        expect(Array.from(price.children).map(c => [c.getAttribute('aria-hidden'), c.className, flat(c.textContent)])).toEqual([
          ['true', '', 'US$412.35'],
          [null, 'visually-hidden', '412.35 USD'],
        ]);
      });

      it('adds no hidden copy where the price already carries the code: a wide screen and a home-currency price', () => {
        for (const row of [rowOf(us, null), rowOf(pence, null), rowOf(home, null), rowOf(home, 'phone')]) {
          const price = row.querySelector('.stock-price')!;
          expect(price.children.length).toBe(0);
          expect(row.querySelectorAll('.stock-meta .visually-hidden').length).toBe(0);
        }
        expect(flat(rowOf(us, null).querySelector('.stock-meta')!.textContent).split('412.35 USD').length - 1).toBe(1);
      });

      describe('the PnL on the right of the row', () => {
        /** What the PnL shows: the amount without its visually hidden copy, and the percent. */
        const pnl = (overrides: Partial<StockHolding>, mode: 'phone' | null) => {
          const cell = rowOf(overrides, mode).querySelector('.stock-pnl')!;
          return [flat(cell.querySelector('.pnl-amt')?.textContent), flat(cell.querySelector('.pnl-pct')?.textContent)];
        };
        const usLoss: Partial<StockHolding> = { ...us, estimated_pnl_with_dividends_native: -3318, estimated_pnl_percent_native: -6.3 };
        const penceGain: Partial<StockHolding> = { ...pence, estimated_pnl_with_dividends_native: 6000, estimated_pnl_percent_native: 1.9 };
        const francGain: Partial<StockHolding> = {
          market: 'LSE', native_currency: 'CHF', native_close: 12, estimated_pnl_with_dividends_native: 1234.5, estimated_pnl_percent_native: 2,
        };
        const homeGain: Partial<StockHolding> = { ...home, estimated_pnl_with_dividends: 12345, estimated_pnl_percent: 4.2 };

        it('drops the code and keeps the symbol on a phone; sign, grouping, decimals and the percent stay', () => {
          expect(pnl(usLoss, 'phone')).toEqual(['−US$3,318.00', '(−6.3%)']);
          expect(pnl(penceGain, 'phone')).toEqual(['+6,000.00p', '(+1.9%)']);
        });

        it('keeps the code of a currency without a symbol, and a home-currency amount, as they are', () => {
          expect(pnl(francGain, 'phone')).toEqual(['+1,234.50 CHF', '(+2.0%)']);
          expect(pnl(homeGain, 'phone')).toEqual(['+$12,345', '(+4.2%)']);
          expect(pnl(homeGain, null)).toEqual(['+$12,345', '(+4.2%)']);
        });

        it('leaves the wide-screen row as it is: the number and the code', () => {
          expect(pnl(usLoss, null)).toEqual(['−3,318.00 USD', '(−6.3%)']);
          expect(pnl(penceGain, null)).toEqual(['+6,000.00 GBp', '(+1.9%)']);
          expect(pnl(francGain, null)).toEqual(['+1,234.50 CHF', '(+2.0%)']);
        });

        it('keeps the trend colour of the amount', () => {
          for (const mode of ['phone', null] as const) {
            expect(rowOf(usLoss, mode).querySelector('.stock-pnl')!.classList.contains('down')).toBe(true);
            expect(rowOf(penceGain, mode).querySelector('.stock-pnl')!.classList.contains('up')).toBe(true);
          }
        });

        it('keeps the row\'s name: the short amount is hidden from it and the full amount stays in hidden text', () => {
          for (const [holding, full] of [
            [usLoss, '−3,318.00 USD'], [penceGain, '+6,000.00 GBp'], [francGain, '+1,234.50 CHF'], [homeGain, '+$12,345'],
          ] as const) {
            const phone = rowOf(holding, 'phone');
            const wide = rowOf(holding, null);
            expect(name(wide)).toContain(full);
            expect(name(phone)).toBe(name(wide));
            // The text itself, not only its whitespace-flattened form: nothing is added around the amount.
            const text = (row: HTMLElement) => {
              const copy = row.querySelector('.stock-pnl')!.cloneNode(true) as HTMLElement;
              copy.querySelectorAll('[aria-hidden="true"]').forEach(e => e.remove());
              return copy.textContent;
            };
            expect(text(phone)).toBe(text(wide));
          }
          expect(name(rowOf(usLoss, 'phone'))).not.toContain('US$');
          expect(name(rowOf(penceGain, 'phone'))).not.toContain('6,000.00p');
          const cell = rowOf(usLoss, 'phone').querySelector('.stock-pnl')!;
          expect(Array.from(cell.children).map(c => [c.getAttribute('aria-hidden'), c.className, c.textContent])).toEqual([
            ['true', 'pnl-amt', '−US$3,318.00'],
            [null, 'visually-hidden', '−3,318.00 USD'],
            [null, 'pnl-pct', '(−6.3%)'],
          ]);
        });

        it('adds no hidden copy where the amount already reads in full', () => {
          for (const row of [rowOf(usLoss, null), rowOf(penceGain, null), rowOf(francGain, 'phone'), rowOf(homeGain, 'phone'), rowOf(homeGain, null)]) {
            const cell = row.querySelector('.stock-pnl')!;
            expect(cell.querySelectorAll('.visually-hidden').length).toBe(0);
            expect(cell.querySelectorAll('[aria-hidden]').length).toBe(0);
            expect(cell.querySelectorAll('.pnl-amt').length).toBe(1);
          }
        });

        it('shows a missing amount as the dash on a phone, with no hidden copy', () => {
          const cell = rowOf(us, 'phone').querySelector('.stock-pnl')!;
          expect(flat(cell.querySelector('.pnl-amt')?.textContent)).toBe('—');
          expect(cell.querySelectorAll('.visually-hidden').length).toBe(0);
        });
      });

      it('does not touch the detail panel, which keeps the code on a phone', () => {
        TestBed.inject(LayoutModeService).set('phone');
        try {
          const root = open({ symbol: '9998', name: '測試股', ...us, market_value_native: 4948.2 });
          expect(detail(root, '市值').textContent?.trim()).toBe('4948.20 USD');
          const loss = open({ symbol: '9998', name: '測試股', ...us, estimated_pnl_with_dividends_native: -3318 });
          expect(detail(loss, '預估含息損益').textContent?.trim()).toBe('−3,318.00 USD');
        } finally {
          TestBed.inject(LayoutModeService).set(null);
        }
      });
    });

    describe('the day change a phone shows (#162)', () => {
      const parts = (overrides: Partial<StockHolding>) => {
        const day = open({ symbol: '9998', name: '測試股', ...overrides }).querySelector('.stock-day') as HTMLElement;
        const pct = day.querySelector('.day-pct') as HTMLElement;
        return {
          day,
          amount: day.querySelector('.day-amt')?.textContent?.trim(),
          pct,
          // What is left of the percent when the brackets are hidden, as the phone stylesheet does.
          pctAlone: Array.from(pct.childNodes).filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.textContent).join('').trim(),
          brackets: Array.from(pct.querySelectorAll('.day-paren')).map(e => e.textContent),
          signs: ['pct-up', 'pct-down', 'pct-flat'].filter(c => pct.classList.contains(c)),
        };
      };

      it('keeps the amount, the brackets and the percent in parts of their own', () => {
        const row = parts({ day_change_amount: -1250, day_change_percent: -2.5 });
        expect(row.amount).toBe('−1,250.00');
        expect(row.pctAlone).toBe('−2.5%');
        expect(row.brackets).toEqual(['(', ')']);
        expect(Array.from(row.day.children).map(c => c.className.split(' ')[0])).toEqual(['day-amt', 'day-pct']);
      });

      it('marks the percent with the sign of what it prints', () => {
        expect(parts({ day_change_amount: 5, day_change_percent: 0.77 }).signs).toEqual(['pct-up']);
        expect(parts({ day_change_amount: -5, day_change_percent: -0.77 }).signs).toEqual(['pct-down']);
        expect(parts({ day_change_amount: 0, day_change_percent: 0 }).signs).toEqual(['pct-flat']);
      });

      it('does not borrow the amount\'s sign: a percent that prints 0.0% is flat, one that prints is coloured', () => {
        const tinyPercent = parts({ day_change_amount: 0.03, day_change_percent: 0.02 });
        expect(tinyPercent.amount).toBe('+0.03');
        expect(tinyPercent.pctAlone).toBe('0.0%');
        expect(tinyPercent.day.classList.contains('up')).toBe(true);
        expect(tinyPercent.signs).toEqual(['pct-flat']);

        const tinyAmount = parts({ day_change_amount: -0.004, day_change_percent: -0.4 });
        expect(tinyAmount.amount).toBe('0.00');
        expect(tinyAmount.pctAlone).toBe('−0.4%');
        neutral(tinyAmount.day);
        expect(tinyAmount.signs).toEqual(['pct-down']);
      });

      it('shows the placeholder, flat, when there is no percent to show', () => {
        const missing: unknown[] = [null, undefined, '', Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY];
        for (const value of missing) {
          const row = parts({ day_change_amount: 5, day_change_percent: value as number });
          expect(row.pctAlone).toBe('—');
          expect(row.signs).toEqual(['pct-flat']);
          expect(row.day.textContent).not.toMatch(/NaN|Infinity|undefined|null/);
        }
      });
    });
  });

  describe('KPI row', () => {
    const kpi = (root: HTMLElement) => Array.from(root.querySelectorAll<HTMLElement>('.kpi-card'));
    const label = (card: HTMLElement) => card.querySelector('.label')?.textContent?.trim();

    it('renders the four KPI labels in order with spec footnotes', () => {
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      const f = fixture.componentInstance;
      expect(kpi(root).map(label)).toEqual(['股票市值', '預估含息損益', '年化報酬率 XIRR', '已記錄股利']);
      expect(footnote(root, 0)).toBe('總成本 $900');
      expect(footnote(root, 1)).toBe('股票 · 價差 +$100 · 股利 $20 · 待收 —');
      expect(footnote(root, 2)).toBe('1Y · 股票 · 全市場');
      expect(footnote(root, 3)).toBe('含舊資料 · 不代表已核實收款');
    });

    it('marks the estimated card as an estimate and shows a pct badge', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        estimated_pnl_with_dividends: 125, estimated_pnl_percent: 12.5, total_pending_dividends_net: 5,
      })));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      const f = fixture.componentInstance;
      const card = kpi(root)[1];
      const hint = card.querySelector<HTMLElement>('.label .pi-info-circle')!;
      expect(hint.getAttribute('aria-label')).toBe('估算・非可用現金');
      expect(hint.getAttribute('tabindex')).toBe('0');
      expect(card.querySelector('[title]')).toBeNull();
      expect(card.querySelector('.value')?.classList.contains('up')).toBe(true);
      expect(card.querySelector('app-pct-badge')).not.toBeNull();
      expect(footnote(root, 1)).toBe('股票 · 價差 +$100 · 股利 $20 · 待收 $5');
      expect(kpi(root)[3].querySelector('.value')?.classList.contains('dividend')).toBe(true);
    });

    it('groups the four cards in their own auto-fit row', () => {
      const fixture = createFixture();
      const row = (fixture.nativeElement as HTMLElement).querySelector('.kpi-row')!;

      expect(Array.from(row.children).map(c => c.classList.contains('kpi-card'))).toEqual([true, true, true, true]);
    });

    it('puts the estimate badge on the value line', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ estimated_pnl_with_dividends: 125, estimated_pnl_percent: 12.5 })));
      const fixture = createFixture();
      const valueRow = kpi(fixture.nativeElement)[1].querySelector('.value-row')!;

      expect(valueRow.querySelector('.value.estimated-total')).not.toBeNull();
      expect(valueRow.querySelector('app-pct-badge')).not.toBeNull();
    });

    it('keeps XIRR portfolio-wide and updates its range footnote', () => {
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      expect(footnote(root, 2)).toBe('1Y · 股票 · 全市場');
      fixture.componentInstance.selectRange('3M');
      fixture.detectChanges();
      expect(footnote(root, 2)).toBe('3M · 股票 · 全市場');
    });

    it('suffixes market on scoped cards but not XIRR, which is marked 全市場', () => {
      const us = { ...buildHolding(), market: 'US' as const, native_currency: 'USD' };
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ holdings: [us], market_totals: {
        US: {currency: 'USD', cost: 500, market_value: 520, unrealized_pnl: 20, recorded_dividends: 5,
          pending_dividends_net: 2, estimated_pnl_with_dividends: 27, estimated_pnl_percent: 5},
      }})));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      const f = fixture.componentInstance;
      f.selectMarketFilter('US');
      fixture.detectChanges();
      expect(kpi(root).map(label)).toEqual(['股票市值 · 美股', '預估含息損益 · 美股', '年化報酬率 XIRR', '已記錄股利 · 美股']);
      expect(footnote(root, 0)).toBe('總成本 500.00 USD');
      expect(footnote(root, 1)).toBe('股票 · 價差 +20.00 USD · 股利 5.00 USD · 待收 2.00 USD');
      expect(footnote(root, 2)).toBe('1Y · 股票 · 全市場');
      f.selectRange('3M');
      fixture.detectChanges();
      expect(footnote(root, 2)).toBe('3M · 股票 · 全市場');
      expect(root.querySelector('.chart-head .card-title')?.textContent?.trim()).toBe('淨值走勢 · 全市場');
    });
  });

  describe('net-worth chart', () => {
    function point(date: string, market: string, cash: string, total: string) {
      return { date, total_market_value: market, total_cash_twd: cash, total_assets_twd: total, total_cost: '0',
        total_unrealized_pnl: '0', total_dividends: '0', total_realized_pnl: '0', portfolio_xirr: null };
    }

    function chartCard(root: HTMLElement): HTMLElement {
      return root.querySelector('.chart-head')!.closest('app-bento') as HTMLElement;
    }

    function legend(root: HTMLElement): string[][] {
      return Array.from(chartCard(root).querySelectorAll<HTMLElement>('.chart-legend-item')).map(item => [
        item.querySelector('.chart-legend-label')?.textContent?.trim() ?? '',
        item.querySelector('.chart-legend-value')?.textContent?.trim() ?? '',
      ]);
    }

    beforeEach(() => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        point('2026-09-01', '800', '200', '1000'),
        point('2026-10-22', '1000', '250', '1250'),
      ]));
    });

    afterEach(() => {
      TestBed.inject(LayoutModeService).set(null);
      document.documentElement.style.removeProperty('--app-accent');
      document.documentElement.style.removeProperty('--app-accent-soft');
    });

    it('colours 帳戶總值 with the accent line and soft band down to 持股淨值', () => {
      document.documentElement.style.setProperty('--app-accent', ' #112233');
      document.documentElement.style.setProperty('--app-accent-soft', ' #445566');
      const fixture = createFixture();
      const [total, holdings] = (fixture.componentInstance.chartData as any).datasets;

      expect(total).toMatchObject({ label: '帳戶總值', borderColor: '#112233', backgroundColor: '#445566', fill: '+1', data: [1000, 1250] });
      expect(holdings).toMatchObject({ label: '持股淨值', data: [800, 1000] });
    });

    it("carries Friday's holdings onto a cash-only Saturday", () => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        point('2026-10-23', '100', '40', '140'),
        point('2026-10-24', '0', '54', '54'),
        point('2026-10-26', '120', '60', '180'),
      ]));
      const fixture = createFixture();
      const datasets = (fixture.componentInstance.chartData as any).datasets;
      const callbacks = (fixture.componentInstance.chartOptions as any).plugins.tooltip.callbacks;

      expect(datasets[1].data).toEqual([100, 100, 120]);
      expect(datasets[0].data).toEqual([140, 154, 180]);
      expect(callbacks.afterBody([{ dataIndex: 1, datasetIndex: 0, dataset: datasets[0], parsed: { y: 154 } }])).toBe('現金 $54');
    });

    it('keeps a present zero total (market 100, cash 0, futures -100)', () => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        { ...point('2026-10-21', '100', '0', '0'), futures_equity_twd: '-100.0000' },
        point('2026-10-22', '1000', '250', '1250'),
      ]));
      const datasets = (createFixture().componentInstance.chartData as any).datasets;
      expect(datasets[0].data).toEqual([0, 1250]);
    });

    it('falls back to market + cash + futures when the total is absent', () => {
      const noTotal = { ...point('2026-10-21', '100', '20', ''), futures_equity_twd: '30' } as any;
      delete noTotal.total_assets_twd;
      portfolioService.getNetworthHistory.mockReturnValue(of([noTotal, point('2026-10-22', '1000', '250', '1250')]));
      const datasets = (createFixture().componentInstance.chartData as any).datasets;
      expect(datasets[0].data).toEqual([150, 1250]);
    });

    it('keeps futures in the carried total of a cash-only day and out of the cash figure', () => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        point('2026-10-23', '100', '40', '140'),
        { ...point('2026-10-24', '0', '54', '104'), futures_equity_twd: '50' },
        point('2026-10-26', '120', '60', '180'),
      ]));
      const fixture = createFixture();
      const datasets = (fixture.componentInstance.chartData as any).datasets;
      const callbacks = (fixture.componentInstance.chartOptions as any).plugins.tooltip.callbacks;
      expect(datasets[0].data).toEqual([140, 204, 180]);
      expect(callbacks.afterBody([{ dataIndex: 1, datasetIndex: 0, dataset: datasets[0], parsed: { y: 204 } }])).toEqual(['現金 $54', '期貨權益 $50']);
    });

    it('names futures in the keyboard summary text only when not zero', () => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        point('2026-10-23', '100', '40', '140'),
        { ...point('2026-10-24', '100', '40', '190'), futures_equity_twd: '50' },
      ]));
      const c = createFixture().componentInstance as any;
      const points = c.chartPoints();
      expect(c.pointSummary(points[1])).toContain('現金 $40 · 期貨權益 $50');
      expect(c.pointSummary(points[0])).not.toContain('期貨權益');
    });

    it('draws a zero-futures history exactly as before', () => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        { ...point('2026-10-23', '100', '40', '140'), futures_equity_twd: '0.0000' },
        point('2026-10-24', '0', '54', '54'),
        point('2026-10-26', '120', '60', '180'),
      ]));
      const datasets = (createFixture().componentInstance.chartData as any).datasets;
      expect(datasets[0].data).toEqual([140, 154, 180]);
      expect(datasets[1].data).toEqual([100, 100, 120]);
    });

    it('names futures in the legend gap when futures equity is not zero', () => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        point('2026-09-01', '800', '200', '1000'),
        { ...point('2026-10-22', '1000', '250', '1500'), futures_equity_twd: '250' },
      ]));
      const fixture = createFixture();
      expect(legend(fixture.nativeElement)[2]).toEqual(['兩線差距 = 現金 + 期貨權益', '$500']);
    });

    it('keeps the cash-only gap label for zero futures', () => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        { ...point('2026-10-22', '1000', '250', '1250'), futures_equity_twd: '0.0000' },
      ]));
      expect(legend(createFixture().nativeElement)[2]).toEqual(['兩線差距 = 交割戶現金', '$250']);
    });

    it('shows the three legend entries with the latest values and swatches', () => {
      const fixture = createFixture();
      const card = chartCard(fixture.nativeElement);

      expect(legend(fixture.nativeElement)).toEqual([
        ['帳戶總值', '$1,250'],
        ['持股淨值', '$1,000'],
        ['兩線差距 = 交割戶現金', '$250'],
      ]);
      const items = card.querySelectorAll('.chart-legend-item');
      expect(items[0].querySelector('.chart-swatch.total')).not.toBeNull();
      expect(items[1].querySelector('.chart-swatch.holdings')).not.toBeNull();
      expect(items[2].querySelector('.chart-swatch.band')).not.toBeNull();
      expect(card.querySelector('.chart-legend')?.classList).not.toContain('two-col');
      expect(card.querySelector('.chart-caption')).toBeNull();
    });

    it('formats the tooltip date, series values and cash for the hovered point', () => {
      const fixture = createFixture();
      const datasets = (fixture.componentInstance.chartData as any).datasets;
      const callbacks = (fixture.componentInstance.chartOptions as any).plugins.tooltip.callbacks;
      const items = [
        { dataIndex: 1, datasetIndex: 0, dataset: datasets[0], parsed: { y: 1250 } },
        { dataIndex: 1, datasetIndex: 1, dataset: datasets[1], parsed: { y: 1000 } },
      ];

      expect(callbacks.title(items)).toBe('2026/10/22');
      expect(callbacks.label(items[0])).toBe('帳戶總值 $1,250');
      expect(callbacks.label(items[1])).toBe('持股淨值 $1,000');
      expect(callbacks.afterBody(items)).toBe('現金 $250');
      expect(callbacks.afterBody([{ ...items[0], dataIndex: 0 }])).toBe('現金 $200');
      expect((fixture.componentInstance.chartOptions as any).interaction.mode).toBe('index');
    });

    it('passes the hover guide plugin to p-chart', async () => {
      const fixture = createFixture();
      const [deferBlock] = await fixture.getDeferBlocks();
      await deferBlock.render(DeferBlockState.Complete);
      fixture.detectChanges();
      const chart = fixture.debugElement.query(By.directive(ChartStubComponent)).componentInstance as ChartStubComponent;

      expect(chart.plugins).toContain(hoverGuidePlugin);
    });

    it('shows zero cash and equal series when the latest cash is zero', () => {
      portfolioService.getNetworthHistory.mockReturnValue(of([
        point('2026-09-01', '800', '200', '1000'),
        point('2026-10-22', '1000', '0', '1000'),
      ]));
      const fixture = createFixture();
      const [total, holdings] = (fixture.componentInstance.chartData as any).datasets;

      expect(legend(fixture.nativeElement)[2]).toEqual(['兩線差距 = 交割戶現金', '$0']);
      expect(total.data[1]).toBe(holdings.data[1]);
    });

    it('falls back to market + cash when the latest total is absent', () => {
      const noTotal = point('2026-10-22', '1000', '250', '0') as any;
      delete noTotal.total_assets_twd;
      portfolioService.getNetworthHistory.mockReturnValue(of([noTotal]));
      const fixture = createFixture();

      expect(legend(fixture.nativeElement)).toEqual([
        ['帳戶總值', '$1,250'],
        ['持股淨值', '$1,000'],
        ['兩線差距 = 交割戶現金', '$250'],
      ]);
      expect((fixture.componentInstance.chartOptions as any).plugins.tooltip.callbacks.afterBody([{ dataIndex: 0 }])).toBe('現金 $250');
    });

    describe('區間損益 badge', () => {
      function flowPoint(date: string, total: string, flow?: string, known?: boolean) {
        const p: any = { ...point(date, total, '0', total) };
        if (flow !== undefined) p.net_flow_twd = flow;
        if (known !== undefined) p.net_flow_known = known;
        return p;
      }
      const badge = (fixture: any) => (fixture.nativeElement as HTMLElement).querySelector('[data-testid="chart-period-pnl"]');

      it('reads 區間損益（扣掉出入金） with the amount chip beside the title, no percent', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of([
          flowPoint('2026-09-01', '1000000', '0', true),
          flowPoint('2026-10-22', '1200000', '80000', true),
        ]));
        const fixture = createFixture();
        const head = (fixture.nativeElement as HTMLElement).querySelector('.chart-head')!;
        const ret = badge(fixture)!;

        expect(head.querySelector('.chart-head-left .card-title')?.textContent?.trim()).toBe('淨值走勢');
        expect(ret.querySelector('.chart-return-label')?.textContent?.trim()).toBe('區間損益（扣掉出入金）');
        expect(ret.querySelector('app-amount-badge')?.textContent?.trim()).toBe('+$120,000');
        expect(head.textContent).not.toContain('%');
        expect(head.textContent).not.toContain('帳戶總值');
        expect(head.querySelector('.chart-head-left app-pct-badge')).toBeNull();
      });

      it('falls back to 期貨資料接不上 and 「—」 when an end is unknown', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of([
          flowPoint('2026-09-01', '1000000', '0', true),
          flowPoint('2026-10-22', '1200000', '80000', false),
        ]));
        const fixture = createFixture();
        const ret = badge(fixture)!;

        expect(ret.querySelector('.chart-return-label')?.textContent?.trim()).toBe('區間損益（期貨資料接不上）');
        expect(ret.querySelector('app-amount-badge')?.textContent?.trim()).toBe('—');
      });

      const flaggedFirst = () => [
        { ...flowPoint('2026-09-01', '400000', '0', true), valuation_incomplete: true, unpriced: [{ symbol: '033747', market: 'TW', reason: 'no_close_yet' }] },
        { ...flowPoint('2026-10-22', '1200000', '80000', true), valuation_incomplete: false, unpriced: [] },
      ];
      const completeEnds = () => [
        { ...flowPoint('2026-09-01', '1000000', '0', true), valuation_incomplete: false, unpriced: [] },
        { ...flowPoint('2026-10-22', '1200000', '80000', true), valuation_incomplete: false, unpriced: [] },
      ];
      const pnlNote = '區間起點或終點當天有持股查不到收盤價或匯率，區間損益不顯示。';
      const pnlToggle = (root: HTMLElement) => root.querySelector('[data-testid="period-pnl-incomplete-toggle"]') as HTMLButtonElement | null;
      const pnlDetail = (root: HTMLElement) => root.querySelector('[data-testid="period-pnl-incomplete-detail"]') as HTMLElement | null;

      it('reads 區間損益（資料不完整） as a button with 「—」 when the first point left a holding out', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of(flaggedFirst()));
        const fixture = createFixture();
        const root = fixture.nativeElement as HTMLElement;
        const ret = badge(fixture)!;

        const button = pnlToggle(root)!;
        expect(ret.contains(button)).toBe(true);
        expect(button.tagName).toBe('BUTTON');
        expect(button.type).toBe('button');
        expect(button.textContent?.trim()).toBe('區間損益（資料不完整）');
        expect(button.getAttribute('aria-expanded')).toBe('false');
        expect(pnlDetail(root)).toBeNull();
        expect(ret.querySelector('app-amount-badge')?.textContent?.trim()).toBe('—');
        // No tooltip: nothing can cover the card title or the range buttons.
        expect(fixture.debugElement.query(By.css('[data-testid="period-pnl-incomplete-toggle"]')).injector.get(Tooltip, null)).toBeNull();
      });

      it('opens the reason under the header row of the chart card on a click and closes it on the next', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of(flaggedFirst()));
        const fixture = createFixture();
        const root = fixture.nativeElement as HTMLElement;

        pnlToggle(root)!.click();
        fixture.detectChanges();

        const opened = pnlDetail(root)!;
        expect(opened.textContent?.trim()).toBe(pnlNote);
        expect(opened.id).toBe('period-pnl-incomplete-detail');
        expect(pnlToggle(root)!.getAttribute('aria-expanded')).toBe('true');
        expect(pnlToggle(root)!.getAttribute('aria-controls')).toBe('period-pnl-incomplete-detail');
        // Inside the card's header block, after the row that holds the title and the range buttons.
        const head = root.querySelector('.chart-head')!;
        expect(head.contains(opened)).toBe(true);
        expect(head.lastElementChild).toBe(opened);
        expect(chartCard(root).contains(opened)).toBe(true);

        pnlToggle(root)!.click();
        fixture.detectChanges();

        expect(pnlDetail(root)).toBeNull();
        expect(pnlToggle(root)!.getAttribute('aria-expanded')).toBe('false');
      });

      it('closes the reason when the range changes, also when the new range is flagged too', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of(flaggedFirst()));
        const fixture = createFixture();
        const root = fixture.nativeElement as HTMLElement;
        pnlToggle(root)!.click();
        fixture.detectChanges();
        expect(pnlDetail(root)).not.toBeNull();

        fixture.componentInstance.selectRange('3M');
        fixture.detectChanges();

        expect(pnlToggle(root)!.getAttribute('aria-expanded')).toBe('false');
        expect(pnlDetail(root)).toBeNull();
      });

      it('closes the reason when the note goes away, and it is closed when the note comes back', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of(flaggedFirst()));
        const fixture = createFixture();
        const root = fixture.nativeElement as HTMLElement;
        const component = fixture.componentInstance;
        pnlToggle(root)!.click();
        fixture.detectChanges();

        (component as any).rawPoints.set(completeEnds());
        fixture.detectChanges();

        expect(pnlToggle(root)).toBeNull();
        expect(pnlDetail(root)).toBeNull();

        (component as any).rawPoints.set(flaggedFirst());
        fixture.detectChanges();

        expect(pnlToggle(root)!.getAttribute('aria-expanded')).toBe('false');
        expect(pnlDetail(root)).toBeNull();
      });

      it('keeps an open reason open when the same range is loaded again with the note still there', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of(flaggedFirst()));
        const fixture = createFixture();
        const root = fixture.nativeElement as HTMLElement;
        pnlToggle(root)!.click();
        fixture.detectChanges();

        (fixture.componentInstance as any).rawPoints.set(flaggedFirst());
        fixture.detectChanges();

        expect(pnlToggle(root)!.getAttribute('aria-expanded')).toBe('true');
        expect(pnlDetail(root)!.textContent?.trim()).toBe(pnlNote);
      });

      it('reads 區間損益（資料不完整） when the last point left a holding out', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of([
          { ...flowPoint('2026-09-01', '1000000', '0', true), valuation_incomplete: false, unpriced: [] },
          { ...flowPoint('2026-10-22', '500000', '80000', true), valuation_incomplete: true, unpriced: [{ symbol: 'UUUU', market: 'US', reason: 'no_fx_rate' }] },
        ]));
        const fixture = createFixture();
        const ret = badge(fixture)!;

        expect(pnlToggle(fixture.nativeElement)!.textContent?.trim()).toBe('區間損益（資料不完整）');
        expect(ret.querySelector('app-amount-badge')?.textContent?.trim()).toBe('—');
      });

      it('shows the amount, with no button, for complete points and for an API without the field', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of([
          { ...flowPoint('2026-09-01', '1000000', '0', true), valuation_incomplete: false, unpriced: [] },
          flowPoint('2026-10-22', '1200000', '80000', true),
        ]));
        const fixture = createFixture();
        const ret = badge(fixture)!;
        const label = ret.querySelector('.chart-return-label') as HTMLElement;

        expect(label.tagName).toBe('SPAN');
        expect(label.textContent?.trim()).toBe('區間損益（扣掉出入金）');
        expect(pnlToggle(fixture.nativeElement)).toBeNull();
        expect(pnlDetail(fixture.nativeElement)).toBeNull();
        expect(ret.querySelector('app-amount-badge')?.textContent?.trim()).toBe('+$120,000');
      });

      describe('the opening day of the window, as the summary lists it', () => {
        // The chart of 3M / YTD / 1Y asks for one row a week, so its first point can be days after the row the
        // window XIRR opens on. Both figures are withheld on the same condition: the listed opening day.
        const listed = (keys: string[]) =>
          Object.fromEntries(
            keys.map(key => [key, { opening_date: '2026-07-22', unpriced: [{ symbol: '033747', market: 'TW', reason: 'no_close_yet' as const }] }]),
          );

        function withSummary(summary: Partial<PortfolioSummary>) {
          portfolioService.getSummary.mockReturnValue(of(buildSummary(summary)));
          portfolioService.getNetworthHistory.mockReturnValue(of(completeEnds()));
          const fixture = createFixture();
          return { fixture, root: fixture.nativeElement as HTMLElement };
        }

        it('withholds 區間損益 of a range whose window is listed, though no history point is flagged', () => {
          const { fixture, root } = withSummary({ portfolio_xirr_3m: null, portfolio_xirr_incomplete: listed(['3m']) });
          fixture.componentInstance.selectRange('3M');
          fixture.detectChanges();

          expect(pnlToggle(root)!.textContent?.trim()).toBe('區間損益（資料不完整）');
          expect(badge(fixture)!.querySelector('app-amount-badge')?.textContent?.trim()).toBe('—');

          pnlToggle(root)!.click();
          fixture.detectChanges();

          expect(pnlDetail(root)!.textContent?.trim()).toBe('期初日（2026-07-22）有持股查不到收盤價或匯率，區間損益不顯示：033747。');
        });

        it('shows the amount of a range whose window is not listed', () => {
          const { fixture, root } = withSummary({ portfolio_xirr_3m: null, portfolio_xirr_incomplete: listed(['3m']) });

          expect(fixture.componentInstance.range()).toBe('1Y');
          expect(pnlToggle(root)).toBeNull();
          expect(badge(fixture)!.querySelector('app-amount-badge')?.textContent?.trim()).toBe('+$120,000');
        });

        it('leaves 5Y to its own first and last points: it has no window', () => {
          const { fixture, root } = withSummary({ portfolio_xirr_incomplete: listed(['1m', '3m', 'ytd', '1y']) });
          fixture.componentInstance.selectRange('5Y');
          fixture.detectChanges();

          expect(pnlToggle(root)).toBeNull();
          expect(badge(fixture)!.querySelector('app-amount-badge')?.textContent?.trim()).toBe('+$120,000');
        });

        it('says the opening day when a flagged end and the listed window both apply', () => {
          const { fixture, root } = withSummary({ portfolio_xirr_3m: null, portfolio_xirr_incomplete: listed(['3m']) });
          portfolioService.getNetworthHistory.mockReturnValue(of(flaggedFirst()));
          fixture.componentInstance.selectRange('3M');
          fixture.detectChanges();
          pnlToggle(root)!.click();
          fixture.detectChanges();

          expect(pnlDetail(root)!.textContent?.trim()).toBe('期初日（2026-07-22）有持股查不到收盤價或匯率，區間損益不顯示：033747。');
        });

        it('changes nothing for a summary without the field (older API)', () => {
          const { fixture, root } = withSummary({ portfolio_xirr_3m: null });
          fixture.componentInstance.selectRange('3M');
          fixture.detectChanges();

          expect(pnlToggle(root)).toBeNull();
          expect(badge(fixture)!.querySelector('app-amount-badge')?.textContent?.trim()).toBe('+$120,000');
        });
      });

      it('shows no badge for one point or for points without the flow fields', () => {
        portfolioService.getNetworthHistory.mockReturnValue(of([flowPoint('2026-10-22', '1200000', '0', true)]));
        expect(badge(createFixture())).toBeNull();
      });

      it('shows no badge for old points without the flow fields', () => {
        const fixture = createFixture();
        expect(badge(fixture)).toBeNull();
      });

      describe('持股淨值 colour', () => {
        const COLOURS: Record<string, string> = {
          '--app-trend-positive': '#0a0a01',
          '--app-trend-positive-soft': '#0a0a02',
          '--app-trend-negative': '#0b0b01',
          '--app-trend-negative-soft': '#0b0b02',
        };
        beforeEach(() => Object.entries(COLOURS).forEach(([k, v]) => document.documentElement.style.setProperty(k, v)));
        afterEach(() => Object.keys(COLOURS).forEach(k => document.documentElement.style.removeProperty(k)));

        const holdings = (fixture: any) => (fixture.componentInstance.chartData as any).datasets[1];
        const swatchDown = (fixture: any) => (fixture.nativeElement as HTMLElement).querySelector('.chart-swatch.holdings')!.classList.contains('down');
        const expectColour = (fixture: any, up: boolean) => {
          expect(swatchDown(fixture)).toBe(!up);
          expect(holdings(fixture).borderColor).toBe(up ? '#0a0a01' : '#0b0b01');
          expect(holdings(fixture).backgroundColor).toBe(up ? '#0a0a02' : '#0b0b02');
        };
        const load = (...pts: any[]) => {
          portfolioService.getNetworthHistory.mockReturnValue(of(pts));
          return createFixture();
        };

        it('goes down when the total rose but 區間損益 is negative (flows larger than the rise)', () => {
          const fixture = load(flowPoint('2026-09-01', '1000000', '0', true), flowPoint('2026-10-22', '1200000', '300000', true));
          expect(fixture.componentInstance.periodReturn()).toBeGreaterThan(0);
          expect(badge(fixture)!.querySelector('app-amount-badge')?.textContent?.trim()).toBe('−$100,000');
          expectColour(fixture, false);
          expect(badge(fixture)!.querySelector('.pct-badge')!.classList.contains('down')).toBe(true);
        });

        it('stays up when the total fell but 區間損益 is positive (net withdrawals)', () => {
          const fixture = load(flowPoint('2026-09-01', '1000000', '0', true), flowPoint('2026-10-22', '900000', '-200000', true));
          expect(fixture.componentInstance.periodReturn()).toBeLessThan(0);
          expect(badge(fixture)!.querySelector('app-amount-badge')?.textContent?.trim()).toBe('+$100,000');
          expectColour(fixture, true);
        });

        it('uses the period return when the badge shows 「—」', () => {
          expectColour(load(flowPoint('2026-09-01', '1000000', '0', true), flowPoint('2026-10-22', '900000', '0', false)), false);
          expectColour(load(flowPoint('2026-09-01', '1000000', '0', true), flowPoint('2026-10-22', '1200000', '0', false)), true);
        });

        it('uses the period return when there is no badge', () => {
          expectColour(load(point('2026-09-01', '1000000', '0', '1000000'), point('2026-10-22', '900000', '0', '900000')), false);
        });

        const chip = (fixture: any) => badge(fixture)!.querySelector('app-amount-badge')?.textContent?.trim();
        const isNeutral = (fixture: any) => badge(fixture)!.querySelector('.pct-badge')!.classList.contains('neutral');

        it('uses the period return when 區間損益 displays $0 (+0.4 amount, falling total)', () => {
          // end 900,000 with flow -100,000.4: amount = -100,000 + 100,000.4 = +0.4
          const fixture = load(flowPoint('2026-09-01', '1000000', '0', true), flowPoint('2026-10-22', '900000', '-100000.4', true));
          expect(fixture.componentInstance.periodReturn()).toBeLessThan(0);
          expect(chip(fixture)).toMatch(/\$0$/);
          expect(isNeutral(fixture)).toBe(true);
          expectColour(fixture, false);
        });

        it('uses the period return when 區間損益 displays $0 (-0.4 amount, rising total)', () => {
          // end 1,100,000 with flow 100,000.4: amount = +100,000 - 100,000.4 = -0.4
          const fixture = load(flowPoint('2026-09-01', '1000000', '0', true), flowPoint('2026-10-22', '1100000', '100000.4', true));
          expect(fixture.componentInstance.periodReturn()).toBeGreaterThan(0);
          expect(chip(fixture)).toMatch(/\$0$/);
          expect(isNeutral(fixture)).toBe(true);
          expectColour(fixture, true);
        });

        it('follows the displayed sign at the rounding boundary (+0.5 shows +$1, falling total)', () => {
          const fixture = load(flowPoint('2026-09-01', '1000000', '0', true), flowPoint('2026-10-22', '900000', '-100000.5', true));
          expect(fixture.componentInstance.periodReturn()).toBeLessThan(0);
          expect(chip(fixture)).toBe('+$1');
          expectColour(fixture, true);
        });

        it('changes with the range when switching to a cached range of the other sign', () => {
          const history = (end: string, flow: string) => of([flowPoint('2026-09-01', '1000000', '0', true), flowPoint('2026-10-22', end, flow, true)]);
          const fromOf = (range: string): string => (PortfolioDashboardComponent.prototype as any).rangeQuery.call(PortfolioDashboardComponent.prototype, range).from;
          portfolioService.getNetworthHistory.mockImplementation((from: string) =>
            from === fromOf('3M') ? history('1200000', '300000') : history('1200000', '0'));
          const fixture = createFixture();
          expectColour(fixture, true);

          const buttons = Array.from(fixture.nativeElement.querySelectorAll('.range-tabs button')) as HTMLButtonElement[];
          buttons.find(button => button.textContent?.trim() === '3M')!.click();
          fixture.detectChanges();
          expectColour(fixture, false);

          buttons.find(button => button.textContent?.trim() === '1Y')!.click();
          fixture.detectChanges();
          expectColour(fixture, true);
        });
      });

      it('reads 區間損益 from the last stock row when the last point is cash-only', () => {
        const stockPoint = (date: string, market: string, flow: string) => flowPoint(date, market, flow, true);
        portfolioService.getNetworthHistory.mockReturnValue(of([
          stockPoint('2026-10-01', '1000000', '0'),
          stockPoint('2026-10-08', '1200000', '80000'),
          // a buy that morning: the cash fell by 300,000 and no stock data is written yet
          { ...flowPoint('2026-10-15', '100000', '80000', true), total_market_value: '0', total_cash_twd: '100000' },
        ]));
        const fixture = createFixture();
        expect(badge(fixture)!.querySelector('app-amount-badge')?.textContent?.trim()).toBe('+$120,000');
      });

      it('follows the range through a switch, the cache and a failed load', () => {
        const history = (amount: number) => of([
          flowPoint('2026-09-01', '1000000', '0', true),
          flowPoint('2026-10-22', String(1000000 + amount), '0', true),
        ]);
        // fixture creation also prefetches the other ranges; answer each by its own `from`
        const fromOf = (range: string): string => (PortfolioDashboardComponent.prototype as any).rangeQuery.call(PortfolioDashboardComponent.prototype, range).from;
        portfolioService.getNetworthHistory.mockImplementation((from: string) => {
          if (from === fromOf('3M')) return history(50000);
          if (from === fromOf('1M')) return throwError(() => new Error('boom'));
          return history(120000);
        });
        const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
        const fixture = createFixture();
        const amount = () => badge(fixture)?.querySelector('app-amount-badge')?.textContent?.trim();
        const click = (label: string) => {
          const buttons = Array.from(fixture.nativeElement.querySelectorAll('.range-tabs button')) as HTMLButtonElement[];
          buttons.find(button => button.textContent?.trim() === label)!.click();
          fixture.detectChanges();
        };
        expect(amount()).toBe('+$120,000');

        click('3M');
        expect(amount()).toBe('+$50,000');

        const requests = portfolioService.getNetworthHistory.mock.calls.length;
        click('1Y');
        expect(amount()).toBe('+$120,000');
        expect(portfolioService.getNetworthHistory.mock.calls.length).toBe(requests);

        click('1M');
        expect(badge(fixture)).toBeNull();
        errorSpy.mockRestore();
      });

      it('the stylesheet keeps the label and chip together as one wrapping item', () => {
        const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/dashboard/dashboard.scss'), 'utf8');
        const block = css.slice(css.indexOf('.chart-return {'));
        expect(block.slice(0, block.indexOf('}'))).toContain('white-space: nowrap');
      });
    });

    it('titles the chart 全市場 while a market filter is active', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        holdings: [buildHolding(), { ...buildHolding(), symbol: 'AAPL', market: 'US', native_currency: 'USD' }],
      })));
      const fixture = createFixture();
      fixture.componentInstance.selectMarketFilter('US');
      fixture.detectChanges();

      expect((fixture.nativeElement as HTMLElement).querySelector('.chart-head .card-title')?.textContent?.trim()).toBe('淨值走勢 · 全市場');
    });

    describe('keyboard focus', () => {
      async function renderChart() {
        const fixture = createFixture();
        const [deferBlock] = await fixture.getDeferBlocks();
        await deferBlock.render(DeferBlockState.Complete);
        fixture.detectChanges();
        const chart = (fixture.debugElement.query(By.directive(ChartStubComponent)).componentInstance as ChartStubComponent).chart;
        const wrapper = (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('.networth-chart')!;
        return { fixture, chart, wrapper };
      }

      const both = (index: number) => [{ datasetIndex: 0, index }, { datasetIndex: 1, index }];

      it('makes the chart wrapper a focusable, labelled image', async () => {
        const { wrapper } = await renderChart();

        expect(wrapper.getAttribute('tabindex')).toBe('0');
        expect(wrapper.getAttribute('role')).toBe('img');
        expect(wrapper.getAttribute('aria-label')).toBe('淨值走勢圖，使用左右鍵檢視各日數值');
      });

      it('shows the last point on focus, moves with the arrow keys and clears on blur', async () => {
        const { chart, wrapper } = await renderChart();

        wrapper.dispatchEvent(new FocusEvent('focus'));
        expect(chart.setActiveElements).toHaveBeenLastCalledWith(both(1));
        expect(chart.tooltip.setActiveElements).toHaveBeenLastCalledWith(both(1), { x: 30, y: 40 });
        expect(chart.update).toHaveBeenLastCalledWith('none');

        wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
        expect(chart.setActiveElements).toHaveBeenLastCalledWith(both(0));
        expect(chart.tooltip.setActiveElements).toHaveBeenLastCalledWith(both(0), { x: 10, y: 20 });

        wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
        expect(chart.setActiveElements).toHaveBeenLastCalledWith(both(0));

        wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
        wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
        expect(chart.setActiveElements).toHaveBeenLastCalledWith(both(1));

        chart.update.mockClear();
        wrapper.dispatchEvent(new FocusEvent('blur'));
        expect(chart.setActiveElements).toHaveBeenLastCalledWith([]);
        expect(chart.tooltip.setActiveElements).toHaveBeenLastCalledWith([], { x: 0, y: 0 });
        expect(chart.update).toHaveBeenCalledWith('none');
      });

      describe('with three points', () => {
        beforeEach(() => {
          portfolioService.getNetworthHistory.mockReturnValue(of([
            point('2026-08-01', '700', '100', '800'),
            point('2026-09-01', '800', '200', '1000'),
            point('2026-10-22', '1000', '250', '1250'),
          ]));
        });

        const live = (fixture: { nativeElement: HTMLElement }) =>
          fixture.nativeElement.querySelector('.chart-card [aria-live="polite"]');

        it('continues from the point the pointer last activated', async () => {
          const { chart, wrapper } = await renderChart();
          wrapper.dispatchEvent(new FocusEvent('focus'));
          expect(chart.setActiveElements).toHaveBeenLastCalledWith(both(2));

          chart.tooltip.getActiveElements.mockReturnValue([{ index: 0 }]);
          wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));

          expect(chart.setActiveElements).toHaveBeenLastCalledWith(both(1));
        });

        it('starts again from the last point after the chart is rebuilt', async () => {
          const { fixture, chart, wrapper } = await renderChart();
          wrapper.dispatchEvent(new FocusEvent('focus'));
          wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
          wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
          expect(chart.setActiveElements).toHaveBeenLastCalledWith(both(0));

          fixture.componentInstance.selectRange('1Y');
          wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));

          expect(chart.setActiveElements).toHaveBeenLastCalledWith(both(1));
        });

        it('announces the focused point in a polite live region outside the image', async () => {
          const { fixture, wrapper } = await renderChart();
          const region = live(fixture)!;
          expect(region).not.toBeNull();
          expect(wrapper.contains(region)).toBe(false);
          expect(wrapper.getAttribute('role')).toBe('img');

          wrapper.dispatchEvent(new FocusEvent('focus'));
          fixture.detectChanges();
          expect(region.textContent?.trim()).toBe('2026/10/22 · 帳戶總值 $1,250 · 持股淨值 $1,000 · 現金 $250');

          wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
          fixture.detectChanges();
          expect(region.textContent?.trim()).toBe('2026/09/01 · 帳戶總值 $1,000 · 持股淨值 $800 · 現金 $200');

          wrapper.dispatchEvent(new FocusEvent('blur'));
          fixture.detectChanges();
          expect(region.textContent?.trim()).toBe('');
        });
      });

      it('does nothing before the chart has rendered', () => {
        const fixture = createFixture();
        const wrapper = (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('.networth-chart')!;

        expect(() => {
          wrapper.dispatchEvent(new FocusEvent('focus'));
          wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
          wrapper.dispatchEvent(new FocusEvent('blur'));
        }).not.toThrow();
      });
    });

    it('uses a two-column legend and a cash caption on a phone', () => {
      TestBed.inject(LayoutModeService).set('phone');
      const fixture = createFixture();
      const card = chartCard(fixture.nativeElement);

      expect(card.querySelector('.chart-legend')?.classList).toContain('two-col');
      expect(legend(fixture.nativeElement)).toEqual([
        ['帳戶總值', '$1,250'],
        ['持股淨值', '$1,000'],
      ]);
      expect(card.querySelector('.chart-caption')?.textContent?.trim()).toBe('兩線之間是交割戶現金 $250');
    });
  });

  describe('持股配置 card', () => {
    function pendingDividend(id: number, overrides: Partial<Dividend> = {}): Dividend {
      return {
        id,
        symbol: '00878',
        amount: 9600,
        ex_dividend_date: '2026-10-17',
        payment_date: '2026-11-18',
        receipt_status: 'pending',
        cash_dividend_per_share: 0.48,
        quantity_at_record_date: 20000,
        ...overrides,
      };
    }

    function card(root: HTMLElement): HTMLElement | null {
      return root.querySelector<HTMLElement>('.allocation-card');
    }

    function text(el: Element | null | undefined): string {
      return el?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
    }

    function allocationRows(root: HTMLElement): string[] {
      return Array.from(card(root)!.querySelectorAll('.allocation-row')).map(
        row => `${text(row.querySelector('.allocation-name'))} ${text(row.querySelector('.allocation-pct'))}`,
      );
    }

    function pendingBlock(root: HTMLElement): HTMLElement | null {
      return card(root)?.querySelector<HTMLElement>('.pending-block') ?? null;
    }

    beforeEach(() => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        holdings: [
          { ...buildHolding(), symbol: '0050', name: '元大台灣50', market_value: 3500 },
          buildHolding(),
        ],
      })));
    });

    it('sits beside the chart with a bar segment and a row per slice', () => {
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      const row = root.querySelector('.chart-row')!;

      expect(row.querySelector('.chart-head')).not.toBeNull();
      expect(row.contains(card(root))).toBe(true);
      expect(text(card(root)!.querySelector('h2'))).toBe('持股配置');
      expect(card(root)!.querySelectorAll('.allocation-bar > span').length).toBe(2);
      expect(allocationRows(root)).toEqual([
        '台積電 2330 65.0%',
        '元大台灣50 0050 35.0%',
      ]);
      const [first] = Array.from(card(root)!.querySelectorAll<HTMLElement>('.allocation-bar > span'));
      expect(first.style.background).toBe('var(--app-primary)');
    });

    it('lists at most three pending dividends with names from the symbol map and a link to all', () => {
      portfolioService.getSymbolNames.mockReturnValue(of({ '00878': '國泰永續高股息', '2330': '台積電' }));
      portfolioService.getDividends.mockReturnValue(of({
        total: 5,
        items: [
          pendingDividend(1, { payment_date: '2027-01-08', symbol: '2330', amount: 5000, cash_dividend_per_share: 5, quantity_at_record_date: 1000 }),
          pendingDividend(2),
          pendingDividend(3, { payment_date: '2027-02-01', symbol: '9999' }),
          pendingDividend(4, { payment_date: '2027-03-01' }),
          pendingDividend(5, { receipt_status: 'confirmed', payment_date: '2026-10-01' }),
        ],
      }));
      const fixture = createFixture();
      const block = pendingBlock(fixture.nativeElement)!;
      const rows = Array.from(block.querySelectorAll('.pending-row'));

      expect(text(block.querySelector('h3'))).toBe('待收股利');
      const link = block.querySelector<HTMLAnchorElement>('a')!;
      expect(text(link)).toBe('全部');
      expect(link.getAttribute('href')).toBe('/portfolio/dividends');
      expect(rows.length).toBe(3);
      expect(rows.map(r => [text(r.querySelector('.pending-tile span')), text(r.querySelector('.pending-tile b'))])).toEqual([
        ['11月', '18'],
        ['1月', '08'],
        ['2月', '01'],
      ]);
      expect(rows.map(r => text(r.querySelector('.pending-name')))).toEqual(['國泰永續高股息', '台積電', '9999']);
      expect(text(rows[1].querySelector('.pending-note'))).toBe('每股 5.00 · 1,000 股');
      expect(rows[0].querySelector('.pending-amount')!.classList).toContain('dividend');
      expect(text(rows[0].querySelector('.pending-amount'))).toBe('+$9,600');
    });

    it('shows a foreign-currency pending amount with its currency', () => {
      portfolioService.getDividends.mockReturnValue(of({
        total: 2,
        items: [
          pendingDividend(1),
          pendingDividend(2, { symbol: 'AAPL', amount: 12.35, currency: 'USD', payment_date: '2026-11-20' }),
        ],
      }));
      const fixture = createFixture();
      const amounts = Array.from(pendingBlock(fixture.nativeElement)!.querySelectorAll('.pending-amount')).map(text);

      expect(amounts).toEqual(['+$9,600', '+12.35 USD']);
    });

    it('requests every page, newest ex date first, and lists a row found only on page 2', () => {
      portfolioService.getDividends.mockImplementation(({ offset }: { offset: number }) => of({
        total: 150,
        items: offset === 0
          ? Array.from({ length: 100 }, (_, i) => pendingDividend(i + 1, { receipt_status: 'confirmed' }))
          : [pendingDividend(101, { symbol: '2330' })],
      }));
      const fixture = createFixture();

      expect(portfolioService.getDividends.mock.calls[0][0]).toEqual({ limit: 100, offset: 0, sort: 'ex_dividend_date:desc' });
      expect(portfolioService.getDividends.mock.calls[1][0]).toEqual({ limit: 100, offset: 100, sort: 'ex_dividend_date:desc' });
      const rows = pendingBlock(fixture.nativeElement)!.querySelectorAll('.pending-row');
      expect(rows.length).toBe(1);
      expect(text(rows[0].querySelector('.pending-name'))).toBe('2330');
    });

    it('loads the pending dividends on init and on a cash ledger change, not on every summary reload', () => {
      const ledger = new Subject<void>();
      portfolioService.cashLedgerChanged$ = ledger;
      const fixture = createFixture();
      expect(portfolioService.getDividends).toHaveBeenCalledTimes(1);
      expect(portfolioService.getSymbolNames).toHaveBeenCalledTimes(1);

      fixture.componentInstance.loadSummary();
      expect(portfolioService.getDividends).toHaveBeenCalledTimes(1);

      portfolioService.getDividends.mockReturnValue(of({ total: 1, items: [pendingDividend(1)] }));
      ledger.next();
      fixture.detectChanges();

      expect(portfolioService.getDividends).toHaveBeenCalledTimes(2);
      expect(portfolioService.getSymbolNames).toHaveBeenCalledTimes(2);
      expect(pendingBlock(fixture.nativeElement)!.querySelectorAll('.pending-row').length).toBe(1);
    });

    it('omits the 待收股利 block but keeps the card when a later dividend page fails', () => {
      portfolioService.getDividends.mockImplementation(({ offset }: { offset: number }) => offset === 0
        ? of({ total: 150, items: [pendingDividend(1)] })
        : throwError(() => new Error('boom')));
      const fixture = createFixture();

      expect(card(fixture.nativeElement)).not.toBeNull();
      expect(card(fixture.nativeElement)!.querySelectorAll('.allocation-row').length).toBe(2);
      expect(pendingBlock(fixture.nativeElement)).toBeNull();
    });

    it('says so under 待收股利 when nothing is pending, keeping the link', () => {
      portfolioService.getDividends.mockReturnValue(of({ total: 1, items: [pendingDividend(1, { receipt_status: 'confirmed' })] }));
      const fixture = createFixture();
      const block = pendingBlock(fixture.nativeElement)!;

      expect(block.querySelectorAll('.pending-row').length).toBe(0);
      expect(text(block.querySelector('.empty-line'))).toBe('目前沒有待收股利');
      expect(block.querySelector('.pending-head')!.nextElementSibling!.classList).toContain('empty-line');
      expect(text(block.querySelector('.pending-head a'))).toBe('全部');
    });

    it('says 尚無持股 under 持股配置 without holdings', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ holdings: [] })));
      const fixture = createFixture();
      const body = card(fixture.nativeElement)!;

      expect(body.querySelector('.allocation-bar')).toBeNull();
      expect(text(body.querySelector('h2')!.nextElementSibling)).toBe('尚無持股');
      expect(body.querySelector('h2')!.nextElementSibling!.classList).toContain('empty-line');
    });

    it('omits the 待收股利 block when the symbol names fail', () => {
      portfolioService.getDividends.mockReturnValue(of({ total: 1, items: [pendingDividend(1)] }));
      portfolioService.getSymbolNames.mockReturnValue(throwError(() => new Error('boom')));
      const fixture = createFixture();

      expect(card(fixture.nativeElement)).not.toBeNull();
      expect(pendingBlock(fixture.nativeElement)).toBeNull();
    });

    it('allocates over the filtered holdings', () => {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({
        holdings: [
          buildHolding(),
          { ...buildHolding(), symbol: 'AAPL', name: 'Apple', market: 'US', native_currency: 'USD', market_value: 3000 },
          { ...buildHolding(), symbol: 'MSFT', name: 'Microsoft', market: 'US', native_currency: 'USD', market_value: 1000 },
        ],
      })));
      const fixture = createFixture();
      fixture.componentInstance.selectMarketFilter('US');
      fixture.detectChanges();

      expect(allocationRows(fixture.nativeElement)).toEqual([
        'Apple AAPL 75.0%',
        'Microsoft MSFT 25.0%',
      ]);
    });
  });

  describe('持股明細 list', () => {
    function text(el: Element | null | undefined): string {
      return el?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
    }

    function twHolding(symbol: string, name: string, market_value: number): StockHolding {
      return { ...buildHolding(), symbol, name, market_value };
    }

    function usHolding(symbol: string, name: string, market_value: number): StockHolding {
      return {
        ...buildHolding(), symbol, name, market: 'US', market_value, native_close: 190.5, native_currency: 'USD',
        live_fx_rate_to_twd: 31.45,
      };
    }

    function render(holdings: StockHolding[]) {
      portfolioService.getSummary.mockReturnValue(of(buildSummary({ holdings })));
      const fixture = createFixture();
      return { fixture, root: fixture.nativeElement as HTMLElement };
    }

    const four = [
      twHolding('2330', '台積電', 1_000_000),
      twHolding('0050', '元大台灣50', 1_500_000),
      twHolding('00878', '國泰永續高股息', 100_000),
      twHolding('2317', '鴻海', 12_900),
    ];

    it('shows 持股明細, the count line and the column header row', () => {
      const { root } = render(four);
      const block = root.querySelector('.holdings-block')!;
      expect(text(block.querySelector('.card-title'))).toBe('持股明細');
      expect(text(block.querySelector('.holdings-sub'))).toBe('4 檔 · 依市值排序');
      const cols = Array.from(block.querySelectorAll('.holdings-head > span')).map(text);
      expect(cols).toEqual(['名稱', '股數', '現價', '今日', '市值 (TWD)', '預估含息損益']);
    });

    it('uses dark initials on the dividend-token slice and light on the primary slice', () => {
      const { root } = render(four);
      const abbr = (sym: string) => Array.from(root.querySelectorAll('.stock-row'))
        .find(r => text(r.querySelector('.n')) === sym)!.querySelector('.stock-abbr')!;
      expect(abbr('0050').classList.contains('ink-dark')).toBe(false);
      expect(abbr('00878').classList.contains('ink-dark')).toBe(true);
    });

    it('orders rows by market value descending', () => {
      const { root } = render(four);
      const symbols = Array.from(root.querySelectorAll('.stock-row .n')).map(text);
      expect(symbols).toEqual(['0050', '2330', '00878', '2317']);
    });

    it('sorts within each market group and shows the group header with count and subtotal', () => {
      const { root } = render([
        twHolding('2330', '台積電', 1_000_000),
        twHolding('0050', '元大台灣50', 1_500_000),
        usHolding('MSFT', 'Microsoft', 100_000),
        usHolding('AAPL', 'Apple', 12_900),
      ]);
      const headers = Array.from(root.querySelectorAll('.market-group-header')).map(text);
      expect(headers).toEqual(['台股 · 2 檔 · $2,500,000', '美股 · 2 檔 · $112,900']);
      const groups = Array.from(root.querySelectorAll('.market-group')).map(
        g => Array.from(g.querySelectorAll('.stock-row .n')).map(text),
      );
      expect(groups).toEqual([['0050', '2330'], ['MSFT', 'AAPL']]);
    });

    it('wraps 股數 / 現價 / 今日 in one meta span, in that order', () => {
      const { root } = render([twHolding('2330', '台積電', 1_000_000), usHolding('AAPL', 'Apple', 12_900)]);
      const metas = Array.from(root.querySelectorAll<HTMLElement>('.stock-row .stock-meta'));
      expect(metas.length).toBe(2);
      for (const m of metas) {
        expect(Array.from(m.children).map(c => c.className.split(' ')[0])).toEqual(['stock-qty', 'stock-price', 'stock-day']);
      }
    });

    it('the phone stylesheet lays a collapsed row out as two lines', () => {
      const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/dashboard/dashboard.scss'), 'utf8');
      expect(css).not.toContain('max-width: 760px');
      const start = css.indexOf('@media (max-width: 759.98px)');
      expect(start).toBeGreaterThan(-1);
      const rest = css.slice(start);
      const next = rest.indexOf('\n}\n');
      const phone = rest.slice(0, next);
      const flat = phone.replace(/\s+/g, ' ');
      expect(flat).toContain("grid-template-areas: 'abbr sym value' 'abbr meta pnl'");
      expect(flat).toMatch(/\.stock-main \{ display: contents; \}/);
      expect(flat).toMatch(/\.stock-pnl \{[^}]*flex-direction: row/);
      // #162: the day change is the percent alone. The amount and the brackets go, the percent stays.
      expect(flat).toMatch(/\.day-amt, \.day-paren \{ display: none; \}/);
      expect(flat).not.toMatch(/\.day-pct[^{]*\{[^}]*display: none/);
      expect(flat).toMatch(/\.day-pct\.pct-up \{ color: var\(--app-trend-positive\); \}/);
      expect(flat).toMatch(/\.day-pct\.pct-down \{ color: var\(--app-trend-negative\); \}/);
      expect(flat).toMatch(/\.day-pct\.pct-flat \{ color: var\(--app-text-muted\); \}/);
      expect(flat).not.toMatch(/\.pnl-pct[^{]*\{[^}]*display: none/);
      expect(flat).toMatch(/\.stock-meta \{[^}]*display: flex/);
      expect(flat).toMatch(/\.stock-qty::after \{ content: ' 股'; \}/);
      // The separator before the day change sits on the percent, so both take one colour.
      expect(flat).toMatch(/\.stock-price::before, \.day-pct::before \{ content: '· '; \}/);
      expect(flat).not.toMatch(/\.stock-day::before/);
      expect(phone).not.toContain('股數 ');
      // `.stock-day` keeps its .up / .down trend colour: no colour rule may name it on phones.
      for (const block of flat.match(/[^{}]*\{[^}]*\}/g) ?? []) {
        if (/\.stock-day(?![:-])/.test(block.split('{')[0])) expect(block).not.toMatch(/\bcolor:/);
      }
      expect(flat).toMatch(/\.stock-sym \{[^}]*flex-direction: row/);
      const outside = css.slice(0, start).replace(/\s+/g, ' ');
      expect(outside).toMatch(/\.stock-meta \{ display: contents;/);
      expect(outside).not.toMatch(/\.day-(?:amt|pct|paren)/);
    });

    it('keeps TW row data and the US native branch unchanged', () => {
      const { fixture, root } = render([twHolding('2330', '台積電', 1_000_000), usHolding('AAPL', 'Apple', 12_900)]);
      const rows = Array.from(root.querySelectorAll<HTMLElement>('.stock-row'));
      const tw = rows.find(r => text(r.querySelector('.n')) === '2330')!;
      const us = rows.find(r => text(r.querySelector('.n')) === 'AAPL')!;
      expect(tw.getAttribute('role')).toBe('button');
      expect(text(tw)).toContain('650.00');
      expect(text(tw)).toContain('+5.00 (+0.8%)');
      expect(text(tw.querySelector('.stock-qty'))).toBe('10');
      expect(text(us)).toContain('190.50 USD');
      expect(text(us.querySelector('.market-badge'))).toBe('US');
      tw.click();
      us.click();
      fixture.detectChanges();
      expect(text(us.querySelector('.detail-panel'))).toContain('換算後市值');
      expect(tw.querySelector('.detail-panel')).toBeNull();
    });

    it('toggles the detail panel on keyboard Enter', () => {
      const { fixture, root } = render(four);
      const row = root.querySelector<HTMLElement>('.stock-row')!;
      row.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      fixture.detectChanges();
      expect(row.getAttribute('aria-expanded')).toBe('true');
      expect(row.querySelector('.detail-panel')).not.toBeNull();
    });

    it('colours the abbr square from the allocation series and mutes it past the fifth', () => {
      const six = [
        twHolding('2330', '台積電', 600), twHolding('0050', '元大台灣50', 500), twHolding('00878', '國泰', 400),
        twHolding('2317', '鴻海', 300), twHolding('2412', '中華電', 200), twHolding('1101', '台泥', 100),
      ];
      const { root } = render(six);
      const abbrs = Array.from(root.querySelectorAll<HTMLElement>('.stock-abbr'));
      expect(abbrs.map(text)).toEqual(['30', '50', '78', '17', '12', '01']);
      expect(abbrs.map(a => a.style.background)).toEqual([
        'var(--app-primary)', 'var(--app-accent)', 'var(--app-series-5)',
        'var(--app-series-6)', 'var(--app-slate)', 'var(--app-text-muted)',
      ]);
    });

    it('uses the first character of the name for non-numeric symbols', () => {
      const { root } = render([usHolding('AAPL', 'Apple', 100)]);
      expect(text(root.querySelector('.stock-abbr'))).toBe('A');
    });
  });

  describe('quote refresh failure notice', () => {
    it('omits the stale-quote notice on a clean load', () => {
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      expect(root.querySelector('.quote-stale')).toBeNull();
    });

    it('sends no quote refresh and shows no notice on open even if refreshQuotes would fail', () => {
      const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      portfolioService.refreshQuotes.mockReturnValue(throwError(() => ({ status: 500 })));
      const fixture = TestBed.createComponent(PortfolioDashboardComponent);
      fixture.detectChanges();
      const root = fixture.nativeElement as HTMLElement;

      expect(portfolioService.refreshQuotes).not.toHaveBeenCalled();
      expect(errSpy).not.toHaveBeenCalled();
      expect(root.querySelector('.quote-stale')).toBeNull();
    });

    it('does not show the notice when 刷新行情 answers 409', () => {
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      portfolioService.refreshQuotes.mockReturnValue(throwError(() => ({ status: 409 })));

      root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();

      expect(portfolioService.refreshQuotes).toHaveBeenCalledTimes(1);
      expect(root.querySelector('.quote-stale')).toBeNull();
    });

    it('clicking 重試 calls refreshQuotes once and removes the notice on success', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      portfolioService.refreshQuotes.mockReturnValue(throwError(() => ({ status: 500 })));
      root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();
      const retry = root.querySelector<HTMLButtonElement>('.quote-stale-retry')!;

      portfolioService.refreshQuotes.mockClear();
      portfolioService.refreshQuotes.mockReturnValue(of(null));
      retry.click();
      fixture.detectChanges();

      expect(portfolioService.refreshQuotes).toHaveBeenCalledTimes(1);
      expect(root.querySelector('.quote-stale')).toBeNull();
    });

    it('shows the notice when the 刷新行情 button refresh fails with 500', () => {
      const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      expect(root.querySelector('.quote-stale')).toBeNull();

      portfolioService.refreshQuotes.mockReturnValue(throwError(() => ({ status: 500 })));
      root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();

      const notice = root.querySelector('.quote-stale');
      expect(errSpy).toHaveBeenCalled();
      expect(notice).not.toBeNull();
      expect(notice!.getAttribute('role')).toBe('status');
      expect(notice!.textContent).toContain('行情更新失敗，目前顯示的是先前的報價。');
      expect(notice!.querySelector('button.quote-stale-retry')?.textContent?.trim()).toBe('重試');
    });

    it('keeps the notice hidden when an earlier in-flight refresh errors after a newer one succeeds', () => {
      const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      const first$ = new Subject<unknown>();
      const second$ = new Subject<unknown>();
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      portfolioService.refreshQuotes.mockReturnValueOnce(first$).mockReturnValueOnce(second$);

      fixture.componentInstance.loadSummary();
      fixture.componentInstance.loadSummary();
      second$.next(null);
      second$.complete();
      fixture.detectChanges();
      expect(root.querySelector('.quote-stale')).toBeNull();

      first$.error({ status: 500 });
      fixture.detectChanges();

      expect(errSpy).toHaveBeenCalled();
      expect(root.querySelector('.quote-stale')).toBeNull();
    });

    it('keeps the notice when an earlier in-flight refresh succeeds after a newer one errors', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const first$ = new Subject<unknown>();
      const second$ = new Subject<unknown>();
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      portfolioService.refreshQuotes.mockReturnValueOnce(first$).mockReturnValueOnce(second$);

      fixture.componentInstance.loadSummary();
      fixture.componentInstance.loadSummary();
      second$.error({ status: 500 });
      fixture.detectChanges();
      expect(root.querySelector('.quote-stale')).not.toBeNull();

      first$.next(null);
      first$.complete();
      fixture.detectChanges();

      expect(root.querySelector('.quote-stale')).not.toBeNull();
    });

    it('keeps the notice when clicking 重試 fails again', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      portfolioService.refreshQuotes.mockReturnValue(throwError(() => ({ status: 500 })));
      root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();

      expect(root.querySelector('.quote-stale')).not.toBeNull();

      portfolioService.refreshQuotes.mockClear();
      root.querySelector<HTMLButtonElement>('.quote-stale-retry')!.click();
      fixture.detectChanges();

      expect(portfolioService.refreshQuotes).toHaveBeenCalledTimes(1);
      expect(root.querySelector('.quote-stale')).not.toBeNull();
    });

    it('shows the notice when a scheduled refresh poll ends failed', () => {
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      portfolioService.refreshQuotes.mockReturnValue(of({ refresh_scheduled: true }));
      portfolioService.getRecalcStatus
        .mockReturnValueOnce(of({ state: 'idle', quote_refresh: { state: 'running' } }))
        .mockReturnValue(of({ state: 'idle', quote_refresh: { state: 'failed' } }));

      root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      vi.advanceTimersByTime(1000);
      fixture.detectChanges();
      expect(root.querySelector('.quote-stale')).toBeNull();

      vi.advanceTimersByTime(1000);
      fixture.detectChanges();
      expect(root.querySelector('.quote-stale')).not.toBeNull();
    });

    it.each(['completed', 'partial'] as const)(
      'does not show the notice when a scheduled refresh poll ends %s',
      (finalState) => {
        const fixture = createFixture();
        const root = fixture.nativeElement as HTMLElement;
        portfolioService.refreshQuotes.mockReturnValue(of({ refresh_scheduled: true }));
        portfolioService.getRecalcStatus.mockReturnValue(of({ state: 'idle', quote_refresh: { state: finalState } }));

        root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
        vi.advanceTimersByTime(1000);
        fixture.detectChanges();

        expect(root.querySelector('.quote-stale')).toBeNull();
      },
    );

    it('shows the notice when getRecalcStatus errors during a scheduled refresh poll', () => {
      const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      portfolioService.refreshQuotes.mockReturnValue(of({ refresh_scheduled: true }));
      portfolioService.getRecalcStatus.mockReturnValue(throwError(() => ({ status: 500 })));

      root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      vi.advanceTimersByTime(1000);
      fixture.detectChanges();

      expect(errSpy).toHaveBeenCalled();
      expect(root.querySelector('.quote-stale')).not.toBeNull();
    });
  });

  describe('summary load failure', () => {
    const emptySummary = (): PortfolioSummary => buildSummary({
      holdings: [],
      total_market_value: 0,
      total_cash_twd: '0',
      futures_equity_twd: '0',
      total_assets_twd: '0',
      total_dividends: 0,
      total_pending_dividends_net: 0,
    });

    it.each([
      ['500', { status: 500 }],
      ['network error (status 0)', { status: 0 }],
    ])('first load %s shows failure state with role="alert" and 重試, no 尚未建立投資組合, and keeps the futures card', (_label, error) => {
      const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      portfolioService.getSummary.mockReturnValue(throwError(() => error));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      const banner = root.querySelector('.page-load-error');
      expect(errSpy).toHaveBeenCalled();
      expect(banner).not.toBeNull();
      expect(banner!.querySelector('[role="alert"]')).not.toBeNull();
      expect(banner!.textContent).toContain('投資組合讀取失敗');
      expect(banner!.textContent).toContain('請稍後再試。');
      expect(banner!.querySelector<HTMLButtonElement>('.banner-action')?.textContent?.trim()).toBe('重試');
      expect(root.querySelector('.empty')).toBeNull();
      expect(root.textContent).not.toContain('尚未建立投資組合');
      expect(root.querySelectorAll('app-futures-card').length).toBe(1);
    });

    it('clicking 重試 disables the button while in flight and shows holdings once it succeeds', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      portfolioService.getSummary.mockReturnValue(throwError(() => ({ status: 500 })));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      const retry$ = new Subject<PortfolioSummary>();
      portfolioService.getSummary.mockReturnValue(retry$);
      const retryButton = root.querySelector<HTMLButtonElement>('.page-load-error .banner-action')!;
      retryButton.click();
      fixture.detectChanges();

      expect(portfolioService.getSummary).toHaveBeenCalledTimes(1);
      expect(retryButton.disabled).toBe(true);
      expect(root.querySelector('.page-load-error')).not.toBeNull();

      retry$.next(buildSummary());
      retry$.complete();
      fixture.detectChanges();

      expect(root.querySelector('.page-load-error')).toBeNull();
      expect(root.querySelectorAll('.stock-row').length).toBe(1);
      expect(root.querySelectorAll('app-futures-card').length).toBe(1);
    });

    it('clicking 重試 and succeeding without holdings shows the first-run empty state and futures card', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      portfolioService.getSummary.mockReturnValue(throwError(() => ({ status: 500 })));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      portfolioService.getSummary.mockReturnValue(of(emptySummary()));
      root.querySelector<HTMLButtonElement>('.page-load-error .banner-action')!.click();
      fixture.detectChanges();

      expect(portfolioService.getSummary).toHaveBeenCalledTimes(1);
      expect(root.querySelector('.page-load-error')).toBeNull();
      expect(root.querySelector('.empty h4')?.textContent?.trim()).toBe('尚未建立投資組合');
      expect(root.querySelectorAll('app-futures-card').length).toBe(1);
    });

    it('a later reload failing with data on screen keeps the holdings rows and shows the error notice with 重試', () => {
      const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      const ledger = new Subject<void>();
      portfolioService.cashLedgerChanged$ = ledger;
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;
      expect(root.querySelectorAll('.stock-row').length).toBe(1);

      portfolioService.getSummary.mockReturnValue(throwError(() => ({ status: 500 })));
      ledger.next();
      fixture.detectChanges();

      const notice = root.querySelector('.summary-reload-error');
      expect(errSpy).toHaveBeenCalled();
      expect(notice).not.toBeNull();
      expect(notice!.querySelector('[role="alert"]')).not.toBeNull();
      expect(notice!.textContent).toContain('投資組合讀取失敗');
      expect(notice!.textContent).toContain('目前顯示的是先前的資料。');
      expect(root.querySelector('.page-load-error')).toBeNull();
      expect(root.querySelector('.empty')).toBeNull();
      expect(root.querySelectorAll('.stock-row').length).toBe(1);
      expect(root.querySelectorAll('app-futures-card').length).toBe(1);

      portfolioService.getSummary.mockReturnValue(of(buildSummary()));
      notice!.querySelector<HTMLButtonElement>('.banner-action')!.click();
      fixture.detectChanges();

      expect(root.querySelector('.summary-reload-error')).toBeNull();
      expect(root.querySelectorAll('.stock-row').length).toBe(1);
    });

    it('an older answer that arrives after a newer one is ignored', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      const ledger = new Subject<void>();
      portfolioService.cashLedgerChanged$ = ledger;
      const fixture = createFixture();
      const component = fixture.componentInstance;

      const older = new Subject<PortfolioSummary>();
      const newer = new Subject<PortfolioSummary>();
      portfolioService.getSummary.mockReturnValueOnce(older).mockReturnValueOnce(newer);
      ledger.next();
      ledger.next();

      newer.next(buildSummary({ total_cost: 777 }));
      older.next(buildSummary({ total_cost: 111 }));
      fixture.detectChanges();
      expect(component.summary()?.total_cost).toBe(777);

      // the same for a late failure: it must not put the failure notice over the newer answer
      const failing = new Subject<PortfolioSummary>();
      const fine = new Subject<PortfolioSummary>();
      portfolioService.getSummary.mockReturnValueOnce(failing).mockReturnValueOnce(fine);
      ledger.next();
      ledger.next();
      fine.next(buildSummary({ total_cost: 888 }));
      failing.error({ status: 500 });
      fixture.detectChanges();
      expect(component.summary()?.total_cost).toBe(888);
      expect(component.summaryFailed()).toBe(false);
      expect((fixture.nativeElement as HTMLElement).querySelector('.summary-reload-error')).toBeNull();
    });

    it('orders the summary error banner before the stale-quote notice when both apply, and omits stale-quote when no summary exists', () => {
      vi.spyOn(console, 'error').mockImplementation(() => {});
      portfolioService.refreshQuotes.mockReturnValue(throwError(() => ({ status: 500 })));
      portfolioService.getSummary.mockReturnValue(throwError(() => ({ status: 500 })));
      const firstFailFixture = createFixture();
      firstFailFixture.componentInstance.loadSummary();
      firstFailFixture.detectChanges();
      const firstFailRoot = firstFailFixture.nativeElement as HTMLElement;
      expect(firstFailRoot.querySelector('.page-load-error')).not.toBeNull();
      expect(firstFailRoot.querySelector('.quote-stale')).toBeNull();
      firstFailFixture.destroy();

      portfolioService.refreshQuotes.mockReturnValue(of(null));
      portfolioService.getSummary.mockReturnValue(of(buildSummary()));
      const fixture = createFixture();
      const root = fixture.nativeElement as HTMLElement;

      portfolioService.refreshQuotes.mockReturnValue(throwError(() => ({ status: 500 })));
      portfolioService.getSummary.mockReturnValue(throwError(() => ({ status: 500 })));
      root.querySelector<HTMLButtonElement>('app-page-header app-btn button')!.click();
      fixture.detectChanges();

      const summaryErr = root.querySelector('.summary-reload-error')!;
      const quoteStale = root.querySelector('.quote-stale')!;
      expect(summaryErr).not.toBeNull();
      expect(quoteStale).not.toBeNull();
      expect(summaryErr.compareDocumentPosition(quoteStale) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });
  });

});
