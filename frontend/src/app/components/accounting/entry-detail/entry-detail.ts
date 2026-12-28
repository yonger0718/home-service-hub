import { Location, NgTemplateOutlet } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  Injector,
  OnInit,
  afterNextRender,
  computed,
  effect,
  inject,
  signal,
} from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { calendarParams, readCalendarQuery } from '../timeline/calendar-url';
import { Observable, map } from 'rxjs';

import {
  ENTRY_KIND_LABELS,
  EntryDetail,
  EntryKind,
  LedgerAccount,
  LedgerEntry,
  ScheduleDefinitionDetail,
  ScheduleLineKind,
  SplitMergeResult,
} from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { injectToasts } from '../../../services/toast.service';
import { GroupChangeNoticeComponent } from '../group-change/group-change-notice';
import { GroupChangeService } from '../group-change.service';
import { knownWriteReason, scheduleActionError } from '../http-errors';
import { mergeable } from '../merge-release';
import { MergeSheetComponent } from '../merge-sheet/merge-sheet';
import { MOZE_PREVIEW_FAILED_TEXT, MozeDeletePreview, countAndTotal, rewardFigure } from '../moze-reward';
import { NO_ENTER_SAVE_TAGS, textOn, colorOf, fxConversionLine, iconOf, isHandledKey } from '../accounting-ui';
import {
  amountString,
  formatMoneyExact,
  moneyUnits,
  parseAmountFields,
  parseAmountText,
  parseMoneyExact,
  parseMoneyText,
} from '../amount-text';
import { shortDate, slashDate, todayIso, weekdayLabel } from '../dates';
import { CalendarPaneService } from '../calendar-month/calendar-pane.service';
import { AccountingOverviewService } from '../month-overview/overview.service';
import { currencySymbol, formatMoney, formatNumber } from '../format';
import { debtEventLine } from '../debt-events';
import { LockBannerComponent } from '../lock-banner/lock-banner';
import { alignedRepostAmounts, schedulePill } from '../schedule-math';
import { GroupNavState, closeKeepingDay, groupCommands, inPlaceState, readGroupNavState } from '../split-group/group-nav';
import { AppEntryEinvoiceCardComponent } from './einvoice-card';
import { AppEntryRewardRepriceCardComponent } from './reward-reprice-card';
import { RewardAmountText } from './reward-cards';
import { AppEntryRewardSectionComponent } from './reward-section';
import { storedGroupNet } from './split-card';
import { HeaderBellComponent } from '../../shell/header-bell/header-bell';
import { BannerComponent } from '../../ui/banner/banner';
import { focusPageIfLost, focusRetryIfLost } from '../retry-focus';

/**
 * What a settlement is worth in the debt's currency (design D3): its `amount` in the same currency, else its
 * `original_amount` when that is stated in the debt's currency, else 0 (a legacy other-currency link).
 */
export function settledValue(
  settlement: Pick<LedgerEntry, 'amount' | 'currency' | 'original_amount' | 'original_currency'>,
  currency: string,
): number {
  if (settlement.currency === currency) {
    return Number(settlement.amount);
  }
  if (settlement.original_currency === currency && settlement.original_amount !== null) {
    return Number(settlement.original_amount);
  }
  return 0;
}

/** 已收 / 已還 of a debt: |Σ settled values of its settlements| in the debt's currency. */
function settledBack(detail: EntryDetail): number {
  return Math.abs(detail.settled_by.reduce((sum, settlement) => sum + settledValue(settlement, detail.currency), 0));
}

const FX_SOURCE_LABELS: Record<string, string> = {
  fx_api: '線上匯率',
  moze_backup: 'MOZE 匯率',
  manual: '手動',
};

export type DetailPanel = 'settle' | 'refund' | 'delete' | 'scope' | 'repost' | 'reopen' | 'close' | null;

const LINE_LABELS: Record<ScheduleLineKind, string> = {
  expense: '支出', income: '收入', receivable: '應收款項', payable: '應付款項', transfer: '轉帳', repayment: '還款',
  collection: '收款', interest: '利息',
};
const FORM_KINDS: ReadonlySet<string> = new Set(['expense', 'income', 'receivable', 'payable']);

export interface RelatedLine {
  id: number;
  label: string;
  amount: string;
  currency: string;
}

interface Chip {
  label: string;
  tag: boolean;
}

@Component({
  selector: 'app-entry-detail',
  standalone: true,
  imports: [
    BannerComponent, HeaderBellComponent, NgTemplateOutlet, RouterLink, LockBannerComponent, AppEntryEinvoiceCardComponent,
    AppEntryRewardRepriceCardComponent, AppEntryRewardSectionComponent, GroupChangeNoticeComponent, MergeSheetComponent,
  ],
  templateUrl: './entry-detail.html',
  styleUrl: './entry-detail.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(keydown)': 'onKeydown($event)', '[class.entry-detail--drawer]': 'compact()' },
})
export class EntryDetailComponent implements OnInit {
  private service = inject(AccountingService);
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  /**
   * The calendar month / day this page's URL carries (`{}` off the calendar), kept current while the page stays open
   * (a grid click with the drawer open moves the day): ✕, 複製, schedule edits and the in-page links carry it.
   */
  protected readonly calendarQuery = toSignal(this.route.queryParamMap.pipe(map(calendarParams)), {
    initialValue: calendarParams(this.route.snapshot.queryParamMap),
  });
  private location = inject(Location);
  private destroyRef = inject(DestroyRef);
  private layoutMode = inject(LayoutModeService);
  private host = inject<ElementRef<HTMLElement>>(ElementRef);
  private injector = inject(Injector);
  private readonly groupChanges = inject(GroupChangeService);

  /** 與其他記錄合併: the sheet is open. */
  readonly merging = signal(false);

  constructor() {
    // A 復原 of a merge or a release changed this record's group: read it again.
    let seen = this.groupChanges.undone();
    effect(() => {
      const count = this.groupChanges.undone();
      if (count !== seen) {
        seen = count;
        const id = this.detail()?.id;
        if (id !== undefined) {
          this.load(id, true);
        }
      }
    });
  }

  /** Entry id of the route (`:eid` under a passbook, else `:id`). */
  readonly routeEntryId = signal<number | null>(null);
  /** The passbook the detail was opened from (`accounts/:id/entries/:eid`), else null. */
  readonly passbookId = signal<number | null>(null);
  /** In the layout's 760–1023 px sheet the sheet's own ✕ closes it: no second close control here. */
  readonly inSheet = computed(() => this.layoutMode.mode() === 'sheet');
  /** The calendar drawer (≥ 1024 px, 日曆): a compact head and fields, the actions pinned at the bottom. */
  private readonly overview = inject(AccountingOverviewService);
  private readonly calendarPane = inject(CalendarPaneService);
  readonly drawer = computed(() => this.layoutMode.mode() === 'panes' && this.overview.calendar());
  readonly detail = signal<EntryDetail | null>(null);
  /**
   * A drawer step (↑ ↓, 上一筆 / 下一筆) away from a shown entry: its bar stays mounted while the next entry loads, so
   * focus on a step button or ✕ never leaves the modal drawer. Cleared once that read settles.
   */
  private readonly stepping = signal(false);
  /**
   * The drawer shows the compact page (bar, scrolling body, pinned foot): with an entry to show, or while a step loads
   * the next one. A first load, or a failed read, sits in the layout's default drawer (padded, scrolling).
   */
  readonly compact = computed(() => this.drawer() && (this.detail() !== null || this.stepping()));
  readonly accounts = signal<LedgerAccount[]>([]);
  readonly loadError = signal(false);
  /**
   * Set when the navigation that opened this entry asked ✕ to go to a fixed page: `state.closeTo === 'list'` (the
   * parent list; after a split save the previous history entry is the edit form) or `'reminders'` (opened from the
   * reminder centre).
   */
  private closeTo: 'list' | 'reminders' | null = null;
  /** The history state this detail was opened with (group view hops, PR-9). */
  private readonly navState = signal<GroupNavState>({});
  readonly panel = signal<DetailPanel>(null);
  readonly formAccountId = signal<number | null>(null);
  readonly formAmount = signal('');
  /** 抵銷: the amount in the debt's currency when the chosen account is in another currency. */
  readonly formOriginal = signal('');
  readonly formDate = signal(todayIso());
  readonly formNote = signal('');
  readonly formError = signal<string | null>(null);
  readonly busy = signal(false);
  /**
   * #509, the delete dialog of a MOZE-era reward row: the server's preview of what the delete removes. `loading`
   * while it is read, `failed` (with the line to show) when it could not be, and only `ready` offers 刪除. Null
   * for any other entry and while the dialog is closed.
   */
  readonly mozeDelete = signal<
    { state: 'loading' } | { state: 'failed'; text: string } | { state: 'ready'; preview: MozeDeletePreview } | null
  >(null);
  private mozePreviewRequest = 0;
  /** The preview in the owner's words: the count and total first, then each row, the purchase and what else changes. */
  readonly mozeDeleteView = computed(() => {
    const current = this.mozeDelete();
    // only for the row on screen: a preview read for another entry is never shown or confirmed
    if (current?.state !== 'ready' || current.preview.rows[0].id !== this.detail()?.id) {
      return null;
    }
    const { preview } = current;
    const figure = rewardFigure(this.accounts());
    const reward = preview.rows[0];
    const purchase = preview.purchase;
    const rule = `「${preview.rule.name}」`;
    const group = preview.group;
    return {
      total: countAndTotal([reward], figure),
      rows: preview.rows.map(row => {
        const amount = row === reward
          ? figure(row.amount, row.account_id, row.account_name, row.currency)
          : formatMoney(row.amount, row.currency);
        const label = row === reward ? row.name || '紅利回饋' : `${this.kindLabels[row.kind as EntryKind] ?? row.kind}${row.name ? ` · ${row.name}` : ''}`;
        // a points figure already ends with its account's name; a money figure gets the account after it
        const account = amount.endsWith(row.account_name) ? '' : `（${row.account_name}）`;
        return `${label} · ${slashDate(row.entry_date)} · ${amount}${account}`;
      }),
      purchase: `${purchase.name || purchase.merchant || '消費'} · ${slashDate(purchase.entry_date)} · ${formatMoney(purchase.amount, purchase.currency)}`,
      rule: preview.unlink
        ? `這筆消費也會解除 ${rule}。`
        : preview.linked
          ? `這筆消費在 ${rule} 還有 ${preview.others_remaining} 筆 MOZE 回饋；規則會保留到最後一筆刪除為止。`
          : `這筆消費目前沒有連到 ${rule}，規則不會變動。`,
      group: group === null
        ? null
        : group.members_left === 0
          ? '這是所屬回饋入帳群組的最後一筆，群組會一併移除。'
          : `所屬的回饋入帳群組會少一筆（還剩 ${group.members_left} 筆）。`,
    };
  });
  private readonly toasts = injectToasts();
  /** The definition of the shown entry's period (scope choice, repost amounts); request-id guarded. */
  readonly scheduleDefinition = signal<ScheduleDefinitionDetail | null>(null);
  readonly repostAmounts = signal<string[]>([]);
  private scheduleRequest = 0;
  /** The control that opened the scope / repost panel; focus goes back to it when the panel closes. */
  private panelOpener: HTMLElement | null = null;

  readonly scheduleLink = computed(() => this.detail()?.schedule ?? null);
  readonly schedulePillText = computed(() => {
    const link = this.scheduleLink();
    return link ? schedulePill(link) : null;
  });
  /** `欠 $275,001 · 已還 $24,999 · 下期 02/09` (待收 for money lent; magnitudes) for a loan a schedule repays. */
  readonly loanLine = computed(() => {
    const detail = this.detail();
    const loan = detail?.loan_schedule;
    if (!detail || !loan || loan.remaining === null) {
      return null;
    }
    const back = detail.kind === 'receivable' ? '已收' : '已還'; // a collection loan (money lent) comes back
    const parts = [`${detail.kind === 'receivable' ? '待收' : '欠'} ${formatMoney(loan.remaining, detail.currency)}`, `${back} ${formatMoney(loan.repaid ?? 0, detail.currency)}`];
    if (loan.next_due_date) {
      parts.push(`下期 ${shortDate(loan.next_due_date)}`);
    }
    return parts.join(' · ');
  });
  readonly loanLinkText = computed(() => {
    const loan = this.detail()?.loan_schedule;
    if (!loan) {
      return null;
    }
    return `${loan.name} · 已入帳 ${loan.posted_count}${loan.times === null ? '' : ` / ${loan.times}`}`;
  });
  /** Kinds the entry form edits (a settlement is edited by repost instead). */
  readonly formEditable = computed(() => {
    const detail = this.detail();
    if (!detail) {
      return false;
    }
    if (detail.schedule && detail.group) {
      // A period's group member: the form saves it with PUT /splits/{id}, which a scheduled group refuses (409, D29).
      return false;
    }
    if (detail.group?.kind === 'split' && !detail.locked) {
      // Any split member opens the split form; a protected one edits its metadata only (keep member).
      return true;
    }
    return (FORM_KINDS.has(detail.kind) && !detail.is_settlement) || detail.kind === 'transfer_out' || detail.kind === 'transfer_in';
  });
  readonly repostLines = computed(() =>
    (this.scheduleDefinition()?.template.lines ?? []).map((line, index) => ({ index, label: LINE_LABELS[line.kind], currency: line.currency })),
  );
  /** What deleting this entry does to its period (spec "Scheduled entry edit scope"). */
  readonly scheduleDeleteNote = computed(() => {
    const detail = this.detail();
    const link = detail?.schedule;
    if (!detail || !link) {
      return null;
    }
    const gone = new Set<number>([detail.id]);
    if (detail.transfer_counterpart) {
      gone.add(detail.transfer_counterpart.id);
    }
    const others = link.posted_entry_ids.filter(id => !gone.has(id));
    if (others.length === 0) {
      return link.acted_by === 'import' ? '此期將標示為略過' : '此期將回到待完成交易';
    }
    const named = (detail.group_members ?? [])
      .filter(member => others.includes(member.id))
      .map(member => `${this.kindLabels[member.kind]} ${formatMoney(member.amount, member.currency)}`);
    return `同期的 ${named.length > 0 ? named.join('、') : `其他 ${others.length} 筆`} 會保留，此期標示為部分入帳`;
  });

  readonly today = todayIso();
  readonly kindLabels = ENTRY_KIND_LABELS;
  readonly formatMoney = formatMoney;
  readonly slashDate = slashDate;

  /** A reward figure in its unit (#294): money when it pays into this entry's account or a card, else the number
   * followed by the reward account's name (points / miles accounts carry TWD as currency but are no money). */
  rewardAmount(value: string, accountId: number, accountName: string, currency: string, sign = false): string {
    const account = this.accounts().find(candidate => candidate.id === accountId);
    if (accountId === this.detail()?.account_id || account === undefined || account.is_credit || account.cash_equivalent === true) {
      return formatMoney(value, currency, { sign });
    }
    const body = formatNumber(value, currency);
    return `${sign && Number(value) > 0 && body !== '0' ? '+' : ''}${body} ${accountName}`;
  }

  /** The 回饋 section's figure formatter; an arrow so it keeps `this` when passed as an input. */
  readonly rewardText: RewardAmountText = (value, accountId, accountName, currency, sign) =>
    this.rewardAmount(value, accountId, accountName, currency, sign);

  /** A reprice-card figure (#306) in the unit of the accrual's reward account. */
  readonly repriceAmount = (accrualId: number, value: string): string => {
    const detail = this.detail();
    const accrual = detail?.accruals.find(candidate => candidate.id === accrualId);
    return accrual && detail
      ? this.rewardAmount(value, accrual.reward_account_id, accrual.reward_account_name, detail.currency)
      : formatMoney(value, detail?.currency ?? 'TWD');
  };

  readonly locked = computed(() => this.detail()?.locked ?? false);
  readonly children = computed(() => this.detail()?.children ?? []);
  readonly feeTotal = computed(() =>
    this.children().filter(child => child.kind === 'fee').reduce((sum, child) => sum + Math.abs(Number(child.amount)), 0),
  );
  readonly total = computed(() => {
    const detail = this.detail();
    if (!detail) {
      return 0;
    }
    return this.children().reduce((sum, child) => sum + Number(child.amount), Number(detail.amount));
  });
  readonly categoryPath = computed(() => {
    const detail = this.detail();
    if (!detail) {
      return '';
    }
    return (detail.category ?? this.kindLabels[detail.kind]).split('/').join(' › ');
  });
  readonly categoryLeaf = computed(() => {
    const detail = this.detail();
    return detail?.category?.split('/').pop() ?? (detail ? this.kindLabels[detail.kind] : '');
  });
  readonly fxLine = computed(() => {
    const detail = this.detail();
    const converted = detail ? fxConversionLine(detail) : null;
    if (!detail || converted === null) {
      return null;
    }
    const source = FX_SOURCE_LABELS[detail.fx_source ?? ''] ?? '';
    return source ? `${converted}（${source}）` : converted;
  });
  readonly iconOf = iconOf;
  readonly colorOf = colorOf;
  readonly textOn = textOn;
  /** 應收 / 應付 kind, including the 收款 / 還款 rows that settle one (the grid shows 對象 for all of them). */
  readonly debtKind = computed(() => {
    const kind = this.detail()?.kind;
    return kind === 'receivable' || kind === 'payable';
  });
  /** An open debt that can be settled: not itself a 收款 / 還款 row (linked through `settles` or flagged `is_settlement`). */
  readonly isDebt = computed(() => {
    const detail = this.detail();
    return !!detail && this.debtKind() && !detail.settles && !detail.is_settlement;
  });
  /** 收款 / 還款 rows cannot be edited by the form (`PUT` answers 422 `kind`); a scheduled one is (編輯這一筆 reposts it). */
  readonly canEdit = computed(() => {
    const detail = this.detail();
    return !!detail && !this.locked() && (detail.group?.kind === 'split' || !detail.is_settlement || !!detail.schedule);
  });
  /**
   * 與其他記錄合併 is offered for a record the server would take into a merge (`mergeable`: a top-level 支出 / 收入 /
   * 應收 / 應付 row in no group, no transfer leg, not written by a schedule, not locked).
   */
  readonly canMerge = computed(() => {
    const detail = this.detail();
    return !!detail && mergeable(detail);
  });
  /** Every member of the opened split, the opened one included, in group order. */
  readonly splitMembers = computed(() => (this.detail()?.group?.kind === 'split' ? this.detail()!.group_members : []));
  readonly splitNet = computed(() => storedGroupNet(this.splitMembers()));
  /** `$合計` of the 「← 多類別」 link: the group's net per currency, server-signed. */
  readonly splitNetText = computed(() => {
    const lines = this.splitNet();
    return lines
      .map(line => `${lines.length > 1 ? `${line.currency} ` : ''}${formatMoney(line.amount, line.currency, { sign: true })}`)
      .join(' · ');
  });
  /** 「← 多類別」: back to the group view in place of this child (replaceUrl), so ✕ there never meets this child. */
  readonly groupLink = computed(() => {
    const detail = this.detail();
    return detail?.group?.kind === 'split' ? groupCommands(detail.id, this.passbookId()) : null;
  });
  /** Sibling and 「← 多類別」 replace this child in history: same depth, still one entry above the group view. */
  readonly siblingState = computed<GroupNavState>(() => inPlaceState(this.navState()));
  readonly groupBackState = this.siblingState;
  private readonly siblingIds = computed(() => {
    const id = this.detail()?.id;
    return new Set(this.splitMembers().filter(member => member.id !== id).map(member => member.id));
  });
  readonly canSettle = computed(() => {
    const detail = this.detail();
    return this.isDebt() && !this.locked() && !detail?.is_settled && !detail?.is_closed && Number(detail?.open_amount ?? 0) > 0;
  });
  /** #391: a closed debt (MOZE's flag, or 標記結清) can be opened again; its remainder then follows from its settlements. */
  readonly canReopen = computed(() => this.isDebt() && !this.locked() && !!this.detail()?.is_closed);
  /** #391: an open remainder can be closed; not a loan a live schedule repays (the API refuses: the schedule would end). */
  readonly canClose = computed(() => {
    const loan = this.detail()?.loan_schedule;
    return this.canSettle() && (!loan || loan.status === 'ended');
  });
  /** #401: the closes / reopens of this row, oldest first; an answer from before #401 carries none. */
  readonly debtEventLines = computed(() =>
    (this.detail()?.debt_events ?? []).map(event => ({ id: event.id, text: debtEventLine(event), waiting: event.needs_review })),
  );
  /** What the open confirm (重新開啟 / 標記結清) does to the remainder, in the owner's words. */
  readonly debtConfirmText = computed(() => {
    const detail = this.detail();
    if (!detail) {
      return '';
    }
    if (this.panel() === 'close') {
      return `剩餘 ${formatMoney(detail.open_amount, detail.currency)} 不再列入未結清，會留下結清記錄；之後可以重新開啟。`;
    }
    // The API's open amount of a debt that is not closed: |amount + Σ settled values|.
    const remaining = Math.round(Math.abs(Math.abs(Number(detail.amount)) - settledBack(detail)) * 1e4) / 1e4;
    if (remaining > 0) {
      return `重新開啟後，這筆會回到未結清：剩餘 ${formatMoney(remaining, detail.currency)}。`;
    }
    return detail.kind === 'payable'
      ? '還款已還清，重新開啟後仍是已結清；刪除還款後才會出現剩餘金額。'
      : '收款已收滿，重新開啟後仍是已結清；刪除收款後才會出現剩餘金額。';
  });
  readonly refundable = computed(() => {
    const detail = this.detail();
    if (!detail) {
      return 0;
    }
    return Math.max(0, Math.abs(Number(detail.amount)) - Number(detail.refunded_amount ?? 0));
  });
  readonly refundKind = computed(() => {
    const detail = this.detail();
    return !!detail && (detail.kind === 'expense' || detail.kind === 'fee') && Number(detail.amount) < 0 && !detail.refunds;
  });
  readonly canRefund = computed(() => this.refundKind() && !this.locked() && this.refundable() > 0);
  readonly sameCurrencyAccounts = computed(() => {
    const detail = this.detail();
    return this.accounts().filter(account => !account.is_archived && account.currency === detail?.currency);
  });
  /** The settle panel's accounts: the entry's currency first (current order), then the others (current order). */
  readonly settleAccounts = computed(() => {
    const detail = this.detail();
    const open = this.accounts().filter(account => !account.is_archived);
    return [...open.filter(a => a.currency === detail?.currency), ...open.filter(a => a.currency !== detail?.currency)];
  });
  readonly formAccount = computed(() => this.accounts().find(account => account.id === this.formAccountId()) ?? null);
  readonly crossCurrency = computed(() => {
    const detail = this.detail();
    const account = this.formAccount();
    return this.panel() === 'settle' && !!detail && !!account && account.currency !== detail.currency;
  });
  readonly conversionLine = computed(() => {
    const detail = this.detail();
    const account = this.formAccount();
    if (!this.crossCurrency() || !detail || !account) {
      return null;
    }
    const amount = parseAmountText(this.formAmount(), account.currency);
    const original = parseMoneyText(this.formOriginal());
    if (amount === null || original === null) {
      return null;
    }
    return fxConversionLine({
      amount: String(amount),
      currency: account.currency,
      original_amount: String(original),
      original_currency: detail.currency,
      fx_rate: String(Number((amount / original).toFixed(10))),
    });
  });
  readonly siblings = computed(() => {
    const detail = this.detail();
    return (detail?.group_members ?? []).filter(member => member.id !== detail?.id);
  });
  readonly chips = computed<Chip[]>(() => {
    const detail = this.detail();
    if (!detail) {
      return [];
    }
    const rules = detail.rules?.length ? detail.rules.map(rule => rule.name) : detail.rule_names ?? [];
    return [...(detail.tags ?? []).map(tag => ({ label: `#${tag}`, tag: true })), ...rules.map(name => ({ label: name, tag: false }))];
  });
  readonly related = computed<RelatedLine[]>(() => {
    const detail = this.detail();
    if (!detail) {
      return [];
    }
    const line = (entry: LedgerEntry, label: string): RelatedLine => ({ id: entry.id, label, amount: entry.amount, currency: entry.currency });
    const lines: RelatedLine[] = [];
    for (const child of detail.children ?? []) {
      lines.push(line(child, [this.kindLabels[child.kind], child.name].filter(Boolean).join(' · ')));
    }
    if (detail.transfer_counterpart) {
      const other = detail.transfer_counterpart;
      lines.push(line(other, `${this.kindLabels[other.kind]} · ${other.account_name}`));
    }
    if (detail.group?.kind !== 'split') {
      // A split's members are listed by its group view instead.
      for (const sibling of this.siblings()) {
        lines.push(line(sibling, `拆帳 · ${sibling.name || this.kindLabels[sibling.kind]} · ${sibling.account_name}`));
      }
    }
    if (detail.settles) {
      lines.push(line(detail.settles, `結清 · ${detail.settles.name || this.kindLabels[detail.settles.kind]}`));
    }
    const settleWord = detail.kind === 'payable' ? '還款' : '收款';
    for (const settlement of detail.settled_by ?? []) {
      lines.push(line(settlement, `${settleWord} · ${slashDate(settlement.entry_date)} · ${settlement.account_name}`));
    }
    if (detail.refunds) {
      lines.push(line(detail.refunds, `退款自 · ${detail.refunds.name || this.kindLabels[detail.refunds.kind]}`));
    }
    for (const refund of detail.refunded_by ?? []) {
      lines.push(line(refund, `退款 · ${slashDate(refund.entry_date)} · ${refund.account_name}`));
    }
    return lines;
  });
  /** Children on another account than the entry (a MOZE import shape): the API deletes them only when confirmed (#390). */
  readonly foreignChildren = computed(() => {
    const detail = this.detail();
    return detail ? (detail.children ?? []).filter(child => child.account_id !== detail.account_id) : [];
  });
  readonly deleteNotes = computed(() => {
    const detail = this.detail();
    if (!detail) {
      return [];
    }
    const notes = (detail.children ?? []).map(child => {
      const where = child.account_id !== detail.account_id ? `（在 ${child.account_name}）` : '';
      return `${this.kindLabels[child.kind]} ${formatMoney(child.amount, child.currency)}${where}`;
    });
    if (detail.transfer_counterpart) {
      const other = detail.transfer_counterpart;
      notes.push(`另一筆轉帳：${other.account_name} ${formatMoney(other.amount, other.currency)}`);
    }
    return notes;
  });
  readonly formMax = computed(() =>
    this.panel() === 'settle' ? Number(this.detail()?.open_amount ?? 0) : this.refundable(),
  );
  /** Cross-currency 抵銷 cap shown at ledger precision (`US$0.0001`), where formatMoney would round it to `US$0`. */
  readonly crossLimitText = computed(() => {
    const detail = this.detail();
    return detail ? `${currencySymbol(detail.currency)}${formatMoneyExact(detail.open_amount ?? '0')}` : '';
  });
  readonly settleLabel = computed(() => (this.detail()?.kind === 'payable' ? '新增還款' : '新增收款'));
  /**
   * A debt original once something came back (or MOZE closed it): `原始 $420 · 已收 $200 · 剩餘 $220` (已還 for a
   * payable; 已結清 in place of 剩餘 when closed). 已收 / 已還 is Σ of their settled values in the debt's currency (`settledValue`).
   */
  readonly breakdown = computed(() => {
    const detail = this.detail();
    if (!detail || detail.open_amount === null || (detail.kind !== 'receivable' && detail.kind !== 'payable')) {
      return null;
    }
    const back = settledBack(detail);
    if (back === 0 && !detail.is_closed) {
      return null;
    }
    const currency = detail.currency;
    const parts = [
      `原始 ${formatMoney(Math.abs(Number(detail.amount)), currency)}`,
      `${detail.kind === 'payable' ? '已還' : '已收'} ${formatMoney(back, currency)}`,
      detail.is_closed ? '已結清' : `剩餘 ${formatMoney(detail.open_amount, currency)}`,
    ];
    return parts.join(' · ');
  });

  ngOnInit(): void {
    this.route.paramMap.pipe(takeUntilDestroyed(this.destroyRef)).subscribe(params => {
      const passbook = params.get('eid') !== null;
      const id = Number(passbook ? params.get('eid') : params.get('id'));
      this.panel.set(null);
      this.merging.set(false);
      this.mozePreviewRequest++; // #509: a preview read for the previous entry is dropped
      this.mozeDelete.set(null);
      this.busy.set(false);
      this.panelOpener = null;
      // A definition read for the previous entry is dropped.
      this.scheduleRequest++;
      this.scheduleDefinition.set(null);
      this.routeEntryId.set(id);
      this.passbookId.set(passbook ? Number(params.get('id')) : null);
      const state = readGroupNavState(this.router, this.location);
      this.navState.set(state);
      this.closeTo = state.closeTo ?? null;
      // Another entry: drop the shown one at once, so nothing acts on it while the new one loads. A reload of the
      // same entry keeps it (and keeps it when that reload fails).
      if (this.detail()?.id !== id) {
        this.stepping.set(this.drawer() && (this.detail() !== null || this.stepping()));
        this.detail.set(null);
      }
      this.load(id);
    });
    this.service
      .getAccounts(true)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({ next: accounts => this.accounts.set(accounts), error: () => undefined });
  }

  /** Bumped per `load()`; a response for an earlier load (fast navigation between entries) is dropped. */
  private loadSeq = 0;

  /** The list the detail belongs to: the reminder centre or the passbook it was opened from, else the timeline. */
  private parentUrl(): string {
    if (this.closeTo === 'reminders') {
      return '/accounting/reminders';
    }
    const passbook = this.passbookId();
    if (passbook === null) {
      return this.router.serializeUrl(this.router.createUrlTree(['/accounting'], { queryParams: this.calendarQuery() }));
    }
    return `/accounting/accounts/${passbook}`;
  }

  /**
   * ✕ and after a delete: back to where the owner came from (in-app history), else the parent list. Opened with
   * `closeTo` it always goes to that page. A child of the group view goes back to the list the group view was opened
   * from (history not grown), never to the group view; a deep-linked group view has no list behind it, so the parent
   * list. On the calendar (a `day` in the URL) the list it lands on then shows the day the URL shows now, in place: the
   * grid may have moved the day while the drawer was open (`closeKeepingDay`).
   */
  close(): void {
    const target = readCalendarQuery(this.route.snapshot.queryParamMap);
    closeKeepingDay(this.router, this.location, this.navState(), this.parentUrl(), target, false);
  }

  /** A link to another member of the shown split (a sibling): it replaces this child in history. */
  isSibling(id: number): boolean {
    return this.siblingIds().has(id);
  }

  /** ↑ / ↓ of the drawer's bar: the timeline steps to the neighbouring entry. */
  stepEntry(delta: 1 | -1): void {
    this.calendarPane.commands()?.stepEntry(delta);
  }

  /** The drawer's two-column table: the four always-on cells, then the ones that carry something non-default. */
  readonly drawerFields = computed<{ label: string; value: string }[]>(() => {
    const detail = this.detail();
    if (!detail) {
      return [];
    }
    const [, month, day] = detail.entry_date.split('-').map(Number);
    const fields = [
      { label: '帳戶', value: detail.account_name },
      { label: this.debtKind() ? '對象' : '商家', value: (this.debtKind() ? detail.counterparty : detail.merchant) || '—' },
      { label: '日期', value: `${month}/${day} ${weekdayLabel(detail.entry_date)}` },
      { label: '時間', value: detail.entry_time ? detail.entry_time.slice(0, 5) : '—' },
    ];
    if (detail.project) {
      fields.push({ label: '專案', value: detail.project });
    }
    if (detail.kind !== 'expense' && detail.kind !== 'income') {
      fields.push({ label: '交易類型', value: this.kindLabel(detail.kind) });
    }
    if (this.eventKindLabel(detail) !== '單次') {
      fields.push({ label: '事件類型', value: this.eventKindLabel(detail) });
    }
    return fields;
  });

  /** The entry shown, only while it is also the one in the URL; writes act on nothing else. */
  private routedDetail(): EntryDetail | null {
    const detail = this.detail();
    return detail && detail.id === this.routeEntryId() ? detail : null;
  }

  /** True while `id` is still the entry shown and the one in the URL (a write's answer may arrive later). */
  private stillShowing(id: number): boolean {
    return this.detail()?.id === id && this.routeEntryId() === id;
  }

  /**
   * Runs a settle / refund / delete for the entry shown now. The result is applied only while that entry is still
   * shown; the request is dropped when the page is destroyed.
   */
  private runWrite(request: Observable<unknown>, id: number, done: () => void): void {
    this.busy.set(true);
    request.pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: () => {
        if (!this.stillShowing(id)) {
          return;
        }
        this.busy.set(false);
        done();
      },
      error: err => {
        if (!this.stillShowing(id)) {
          return;
        }
        this.busy.set(false);
        this.formError.set(scheduleActionError(err, this.toasts));
      },
    });
  }

  private lastLoadId: number | null = null;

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

  /** 重試 on the read-failure banner: the entry the route last asked for. */
  retry(): void {
    if (this.retrying()) {
      return;
    }
    if (this.lastLoadId !== null) {
      this.retrying.set(true);
      this.load(this.lastLoadId);
    }
  }

  /** `afterWrite`: a reload after a successful write; when it fails the stale record is cleared, not shown. */
  load(id: number, afterWrite = false): void {
    this.lastLoadId = id;
    const seq = ++this.loadSeq;
    this.service
      .getEntry(id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: detail => {
          if (seq === this.loadSeq) {
            this.stepping.set(false);
            this.detail.set(detail);
            this.loadError.set(false);
            this.endRetry(true);
          }
        },
        error: () => {
          if (seq === this.loadSeq) {
            this.stepping.set(false);
            if (afterWrite || this.detail()?.id !== id) {
              this.detail.set(null);
            }
            this.loadError.set(true);
            this.endRetry(false);
          }
        },
      });
  }

  /** 與其他記錄合併: opens the sheet (closing an inline panel first). */
  openMerge(): void {
    if (!this.canMerge() || this.busy()) {
      return;
    }
    this.panel.set(null);
    this.merging.set(true);
  }

  /** The sheet merged: the record now belongs to a group; the notice and 復原 live in `GroupChangeService`. */
  onMerged(result: SplitMergeResult): void {
    this.merging.set(false);
    this.groupChanges.merged(result);
    const id = this.detail()?.id;
    if (id !== undefined) {
      this.load(id, true);
    }
  }

  kindLabel(kind: EntryKind): string {
    return this.kindLabels[kind];
  }

  /** 事件類型 of the entry: the schedule that wrote it, else 單次. */
  eventKindLabel(detail: EntryDetail): '單次' | '週期' | '分期' {
    const kind = detail.schedule?.kind;
    return kind === 'recurring' ? '週期' : kind === 'installment' ? '分期' : '單次';
  }

  edit(): void {
    const detail = this.detail();
    if (!detail || !this.canEdit()) {
      return;
    }
    if (detail.schedule) {
      this.formError.set(null);
      this.openSchedulePanel('scope', '.scope-one');
      this.loadSchedule();
      return;
    }
    this.router.navigate(['/accounting/entries', detail.id, 'edit'], { queryParamsHandling: 'preserve' });
  }

  /** Opens the scope / repost panel and moves focus into it; the opener gets focus back when it closes. */
  private openSchedulePanel(panel: 'scope' | 'repost', focus: string): void {
    if (this.panel() !== 'scope' && this.panel() !== 'repost') {
      const active = this.host.nativeElement.ownerDocument.activeElement;
      this.panelOpener = active instanceof HTMLElement && this.host.nativeElement.contains(active) ? active : null;
    }
    this.panel.set(panel);
    this.focusInPanel(focus);
  }

  private focusInPanel(selector: string): void {
    afterNextRender(() => this.host.nativeElement.querySelector<HTMLElement>(selector)?.focus(), { injector: this.injector });
  }

  /** #509: reads the server's preview for the MOZE-era reward row `id` (a GET; nothing is deleted by asking); a
   *  newer read or a closed dialog drops it. */
  private loadMozePreview(id: number): void {
    const request = ++this.mozePreviewRequest;
    this.mozeDelete.set({ state: 'loading' });
    this.service
      .previewMozeRewardDelete(id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: preview => {
          if (request === this.mozePreviewRequest && this.stillShowing(id)) {
            this.mozeDelete.set({ state: 'ready', preview });
          }
        },
        error: (err: unknown) => {
          if (request === this.mozePreviewRequest && this.stillShowing(id)) {
            // a refusal the app has words for (not deletable, the cutover lock) says why; anything else, an
            // answer that does not hold together included, is unread
            this.mozeDelete.set({ state: 'failed', text: knownWriteReason(err) ?? MOZE_PREVIEW_FAILED_TEXT });
          }
        },
      });
  }

  /** 重試 in the MOZE reward delete dialog after a failed preview. */
  retryMozePreview(): void {
    const detail = this.routedDetail();
    if (detail?.moze_reward && this.panel() === 'delete' && this.mozeDelete()?.state === 'failed') {
      this.loadMozePreview(detail.id);
    }
  }

  /** Esc / 取消: closes the open panel and returns focus to the control that opened it. */
  closePanel(): void {
    this.mozePreviewRequest++;
    this.mozeDelete.set(null);
    this.panel.set(null);
    const opener = this.panelOpener;
    this.panelOpener = null;
    if (opener?.isConnected) {
      afterNextRender(() => opener.focus(), { injector: this.injector });
    }
  }

  /** The definition of the period (its lines and this period's amounts). */
  private loadSchedule(): void {
    const link = this.scheduleLink();
    if (!link) {
      return;
    }
    const request = ++this.scheduleRequest;
    this.scheduleDefinition.set(null);
    this.service
      .getScheduleDefinition(link.definition_id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: definition => {
          if (request !== this.scheduleRequest) {
            return;
          }
          this.scheduleDefinition.set(definition);
          const instance = definition.instances.find(item => item.id === link.instance_id);
          this.repostAmounts.set(alignedRepostAmounts(instance?.amounts ?? null, definition.template.lines));
          if (this.panel() === 'repost') {
            this.focusInPanel('.repost-amount');
          }
        },
        error: () => {
          if (request === this.scheduleRequest) {
            this.formError.set('排程讀取失敗，請稍後再試。');
          }
        },
      });
  }

  /** The manage sheet of the schedule in 提醒中心 › 借還款追蹤. */
  openSchedule(definitionId: number): void {
    this.router.navigate(['/accounting/reminders'], { queryParams: { tab: 'debts', schedule: definitionId } });
  }

  /** 編輯這一筆: the entry form for kinds it edits, else the repost panel with the period's amounts. */
  editOne(): void {
    const detail = this.routedDetail();
    if (!detail) {
      return;
    }
    if (this.formEditable()) {
      this.router.navigate(['/accounting/entries', detail.id, 'edit'], { queryParamsHandling: 'preserve' });
      return;
    }
    this.openSchedulePanel('repost', '.repost-amount');
  }

  /**
   * 編輯整個排程: the entry form in definition mode (not for an imported definition before cutover), keeping the
   * calendar month / day.
   */
  editSchedule(): void {
    const link = this.scheduleLink();
    const definition = this.scheduleDefinition();
    if (!link || !definition || definition.locked || definition.status === 'ended') {
      return;
    }
    this.router.navigate(['/accounting/entry'], { queryParams: { schedule: link.definition_id, ...this.calendarQuery() } });
  }

  setRepostAmount(index: number, value: string): void {
    this.repostAmounts.update(list => list.map((amount, at) => (at === index ? value.trim() : amount)));
  }

  /** 重新入帳: the period's entries are replaced; the page follows the entry that took this one's place. */
  submitRepost(): void {
    const detail = this.routedDetail();
    const link = this.scheduleLink();
    if (!detail || !link || this.busy() || this.repostLines().length === 0) {
      return;
    }
    // one amount per current template line, never a stale pinned extra (R2)
    const lines = this.repostLines();
    const amounts = parseAmountFields(
      lines.map(line => this.repostAmounts()[line.index] ?? ''),
      lines.map(line => line.currency),
    );
    if (amounts === null) {
      this.formError.set('金額格式不正確');
      return;
    }
    const id = detail.id;
    const position = Math.max(link.posted_entry_ids.indexOf(id), 0);
    this.busy.set(true);
    this.formError.set(null);
    this.service
      .repostScheduleInstance(link.instance_id, amounts)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: instance => {
          if (!this.stillShowing(id)) {
            return;
          }
          this.busy.set(false);
          this.panel.set(null);
          this.panelOpener = null;
          const next = instance.posted_entry_ids[position] ?? instance.posted_entry_ids[0];
          if (next !== undefined) {
            this.router.navigate(['/accounting/entries', next], { replaceUrl: true, queryParamsHandling: 'preserve' });
          } else {
            this.load(id, true);
          }
        },
        error: (error: unknown) => {
          if (!this.stillShowing(id)) {
            return;
          }
          this.busy.set(false);
          this.formError.set(scheduleActionError(error, this.toasts));
        },
      });
  }

  /** 重新入帳 on a partial period: the repost panel with the period's current amounts. */
  repostPartial(): void {
    if (!this.routedDetail() || this.locked()) {
      return;
    }
    this.formError.set(null);
    this.openSchedulePanel('repost', '.repost-amount');
    this.loadSchedule();
  }

  /** 保留部分: keep what is left of the period. */
  acceptPartial(): void {
    const detail = this.routedDetail();
    const link = this.scheduleLink();
    if (!detail || !link || this.locked()) {
      return;
    }
    const id = detail.id;
    this.formError.set(null);
    this.runWrite(this.service.acceptPartialScheduleInstance(link.instance_id), id, () => this.load(id, true));
  }

  /** 複製: a new entry prefilled from this one, keeping the calendar month / day. */
  copy(): void {
    const detail = this.detail();
    if (detail) {
      this.router.navigate(['/accounting/entry'], { queryParams: { copy: detail.id, ...this.calendarQuery() } });
    }
  }

  openPanel(panel: 'settle' | 'refund' | 'delete' | 'reopen' | 'close'): void {
    const detail = this.routedDetail();
    if (!detail || this.locked()) {
      return;
    }
    const active = this.host.nativeElement.ownerDocument.activeElement;
    this.panelOpener = active instanceof HTMLElement && this.host.nativeElement.contains(active) ? active : null;
    this.formError.set(null);
    this.formNote.set('');
    this.formDate.set(this.today);
    this.formOriginal.set('');
    const form = panel === 'settle' || panel === 'refund'; // the others are confirms without fields
    if (form) {
      const accounts = panel === 'settle' ? this.settleAccounts() : this.sameCurrencyAccounts();
      const own = accounts.find(account => account.id === detail.account_id);
      const chosen = own ?? accounts[0] ?? null;
      this.formAccountId.set(chosen?.id ?? null);
      this.applyAccountDefault(detail, panel, panel === 'settle' && !!chosen && chosen.currency !== detail.currency);
    }
    this.panel.set(panel);
    this.mozePreviewRequest++;
    this.mozeDelete.set(null);
    if (panel === 'delete' && detail.moze_reward) {
      this.loadMozePreview(detail.id); // #509: the dialog shows the server's preview (a read), never client state
    }
    if (panel === 'delete' && this.drawer()) {
      // In the drawer the confirm renders at the end of the scrolling body: bring it into view, ⏎ lands on 取消.
      afterNextRender(
        () => {
          const confirm = this.host.nativeElement.querySelector<HTMLElement>('.delete-confirm');
          confirm?.scrollIntoView?.({ block: 'nearest' });
          confirm?.querySelector<HTMLElement>('.delete-cancel')?.focus();
        },
        { injector: this.injector },
      );
    }
    if (panel === 'reopen' || panel === 'close') {
      // The confirm renders below the related rows: focus brings it into view, and ⏎ lands on 取消, not the opener.
      this.focusInPanel('.debt-cancel');
    }
    if (panel === 'delete' && detail.moze_reward && !this.drawer()) {
      this.focusInPanel('.delete-cancel'); // the preview arrives below the page's rows: ⏎ lands on 取消
    }
    if (form) {
      // Keys start inside the form, so Esc / ⏎ reach it.
      afterNextRender(() => this.host.nativeElement.querySelector<HTMLElement>('.form-amount')?.focus(), {
        injector: this.injector,
      });
    }
  }

  /**
   * Esc with an inline panel (收款 / 還款 / 退款 / 刪除) open closes that panel first and is marked handled, so the
   * layout's Esc does not also close the sheet. ⏎ in an inline-form field submits it (not on a select, a button or an
   * IME commit).
   */
  onKeydown(event: KeyboardEvent): void {
    if (isHandledKey(event) || this.panel() === null) {
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      this.closePanel();
      return;
    }
    const target = event.target as HTMLElement | null;
    if (
      event.key === 'Enter' &&
      (this.panel() === 'settle' || this.panel() === 'refund' || this.panel() === 'repost') &&
      target?.closest('.inline-form') &&
      !NO_ENTER_SAVE_TAGS.has(target.tagName)
    ) {
      event.preventDefault();
      if (!this.busy()) {
        if (this.panel() === 'repost') {
          this.submitRepost();
        } else {
          this.submitForm();
        }
      }
    }
  }

  setFormAccount(value: string): void {
    const detail = this.detail();
    const wasCross = this.crossCurrency();
    this.formAccountId.set(Number(value));
    this.formError.set(null);
    if (!detail) {
      return;
    }
    const nowCross = this.crossCurrency();
    if (wasCross !== nowCross) {
      this.applyAccountDefault(detail, this.panel(), nowCross);
    } else if (nowCross) {
      // Foreign to foreign: 金額 was in the other account's currency; 抵銷 stays as typed.
      this.formAmount.set('');
    }
  }

  /** The amount fields' default for an account: cross-currency → empty 金額 and 抵銷 = open amount; else 金額 = the cap. */
  private applyAccountDefault(detail: EntryDetail, panel: DetailPanel, cross: boolean): void {
    if (cross) {
      this.formAmount.set('');
      this.formOriginal.set(formatMoneyExact(detail.open_amount ?? '0'));
      return;
    }
    const max = panel === 'refund' ? this.refundable() : Number(detail.open_amount ?? 0);
    this.formAmount.set(max > 0 ? amountString(max, detail.currency) : '');
    this.formOriginal.set('');
  }

  submitForm(): void {
    const detail = this.routedDetail();
    const panel = this.panel();
    if (!detail || (panel !== 'settle' && panel !== 'refund')) {
      return;
    }
    const accountId = this.formAccountId();
    if (accountId === null) {
      this.formError.set('請選擇帳戶');
      return;
    }
    const account = this.formAccount();
    const cross = this.crossCurrency() && !!account;
    const amountCurrency = cross ? account.currency : detail.currency;
    const value = parseAmountText(this.formAmount(), amountCurrency);
    if (value === null) {
      this.formError.set('請輸入金額');
      return;
    }
    let originalAmount: string | undefined;
    if (cross) {
      const original = parseMoneyExact(this.formOriginal());
      if (original === null) {
        this.formError.set('請輸入金額');
        return;
      }
      const openAmount = formatMoneyExact(detail.open_amount ?? '0');
      if (moneyUnits(original) > moneyUnits(openAmount)) {
        this.formError.set(`金額不可超過 ${currencySymbol(detail.currency)}${openAmount}`);
        return;
      }
      originalAmount = original;
    } else {
      const max = this.formMax();
      if (value > max + 1e-9) {
        this.formError.set(`金額不可超過 ${formatMoney(max, detail.currency)}`);
        return;
      }
    }
    const body = {
      account_id: accountId,
      amount: amountString(value, amountCurrency),
      ...(originalAmount !== undefined ? { original_amount: originalAmount } : {}),
      entry_date: this.formDate(),
      entry_time: null,
      description: this.formNote().trim() || null,
    };
    const id = detail.id;
    const request = panel === 'settle' ? this.service.settleEntry(id, body) : this.service.refundEntry(id, body);
    this.runWrite(request, id, () => {
      this.panel.set(null);
      this.load(id, true);
    });
  }

  /** #391: 重新開啟 / 標記結清 confirmed. The flag only; the entry reloads with its new remainder. */
  confirmDebt(): void {
    const detail = this.routedDetail();
    const panel = this.panel();
    if (!detail || this.locked() || this.busy() || (panel !== 'reopen' && panel !== 'close')) {
      return;
    }
    const id = detail.id;
    this.runWrite(panel === 'reopen' ? this.service.reopenDebt(id) : this.service.closeDebt(id), id, () => {
      this.panel.set(null);
      this.load(id, true);
    });
  }

  confirmDelete(scope: 'entry' | 'group'): void {
    const detail = this.routedDetail();
    if (!detail || this.locked()) {
      return;
    }
    const id = detail.id;
    if (detail.moze_reward) {
      // #509: only what the server's preview listed is confirmed; without a preview there is nothing to confirm
      const current = this.mozeDelete();
      if (scope !== 'entry' || current?.state !== 'ready' || current.preview.rows[0].id !== id) {
        return;
      }
      this.runWrite(this.service.deleteMozeReward(id, current.preview.cascade), id, () => this.close());
      return;
    }
    // The dialog listed the children on another account, so this delete confirms them (#390).
    const request =
      scope === 'group' && detail.group
        ? this.service.deleteSplit(detail.group.id)
        : this.service.deleteEntry(id, this.foreignChildren().length > 0);
    this.runWrite(request, id, () => this.close());
  }
}
