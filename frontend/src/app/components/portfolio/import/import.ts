import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  Injector,
  OnDestroy,
  OnInit,
  afterNextRender,
  computed,
  effect,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router } from '@angular/router';
import { Subscription, finalize } from 'rxjs';

import { ButtonModule } from 'primeng/button';
import { CardModule } from 'primeng/card';
import { ConfirmDialogModule } from 'primeng/confirmdialog';
import { FileUploadModule } from 'primeng/fileupload';
import { InputTextModule } from 'primeng/inputtext';
import { ConfirmationService } from 'primeng/api';
import { SelectButtonModule } from 'primeng/selectbutton';
import { TableModule } from 'primeng/table';
import { TooltipModule } from 'primeng/tooltip';

import { BrokerCsvImportResult, ImportResult, OverrideStatus, RecalcStatus, UnresolvedName } from '../../../models/portfolio.model';
import { ImportHistoryService } from '../../../services/import-history.service';
import { NotificationCenterService } from '../../../services/notification-center.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { PortfolioService } from '../../../services/portfolio.service';
import { injectToasts, toastText } from '../../../services/toast.service';
import { retryOnNetwork } from '../../accounting/http-errors';
import { BentoComponent } from '../../ui/bento/bento';
import { BtnComponent } from '../../ui/btn/btn';
import { FileChipComponent } from '../../ui/file-chip/file-chip';
import { SwitchComponent } from '../../ui/switch/switch';
import { SegToggleComponent, SegToggleOption } from '../../ui/seg-toggle/seg-toggle';
import { SideTagComponent } from '../../ui/side-tag/side-tag';
import { TagComponent } from '../../ui/tag/tag';
import { PageHeaderComponent } from '../../shell/page-header/page-header';
import { BannerComponent } from '../../ui/banner/banner';
import { CATHAY_CARD_FRAGMENT } from '../../notifications/sources/cathay';
import { CathayStatusCardComponent } from './cathay-status-card/cathay-status-card';
import { FUTURES_CARD_FRAGMENT } from '../../notifications/sources/sinopac-futures';
import { FuturesStatusCardComponent } from './futures-status-card/futures-status-card';
import {
  ImportRowError,
  ImportType,
  attemptLine,
  brokerCountSummary,
  cashFlowRow,
  checkView,
  classifyCommit,
  confirmCount,
  confirmationOf,
  detectedFormat,
  extractImportErrors,
  failureBanner,
  fixLines as fixLinesFor,
  importCounts,
  importErrorDetail,
  importErrorText,
  isFirstrade,
  needsNewPreview,
  overrideMeta,
  previewCountSummary,
  previewRow,
  RECALC_STATE_LABEL,
  RECALC_STEP_LABEL,
  STEP_STATUS_LABEL,
  labelOf,
  recalcBanner,
  recalcPanelVisible,
  retryableSteps,
  stepFor,
  typeFromQuery,
} from './import-math';

const POLL_INTERVAL_MS = 5_000;

/** What one upload request carried; 重試 re-sends exactly this, whatever the page shows by then. */
interface UploadRequest {
  file: File;
  type: ImportType;
  dryRun: boolean;
  hasHeader: boolean;
  overrides: Record<string, string>;
  confirmed: string[];
  /** The value of the preview of `file` (Firstrade). */
  confirmation: string | null;
}

/** A status card opened from 通知 (`#cathay`, `#sinopac-futures`) is outlined this long, then the outline fades. */
export const CARD_ARRIVED_MS = 2500;
const CARD_ARRIVED_CLASS = 'card-arrived';

@Component({
  selector: 'app-portfolio-import',
  standalone: true,
  imports: [
    PageHeaderComponent,
    BannerComponent,
    CommonModule,
    FormsModule,
    ButtonModule,
    CardModule,
    SwitchComponent,
    ConfirmDialogModule,
    FileUploadModule,
    InputTextModule,
    SelectButtonModule,
    TableModule,
    TooltipModule,
    BentoComponent,
    BtnComponent,
    FileChipComponent,
    SegToggleComponent,
    SideTagComponent,
    TagComponent,
    CathayStatusCardComponent,
    FuturesStatusCardComponent,
  ],
  providers: [ConfirmationService],
  templateUrl: './import.html',
  styleUrl: './import.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class PortfolioImportComponent implements OnInit, OnDestroy {
  private portfolioService = inject(PortfolioService);
  private readonly toasts = injectToasts();
  private readonly destroyRef = inject(DestroyRef);
  private recalcToastId: number | null = null;
  /** The 失敗 toast that offers a recalc / status 重試; a newer status supersedes it. */
  private recalcFailToastId: number | null = null;
  /** Content of the failure `recalcFailToastId` announced (state + retryable steps); a poll reading the same one leaves the toast alone. */
  private recalcFailKey: string | null = null;
  /** A startPolling() arrived while a status read was in flight: poll again once it settles. */
  private restartPollAfterInFlight = false;
  private confirmationService = inject(ConfirmationService);
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  private history = inject(ImportHistoryService);
  /**
   * The 匯入 task and dot read the recalc status (and this device's last failure) in the centre's own rounds, and no
   * change signal tells it about this page's writes: a settled commit, a settled recalc trigger and a polled recalc
   * leaving `running` each call `invalidate()` once. Reads (dry runs, page open, a poll that sees no change) never do,
   * and the centre's rounds never drive this page, so it cannot loop.
   */
  private readonly center = inject(NotificationCenterService);
  private layout = inject(LayoutModeService);
  private readonly host: HTMLElement = inject(ElementRef).nativeElement;
  private readonly injector = inject(Injector);
  private readonly fragment = toSignal(this.route.fragment, { initialValue: this.route.snapshot.fragment });
  /**
   * The status cards a 通知 查看 opens (`#cathay`, `#sinopac-futures`): the card's element and whether its source has
   * answered (its view, or its failure).
   */
  private readonly fragmentCards: readonly { readonly fragment: string; readonly tag: string; readonly answered: () => boolean }[] = [
    {
      fragment: CATHAY_CARD_FRAGMENT,
      tag: 'app-cathay-status-card',
      answered: () => this.center.cathay() !== null || this.center.failedSources().includes('cathay'),
    },
    {
      fragment: FUTURES_CARD_FRAGMENT,
      tag: 'app-futures-status-card',
      answered: () => this.center.futures() !== null || this.center.failedSources().includes('sinopac_futures'),
    },
  ];
  /** The card fragment already acted on: a fragment acts once (a new answer, or the same fragment again, does not). */
  private shownFragment: string | null = null;
  /** Listeners armed while a card fragment waits for its answer; `userMoved` is set by the first key, press or scroll. */
  private userMoveWatch: AbortController | null = null;
  private userMoved = false;
  /** The status card outlined on arrival, until `CARD_ARRIVED_MS` has passed. */
  private arrived: HTMLElement | null = null;
  private arrivedTimer: ReturnType<typeof setTimeout> | null = null;

  readonly typeOptions: SegToggleOption[] = [
    { value: 'transactions', label: '交易' },
    { value: 'dividends', label: '股利' },
    { value: 'broker', label: '券商對帳單' },
  ];
  readonly steps = [
    { num: 1, label: '選擇檔案', sub: '' },
    { num: 2, label: '預覽與確認', sub: '' },
    { num: 3, label: '匯入並重算', sub: '寫入後自動重算' },
  ] as const;

  /** Decision 11: what runs after an import (canvas copy, verbatim). */
  readonly afterImport = [
    { title: '重算持股與損益', note: '依新交易重建成本、已實現損益與當沖標記' },
    { title: '抓取除權息事件', note: '新股票的除權息會記為待收股利，需到股利頁確認收款' },
    { title: '更新報價', note: '回補收盤價，不含股利' },
  ] as const;

  readonly type = signal<ImportType>('transactions');
  readonly file = signal<File | null>(null);
  readonly busy = signal<boolean>(false);
  /** 交易 / 股利 response. */
  readonly result = signal<ImportResult | null>(null);
  /** 券商對帳單 response. */
  readonly brokerResult = signal<BrokerCsvImportResult | null>(null);
  /** Row errors from an HTTP error body (the file stays selected). */
  readonly uploadErrors = signal<ImportRowError[]>([]);
  /** True while the commit request is in flight. */
  readonly committing = signal(false);
  /** Set on a commit response; cleared by 取消, a new file or the next 重新預覽 (確認匯入 stays disabled until then). */
  readonly committed = signal(false);
  readonly step = computed(() => stepFor(!!this.result() || !!this.brokerResult(), this.committing(), this.committed()));
  readonly activeResult = computed(() => (this.type() === 'broker' ? this.brokerResult() : this.result()));
  readonly counts = computed(() => importCounts(this.type(), this.activeResult(), this.result()?.csv_format ?? null));
  readonly format = computed(() => detectedFormat(this.type(), this.activeResult(), this.detectedFormatLabel()));
  /** A string `detail` from an HTTP error body without row errors (the file stays selected). */
  readonly uploadDetail = signal<string | null>(null);
  /** 確認匯入 N 筆 (Decision 7). */
  readonly confirmN = computed(() => confirmCount(this.type(), this.activeResult(), this.result()?.csv_format ?? null));
  /** What the 預覽 card shows of a Firstrade file; null for every other file. */
  readonly check = computed(() => checkView(this.activeResult()));
  /** A Firstrade file is imported only with the value of its preview, which lives and goes with that preview's result. */
  readonly confirmationMissing = computed(() => isFirstrade(this.activeResult()) && !confirmationOf(this.activeResult()));
  /** 預覽 grid rows: 交易 / 股利 rows, or the broker transactions. */
  readonly previewRows = computed(() => {
    const r = this.activeResult();
    if (!r) return [];
    const list = this.type() === 'broker' ? (r as BrokerCsvImportResult).transactions ?? [] : (r as ImportResult).rows ?? [];
    return list.map(row => previewRow(row, r));
  });
  /** 券商對帳單 現金流 rows. */
  readonly cashFlowRows = computed(() => {
    const r = this.brokerResult();
    return this.type() === 'broker' && r ? (r.cash_flows ?? []).map(row => cashFlowRow(row, r)) : [];
  });
  /** 需要修正的列 (HTTP-body row errors first, else the 200 body's errors). */
  readonly fixLines = computed(() => fixLinesFor(this.activeResult(), this.uploadErrors()));
  /** created / skipped / rejected after a 券商 commit; never on a dry-run. */
  readonly brokerCommitSummary = computed(() => {
    const r = this.brokerResult();
    return this.type() === 'broker' && r && !r.dry_run ? brokerCountSummary(r) : null;
  });
  readonly overrideMeta = overrideMeta;
  readonly recalcStatus = signal<RecalcStatus>({ state: 'idle' });
  /** Banner (a): the device's last commit failed and wrote nothing. */
  readonly failure = computed(() => failureBanner(this.history.attempts()[0]));
  /** Banner (b): the import recalc chain failed. */
  readonly recalcFailure = computed(() => recalcBanner(this.recalcStatus()));
  /** #111 labels: unknown raw values render as-is; the template keeps the raw value in `title`. */
  readonly stateLabel = (raw: string | null | undefined): string => labelOf(RECALC_STATE_LABEL, raw);
  readonly stepLabel = (raw: string | null | undefined): string => labelOf(RECALC_STEP_LABEL, raw);
  readonly statusLabel = (raw: string | null | undefined): string => labelOf(STEP_STATUS_LABEL, raw);
  readonly recalcPanel = computed(() => recalcPanelVisible(this.recalcStatus(), this.step()));
  /** 最近匯入, newest first. */
  readonly recentImports = computed(() =>
    this.history.attempts().map(a => ({ file: a.file, ok: a.ok, line: attemptLine(a) })),
  );
  /** The side column sits beside the cards in `panes`, under the footer below it. */
  readonly panes = computed(() => this.layout.mode() === 'panes');
  readonly hasHeader = signal<boolean>(true);
  readonly recalcSubmitting = signal(false);
  readonly nameOverrides = signal<Record<string, string>>({});
  readonly confirmedOverrides = signal<Set<string>>(new Set());
  readonly verifyingNames = signal<Set<string>>(new Set());
  readonly localValidations = signal<Map<string, { status: OverrideStatus; expected_name?: string | null; fetched_name?: string | null }>>(new Map());
  // Persisted across parses so the override panel stays visible after a name moves from
  // "unresolved" → "has override" (otherwise the row would vanish and user couldn't fix a bad code).
  readonly unresolvedNameMeta = signal<Map<string, { occurrences: number; sample_dates: string[] }>>(new Map());

  private readonly fileInput = viewChild<ElementRef<HTMLInputElement>>('fileInput');
  private pollHandle: ReturnType<typeof setTimeout> | null = null;
  /** Set in ngOnDestroy: a late response (e.g. a commit landing after navigation) must not start polling. */
  private destroyed = false;
  private statusRequestInFlight = false;
  private upload$: Subscription | null = null;
  /** A ?type= change arrived while a commit was in flight and was not applied. */
  private urlTypeIgnored = false;

  constructor() {
    // 查看 on a 國泰 row of 通知 (`#cathay`): once the card shows the 國泰 answer (or its failure), it scrolls into view
    // and takes focus — once per fragment, as reward-rules' `#card-<id>`. On a phone the card is the page's last thing.
    // `#sinopac-futures` does the same for the 永豐期貨對帳單 card, on the futures answer.
    effect(() => {
      const fragment = this.fragment();
      const target = this.fragmentCards.find(c => c.fragment === fragment);
      if (!target) {
        this.shownFragment = null;
        this.stopWatchingUserMove();
        this.clearArrival();
        return;
      }
      if (fragment === this.shownFragment) {
        return;
      }
      // A new card fragment: the previous card's outline goes now, whether or not this one is shown (or answered yet).
      this.clearArrival();
      if (!target.answered()) {
        // The answer can take seconds: a user who starts using the page meanwhile keeps their place.
        this.watchForUserMove();
        return;
      }
      this.shownFragment = fragment;
      const moved = this.userMoved;
      this.stopWatchingUserMove();
      if (!moved) {
        afterNextRender(() => this.showCard(`${target.tag}#${target.fragment}`), { injector: this.injector });
      }
    });
    // The instance is reused when the sidebar links to /portfolio/import without a query: follow ?type= for its whole life.
    this.route.queryParamMap.pipe(takeUntilDestroyed()).subscribe(params => {
      const next = typeFromQuery(params.get('type'));
      if (next !== this.type() && !this.applyType(next)) this.urlTypeIgnored = true;
    });
  }

  /** Scrolls a status card (國泰每日對帳單, 永豐期貨對帳單) into view and focuses it (the host has tabindex -1). */
  private showCard(selector: string): void {
    const card = this.host.querySelector<HTMLElement>(selector);
    if (!card) {
      return;
    }
    // Focus that already sits on a control (moved without a key or pointer event) is the user's: leave it and the scroll.
    const active = document.activeElement;
    if (active && active !== document.body && active !== card && !card.contains(active)) {
      return;
    }
    card.scrollIntoView?.({ block: 'start' });
    card.focus({ preventScroll: true });
    // The arrival outline (the card's `.card-arrived` style), taken off after a few seconds so it fades.
    this.clearArrival();
    card.classList.add(CARD_ARRIVED_CLASS);
    this.arrived = card;
    this.arrivedTimer = setTimeout(() => this.clearArrival(), CARD_ARRIVED_MS);
  }

  private clearArrival(): void {
    if (this.arrivedTimer !== null) {
      clearTimeout(this.arrivedTimer);
      this.arrivedTimer = null;
    }
    this.arrived?.classList.remove(CARD_ARRIVED_CLASS);
    this.arrived = null;
  }

  /** While a card fragment waits for its answer: a key, a press or a scroll gesture anywhere cancels the jump. */
  private watchForUserMove(): void {
    if (this.userMoveWatch) {
      return;
    }
    const watch = new AbortController();
    this.userMoveWatch = watch;
    this.userMoved = false;
    const moved = () => {
      this.userMoved = true;
      watch.abort();
    };
    for (const type of ['pointerdown', 'keydown', 'wheel', 'touchmove']) {
      document.addEventListener(type, moved, { capture: true, passive: true, signal: watch.signal });
    }
  }

  private stopWatchingUserMove(): void {
    this.userMoveWatch?.abort();
    this.userMoveWatch = null;
    this.userMoved = false;
  }

  detectedFormatLabel(): string | null {
    const fmt = this.result()?.csv_format;
    if (fmt === 'cathay') return '國泰證券';
    if (fmt === 'generic') return '通用 CSV';
    return null;
  }

  ngOnInit(): void {
    // Refresh might have happened mid-recalc — surface the current state on mount.
    this.fetchRecalcStatus(/*startPollingIfRunning=*/ true);
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    this.stopPolling();
    this.stopWatchingUserMove();
    this.clearArrival();
  }

  /** From the 匯入類型 toggle: switch, then mirror the choice into ?type=. */
  onTypeSelect(value: string): void {
    const next = typeFromQuery(value);
    if (next === this.type() || !this.applyType(next)) return;
    this.router.navigate([], { queryParams: { type: next }, replaceUrl: true });
  }

  onHeaderChange(hasHeader: boolean): void {
    if (this.busy()) return;
    this.reparse(() => this.hasHeader.set(hasHeader));
  }

  replaceFile(): void {
    this.fileInput()?.nativeElement.click();
  }

  /** Clears result/overrides and re-previews the selected file with the new type; false while a commit is in flight. */
  private applyType(next: ImportType): boolean {
    if (this.committing()) return false;
    if (this.busy()) {
      // A stale preview must not land in the new type's result.
      this.upload$?.unsubscribe();
      this.busy.set(false);
    }
    this.reparse(() => this.type.set(next));
    return true;
  }

  private reparse(change: () => void): void {
    const file = this.file();
    this.onClear();
    change();
    if (file) this.onSelect({ files: [file] });
  }

  onSelect(event: { files: File[] }): void {
    if (this.busy()) return;
    this.onClear();
    const next = event.files?.[0] ?? null;
    this.file.set(next);
    if (next) {
      this.preview();
    }
  }

  onNativeFileChange(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    this.onSelect({ files: [file] });
    input.value = '';
  }

  onDrop(event: DragEvent): void {
    event.preventDefault();
    const file = event.dataTransfer?.files?.[0];
    if (file) {
      this.onSelect({ files: [file] });
    }
  }

  onDragOver(event: DragEvent): void {
    event.preventDefault();
  }

  onClear(): void {
    if (this.busy()) return;
    this.file.set(null);
    this.result.set(null);
    this.brokerResult.set(null);
    this.uploadErrors.set([]);
    this.uploadDetail.set(null);
    this.committed.set(false);
    this.clearNativeInput();
    this.nameOverrides.set({});
    this.confirmedOverrides.set(new Set());
    this.verifyingNames.set(new Set());
    this.localValidations.set(new Map());
    this.unresolvedNameMeta.set(new Map());
  }

  /** After a successful commit: drop the file and the native input, keep the committed result and its counts. */
  private clearFile(): void {
    this.file.set(null);
    this.clearNativeInput();
  }

  private clearNativeInput(): void {
    const input = this.fileInput()?.nativeElement;
    if (input) input.value = '';
  }

  readonly unresolvedRows = computed<UnresolvedName[]>(() => {
    const meta = this.unresolvedNameMeta();
    const overrides = this.nameOverrides();
    const names = new Set<string>([...meta.keys(), ...Object.keys(overrides)]);
    return Array.from(names).map(name => {
      const m = meta.get(name);
      return {
        name,
        occurrences: m?.occurrences ?? 0,
        sample_dates: m?.sample_dates ?? [],
      };
    });
  });

  readonly hasOverrideRows = computed<boolean>(() =>
    this.unresolvedNameMeta().size > 0 || Object.keys(this.nameOverrides()).length > 0,
  );

  trackByName = (_: number, u: { name: string }): string => u.name;

  setOverride(name: string, symbol: string): void {
    const trimmed = symbol.trim();
    const next = { ...this.nameOverrides() };
    if (trimmed) {
      next[name] = trimmed;
    } else {
      delete next[name];
    }
    this.nameOverrides.set(next);
    // Editing the override invalidates any prior confirmation + local validation for that name.
    const confirmed = new Set(this.confirmedOverrides());
    confirmed.delete(name);
    this.confirmedOverrides.set(confirmed);
    const local = new Map(this.localValidations());
    local.delete(name);
    this.localValidations.set(local);
    this.result.update(result => result ? {
      ...result, override_validations: result.override_validations?.filter(v => v.name !== name),
    } : null);
  }

  verifyName(name: string, sampleDates: string[]): void {
    const code = this.nameOverrides()[name]?.trim();
    if (!code) {
      this.toasts.error('請先填入代號');
      return;
    }
    const tradeDate = sampleDates?.[sampleDates.length - 1] || sampleDates?.[0];
    if (!tradeDate) {
      this.toasts.error('無樣本日期可驗證');
      return;
    }
    const pending = new Set(this.verifyingNames());
    pending.add(name);
    this.verifyingNames.set(pending);
    this.portfolioService.verifyOverrideSymbol(name, code, tradeDate).pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: result => {
        const local = new Map(this.localValidations());
        local.set(name, {
          status: result.status,
          expected_name: result.expected_name,
          fetched_name: result.fetched_name,
        });
        this.localValidations.set(local);
        const next = new Set(this.verifyingNames());
        next.delete(name);
        this.verifyingNames.set(next);
      },
      error: err => {
        const next = new Set(this.verifyingNames());
        next.delete(name);
        this.verifyingNames.set(next);
        this.toasts.error(toastText('驗證失敗', importErrorDetail(err)));
      },
    });
  }

  isVerifying(name: string): boolean {
    return this.verifyingNames().has(name);
  }

  toggleConfirm(name: string, checked: boolean): void {
    const next = new Set(this.confirmedOverrides());
    if (checked) {
      next.add(name);
    } else {
      next.delete(name);
    }
    this.confirmedOverrides.set(next);
  }

  pendingOverrideCount(): number {
    const meta = this.unresolvedNameMeta();
    const overrides = this.nameOverrides();
    let pending = 0;
    for (const name of meta.keys()) {
      if (!overrides[name]?.trim()) pending += 1;
    }
    return pending;
  }

  validationFor(name: string): { status: OverrideStatus; expected_name?: string | null; fetched_name?: string | null } | null {
    // Latest backend response wins so post-commit (where the server actually
    // verified during the import) supersedes any stale local-per-row state.
    // Local cache only fills the gap before the next preview/commit lands.
    return this.result()?.override_validations?.find(v => v.name === name)
      ?? this.localValidations().get(name)
      ?? null;
  }

  validationIcon(status: OverrideStatus): { icon: string; color: string; label: string } {
    switch (status) {
      case 'verified':
      case 'user_overridden':
        return { icon: 'pi pi-check-circle', color: '#2ecc71', label: '已驗證' };
      case 'name_mismatch':
        return { icon: 'pi pi-exclamation-triangle', color: '#f1c40f', label: '名稱不符' };
      case 'not_traded_on_date':
        return { icon: 'pi pi-exclamation-triangle', color: '#e67e22', label: '當日無交易' };
      case 'fetch_failed':
        return { icon: 'pi pi-question-circle', color: '#95a5a6', label: '查詢失敗' };
    }
  }

  needsConfirm(status: OverrideStatus): boolean {
    return status === 'name_mismatch' || status === 'not_traded_on_date' || status === 'fetch_failed';
  }

  preview(): void {
    this.upload(true);
  }

  commit(): void {
    if (this.confirmationMissing()) return;
    const unverified = this.unverifiedOverrideNames();
    if (unverified.length === 0) {
      this.upload(false);
      return;
    }
    this.confirmationService.confirm({
      header: '尚有代號未驗證',
      message:
        `您填了 ${Object.keys(this.nameOverrides()).length} 個代號，其中 ${unverified.length} 個尚未通過驗證` +
        `（${unverified.slice(0, 3).join('、')}${unverified.length > 3 ? '…' : ''}）。` +
        '系統會在匯入時自動驗證，未通過的列將被略過。確定送出？',
      acceptLabel: '仍要送出',
      rejectLabel: '取消',
      acceptButtonStyleClass: 'p-button-warning',
      accept: () => this.upload(false),
    });
  }

  private unverifiedOverrideNames(): string[] {
    const overrides = this.nameOverrides();
    const localValidations = this.localValidations();
    const remoteValidations = this.result()?.override_validations ?? [];
    const passed = new Set<string>();
    for (const [name, v] of localValidations.entries()) {
      if (v.status === 'verified' || v.status === 'user_overridden') passed.add(name);
    }
    for (const v of remoteValidations) {
      if (v.status === 'verified' || v.status === 'user_overridden') passed.add(v.name);
    }
    return Object.keys(overrides).filter(n => overrides[n].trim() && !passed.has(n));
  }

  retryRecalc(): void {
    if (this.recalcSubmitting()) return;
    const state = this.recalcStatus().state;
    if (state === 'completed') return;
    if (state === 'running') {
      // Already running: the consumed 失敗 toast is answered with the 進行中 toast, not silence.
      this.recalcToastId = this.toasts.progress('資料重算執行中…');
      return;
    }
    this.recalcSubmitting.set(true);
    this.portfolioService.triggerRecalc().pipe(finalize(() => this.recalcSubmitting.set(false))).subscribe({
      next: () => {
        this.center.invalidate();
        this.recalcToastId = this.toasts.progress('資料重算執行中…');
        this.startPolling();
      },
      error: err => {
        // The trigger may have started the chain.
        this.center.invalidate();
        this.recalcFailToastId = this.toasts.error(toastText('重算觸發失敗', importErrorDetail(err)), {
          retry: retryOnNetwork(err, () => this.retryRecalc()),
        });
      },
    });
  }

  private upload(dryRun: boolean): void {
    const file = this.file();
    if (!file) {
      this.toasts.error('請先選擇 CSV');
      return;
    }
    this.sendUpload({
      file,
      type: this.type(),
      dryRun,
      hasHeader: this.hasHeader(),
      overrides: { ...this.nameOverrides() },
      confirmed: Array.from(this.confirmedOverrides()),
      confirmation: dryRun ? null : confirmationOf(this.activeResult()),
    });
  }

  /**
   * Sends `req` as captured. Its result lands on the page only while the page still shows the same file and type;
   * otherwise only the toast (and the history record of a commit) shows it, so a newly picked file keeps its preview.
   */
  private sendUpload(req: UploadRequest): void {
    if (this.busy()) return;
    const { file, type, dryRun } = req;
    const apply = this.file() === file && this.type() === type;
    this.busy.set(true);
    if (apply) {
      this.uploadErrors.set([]);
      this.uploadDetail.set(null);
      // 重新預覽 after a commit returns to step 2 and re-arms 確認匯入 with the new count.
      if (dryRun) this.committed.set(false);
    }
    if (!dryRun) this.committing.set(true);
    // Every commit outcome lands in the device-local history (Decision 8); dry-runs do not.
    const record = (res: ImportResult | BrokerCsvImportResult | null, err: unknown) => {
      if (!dryRun) this.history.record(classifyCommit(res, err, file.name, type, new Date()));
    };
    const error = (err: unknown) => {
      record(null, err);
      this.onUploadError(err, req, apply);
      this.settle(dryRun);
    };
    const confirmation: [] | [string] = req.confirmation ? [req.confirmation] : [];
    // 券商對帳單 detects its own header and never takes name overrides.
    this.upload$ = type === 'broker'
      ? this.portfolioService.uploadBrokerCsv(file, dryRun, ...confirmation).subscribe({
        next: r => {
          record(r, null);
          this.onBrokerResult(r, dryRun, apply);
          this.settle(dryRun);
        },
        error,
      })
      : this.portfolioService.uploadCsv(type, file, dryRun, req.hasHeader, req.overrides, req.confirmed, ...confirmation).subscribe({
        next: r => {
          record(r, null);
          this.onCsvResult(r, type, dryRun, apply);
          this.settle(dryRun);
        },
        error,
      });
  }

  /**
   * After a response: a commit leaves 匯入中 (step 3 stays via `committed` on success). A ?type= change ignored during the
   * commit is answered by writing the current type back, so the URL and the toggle agree and the commit result stays.
   */
  private settle(dryRun: boolean): void {
    if (dryRun) return;
    this.committing.set(false);
    // Success or error (it may have committed): the recalc chain and the device's last attempt changed.
    this.center.invalidate();
    if (!this.urlTypeIgnored) return;
    this.urlTypeIgnored = false;
    if (typeFromQuery(this.route.snapshot.queryParamMap.get('type')) !== this.type()) {
      this.router.navigate([], { queryParams: { type: this.type() }, replaceUrl: true });
    }
  }

  private onBrokerResult(result: BrokerCsvImportResult, dryRun: boolean, apply: boolean): void {
    this.busy.set(false);
    if (apply) {
      this.brokerResult.set(result);
      if (!dryRun) this.committed.set(true);
    }
    const clean = result.errors.length === 0 && result.counts.rejected === 0;
    const text = toastText(dryRun ? '預覽完成' : '匯入完成', brokerCountSummary(result));
    if (clean) this.toasts.done(text);
    else this.toasts.error(text);
    if (apply && !dryRun && clean) this.clearFile();
  }

  private onUploadError(err: unknown, req: UploadRequest, apply: boolean): void {
    this.busy.set(false);
    if (apply) {
      this.uploadErrors.set(extractImportErrors(err));
      this.uploadDetail.set(importErrorText(err));
      if (needsNewPreview(err)) {
        this.result.set(null);
        this.brokerResult.set(null);
      }
    }
    this.toasts.error(toastText('匯入失敗', importErrorDetail(err)), {
      retry: retryOnNetwork(err, () => this.sendUpload(req)),
    });
  }

  private onCsvResult(result: ImportResult, type: ImportType, dryRun: boolean, apply: boolean): void {
    this.busy.set(false);
    if (apply) {
      this.result.set(result);
      if (!dryRun) this.committed.set(true);
    }
    // Accumulate unresolved-name metadata so the override panel persists even after
    // the user types an override (which removes the name from result.unresolved_names).
    if (apply && result.unresolved_names && result.unresolved_names.length > 0) {
      const merged = new Map(this.unresolvedNameMeta());
      for (const u of result.unresolved_names) {
        const prior = merged.get(u.name);
        const sampleDates = (prior?.sample_dates?.length ?? 0) >= (u.sample_dates?.length ?? 0)
          ? prior!.sample_dates
          : u.sample_dates;
        merged.set(u.name, {
          occurrences: Math.max(prior?.occurrences ?? 0, u.occurrences ?? 0),
          sample_dates: sampleDates,
        });
      }
      this.unresolvedNameMeta.set(merged);
    }
    const summary = dryRun ? '預覽完成' : '匯入完成';
    // A dry run reads the preview counts (Cathay dry runs leave created / skipped_duplicates at 0); a commit the wire counters.
    const parts = dryRun
      ? [`已解析 ${result.parsed} 筆`, previewCountSummary(type, result, result.csv_format ?? null)]
      : [`已解析 ${result.parsed} 筆`, `已新增 ${result.created} 筆`, `重複略過 ${result.skipped_duplicates} 筆`, `錯誤 ${result.errors.length} 筆`];
    if (!dryRun && result.rehashed && result.rehashed > 0) {
      parts.push(`更新 ${result.rehashed} 筆`);
    }
    const covered = importCounts(type, result, result.csv_format ?? null).covered;
    if (!dryRun && covered > 0) {
      parts.push(`對帳單已涵蓋 ${covered} 筆`);
    }
    if (result.skipped_unresolved && result.skipped_unresolved > 0) {
      parts.push(`未識別股名 ${result.skipped_unresolved} 筆（請於下方填代號）`);
    }
    if (result.skipped_unverified && result.skipped_unverified > 0) {
      parts.push(`代號未驗證 ${result.skipped_unverified} 筆（請於下方確認）`);
    }
    const detail = parts.join('；');
    const clean =
      result.errors.length === 0 && (result.skipped_unresolved ?? 0) === 0 && (result.skipped_unverified ?? 0) === 0;
    const text = toastText(summary, detail);
    const recalc = !dryRun && result.recalc_scheduled;
    if (recalc && clean && !this.destroyed) {
      this.recalcToastId = this.toasts.progress(`${text}；資料重算執行中…`);
    } else if (clean) {
      this.toasts.done(text);
    } else {
      this.toasts.error(text);
    }
    if (apply && !dryRun && clean) this.clearFile();
    if (recalc) this.startPolling();
  }

  private startPolling(): void {
    if (this.destroyed) return;
    this.stopPolling();
    this.fetchRecalcStatus(true);
  }

  private scheduleNextPoll(): void {
    if (this.destroyed) return;
    this.stopPolling();
    this.pollHandle = setTimeout(() => this.fetchRecalcStatus(false), POLL_INTERVAL_MS);
  }

  private stopPolling(): void {
    if (this.pollHandle !== null) {
      clearTimeout(this.pollHandle);
      this.pollHandle = null;
    }
  }

  private fetchRecalcStatus(startPollingIfRunning: boolean): void {
    // In-flight guard: a slow status response must not race a freshly-fired one.
    // The chained setTimeout below only schedules the next poll after the current
    // request settles, so this guard is mainly belt-and-suspenders for the
    // ngOnInit + post-commit double-call edges.
    if (this.statusRequestInFlight) {
      // A restart must not die with the guard: poll again once the pending read settles.
      if (startPollingIfRunning) this.restartPollAfterInFlight = true;
      return;
    }
    this.statusRequestInFlight = true;
    this.portfolioService.getRecalcStatus().pipe(
      takeUntilDestroyed(this.destroyRef),
      finalize(() => {
        this.statusRequestInFlight = false;
        if (this.restartPollAfterInFlight) {
          this.restartPollAfterInFlight = false;
          this.startPolling();
        }
      }),
    ).subscribe({
      next: status => {
        const prevState = this.recalcStatus().state;
        this.recalcStatus.set(status);
        // The chain this page watched has ended (completed / partial / failed): the 匯入 task and dot follow now.
        if (prevState === 'running' && status.state !== 'running') this.center.invalidate();
        // A newer status supersedes a 失敗 toast that still offers 重試; the same unresolved failure does not.
        const prevFailKey = this.recalcFailKey;
        const sameFailure = status.state === 'partial' && prevFailKey !== null
          && prevFailKey === `partial|${retryableSteps(status).map(s => s.name).sort().join(',')}`;
        if (!sameFailure) {
          if (this.recalcFailToastId !== null) this.toasts.dismiss(this.recalcFailToastId);
          this.recalcFailToastId = null;
          this.recalcFailKey = null;
        }
        if (status.state === 'running') {
          // Keep polling as long as we were polling already (prevState=running),
          // or the caller explicitly asked us to start (ngOnInit / startPolling).
          if (startPollingIfRunning || prevState === 'running') {
            this.scheduleNextPoll();
          }
          return;
        }
        // Settled: the page's 進行中 toast ends here; a result toast only on a transition out of 'running'.
        // (status.state is narrowed away from 'running' by the early return above.)
        const justFinished = prevState === 'running';
        if (this.recalcToastId !== null) this.toasts.dismiss(this.recalcToastId);
        this.recalcToastId = null;
        if (status.state === 'completed' && justFinished) {
          this.toasts.done('資料重算完成');
        } else if (status.state === 'partial' && !sameFailure && (justFinished || prevFailKey !== null)) {
          const retryable = retryableSteps(status);
          const deferred = (status.steps ?? []).some(s => (s.detail?.deferred_events?.length ?? 0) > 0);
          const deferredNote = '；歷史股利權益已記錄，請至股利頁確認實際收款';
          this.recalcFailKey = `partial|${retryable.map(s => s.name).sort().join(',')}`;
          if (retryable.length > 0) {
            const labels = retryable.map(s => labelOf(RECALC_STEP_LABEL, s.name)).join(', ');
            this.recalcFailToastId = this.toasts.error(
              `資料重算尚未完成（失敗步驟：${labels}）` + (deferred ? deferredNote : ''),
              { retry: () => this.retryRecalc() },
            );
          } else if (deferred) {
            this.toasts.error('資料重算尚未完成：歷史股利權益已記錄。請至股利頁確認實際收款；重算不會自動入帳。');
          } else {
            // Nothing says which step stopped: neutral text, a re-run may still help.
            this.recalcFailToastId = this.toasts.error('資料重算尚未完成（失敗步驟：未知）', { retry: () => this.retryRecalc() });
          }
        } else if (status.state === 'failed' && justFinished) {
          const firstError = (status.steps ?? []).find(s => s.error)?.error ?? '未知錯誤';
          this.toasts.error(toastText('資料重算失敗', firstError));
        }
        if (status.quote_refresh?.state === 'running') {
          this.scheduleNextPoll();
          return;
        }
        this.stopPolling();
      },
      error: () => {
        // Status endpoint failing should not loop forever, and should not leave
        // the banner stuck on 'running' (which would mislead the user into
        // thinking work is still happening).
        this.recalcStatus.update(prev =>
          prev.state === 'running' ? { ...prev, state: 'failed' } : prev,
        );
        if (this.recalcToastId !== null) this.toasts.dismiss(this.recalcToastId);
        this.recalcToastId = null;
        this.recalcFailKey = null;
        this.recalcFailToastId = this.toasts.error('無法取得重算狀態', { retry: () => this.startPolling() });
        this.stopPolling();
      },
    });
  }

  parsedCount(): number {
    return this.counts().parsed;
  }
}
