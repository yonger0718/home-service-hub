import { todayTaipeiForPicker } from '../../../utils/taipei-date';
import { Component, ElementRef, Injector, OnDestroy, OnInit, afterNextRender, computed, inject, signal, ViewChild, ChangeDetectionStrategy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { ActivatedRoute } from '@angular/router';
import { HttpErrorResponse } from '@angular/common/http';
import { Subscription, catchError, finalize, of } from 'rxjs';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { PortfolioService } from '../../../services/portfolio.service';
import { NotificationCenterService } from '../../../services/notification-center.service';
import { injectToasts, toastText } from '../../../services/toast.service';
import { guardedRetry } from '../../../services/toast-retry';
import { BrokerAccount, Dividend, DividendMatchLine, DividendQuery, ExDividendRecord } from '../../../models/portfolio.model';
import { DialogModule } from 'primeng/dialog';
import { FormsModule } from '@angular/forms';
import { InputTextModule } from 'primeng/inputtext';
import { InputNumberModule } from 'primeng/inputnumber';
import { DatePickerModule } from 'primeng/datepicker';
import { PaginatorModule, PaginatorState } from 'primeng/paginator';
import { ConfirmationService, MenuItem } from 'primeng/api';
import { ConfirmDialogModule } from 'primeng/confirmdialog';
import { MenuModule } from 'primeng/menu';
import { Menu } from 'primeng/menu';
import { BtnComponent } from '../../ui/btn/btn';
import { formatMoney } from '../../ui/format';
import { BentoComponent } from '../../ui/bento/bento';
import { FilterBarComponent, FilterChip } from '../../ui/filter-bar/filter-bar';
import { SegToggleComponent, SegToggleOption } from '../../ui/seg-toggle/seg-toggle';
import { TagComponent } from '../../ui/tag/tag';
import { PageHeaderComponent } from '../../shell/page-header/page-header';
import { allPages } from '../paging';
import { periodLabel } from '../period';
import { DividendTotals, dividendTotals } from './dividend-math';
import { DividendStatusFilter, brokerOnlyLineView, dividendRow, matchesStatus } from './dividend-rows';

/** 修改扣款 is offered on pending and confirmed TW/TWD rows: exactly the server's guard (market 'TW' and currency 'TWD'). */
function deductionsEditable(d: Dividend): boolean {
  return (d.receipt_status === 'pending' || d.receipt_status === 'confirmed') && d.market === 'TW' && d.currency === 'TWD';
}

/**
 * 修改扣款 is offered on editable rows, except a confirmed row whose net is 0: it never got a cash leg, so the server
 * always answers 409. Zero net is one-way for a confirmed row (its leg is deleted and not recreated).
 */
function deductionsOffered(d: Dividend): boolean {
  return deductionsEditable(d) && (d.receipt_status !== 'confirmed' || Number(d.amount) > 0);
}

/** A non-negative amount with at most 2 decimal places (the server's rule). */
const AMOUNT_INPUT = /^(\d+(\.\d{0,2})?|\.\d{1,2})$/;

/** A form field as an amount; null when empty, negative, not a plain number or with more than 2 decimal places. */
function amountInput(value: string): number | null {
  const text = value.trim();
  return AMOUNT_INPUT.test(text) ? Number(text) : null;
}

/**
 * The server's reason for a toast: `message` as served by the shared error handler ({code, message, trace_id}),
 * else a string FastAPI `detail`; a 422 validation array (or no body) gives the fallback.
 */
function serverReason(err: { error?: { message?: unknown; detail?: unknown } } | null | undefined): string {
  const body = err?.error;
  if (typeof body?.message === 'string') return body.message;
  if (typeof body?.detail === 'string') return body.detail;
  return '請重新載入後核對';
}

const SORT_OPTIONS = [
  { value: 'ex_dividend_date:desc', label: '除息日 新→舊' },
  { value: 'ex_dividend_date:asc', label: '除息日 舊→新' },
  { value: 'symbol:asc', label: '代碼 A→Z' },
  { value: 'symbol:desc', label: '代碼 Z→A' },
];

const STATUS_OPTIONS: SegToggleOption[] = [
  { value: 'all', label: '全部' },
  { value: 'pending', label: '待收' },
  { value: 'confirmed', label: '已收款' },
  { value: 'legacy', label: '舊資料' },
];

/** `?status=` opens the page pre-filtered (read once); anything but a known status is 全部. */
function initialStatus(param: string | null): DividendStatusFilter {
  return param === 'pending' || param === 'confirmed' || param === 'legacy' ? param : 'all';
}

const SOURCE_OPTIONS = [
  { value: 'manual', label: '手動' },
  { value: 'auto:TWT49U', label: '自動 (TWSE)' },
  { value: 'csv', label: 'CSV 匯入' },
];

@Component({
  selector: 'app-portfolio-dividends',
  imports: [
    PageHeaderComponent,
    CommonModule, DialogModule, FormsModule,
    InputTextModule, InputNumberModule, DatePickerModule,
    PaginatorModule,
    ConfirmDialogModule, MenuModule,
    BtnComponent, BentoComponent, SegToggleComponent, TagComponent, FilterBarComponent,
  ],
  providers: [ConfirmationService],
  templateUrl: './dividend-list.html',
  styleUrls: ['./dividend-list.scss', '../kpi-cards.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class PortfolioDividendListComponent implements OnInit, OnDestroy {
  readonly defaultCalendarDate = todayTaipeiForPicker();
  private portfolioService = inject(PortfolioService);
  /**
   * A write here that can change a dividend's receipt status or payment date (確認收款, create, update, delete) bumps no
   * change signal the centre watches: the page calls `invalidate()` once when the write settles, on success and on
   * error (it may have committed), so the 股利 task, dot and 通知 count follow. Reads never call it, and the centre's
   * round never drives this page, so it cannot loop. 修改扣款 changes neither field and does not call it.
   */
  private readonly center = inject(NotificationCenterService);
  private confirmationService = inject(ConfirmationService);
  private readonly toasts = injectToasts();
  private layoutMode = inject(LayoutModeService);
  private host = inject<ElementRef<HTMLElement>>(ElementRef);
  private injector = inject(Injector);

  @ViewChild('menu') menu!: Menu;
  menuItems: MenuItem[] = [];

  dividends = signal<Dividend[]>([]);
  brokerOnlyLines = signal<DividendMatchLine[]>([]);
  total = signal<number>(0);
  loading = signal<boolean>(false);
  symbolNames = signal<Record<string, string>>({});
  upcomingExDividends = signal<ExDividendRecord[]>([]);
  /** #171: the strip is always present — 讀取中 while loading, 讀取失敗 on error, 近期沒有即將除權息 when loaded empty — so the page never shifts. */
  upcomingState = signal<'loading' | 'error' | 'ready'>('loading');
  showDialog = signal<boolean>(false);
  isEdit = signal<boolean>(false);

  searchInput = signal<string>('');
  dateRange: Date[] | null = null;

  query = signal<DividendQuery>({ offset: 0, limit: 25, sort: 'ex_dividend_date:desc' });
  readonly sortOptions = SORT_OPTIONS;
  readonly sourceOptions = SOURCE_OPTIONS;
  readonly rowsPerPageOptions = [25, 50, 100];
  readonly statusOptions = STATUS_OPTIONS;
  /** Secondary filters only: status, search and sort are never chips. */
  readonly filterChips = computed<FilterChip[]>(() => {
    const chips: FilterChip[] = [];
    const { date_from, date_to, source } = this.query();
    if (date_from || date_to) {
      chips.push({ key: 'date', label: `日期：${date_from ?? '…'} – ${date_to ?? '…'}` });
    }
    if (source) {
      const label = SOURCE_OPTIONS.find(o => o.value === source)?.label ?? source;
      chips.push({ key: 'source', label: `來源：${label}` });
    }
    return chips;
  });
  /** Two cards only on phone. */
  readonly isPhone = computed(() => this.layoutMode.mode() === 'phone');
  /** Rows collapse below desktop width (phone and sheet): the seven-column grid needs the panes width. */
  readonly compactRows = computed(() => this.layoutMode.mode() !== 'panes');
  /** Every account, inactive ones too, loaded once on init (retried when the receipt form opens after a failure). */
  private readonly accounts = signal<BrokerAccount[]>([]);
  private accountsFailed = false;
  /** Receiving-account names for the 收款 column. */
  readonly accountNames = computed<ReadonlyMap<number, string>>(() => new Map(this.accounts().map(a => [a.id, a.nickname])));
  /** The receipt form's 收款帳戶 choices: active TWD accounts. */
  readonly receiptAccounts = computed(() => this.accounts().filter(a => a.is_active && a.currency === 'TWD'));

  /** Portfolio-wide `total_dividends` from `GET /api/portfolio/summary` (never summed in the browser). */
  readonly apiTotalDividends = signal<number | null>(null);
  readonly apiTotalState = signal<'loading' | 'ready' | 'error'>('loading');
  readonly apiTotalMeta = computed(() => {
    const state = this.apiTotalState();
    if (state === 'error') return '讀取失敗';
    if (state === 'loading') return '—';
    return '全部期間 · 不隨篩選';
  });

  /** Filter-wide TWD totals (every row of the active filter, not the list page); null while loading or after a failure. */
  readonly summary = signal<(DividendTotals & { foreignWithoutFx: number }) | null>(null);
  /** Every row of the active filter in the current sort; null until the first load lands or after a failure (a reload keeps the previous set). */
  readonly summaryRows = signal<Dividend[] | null>(null);
  /** The 5 000-row cap tripped for `summaryRows` (kept, like the rows, while a reload runs). */
  readonly summaryCapped = signal(false);
  readonly summaryFailed = signal(false);
  /** A filter-wide load is running; `summaryRows` may still hold the previous set meanwhile. */
  private readonly summaryLoading = signal(false);
  /** One line under the summary: rows the TWD sums leave out, and the 5 000-row cap. */
  readonly summaryNote = computed(() => {
    if (!this.summary()) return '';
    const parts: string[] = [];
    const withoutFx = this.summary()?.foreignWithoutFx ?? 0;
    if (withoutFx > 0) parts.push(`不含外幣 ${withoutFx} 筆`);
    if (this.summaryCapped()) parts.push('⋯ 僅載入前 5,000 筆');
    return parts.join(' · ');
  });

  /** Status SegToggle; any value but 全部 lists the filter-wide set (Decision 7), paged client-side from `statusOffset` (reset by every `loadAll`). */
  readonly status = signal<DividendStatusFilter>(initialStatus(inject(ActivatedRoute).snapshot.queryParamMap.get('status')));
  private readonly statusOffset = signal(0);
  /** The selected status's rows of the filter-wide set; null on 全部 or while the set is not loaded. */
  readonly statusSet = computed(() => {
    const status = this.status();
    const rows = this.summaryRows();
    return status === 'all' || !rows ? null : rows.filter(d => matchesStatus(d, status));
  });
  /** A status is selected and no set has landed yet: the list waits rather than show the unfiltered page. */
  private readonly statusWaiting = computed(() => this.status() !== 'all' && this.summaryRows() === null && !this.summaryFailed());
  /** A status is selected but the set failed: the server page stays, with the list error. */
  readonly statusFailed = computed(() => this.status() !== 'all' && this.summaryFailed());
  readonly listRows = computed<Dividend[]>(() => {
    const set = this.statusSet();
    if (set) return set.slice(this.statusOffset(), this.statusOffset() + (this.query().limit ?? 25));
    return this.statusWaiting() ? [] : this.dividends();
  });
  /** Status set length in status mode (the previous set's while a reload runs), server `total` otherwise; null until a status set lands. */
  readonly listTotal = computed(() => this.statusSet()?.length ?? (this.statusWaiting() ? null : this.total()));
  readonly listOffset = computed(() => (this.statusSet() ? this.statusOffset() : this.query().offset ?? 0));
  /** In status mode a reload keeps the previous set listed (stale-while-revalidate) with 查詢中 beside it. */
  readonly listLoading = computed(() => this.loading() || this.statusWaiting() || (this.statusSet() !== null && this.summaryLoading()));
  readonly headerSubtitle = computed(() => `${periodLabel(this.query())} · 共 ${this.listTotal() ?? '—'} 筆`);
  readonly rowViews = computed(() => {
    const accounts = this.accountNames();
    return this.listRows().map(d => ({ d, v: dividendRow(d, this.nameFor(d.symbol), id => accounts.get(id) ?? null) }));
  });
  readonly brokerOnlyViews = computed(() => this.brokerOnlyLines().map(brokerOnlyLineView));

  /** The row whose inline receipt form is open; one at a time. */
  /** Bumped each time an inline form or the edit dialog opens or closes: a late answer (or 重試) acts on one only if it is still the one it was sent from. */
  private formSession = 0;
  private dialogSession = 0;
  private deleting = false;
  private saving = false;
  readonly openReceiptId = signal<number | null>(null);
  /** The open row as listed now (its latest revision); null when it left the list or is no longer pending, so no form renders. */
  readonly receiptRow = computed(() => {
    const id = this.openReceiptId();
    return id === null ? null : this.listRows().find(d => d.id === id && d.receipt_status === 'pending') ?? null;
  });
  readonly receiptBusy = signal(false);
  readonly receiptDate = signal('');
  readonly receiptAccountId = signal<number | null>(null);

  /** Opens the form under a pending row, closing any other, and focuses 實際收款日; ignored while a confirmation is in flight. */
  openReceipt(row: Dividend): void {
    if (row.receipt_status !== 'pending' || this.receiptBusy() || this.deductionsBusy()) return;
    this.closeDeductions();
    this.receiptDate.set('');
    this.receiptAccountId.set(null);
    this.formSession++;
    this.openReceiptId.set(row.id);
    if (this.accountsFailed) this.loadAccounts();
    this.focusAfterRender('.receipt-form input[type="date"]');
  }

  /** Closes the form and clears its fields (also on every filter, sort, status or page change). */
  closeReceipt(): void {
    this.formSession++;
    this.openReceiptId.set(null);
    this.receiptDate.set('');
    this.receiptAccountId.set(null);
  }

  /** 取消: closes the form and returns focus to the row's 確認收款. */
  cancelReceipt(): void {
    const id = this.openReceiptId();
    this.closeReceipt();
    if (id !== null) this.focusRowButton(id);
  }

  onReceiptAccount(value: string): void {
    this.receiptAccountId.set(value ? Number(value) : null);
  }

  /**
   * Submits the open row as listed now. On success and on error the form closes, focus returns to the row's
   * 確認收款 while it is still listed, and both the page and the filter-wide set reload.
   */
  confirmReceipt(): void {
    const row = this.receiptRow();
    const receiptDate = this.receiptDate();
    const accountId = this.receiptAccountId();
    if (!row) {
      this.closeReceipt();
      return;
    }
    if (!receiptDate || accountId === null || this.receiptBusy()) return;
    this.sendReceipt(row, { receipt_date: receiptDate, account_id: accountId, revision: row.revision ?? 1 }, this.formSession);
  }

  private sendReceipt(row: Dividend, body: { receipt_date: string; account_id: number; revision: number }, session: number): void {
    this.receiptBusy.set(true);
    const settle = (silent = false) => {
      this.receiptBusy.set(false);
      if (session === this.formSession) {
        this.closeReceipt();
        this.focusRowButton(row.id);
      }
      this.reload({ silent });
      this.loadApiTotal();
      this.center.invalidate();
    };
    this.receiptSub?.unsubscribe();
    this.receiptSub = this.portfolioService.confirmDividendReceipt(row.id, body).subscribe({
      next: () => settle(),
      error: err => {
        // The save's 失敗 toast (with 重試) is the news; a reload that fails too must not replace it.
        settle(true);
        const text = toastText('收款確認未完成', serverReason(err));
        this.toasts.error(text, {
          retry: guardedRetry(err, this.toasts, text, () => this.receiptBusy() || this.deductionsBusy(), () => this.sendReceipt(row, body, session)),
        });
      },
    });
  }

  /** The row whose inline 修改扣款 form is open; never set together with `openReceiptId`. */
  readonly openDeductionsId = signal<number | null>(null);
  /** The open row as listed now, pending or confirmed (unlike `receiptRow`); null once it no longer offers 修改扣款. */
  readonly deductionsRow = computed(() => {
    const id = this.openDeductionsId();
    return id === null ? null : this.listRows().find(d => d.id === id && deductionsOffered(d)) ?? null;
  });
  /** The revision the form was opened on: a reload under the open form makes the server answer 409 rather than apply these values to a newer row. */
  private deductionsRevision = 1;
  readonly deductionsBusy = signal(false);
  readonly deductionsFee = signal('');
  readonly deductionsTax = signal('');
  /** 儲存 needs both fields set, non-negative and with at most 2 decimal places. */
  readonly deductionsValid = computed(() => amountInput(this.deductionsFee()) !== null && amountInput(this.deductionsTax()) !== null);

  /** Opens 修改扣款 under the row, prefilled, closing any other form, and focuses 匯費; ignored while either submit is in flight. */
  openDeductions(row: Dividend): void {
    if (!deductionsOffered(row) || this.receiptBusy() || this.deductionsBusy()) return;
    this.closeReceipt();
    this.deductionsFee.set(String(Number(row.fee ?? 0)));
    this.deductionsTax.set(String(Number(row.tax ?? 0)));
    this.deductionsRevision = row.revision ?? 1;
    this.formSession++;
    this.openDeductionsId.set(row.id);
    this.focusAfterRender('.deductions-form input[aria-label="匯費"]');
  }

  closeDeductions(): void {
    this.formSession++;
    this.openDeductionsId.set(null);
    this.deductionsFee.set('');
    this.deductionsTax.set('');
  }

  /** 取消: closes the form and returns focus to the row's ⋯ button. */
  cancelDeductions(): void {
    const id = this.openDeductionsId();
    this.closeDeductions();
    if (id !== null) this.focusRowAction(id);
  }

  /**
   * Submits the open row (while it is still listed) at the revision captured on open. On success and on error the
   * form closes, focus returns to the row's ⋯ button
   * and both the page and the filter-wide set reload; an error also toasts the server's reason.
   */
  submitDeductions(): void {
    const row = this.deductionsRow();
    if (!row) {
      this.closeDeductions();
      return;
    }
    const fee = amountInput(this.deductionsFee());
    const tax = amountInput(this.deductionsTax());
    if (fee === null || tax === null || this.deductionsBusy()) return;
    this.sendDeductions(row, { fee, tax, revision: this.deductionsRevision }, this.formSession);
  }

  private sendDeductions(row: Dividend, body: { fee: number; tax: number; revision: number }, session: number): void {
    this.deductionsBusy.set(true);
    const settle = (silent = false) => {
      this.deductionsBusy.set(false);
      if (session === this.formSession) {
        this.closeDeductions();
        this.focusRowAction(row.id);
      }
      this.reload({ silent });
      this.loadApiTotal();
    };
    this.deductionsSub?.unsubscribe();
    this.deductionsSub = this.portfolioService.updateDividendDeductions(row.id, body).subscribe({
      next: () => settle(),
      error: err => {
        // The save's 失敗 toast (with 重試) is the news; a reload that fails too must not replace it.
        settle(true);
        const text = toastText('扣款更新未完成', serverReason(err));
        this.toasts.error(text, {
          retry: guardedRetry(err, this.toasts, text, () => this.receiptBusy() || this.deductionsBusy(), () => this.sendDeductions(row, body, session)),
        });
      },
    });
  }

  /** Both inline forms close on every filter, sort, status or page change. */
  private closeForms(): void {
    this.closeReceipt();
    this.closeDeductions();
  }

  /** The row's ⋯ button (the row element carries `data-row-id`). */
  private focusRowAction(id: number): void {
    this.focusAfterRender(`[data-row-id="${id}"] button.row-action`);
  }

  private focusRowButton(id: number): void {
    this.focusAfterRender(`[data-row-id="${id}"] .c-actions app-btn button`);
  }

  /** A no-op once the page is destroyed (the render hook would throw NG0911). */
  private focusAfterRender(selector: string): void {
    if (this.destroyed) return;
    afterNextRender(() => this.host.nativeElement.querySelector<HTMLElement>(selector)?.focus(), { injector: this.injector });
  }

  /** A failure is silent for the 收款 names; while the receipt form is rendered it raises the toast. */
  private loadAccounts(): void {
    this.accountsFailed = false;
    this.portfolioService.getAccounts({ include_inactive: true }).subscribe({
      next: result => this.accounts.set(result.items),
      error: () => {
        this.accountsFailed = true;
        if (this.receiptRow()) this.toasts.error('無法取得收款帳戶');
      },
    });
  }

  private filterDebounce: ReturnType<typeof setTimeout> | null = null;
  private fetchSeq = 0;
  private summarySeq = 0;
  private apiTotalSeq = 0;
  private listSub?: Subscription;
  private summarySub?: Subscription;
  private apiTotalSub?: Subscription;
  /** The in-flight receipt confirmation; cancelled on destroy, so a late response neither reloads nor toasts. */
  private receiptSub?: Subscription;
  /** The in-flight 修改扣款 request; cancelled on destroy like `receiptSub`. */
  private deductionsSub?: Subscription;
  private destroyed = false;

  nameFor(symbol: string): string | null {
    return this.symbolNames()[symbol] ?? null;
  }

  newDividend: Partial<Dividend> = {
    amount: 0,
    fee: 0,
    tax: 0,
  };

  grossHint(): string | null {
    const qty = Number(this.newDividend.quantity_at_record_date ?? 0);
    const perShare = Number(this.newDividend.cash_dividend_per_share ?? 0);
    if (qty <= 0 || perShare <= 0) {
      return null;
    }
    const gross = qty * perShare;
    const fee = Number(this.newDividend.fee ?? 0);
    const tax = Number(this.newDividend.tax ?? 0);
    const fmt = (v: number) => formatMoney(v, { currency: this.newDividend.currency });
    if (tax > 0 || fee > 0) {
      const parts: string[] = [];
      if (fee > 0) parts.push(`匯費 −${fmt(fee)}`);
      if (tax > 0) parts.push(`補充保費 −${fmt(tax)}`);
      return `配息 ${fmt(gross)} (${parts.join(', ')})`;
    }
    return `配息 ${fmt(gross)}`;
  }

  ngOnInit() {
    this.portfolioService.getSymbolNames().subscribe(map => this.symbolNames.set(map));
    this.loadUpcomingExDividends();
    this.loadAccounts();
    this.loadApiTotal();
    this.reload();
  }

  ngOnDestroy() {
    this.destroyed = true;
    if (this.filterDebounce) clearTimeout(this.filterDebounce);
    this.listSub?.unsubscribe();
    this.summarySub?.unsubscribe();
    this.apiTotalSub?.unsubscribe();
    this.receiptSub?.unsubscribe();
    this.deductionsSub?.unsubscribe();
  }

  private loadApiTotal(): void {
    this.apiTotalSub?.unsubscribe();
    const seq = ++this.apiTotalSeq;
    this.apiTotalDividends.set(null);
    this.apiTotalState.set('loading');
    this.apiTotalSub = this.portfolioService.getSummary().subscribe({
      next: summary => {
        if (seq !== this.apiTotalSeq) return;
        const raw = summary?.total_dividends;
        const value = raw == null || (raw as unknown) === '' ? NaN : Number(raw);
        if (!Number.isFinite(value)) {
          this.apiTotalDividends.set(null);
          this.apiTotalState.set('error');
          return;
        }
        this.apiTotalDividends.set(value);
        this.apiTotalState.set('ready');
      },
      error: () => {
        if (seq !== this.apiTotalSeq) return;
        this.apiTotalDividends.set(null);
        this.apiTotalState.set('error');
      },
    });
  }

  /** `silent`: a failure raises no toast (a reload started from a save's error path must not replace that toast). */
  fetch(options: { readonly silent?: boolean } = {}) {
    const seq = ++this.fetchSeq;
    this.loading.set(true);
    this.listSub?.unsubscribe();
    this.listSub = this.portfolioService.getDividends(this.query()).subscribe({
      next: paged => {
        if (seq !== this.fetchSeq) return;
        this.dividends.set(paged.items);
        this.total.set(paged.total);
        this.brokerOnlyLines.set(paged.broker_only_lines ?? []);
        this.loading.set(false);
      },
      error: () => {
        if (seq !== this.fetchSeq) return;
        this.loading.set(false);
        if (!options.silent) this.toasts.error('查詢失敗，請檢查篩選條件');
      },
    });
  }

  /**
   * Every row of the active filter (symbol, dates, source) in the current sort, for the totals and the status
   * filter. A failure hides the summary silently (the list keeps its page); an older load is cancelled and any
   * response from it is dropped. The cards blank while it runs, but `summaryRows` keeps the previous set until
   * the new one lands, so a status list does not flash empty (a failure drops it).
   */
  loadAll() {
    this.summarySub?.unsubscribe();
    const seq = ++this.summarySeq;
    // A new set (filter, sort or data change) restarts the status list at its first page.
    this.statusOffset.set(0);
    const { symbol, date_from, date_to, source, sort } = this.query();
    this.summary.set(null);
    this.summaryFailed.set(false);
    this.summaryLoading.set(true);
    this.summarySub = allPages(offset => this.portfolioService.getDividends({ symbol, date_from, date_to, source, sort, limit: 100, offset }))
      .pipe(catchError(() => of(null)))
      .subscribe(result => {
        if (seq !== this.summarySeq) return;
        this.summaryLoading.set(false);
        if (!result) {
          this.summaryRows.set(null);
          this.summaryCapped.set(false);
          this.summaryFailed.set(true);
          return;
        }
        this.summary.set(dividendTotals(result.items));
        this.summaryRows.set(result.items);
        this.summaryCapped.set(result.capped);
        this.clampStatusOffset();
      });
  }

  /** A page picked on the previous set during a reload may lie past the new set's end: move to its last page. */
  private clampStatusOffset(): void {
    const set = this.statusSet();
    if (!set) return;
    const length = set.length;
    const limit = this.query().limit ?? 25;
    if (this.statusOffset() >= length) this.statusOffset.set(Math.max(0, Math.floor((length - 1) / limit) * limit));
  }

  /** The filter-wide set and the list page; on every filter, sort or data change (a page change only fetches). */
  private reload(options: { readonly silent?: boolean } = {}) {
    this.loadAll();
    this.fetch(options);
  }

  private updateFilters(patch: Partial<DividendQuery>, debounce = false) {
    this.query.set({ ...this.query(), ...patch, offset: 0 });
    this.statusOffset.set(0);
    this.closeForms();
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
    for (const [ticker, name] of Object.entries(map)) {
      if (name && name.includes(input)) return ticker;
    }
    return input;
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

  onSourceChange(source: string | null) {
    this.updateFilters({ source: source ?? null });
  }

  onSortChange(sort: string) {
    this.updateFilters({ sort });
  }

  /** 全部 returns to server paging at offset 0; a status lists its share of the loaded set from its start. */
  onStatusChange(value: string) {
    this.status.set(value as DividendStatusFilter);
    this.statusOffset.set(0);
    this.closeForms();
    if (value === 'all') {
      this.query.set({ ...this.query(), offset: 0 });
      this.fetch();
    }
  }

  /** Status mode pages the loaded set without a request; otherwise the server page is fetched. */
  onPageChange(event: PaginatorState) {
    const offset = event.first ?? 0;
    const limit = event.rows ?? 25;
    this.closeForms();
    if (this.statusSet()) {
      this.statusOffset.set(offset);
      this.query.set({ ...this.query(), limit });
      return;
    }
    this.query.set({ ...this.query(), offset, limit });
    this.fetch();
  }

  clearFilters() {
    this.searchInput.set('');
    this.dateRange = null;
    this.status.set('all');
    this.statusOffset.set(0);
    this.closeForms();
    this.query.set({ offset: 0, limit: this.query().limit ?? 25, sort: 'ex_dividend_date:desc' });
    this.reload();
  }

  removeFilter(key: string) {
    if (key === 'date') {
      this.dateRange = null;
      this.onDateRangeChange(null);
    } else if (key === 'source') {
      this.onSourceChange(null);
    }
  }

  /** 重設: clears only the active secondary filters, so nothing set means no reload. */
  resetSecondaryFilters() {
    for (const { key } of this.filterChips()) this.removeFilter(key);
  }

  private toIsoDate(d: Date): string {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  /** Card figures: whole TWD, `—` while unknown. */
  formatCardAmount(value: number | null | undefined): string {
    return formatMoney(value);
  }

  private loadUpcomingExDividends(): void {
    this.upcomingState.set('loading');
    this.portfolioService.getUpcomingExDividends().subscribe({
      next: data => {
        this.upcomingExDividends.set(data);
        this.upcomingState.set('ready');
      },
      error: () => {
        this.upcomingExDividends.set([]);
        this.upcomingState.set('error');
      },
    });
  }

  onRowAction(action: { id: string | number; event: MouseEvent }) {
    const record = this.listRows().find(row => row.id === action.id);
    if (record) this.showMenu(action.event, record);
  }

  /**
   * Pending rows: 編輯 / 刪除, plus 修改扣款 when TW/TWD; a confirmed TW/TWD row with a positive net: 修改扣款 only;
   * any other row (a zero-net confirmed row too): the info toast. 編輯 and 刪除 close any open inline form.
   */
  showMenu(event: MouseEvent, dividend: Dividend) {
    const deductions: MenuItem = { label: '修改扣款', icon: 'pi pi-calculator', command: () => this.openDeductions(dividend) };
    if (dividend.receipt_status === 'confirmed' && deductionsOffered(dividend)) {
      this.menuItems = [deductions];
      this.menu.toggle(event);
      return;
    }
    if (dividend.receipt_status && dividend.receipt_status !== 'pending') {
      this.toasts.error('需人工釐清，不可直接改寫已收款或舊資料');
      return;
    }
    this.menuItems = [
      { label: '編輯', icon: 'pi pi-pencil', command: () => { this.closeForms(); this.editDividend(dividend); } },
      ...(deductionsOffered(dividend) ? [deductions] : []),
      { separator: true },
      { label: '刪除', icon: 'pi pi-trash', styleClass: 'text-danger', command: () => { this.closeForms(); this.deleteDividend(dividend); } },
    ];
    this.menu.toggle(event);
  }

  openNew() {
    this.isEdit.set(false);
    this.newDividend = { amount: 0, fee: 0, tax: 0 };
    this.dialogSession++;
    this.showDialog.set(true);
  }

  editDividend(dividend: Dividend) {
    this.isEdit.set(true);
    this.newDividend = { ...dividend, ex_dividend_date: dividend.ex_dividend_date ? new Date(dividend.ex_dividend_date) : undefined };
    this.dialogSession++;
    this.showDialog.set(true);
  }

  deleteDividend(dividend: Dividend) {
    this.confirmationService.confirm({
      message: `確定要刪除 ${dividend.symbol} 的這筆股利紀錄嗎？`,
      header: '確認刪除',
      icon: 'pi pi-exclamation-triangle',
      accept: () => this.sendDelete(dividend),
    });
  }

  private sendDelete(dividend: Dividend): void {
    this.deleting = true;
    this.portfolioService.deleteDividend(dividend.id).pipe(finalize(() => (this.deleting = false))).subscribe({
      next: () => this.deleted(),
      error: err => {
        // A 404 means the record is already gone (an earlier attempt committed, or it was deleted elsewhere): done.
        if (err instanceof HttpErrorResponse && err.status === 404) {
          this.deleted();
          return;
        }
        // The delete may have committed.
        this.center.invalidate();
        const text = '刪除失敗，請稍後再試';
        this.toasts.error(text, {
          retry: guardedRetry(err, this.toasts, text, () => this.deleting, () => this.sendDelete(dividend)),
        });
      },
    });
  }

  private deleted(): void {
    this.toasts.done('紀錄已刪除');
    this.reload();
    this.loadApiTotal();
    this.center.invalidate();
  }

  saveDividend() {
    this.sendSave({ ...this.newDividend }, this.isEdit() && this.newDividend.id ? this.newDividend.id : null, this.dialogSession);
  }

  private sendSave(payload: Partial<Dividend>, id: number | null, session: number): void {
    this.saving = true;
    const request = id !== null ? this.portfolioService.updateDividend(id, payload) : this.portfolioService.createDividend(payload);
    request.pipe(finalize(() => (this.saving = false))).subscribe({
      next: () => {
        if (session === this.dialogSession) this.showDialog.set(false);
        this.reload();
        this.loadApiTotal();
        this.center.invalidate();
        this.toasts.done(id !== null ? '紀錄已更新' : '紀錄已新增');
      },
      error: err => {
        // The save may have committed.
        this.center.invalidate();
        const text = id !== null ? '更新失敗，請檢查欄位' : '新增失敗，請檢查欄位';
        this.toasts.error(text, {
          retry: guardedRetry(err, this.toasts, text, () => this.saving, () => this.sendSave(payload, id, session)),
        });
      },
    });
  }
}
