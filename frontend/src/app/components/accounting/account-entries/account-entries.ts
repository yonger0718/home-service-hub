import { ChangeDetectionStrategy, Component, DestroyRef, ElementRef, OnInit, computed, effect, inject, signal, untracked, viewChild } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { SkeletonComponent } from '../skeleton/skeleton';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { NgTemplateOutlet } from '@angular/common';

import { AccountDetail, AccountPeriodSummary, ENTRY_KIND_LABELS, EntryKind, LedgerEntry } from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { HeaderBellComponent } from '../../shell/header-bell/header-bell';
import { AccountIconComponent } from '../account-icon/account-icon';
import { injectToasts } from '../../../services/toast.service';
import { guardedRetry } from '../../../services/toast-retry';
import { LOGO_ACCEPT, logoFileTooLarge, logoUploadErrorMessage } from '../logo-upload-errors';
import { AccountingLayoutComponent } from '../accounting-layout/accounting-layout';
import { KIND_PILLS, KindPill, colorOf, fxLine, iconOf } from '../accounting-ui';
import { Period, periodLabel, shiftPeriod, statementPeriod } from '../cycle';
import { todayIso } from '../dates';
import { schedulePill } from '../schedule-math';
import { GroupNavState, entryCommands, groupCommands, listOpenState } from '../split-group/group-nav';
import { formatMoney } from '../format';
import { PassbookItem, batchSub, foldPassbook } from '../reward-batch';
import { reviewTitle } from '../review-reason';

export const PAGE_SIZE = 200;

@Component({
  selector: 'app-accounting-account-entries',
  standalone: true,
  imports: [RouterLink, NgTemplateOutlet, SkeletonComponent, AccountIconComponent, HeaderBellComponent],
  templateUrl: './account-entries.html',
  styleUrls: ['../filters.scss', './account-entries.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AccountingAccountEntriesComponent implements OnInit {
  private accountingService = inject(AccountingService);
  private route = inject(ActivatedRoute);
  private destroyRef = inject(DestroyRef);
  private readonly toasts = injectToasts();
  private readonly layout = inject(AccountingLayoutComponent, { optional: true });
  private readonly router = inject(Router);
  private requestId = 0;
  private summaryRequestId = 0;
  private masterRequestId = 0;

  /** From `paramMap` (observable): at ≥ 760 px the pane reuses this component when only `:id` changes (Task 21). */
  readonly accountId = signal(0);
  readonly today = todayIso();
  readonly uploadingLogo = signal(false);
  readonly logoFile = viewChild.required<ElementRef<HTMLInputElement>>('logoFile');
  protected readonly LOGO_ACCEPT = LOGO_ACCEPT;
  readonly account = signal<AccountDetail | null>(null);
  readonly masterAccount = signal<AccountDetail | null>(null);
  /**
   * The third tile's label. A combined card's payments are booked on its master, so its own balance is the purchases
   * added up so far and not an amount owed: it reads 累計消費 there (also when the master could not be read).
   */
  readonly balanceLabel = computed(() => {
    const account = this.account();
    const master = account?.combined_account_id;
    return account && master !== null && master !== undefined && master !== account.id ? '累計消費' : '餘額';
  });
  readonly period = signal<Period | null>(null);
  /** Header totals of the whole period from `GET /accounts/{id}/summary`; never derived from the loaded page. */
  readonly periodSummary = signal<AccountPeriodSummary | null>(null);
  readonly currency = computed(() => this.periodSummary()?.currency ?? this.account()?.currency ?? 'TWD');
  readonly entries = signal<LedgerEntry[]>([]);
  /** Entry open in the pane: its row is marked, as on the timeline. */
  readonly selectedId = computed(() => this.layout?.selectedEntryId() ?? null);
  /** With a group view routed, the split of the routed member: every row of it on this page is marked. */
  private readonly selectedGroupId = computed(() => {
    if (!this.layout?.groupViewOpen()) {
      return null;
    }
    const id = this.selectedId();
    const group = this.entries().find(entry => entry.id === id)?.group;
    return group?.kind === 'split' ? group.id : null;
  });
  readonly total = signal(0);
  readonly loading = signal(true);
  readonly loadError = signal(false);
  readonly kind = signal<EntryKind | null>(null);
  readonly q = signal<string | null>(null);
  readonly dateFrom = signal<string | null>(null);
  readonly dateTo = signal<string | null>(null);
  readonly hasMore = computed(() => this.entries().length < this.total());

  readonly range = computed(() => ({
    from: this.dateFrom() ?? this.period()?.start ?? null,
    to: this.dateTo() ?? this.period()?.end ?? null,
  }));
  readonly periodText = computed(() => {
    const period = this.period();
    return period ? periodLabel(period) : '';
  });
  readonly periodYear = computed(() => this.period()?.end.slice(0, 4) ?? '');

  readonly kindOptions = Object.entries(ENTRY_KIND_LABELS) as [EntryKind, string][];
  readonly formatMoney = formatMoney;
  readonly reviewTitle = reviewTitle;
  readonly batchSub = batchSub;
  /** #304: the rows newest first with each engine reward batch folded at its newest member. */
  readonly items = computed<PassbookItem[]>(() => {
    // A search or a kind filter other than 回饋 may keep only some rows of a batch: list them unfolded then.
    const kind = this.kind();
    return foldPassbook(this.entries(), !this.q() && (kind === null || kind === 'reward'));
  });
  /** #304: keys of the batch rows expanded in place (a session-only view state). */
  readonly expandedBatches = signal<ReadonlySet<string>>(new Set());

  isExpanded(key: string): boolean {
    return this.expandedBatches().has(key);
  }

  /** A collapsed batch row stands for its members: it is marked while one of them is open in the pane. */
  batchSelected(item: PassbookItem): boolean {
    return item.kind === 'batch' && !this.isExpanded(item.key) && item.members.some(member => this.isSelected(member));
  }

  toggleBatch(key: string): void {
    const next = new Set(this.expandedBatches());
    if (!next.delete(key)) {
      next.add(key);
    }
    this.expandedBatches.set(next);
  }
  readonly schedulePill = schedulePill;
  readonly iconOf = iconOf;
  readonly colorOf = colorOf;

  pickLogoFile(): void {
    if (this.uploadingLogo()) {
      return;
    }
    this.logoFile().nativeElement.click();
  }

  onLogoFile(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) {
      return;
    }
    if (logoFileTooLarge(file)) {
      this.toasts.error('圖片太大（上限 5 MB）');
      return;
    }
    this.sendLogo(this.accountId(), file);
  }

  private readonly logoInFlight = new Set<number>();
  private readonly logoFailToast = new Map<number, number>();

  /**
   * The upload and its error handling, one at a time per account. Starting one dismisses that account's older 失敗
   * toast (its stale 重試 would overwrite the newer logo); 重試 re-sends the same file to the same account.
   */
  private sendLogo(id: number, file: File): void {
    if (this.logoInFlight.has(id)) {
      return;
    }
    const older = this.logoFailToast.get(id);
    if (older !== undefined) {
      this.toasts.dismiss(older);
      this.logoFailToast.delete(id);
    }
    this.logoInFlight.add(id);
    this.uploadingLogo.set(true);
    const settle = (): void => {
      this.logoInFlight.delete(id);
      this.uploadingLogo.set(this.logoInFlight.size > 0);
    };
    this.accountingService.uploadAccountLogo(id, file).pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: detail => {
        if (detail.id === id && id === this.accountId()) {
          this.account.set(detail);
        }
      },
      error: err => {
        settle();
        if (id === this.accountId()) {
          const text = logoUploadErrorMessage(err);
          const remember = (toastId: number): void => void this.logoFailToast.set(id, toastId);
          remember(this.toasts.error(text, {
            retry: guardedRetry(err, this.toasts, text, () => this.logoInFlight.has(id), () => this.sendLogo(id, file), remember),
          }));
        }
      },
      complete: settle,
    });
  }

  constructor() {
    // Period totals: on every period change (account switch, ‹ ›) and after any entry write.
    effect(() => {
      const period = this.period();
      const accountId = this.accountId();
      this.accountingService.entriesChanged();
      if (!period || !accountId) {
        return;
      }
      untracked(() => this.loadSummary(accountId, period));
    });

    // Rows: after an entry write (e.g. the entry form saving beside this pane), reload page 1 of the current
    // account / period / filters, keeping the old rows until the new page lands, as the timeline does.
    let seenEntriesChange = this.accountingService.entriesChanged();
    effect(() => {
      const change = this.accountingService.entriesChanged();
      if (change === seenEntriesChange) {
        return;
      }
      seenEntriesChange = change;
      untracked(() => {
        if (this.account() && this.period()) {
          this.load(true, true);
        }
      });
    });
  }

  ngOnInit(): void {
    this.route.paramMap.pipe(takeUntilDestroyed(this.destroyRef)).subscribe(params => {
      // Drop any page still in flight for the previous account.
      this.requestId++;
      this.summaryRequestId++;
      this.masterRequestId++;
      this.accountId.set(Number(params.get('id')));
      this.account.set(null);
      this.masterAccount.set(null);
      this.period.set(null);
      this.periodSummary.set(null);
      this.kind.set(null);
      this.q.set(null);
      this.dateFrom.set(null);
      this.dateTo.set(null);
      this.entries.set([]);
      this.total.set(0);
      this.loadError.set(false);
      this.loading.set(true);
      this.loadAccount();
    });
  }

  private loadAccount(): void {
    const accountId = this.accountId();
    this.accountingService.getAccount(accountId).subscribe({
      next: account => {
        // The pane is reused across :id changes; drop a response for an account no longer shown.
        if (accountId !== this.accountId()) {
          return;
        }
        this.account.set(account);
        if (account.combined_account_id !== null && account.combined_account_id !== undefined && account.combined_account_id !== account.id) {
          this.loadMasterAccount(account.combined_account_id, account);
        } else {
          this.masterAccount.set(null);
          this.period.set(statementPeriod(account.closing_day ?? null, this.today));
          this.load(true);
        }
      },
      error: () => {
        if (accountId === this.accountId()) {
          this.loadError.set(true);
          this.loading.set(false);
        }
      },
    });
  }

  private loadMasterAccount(masterId: number, account: AccountDetail): void {
    const id = ++this.masterRequestId;
    const accountId = account.id;
    this.accountingService.getAccount(masterId).subscribe({
      next: master => {
        if (id !== this.masterRequestId || accountId !== this.accountId()) {
          return;
        }
        this.masterAccount.set(master);
        this.period.set(statementPeriod(master.closing_day ?? null, this.today));
        this.load(true);
      },
      error: () => {
        if (id !== this.masterRequestId || accountId !== this.accountId()) {
          return;
        }
        this.masterAccount.set(null);
        this.period.set(statementPeriod(account.closing_day ?? null, this.today));
        this.load(true);
      },
    });
  }

  /** 重試: page 1 of the current filters, or the account itself when it never arrived. */
  retry(): void {
    if (this.account()) {
      this.load(true);
    } else {
      this.loadError.set(false);
      this.loading.set(true);
      this.loadAccount();
    }
  }

  private loadSummary(accountId: number, period: Period): void {
    const id = ++this.summaryRequestId;
    this.periodSummary.set(null);
    this.accountingService.getAccountSummary(accountId, period.start, period.end).subscribe({
      next: summary => {
        if (id === this.summaryRequestId) {
          this.periodSummary.set(summary);
        }
      },
      error: () => {
        if (id === this.summaryRequestId) {
          this.periodSummary.set(null);
        }
      },
    });
  }

  /** `keepRows`: on a reset, leave the current rows on screen until the new first page lands. */
  load(reset: boolean, keepRows = false): void {
    // No period yet: a combined card is still waiting for its master's closing day. That answer starts the load,
    // with whatever filters were set meanwhile, so a filter change must not fetch rows without period bounds.
    if (!this.period()) {
      return;
    }
    const id = ++this.requestId;
    if (reset && !keepRows) {
      this.entries.set([]);
      this.total.set(0);
    }
    this.loading.set(true);
    this.loadError.set(false);
    const range = this.range();
    this.accountingService
      .getEntries(this.accountId(), {
        limit: PAGE_SIZE,
        offset: reset ? 0 : this.entries().length,
        kind: this.kind(),
        date_from: range.from,
        date_to: range.to,
        q: this.q(),
      })
      .subscribe({
        next: page => {
          if (id !== this.requestId) {
            return;
          }
          this.entries.set(reset ? page.items : [...this.entries(), ...page.items]);
          this.total.set(page.total);
          this.loading.set(false);
        },
        error: () => {
          if (id !== this.requestId) {
            return;
          }
          this.loadError.set(true);
          this.loading.set(false);
        },
      });
  }

  movePeriod(delta: number): void {
    const account = this.account();
    const period = this.period();
    if (!account || !period) {
      return;
    }
    const master = this.masterAccount();
    const closingDay = master ? (master.closing_day ?? null) : (account.closing_day ?? null);
    this.period.set(shiftPeriod(closingDay, period, delta));
    this.dateFrom.set(null);
    this.dateTo.set(null);
    this.load(true);
  }

  setKind(value: string): void {
    this.kind.set(value ? (value as EntryKind) : null);
    this.load(true);
  }

  setQuery(value: string): void {
    this.q.set(value.trim() || null);
    this.load(true);
  }

  setDateFrom(value: string): void {
    this.dateFrom.set(value || null);
    this.load(true);
  }

  setDateTo(value: string): void {
    this.dateTo.set(value || null);
    this.load(true);
  }

  /** The routed entry, or a member of the split whose group view is routed. */
  isSelected(entry: LedgerEntry): boolean {
    const group = this.selectedGroupId();
    return entry.id === this.selectedId() || (group !== null && entry.group?.id === group);
  }

  /** A split member opens its 多類別 group view (the passbook stays in the URL); any other row its detail. */
  rowCommands(entry: LedgerEntry): (string | number)[] {
    return entry.group?.kind === 'split' ? groupCommands(entry.id, this.accountId()) : entryCommands(entry.id, this.accountId());
  }

  /**
   * The passbook is the history entry below a group view opened from it, but only while the passbook itself is the
   * page on screen (in the wide layout a detail may be open beside it).
   */
  rowState(entry: LedgerEntry): GroupNavState | undefined {
    if (entry.group?.kind !== 'split') {
      return undefined;
    }
    return listOpenState(this.layout?.currentPath() ?? this.router.url, `/accounting/accounts/${this.accountId()}`);
  }

  title(entry: LedgerEntry): string {
    return entry.name || entry.category?.split('/').pop() || ENTRY_KIND_LABELS[entry.kind];
  }

  subtitle(entry: LedgerEntry): string {
    return [entry.merchant || entry.counterparty, ...(entry.tags ?? []).map(tag => `#${tag}`)].filter(Boolean).join(' · ');
  }

  originalLine(entry: LedgerEntry): string | null {
    return fxLine(entry);
  }

  kindPill(entry: LedgerEntry): KindPill | null {
    return KIND_PILLS[entry.kind] ?? null;
  }
}
