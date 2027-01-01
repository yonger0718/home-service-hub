import { todayTaipeiForPicker } from '../../../utils/taipei-date';
import { Component, OnDestroy, OnInit, computed, inject, signal, ViewChild, ChangeDetectionStrategy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterLink } from '@angular/router';
import { HttpErrorResponse } from '@angular/common/http';
import { Subscription, catchError, finalize, map, of } from 'rxjs';
import { PortfolioService } from '../../../services/portfolio.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { injectToasts } from '../../../services/toast.service';
import { guardedRetry } from '../../../services/toast-retry';
import { BROKER_LABELS, Broker, MarketCode, Transaction, TransactionType, TransactionQuery, brokerLabel } from '../../../models/portfolio.model';

const BROKER_LABELS_MAP = BROKER_LABELS;
import { DialogModule } from 'primeng/dialog';
import { FormsModule } from '@angular/forms';
import { InputTextModule } from 'primeng/inputtext';
import { InputNumberModule } from 'primeng/inputnumber';
import { SelectButtonModule } from 'primeng/selectbutton';
import { SelectModule } from 'primeng/select';
import { DatePickerModule } from 'primeng/datepicker';
import { CheckboxModule } from 'primeng/checkbox';
import { PaginatorModule, PaginatorState } from 'primeng/paginator';
import { ConfirmationService, MenuItem } from 'primeng/api';
import { ConfirmDialogModule } from 'primeng/confirmdialog';
import { MenuModule } from 'primeng/menu';
import { Menu } from 'primeng/menu';
import { BtnComponent } from '../../ui/btn/btn';
import { SegToggleComponent, SegToggleOption } from '../../ui/seg-toggle/seg-toggle';
import { TimelineComponent, TimelineRow } from '../../ui/timeline/timeline';
import { PageHeaderComponent, PageMenuItem } from '../../shell/page-header/page-header';
import { FilterBarComponent, FilterChip } from '../../ui/filter-bar/filter-bar';
import { displayedSign, formatMoney } from '../../ui/format';
import { allPages } from '../paging';
import { periodLabel } from '../period';
import { TradeTotals, feeShareLabel, monthHeading, tradeTotals } from './transaction-math';
import { transactionRow } from './transaction-rows';

const SORT_OPTIONS = [
  { value: 'trade_date:desc', label: '日期 新→舊' },
  { value: 'trade_date:asc', label: '日期 舊→新' },
  { value: 'symbol:asc', label: '代碼 A→Z' },
  { value: 'symbol:desc', label: '代碼 Z→A' },
];

const MARKET_OPTIONS: { label: MarketCode; value: MarketCode }[] = [
  { label: 'TW', value: 'TW' },
  { label: 'US', value: 'US' },
  { label: 'LSE', value: 'LSE' },
];

const DEFAULT_CURRENCY_BY_MARKET: Record<Exclude<MarketCode, 'TW'>, string> = {
  US: 'USD',
  LSE: 'GBP',
};

@Component({
  selector: 'app-portfolio-transactions',
  imports: [
    PageHeaderComponent, RouterLink,
    CommonModule, DialogModule, FormsModule,
    InputTextModule, InputNumberModule, SelectButtonModule, SelectModule,
    DatePickerModule, PaginatorModule, CheckboxModule,
    ConfirmDialogModule, MenuModule,
    BtnComponent, SegToggleComponent, TimelineComponent, FilterBarComponent,
  ],
  providers: [ConfirmationService],
  templateUrl: './transaction-list.html',
  styleUrls: ['./transaction-list.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class PortfolioTransactionListComponent implements OnInit, OnDestroy {
  readonly defaultCalendarDate = todayTaipeiForPicker();
  private portfolioService = inject(PortfolioService);
  private confirmationService = inject(ConfirmationService);
  private readonly toasts = injectToasts();
  private layoutMode = inject(LayoutModeService);

  @ViewChild('menu') menu!: Menu;
  menuItems: MenuItem[] = [];

  transactions = signal<Transaction[]>([]);
  total = signal<number>(0);
  loading = signal<boolean>(false);
  /** Bumped each time the edit dialog opens; a late answer (or 重試) closes it only if it is still the one it was sent from. */
  private dialogSession = 0;
  private deleting = false;
  private saving = false;
  showDialog = signal<boolean>(false);
  isEdit = signal<boolean>(false);

  symbolNames = signal<Record<string, string>>({});
  searchInput = signal<string>('');
  dateRange: Date[] | null = null;

  query = signal<TransactionQuery>({ offset: 0, limit: 25, sort: 'trade_date:desc' });
  readonly headerSubtitle = computed(() => `${periodLabel(this.query())} · 共 ${this.total()} 筆`);

  /** Filter-wide card figures (all rows of the active filter, not the list page); null while loading or after a failure. */
  readonly summary = signal<TradeTotals | null>(null);
  readonly summaryFailed = signal(false);
  readonly summaryCapped = signal(false);
  /** Every row of the active filter from the summary load; null while it runs or after it failed. */
  readonly summaryRows = signal<Transaction[] | null>(null);
  /** Server-side realized P&L for the filter minus `side`; null while loading or when the call failed. */
  readonly realized = signal<number | null>(null);
  /** One line under the cards: rows the TWD sums leave out, and the 5 000-row cap. */
  readonly summaryNote = computed(() => {
    const parts: string[] = [];
    const withoutFx = this.summary()?.foreignWithoutFx ?? 0;
    if (withoutFx > 0) parts.push(`不含外幣 ${withoutFx} 筆`);
    if (this.summaryCapped()) parts.push('⋯ 僅載入前 5,000 筆');
    return parts.join(' · ');
  });
  readonly isPhone = computed(() => this.layoutMode.mode() === 'phone');
  /** Phones: 匯入 CSV and 期貨明細 leave the header row for the ⋯ menu. */
  readonly phoneMenu: PageMenuItem[] = [
    { label: '匯入 CSV', icon: 'pi-upload', routerLink: '/portfolio/import' },
    { label: '期貨明細', icon: 'pi-chart-line', routerLink: '/portfolio/futures' },
  ];
  protected readonly feeShareLabel = feeShareLabel;
  readonly sortOptions = SORT_OPTIONS;
  readonly sideFilterOptions: SegToggleOption[] = [
    { label: '全部', value: 'ALL' },
    { label: '買進', value: 'BUY' },
    { label: '賣出', value: 'SELL' },
  ];
  readonly availableBrokers = signal<Broker[]>([]);
  readonly brokerFilterOptions = computed<SegToggleOption[]>(() => {
    const brokers = this.availableBrokers();
    if (brokers.length === 0) return [];
    return [
      { label: '全部', value: 'ALL' },
      ...brokers.map(broker => ({ label: this.brokerLabel(broker), value: broker })),
    ];
  });
  selectedBroker = signal<'ALL' | Broker>('ALL');

  /** Active secondary filters only (date range, broker); search, side and sort never become chips. */
  readonly filterChips = computed<FilterChip[]>(() => {
    const chips: FilterChip[] = [];
    const { date_from, date_to } = this.query();
    if (date_from || date_to) {
      chips.push({ key: 'date', label: `日期：${date_from ?? '…'} – ${date_to ?? '…'}` });
    }
    const broker = this.selectedBroker();
    if (broker !== 'ALL') {
      chips.push({ key: 'broker', label: `券商：${brokerLabel(broker)}` });
    }
    return chips;
  });

  private brokerLabel(broker: Broker): string {
    return brokerLabel(broker);
  }
  readonly rowsPerPageOptions = [25, 50, 100];
  readonly marketOptions = MARKET_OPTIONS;
  readonly fxSubmitAttempted = signal(false);

  /** The rows keep the wide columns but not the symbol square (two digits of the code told the reader nothing). */
  readonly timelineRows = computed<TimelineRow[]>(() =>
    this.transactions().map(t => ({ ...transactionRow(t, this.symbolDisplay(t)), square: undefined, rich: true })),
  );
  /**
   * Month heading text: the month's totals within the active filter (every row the summary loaded), falling back
   * to the list page while that load runs or after it failed. The timeline never sums formatted strings.
   */
  readonly monthHeadingFor = (key: string): string => monthHeading(key, this.summaryRows() ?? this.transactions());

  private filterDebounce: ReturnType<typeof setTimeout> | null = null;
  private fetchSeq = 0;
  private summarySeq = 0;
  private listSub?: Subscription;
  private summarySub?: Subscription;
  private realizedSub?: Subscription;

  newTransaction: Partial<Transaction> = {
    type: TransactionType.BUY,
    market: 'TW',
    quantity: 0,
    price: 0,
    fee: 0,
    tax: 0,
  };

  transactionTypes = [
    { label: '買進', value: TransactionType.BUY },
    { label: '賣出', value: TransactionType.SELL },
  ];

  ngOnInit() {
    this.portfolioService.getSymbolNames().subscribe(map => this.symbolNames.set(map));
    this.portfolioService.getTransactionBrokers().subscribe(brokers => this.availableBrokers.set(brokers));
    this.reload();
  }

  ngOnDestroy() {
    if (this.filterDebounce) clearTimeout(this.filterDebounce);
    this.listSub?.unsubscribe();
    this.summarySub?.unsubscribe();
    this.realizedSub?.unsubscribe();
  }

  fetch() {
    const seq = ++this.fetchSeq;
    this.loading.set(true);
    this.listSub?.unsubscribe();
    this.listSub = this.portfolioService.getTransactions(this.query()).subscribe({
      next: paged => {
        if (seq !== this.fetchSeq) return;
        this.transactions.set(paged.items);
        this.total.set(paged.total);
        this.loading.set(false);
      },
      error: () => {
        if (seq !== this.fetchSeq) return;
        this.loading.set(false);
        this.toasts.error('查詢失敗，請檢查篩選條件');
      },
    });
  }

  /**
   * Cards for every row of the active filter. Each stream fails on its own: a summary failure hides the cards,
   * a realized failure (e.g. 422 for a row without fx) only blanks 已實現損益. An older load is cancelled (no further
   * pages) and any response from it is dropped.
   */
  loadSummary() {
    this.summarySub?.unsubscribe();
    this.realizedSub?.unsubscribe();
    const seq = ++this.summarySeq;
    const { symbol, date_from, date_to, side, broker, sort } = this.query();
    this.summary.set(null);
    this.summaryRows.set(null);
    this.summaryFailed.set(false);
    this.summaryCapped.set(false);
    this.realized.set(null);
    this.summarySub = allPages(offset => this.portfolioService.getTransactions({ symbol, date_from, date_to, side, broker, sort, limit: 100, offset }))
      .pipe(catchError(() => of(null)))
      .subscribe(result => {
        if (seq !== this.summarySeq) return;
        if (!result) {
          this.summaryFailed.set(true);
          return;
        }
        this.summary.set(tradeTotals(result.items));
        this.summaryRows.set(result.items);
        this.summaryCapped.set(result.capped);
      });
    this.realizedSub = this.portfolioService.getRealizedPnl({ symbol, date_from, date_to, broker, limit: 1 })
      .pipe(
        map(paged => Number(paged.summary.filter_scope_total)),
        map(value => (Number.isFinite(value) ? value : null)),
        catchError(() => of(null)),
      )
      .subscribe(value => {
        if (seq === this.summarySeq) this.realized.set(value);
      });
  }

  /** The list page and the cards; used whenever the filter or the data changes (a page or sort change only fetches). */
  private reload() {
    this.fetch();
    this.loadSummary();
  }

  private updateFilters(patch: Partial<TransactionQuery>, debounce = false) {
    this.query.set({ ...this.query(), ...patch, offset: 0 });
    if (this.filterDebounce) clearTimeout(this.filterDebounce);
    if (debounce) {
      this.filterDebounce = setTimeout(() => this.reload(), 300);
    } else {
      this.reload();
    }
  }

  onSearchInput(value: string) {
    this.searchInput.set(value ?? '');
    const trimmed = (value ?? '').trim();
    const symbol = this.resolveSymbol(trimmed);
    this.updateFilters({ symbol: symbol || null }, true);
  }

  private resolveSymbol(input: string): string | null {
    if (!input) return null;
    if (/^[0-9A-Za-z.]+$/.test(input)) return input.toUpperCase();
    const map = this.symbolNames();
    for (const [ticker, name] of Object.entries(map)) {
      if (name === input) return ticker;
    }
    const matches = Object.entries(map).filter(([, name]) => name?.includes(input));
    return matches.length === 1 ? matches[0][0] : null;
  }

  onDateRangeChange(range: Date[] | null) {
    if (!range || range.length === 0) {
      this.updateFilters({ date_from: null, date_to: null });
      return;
    }
    if (range.length === 2 && range[0] && range[1]) {
      this.updateFilters({
        date_from: this.toIsoDate(range[0]),
        date_to: this.toIsoDate(range[1]),
      });
    }
  }

  onSideChange(side: 'BUY' | 'SELL' | null) {
    this.updateFilters({ side: side ?? null });
  }

  onSideFilterChange(side: string) {
    this.onSideChange(side === 'ALL' ? null : side as 'BUY' | 'SELL');
  }

  onBrokerFilterChange(value: string) {
    const broker = value === 'ALL' ? null : (value as Broker);
    this.selectedBroker.set(value === 'ALL' ? 'ALL' : (value as Broker));
    this.updateFilters({ broker });
  }

  /** Sorting does not change the totals, so the cards stay; a pending search debounce still reloads them. */
  onSortChange(sort: string) {
    this.query.set({ ...this.query(), sort, offset: 0 });
    this.fetch();
  }

  onPageChange(event: PaginatorState) {
    const offset = event.first ?? 0;
    const limit = event.rows ?? 25;
    this.query.set({ ...this.query(), offset, limit });
    this.fetch();
  }

  clearFilters() {
    this.searchInput.set('');
    this.dateRange = null;
    this.selectedBroker.set('ALL');
    this.query.set({ offset: 0, limit: this.query().limit ?? 25, sort: 'trade_date:desc' });
    this.updateFilters({});
  }

  removeFilter(key: string) {
    if (key === 'date') {
      this.dateRange = null;
      this.onDateRangeChange(null);
    } else if (key === 'broker') {
      this.onBrokerFilterChange('ALL');
    }
  }

  /** 重設: clears only the active secondary filters, so nothing set means no reload. */
  resetSecondaryFilters() {
    for (const { key } of this.filterChips()) this.removeFilter(key);
  }

  private toIsoDate(d: Date | string): string {
    if (typeof d === 'string') return d.slice(0, 10);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  symbolDisplay(t: Transaction): string {
    // Skip placeholder names where the transaction's stored name is just
    // the ticker repeated (legacy import artefact) — fall through to the
    // symbol_map dictionary instead.
    const stored = t.name && t.name !== t.symbol ? t.name : null;
    return stored || this.symbolNames()[t.symbol] || t.symbol;
  }

  onRowAction(action: { id: string | number; event: MouseEvent }) {
    const record = this.transactions().find(row => row.id === action.id);
    if (record) this.showMenu(action.event, record);
  }

  showMenu(event: MouseEvent, transaction: Transaction) {
    this.menuItems = [
      { label: '編輯', icon: 'pi pi-pencil', command: () => this.editTransaction(transaction) },
      { separator: true },
      { label: '刪除', icon: 'pi pi-trash', styleClass: 'text-danger', command: () => this.deleteTransaction(transaction) },
    ];
    this.menu.toggle(event);
  }

  openNew() {
    this.isEdit.set(false);
    this.fxSubmitAttempted.set(false);
    this.newTransaction = {
      type: TransactionType.BUY,
      market: 'TW',
      quantity: 0,
      price: 0,
      fee: 0,
      tax: 0,
      broker: 'TW_CATHAY',
    };
    this.dialogSession++;
    this.showDialog.set(true);
  }

  editTransaction(transaction: Transaction) {
    this.isEdit.set(true);
    this.fxSubmitAttempted.set(false);
    this.newTransaction = {
      ...transaction,
      market: transaction.market ?? 'TW',
      trade_date: transaction.trade_date ? new Date(transaction.trade_date) : undefined,
    };
    this.dialogSession++;
    this.showDialog.set(true);
  }

  deleteTransaction(transaction: Transaction) {
    this.confirmationService.confirm({
      message: `確定要刪除 ${transaction.symbol} 的這筆交易紀錄嗎？`,
      header: '確認刪除',
      icon: 'pi pi-exclamation-triangle',
      accept: () => this.sendDelete(transaction),
    });
  }

  private sendDelete(transaction: Transaction): void {
    this.deleting = true;
    this.portfolioService.deleteTransaction(transaction.id).pipe(finalize(() => (this.deleting = false))).subscribe({
      next: () => this.deleted(),
      error: err => {
        // A 404 means the record is already gone (an earlier attempt committed, or it was deleted elsewhere): done.
        if (err instanceof HttpErrorResponse && err.status === 404) {
          this.deleted();
          return;
        }
        const text = '刪除失敗，請稍後再試';
        this.toasts.error(text, {
          retry: guardedRetry(err, this.toasts, text, () => this.deleting, () => this.sendDelete(transaction)),
        });
      },
    });
  }

  private deleted(): void {
    const nextTotal = Math.max(this.total() - 1, 0);
    const limit = this.query().limit ?? 25;
    const maxOffset = nextTotal > 0
      ? Math.floor((nextTotal - 1) / limit) * limit
      : 0;
    this.query.set({
      ...this.query(),
      offset: Math.min(this.query().offset ?? 0, maxOffset),
    });
    this.toasts.done('紀錄已刪除');
    this.reload();
  }

  /** Card figures: whole TWD, `—` while unknown. */
  formatCardAmount(value: number | null): string {
    return formatMoney(value);
  }

  /** The 已實現損益 card: the same figure with an explicit `+` / `−`. */
  formatSignedCard(value: number | null): string {
    return formatMoney(value, { sign: 'change' });
  }

  /** Sign of the card figure as shown: −0.4 rounds to $0 and gets no trend colour. */
  cardSign(value: number | null): number {
    return value == null ? 0 : displayedSign(value, this.formatSignedCard(value));
  }

  selectedMarket(): MarketCode {
    return this.newTransaction.market ?? 'TW';
  }

  /** Only a TW buy can be paid with 小樹點數. */
  canPayWithPoints(): boolean {
    return this.newTransaction.type === TransactionType.BUY && !this.isForeignTrade();
  }

  isForeignTrade(): boolean {
    return this.selectedMarket() !== 'TW';
  }

  defaultBrokerForMarket(): Broker {
    return this.selectedMarket() === 'TW' ? 'TW_CATHAY' : 'FOREIGN_MANUAL';
  }

  private readonly TW_BROKERS: Broker[] = ['TW_CATHAY', 'TW_SINOPAC', 'TW_MANUAL'];
  private readonly FOREIGN_BROKERS: Broker[] = ['IB', 'FIRSTRADE', 'SCHWAB', 'FOREIGN_MANUAL'];

  /** Restrict the broker dropdown to the brokers whose cash legs route to the
   * selected market. Without this guard, picking TW_SINOPAC on a TW trade
   * still routes settlement to the default Cathay TWD account (legacy code
   * path), silently corrupting the ledger. Same idea for foreign markets:
   * TW_* brokers don't track non-TWD cash. */
  formBrokerOptionsForMarket(): { label: string; value: Broker }[] {
    const market = this.selectedMarket();
    const allowed = market === 'TW' ? this.TW_BROKERS : this.FOREIGN_BROKERS;
    return allowed.map(broker => ({ label: BROKER_LABELS_MAP[broker], value: broker }));
  }

  onMarketChange(market: MarketCode): void {
    this.newTransaction.market = market;
    this.fxSubmitAttempted.set(false);
    if (market === 'TW') {
      delete this.newTransaction.currency;
      delete this.newTransaction.fx_rate_to_twd;
      this.fxRateAuto.set(null);
      this.newTransaction.broker = 'TW_CATHAY';
      return;
    }
    this.newTransaction.currency = DEFAULT_CURRENCY_BY_MARKET[market];
    this.newTransaction.broker = this.defaultBrokerForMarket();
    this.tryFetchFxRate();
  }

  onTradeDateChange(): void {
    this.tryFetchFxRate();
  }

  onCurrencyChange(): void {
    this.tryFetchFxRate();
  }

  readonly fxRateAuto = signal<string | null>(null);
  readonly fxRateFetching = signal<boolean>(false);
  private fxFetchSeq = 0;

  private tryFetchFxRate(): void {
    if (!this.isForeignTrade()) {
      this.fxRateAuto.set(null);
      return;
    }
    const currency = (this.newTransaction.currency ?? '').toUpperCase();
    const tradeDate = this.newTransaction.trade_date;
    if (!currency || currency === 'TWD' || !tradeDate) return;
    const iso = this.toIsoDate(tradeDate as Date | string);
    const seq = ++this.fxFetchSeq;
    this.fxRateFetching.set(true);
    this.portfolioService.getFxRate(currency, iso).subscribe({
      next: result => {
        if (seq !== this.fxFetchSeq) return;
        this.fxRateFetching.set(false);
        if (result.rate_to_twd == null) {
          this.fxRateAuto.set(null);
          return;
        }
        this.fxRateAuto.set(String(result.rate_to_twd));
        if (this.newTransaction.fx_rate_to_twd == null || Number(this.newTransaction.fx_rate_to_twd) <= 0) {
          this.newTransaction.fx_rate_to_twd = Number(result.rate_to_twd);
        }
      },
      error: () => {
        if (seq !== this.fxFetchSeq) return;
        this.fxRateFetching.set(false);
        this.fxRateAuto.set(null);
      },
    });
  }

  showFxRateError(): boolean {
    return this.fxSubmitAttempted() && this.isFxRateInvalid();
  }

  private isFxRateInvalid(): boolean {
    if (!this.isForeignTrade()) return false;
    const rate = Number(this.newTransaction.fx_rate_to_twd);
    return !Number.isFinite(rate) || rate <= 0;
  }

  private transactionPayload(): Partial<Transaction> {
    const payload: Partial<Transaction> = { ...this.newTransaction };
    const market = this.selectedMarket();
    payload.paid_with_points = this.canPayWithPoints() && this.newTransaction.paid_with_points === true;
    if (market === 'TW') {
      delete payload.market;
      delete payload.currency;
      delete payload.fx_rate_to_twd;
      return payload;
    }

    payload.market = market;
    payload.currency = payload.currency || DEFAULT_CURRENCY_BY_MARKET[market];
    payload.fx_rate_to_twd = Number(payload.fx_rate_to_twd);
    return payload;
  }

  saveTransaction() {
    this.fxSubmitAttempted.set(true);
    if (this.isFxRateInvalid()) return;

    const payload = this.transactionPayload();
    this.sendSave(payload, this.isEdit() && this.newTransaction.id ? this.newTransaction.id : null, this.dialogSession);
  }

  private sendSave(payload: Partial<Transaction>, id: number | null, session: number): void {
    this.saving = true;
    const request = id !== null ? this.portfolioService.updateTransaction(id, payload) : this.portfolioService.createTransaction(payload);
    request.pipe(finalize(() => (this.saving = false))).subscribe({
      next: () => {
        if (session === this.dialogSession) this.showDialog.set(false);
        this.reload();
        this.toasts.done(id !== null ? '紀錄已更新' : '紀錄已新增');
      },
      error: err => {
        const text = id !== null ? '更新失敗，請檢查欄位' : '新增失敗，請檢查欄位';
        this.toasts.error(text, {
          retry: guardedRetry(err, this.toasts, text, () => this.saving, () => this.sendSave(payload, id, session)),
        });
      },
    });
  }
}
