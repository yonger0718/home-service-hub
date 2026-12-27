import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  Injector,
  OnInit,
  afterNextRender,
  computed,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { LocationStrategy, NgTemplateOutlet } from '@angular/common';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router, RouterLink, UrlTree } from '@angular/router';
import { EMPTY, Observable, Subject, catchError, map, merge, of, switchMap, tap } from 'rxjs';

import {
  AccountDetail,
  AccountGroup,
  AccountInput,
  LedgerAccount,
  Project,
  RewardRule,
  RewardUsage,
  RoundingMode,
} from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { AccountIconComponent } from '../account-icon/account-icon';
import { accountLabel, isHandledKey, restoreOverlayFocus, trapFocus } from '../accounting-ui';
import { DueRule, cycleText, dueDate, statementPeriod } from '../cycle';
import { DirtyAware, DirtyFormRegistry } from '../dirty-form.service';
import { shortDate, todayIso } from '../dates';
import { balanceNegative, balanceText, valuationHint } from '../account-balance';
import { CREDIT_ALERT_BLOCK_HINT, CreditAlertBlock, creditAlertBlock, otherFamilyMembers } from '../balance-alert';
import { decimalText, formatMoney } from '../format';
import { fieldErrors, writeErrorMessage } from '../http-errors';
import { guardedRetry } from '../../../services/toast-retry';
import { injectToasts } from '../../../services/toast.service';
import { logoFileTooLarge, logoUploadErrorMessage } from '../logo-upload-errors';
import { RewardRuleSheetComponent } from '../reward-rule-sheet/reward-rule-sheet';
import { AccountLookSectionComponent, lookSummary } from './look-section/look-section';
import { AccountRulesComponent } from './rules-section/rules-section';
import { basicOverlapRuleId, ruleState, ruleToInput } from '../reward-rule-text';
import { HeaderBellComponent } from '../../shell/header-bell/header-bell';
import { SwitchComponent } from '../../ui/switch/switch';
import { StepperComponent } from '../../ui/stepper/stepper';
import { AmountFieldComponent, groupAmount } from '../../ui/amount-field/amount-field';
import { PickerComponent, PickerOption } from '../../ui/picker/picker';
import { SegToggleComponent, SegToggleOption } from '../../ui/seg-toggle/seg-toggle';
import { SheetPullDirective } from '../sheet-pull.directive';

export { decimalText } from '../format';

export const ROUNDING_LABELS: Record<RoundingMode, string> = {
  keep: '不處理',
  round: '四捨五入',
  floor: '無條件捨去',
  ceil: '無條件進位',
};

/** 繳款期限 three-way; `none` stands for the form's empty `due_rule`. */
export const DUE_RULE_OPTIONS: SegToggleOption[] = [
  { value: 'none', label: '未設定' },
  { value: 'fixed_day', label: '每月固定日' },
  { value: 'days_after_closing', label: '結帳後' },
];

interface AccountForm {
  name: string;
  currency: string;
  opening_balance: string;
  group_id: number | null;
  icon: string;
  logo: string | null;
  color: string;
  note: string;
  sort_order: number;
  include_in_total: boolean;
  cash_equivalent: boolean;
  is_archived: boolean;
  is_credit: boolean;
  closing_day: string;
  due_rule: DueRule | '';
  due_value: string;
  credit_limit: string;
  /** 提醒值 as typed; empty = no alert. Compared with the balance, or on a credit account the available credit. */
  balance_alert_below: string;
  combined_account_id: number | null;
  credit_sharing_id: string | null;
  auto_pay_account_id: number | null;
  fx_fee_on: boolean;
  fx_fee_pct: string;
  fx_fee_rounding: RoundingMode;
  fx_fee_refundable: boolean;
}

const EMPTY_FORM: AccountForm = {
  name: '', currency: 'TWD', opening_balance: '0', group_id: null, icon: '', logo: null, color: '', note: '', sort_order: 0,
  include_in_total: true, cash_equivalent: false, is_archived: false, is_credit: false, closing_day: '', due_rule: '', due_value: '',
  credit_limit: '', balance_alert_below: '', combined_account_id: null, credit_sharing_id: null, auto_pay_account_id: null,
  fx_fee_on: false, fx_fee_pct: '', fx_fee_rounding: 'keep', fx_fee_refundable: false,
};

function intOrNull(value: string): number | null {
  const parsed = Number.parseInt(value, 10);
  return Number.isFinite(parsed) ? parsed : null;
}

/** A whole number within [min, max], typed as text. */
function validDay(text: string, min: number, max: number): boolean {
  return /^\d+$/.test(text) && Number(text) >= min && Number(text) <= max;
}

function textOrNull(value: string): string | null {
  return value.trim() ? value.trim() : null;
}

/** Toast when the 釘選 switch could not be saved (the switch has gone back). */
export const PIN_FAILED_TEXT = '釘選沒有儲存，請再試一次';

/** Full `AccountInput` of a loaded account; omits `credit_sharing_members`, so saving it leaves the membership alone. */
export function accountToInput(account: AccountDetail): AccountInput {
  return {
    name: account.name,
    currency: account.currency,
    opening_balance: decimalText(account.opening_balance) || '0',
    is_archived: account.is_archived,
    group_id: account.group_id,
    icon: account.icon,
    logo: account.logo,
    color: account.color,
    note: account.note ?? null,
    sort_order: account.sort_order,
    include_in_total: account.include_in_total,
    is_credit: account.is_credit,
    closing_day: account.closing_day,
    due_rule: account.due_rule,
    due_value: account.due_value,
    credit_limit: account.credit_limit === null ? null : decimalText(account.credit_limit),
    combined_account_id: account.combined_account_id,
    credit_sharing_id: account.credit_sharing_id,
    auto_pay_account_id: account.auto_pay_account_id,
    fx_fee_pct: account.fx_fee_pct === null ? null : decimalText(account.fx_fee_pct),
    fx_fee_rounding: account.fx_fee_rounding,
    fx_fee_refundable: account.fx_fee_refundable,
  };
}

function formFrom(account: AccountDetail): AccountForm {
  return {
    name: account.name,
    currency: account.currency,
    opening_balance: decimalText(account.opening_balance) || '0',
    group_id: account.group_id,
    icon: account.icon ?? '',
    logo: account.logo ?? null,
    color: account.color ?? '',
    note: account.note ?? '',
    sort_order: account.sort_order,
    include_in_total: account.include_in_total,
    cash_equivalent: account.cash_equivalent ?? false,
    is_archived: account.is_archived,
    is_credit: account.is_credit,
    closing_day: account.closing_day === null ? '' : String(account.closing_day),
    due_rule: account.due_rule ?? '',
    due_value: account.due_value === null ? '' : String(account.due_value),
    credit_limit: decimalText(account.credit_limit),
    balance_alert_below: decimalText(account.balance_alert_below),
    combined_account_id: account.combined_account_id,
    credit_sharing_id: account.credit_sharing_id,
    auto_pay_account_id: account.auto_pay_account_id,
    fx_fee_on: account.fx_fee_pct !== null,
    fx_fee_pct: decimalText(account.fx_fee_pct),
    fx_fee_rounding: (account.fx_fee_rounding ?? 'keep') as RoundingMode,
    fx_fee_refundable: account.fx_fee_refundable,
  };
}

/**
 * `members`: the other cards sharing this account's limit; sent in full, the backend applies the diff (Task 16).
 * `balance_alert_below` (`alertBlocked`: its row is disabled):
 * - same kind as loaded: sent only when it differs from the loaded value (null clears it), and never while the row is
 *   disabled, so a save that could not or did not touch it leaves the stored value alone;
 * - `is_credit` changed: the stored number belonged to the other kind, so the typed value always goes out, the loaded
 *   number typed again included, and null replaces a stored value (a disabled row sends null too).
 */
function formToInput(form: AccountForm, members: number[], loaded: AccountDetail | null, alertBlocked: boolean): AccountInput {
  const credit = form.is_credit;
  const alert = alertBlocked ? null : textOrNull(form.balance_alert_below);
  const storedAlert = textOrNull(decimalText(loaded?.balance_alert_below));
  const kindChanged = loaded !== null && loaded.is_credit !== credit;
  const sendAlert = kindChanged ? alert !== null || storedAlert !== null : !alertBlocked && alert !== storedAlert;
  return {
    name: form.name.trim(),
    currency: form.currency.trim().toUpperCase(),
    opening_balance: form.opening_balance.trim() || '0',
    is_archived: form.is_archived,
    group_id: form.group_id,
    icon: textOrNull(form.icon),
    logo: form.logo,
    color: textOrNull(form.color),
    note: textOrNull(form.note),
    sort_order: form.sort_order,
    include_in_total: form.include_in_total,
    is_credit: credit,
    closing_day: intOrNull(form.closing_day),
    due_rule: credit && form.due_rule ? form.due_rule : null,
    due_value: credit && form.due_rule ? intOrNull(form.due_value) : null,
    credit_limit: credit ? textOrNull(form.credit_limit) : null,
    combined_account_id: credit ? form.combined_account_id : null,
    credit_sharing_id: credit ? form.credit_sharing_id : null,
    credit_sharing_members: credit ? [...members].sort((a, b) => a - b) : [],
    auto_pay_account_id: credit ? form.auto_pay_account_id : null,
    fx_fee_pct: form.fx_fee_on ? textOrNull(form.fx_fee_pct) : null,
    fx_fee_rounding: form.fx_fee_on ? form.fx_fee_rounding : null,
    fx_fee_refundable: form.fx_fee_on && form.fx_fee_refundable,
    ...(!credit && form.cash_equivalent !== (loaded?.cash_equivalent ?? false) ? { cash_equivalent: form.cash_equivalent } : {}),
    ...(sendAlert ? { balance_alert_below: alert } : {}),
  };
}

function sameForm(a: AccountForm, b: AccountForm): boolean {
  return (Object.keys(a) as (keyof AccountForm)[]).every(key => a[key] === b[key]);
}

function sameMembers(a: readonly number[], b: readonly number[]): boolean {
  return a.length === b.length && a.every(id => b.includes(id));
}

/** The nearest scrolling ancestor (the pane at ≥ 760 px), or null for the viewport. */
function scrollerOf(element: HTMLElement): HTMLElement | null {
  for (let node = element.parentElement; node; node = node.parentElement) {
    const overflow = getComputedStyle(node).overflowY;
    if (overflow === 'auto' || overflow === 'scroll') {
      return node;
    }
  }
  return null;
}

/** The page's titled sections, in order; the sticky chips jump to them (C1 Task 5). */
export type SectionId = 'basic' | 'look' | 'card' | 'reward' | 'fx' | 'more';

export const SECTIONS: readonly { id: SectionId; title: string }[] = [
  { id: 'basic', title: '基本' },
  { id: 'look', title: '外觀' },
  { id: 'card', title: '信用卡' },
  { id: 'reward', title: '回饋規則' },
  { id: 'fx', title: '國外交易' },
  { id: 'more', title: '其他' },
];

/**
 * The section each saveable field (and API error key) lives in: a save that fails jumps to the first (Task 8).
 * `balance_alert_below` is not listed: its row is in 基本 or 信用卡 depending on the form (`sectionOf`).
 */
export const FIELD_SECTION: Readonly<Record<string, SectionId>> = {
  name: 'basic', currency: 'basic', group_id: 'basic', opening_balance: 'basic', closing_day: 'basic',
  include_in_total: 'basic', cash_equivalent: 'basic', sort_order: 'basic',
  icon: 'look', color: 'look', logo: 'look',
  is_credit: 'card', due_rule: 'card', due_value: 'card', credit_limit: 'card', combined_account_id: 'card',
  credit_sharing_id: 'card', credit_sharing_members: 'card', auto_pay_account_id: 'card',
  fx_fee_on: 'fx', fx_fee_pct: 'fx', fx_fee_rounding: 'fx', fx_fee_refundable: 'fx',
  note: 'more', is_archived: 'more',
};

/** A link's section scroll (`landOn`): the page must keep its size this long before it scrolls. */
export const LANDING_SETTLE_MS = 100;
/** How long after the account is shown a link's section scroll still follows the page's size. */
export const LANDING_WINDOW_MS = 5000;

/** Phone rows whose control (a stepper, an amount field or the 外觀 look block) opens in the page's bottom sheet. */
export type SheetRow =
  | 'opening_balance' | 'closing_day' | 'due_value' | 'credit_limit' | 'balance_alert_below' | 'fx_fee_pct' | 'look';

/** Where 回饋規則總覽 sends the owner back to: its own path and query, never another page or a fragment. */
const BACK_PATTERN = /^\/accounting\/reward-rules(\?[^#]*)?$/;

/** The `back` query parameter, accepted only when it is the overview's URL (`back` is untrusted input). */
export function safeBack(raw: string | null): string | null {
  return raw !== null && BACK_PATTERN.test(raw) ? raw : null;
}

interface LoadedAccount {
  loadId: number;
  id: number | null;
  detail: AccountDetail | null;
}

@Component({
  selector: 'app-account-settings',
  standalone: true,
  imports: [
    RouterLink, AccountIconComponent, RewardRuleSheetComponent, SwitchComponent, StepperComponent, AmountFieldComponent,
    PickerComponent, SegToggleComponent, NgTemplateOutlet, AccountLookSectionComponent, AccountRulesComponent,
    SheetPullDirective, HeaderBellComponent,
  ],
  templateUrl: './account-settings.html',
  styleUrls: ['../sheet.scss', './account-settings.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(keydown)': 'onKeydown($event)' },
})
export class AccountSettingsComponent implements OnInit, DirtyAware {
  private service = inject(AccountingService);
  private readonly toasts = injectToasts();
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  private readonly locationStrategy = inject(LocationStrategy);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly injector = inject(Injector);
  private readonly layoutMode = inject(LayoutModeService);
  /** Below 760 px: grouped rows, a bottom sheet for stepper / amount rows and the look block, and the 放棄 / 儲存 bar. */
  readonly phone = computed(() => this.layoutMode.mode() === 'phone');
  /** N, 記一筆 and the layout's ✕ / Esc / backdrop ask before unsaved input is dropped (spec §4.3). */
  readonly dirty = inject(DirtyFormRegistry);
  /** Focused element when 放棄未儲存的內容？ opened; 留下 returns focus there. */
  private discardOpener: HTMLElement | null = null;

  private destroyRef = inject(DestroyRef);
  private loadId = 0;
  /** resetFlag() requests; merged into the navigation sequence so a navigation cancels them. */
  private readonly resets = new Subject<number>();

  /** From `paramMap` (observable): at ≥ 760 px the pane reuses this component when only `:id` changes (Task 21). */
  readonly accountId = signal<number | null>(null);
  /** `?back=` from 回饋規則總覽 (through safeBack): ✕, a save and a link-opened rule sheet's close return there. */
  private readonly backParam = signal<string | null>(null);
  readonly back = computed<string | null>(() => safeBack(this.backParam()));
  /** ✕ and a return: the overview at this account's card with `back`, otherwise the passbook (or the list). */
  readonly closeTarget = computed<UrlTree | unknown[] | string>(() => {
    const id = this.accountId();
    const back = this.back();
    if (id === null) {
      return '/accounting/accounts';
    }
    if (back === null) {
      return ['/accounting/accounts', id];
    }
    const tree = this.router.parseUrl(back);
    tree.fragment = `card-${id}`;
    return tree;
  });
  /** Real `href` for ✕ (base href included), so modified clicks open normally while plain clicks go through `close()`. */
  readonly closeHref = computed(() => {
    const target = this.closeTarget();
    const tree = target instanceof UrlTree
      ? target
      : this.router.createUrlTree(Array.isArray(target) ? target : [target]);
    return this.locationStrategy.prepareExternalUrl(this.router.serializeUrl(tree));
  });
  /** Id of the account whose response is applied to the form; writes target this id only. */
  readonly loadedId = signal<number | null>(null);
  readonly loading = signal(false);
  /** Re-read on every open (navigation), so a page kept open past midnight shows the current cycle. */
  readonly today = signal(todayIso());

  readonly detail = signal<AccountDetail | null>(null);
  readonly accounts = signal<LedgerAccount[]>([]);
  readonly groups = signal<AccountGroup[]>([]);
  readonly form = signal<AccountForm>(EMPTY_FORM);
  readonly sharing = signal<number[]>([]);
  /** The form and 額度共用 selection as loaded (or last saved): anything else is unsaved input. */
  private readonly baseline = signal<AccountForm>(EMPTY_FORM);
  private readonly sharingBaseline = signal<number[]>([]);
  readonly errors = signal<Record<string, string>>({});
  readonly message = signal<string | null>(null);
  readonly saving = signal(false);
  readonly confirmDelete = signal(false);

  /** Uploaded image hash. Patched by upload/remove only; apply() never runs for an image write (dirty form stays). */
  readonly logoHash = signal<string | null>(null);
  readonly uploadingLogo = signal(false);

  /**
   * 釘選 as stored. Like the logo it is written at once through its own call (`PUT /accounts/{id}/pin`), not with
   * 儲存: the account save marks the account 已自訂 (a MOZE import then stops refreshing its settings) and a pin must
   * not. So it is outside `form`: toggling it leaves the dirty form, its baseline and the 未儲存 count alone.
   */
  readonly pinned = signal(false);
  readonly pinBusy = signal(false);
  /** The row shows for a saved account whose API reports the field (an older API has no pin to set). */
  readonly pinShown = computed(() => this.accountId() !== null && this.detail()?.is_pinned !== undefined);

  readonly roundingOptions = Object.entries(ROUNDING_LABELS) as [RoundingMode, string][];
  readonly roundingPickerOptions: PickerOption[] = this.roundingOptions.map(([value, label]) => ({ value, label }));
  readonly formatMoney = formatMoney;
  readonly balanceText = balanceText;
  readonly balanceNegative = balanceNegative;
  readonly valuationHint = valuationHint;

  readonly currencyLocked = computed(() => (this.detail()?.entry_count ?? 0) > 0);
  /** Edit mode whose account never loaded: nothing to save or delete (✓ and 刪除 stay disabled). */
  readonly loadFailed = computed(() => this.accountId() !== null && !this.loading() && this.loadedId() !== this.accountId());
  /**
   * Errors found before sending: closing day 1–31; with a due rule, the due value is required — a fixed due day
   * 1–31, days after closing 1–120 (the stepper's max and the API's `due_value le=120`).
   */
  readonly localErrors = computed(() => {
    const form = this.form();
    const errors: Record<string, string> = {};
    const closing = form.closing_day.trim();
    if (closing && !validDay(closing, 1, 31)) {
      errors['closing_day'] = '結帳日須為 1–31';
    }
    const due = form.due_value.trim();
    if (form.is_credit && form.due_rule) {
      if (!due) {
        errors['due_value'] = '請填繳款日或天數';
      } else if (form.due_rule === 'fixed_day' && !validDay(due, 1, 31)) {
        errors['due_value'] = '繳款日須為 1–31';
      } else if (form.due_rule === 'days_after_closing' && !validDay(due, 1, 120)) {
        errors['due_value'] = '請輸入大於 0 的天數';
      }
    }
    return errors;
  });
  readonly closingDay = computed(() => intOrNull(this.form().closing_day));
  readonly period = computed(() => statementPeriod(this.closingDay(), this.today()));
  readonly cycleLabel = computed(() => {
    if (this.localErrors()['closing_day']) {
      return '';
    }
    return this.closingDay() === null ? '每月 1 日 – 月底' : '本期 ' + cycleText(this.period());
  });
  readonly dueValue = computed(() => intOrNull(this.form().due_value));
  protected readonly dueRuleOptions = DUE_RULE_OPTIONS;
  readonly dueLabel = computed(() => {
    const form = this.form();
    const value = intOrNull(form.due_value);
    if (!form.due_rule || value === null || this.localErrors()['closing_day'] || this.localErrors()['due_value']) {
      return '';
    }
    const due = dueDate(this.period().end, form.due_rule, value);
    const rule = form.due_rule === 'days_after_closing' ? `結帳日後 ${value} 天` : `每月 ${value} 日`;
    return due ? `${rule} → ${shortDate(due)}` : rule;
  });
  /**
   * Why the 可用額度 alert row is disabled, read from the form as it would be saved (the limit typed, the 主帳戶
   * picked, the 額度共用 boxes ticked): the API's rule for a null `available_credit`, applied to what a save would
   * store. Null when the row can be set, and always null on a non-credit account. A stored threshold stays as it is while the row is disabled.
   */
  readonly alertBlock = computed<CreditAlertBlock | null>(() => {
    const form = this.form();
    if (!form.is_credit) {
      return null;
    }
    return creditAlertBlock({
      hasLimit: form.credit_limit.trim() !== '',
      family: otherFamilyMembers(
        {
          id: this.loadedId(),
          combined_account_id: form.combined_account_id,
          combined_child_ids: this.detail()?.combined_child_ids,
        },
        this.accounts(),
      ),
      sharing: this.sharing(),
    });
  });
  /** 「先設定信用額度」 / 「先設定共用額度」 for the disabled row; empty otherwise. */
  readonly alertHint = computed(() => {
    const block = this.alertBlock();
    return block === null ? '' : CREDIT_ALERT_BLOCK_HINT[block];
  });
  private readonly others = computed(() =>
    this.accounts().filter(account => account.id !== this.accountId() && !account.is_archived),
  );
  readonly creditOthers = computed(() => this.others().filter(account => account.is_credit));
  /** The saved value of an id field, when it points at an archived account (edit mode): kept selectable, labelled. */
  private archivedCurrent(id: number | null): LedgerAccount[] {
    if (this.accountId() === null || id === null) {
      return [];
    }
    const current = this.accounts().find(account => account.id === id && account.is_archived);
    return current ? [current] : [];
  }
  /** 主帳戶: other open credit accounts, plus the saved one when it is archived (as the entry form does). */
  readonly masterOptions = computed(() => [...this.creditOthers(), ...this.archivedCurrent(this.form().combined_account_id)]);
  /** 自動扣繳: other open non-credit accounts, plus the saved one when it is archived. */
  readonly autopayOptions = computed(() => [
    ...this.others().filter(account => !account.is_credit),
    ...this.archivedCurrent(this.form().auto_pay_account_id),
  ]);

  readonly accountLabel = accountLabel;
  readonly groupOptions = computed<PickerOption[]>(() => [
    { value: '', label: '未分組' },
    ...this.groups().map(group => ({ value: String(group.id), label: group.name })),
  ]);
  readonly masterPickerOptions = computed(() => this.idOptions(this.masterOptions()));
  readonly autopayPickerOptions = computed(() => this.idOptions(this.autopayOptions()));
  private idOptions(accounts: LedgerAccount[]): PickerOption[] {
    return [{ value: '', label: '無' }, ...accounts.map(account => ({ value: String(account.id), label: accountLabel(account) }))];
  }
  /** Picker value of an id field: `''` for none. */
  idValue(id: number | null): string {
    return id === null ? '' : String(id);
  }
  /**
   * 額度共用 options: other non-archived credit accounts plus any saved member (an archived one too, so it can be
   * removed; it stays listed after being unchecked). New members can only be non-archived credit accounts.
   */
  readonly sharingOptions = computed(() => {
    const saved = this.detail()?.credit_sharing_members ?? [];
    return this.accounts().filter(
      account =>
        account.id !== this.accountId() &&
        (saved.includes(account.id) || (account.is_credit && !account.is_archived)),
    );
  });
  /** Current members from `AccountDetail.credit_sharing_members` (the saved state, not the pending selection). */
  readonly sharingCurrent = computed(() => {
    const self = this.loadedId();
    const names = (this.detail()?.credit_sharing_members ?? [])
      .filter(id => id !== self)
      .map(id => this.accounts().find(account => account.id === id)?.name ?? `#${id}`);
    return names.length ? `與 ${names.join('、')} 共用額度` : null;
  });
  /** 回饋規則 block (spec §6.1): rows in the order the API returns; edits save at once, so not part of isDirty(). */
  readonly rules = computed<RewardRule[]>(() => this.detail()?.reward_rules ?? []);
  /** `GET /reward-usage`: 本期 usage per in-date rule or shared-cap group; empty until loaded (or when it fails). */
  readonly usage = signal<RewardUsage[]>([]);
  /**
   * The usage line a rule row shows. A shared group appears once in `usage`, but its `rule_ids` may list members
   * the rules list does not show, and members in any state, so it goes on the first listed rule that is an active
   * member (the rows show a bar on an active rule only); with no active member it goes nowhere.
   */
  readonly usageByRule = computed(() => {
    const byRule = new Map<number, RewardUsage>();
    const today = this.today();
    const ids = this.rules().filter(rule => ruleState(rule, today) === 'active').map(rule => rule.id);
    for (const item of this.usage()) {
      const first = ids.find(id => item.rule_ids.includes(id));
      if (first !== undefined) {
        byRule.set(first, item);
      }
    }
    return byRule;
  });
  readonly projects = signal<Project[]>([]);
  /** The open rule sheet: `rule` null = create; `startDelete` opens it with the delete confirmation armed (⋯ 刪除). */
  readonly ruleSheet = signal<{ rule: RewardRule | null; startDelete?: boolean } | null>(null);
  /** The open editor sheet; its unsaved input counts as the page's (spec §6.1 dirty-form rules). */
  private readonly ruleSheetRef = viewChild(RewardRuleSheetComponent);
  /**
   * A route-leave prompt handed to the open rule sheet: the sheet (position: fixed, above the page) shows its own
   * 放棄未儲存的內容？ strip and this page's strip stays hidden; the sheet's 放棄 / 留下 resolve the pending close.
   */
  readonly sheetHoldsPrompt = signal(false);
  readonly ruleMessage = signal<string | null>(null);
  /** A 啟用 or order write is in flight: those controls wait so the next write starts from the saved order. */
  readonly ruleBusy = signal(false);
  /** `?rule=<id>` (from 回饋規則總覽): opens that rule once its account's detail is shown, then leaves the URL. */
  /** `?rule=<id>` to open that rule once loaded, or `'new'` for an empty sheet (the overview's ＋ links). */
  private pendingRuleId: number | 'new' | null = null;
  /** `#s-<section>` on the URL (the notification centre's 調整提醒 link): shown once this navigation's form is in. */
  private pendingSection: SectionId | null = null;
  /** The open rule sheet came from `?rule=` (the overview's links): closing it returns to `back`. A row tap clears it. */
  private ruleFromLink = false;

  protected readonly SECTIONS = SECTIONS;
  /** The chip marked current: the last one tapped, or the topmost section the scroll-spy sees. */
  readonly activeSection = signal<SectionId>('basic');
  /** The section a failed save jumped to (chip marked invalid); cleared by a successful save or an edit there. */
  readonly invalidSections = signal<Set<SectionId>>(new Set());
  /** The phone row whose control is open in the page's bottom sheet. */
  readonly sheetRow = signal<SheetRow | null>(null);
  private readonly rowSheet = viewChild<ElementRef<HTMLElement>>('rowSheet');
  /** 有 N 項未儲存: changed form fields, plus one for 額度共用 and one for an open rule sheet with input; 0 when clean. */
  readonly dirtyCount = computed(() => {
    if (!this.isDirty()) {
      return 0;
    }
    const form = this.form();
    const baseline = this.baseline();
    const changed = (Object.keys(form) as (keyof AccountForm)[]).filter(key => form[key] !== baseline[key]).length;
    const sharing = sameMembers(this.sharing(), this.sharingBaseline()) ? 0 : 1;
    const sheet = this.ruleSheet() !== null && (this.ruleSheetRef()?.isDirty() ?? false) ? 1 : 0;
    return changed + sharing + sheet;
  });

  constructor() {
    afterNextRender(() => this.watchSections(), { injector: this.injector });
  }

  ngOnInit(): void {
    this.dirty.register(this);
    this.destroyRef.onDestroy(() => this.dirty.unregister(this));
    this.destroyRef.onDestroy(() => this.stopLanding?.());
    const navigations = this.route.paramMap.pipe(
      map(params => {
        const idParam = params.get('id');
        return idParam === null ? null : Number(idParam);
      }),
      tap(id => {
        this.today.set(todayIso());
        this.accountId.set(id);
        this.stopLanding?.();
        const fragment = this.route.snapshot?.fragment ?? null;
        this.pendingSection = SECTIONS.find(section => `s-${section.id}` === fragment)?.id ?? null;
        // A save of the previous account may still be in flight; its answer is dropped (see save()).
        this.saving.set(false);
        this.loadedId.set(null);
        this.logoHash.set(null);
        this.uploadingLogo.set(false);
        this.pinned.set(false);
        this.pinBusy.set(false);
        this.detail.set(null);
        this.form.set(EMPTY_FORM);
        this.sharing.set([]);
        this.baseline.set(EMPTY_FORM);
        this.sharingBaseline.set([]);
        this.errors.set({});
        this.invalidSections.set(new Set());
        this.sheetRow.set(null);
        this.message.set(null);
        this.confirmDelete.set(false);
        this.ruleSheet.set(null);
        this.sheetHoldsPrompt.set(false);
        this.ruleMessage.set(null);
        this.ruleBusy.set(false);
      }),
      map(id => this.fetch(id)),
    );
    const resets = this.resets.pipe(map(id => this.resetAndReload(id)));
    merge(navigations, resets)
      .pipe(
        // One sequence: a navigation drops the previous account's load or reset chain; the loadId check in
        // apply() covers any response that still arrives.
        switchMap(load => load),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe(loaded => this.apply(loaded));
    // Archived accounts too: an archived shared-limit member must be shown so it can be removed.
    this.service.getAccounts(true).subscribe(accounts => this.accounts.set(accounts));
    this.service.getAccountGroups().subscribe(groups => this.groups.set(groups));
    this.service.getProjects().subscribe(projects => this.projects.set(projects));
    this.route.queryParamMap.pipe(takeUntilDestroyed(this.destroyRef)).subscribe(query => {
      this.backParam.set(query.get('back'));
      const ruleParam = query.get('rule');
      if (ruleParam !== null) {
        this.pendingRuleId = ruleParam === 'new' ? 'new' : Number(ruleParam);
        this.openPendingRule();
      } else {
        // A navigation that dropped `?rule` before the detail arrived must not open a sheet on the next account.
        this.pendingRuleId = null;
      }
    });
  }

  /** Acts on `?rule=` once the shown account's detail is in: opens the rule if it is this account's (or an empty sheet
   * for `new`), then clears it. */
  private openPendingRule(): void {
    const detail = this.detail();
    if (this.pendingRuleId === null || detail === null || this.loadedId() !== this.accountId()) {
      return;
    }
    const pending = this.pendingRuleId;
    this.pendingRuleId = null;
    if (pending === 'new') {
      this.openRule(null);
      this.ruleFromLink = true; // after openRule(), which clears it
    } else {
      const rule = detail.reward_rules.find(r => r.id === pending);
      if (rule) {
        this.openRule(rule);
        this.ruleFromLink = true;
      }
    }
    // `merge`: `back` stays in the URL.
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { rule: null },
      queryParamsHandling: 'merge',
      replaceUrl: true,
    });
  }

  /** Starts a load with a new loadId; a new account (`id === null`) completes at once with no detail. */
  private fetch(id: number | null): Observable<LoadedAccount> {
    const loadId = ++this.loadId;
    if (id === null) {
      this.loading.set(false);
      return of({ loadId, id, detail: null });
    }
    this.loading.set(true);
    return this.service.getAccount(id).pipe(
      map(detail => ({ loadId, id, detail })),
      catchError(err => {
        if (loadId === this.loadId) {
          this.loading.set(false);
          this.message.set(writeErrorMessage(err));
        }
        return EMPTY;
      }),
    );
  }

  /**
   * `resetSettingsFlag` then the refetch, tagged with the loadId of the account being shown; nothing is refetched or
   * applied once another navigation has started.
   */
  private resetAndReload(id: number): Observable<LoadedAccount> {
    const loadId = this.loadId;
    this.loading.set(true);
    return this.service.resetSettingsFlag(id).pipe(
      switchMap(() => (loadId === this.loadId ? this.service.getAccount(id) : EMPTY)),
      map(detail => ({ loadId, id, detail })),
      catchError(err => {
        if (loadId === this.loadId) {
          this.loading.set(false);
          this.message.set(writeErrorMessage(err));
        }
        return EMPTY;
      }),
    );
  }

  /** Applies only the latest load; captures the id that save/remove/resetFlag will target. */
  private apply(loaded: LoadedAccount): void {
    if (loaded.loadId !== this.loadId) {
      return;
    }
    this.loading.set(false);
    this.loadedId.set(loaded.id);
    this.detail.set(loaded.detail);
    this.logoHash.set(loaded.detail?.logo_hash ?? null);
    this.pinned.set(loaded.detail?.is_pinned === true);
    this.form.set(loaded.detail ? formFrom(loaded.detail) : EMPTY_FORM);
    this.sharing.set((loaded.detail?.credit_sharing_members ?? []).filter(id => id !== loaded.id));
    this.baseline.set(this.form());
    this.sharingBaseline.set(this.sharing());
    if (loaded.id !== null) {
      this.loadUsage(loaded.loadId, loaded.id, loaded.detail);
    }
    this.openPendingRule();
    const section = this.pendingSection;
    if (section !== null) {
      this.pendingSection = null;
      // The pane is reused: another account may be opened before this render. Its page must not get this landing.
      const loadId = loaded.loadId;
      afterNextRender(() => loadId === this.loadId && this.landOn(section), { injector: this.injector });
    }
  }

  /** 本期 usage for the shown account; a failure only hides the lines. Dropped once another navigation has started. */
  private loadUsage(loadId: number, id: number, detail: AccountDetail | null): void {
    if (!detail || detail.reward_rules.length === 0) {
      this.usage.set([]);
      return;
    }
    this.service
      .getRewardUsage(id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: usage => {
          if (loadId === this.loadId) {
            this.usage.set(usage);
          }
        },
        error: () => {
          if (loadId === this.loadId) {
            this.usage.set([]);
          }
        },
      });
  }

  /** The form, 額度共用, or an open rule sheet with unsaved input; the rule rows themselves save at once. */
  isDirty(): boolean {
    return (
      !sameForm(this.form(), this.baseline()) ||
      !sameMembers(this.sharing(), this.sharingBaseline()) ||
      (this.ruleSheet() !== null && (this.ruleSheetRef()?.isDirty() ?? false))
    );
  }

  showDiscardPrompt(): void {
    const sheet = this.ruleSheet() !== null ? this.ruleSheetRef() : undefined;
    if (sheet?.isDirty()) {
      if (sheet.busy()) {
        // The sheet ignores closing while a write is in flight; drop this leave attempt rather than hold it unseen.
        this.dirty.clearPending();
        return;
      }
      this.sheetHoldsPrompt.set(true);
      sheet.cancel();
      return;
    }
    if (!this.discardOpener) {
      this.discardOpener = this.host.nativeElement.ownerDocument.activeElement as HTMLElement | null;
    }
    afterNextRender(() => this.host.nativeElement.querySelector<HTMLElement>('.discard-stay')?.focus(), {
      injector: this.injector,
    });
  }

  restoreDiscardFocus(): void {
    const opener = this.discardOpener;
    this.discardOpener = null;
    restoreOverlayFocus(opener, this.host.nativeElement);
  }

  /** Esc on an open 放棄 strip is 留下; marked handled so the layout does not ask again. */
  onKeydown(event: KeyboardEvent): void {
    if (event.key !== 'Escape' || isHandledKey(event) || !this.dirty.promptOpen()) {
      return;
    }
    event.preventDefault();
    this.dirty.cancelDiscard();
  }

  /**
   * A chip tap whose smooth scroll may still be running: the chip stays current (the scroll-spy would otherwise mark
   * the section it passes, or a short last section that never reaches the band) until the owner scrolls again.
   */
  private jumpTarget: SectionId | null = null;

  /** A chip: scrolls its section into view and marks it current until the owner's own next scroll. */
  jumpTo(id: SectionId): void {
    this.jumpTarget = id;
    this.activeSection.set(id);
    this.host.nativeElement.querySelector<HTMLElement>(`#s-${id}`)?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
  }

  /** Ends the link landing in progress (`landOn`), if any. */
  private stopLanding: (() => void) | null = null;

  /**
   * A link's `#s-…`: jumps to the section once the page has kept its size for LANDING_SETTLE_MS, and again when it
   * changes size later in the window. The account list behind 額度共用 may arrive after the detail; until it is
   * rendered the page can be too short for the section to reach the top, and the scroll would stop at the page's end.
   * Input from the owner that reaches the window (wheel, touch, press, key, click) ends it, so it does not move a page
   * they are using. A drag of a native scrollbar that sends no event is not seen; the window is short for that reason.
   */
  private landOn(id: SectionId): void {
    this.stopLanding?.();
    const page = this.host.nativeElement.querySelector('.account-settings');
    if (!page || typeof ResizeObserver === 'undefined') {
      this.jumpTo(id);
      return;
    }
    let pending = true; // a scroll is owed: the first one, or one for a size change not yet settled
    const jump = () => {
      pending = false;
      this.jumpTo(id);
    };
    let settle = setTimeout(jump, LANDING_SETTLE_MS);
    const observer = new ResizeObserver(() => {
      pending = true;
      clearTimeout(settle);
      settle = setTimeout(jump, LANDING_SETTLE_MS);
    });
    observer.observe(page);
    const stop = () => {
      this.stopLanding = null;
      clearTimeout(settle);
      clearTimeout(deadline);
      observer.disconnect();
      for (const type of input) {
        window.removeEventListener(type, stop, { capture: true });
      }
    };
    // The window ends: a page that never held still gets the scroll it is owed, so a link always lands once.
    const deadline = setTimeout(() => {
      if (pending) {
        jump();
      }
      stop();
    }, LANDING_WINDOW_MS);
    // On window: the focus may be outside the pane, and a press on the pane's scrollbar never reaches the page.
    const input = ['wheel', 'touchstart', 'pointerdown', 'mousedown', 'keydown', 'click'] as const;
    for (const type of input) {
      window.addEventListener(type, stop, { capture: true, passive: true });
    }
    this.stopLanding = stop;
  }

  /**
   * A save stopped by errors: marks the first section (in page order) holding one of `fields`, scrolls to it and,
   * once rendered, focuses its first invalid control (a component host marked invalid hands focus to its own input
   * or value button). Keys no section owns (`_`) jump nowhere.
   */
  private jumpToFirstError(fields: Record<string, string>): void {
    const marked = new Set(Object.keys(fields).map(key => this.sectionOf(key)));
    const first = SECTIONS.find(section => marked.has(section.id));
    if (!first) {
      return;
    }
    this.invalidSections.set(new Set([first.id]));
    this.jumpTo(first.id);
    afterNextRender(() => {
      const target = this.host.nativeElement.querySelector<HTMLElement>(`#s-${first.id} [aria-invalid="true"]`);
      const own = target?.matches('input, button, select, textarea') ? target : null;
      const inner = (selector: string) => target?.querySelector<HTMLElement>(selector) ?? null;
      (own ?? inner('input') ?? inner('.val') ?? inner('button'))?.focus();
    }, { injector: this.injector });
  }

  /** The section holding a field's row: the 提醒值 row sits in 信用卡 on a credit account and in 基本 otherwise. */
  private sectionOf(key: string): SectionId | undefined {
    return key === 'balance_alert_below' ? (this.form().is_credit ? 'card' : 'basic') : FIELD_SECTION[key];
  }

  /** An edit to a field whose section a failed save marked clears that chip. */
  private clearInvalid(key: string): void {
    const section = this.sectionOf(key);
    if (section && this.invalidSections().has(section)) {
      this.invalidSections.update(marked => new Set([...marked].filter(id => id !== section)));
    }
  }

  /** Phone: a stepper / amount row or the 圖示 row opens its control in the page's bottom sheet; focus moves into it. */
  openSheet(row: SheetRow): void {
    this.sheetRow.set(row);
    afterNextRender(() => {
      const sheet = this.rowSheet()?.nativeElement;
      // The look sheet's checked 圖示來源 radio; the other sheets' input or stepper value (never a hidden input).
      (sheet?.querySelector<HTMLElement>('[role="radio"][aria-checked="true"], input:not([tabindex="-1"]), .val') ?? sheet)?.focus();
    }, { injector: this.injector });
  }

  /** 完成, Esc or a backdrop tap: focus returns to the row that opened the sheet. */
  closeSheet(): void {
    const row = this.sheetRow();
    if (row === null) {
      return;
    }
    this.sheetRow.set(null);
    restoreOverlayFocus(this.host.nativeElement.querySelector<HTMLElement>(`button.row-${row}`), this.host.nativeElement);
  }

  /** The sheet's keyboard contract: Esc closes it (marked handled), Tab stays inside. */
  onSheetKeydown(event: KeyboardEvent): void {
    if (isHandledKey(event)) {
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      this.closeSheet();
      return;
    }
    const sheet = this.rowSheet()?.nativeElement;
    if (sheet) {
      trapFocus(sheet, event);
    }
  }

  /** A phone row's (and its sheet's) title. */
  rowLabel(row: SheetRow): string {
    switch (row) {
      case 'opening_balance':
        return '初始金額';
      case 'closing_day':
        return '結帳日';
      case 'due_value':
        return this.form().due_rule === 'fixed_day' ? '繳款日' : '結帳後天數';
      case 'credit_limit':
        return '信用額度';
      case 'balance_alert_below':
        return this.form().is_credit ? '可用額度低於…時提醒' : '餘額低於…時提醒';
      case 'fx_fee_pct':
        return '手續費 %';
      case 'look':
        return '圖示';
    }
  }

  /** A phone row's value as typed (decimal strings stay strings; digits are only grouped). */
  rowValue(row: SheetRow): string {
    const form = this.form();
    switch (row) {
      case 'opening_balance':
        return groupAmount(form.opening_balance.trim() || '0');
      case 'closing_day':
        return form.closing_day.trim() ? `${form.closing_day.trim()} 號` : '月底';
      case 'due_value':
        return form.due_value.trim() ? `${form.due_value.trim()} ${form.due_rule === 'fixed_day' ? '號' : '天'}` : '未設定';
      case 'credit_limit':
        return form.credit_limit.trim() ? `$${groupAmount(form.credit_limit.trim())}` : '未設定';
      case 'balance_alert_below':
        return form.balance_alert_below.trim() ? `$${groupAmount(form.balance_alert_below.trim())}` : '未設定';
      case 'fx_fee_pct':
        return form.fx_fee_pct.trim() ? `${form.fx_fee_pct.trim()}%` : '未設定';
      case 'look':
        return lookSummary(this.logoHash(), form.logo, form.icon);
    }
  }

  /** The phone bar's 放棄: back to the values as loaded (or last saved). */
  discardChanges(): void {
    this.form.set(this.baseline());
    this.sharing.set(this.sharingBaseline());
    this.errors.set({});
    this.invalidSections.set(new Set());
  }

  /**
   * Scroll-spy: one observer over the six sections, rooted at the page's scroller (the pane, or the viewport). The
   * band is the scroller's top 40 % below the sticky chips, so a sliver hidden under the chips does not count. A
   * callback reports only the sections that changed, so the visible set is kept across callbacks and the current
   * chip is the first visible section in page order (the sections stack, so that is the topmost). While a chip jump
   * is in flight the spy only tracks, until the target itself is on top of the band (the jump has arrived), the
   * owner's own scroll input (wheel, touch, keys) or the scroller's `scrollend` (a scrollbar drag fires no input
   * event) hands control back; an input release re-marks the top section at once, a scrollend keeps the target's
   * chip while the target is still in the band or the scroller has reached its end with the target on screen (the
   * jump landed as far as it could). Plain `scroll` would not do: the programmatic smooth scroll fires it too.
   */
  private watchSections(): void {
    if (typeof IntersectionObserver === 'undefined') {
      return;
    }
    const page = this.host.nativeElement;
    const chips = page.querySelector<HTMLElement>('nav.sec-chips')?.offsetHeight ?? 0;
    const visible = new Set<SectionId>();
    const markTop = () => {
      const top = SECTIONS.find(section => visible.has(section.id));
      if (top) {
        this.activeSection.set(top.id);
      }
    };
    const scroller = scrollerOf(page);
    const observer = new IntersectionObserver(
      entries => {
        for (const entry of entries) {
          const id = entry.target.id.slice(2) as SectionId;
          if (entry.isIntersecting) {
            visible.add(id);
          } else {
            visible.delete(id);
          }
        }
        if (this.jumpTarget !== null && SECTIONS.find(section => visible.has(section.id))?.id === this.jumpTarget) {
          this.jumpTarget = null;
        }
        if (this.jumpTarget !== null) {
          return;
        }
        markTop();
      },
      { root: scroller, rootMargin: `${-chips}px 0px -60% 0px` },
    );
    for (const section of SECTIONS) {
      const element = page.querySelector(`#s-${section.id}`);
      if (element) {
        observer.observe(element);
      }
    }
    const release = () => {
      if (this.jumpTarget === null) {
        return;
      }
      this.jumpTarget = null;
      markTop();
    };
    const input = ['wheel', 'touchstart', 'keydown'] as const;
    for (const type of input) {
      page.addEventListener(type, release, { passive: true });
    }
    // The jump's own smooth scroll ends with a scrollend too. A section near the end of the page (其他, or 國外交易
    // when the two together are shorter than the pane's lower 60 %) never reaches the band: the scroller stops at
    // its end with the target on screen below the band. Such a jump has landed, so its chip stays and only the
    // lock is handed back; a scrollbar drag that left the target behind re-marks the top section like any release.
    const landed = (id: SectionId): boolean => {
      const rect = page.querySelector<HTMLElement>(`#s-${id}`)?.getBoundingClientRect();
      if (!rect || rect.height <= 0) {
        return false;
      }
      const root = scroller?.getBoundingClientRect();
      const onScreen = rect.bottom > (root?.top ?? 0) && rect.top < (root?.bottom ?? window.innerHeight);
      const atEnd = scroller
        ? scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1
        : window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 1;
      return onScreen && atEnd;
    };
    const settle = () => {
      const target = this.jumpTarget;
      if (target === null) {
        return;
      }
      this.jumpTarget = null;
      if (visible.has(target) || landed(target)) {
        this.activeSection.set(target);
      } else {
        markTop();
      }
    };
    // The viewport's scrollend fires at the document and bubbles to window; a pane's fires at the pane only.
    const scrollEnds: EventTarget = scroller ?? window;
    scrollEnds.addEventListener('scrollend', settle, { passive: true });
    this.destroyRef.onDestroy(() => {
      observer.disconnect();
      for (const type of input) {
        page.removeEventListener(type, release);
      }
      scrollEnds.removeEventListener('scrollend', settle);
    });
  }

  /**
   * Switching 信用帳戶 also resets the 提醒值: the number would be compared with another figure (the server clears
   * it on such a save too). Back on the loaded kind, the loaded value returns.
   */
  set<K extends keyof AccountForm>(key: K, value: AccountForm[K]): void {
    this.form.update(form => {
      const next = { ...form, [key]: value };
      if (key === 'is_credit' && next.is_credit !== form.is_credit) {
        const loaded = this.baseline();
        next.balance_alert_below = next.is_credit === loaded.is_credit ? loaded.balance_alert_below : '';
      }
      return next;
    });
    this.dropBlockedAlertEdit();
    this.clearInvalid(key);
  }

  /**
   * A 提醒值 edit does not outlive its row being disabled (the limit emptied, a 主帳戶 picked, the last 額度共用 box
   * unticked): the form goes back to the stored value, which a save then leaves alone. After a 信用帳戶 switch there
   * is no stored value for the new kind, so it goes back to empty.
   */
  private dropBlockedAlertEdit(): void {
    if (this.alertBlock() === null) {
      return;
    }
    const loaded = this.baseline();
    const stored = this.form().is_credit === loaded.is_credit ? loaded.balance_alert_below : '';
    if (this.form().balance_alert_below !== stored) {
      this.form.update(form => ({ ...form, balance_alert_below: stored }));
    }
  }

  /** Immediate image write; patches only logoHash so the dirty form and its baseline are untouched (spec 6.3). */
  uploadLogoFile(file: File): void {
    const id = this.loadedId();
    if (id === null) {
      return;
    }
    if (logoFileTooLarge(file)) {
      this.toasts.error('圖片太大（上限 5 MB）');
      return;
    }
    this.sendLogo(id, file);
  }

  removeLogo(): void {
    const id = this.loadedId();
    if (id === null) {
      return;
    }
    this.sendLogoRemoval(id);
  }

  /** The upload for account `id`; 重試 re-sends the same file to the same account, whichever account is open then. */
  private sendLogo(id: number, file: File): void {
    this.runLogoWrite(
      id,
      this.service.uploadAccountLogo(id, file),
      detail => this.logoHash.set(detail.logo_hash ?? null),
      () => this.sendLogo(id, file),
    );
  }

  private sendLogoRemoval(id: number): void {
    this.runLogoWrite(id, this.service.deleteAccountLogo(id), () => this.logoHash.set(null), () => this.sendLogoRemoval(id));
  }

  /** Accounts with a logo write in flight: upload, remove and retry share one slot per account. */
  private readonly logoInFlight = new Set<number>();
  /** The 失敗 toast of an account's last failed logo write (re-raised ids included). */
  private readonly logoFailToast = new Map<number, number>();

  /**
   * One logo write at a time per account. Starting one dismisses that account's older 失敗 toast, so a stale 重試
   * (it would overwrite the newer logo) is gone. Only the account still open feels the busy flag and the new hash,
   * and only the write that set the flag clears it; a failure is reported whichever account is open.
   */
  private runLogoWrite<T>(id: number, request: Observable<T>, apply: (result: T) => void, again: () => void): void {
    if (this.logoInFlight.has(id)) {
      return;
    }
    const older = this.logoFailToast.get(id);
    if (older !== undefined) {
      this.toasts.dismiss(older);
      this.logoFailToast.delete(id);
    }
    this.logoInFlight.add(id);
    if (id === this.loadedId()) {
      this.uploadingLogo.set(true);
    }
    const settle = (): void => {
      this.logoInFlight.delete(id);
      if (id === this.loadedId()) {
        this.uploadingLogo.set(false);
      }
    };
    request.pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: result => {
        if (id === this.loadedId()) {
          apply(result);
        }
      },
      error: err => {
        settle();
        const text = logoUploadErrorMessage(err);
        const remember = (toastId: number): void => void this.logoFailToast.set(id, toastId);
        remember(this.toasts.error(text, { retry: guardedRetry(err, this.toasts, text, () => this.logoInFlight.has(id), again, remember) }));
      },
      complete: settle,
    });
  }

  /**
   * 釘選 saves at once. The switch moves first and goes back if the write fails; one write at a time.
   *
   * The write belongs to the service and outlives this page: with unsaved edits the user can flip the switch and press
   * 儲存, and the save may answer first and close the page while the pin is still on its way. So the request is not
   * tied to `destroyRef`, the account lists refresh in the service, and the failure toast has its own subscription
   * that holds the root toast service only. What is tied to the page is the switch state, nothing else. A navigation
   * to another account drops the answer for the switch (the toast still shows, naming nothing account-specific).
   */
  togglePin(pinned: boolean): void {
    const id = this.loadedId();
    if (id === null || this.pinBusy()) {
      return;
    }
    const loadId = this.loadId;
    const before = this.pinned();
    this.pinBusy.set(true);
    this.pinned.set(pinned);
    const write = this.service.setAccountPinned(id, pinned); // sent here
    const toasts = this.toasts;
    write.subscribe({ error: () => toasts.error(PIN_FAILED_TEXT) });
    write.pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: detail => {
        if (loadId === this.loadId) {
          this.pinned.set(detail.is_pinned === true);
          this.pinBusy.set(false);
        }
      },
      error: () => {
        if (loadId === this.loadId) {
          this.pinned.set(before);
          this.pinBusy.set(false);
        }
      },
    });
  }

  toggle(key: 'is_credit' | 'include_in_total' | 'cash_equivalent' | 'is_archived' | 'fx_fee_on' | 'fx_fee_refundable'): void {
    this.set(key, !this.form()[key]);
  }

  /** A stepper value into its text field: `null` (月底) is the empty string. */
  setDay(key: 'closing_day' | 'due_value', value: number | null): void {
    this.set(key, value === null ? '' : String(value));
  }

  /** 繳款期限 three-way: `none` is the empty rule. */
  setDueRule(value: string): void {
    this.set('due_rule', value === 'none' ? '' : (value as DueRule));
  }

  setIdField(key: 'group_id' | 'combined_account_id' | 'auto_pay_account_id', value: string): void {
    this.set(key, value ? Number(value) : null);
  }

  toggleSharing(id: number, checked: boolean): void {
    this.sharing.update(list => (checked ? [...list.filter(x => x !== id), id] : list.filter(x => x !== id)));
    this.dropBlockedAlertEdit();
    this.clearInvalid('credit_sharing_members');
  }

  error(field: string): string | null {
    return this.errors()[field] ?? this.localErrors()[field] ?? null;
  }

  /** Opens the rule sheet (row tap, ⋯ 編輯, 新增規則); `startDelete` from ⋯ 刪除 (ignored on a create). */
  openRule(rule: RewardRule | null, startDelete = false): void {
    this.ruleFromLink = false;
    this.ruleMessage.set(null);
    this.ruleSheet.set({ rule, startDelete });
  }

  /**
   * Closes the rule sheet. A sheet opened by the overview's link returns there (`back`) once nothing is left unsaved,
   * unless `stayed`: a save that answered a delegated leave prompt with 留下.
   */
  closeRuleSheet(stayed = false): void {
    const fromLink = this.ruleFromLink;
    const heldPrompt = this.sheetHoldsPrompt();
    this.ruleFromLink = false;
    this.ruleSheet.set(null);
    if (heldPrompt) {
      // 放棄 on the sheet's strip answered a delegated route-leave prompt.
      this.sheetHoldsPrompt.set(false);
      if (this.isDirty()) {
        this.showDiscardPrompt(); // the page's own form is still dirty: ask here, now that the sheet is gone
      } else {
        this.dirty.confirmDiscard();
      }
      return; // the pending leave owns the destination
    }
    // isDirty() runs after the sheet is gone: only the page's own input keeps the owner here.
    if (fromLink && !stayed && !this.isDirty()) {
      this.returnToBack();
    }
  }

  /** ✕: plain primary clicks ask before dropping unsaved edits; modified clicks (new tab / window) stay the browser's. */
  close(event: MouseEvent): void {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    this.dirty.requestClose(() => this.navigateClose());
  }

  /** Navigates to `closeTarget()`, replacing history when `back` is set (as `returnToBack` does). */
  private navigateClose(): void {
    if (this.returnToBack()) {
      return;
    }
    const target = this.closeTarget();
    const extras = this.back() !== null ? { replaceUrl: true } : undefined;
    if (Array.isArray(target)) {
      void (extras ? this.router.navigate(target, extras) : this.router.navigate(target));
    } else if (typeof target === 'string') {
      void (extras ? this.router.navigate([target], extras) : this.router.navigate([target]));
    } else {
      void (extras ? this.router.navigateByUrl(target, extras) : this.router.navigateByUrl(target));
    }
  }

  /** Goes to the overview at this account's card when the page came from it; says whether it did. */
  private returnToBack(): boolean {
    const target = this.closeTarget();
    if (this.back() === null || !(target instanceof UrlTree)) {
      return false;
    }
    // navigateByUrl: `router.navigate` would not serialise the tree's query and fragment. replaceUrl: the overview
    // takes this page's history entry, so the overview's ‹ cannot land back here (no settings ⇄ overview ping-pong).
    void this.router.navigateByUrl(target, { replaceUrl: true });
    return true;
  }

  /** 留下 on the sheet's strip: keep the draft and forget the delegated close (the sheet keeps its focus). */
  onRuleSheetStayed(): void {
    if (this.sheetHoldsPrompt()) {
      this.sheetHoldsPrompt.set(false);
      this.dirty.clearPending();
    }
  }

  onRuleSaved(): void {
    // Saving answers a delegated leave prompt with 留下: the owner chose to keep working. Snapshot it first —
    // closeRuleSheet() would otherwise still see the held prompt and run the pending leave.
    const stayed = this.sheetHoldsPrompt();
    this.onRuleSheetStayed();
    this.closeRuleSheet(stayed);
    this.reloadRules();
  }

  onRuleDeleted(): void {
    const stayed = this.sheetHoldsPrompt();
    this.onRuleSheetStayed();
    this.closeRuleSheet(stayed);
    // The sheet handed focus back to the deleted row's ⋯ (or row), which the re-read is about to remove, dropping
    // focus to <body>. 新增規則 is there whenever an account is loaded and is not re-created by the re-read, so it
    // takes focus now: no wait on the response, and a failed re-read (the row stays) still leaves focus in the block.
    this.host.nativeElement.querySelector<HTMLButtonElement>('.rule-add')?.focus();
    this.reloadRules();
  }

  /** 啟用 saves at once: the full rule as loaded with `is_enabled` flipped, then the account is re-read. */
  toggleRule(rule: RewardRule, enabled: boolean): void {
    const id = this.loadedId();
    if (id === null || this.ruleBusy()) {
      return;
    }
    this.ruleMessage.set(null);
    this.ruleBusy.set(true);
    const loadId = this.loadId;
    this.service
      .updateRewardRule(id, rule.id, { ...ruleToInput(rule), is_enabled: enabled })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => this.reloadRules(loadId),
        error: err => this.ruleWriteFailed(loadId, err),
      });
  }

  /**
   * A drag drop or ⋯ 上移 / 下移: `ids` is the full new order. Shown at once (the rows component keeps focus on the
   * moved rule's ⋯ assuming this happens synchronously) and sent as one order call; the response is the new list.
   * Ignored while a rule write is in flight, so the order always starts from the saved one, and when `ids` is not a
   * reordering of the current rules or does not change it.
   */
  reorderRules(ids: number[]): void {
    const id = this.loadedId();
    const detail = this.detail();
    if (id === null || detail === null || this.ruleBusy()) {
      return;
    }
    const saved = detail.reward_rules;
    const byId = new Map(saved.map(rule => [rule.id, rule]));
    if (ids.length !== saved.length || new Set(ids).size !== ids.length || ids.some(x => !byId.has(x))) {
      return;
    }
    if (ids.every((x, i) => x === saved[i].id)) {
      return;
    }
    this.ruleMessage.set(null);
    this.ruleBusy.set(true);
    this.detail.set({ ...detail, reward_rules: ids.map(x => byId.get(x)!) });
    const loadId = this.loadId;
    this.service
      .reorderRewardRules(id, ids)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: rules => {
          if (loadId !== this.loadId) {
            return;
          }
          this.ruleBusy.set(false);
          this.detail.update(current => (current ? { ...current, reward_rules: rules } : current));
        },
        error: err => {
          if (loadId !== this.loadId) {
            return;
          }
          // Put the saved order back first: the re-read's own error path leaves `detail` as it is.
          this.detail.update(current => (current ? { ...current, reward_rules: saved } : current));
          this.ruleWriteFailed(loadId, err);
        },
      });
  }

  private ruleWriteFailed(loadId: number, err: unknown): void {
    if (loadId !== this.loadId) {
      return;
    }
    this.ruleMessage.set(this.ruleErrorMessage(err));
    this.reloadRules(loadId);
  }

  /** A 409 `basic_rule_overlap` names the clashing rule like the sheet does; anything else is the generic message. */
  private ruleErrorMessage(err: unknown): string {
    const overlap = basicOverlapRuleId(err);
    if (overlap === null) {
      return writeErrorMessage(err);
    }
    const name = this.rules().find(rule => rule.id === overlap)?.name ?? `#${overlap}`;
    return `與「${name}」的基本回饋期間重疊`;
  }

  /**
   * Re-reads the shown account so the block (and the entry form's chips, which read the same `AccountDetail`) match
   * the server. Only the detail is replaced: the form and its baseline keep any unsaved input. Dropped once another
   * navigation has started.
   */
  private reloadRules(loadId = this.loadId): void {
    const id = this.loadedId();
    if (id === null || loadId !== this.loadId) {
      return;
    }
    this.ruleBusy.set(true);
    this.service
      .getAccount(id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: detail => {
          if (loadId !== this.loadId) {
            return;
          }
          this.ruleBusy.set(false);
          this.detail.set(detail);
          this.loadUsage(loadId, id, detail);
        },
        error: err => {
          if (loadId !== this.loadId) {
            return;
          }
          this.ruleBusy.set(false);
          this.ruleMessage.set(this.ruleErrorMessage(err));
        },
      });
  }

  save(): void {
    if (this.loading() || this.saving() || this.loadFailed()) {
      return;
    }
    const routeId = this.accountId();
    const editingId = this.loadedId();
    if (routeId !== null && editingId !== routeId) {
      return; // the shown form does not belong to the account in the URL (load failed or pending)
    }
    this.errors.set({});
    this.message.set(null);
    const form = this.form();
    if (!form.name.trim()) {
      this.errors.set({ name: '請輸入名稱' });
      this.jumpToFirstError(this.errors());
      return;
    }
    if (Object.keys(this.localErrors()).length > 0) {
      this.jumpToFirstError(this.localErrors()); // shown inline beside their fields
      return;
    }
    const input = formToInput(form, this.sharing(), this.detail(), this.alertBlock() !== null);
    const request: Observable<AccountDetail> =
      editingId === null ? this.service.createAccount(input) : this.service.updateAccount(editingId, input);
    this.saving.set(true);
    // Applied only while the page still shows the account (or new-account form) that was saved.
    const still = () => this.accountId() === routeId && this.loadedId() === editingId;
    request
      .pipe(
        map(saved => editingId ?? saved.id),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe({
        next: id => {
          if (!still()) {
            return;
          }
          this.saving.set(false);
          // Saved: nothing is left to discard while the passbook opens.
          this.baseline.set(form);
          this.sharingBaseline.set(this.sharing());
          this.invalidSections.set(new Set());
          this.dirty.clearPending();
          this.discardOpener = null;
          if (!this.returnToBack()) {
            this.router.navigate(['/accounting/accounts', id]);
          }
        },
        error: err => {
          if (!still()) {
            return;
          }
          this.saving.set(false);
          const fields = fieldErrors(err);
          this.errors.set(fields);
          if (Object.keys(fields).length === 0) {
            this.message.set(writeErrorMessage(err));
          }
          this.jumpToFirstError(fields);
        },
      });
  }

  remove(): void {
    const id = this.loadedId();
    if (id === null || this.loading() || this.loadFailed()) {
      return;
    }
    if (!this.confirmDelete()) {
      this.confirmDelete.set(true);
      return;
    }
    this.confirmDelete.set(false);
    this.service.deleteAccount(id).pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: () => {
        if (this.loadedId() === id) {
          this.router.navigate(['/accounting/accounts']);
        }
      },
      error: err =>
        this.loadedId() === id &&
        this.message.set(
          (err as { status?: number })?.status === 409
            ? '此帳戶已有記錄，無法刪除；請改用「封存帳戶」。'
            : writeErrorMessage(err),
        ),
    });
  }

  resetFlag(): void {
    const id = this.loadedId();
    if (id === null || this.loading()) {
      return;
    }
    // Runs inside the navigation sequence (ngOnInit), never as a separate subscription.
    this.resets.next(id);
  }
}
