import { ChangeDetectionStrategy, Component, DestroyRef, computed, effect, inject, input, signal, untracked, ElementRef, Injector } from '@angular/core';
import { DatePipe, NgTemplateOutlet } from '@angular/common';
import { toSignal } from '@angular/core/rxjs-interop';
import { NavigationEnd, Router, RouterLink } from '@angular/router';
import { Observable, catchError, filter, forkJoin, map, of } from 'rxjs';
import { SkeletonComponent } from '../skeleton/skeleton';

interface ImportLookup { ok: boolean; v: ImportRun | null; }


import { DebtsSummary, ImportRun, LedgerAccount } from '../../../models/accounting.model';
import { AccountIconComponent } from '../account-icon/account-icon';
import { AccountingService } from '../../../services/accounting.service';
import { BusinessCalendarService } from '../../../services/business-calendar.service';
import { AccountsOverviewService } from './accounts-overview.service';
import { AutoPayRow, AutoPaySwitch, autoPaidSince, autoPayPending, autoPayRowsSince } from '../billing/auto-pay';
import { currentDues, duePillText } from '../billing/billing-math';
import { BillState, BillingService, estimateMark } from '../billing/billing.service';
import { dueDate, statementPeriod } from '../cycle';
import { daysBetween, shortDate, todayIso } from '../dates';
import { balanceNegative, balanceText, valuationHint } from '../account-balance';
import { CREDIT_ALERT_BLOCK_HINT, inCombinedFamily } from '../balance-alert';
import { formatMoney } from '../format';
import { PageHeaderComponent } from '../../shell/page-header/page-header';
import { BtnComponent } from '../../ui/btn/btn';
import { BannerComponent } from '../../ui/banner/banner';
import { focusPageIfLost, focusRetryIfLost } from '../retry-focus';

/** A credit card row's third line: what is left on its current statement and when it is due. */
export interface CardDue {
  owedText: string;
  pill: string;
  overdue: boolean;
  /** Auto-pay will pay it (自動扣繳 MM/DD): a plain pill, not a warning. */
  auto: boolean;
}

const STATUS_LABELS: Record<ImportRun['status'], string> = {
  running: '匯入中',
  succeeded: '成功',
  failed: '失敗',
  dry_run: '試算',
};

export interface AccountNode {
  account: LedgerAccount;
  children: LedgerAccount[];
  /**
   * Archived cards combined into this listed master. They are not rows, but they stay in the family's sums: their
   * payments are booked on the master, so dropping their purchases would overstate the family (#480).
   */
  archivedChildren: LedgerAccount[];
  /** Σ of `archivedChildren` in `totalCurrency`; null when the family has no total. */
  archivedTotal: number | null;
  /** Family total; null for a mixed-currency family with a member that has no main-currency rate (never as 0). */
  total: number | null;
  totalCurrency: string;
}

export interface AccountGroupView {
  key: string;
  name: string;
  /** Σ `balance_main` of the group's converted accounts; null when no account in the group has a rate. */
  subtotal: number | null;
  /** True when at least one account in the group has no main-currency rate (`balance_main` null). */
  partial: boolean;
  nodes: AccountNode[];
}

/** Numeric value for sums; a null `balance_main` (no rate) counts as 0, i.e. it is excluded. */
function value(amount: string | null | undefined): number {
  const parsed = Number(amount ?? 0);
  return Number.isFinite(parsed) ? parsed : 0;
}

/**
 * Groups in API order; children of a 主帳戶 nest under it when the master is itself top-level. `archived` accounts
 * are never rows; one combined into a listed top-level master joins that family's sums (a family follows its master:
 * with the master archived too, none of it is counted).
 */
export function buildAccountGroups(
  accounts: LedgerAccount[],
  mainCurrency: string,
  archived: readonly LedgerAccount[] = [],
): AccountGroupView[] {
  const byId = new Map(accounts.map(account => [account.id, account]));
  const masterOf = (account: LedgerAccount): LedgerAccount | null => {
    const id = account.combined_account_id;
    if (id === null || id === undefined || id === account.id) {
      return null;
    }
    return byId.get(id) ?? null;
  };
  const parentOf = (account: LedgerAccount): LedgerAccount | null => {
    const master = masterOf(account);
    return master && masterOf(master) === null ? master : null;
  };

  const childrenOf = new Map<number, LedgerAccount[]>();
  for (const account of accounts) {
    const parent = parentOf(account);
    if (parent) {
      childrenOf.set(parent.id, [...(childrenOf.get(parent.id) ?? []), account]);
    }
  }
  const archivedOf = new Map<number, LedgerAccount[]>();
  for (const account of archived) {
    const master = masterOf(account);
    // A master that is itself a combined card is never a node, so what is filed under it is never read.
    if (master) {
      archivedOf.set(master.id, [...(archivedOf.get(master.id) ?? []), account]);
    }
  }

  const groups = new Map<string, AccountGroupView>();
  for (const account of accounts) {
    if (parentOf(account)) {
      continue;
    }
    const name = account.group_name ?? '未分組';
    let group = groups.get(name);
    if (!group) {
      group = { key: name, name, subtotal: null, partial: false, nodes: [] };
      groups.set(name, group);
    }
    const children = childrenOf.get(account.id) ?? [];
    const archivedChildren = archivedOf.get(account.id) ?? [];
    const family = [account, ...children, ...archivedChildren];
    const sameCurrency = family.every(member => member.currency === account.currency);
    // No total for a family that cannot be summed: a mixed-currency member without a main-currency rate, or a member
    // whose valuation is unavailable (`balance` null) — never a silent 0 for either.
    const unrated = family.some(member => member.balance === null)
      || (!sameCurrency && family.some(member => member.balance_main === null || member.balance_main === undefined));
    const sumOf = (members: LedgerAccount[]): number | null =>
      unrated ? null : members.reduce((sum, member) => sum + value(sameCurrency ? member.balance : member.balance_main), 0);
    group.nodes.push({
      account,
      children,
      archivedChildren,
      archivedTotal: sumOf(archivedChildren),
      total: sumOf(family),
      totalCurrency: sameCurrency ? account.currency : mainCurrency,
    });
    for (const member of family) {
      if (member.balance_main === null || member.balance_main === undefined) {
        group.partial = true;
      } else {
        group.subtotal = (group.subtotal ?? 0) + value(member.balance_main);
      }
    }
  }
  const ungrouped = groups.get('未分組');
  if (ungrouped) {
    groups.delete('未分組');
    groups.set('未分組', ungrouped);
  }
  return [...groups.values()];
}

@Component({
  selector: 'app-accounting-accounts',
  standalone: true,
  imports: [BannerComponent, AccountIconComponent, PageHeaderComponent, BtnComponent, DatePipe, NgTemplateOutlet, RouterLink, SkeletonComponent],
  templateUrl: './accounts.html',
  styleUrl: './accounts.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AccountingAccountsComponent {
  /** True when the layout renders the page header above the list card. */
  readonly embedded = input(false);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly injector = inject(Injector);
  private accountingService = inject(AccountingService);
  private readonly bills = inject(BillingService);
  private readonly calendar = inject(BusinessCalendarService);
  private readonly router = inject(Router);
  private readonly accountsOverview = inject(AccountsOverviewService);
  /** Guards the page load (accounts + preference). */
  private accountsRequestId = 0;
  /** Guards the import lookup; an import 重試 bumps only this one (spec §1.3). */
  private importRequestId = 0;

  private readonly url = toSignal(
    this.router.events.pipe(
      filter(event => event instanceof NavigationEnd),
      map(() => this.router.url),
    ),
    { initialValue: this.router.url },
  );
  /** The account the detail pane shows (`/accounting/accounts/:id`); null on the list URL and `/new`. */
  readonly selectedAccountId = computed<number | null>(() => {
    const match = /^\/accounting\/accounts\/(\d+)(?:\/|$)/.exec(this.url());
    return match ? Number(match[1]) : null;
  });

  readonly accounts = signal<LedgerAccount[]>([]);
  readonly latestImport = signal<ImportRun | null>(null);
  readonly mainCurrency = signal('TWD');
  isSelected(account: LedgerAccount): boolean {
    return account.id === this.selectedAccountId();
  }

  readonly loaded = signal(false);
  readonly loadError = signal(false);
  readonly importError = signal(false);
  readonly collapsed = signal<ReadonlySet<string>>(new Set());
  readonly archivedOpen = signal(false);
  /** Archived accounts, from the same read as `accounts` (the 封存 section, and archived members of a listed family). */
  readonly archived = signal<LedgerAccount[]>([]);
  /** Refreshed on every load, so a list left open past midnight moves its pills on the next reload. */
  readonly today = signal(todayIso());

  readonly groups = computed(() => buildAccountGroups(this.accounts(), this.mainCurrency(), this.archived()));
  /** Accounts counted in the totals: listed ones, and archived cards of a listed family, with `include_in_total`. */
  private readonly included = computed(() =>
    [...this.accounts(), ...this.groups().flatMap(group => group.nodes.flatMap(node => node.archivedChildren))]
      .filter(account => account.include_in_total),
  );
  /** Per-family sum of `balance_main` for members with `include_in_total`, netting master and children before splitting by sign. */
  private readonly familyTotals = computed(() => {
    const totals: number[] = [];
    for (const group of this.groups()) {
      for (const node of group.nodes) {
        let sum = 0;
        if (node.account.include_in_total) {
          sum += value(node.account.balance_main);
        }
        for (const child of [...node.children, ...node.archivedChildren]) {
          if (child.include_in_total) {
            sum += value(child.balance_main);
          }
        }
        totals.push(sum);
      }
    }
    return totals;
  });
  readonly total = computed(() => this.included().reduce((sum, account) => sum + value(account.balance_main), 0));
  readonly assets = computed(() =>
    this.familyTotals().reduce((sum, familySum) => sum + Math.max(0, familySum), 0),
  );
  /** Open payables (loans) in the main currency; null until read, or when the read fails (the page never waits for it). */
  readonly debts = signal<DebtsSummary | null>(null);
  readonly loanCount = computed(() => this.debts()?.payables.count ?? 0);
  /** Card-statement auto-pay (switch + rows); null until read or when the read fails (the plain pills then). */
  private readonly autoPay = signal<{ readonly autoPay: AutoPaySwitch; readonly rows: readonly AutoPayRow[] } | null>(null);
  /** Per child-account id: this cycle's spend from `GET /accounts/{id}/summary` over its master's statement period. */
  private readonly childSpends = signal<ReadonlyMap<number, { spend: string; currency: string }>>(new Map());
  readonly liabilities = computed(
    () =>
      this.familyTotals().reduce((sum, familySum) => sum + Math.max(0, -familySum), 0) +
      value(this.debts()?.payables.open_main),
  );
  readonly netWorth = computed(() => this.assets() - this.liabilities());
  /** Accounts counted in 總額 that have no main-currency rate: left out of 總額 / 總資產 / 總負債, and said so. */
  readonly excludedCount = computed(
    () => this.included().filter(account => account.balance_main === null || account.balance_main === undefined).length,
  );
  readonly formatMoney = formatMoney;
  readonly balanceText = balanceText;
  readonly balanceNegative = balanceNegative;
  readonly valuationHint = valuationHint;
  /** Each card's current statement (the same resolution as the calendar and the reminder centre). */
  private readonly dues = computed(() => currentDues(this.accounts(), this.today(), this.calendar.calendar()));
  /** Per card id: the current statement when something is left to pay. */
  private readonly owed = computed(() => {
    const owed = new Map<number, BillState>();
    for (const event of this.dues()) {
      const bill = this.bills.bill(event);
      if (bill && bill.remaining > 0) {
        owed.set(event.accountId, bill);
      }
    }
    return owed;
  });

  constructor() {
    // The list stays beside the detail pane at ≥ 760 px, so it reloads after any account or entry write
    // (balances, names, groups, archive state), the same way the timeline reloads on `entriesChanged`.
    // A preference save reloads too: `balance_main` is computed server-side in the (possibly new) main currency,
    // and `getPreference()` then returns the saved value.
    effect(() => {
      this.accountingService.accountsChanged();
      this.accountingService.entriesChanged();
      this.accountingService.preferenceChanged();
      untracked(() => this.load());
    });

    effect(() => {
      const dues = this.dues();
      this.bills.generation();
      untracked(() => this.bills.ensure(dues, this.today()));
    });

    effect(() => {
      if (!this.loaded() || this.loadError() || this.accounts().length === 0) {
        this.accountsOverview.data.set(null);
        return;
      }
      this.accountsOverview.data.set({
        currency: this.mainCurrency(),
        groups: this.groups().map(({ name, subtotal, partial }) => ({ name, subtotal, partial })),
        importFailed: this.latestImport()?.status === 'failed',
        excludedCount: this.excludedCount(),
      });
    });

    inject(DestroyRef).onDestroy(() => this.accountsOverview.data.set(null));
  }

  private load(): void {
    const id = ++this.accountsRequestId;
    const importId = ++this.importRequestId;
    this.today.set(todayIso());
    forkJoin({
      autoPay: this.accountingService.getAutoPaySwitch(),
      rows: this.accountingService.getAutoPayRows(autoPayRowsSince(this.today())),
    })
      .pipe(catchError(() => of(null)))
      .subscribe(autoPay => {
        if (id === this.accountsRequestId) {
          this.autoPay.set(autoPay);
        }
      });
    this.accountingService.getDebts().pipe(catchError(() => of(null))).subscribe(debts => {
      if (id === this.accountsRequestId) {
        this.debts.set(debts);
      }
    });
    forkJoin({
      accounts: this.accountingService.getAccounts(true),
      latest: this.importLookup(),
      preference: this.accountingService.getPreference().pipe(catchError(() => of(null))),
    }).subscribe({
      next: ({ accounts, latest, preference }) => {
        if (importId === this.importRequestId) {
          this.applyImport(latest);
        }
        if (id !== this.accountsRequestId) {
          return;
        }
        this.accounts.set(accounts.filter(account => !account.is_archived));
        this.archived.set(accounts.filter(account => account.is_archived));
        this.mainCurrency.set(preference?.main_currency ?? 'TWD');
        this.loadError.set(false);
        this.loaded.set(true);
        this.endRetry(true);
        this.loadChildSpends(id);
      },
      error: () => {
        if (id !== this.accountsRequestId) {
          return;
        }
        this.loadError.set(true);
        this.loaded.set(true);
        this.endRetry(false);
      },
    });
  }

  /** `GET /imports/latest` that never fails the page: 404 → `{ok: true, v: null}`, any error → `{ok: false}`. */
  private importLookup(): Observable<ImportLookup> {
    return this.accountingService.getLatestImport().pipe(
      map((v): ImportLookup => ({ ok: true, v })),
      catchError(() => of<ImportLookup>({ ok: false, v: null })),
    );
  }

  private applyImport(result: ImportLookup): void {
    this.latestImport.set(result.v);
    this.importError.set(!result.ok);
  }

  /** Loads each shown child card's spend over its master's current statement period; keeps prior values in flight and drops failed/removed ones. */
  private loadChildSpends(requestId: number): void {
    const today = this.today();
    const activeChildIds = new Set<number>();
    const targets: { childId: number; start: string; end: string }[] = [];
    for (const group of this.groups()) {
      for (const node of group.nodes) {
        if (node.children.length === 0) {
          continue;
        }
        const period = statementPeriod(node.account.closing_day ?? null, today);
        for (const child of node.children) {
          activeChildIds.add(child.id);
          targets.push({ childId: child.id, start: period.start, end: period.end });
        }
      }
    }
    this.childSpends.update(current => {
      let hasStale = false;
      for (const id of current.keys()) {
        if (!activeChildIds.has(id)) {
          hasStale = true;
          break;
        }
      }
      if (!hasStale) {
        return current;
      }
      const next = new Map<number, { spend: string; currency: string }>();
      for (const [id, entry] of current) {
        if (activeChildIds.has(id)) {
          next.set(id, entry);
        }
      }
      return next;
    });
    for (const { childId, start, end } of targets) {
      this.accountingService
        .getAccountSummary(childId, start, end)
        .pipe(catchError(() => of(null)))
        .subscribe(summary => {
          if (requestId !== this.accountsRequestId) {
            return;
          }
          this.childSpends.update(current => {
            if (summary === null) {
              if (!current.has(childId)) {
                return current;
              }
              const next = new Map(current);
              next.delete(childId);
              return next;
            }
            const next = new Map(current);
            next.set(childId, { spend: summary.spend, currency: summary.currency });
            return next;
          });
        });
    }
  }

  hasChildSpend(account: LedgerAccount): boolean {
    return this.childSpends().has(account.id);
  }

  childSpendText(account: LedgerAccount): string {
    const entry = this.childSpends().get(account.id);
    return entry ? `本期 ${formatMoney(entry.spend, entry.currency)}` : '本期 —';
  }

  childSpendNegative(account: LedgerAccount): boolean {
    const entry = this.childSpends().get(account.id);
    return entry !== undefined && Number(entry.spend) < 0;
  }

  /** The header's 新增帳戶 (app-btn renders a button, not a link). */
  protected addAccount(): void {
    void this.router.navigateByUrl('/accounting/accounts/new');
  }

  /** The import panel's 重試: only the import lookup, so an accounts reload in flight stays valid. */
  retryImport(): void {
    const importId = ++this.importRequestId;
    this.importLookup().subscribe(result => {
      if (importId === this.importRequestId) {
        this.applyImport(result);
      }
    });
  }

  /** The whole-page 重試 after `帳戶讀取失敗`. */
  /** A 重試 in flight: the banner stays (same element, nothing re-announced) with its button disabled. */
  readonly retrying = signal(false);

  private endRetry(ok: boolean): void {
    if (!this.retrying()) {
      return;
    }
    this.retrying.set(false);
    if (ok) {
      focusPageIfLost(this.host.nativeElement, this.injector, 'section.ledger-accounts');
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

  statusLabel(run: ImportRun): string {
    return STATUS_LABELS[run.status];
  }

  isCollapsed(key: string): boolean {
    return this.collapsed().has(key);
  }

  toggleGroup(key: string): void {
    const next = new Set(this.collapsed());
    if (next.has(key)) {
      next.delete(key);
    } else {
      next.add(key);
    }
    this.collapsed.set(next);
  }

  toggleArchived(): void {
    this.archivedOpen.set(!this.archivedOpen());
  }

  /** Second line: a foreign currency (with its main-currency value) or available credit (— when unknown), rules, exclusion. */
  meta(account: LedgerAccount): string {
    const parts: string[] = [];
    if (account.is_credit) {
      const available = account.available_credit ?? null;
      parts.push(`可用額度 ${available === null ? '—' : formatMoney(available, account.currency)}`);
      // A card with a limit has no figure only because its combined family is not in one shared limit (#554).
      if (available === null && account.credit_limit !== null && inCombinedFamily(account)) {
        parts.push(CREDIT_ALERT_BLOCK_HINT.no_sharing);
      }
    } else if (account.currency !== this.mainCurrency()) {
      // No cached rate to the main currency: the server sends null, shown as — (and left out of every sum).
      const approx = account.balance_main === null ? '—' : formatMoney(account.balance_main, this.mainCurrency());
      parts.push(`${account.currency} · 約 ${approx}`);
    }
    // A main-currency account shows no currency code (spec: the currency appears when not the main currency).
    parts.push(...(account.rule_summaries ?? []));
    if (!account.include_in_total) {
      parts.push('不納入總餘額');
    }
    return parts.join(' · ');
  }

  /**
   * `待繳帳款 $X` and `MM/DD 繳費截止` / `明天繳費截止` / `今天繳費截止` / `已逾期`, counted to the debit day (`payDate`: a
   * weekend or holiday due date is paid on the next business day); null when nothing is left to pay.
   */
  cardDue(account: LedgerAccount): CardDue | null {
    const bill = this.owed().get(account.id);
    if (!bill) {
      return null;
    }
    const autoPay = this.autoPay();
    const auto = autoPayPending(autoPay?.autoPay ?? null, account, bill.payDate, this.today(), autoPay?.rows ?? null, bill.statement);
    return {
      owedText: `待繳帳款 ${formatMoney(bill.remaining, bill.currency)}${estimateMark(bill)}`,
      pill: auto ? `自動扣繳 ${shortDate(bill.payDate)}` : duePillText(bill.payDate, this.today()),
      overdue: !auto && daysBetween(this.today(), bill.payDate) < 0,
      auto,
    };
  }

  /** The cycle pill (next closing and its due day), shown while nothing is left to pay on the current statement. */
  duePill(account: LedgerAccount, master: LedgerAccount | null = null): string | null {
    if (!account.is_credit) {
      return null;
    }
    if (master) {
      const period = statementPeriod(master.closing_day ?? null, this.today());
      return `結帳 ${shortDate(period.end)}`;
    }
    // A null closing day: the statement is the calendar month, closing on its last day.
    const period = statementPeriod(account.closing_day ?? null, this.today());
    // Paid by auto-pay in the open cycle (the last closed bill's debit day falls in it): 已自動扣繳 until the next closing.
    if (autoPaidSince(this.autoPay()?.rows ?? null, account.id, period.start)) {
      return '已自動扣繳';
    }
    const due = dueDate(period.end, account.due_rule ?? null, account.due_value ?? null);
    return due ? `結帳 ${shortDate(period.end)} · 繳款 ${shortDate(due)}` : `結帳 ${shortDate(period.end)}`;
  }
}
