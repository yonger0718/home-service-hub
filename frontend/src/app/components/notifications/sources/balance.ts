import { LedgerAccount } from '../../../models/accounting.model';
import { creditAlertBlock, inCombinedFamily } from '../../accounting/balance-alert';
import { moneyUnits } from '../../accounting/amount-text';
import { decimalText, formatMoney } from '../../accounting/format';
import { NotifTask } from '../notif-task';

export interface BalanceTaskInput {
  /** The account list as the API returned it (the center's list leaves archived accounts out). */
  readonly accounts: readonly LedgerAccount[];
  readonly today: string;
}

/** An account whose figure is below its 提醒值; both in exact units of 0.0001. */
interface LowAccount {
  readonly account: LedgerAccount;
  readonly figure: bigint;
  readonly threshold: bigint;
}

/**
 * A decimal string in exact units of 0.0001 (the scale the API stores), sign kept; null for a missing or unreadable
 * value. Never a float: amounts one unit apart must compare as different, and equal shortfalls as equal.
 */
function amountOf(text: string | null | undefined): bigint | null {
  const value = text?.trim() ?? '';
  if (value === '') {
    return null;
  }
  try {
    const units = moneyUnits(value);
    return value.startsWith('-') ? -units : units;
  } catch {
    return null;
  }
}

/**
 * The account with its figure and threshold when it should alert, else null. The figure is the balance of a
 * non-credit account and, for a credit account, the `available_credit` the API returned: it is never worked out here
 * from `credit_limit` and `balance` (the API pools a shared limit; design D5). Strictly below the threshold alerts.
 * Never: an archived or valuation-backed account, a missing figure (a card without a limit has no
 * `available_credit`), and a combined-card family member outside a shared-limit group (`creditAlertBlock`).
 */
function low(account: LedgerAccount): LowAccount | null {
  if (account.is_archived || account.balance_kind === 'valuation') {
    return null;
  }
  const blocked =
    account.is_credit &&
    creditAlertBlock({
      hasLimit: account.available_credit !== null,
      inFamily: inCombinedFamily(account),
      shared: account.credit_sharing_id !== null,
    }) !== null;
  const threshold = amountOf(account.balance_alert_below);
  const figure = amountOf(account.is_credit ? account.available_credit : account.balance);
  if (blocked || threshold === null || figure === null || !(figure < threshold)) {
    return null;
  }
  return { account, figure, threshold };
}

/** How far below its threshold; the largest wins inside a shared-limit group. */
const shortfall = (item: LowAccount) => item.threshold - item.figure;

function task(item: LowAccount, today: string): NotifTask {
  const { account } = item;
  const { id, currency, is_credit: credit } = account;
  const threshold = `提醒值 ${formatMoney(account.balance_alert_below, currency)}`;
  return {
    id: `balance:${id}`,
    source: 'ledger',
    from: 'balance',
    tier: 'today',
    icon: credit ? 'pi-credit-card' : 'pi-wallet',
    title: `${account.name} ${credit ? '可用額度偏低' : '餘額偏低'}`,
    // The app's money format, sign kept: an overdrawn account reads 剩 −$1,200.
    when: `剩 ${formatMoney(credit ? account.available_credit : account.balance, currency)}`,
    meta:
      credit && account.credit_limit !== null ? `${threshold} · 額度 ${formatMoney(account.credit_limit, currency)}` : threshold,
    amount: null,
    progress: null,
    primary: { label: '查看帳戶', route: `/accounting/accounts/${id}` },
    secondary: [{ label: '調整提醒', route: `/accounting/accounts/${id}/settings`, fragment: credit ? 's-card' : 's-basic' }],
    sortKey: today,
    // The threshold only: a new threshold wakes a snoozed task; the balance moves with every entry and must not.
    wake: { key: decimalText(account.balance_alert_below) },
  };
}

/**
 * One 今天 task per account below its 提醒值 (`low`), non-credit accounts first, each kind in list order. Cards
 * sharing one credit limit (`credit_sharing_id`) give at most one task: the member furthest below its own threshold,
 * the lowest account id on a tie; a card outside a group is judged alone.
 */
export function balanceTasks(input: BalanceTaskInput): NotifTask[] {
  const lows = input.accounts.map(low).filter((item): item is LowAccount => item !== null);
  const worst = new Map<string, LowAccount>();
  for (const item of lows) {
    const group = item.account.credit_sharing_id;
    if (!item.account.is_credit || group === null) {
      continue;
    }
    const current = worst.get(group);
    const gap = current ? shortfall(item) - shortfall(current) : 1n;
    if (gap > 0n || (gap === 0n && item.account.id < current!.account.id)) {
      worst.set(group, item);
    }
  }
  const shown = (item: LowAccount) => {
    const group = item.account.is_credit ? item.account.credit_sharing_id : null;
    return group === null || worst.get(group) === item;
  };
  const bank = lows.filter(item => !item.account.is_credit);
  const cards = lows.filter(item => item.account.is_credit && shown(item));
  return [...bank, ...cards].map(item => task(item, input.today));
}
