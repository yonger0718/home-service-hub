import { todayTaipei } from '../../../utils/taipei-date';
import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  DestroyRef,
  InjectionToken,
  OnInit,
  ViewChild,
  computed,
  effect,
  inject,
  signal,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterLink } from '@angular/router';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { Subscription, catchError, combineLatest, finalize, forkJoin, interval, of, switchMap, takeUntil, takeWhile, timer } from 'rxjs';

import { ChartModule, UIChart } from 'primeng/chart';
import { SkeletonModule } from 'primeng/skeleton';
import { TooltipModule } from 'primeng/tooltip';

import { PortfolioService } from '../../../services/portfolio.service';
import { injectToasts } from '../../../services/toast.service';
import { AppearanceService } from '../../../services/appearance.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import {
  ExDividendRecord,
  MarketCode,
  NetworthPoint,
  PortfolioSummary,
  StockHolding,
  holdingKey,
} from '../../../models/portfolio.model';
import { NativeAmountPipe, formatMoneyShort, formatNativeAmount, formatNativeAmountShort } from '../../../pipes/native-amount.pipe';
import { BannerComponent } from '../../ui/banner/banner';
import { BtnComponent } from '../../ui/btn/btn';
import { SegToggleComponent, SegToggleOption } from '../../ui/seg-toggle/seg-toggle';
import { BentoComponent } from '../../ui/bento/bento';
import { AmountBadgeComponent } from '../../ui/amount-badge/amount-badge';
import { PctBadgeComponent } from '../../ui/pct-badge/pct-badge';
import { PageHeaderComponent, PageMenuItem } from '../../shell/page-header/page-header';
import {
  MARKET_LABELS,
  PendingRow,
  allDividendPages,
  abbrInk,
  allocation,
  carryHoldings,
  holdingAbbr,
  millionsTick,
  composition,
  pendingRows,
  quoteTimeLabel,
  todayChange,
  assetsTotal,
  periodPnl,
  incompleteXirrWindow,
  incompleteXirrNote,
  incompletePeriodPnlNote,
  lifetimeXirrNote,
} from './dashboard-math';
import { FuturesCardComponent } from './futures-card/futures-card';
import { hoverGuidePlugin } from './chart-guide.plugin';
import { Amount, displayedSign, formatMoney, formatNumber, formatPct } from '../../ui/format';
import { isTwdCurrency } from '../money';
import { marketLabel } from '../market';

/** Current time for the quote line's 盤中 / 台股收盤 tag; overridable in tests. */
export const DASHBOARD_CLOCK = new InjectionToken<() => Date>('DASHBOARD_CLOCK', {
  providedIn: 'root',
  factory: () => () => new Date(),
});

const TAIPEI_DATE = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Taipei',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

/** Today's `YYYY-MM-DD` calendar date in Asia/Taipei, whatever the host time zone. */
export function taipeiToday(now: Date): string {
  const parts: Record<string, string> = {};
  for (const part of TAIPEI_DATE.formatToParts(now)) parts[part.type] = part.value;
  return `${parts['year']}-${parts['month']}-${parts['day']}`;
}

/**
 * Formats a period-return opening date (`YYYY-MM-DD`) for the KPI card footer:
 * `自 MM/DD` when it falls in the same Asia/Taipei calendar year as `now`,
 * or `自 YYYY/MM/DD` when it falls in a different year.
 */
export function formatPeriodStart(startDate: string | null | undefined, now: Date): string | null {
  if (!startDate) return null;
  const trimmed = startDate.trim();
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(trimmed);
  if (!match) return `自 ${trimmed}`;
  const [, year, month, day] = match;
  return year === taipeiToday(now).slice(0, 4) ? `自 ${month}/${day}` : `自 ${year}/${month}/${day}`;
}

type PortfolioRange = '1M' | '3M' | 'YTD' | '1Y' | '5Y';

/** 帳戶總值 / 持股淨值 at one chart point; cash is the gap between the two lines. */
interface ChartSeriesValues {
  total: number;
  holdings: number;
  cash: number;
  futures: number;
}

@Component({
  selector: 'app-portfolio-dashboard',
  imports: [
    FuturesCardComponent,
    PageHeaderComponent,
    CommonModule,
    RouterLink,
    ChartModule,
    SkeletonModule,
    TooltipModule,
    BannerComponent,
    BtnComponent,
    SegToggleComponent,
    BentoComponent,
    PctBadgeComponent,
    AmountBadgeComponent,
    NativeAmountPipe,
  ],
  templateUrl: './dashboard.html',
  styleUrls: ['./dashboard.scss', '../kpi-cards.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class PortfolioDashboardComponent implements OnInit {
  private readonly portfolioService = inject(PortfolioService);
  private readonly appearance = inject(AppearanceService);
  private readonly toasts = injectToasts();
  private readonly destroyRef = inject(DestroyRef);
  private readonly cdr = inject(ChangeDetectorRef);
  private readonly clock = inject(DASHBOARD_CLOCK);
  private readonly layoutMode = inject(LayoutModeService);

  /** Bumped by every 刷新行情 so the futures card reads again; the first load is the card's own. */
  protected readonly futuresRefresh = signal(0);
  /** The futures card's stale source date (C5), or null; marks 期貨權益 in the 總資產 legend. */
  protected readonly futuresStaleSince = signal<string | null>(null);
  @ViewChild('netWorthChart') netWorthChart?: UIChart;

  readonly summary = signal<PortfolioSummary | null>(null);
  readonly summaryFailed = signal(false);
  readonly summaryRetrying = signal(false);
  private summaryGeneration = 0;
  readonly upcomingExDividends = signal<ExDividendRecord[]>([]);
  readonly loading = signal(false);
  readonly quoteRefreshFailed = signal(false);
  private quoteRefreshGeneration = 0;
  readonly range = signal<PortfolioRange>('1Y');
  readonly chartPoints = signal<NetworthPoint[]>([]);
  /** The history rows as the API sent them (before carryHoldings); 區間損益 reads its end points from these. */
  private readonly rawPoints = signal<NetworthPoint[]>([]);
  readonly expandedHoldingKey = signal<string | null>(null);
  readonly marketFilter = signal<'ALL' | MarketCode>('ALL');
  /** ISO timestamp of the latest successful summary read, from `DASHBOARD_CLOCK`. */
  private readonly summaryReadAt = signal<string | null>(null);
  /** Whether `summaryReadAt` came from the reload following a successful quote refresh. */
  private readonly summaryFromQuoteRefresh = signal(false);
  /** Re-evaluates the quote line each minute so the 盤中 / 台股收盤 tag follows the clock (-1: interval starts at 0). */
  private readonly minuteTick = toSignal(interval(60_000), { initialValue: -1 });
  /** `行情更新於 …` after a successful quote refresh, otherwise `資料讀取於 …`; null hides it. */
  readonly quoteLine = computed(() => {
    this.minuteTick();
    return quoteTimeLabel(this.summaryReadAt(), this.clock(), this.summaryFromQuoteRefresh());
  });
  /** 待收股利 rows; null when the dividends or names are unavailable, which omits the block. */
  readonly pendingDividends = signal<PendingRow[] | null>(null);
  private pendingDividendsLoad?: Subscription;

  readonly rangeOptions: SegToggleOption[] = [
    { label: '1M', value: '1M' },
    { label: '3M', value: '3M' },
    { label: 'YTD', value: 'YTD' },
    { label: '1Y', value: '1Y' },
    { label: '5Y', value: '5Y' },
  ];

  readonly xirrGapTooltip = '缺少此期間的淨值或價格資料。請執行資料重算後再重新整理。';
  readonly zeroDayNote = '今年剛開始，明天起顯示';
  readonly periodPnlEndsNote = '區間起點或終點當天有持股查不到收盤價或匯率，區間損益不顯示。';
  readonly estimateHint = '估算・非可用現金';

  chartData: any = null;
  chartOptions: any = this.buildChartOptions();
  readonly chartPlugins = [hoverGuidePlugin];

  readonly isPhone = computed(() => this.layoutMode.mode() === 'phone');
  /** Phone header ⋯ menu: the actions that sit in the header from 760 px. */
  readonly phoneMenu = computed<PageMenuItem[]>(() => [
    { label: '匯入券商', icon: 'pi-upload', routerLink: '/portfolio/import', queryParams: { type: 'broker' } },
    { label: '刷新行情', icon: 'pi-refresh', run: () => this.loadSummary(), disabled: this.loading() },
  ]);

  /** Latest values for the chart legend; null hides it. */
  readonly chartLegend = computed<ChartSeriesValues | null>(() => {
    const points = this.chartPoints();
    return points.length ? this.seriesValues(points[points.length - 1]) : null;
  });

  /** Withheld for a flagged first or last point, and for a range whose window the summary lists as incomplete. */
  readonly periodPnl = computed(() => periodPnl(this.rawPoints(), this.selectedXirrIncomplete() !== null));

  /** Not displayed. Falls back as the 持股淨值 colour when 區間損益 is 「—」, hidden or $0. */
  readonly periodReturn = computed(() => {
    const values = this.chartValues();
    if (values.length < 2 || values[0] === 0) return 0;
    return (values[values.length - 1] / values[0] - 1) * 100;
  });

  /**
   * Gain / loss colour of the 持股淨值 line, area and legend swatch: the sign of the
   * 區間損益 badge when it shows an amount other than $0 (same rounding as the badge);
   * otherwise the sign of the period return.
   */
  readonly trendUp = computed<boolean>(() => {
    const amount = this.periodPnl()?.amount;
    if (typeof amount === 'number' && Number.isFinite(amount)) {
      const sign = displayedSign(amount, formatMoney(amount, { sign: 'change' }));
      if (sign !== 0) return sign > 0;
    }
    return this.periodReturn() >= 0;
  });

  /** The selected window when its XIRR is withheld because its opening row left a holding out; null otherwise. */
  readonly selectedXirrIncomplete = computed(() => incompleteXirrWindow(this.summary(), this.range()));

  readonly selectedPortfolioXirr = computed(() => {
    const summary = this.summary();
    if (!summary || this.selectedXirrIncomplete()) return null;
    return this.selectedXirr(summary);
  });

  readonly selectedPortfolioReturn = computed<{ value: number | null | undefined; annualised: boolean }>(() => {
    const summary = this.summary();
    const annualised = this.range() === '1Y' || this.range() === '5Y';
    if (!summary || this.selectedXirrIncomplete()) return { value: null, annualised };
    return this.selectedReturn(summary);
  });

  readonly selectedPeriodReturnStart = computed<string | null>(() => {
    const summary = this.summary();
    if (!summary || this.selectedXirrIncomplete()) return null;
    switch (this.range()) {
      case '1M':
        return summary.portfolio_period_return_start_1m ?? null;
      case '3M':
        return summary.portfolio_period_return_start_3m ?? null;
      case 'YTD':
        return summary.portfolio_period_return_start_ytd ?? null;
      default:
        return null;
    }
  });

  readonly selectedPeriodReturnStartLabel = computed<string | null>(() => {
    this.minuteTick();
    return formatPeriodStart(this.selectedPeriodReturnStart(), this.clock());
  });

  /**
   * True when the selected period-return window has 0 days of length (not withheld as incomplete,
   * value is null, and the window starts today in Asia/Taipei: either the range's period start
   * equals today, or it is YTD on 1 January when no start date is reported).
   */
  readonly selectedPeriodReturnZeroDay = computed<boolean>(() => {
    this.minuteTick();
    const summary = this.summary();
    if (!summary || this.selectedXirrIncomplete()) return false;
    const ret = this.selectedPortfolioReturn();
    if (ret.annualised || ret.value != null) return false;
    const today = taipeiToday(this.clock());
    const start = this.selectedPeriodReturnStart();
    if (start) return start.slice(0, 10) === today;
    return this.range() === 'YTD' && today.endsWith('-01-01');
  });

  /** The reason under the XIRR card's 資料不完整 button: the opening day and the symbols with no price. */
  readonly xirrIncompleteNote = computed(() => {
    const incomplete = this.selectedXirrIncomplete();
    return incomplete ? incompleteXirrNote(incomplete) : '';
  });

  /**
   * The owner's remark on the lifetime XIRR, for the 註記 button of the XIRR card; null when there is nothing to
   * show. Only 5Y shows the lifetime figure and 5Y is never listed as incomplete, so this and 資料不完整 are never
   * on the card together.
   */
  readonly xirrNote = computed(() => lifetimeXirrNote(this.summary(), this.range()));

  /** The reason under 區間損益（資料不完整）: the listed opening day when there is one, else the flagged ends. */
  readonly periodPnlIncompleteNote = computed(() => {
    const incomplete = this.selectedXirrIncomplete();
    return incomplete ? incompletePeriodPnlNote(incomplete) : this.periodPnlEndsNote;
  });

  /**
   * Whether each reason is open. Closed again whenever its key changes: the range, or the note going away or coming
   * back. The keys are computed strings, so a reload that hands out new summary and point objects and leaves the
   * note as it is does not change them and keeps an open reason open. The closing is an effect, not something read
   * with the button: while the note is away nothing would read it, and a note that came back would still be open.
   */
  readonly xirrIncompleteOpen = signal(false);
  readonly periodPnlIncompleteOpen = signal(false);
  private readonly xirrIncompleteKey = computed(() => `${this.range()}|${this.selectedXirrIncomplete() !== null}`);
  private readonly periodPnlIncompleteKey = computed(() => `${this.range()}|${this.periodPnl()?.incomplete === true}`);
  /** The 註記 of the lifetime XIRR, closed again whenever the range or the remark's own text changes. */
  readonly xirrNoteOpen = signal(false);
  private readonly xirrNoteKey = computed(() => `${this.range()}|${this.xirrNote() ?? ''}`);
  private readonly closeXirrNote = effect(() => {
    this.xirrNoteKey();
    this.xirrNoteOpen.set(false);
  });
  private readonly closeXirrIncomplete = effect(() => {
    this.xirrIncompleteKey();
    this.xirrIncompleteOpen.set(false);
  });
  private readonly closePeriodPnlIncomplete = effect(() => {
    this.periodPnlIncompleteKey();
    this.periodPnlIncompleteOpen.set(false);
  });

  readonly flatHoldings = computed(() =>
    (this.summary()?.holdings ?? []).map(holding => ({
      ...holding,
      market: (holding.market ?? 'TW') as MarketCode,
    })),
  );

  readonly availableMarkets = computed<MarketCode[]>(() => {
    const order: MarketCode[] = ['TW', 'US', 'LSE'];
    const present = new Set([...this.flatHoldings().map(h => h.market), ...Object.keys(this.summary()?.market_totals ?? {})]);
    return order.filter(m => present.has(m));
  });

  readonly marketFilterOptions = computed<SegToggleOption[]>(() => [
    { label: '全部', value: 'ALL' },
    ...this.availableMarkets().map(m => ({ label: MARKET_LABELS[m], value: m })),
  ]);

  /**
   * The populated view: any holding, or any non-zero asset part (total, cash, futures, dividends, pending), so
   * offsetting parts with a total of "0" (cash 100, futures −100) still show it (spec §6.5 valid zero).
   */
  readonly hasPortfolio = computed(() => {
    const s = this.summary();
    if (!s) return false;
    const part = (value: Amount | undefined) => {
      const n = Number(value ?? 0);
      return Number.isFinite(n) && n !== 0;
    };
    return (
      s.holdings.length > 0 ||
      Number(s.total_assets_twd) !== 0 ||
      Number(s.total_pending_dividends_net ?? 0) !== 0 ||
      Number(s.total_dividends) !== 0 ||
      part(s.total_cash_twd) ||
      part(s.futures_equity_twd) ||
      part(s.total_market_value)
    );
  });

  readonly hero = computed(() => {
    const summary = this.summary();
    if (!summary) return null;
    const today = todayChange(summary);
    const parts = composition(summary);
    return {
      total: this.money(assetsTotal(summary), 'TWD'),
      todayAmount: today.amount,
      todayText: this.money(today.amount, 'TWD', 'change'),
      todaySign: displayedSign(today.amount, this.money(today.amount, 'TWD', 'change')),
      todayPercent: today.percent,
      ...parts,
      barLabel:
        `資產組成：股票 ${this.pct(parts.stocksPct)}，現金 ${this.pct(parts.cashPct)}` +
        (parts.futures !== 0 ? `，期貨權益 ${this.pct(parts.futuresPct)}` : ''),
    };
  });

  readonly filteredHoldings = computed(() => {
    const filter = this.marketFilter();
    const rows = this.flatHoldings();
    return filter === 'ALL' ? rows : rows.filter(h => h.market === filter);
  });

  readonly allocationSlices = computed(() => allocation(this.filteredHoldings()));

  private readonly allocationTokens = computed(
    () => new Map(this.allocationSlices().filter(s => s.market).map(s => [`${s.market}:${s.symbol}`, s.token])),
  );

  readonly showMarketGroups = computed(() =>
    this.filteredHoldings().some(holding => holding.market !== 'TW'),
  );

  readonly holdingGroups = computed(() => this.groupHoldingsByMarket(this.filteredHoldings(), 'market_value', 'desc'));

  protected readonly marketLabel = marketLabel;

  readonly isMarketFiltered = computed(() => this.marketFilter() !== 'ALL');

  readonly displayCurrency = computed<string>(() => {
    const filter = this.marketFilter();
    if (filter === 'ALL' || filter === 'TW') return 'TWD';
    const rows = this.filteredHoldings();
    return rows[0]?.native_currency ?? (filter === 'US' ? 'USD' : 'GBP');
  });

  readonly filteredTotals = computed(() => {
    const summary = this.summary();
    if (!summary) return null;
    const filter = this.marketFilter();
    const cur = this.displayCurrency();

    if (filter === 'ALL') {
      return {
        currency: 'TWD',
        total_market_value: summary.total_market_value,
        total_cost: summary.total_cost,
        total_unrealized_pnl: summary.total_unrealized_pnl,
        total_dividends: summary.total_dividends,
        pending_dividends_net: summary.total_pending_dividends_net,
        estimated_pnl_with_dividends: this.optionalNumber(summary.estimated_pnl_with_dividends),
        estimated_pnl_percent: this.optionalNumber(summary.estimated_pnl_percent),
      };
    }
    // Server aggregates exact costs and closed TW receivables; summing displayed
    // holdings would lose that scope and use rounded average-cost denominators.
    const totals = summary.market_totals?.[filter];
    return {
      currency: totals?.currency ?? cur,
      total_market_value: totals?.market_value,
      total_cost: totals?.cost,
      total_unrealized_pnl: totals?.unrealized_pnl,
      total_dividends: totals?.recorded_dividends,
      pending_dividends_net: totals?.pending_dividends_net,
      estimated_pnl_with_dividends: this.optionalNumber(totals?.estimated_pnl_with_dividends),
      estimated_pnl_percent: this.optionalNumber(totals?.estimated_pnl_percent),
    };
  });

  private optionalNumber(value: number | string | null | undefined): number | null {
    if (value == null || value === '') return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  holdingEstimate(holding: StockHolding): number | null {
    return this.optionalNumber(holding.market === 'TW'
      ? holding.estimated_pnl_with_dividends : holding.estimated_pnl_with_dividends_native);
  }

  holdingEstimatePercent(holding: StockHolding): number | null {
    return this.optionalNumber(holding.market === 'TW'
      ? holding.estimated_pnl_percent : holding.estimated_pnl_percent_native);
  }

  holdingCurrency(holding: StockHolding): string | null {
    return holding.market === 'TW' ? 'TWD' : holding.native_currency;
  }

  /** Point shown while the chart has keyboard focus; -1 when none. */
  private focusedPointIndex = -1;
  /** Live-region text for the focused point; the chart itself is a canvas behind role="img". */
  readonly focusedPointText = signal('');

  onChartFocus(): void {
    this.showChartPoint(this.chartPoints().length - 1);
  }

  onChartKeydown(event: KeyboardEvent): void {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const last = this.chartPoints().length - 1;
    // The pointer may have moved the tooltip since the last key press: continue from what is shown.
    const hovered = this.netWorthChart?.chart?.tooltip?.getActiveElements?.()[0]?.index;
    const from = hovered ?? (this.focusedPointIndex < 0 ? last : this.focusedPointIndex);
    const step = event.key === 'ArrowLeft' ? -1 : 1;
    this.showChartPoint(Math.min(last, Math.max(0, from + step)));
  }

  onChartBlur(): void {
    this.focusedPointIndex = -1;
    this.focusedPointText.set('');
    const chart = this.netWorthChart?.chart;
    if (!chart) return;
    chart.setActiveElements([]);
    chart.tooltip?.setActiveElements([], { x: 0, y: 0 });
    chart.update('none');
  }

  private showChartPoint(index: number): void {
    const chart = this.netWorthChart?.chart;
    if (!chart || index < 0) return;
    this.focusedPointIndex = index;
    const active = [{ datasetIndex: 0, index }, { datasetIndex: 1, index }];
    const element = chart.getDatasetMeta?.(0)?.data?.[index];
    chart.setActiveElements(active);
    chart.tooltip?.setActiveElements(active, { x: element?.x ?? 0, y: element?.y ?? 0 });
    chart.update('none');
    const point = this.chartPoints()[index];
    if (!point) return;
    this.focusedPointText.set(this.pointSummary(point));
  }

  private pointSummary(point: NetworthPoint): string {
    const { total, holdings, cash, futures } = this.seriesValues(point);
    return (
      `${this.pointDate(point)} · 帳戶總值 ${this.money(total)} · 持股淨值 ${this.money(holdings)} · 現金 ${this.money(cash)}` +
      (futures !== 0 ? ` · 期貨權益 ${this.money(futures)}` : '')
    );
  }

  private pointDate(point: NetworthPoint): string {
    return point.date.slice(0, 10).replaceAll('-', '/');
  }

  private readonly networthCache = new Map<PortfolioRange, NetworthPoint[]>();
  private readonly prefetchOrder: PortfolioRange[] = ['1M', '3M', 'YTD', '5Y'];

  ngOnInit(): void {
    this.loading.set(true);
    this.reloadSummary();
    this.loadExDividends();
    this.loadPendingDividends();
    this.loadNetworthHistory();

    combineLatest([this.appearance.dark$, this.appearance.gainLoss$])
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => this.refreshChartTheme());

    this.portfolioService.cashLedgerChanged$
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => {
        this.networthCache.clear();
        this.reloadSummary();
        this.loadPendingDividends();
        this.loadNetworthHistory();
      });
  }

  selectRange(value: string): void {
    const range = value as PortfolioRange;
    this.range.set(range);
    const cached = this.networthCache.get(range);
    if (cached) {
      this.rawPoints.set(cached);
      this.chartPoints.set(carryHoldings(cached));
      this.rebuildChart();
      return;
    }
    this.loadNetworthHistory();
  }

  toggleXirrIncomplete(): void {
    this.xirrIncompleteOpen.update(open => !open);
  }

  toggleXirrNote(): void {
    this.xirrNoteOpen.update(open => !open);
  }

  togglePeriodPnlIncomplete(): void {
    this.periodPnlIncompleteOpen.update(open => !open);
  }

  selectMarketFilter(value: string): void {
    this.marketFilter.set(value as 'ALL' | MarketCode);
    this.expandedHoldingKey.set(null);
  }

  toggleHoldingExpand(holding: StockHolding): void {
    const key = this.holdingTrackKey(holding);
    this.expandedHoldingKey.set(this.expandedHoldingKey() === key ? null : key);
  }

  isHoldingExpanded(holding: StockHolding): boolean {
    return this.expandedHoldingKey() === this.holdingTrackKey(holding);
  }

  holdingTrackKey(holding: StockHolding): string {
    return holdingKey(holding);
  }

  groupHoldingsByMarket(
    holdings: StockHolding[],
    sortBy?: 'unrealized_pnl' | 'market_value',
    direction: 'asc' | 'desc' = 'asc',
  ): { market: MarketCode; holdings: StockHolding[] }[] {
    const order: MarketCode[] = ['TW', 'US', 'LSE'];

    return order
      .map(market => {
        const rows = holdings.filter(holding => holding.market === market);
        if (sortBy) {
          rows.sort((a, b) => {
            const left = Number(a[sortBy] ?? 0);
            const right = Number(b[sortBy] ?? 0);
            return direction === 'asc' ? left - right : right - left;
          });
        }
        return { market, holdings: rows };
      })
      .filter(group => group.holdings.length > 0);
  }

  holdingAbbr(holding: StockHolding): string {
    return holdingAbbr(holding.symbol, holding.name);
  }

  /** Allocation colour of the holding, or the muted token when it falls into 其他. */
  holdingToken(holding: StockHolding): string {
    return this.allocationTokens().get(`${holding.market}:${holding.symbol}`) ?? '--app-text-muted';
  }

  /** True when the holding's fill needs dark initials in light mode. */
  holdingInkDark(holding: StockHolding): boolean {
    return abbrInk(this.holdingToken(holding)) === 'dark';
  }

  /** `台股 · 4 檔 · $2,612,900` */
  groupHeader(group: { market: MarketCode; holdings: StockHolding[] }): string {
    const total = group.holdings.reduce((sum, h) => sum + (Number(h.market_value) || 0), 0);
    return `${MARKET_LABELS[group.market]} · ${group.holdings.length} 檔 · ${this.money(total)}`;
  }

  fxTooltip(holding: StockHolding): string | null {
    if (
      holding.market === 'TW'
      || holding.live_fx_rate_to_twd == null
      || holding.native_currency == null
    ) return null;
    const label = holding.native_currency === 'GBp' ? 'GBP' : holding.native_currency;
    return `Revalued at 1 ${label} = ${holding.live_fx_rate_to_twd} TWD`;
  }

  marketValueDisplay(holding: StockHolding): string {
    if (holding.market !== 'TW' && holding.live_fx_rate_to_twd == null) return '—';
    return this.money(holding.market_value);
  }

  loadSummary(): void {
    this.loading.set(true);
    this.futuresRefresh.update(n => n + 1);
    this.startQuoteRefresh();
  }

  private startQuoteRefresh(): void {
    const generation = ++this.quoteRefreshGeneration;
    this.quoteRefreshFailed.set(false);
    this.portfolioService.refreshQuotes().subscribe({
      next: (response) => {
        if (this.quoteRefreshGeneration !== generation) return;
        this.quoteRefreshFailed.set(false);
        if (response?.refresh_scheduled) {
          this.pollRecalcStatus(generation);
          return;
        }
        this.reloadSummary(true);
      },
      error: (err) => {
        if (err?.status === 409) {
          if (this.quoteRefreshGeneration === generation) {
            this.toasts.error('另一筆重算進行中，稍候再試');
          }
        } else if (err?.status !== 204) {
          console.error('refreshQuotes failed', err);
          if (this.quoteRefreshGeneration === generation) {
            this.quoteRefreshFailed.set(true);
          }
        }
        if (this.quoteRefreshGeneration === generation) {
          this.reloadSummary(false);
        }
      },
    });
  }

  /** Trend sign of the 預估含息損益 value as printed ($0 is neither up nor down). */
  protected estimatedSign(totals: { estimated_pnl_with_dividends?: Amount; currency?: string | null }): number {
    const value = totals.estimated_pnl_with_dividends;
    return displayedSign(value, this.money(value, totals.currency, 'change'));
  }

  /** Trend sign of the XIRR value as printed (a ratio, shown as a percentage). */
  protected xirrSign(xirr: number | null | undefined): number {
    return xirr == null ? 0 : displayedSign(xirr, this.pct(xirr * 100));
  }

  /** Trend sign of a holding's 預估含息損益 as printed (a body that rounds to zero is unsigned). */
  protected holdingEstimateSign(holding: StockHolding): number {
    const value = this.holdingEstimate(holding);
    return displayedSign(value, this.money(value, this.holdingCurrency(holding), 'change'));
  }

  /** Trend sign of a TW holding's 未實現價差 as printed. */
  protected holdingPriceSign(holding: StockHolding): number {
    return displayedSign(holding.unrealized_pnl, this.money(holding.unrealized_pnl, 'TWD', 'change'));
  }

  /** Printed value and trend sign of a foreign holding's 未實現價差 (a printed zero is unsigned and uncoloured). */
  protected foreignUnrealizedDisplay(holding: StockHolding): { text: string; sign: -1 | 0 | 1 } {
    const text = formatNativeAmount(holding.unrealized_pnl_native, holding.native_currency);
    return { text, sign: displayedSign(holding.unrealized_pnl_native, text) };
  }

  /** Printed value and trend sign of a holding's per-share day change (a printed 0.00 is unsigned and uncoloured). */
  /**
   * The day change of a holdings row: the per-share amount and the percent, each with the sign of what it prints.
   * Wide screens show both in the amount's colour; phones show the percent alone, in its own colour (#162).
   */
  protected holdingDayChange(holding: StockHolding): { text: string; sign: -1 | 0 | 1; pct: string; pctSign: -1 | 0 | 1 } {
    const text = formatNumber(holding.day_change_amount, { sign: 'change' });
    const pct = formatPct(holding.day_change_percent, { sign: 'change' });
    return {
      text,
      sign: displayedSign(holding.day_change_amount, text),
      pct,
      pctSign: displayedSign(holding.day_change_percent, pct),
    };
  }

  /** Market-filtered totals stay in the market's native currency and carry an ISO code: they get the lower clamp. */
  protected isForeignTotals(totals: { currency?: string | null }): boolean {
    return !isTwdCurrency(totals.currency);
  }

  money(value: Amount, currency?: string | null, sign?: 'change'): string {
    return formatMoney(value, { currency, sign });
  }

  /** `YYYY-MM-DD` → `MM/DD` (the 期貨權益 stale mark). */
  protected monthDay(date: string): string {
    return `${date.slice(5, 7)}/${date.slice(8, 10)}`;
  }

  pct(value: Amount, sign?: 'change'): string {
    return formatPct(value, { sign });
  }

  /**
   * The collapsed row's price as shown below 760 px: the currency's symbol and the number, no ISO code (#162).
   * It is hidden from assistive technology; the row's name keeps the full form (number and code) in hidden text.
   */
  protected phonePrice(holding: StockHolding): string {
    return formatNativeAmountShort(holding.native_close, holding.native_currency);
  }

  /**
   * The collapsed row's PnL amount as shown below 760 px: `money`'s sign, grouping and decimals with the currency's
   * symbol instead of the ISO code (#162). Equal to `money`'s text for a home-currency holding and for a currency
   * without a symbol; where it differs, the row's name keeps the full form in hidden text, as for the price.
   */
  protected phonePnl(holding: StockHolding): string {
    return formatMoneyShort(this.holdingEstimate(holding), { currency: this.holdingCurrency(holding), sign: 'change' });
  }

  nativeMarketValue(holding: StockHolding): number | null {
    const qty = Number(holding.total_quantity ?? 0);
    const close = Number(holding.native_close ?? 0);
    if (!qty || !close) return null;
    return qty * close;
  }

  nativeFromTwd(twdValue: number | string | null | undefined, holding: StockHolding): number | null {
    if (twdValue == null || twdValue === '') return null;
    const v = Number(twdValue);
    if (!Number.isFinite(v)) return null;
    if (holding.market === 'TW') return v;
    const fx = Number(holding.live_fx_rate_to_twd ?? 0);
    if (fx <= 0) return null;
    const base = v / fx;
    return holding.native_currency === 'GBp' ? base * 100 : base;
  }

  selectedXirr(source: PortfolioSummary | StockHolding): number | null | undefined {
    const isSummary = 'holdings' in source;

    switch (this.range()) {
      case '1M':
        return isSummary ? source.portfolio_xirr_1m : source.xirr_1m;
      case '3M':
        return isSummary ? source.portfolio_xirr_3m : source.xirr_3m;
      case 'YTD':
        return isSummary ? source.portfolio_xirr_ytd : source.xirr_ytd;
      case '1Y':
        return isSummary ? source.portfolio_xirr_1y : source.xirr_1y;
      case '5Y':
        return isSummary ? source.portfolio_xirr : source.xirr;
    }
  }

  selectedReturn(source: PortfolioSummary | StockHolding): { value: number | null | undefined; annualised: boolean } {
    const isSummary = 'holdings' in source;

    switch (this.range()) {
      case '1M':
        return { value: isSummary ? source.portfolio_period_return_1m : source.period_return_1m, annualised: false };
      case '3M':
        return { value: isSummary ? source.portfolio_period_return_3m : source.period_return_3m, annualised: false };
      case 'YTD':
        return { value: isSummary ? source.portfolio_period_return_ytd : source.period_return_ytd, annualised: false };
      case '1Y':
        return { value: isSummary ? source.portfolio_xirr_1y : source.xirr_1y, annualised: true };
      case '5Y':
        return { value: isSummary ? source.portfolio_xirr : source.xirr, annualised: true };
    }
  }

  private pollRecalcStatus(generation: number): void {
    let completed = false;
    interval(1000)
      .pipe(
        switchMap(() => this.portfolioService.getRecalcStatus()),
        takeWhile(status => !['completed', 'partial', 'failed'].includes(status.quote_refresh?.state ?? status.state), true),
        takeUntil(timer(30000)),
        takeUntilDestroyed(this.destroyRef),
        finalize(() => {
          if (this.quoteRefreshGeneration === generation) {
            this.reloadSummary(completed);
          }
        }),
      )
      .subscribe({
        next: (status) => {
          const state = status.quote_refresh?.state ?? status.state;
          if (state === 'completed') {
            completed = true;
          } else if (state === 'failed' && this.quoteRefreshGeneration === generation) {
            this.quoteRefreshFailed.set(true);
          }
        },
        error: (err) => {
          console.error('getRecalcStatus failed', err);
          if (this.quoteRefreshGeneration === generation) {
            this.quoteRefreshFailed.set(true);
          }
        },
      });
  }

  reloadSummary(fromQuoteRefresh = false): void {
    const generation = ++this.summaryGeneration;
    this.summaryRetrying.set(true);
    this.portfolioService.getSummary().subscribe({
      next: (data) => {
        if (this.summaryGeneration !== generation) return;
        this.summary.set(data);
        this.summaryFailed.set(false);
        // A filter on a market the new summary no longer holds would leave the toggle without a selection.
        const filter = this.marketFilter();
        if (filter !== 'ALL' && !this.availableMarkets().includes(filter)) this.selectMarketFilter('ALL');
        this.summaryReadAt.set(this.clock().toISOString());
        this.summaryFromQuoteRefresh.set(fromQuoteRefresh);
        this.summaryRetrying.set(false);
        this.loading.set(false);
      },
      error: (err) => {
        console.error('Failed to load portfolio summary', err);
        if (this.summaryGeneration !== generation) return;
        this.summaryFailed.set(true);
        this.summaryRetrying.set(false);
        this.loading.set(false);
      },
    });
  }

  private loadPendingDividends(): void {
    this.pendingDividendsLoad?.unsubscribe();
    const dividends = allDividendPages(offset =>
      this.portfolioService.getDividends({ limit: 100, offset, sort: 'ex_dividend_date:desc' }),
    ).pipe(catchError(() => of(null)));
    const names = this.portfolioService.getSymbolNames().pipe(catchError(() => of(null)));
    this.pendingDividendsLoad = forkJoin([dividends, names])
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(([rows, map]) =>
        this.pendingDividends.set(rows && map ? pendingRows(rows, d => map[d.symbol] ?? d.symbol) : null),
      );
  }

  private loadExDividends(): void {
    this.portfolioService.getUpcomingExDividends().subscribe({
      next: (data) => this.upcomingExDividends.set(data),
      error: () => this.upcomingExDividends.set([]),
    });
  }

  private loadNetworthHistory(): void {
    const range = this.range();
    const cached = this.networthCache.get(range);
    if (cached) {
      this.rawPoints.set(cached);
      this.chartPoints.set(carryHoldings(cached));
      this.rebuildChart();
      this.prefetchRemainingRanges(range);
      return;
    }
    const { from, interval: historyInterval } = this.rangeQuery(range);
    this.portfolioService.getNetworthHistory(from, undefined, historyInterval).subscribe({
      next: (points) => {
        this.networthCache.set(range, points);
        if (this.range() === range) {
          this.rawPoints.set(points);
          this.chartPoints.set(carryHoldings(points));
          this.rebuildChart();
        }
        this.prefetchRemainingRanges(range);
      },
      error: (err) => {
        console.error('Failed to load net-worth history', err);
        if (this.range() === range) {
          this.rawPoints.set([]);
          this.chartPoints.set([]);
          this.rebuildChart();
        }
      },
    });
  }

  private prefetchRemainingRanges(active: PortfolioRange): void {
    const targets = this.prefetchOrder.filter(r => r !== active && !this.networthCache.has(r));
    if (targets.length === 0) return;
    setTimeout(() => {
      for (const range of targets) {
        if (this.networthCache.has(range)) continue;
        const { from, interval: historyInterval } = this.rangeQuery(range);
        this.portfolioService.getNetworthHistory(from, undefined, historyInterval).subscribe({
          next: (points) => this.networthCache.set(range, points),
          error: () => {},
        });
      }
    }, 1500);
  }

  private rangeQuery(range: PortfolioRange): { from: string; interval: 'day' | 'week' | 'month' } {
    const today = new Date(`${todayTaipei()}T00:00:00Z`);
    const from = new Date(today);
    let historyInterval: 'day' | 'week' | 'month' = 'day';

    if (range === '1M') {
      from.setUTCMonth(today.getUTCMonth() - 1);
    } else if (range === '3M') {
      from.setUTCMonth(today.getUTCMonth() - 3);
      historyInterval = 'week';
    } else if (range === 'YTD') {
      from.setUTCMonth(0, 1);
      historyInterval = 'week';
    } else if (range === '1Y') {
      from.setUTCFullYear(today.getUTCFullYear() - 1);
      historyInterval = 'week';
    } else {
      from.setUTCFullYear(today.getUTCFullYear() - 5);
      historyInterval = 'month';
    }

    return { from: this.formatDateOnly(from), interval: historyInterval };
  }

  private formatDateOnly(date: Date): string {
    const yyyy = date.getUTCFullYear();
    const mm = `${date.getUTCMonth() + 1}`.padStart(2, '0');
    const dd = `${date.getUTCDate()}`.padStart(2, '0');
    return `${yyyy}-${mm}-${dd}`;
  }

  private refreshChartTheme(): void {
    this.rebuildChart();
    // OnPush: subscription callback runs outside Angular's input-binding cycle, so
    // markForCheck() ensures the new chartData/chartOptions reach <p-chart>'s setter
    // (which reinits Chart.js with new colours) instead of only redrawing old config.
    this.cdr.markForCheck();
    this.netWorthChart?.chart?.update?.('none');
  }

  private rebuildChart(): void {
    this.focusedPointIndex = -1;
    const points = this.chartPoints();
    const up = this.trendUp();
    const stockLine = this.cssVar(up ? '--app-trend-positive' : '--app-trend-negative');
    const stockFill = this.cssVar(up ? '--app-trend-positive-soft' : '--app-trend-negative-soft');
    const cashLine = this.cssVar('--app-accent');
    const cashFill = this.cssVar('--app-accent-soft');

    this.chartData = {
      labels: points.map(point => this.formatChartLabel(point.date)),
      datasets: [
        {
          label: '帳戶總值',
          data: points.map(point => this.totalAssetsValue(point)),
          borderColor: cashLine,
          backgroundColor: cashFill,
          borderWidth: 2.5,
          tension: 0.35,
          fill: '+1',
          pointRadius: 0,
          pointHoverRadius: 4,
        },
        {
          label: '持股淨值',
          data: points.map(point => this.numberFrom(point.total_market_value)),
          borderColor: stockLine,
          backgroundColor: stockFill,
          borderWidth: 2.5,
          tension: 0.35,
          fill: true,
          pointRadius: 0,
          pointHoverRadius: 4,
        },
      ],
    };
    this.chartOptions = this.buildChartOptions();
  }

  private seriesValues(point: NetworthPoint): ChartSeriesValues {
    const total = this.totalAssetsValue(point);
    const holdings = this.numberFrom(point.total_market_value);
    const futures = this.numberFrom(point.futures_equity_twd);
    return { total, holdings, cash: Math.max(0, total - holdings - futures), futures };
  }

  private chartValues(): number[] {
    return this.chartPoints().map(point => this.totalAssetsValue(point));
  }

  private totalAssetsValue(point: NetworthPoint): number {
    return assetsTotal(point);
  }

  private numberFrom(value: number | string | null | undefined): number {
    return Number(value || 0);
  }

  private buildChartOptions(): any {
    const muted = this.cssVar('--app-text-muted');
    const grid = document.documentElement.classList.contains('app-dark-mode')
      ? 'rgba(255,255,255,0.08)'
      : '#e6eaf0';

    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'index', intersect: false, axis: 'x' },
      hover: { mode: 'index', intersect: false, axis: 'x' },
      plugins: {
        legend: { display: false },
        tooltip: {
          mode: 'index',
          intersect: false,
          axis: 'x',
          callbacks: {
            title: (items: any[]) => {
              const point = this.chartPoints()[items[0]?.dataIndex];
              return point ? this.pointDate(point) : '';
            },
            label: (ctx: any) => `${ctx.dataset?.label ?? ''} ${this.money(ctx.parsed?.y ?? 0)}`,
            afterBody: (items: any[]) => {
              const point = this.chartPoints()[items[0]?.dataIndex];
              if (!point) return '';
              const { cash, futures } = this.seriesValues(point);
              const cashLine = `現金 ${this.money(cash)}`;
              return futures !== 0 ? [cashLine, `期貨權益 ${this.money(futures)}`] : cashLine;
            },
          },
        },
      },
      scales: {
        x: {
          grid: { display: false },
          ticks: { color: muted, font: { size: 11 } },
        },
        y: {
          stacked: false,
          grid: { color: grid },
          ticks: {
            color: muted,
            font: { size: 11 },
            callback: (value: number, _index: number, ticks: { value: number }[]) => millionsTick(Number(value), ticks),
          },
        },
      },
    };
  }

  private cssVar(name: string): string {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  private formatChartLabel(date: string): string {
    const parsed = new Date(date);
    if (Number.isNaN(parsed.getTime())) return date;
    const mm = (parsed.getMonth() + 1).toString().padStart(2, '0');
    if (this.range() === '5Y') return `${parsed.getFullYear()}/${mm}`;
    return `${parsed.getMonth() + 1}/${parsed.getDate().toString().padStart(2, '0')}`;
  }
}
