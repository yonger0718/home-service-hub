import { LedgerAccount } from '../../../models/accounting.model';
import { BillingEvent } from '../../accounting/billing/billing-math';
import { BillState, estimateMark } from '../../accounting/billing/billing.service';
import { addDays, shortDate } from '../../accounting/dates';
import { decimalText, formatMoney } from '../../accounting/format';
import { NotifTask } from '../notif-task';
import { amountOf } from './balance';

/** A card debit counts from this many days before its debit day, through the debit day itself. */
export const DEBIT_WARNING_DAYS = 3;

export interface DebitTaskInput {
  /** The account list as the API returned it (the center's list leaves archived accounts out). */
  readonly accounts: readonly LedgerAccount[];
  /** The cards' current statements as due events (the same ones the bill rows use). */
  readonly dues: readonly BillingEvent[];
  /** A due event's resolved bill; null while it is unread or cannot be computed. */
  readonly bill: (event: BillingEvent) => BillState | null;
  readonly today: string;
}

/** One card bill that the bank will take from a debit account inside the window. */
interface Debit {
  readonly state: BillState;
  /** `state.remaining` in exact units of 0.0001. */
  readonly units: bigint;
}

/**
 * A bill figure (a number, at most 4 decimals apart from float noise) in exact units of 0.0001; null unless it is at
 * least one unit.
 */
function unitsOf(amount: number): bigint | null {
  const units = Number.isFinite(amount) ? amountOf(amount.toFixed(4)) : null;
  return units !== null && units > 0n ? units : null;
}

/** Scaled units back to a decimal string for `formatMoney` (never negative here). */
function unitsText(units: bigint): string {
  return `${units / 10_000n}.${(units % 10_000n).toString().padStart(4, '0')}`;
}

/**
 * The account a card's bill is debited from, when a warning can be worked out for it: linked on the card
 * (`auto_pay_account_id`), in the list (so not archived), a plain ledger balance in the bill's currency. A credit or
 * valuation-backed account, an unreadable balance or another currency gives null: no amount is converted or guessed.
 */
function payAccount(card: LedgerAccount | undefined, state: BillState, accounts: readonly LedgerAccount[]): LedgerAccount | null {
  const id = card?.auto_pay_account_id ?? null;
  const pay = id === null ? undefined : accounts.find(account => account.id === id);
  if (!card || !pay || pay.is_archived || pay.is_credit || pay.balance_kind === 'valuation') {
    return null;
  }
  if (pay.currency !== state.currency || card.currency !== pay.currency) {
    return null;
  }
  return amountOf(pay.balance) === null ? null : pay;
}

/** `甲卡 $20,000（估算）`; a lone card leaves the amount to the total before it. */
function cardText(debit: Debit, alone: boolean): string {
  const { state } = debit;
  return alone ? state.name : `${state.name} ${formatMoney(state.remaining, state.currency)}${estimateMark(state)}`;
}

function task(pay: LedgerAccount, debits: readonly Debit[], today: string): NotifTask | null {
  const balance = amountOf(pay.balance)!;
  const total = debits.reduce((sum, debit) => sum + debit.units, 0n);
  if (!(balance < total)) {
    return null;
  }
  const { currency } = pay;
  const first = debits.reduce((min, debit) => (debit.state.payDate < min ? debit.state.payDate : min), debits[0].state.payDate);
  const alone = debits.length === 1;
  const totalText = `${formatMoney(unitsText(total), currency)}${alone ? estimateMark(debits[0].state) : ''}`;
  const cards = debits.map(debit => cardText(debit, alone)).join('、');
  return {
    id: `debit:${pay.id}`,
    source: 'ledger',
    // The bills source: the figures are the bill rows' own, and a failed statements read takes this task with it.
    from: 'bills',
    tier: 'today',
    icon: 'pi-wallet',
    title: `${pay.name} 餘額不夠扣款`,
    when: `${first === today ? '今天' : `${shortDate(first)} `}扣款 · 差 ${formatMoney(unitsText(total - balance), currency)}`,
    meta: `餘額 ${formatMoney(pay.balance, currency)} · 要扣 ${totalText} · ${cards}`,
    amount: null,
    progress: null,
    primary: { label: '查看帳戶', route: `/accounting/accounts/${pay.id}` },
    secondary: alone ? [{ label: '查看帳單', route: `/accounting/accounts/${debits[0].state.accountId}` }] : [],
    sortKey: first,
    // What is owed and from when: a new total or an earlier / later debit day wakes a snoozed task; the balance moves
    // with every entry and must not.
    wake: { amount: decimalText(unitsText(total)), due: first },
  };
}

/**
 * One 今天 task per debit account whose balance is strictly below what its cards' bills will take from it in the next
 * `DEBIT_WARNING_DAYS` days (today included). A bill counts when it is resolved with something left to pay
 * (`remaining > 0`, an estimate included and marked), its debit day is inside the window and its card names a debit
 * account `payAccount` accepts; every such bill of one debit account is summed. HomeHub's own auto-pay switch and
 * caps play no part: the bank debits either way. After the debit day the task is gone (the bill rows take over).
 */
export function debitTasks(input: DebitTaskInput): NotifTask[] {
  const { accounts, dues, bill, today } = input;
  const horizon = addDays(today, DEBIT_WARNING_DAYS);
  const byPay = new Map<number, { pay: LedgerAccount; debits: Debit[] }>();
  for (const event of dues) {
    if (event.kind !== 'due') continue;
    const state = bill(event);
    const units = state ? unitsOf(state.remaining) : null;
    if (!state || units === null || state.payDate < today || state.payDate > horizon) continue;
    const pay = payAccount(accounts.find(account => account.id === event.accountId), state, accounts);
    if (!pay) continue;
    const group = byPay.get(pay.id) ?? { pay, debits: [] };
    group.debits.push({ state, units });
    byPay.set(pay.id, group);
  }
  const tasks: NotifTask[] = [];
  // Account-list order, so the rows do not jump when a card's statement lands.
  for (const account of accounts) {
    const group = byPay.get(account.id);
    const made = group ? task(group.pay, group.debits, today) : null;
    if (made) tasks.push(made);
  }
  return tasks;
}
