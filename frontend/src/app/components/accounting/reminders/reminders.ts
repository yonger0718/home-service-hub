import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  Injector,
  afterNextRender,
  computed,
  effect,
  inject,
  signal,
  untracked,
} from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Observable, catchError, forkJoin, of } from 'rxjs';

import {
  Counterparty, DEFAULT_CATEGORY_ICONS, DebtReviewItem, DebtReviewPage, LedgerAccount, LedgerEntry, ScheduleDefinition, ScheduleInstance,
} from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { BusinessCalendarService } from '../../../services/business-calendar.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { injectToasts } from '../../../services/toast.service';
import { scheduleActionError } from '../http-errors';
import { isHandledKey } from '../accounting-ui';
import { BillingEvent, billingCards, dueCountdown, reminderDues } from '../billing/billing-math';
import { AccountIconComponent } from '../account-icon/account-icon';
import { BillState, BillingService, estimateMark } from '../billing/billing.service';
import { AppInboxHandledListComponent } from '../inbox/handled-list/handled-list';
import { AppInboxPanelComponent } from '../inbox/inbox-panel/inbox-panel';
import { InboxOut } from '../inbox/inbox.model';
import { InboxService } from '../inbox/inbox.service';
import { StatementSummary } from '../statements/statement.model';
import { reconProgress, statementForPeriod } from '../statements/statement-view';
import { StatementsService } from '../statements/statements.service';
import { daysBetween, shortDate, slashDate, todayIso } from '../dates';
import { formatMoney, formatSigned, sameDecimal } from '../format';
import { debtActorLabel } from '../debt-events';
import { TimelineRow, buildDays } from '../timeline/timeline';
import { DefinitionRow, QueueRow, definitionRows, queueRows } from './schedule-queue';
import { ScheduleSheetComponent } from './schedule-sheet/schedule-sheet';
import { HeaderBellComponent } from '../../shell/header-bell/header-bell';
import { BannerComponent } from '../../ui/banner/banner';
import { focusPageIfLost, focusRetryIfLost } from '../retry-focus';

/** Open receivables / payables read for the counts and dates, and per expanded counterparty. */
export const REMINDER_ENTRY_LIMIT = 500;

/** A timeline row with the reminder centre's optional remaining slot. */
export type ReminderEntryRow = TimelineRow & { remaining: DebtRemaining | null };

export type ReminderTab = 'all' | 'todo' | 'cards' | 'debts' | 'pending';

export const REMINDER_TABS: { key: ReminderTab; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'todo', label: '待處理' },
  { key: 'cards', label: '信用卡帳單' },
  { key: 'debts', label: '借還款追蹤' },
  { key: 'pending', label: '待完成交易' },
];

export function isReminderTab(value: string | null): value is ReminderTab {
  return REMINDER_TABS.some(option => option.key === value);
}

/** 對帳 k/n for the imported statement of this billing cycle. The chip is a sibling of the row, not inside it. */
export interface ReconChip {
  statementId: number;
  k: number;
  n: number;
}

export interface CardReminder {
  accountId: number;
  name: string;
  icon: string | null;
  logo: string | null;
  logoHash: string | null;
  currency: string;
  /** Billing cycle end, matched to `account_statement.period_end`. */
  periodEnd: string;
  due: string;
  /** `MM/DD 截止`, plus ` · MM/DD 扣款` when the bank debits on a later business day. */
  dueText: string;
  /** 應繳 is the ledger's estimate (no bank statement matched the cycle): its figure carries the 估算 mark. */
  estimated: boolean;
  figures: { label: string; text: string }[];
  /** Counted to the debit day (`BillState.payDate`), not the printed due date. */
  countdown: string;
  /** Past the debit day (negative tone) / debited today or tomorrow (warning tone). */
  overdue: boolean;
  soon: boolean;
  recon: ReconChip | null;
}

/** One side of a counterparty: what it owes the owner (應收) or what the owner owes it (應付). */
export interface DebtSide {
  kind: 'receivable' | 'payable';
  /** `應收 +$220 · +¥5,000` / `應付 −$100`, per currency. */
  totalText: string;
  countText: string;
}

export interface DebtReminder {
  id: number;
  name: string;
  /** 應收 then 應付; a side with nothing open is left out. */
  sides: DebtSide[];
}

/** The 借還款追蹤 filters: one 對象 and / or one side; null is 全部. */
export interface DebtFilter {
  counterpartyId: number | null;
  kind: DebtKind | null;
}

export type DebtKind = 'receivable' | 'payable';

export const DEBT_KIND_OPTIONS: { kind: DebtKind; label: string }[] = [
  { kind: 'receivable', label: '應收' },
  { kind: 'payable', label: '應付' },
];

/** The entries a 借還款追蹤 filter keeps (client-side, on the loaded rows). */
export function filterDebtEntries(entries: LedgerEntry[], filter: DebtFilter): LedgerEntry[] {
  return entries.filter(
    entry =>
      (filter.counterpartyId === null || entry.counterparty_id === filter.counterpartyId) &&
      (filter.kind === null || entry.kind === filter.kind),
  );
}

/** A debt original's remaining in the expanded rows (replaces the entry amount). */
export interface DebtRemaining {
  /** `+$170` / `−$100` (signed remaining) / `已結清`. */
  text: string;
  tone: 'in' | 'out' | 'muted';
  /** The entry's date, then `原始 $420 · 已收 $250` once something came back: `2026/09/01 · 原始 $420 · 已收 $250`. */
  detail: string;
}

/** What is left on an open receivable / payable original; `open_amount` falls back to the whole amount. */
function openOf(entry: LedgerEntry): number {
  return Number(entry.open_amount ?? Math.abs(Number(entry.amount)));
}

export function debtRemaining(entry: LedgerEntry): DebtRemaining | null {
  if (entry.kind !== 'receivable' && entry.kind !== 'payable') {
    return null;
  }
  if (entry.is_closed) {
    return { text: '已結清', tone: 'muted', detail: slashDate(entry.entry_date) };
  }
  const receivable = entry.kind === 'receivable';
  const open = openOf(entry);
  const original = Math.abs(Number(entry.amount));
  const back = Math.round((original - open) * 1e4) / 1e4;
  return {
    text: formatSigned(receivable ? open : -open, entry.currency),
    tone: receivable ? 'in' : 'out',
    detail:
      back > 0
        ? `${slashDate(entry.entry_date)} · 原始 ${formatMoney(original, entry.currency)} · ${receivable ? '已收' : '已還'} ${formatMoney(back, entry.currency)}`
        : slashDate(entry.entry_date),
  };
}

/** Cards with something left to pay on their current statement, soonest due first. */
export function cardReminders(
  bills: BillState[],
  accounts: Pick<LedgerAccount, 'id' | 'icon' | 'logo' | 'logo_hash'>[],
  today: string,
): CardReminder[] {
  const icons = new Map(accounts.map(account => [account.id, account.icon]));
  const logos = new Map(accounts.map(account => [account.id, account.logo]));
  const logoHashes = new Map(accounts.map(account => [account.id, account.logo_hash]));
  return bills
    .filter(bill => bill.remaining > 0)
    .sort((a, b) => a.due.localeCompare(b.due) || a.accountId - b.accountId)
    .map(bill => {
      const days = daysBetween(today, bill.payDate);
      return {
        accountId: bill.accountId,
        name: bill.name,
        icon: icons.get(bill.accountId) ?? null,
        logo: logos.get(bill.accountId) ?? null,
        logoHash: logoHashes.get(bill.accountId) ?? null,
        currency: bill.currency,
        periodEnd: bill.period.end,
        due: bill.due,
        dueText: bill.payDate === bill.due ? `${shortDate(bill.due)} 截止` : `${shortDate(bill.due)} 截止 · ${shortDate(bill.payDate)} 扣款`,
        estimated: bill.estimated,
        figures: [
          { label: '應繳', text: `${formatMoney(bill.statement, bill.currency)}${estimateMark(bill)}` },
          { label: '已繳', text: formatMoney(bill.paid, bill.currency) },
          { label: '剩餘', text: formatMoney(bill.remaining, bill.currency) },
        ],
        countdown: dueCountdown(bill.payDate, today),
        overdue: days < 0,
        soon: days === 0 || days === 1,
        recon: null,
      };
    });
}

/**
 * When an imported statement exists for the cycle, the row gains a 對帳 k/n chip. 應繳 is then the bank's own total
 * and is labelled 帳單; when it is still the ledger's estimate (the statement did not supply the bill), the
 * statement's total sits beside it, labelled 帳單 / 帳本.
 */
export function withImportedStatement(row: CardReminder, statements: readonly StatementSummary[]): CardReminder {
  const match = statementForPeriod(statements, row.periodEnd);
  if (!match) {
    return row;
  }
  const progress = reconProgress(match);
  const figures = row.figures.map(figure => (figure.label === '應繳' ? { ...figure, label: row.estimated ? '帳本' : '帳單' } : figure));
  if (row.estimated) {
    figures.unshift({ label: '帳單', text: formatMoney(match.statement_total, row.currency) });
  }
  return { ...row, figures, recon: { statementId: match.id, k: progress.k, n: progress.n } };
}

/**
 * Counterparties with open receivable / payable rows (`GET /entries?open=true`), by name: 應收 and 應付 each
 * summed from the rows' `open_amount` per currency, so the two sides never net each other out.
 */
export function debtReminders(counterparties: Counterparty[], openEntries: LedgerEntry[]): DebtReminder[] {
  const names = new Map(counterparties.map(counterparty => [counterparty.id, counterparty.name]));
  const byCounterparty = new Map<number, LedgerEntry[]>();
  for (const entry of openEntries) {
    if (entry.counterparty_id !== null && (entry.kind === 'receivable' || entry.kind === 'payable')) {
      byCounterparty.set(entry.counterparty_id, [...(byCounterparty.get(entry.counterparty_id) ?? []), entry]);
    }
  }
  const rows: DebtReminder[] = [];
  for (const [id, entries] of byCounterparty) {
    const sides: DebtSide[] = [];
    for (const kind of ['receivable', 'payable'] as const) {
      const ofKind = entries.filter(entry => entry.kind === kind);
      if (ofKind.length === 0) {
        continue;
      }
      const totals = new Map<string, number>();
      for (const entry of ofKind) {
        totals.set(entry.currency, (totals.get(entry.currency) ?? 0) + openOf(entry));
      }
      const sign = kind === 'receivable' ? 1 : -1;
      const texts = [...totals].map(([currency, total]) => formatSigned(sign * total, currency));
      sides.push({
        kind,
        totalText: `${kind === 'receivable' ? '應收' : '應付'} ${texts.join(' · ')}`,
        countText: `${ofKind.length} 筆${kind === 'receivable' ? '應收' : '應付'}款項`,
      });
    }
    rows.push({ id, name: names.get(id) ?? entries[0].counterparty ?? '', sides });
  }
  return rows.sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id);
}

/** `/accounting/reminders` (提醒中心): card statements, open debts, 待完成交易 and (Task 24) 週期／分期. */
@Component({
  selector: 'app-accounting-reminders',
  standalone: true,
  imports: [BannerComponent, AccountIconComponent, RouterLink, NgTemplateOutlet, ScheduleSheetComponent, AppInboxPanelComponent, AppInboxHandledListComponent, HeaderBellComponent],
  templateUrl: './reminders.html',
  styleUrls: ['../filters.scss', '../entry-row.scss', './reminders.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(keydown)': 'onKeydown($event)' },
})
export class AccountingRemindersComponent {
  private readonly accounting = inject(AccountingService);
  private readonly bills = inject(BillingService);
  private readonly calendar = inject(BusinessCalendarService);
  private readonly statements = inject(StatementsService);
  private readonly inboxService = inject(InboxService);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  private readonly layoutMode = inject(LayoutModeService);
  private readonly toasts = injectToasts();
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly injector = inject(Injector);
  private requestId = 0;
  private expandRequestId = 0;
  private statementRequestId = 0;
  private reviewRequestId = 0;
  /** Imported statements for the cards this page is billing, keyed by account. */
  private readonly statementsByAccount = signal<ReadonlyMap<number, readonly StatementSummary[]>>(new Map());

  readonly tabs = REMINDER_TABS;
  protected readonly debtIcon = DEFAULT_CATEGORY_ICONS['receivable'];
  readonly tab = signal<ReminderTab>('all');
  readonly accounts = signal<LedgerAccount[]>([]);
  readonly counterparties = signal<Counterparty[]>([]);
  readonly openEntries = signal<LedgerEntry[]>([]);
  readonly queue = signal<ScheduleInstance[]>([]);
  readonly queueFailed = signal(false);
  readonly loaded = signal(false);
  readonly loadError = signal(false);
  readonly today = signal(todayIso());
  readonly expanded = signal<number | null>(null);
  readonly expandedEntries = signal<LedgerEntry[] | null>(null);
  readonly expandError = signal(false);
  /** The 待完成交易 item whose inline 略過這一期？剩餘不變 prompt is open. */
  readonly confirmingSkip = signal<number | null>(null);
  /** Items with an action in flight: their buttons are disabled; overlapping actions on two items stay independent. */
  readonly busyInstances = signal<ReadonlySet<number>>(new Set());
  readonly actionError = signal<string | null>(null);
  readonly definitions = signal<ScheduleDefinition[]>([]);
  readonly definitionsFailed = signal(false);
  /** #401: closes with a remainder that wait for the owner's 已確認; null until read, or when the read failed. */
  readonly reviews = signal<DebtReviewPage | null>(null);
  readonly reviewsFailed = signal(false);
  /** The review whose 已確認 is in flight. */
  readonly reviewBusy = signal<number | null>(null);
  readonly reviewError = signal(false);
  /** The list index of the close whose 已確認 succeeded: its reload puts focus back near it (else the tab). */
  private reviewFocusIndex: number | null = null;
  readonly reviewRows = computed(() =>
    (this.reviews()?.items ?? []).map(item => ({
      item,
      title: [item.counterparty, item.name].filter(Boolean).join(' · ') || (item.kind === 'payable' ? '應付款項' : '應收款項'),
      remaining: `當時剩餘 ${formatMoney(item.open_amount, item.currency)}`,
      // #403: the remainder moved after the close (a settlement deleted or changed, the debt edited): the owner
      // confirms what is written off now, not what it was.
      now:
        item.current_open_amount != null && !sameDecimal(item.current_open_amount, item.open_amount)
          ? `目前剩餘 ${formatMoney(item.current_open_amount, item.currency)}`
          : null,
      sub: [slashDate(item.event_date), debtActorLabel(item.actor)].filter(Boolean).join(' · '),
    })),
  );
  /** More closes wait than the page loaded. */
  readonly reviewsCut = computed(() => (this.reviews()?.total ?? 0) > (this.reviews()?.items.length ?? 0));
  /** The section shows with the open debts (全部, 借還款追蹤) when a close waits or its read failed. */
  readonly showReviews = computed(() => this.showDebts() && (this.reviewRows().length > 0 || this.reviewsFailed()));
  /** The reconciliation inbox (待處理); null until read, or when the read failed. */
  readonly inbox = signal<InboxOut | null>(null);
  readonly inboxFailed = signal(false);
  /** The definition whose manage sheet is open (a row tap or `?schedule=<id>`). */
  readonly sheetId = signal<number | null>(null);
  /** A failed 重試 on a 週期／分期 row (the 待完成交易 error line is not shown on 借還款追蹤). */
  readonly scheduleError = signal<string | null>(null);
  /** Definitions whose 重試 (catch-up) is in flight: their 重試 is disabled, so a double click sends one request. */
  readonly retryingDefinitions = signal<ReadonlySet<number>>(new Set());
  readonly scheduleRows = computed(() => definitionRows(this.definitions()));
  private scrollToSchedules = false;
  /** 借還款追蹤 filters: kept while the page is open, applied on that tab only. */
  readonly debtCounterparty = signal<number | null>(null);
  readonly debtKind = signal<DebtKind | null>(null);
  readonly debtKindOptions = DEBT_KIND_OPTIONS;

  readonly isPhone = computed(() => this.layoutMode.mode() === 'phone');
  private readonly dues = computed(() => reminderDues(this.accounts(), this.today(), this.calendar.calendar()));
  readonly cardRows = computed(() => {
    const byAccount = this.statementsByAccount();
    return cardReminders(
      this.dues()
        .map(event => this.bills.bill(event))
        .filter((bill): bill is BillState => bill !== null),
      this.accounts(),
      this.today(),
    ).map(row => withImportedStatement(row, byAccount.get(row.accountId) ?? []));
  });
  /** Every 對象 with open rows, unfiltered: the 對象 select's options. */
  readonly debtCounterparties = computed(() => debtReminders(this.counterparties(), this.openEntries()));
  readonly showDebtFilters = computed(() => this.tab() === 'debts');
  private readonly debtFilter = computed<DebtFilter>(() =>
    this.showDebtFilters()
      ? { counterpartyId: this.debtCounterparty(), kind: this.debtKind() }
      : { counterpartyId: null, kind: null },
  );
  /** 對象 rows rebuilt from the filtered open rows, so their totals and counts follow the filters. */
  readonly debtRows = computed(() =>
    debtReminders(this.counterparties(), filterDebtEntries(this.openEntries(), this.debtFilter())),
  );
  /** Open rows exist, but none passes the filters. */
  readonly debtFilteredOut = computed(
    () => this.showDebtFilters() && this.debtRows().length === 0 && this.debtCounterparties().length > 0,
  );
  readonly queueGroups = computed(() => queueRows(this.queue(), this.today()));
  /** Cards whose statement read failed: shown as 帳單讀取失敗 with 重試, never as "nothing to pay". */
  private readonly failedDues = computed(() => this.dues().filter(event => this.bills.failed(event)));
  readonly billsFailed = computed(() => this.failedDues().length > 0);
  /** The distinct failure reasons (`幣別不同`), joined with `、`; null when no reason is known. */
  readonly billErrorDetail = computed<string | null>(() => {
    const reasons = [
      ...new Set(this.failedDues().map(event => this.bills.failureReason(event)).filter((reason): reason is string => !!reason)),
    ];
    return reasons.length > 0 ? reasons.join('、') : null;
  });
  /** Every statement read at least once: the empty state waits for them. */
  private readonly billsSettled = computed(() => this.dues().every((event: BillingEvent) => this.bills.isSettled(event)));
  readonly showCards = computed(() => this.tab() === 'all' || this.tab() === 'cards');
  readonly showDebts = computed(() => this.tab() === 'all' || this.tab() === 'debts');
  readonly showQueue = computed(() => this.tab() === 'all' || this.tab() === 'pending');
  readonly showInbox = computed(() => this.tab() === 'all' || this.tab() === 'todo');
  readonly empty = computed(() => {
    if (!this.loaded() || this.loadError()) {
      return false;
    }
    const groups = this.queueGroups();
    const cards = this.showCards() ? this.cardRows().length : 0;
    const debts = this.showDebts() ? this.debtCounterparties().length : 0;
    const queue = this.tab() === 'pending' ? groups.due.length + groups.upcoming.length : this.tab() === 'all' ? groups.due.length : 0;
    // 待處理 lists the folded sections; 全部 previews the ask cards only. E-invoices live in 通知 (6.6).
    const counts = this.inbox()?.counts;
    const inbox = !counts
      ? 0
      : this.tab() === 'todo'
        ? counts.ask + counts.proposed + counts.balance_gap + counts.settlement + counts.dividend + counts.other
        : this.tab() === 'all'
          ? counts.ask
          : 0;
    const failed =
      (this.showCards() && this.billsFailed()) || (this.showQueue() && this.queueFailed()) || (this.tab() === 'todo' && this.inboxFailed());
    // 借還款追蹤 also lists 週期／分期: live or ended definitions (or their failed load) are not "nothing pending".
    const schedules = this.tab() === 'debts' ? this.scheduleRows().active.length + this.scheduleRows().ended.length : 0;
    const schedulesFailed = this.tab() === 'debts' && this.definitionsFailed();
    return (
      cards === 0 && debts === 0 && queue === 0 && inbox === 0 && schedules === 0 && !failed && !schedulesFailed &&
      !this.showReviews() &&
      (!this.showCards() || this.billsSettled())
    );
  });
  /**
   * The expanded counterparty's open entries as timeline rows, one per entry (a split group's debt line is its own
   * row here), each with its signed remaining in the row's optional `remaining` slot.
   */
  readonly expandedRows = computed<ReminderEntryRow[]>(() => {
    const entries = filterDebtEntries(this.expandedEntries() ?? [], this.debtFilter());
    const byId = new Map(entries.map(entry => [entry.id, entry]));
    return buildDays(entries.map(entry => ({ ...entry, group: null })), 'TWD', false)
      .flatMap(day => day.rows)
      .map(row => {
        const entry = byId.get(row.entryId);
        return { ...row, remaining: entry ? debtRemaining(entry) : null };
      });
  });

  constructor() {
    this.route.queryParamMap.pipe(takeUntilDestroyed()).subscribe(params => {
      const tab = params.get('tab');
      this.tab.set(isReminderTab(tab) ? tab : 'all');
      const schedule = params.get('schedule');
      if (schedule !== null && Number(schedule) > 0) {
        this.sheetId.set(Number(schedule));
      }
    });
    this.route.fragment.pipe(takeUntilDestroyed()).subscribe(fragment => {
      this.scrollToSchedules = fragment === 'schedules';
    });

    effect(() => {
      this.accounting.entriesChanged();
      this.accounting.accountsChanged();
      untracked(() => {
        this.today.set(todayIso());
        this.load();
        const open = this.expanded();
        if (open !== null) {
          this.loadExpanded(open);
        }
      });
    });

    effect(() => {
      const dues = this.dues();
      this.bills.generation();
      untracked(() => this.bills.ensure(dues, this.today()));
    });

    // Only cards the centre is already billing. A card outside the due window (and a 副卡) is not asked.
    effect(() => {
      const billingIds = new Set(billingCards(this.accounts()).map(account => account.id));
      const ids = [...new Set(this.dues().map(event => event.accountId))]
        .filter(accountId => billingIds.has(accountId))
        .sort((a, b) => a - b);
      this.statements.changed();
      untracked(() => this.loadStatements(ids));
    });
  }

  /** Statement lists for the 對帳 chip. A stale round is dropped; one failed account leaves the others. */
  private loadStatements(accountIds: readonly number[]): void {
    const id = ++this.statementRequestId;
    if (accountIds.length === 0) {
      this.statementsByAccount.set(new Map());
      return;
    }
    forkJoin(
      accountIds.map(accountId => this.statements.list(accountId).pipe(catchError(() => of<StatementSummary[]>([])))),
    ).subscribe(lists => {
      if (id !== this.statementRequestId) {
        return;
      }
      this.statementsByAccount.set(new Map(accountIds.map((accountId, index) => [accountId, lists[index]])));
    });
  }

  /** 重試 on the read-failure banner. */
  /** A 重試 in flight: the banner stays (same element, nothing re-announced) with its button disabled. */
  readonly retrying = signal(false);

  private endRetry(ok: boolean): void {
    if (!this.retrying()) {
      return;
    }
    this.retrying.set(false);
    if (ok) {
      focusPageIfLost(this.host.nativeElement, this.injector, 'h1');
    } else {
      focusRetryIfLost(this.host.nativeElement, this.injector, '.page-load-error .banner-action');
    }
  }

  retry(): void {
    if (this.retrying()) {
      return;
    }
    this.retrying.set(true);
    this.load();
  }

  private load(): void {
    const id = ++this.requestId;
    this.loadReviews();
    this.reviewError.set(false);
    this.actionError.set(null);
    this.scheduleError.set(null);
    forkJoin({
      accounts: this.accounting.getAccounts(),
      counterparties: this.accounting.getCounterparties(),
      open: this.accounting.getAllEntries({ open: true, limit: REMINDER_ENTRY_LIMIT, offset: 0 }),
      queue: this.accounting.getScheduleInstances({ queue: true }).pipe(catchError(() => of(null))),
      definitions: this.accounting.getScheduleDefinitions().pipe(catchError(() => of(null))),
      inbox: this.inboxService.get().pipe(catchError(() => of(null))),
    }).subscribe({
      next: ({ accounts, counterparties, open, queue, definitions, inbox }) => {
        if (id !== this.requestId) {
          return;
        }
        this.accounts.set(accounts);
        this.counterparties.set(counterparties);
        this.openEntries.set(open.items);
        this.queue.set(queue ?? []);
        this.queueFailed.set(queue === null);
        this.definitions.set(definitions ?? []);
        this.definitionsFailed.set(definitions === null);
        this.inbox.set(inbox);
        this.inboxFailed.set(inbox === null);
        if (this.scrollToSchedules) {
          this.scrollToSchedules = false;
          afterNextRender(() => this.host.nativeElement.querySelector('#schedules')?.scrollIntoView?.({ block: 'start' }), {
            injector: this.injector,
          });
        }
        this.loadError.set(false);
        this.loaded.set(true);
        this.endRetry(true);
      },
      error: () => {
        if (id !== this.requestId) {
          return;
        }
        this.loadError.set(true);
        this.loaded.set(true);
        this.endRetry(false);
      },
    });
  }

  /** #401: read beside the page, never gating it (an API from before #401 answers 404: the section says so). */
  private loadReviews(): void {
    const id = ++this.reviewRequestId;
    this.accounting.getDebtReviews().subscribe({
      next: page => {
        if (id === this.reviewRequestId) {
          this.reviews.set(page);
          this.reviewsFailed.set(false);
          this.restoreReviewFocus();
        }
      },
      error: () => {
        if (id === this.reviewRequestId) {
          this.reviews.set(null);
          this.reviewsFailed.set(true);
          this.restoreReviewFocus();
        }
      },
    });
  }

  /**
   * After the read that follows a 已確認, the confirmed row (and its focused button) is gone: focus the 已確認 now at
   * its index, else the last row's, else (no row left) the checked tab. Ordinary reads leave focus alone, and so does
   * this one when focus sits on another element by then (the user moved on while the list was read).
   */
  private restoreReviewFocus(): void {
    const index = this.reviewFocusIndex;
    this.reviewFocusIndex = null;
    if (index === null) {
      return;
    }
    afterNextRender(
      () => {
        const active = document.activeElement;
        if (active !== null && active !== document.body) {
          return;
        }
        const host = this.host.nativeElement;
        const buttons = host.querySelectorAll<HTMLElement>('.debt-reviews .review-done');
        (buttons[index] ?? buttons[buttons.length - 1] ?? host.querySelector<HTMLElement>('.tabs [aria-checked="true"]'))?.focus();
      },
      { injector: this.injector },
    );
  }

  /** 已確認: the owner has seen this close. The row leaves the list on the next read. */
  confirmReview(item: DebtReviewItem): void {
    if (this.reviewBusy() !== null) {
      return;
    }
    this.reviewBusy.set(item.event_id);
    this.reviewError.set(false);
    this.accounting.reviewDebtEvent(item.event_id).subscribe({
      next: () => {
        this.reviewBusy.set(null);
        this.reviewFocusIndex = Math.max(0, this.reviews()?.items.indexOf(item) ?? 0);
        this.loadReviews();
      },
      error: () => {
        this.reviewBusy.set(null);
        this.reviewError.set(true);
      },
    });
  }

  openReview(item: DebtReviewItem): void {
    this.open({ entryId: item.entry_id });
  }

  private loadExpanded(counterpartyId: number): void {
    const id = ++this.expandRequestId;
    this.expandError.set(false);
    this.accounting
      .getAllEntries({ counterparty_id: counterpartyId, open: true, limit: REMINDER_ENTRY_LIMIT, offset: 0 })
      .subscribe({
        next: page => {
          if (id === this.expandRequestId) {
            this.expandedEntries.set(page.items);
          }
        },
        error: () => {
          if (id === this.expandRequestId) {
            this.expandedEntries.set([]);
            this.expandError.set(true);
          }
        },
      });
  }

  /** 重試: reads every failed statement again in a new round. */
  retryBills(): void {
    const today = this.today();
    for (const event of this.failedDues()) {
      this.bills.retry(event, today);
    }
  }

  /** 全部's 待處理 preview gate: the ask cards. */
  protected bellCount(data: InboxOut): number {
    return data.counts.ask;
  }

  setTab(tab: ReminderTab): void {
    this.tab.set(tab);
  }

  setDebtCounterparty(value: string): void {
    this.debtCounterparty.set(value ? Number(value) : null);
  }

  setDebtKind(value: string): void {
    this.debtKind.set(value === 'receivable' || value === 'payable' ? value : null);
  }

  /** Tapping a counterparty shows its open entries under it; tapping it again (or another) closes it. */
  toggleDebt(counterpartyId: number): void {
    if (this.expanded() === counterpartyId) {
      ++this.expandRequestId;
      this.expanded.set(null);
      this.expandedEntries.set(null);
      return;
    }
    this.expanded.set(counterpartyId);
    this.expandedEntries.set(null);
    this.loadExpanded(counterpartyId);
  }

  openCard(accountId: number): void {
    void this.router.navigate(['/accounting/accounts', accountId]);
  }

  /** The entry's detail; its ✕ (and a delete) comes back to the reminder centre. */
  open(row: Pick<TimelineRow, 'entryId'>): void {
    void this.router.navigate(['/accounting/entries', row.entryId], { state: { closeTo: 'reminders' } });
  }

  // ---- 待完成交易 -------------------------------------------------------------------------------------------

  /** One schedule action; on success the service bumps entriesChanged, which reloads the list and the 🔔. */
  private act(row: QueueRow, request: Observable<unknown>): void {
    this.setBusy(row.id, true);
    this.actionError.set(null);
    request.subscribe({
      next: () => {
        this.setBusy(row.id, false);
        if (this.confirmingSkip() === row.id) {
          this.closeSkip();
        }
      },
      error: (error: unknown) => {
        this.setBusy(row.id, false);
        this.actionError.set(scheduleActionError(error, this.toasts));
      },
    });
  }

  private setBusy(id: number, busy: boolean): void {
    this.busyInstances.update(current => {
      const next = new Set(current);
      if (busy) {
        next.add(id);
      } else {
        next.delete(id);
      }
      return next;
    });
  }

  isBusy(id: number): boolean {
    return this.busyInstances().has(id);
  }

  /** Focuses `selector` inside the item once it has rendered (falling back to the item itself). */
  private focusInItem(id: number, selector: string): void {
    afterNextRender(
      () => {
        const item = this.host.nativeElement.querySelector<HTMLElement>(`.queue-item[data-instance-id="${id}"]`);
        (item?.querySelector<HTMLElement>(selector) ?? item)?.focus();
      },
      { injector: this.injector },
    );
  }

  post(row: QueueRow): void {
    this.act(row, this.accounting.postScheduleInstance(row.id));
  }

  /** Opens the inline 略過 prompt and moves focus into it, so Esc there reaches this component (not the layout). */
  askSkip(row: QueueRow): void {
    this.confirmingSkip.set(row.id);
    this.focusInItem(row.id, '.skip-no');
  }

  /** Closes the 略過 prompt and returns focus to the item's 入帳 / 重試 (else the item). */
  closeSkip(): void {
    const id = this.confirmingSkip();
    if (id === null) {
      return;
    }
    this.confirmingSkip.set(null);
    this.focusInItem(id, '.post, .retry');
  }

  skip(row: QueueRow): void {
    this.act(row, this.accounting.skipScheduleInstance(row.id));
  }

  catchUp(row: QueueRow): void {
    this.act(row, this.accounting.catchUpSchedule(row.definitionId));
  }

  repost(row: QueueRow): void {
    this.act(row, this.accounting.repostScheduleInstance(row.id, row.amounts));
  }

  acceptPartial(row: QueueRow): void {
    this.act(row, this.accounting.acceptPartialScheduleInstance(row.id));
  }

  // ---- 週期／分期 ---------------------------------------------------------------------------------------------

  openSchedule(id: number): void {
    this.sheetId.set(id);
  }

  /** Closes the sheet, drops a `?schedule=` that opened it, and returns focus to the definition's row. */
  closeSchedule(): void {
    const id = this.sheetId();
    this.sheetId.set(null);
    if (this.route.snapshot.queryParamMap.has('schedule')) {
      void this.router.navigate([], {
        relativeTo: this.route,
        queryParams: { schedule: null },
        queryParamsHandling: 'merge',
        replaceUrl: true,
      });
    }
    if (id !== null) {
      afterNextRender(
        () => this.host.nativeElement.querySelector<HTMLElement>(`.schedule-row[data-definition-id="${id}"]`)?.focus(),
        { injector: this.injector },
      );
    }
  }

  /** 重試 on a failing definition row: 補入帳至今天 posts the failing period (and the ones after it) again. */
  retryDefinition(row: DefinitionRow): void {
    if (this.retryingDefinitions().has(row.id)) {
      return;
    }
    this.setRetrying(row.id, true);
    this.scheduleError.set(null);
    this.accounting.catchUpSchedule(row.id).subscribe({
      next: () => this.setRetrying(row.id, false),
      error: (error: unknown) => {
        this.setRetrying(row.id, false);
        this.scheduleError.set(scheduleActionError(error, this.toasts));
      },
    });
  }

  private setRetrying(id: number, on: boolean): void {
    this.retryingDefinitions.update(current => {
      const next = new Set(current);
      if (on) {
        next.add(id);
      } else {
        next.delete(id);
      }
      return next;
    });
  }

  /** Esc closes an open 略過 prompt first (marked handled so the layout's Esc does not also close the pane). */
  onKeydown(event: KeyboardEvent): void {
    if (isHandledKey(event)) {
      return;
    }
    if (event.key === 'Escape' && this.confirmingSkip() !== null) {
      event.preventDefault();
      this.closeSkip();
    }
  }
}
