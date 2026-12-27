import { LedgerAccount } from '../../../models/accounting.model';
import { BillingEvent } from '../../accounting/billing/billing-math';
import { BillState, estimateMark } from '../../accounting/billing/billing.service';
import { addDays, shortDate } from '../../accounting/dates';
import { currencyDecimals, currencySymbol } from '../../accounting/format';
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

/** Units of 0.0001 in the smallest amount the currency is shown in: one dollar for TWD and JPY, 0.01 otherwise. */
function smallestUnit(currency: string): bigint {
  return 10n ** BigInt(4 - currencyDecimals(currency));
}

/** Exact units as a whole number of the currency's smallest shown amount, rounded half away from zero. */
function shown(units: bigint, currency: string): bigint {
  const step = smallestUnit(currency);
  const magnitude = ((units < 0n ? -units : units) + step / 2n) / step;
  return units < 0n ? -magnitude : magnitude;
}

/**
 * An amount in the account's currency, the text `formatMoney` writes: `$12,000` for TWD and JPY (whole units),
 * `US$0.77` otherwise (two decimals and the currency's mark), `−` for a negative amount, no sign on zero.
 *
 * This row keeps its own exact path instead of calling `formatMoney`: the shortfall is a difference of exact decimals
 * (a balance fits Numeric(20,4)), and `formatMoney` goes through a float, which cannot hold every cent of a 16-digit
 * amount (`80,000,000,000,000.01` would read `…000.02`). The text is written from the same exact units the threshold
 * and the wake figure use; the mark and the decimals still come from `currencySymbol` / `currencyDecimals`, and a
 * test holds the two texts equal for ordinary values.
 */
export function debitMoney(units: bigint, currency: string): string {
  const decimals = currencyDecimals(currency);
  const scale = 10n ** BigInt(decimals);
  const amount = shown(units, currency);
  const magnitude = amount < 0n ? -amount : amount;
  const fraction = decimals > 0 ? `.${(magnitude % scale).toString().padStart(decimals, '0')}` : '';
  return `${amount < 0n ? '−' : ''}${currencySymbol(currency)}${(magnitude / scale).toLocaleString('en-US')}${fraction}`;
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
function cardText(debit: Debit, alone: boolean, currency: string): string {
  const { state } = debit;
  return alone ? state.name : `${state.name} ${debitMoney(debit.units, currency)}${estimateMark(state)}`;
}

function task(pay: LedgerAccount, debits: readonly Debit[], today: string): NotifTask | null {
  const { currency } = pay;
  const balance = amountOf(pay.balance)!;
  const total = debits.reduce((sum, debit) => sum + debit.units, 0n);
  const gap = total - balance;
  // Less than the smallest amount the currency is shown in would read 差 $0: not worth a task.
  if (gap < smallestUnit(currency)) {
    return null;
  }
  const first = debits.reduce((min, debit) => (debit.state.payDate < min ? debit.state.payDate : min), debits[0].state.payDate);
  const alone = debits.length === 1;
  const totalText = `${debitMoney(total, currency)}${alone ? estimateMark(debits[0].state) : ''}`;
  const cards = debits.map(debit => cardText(debit, alone, currency)).join('、');
  return {
    id: `debit:${pay.id}`,
    source: 'ledger',
    // The bills source: the figures are the bill rows' own, and a failed statements read takes this task with it.
    from: 'bills',
    tier: 'today',
    icon: 'pi-wallet',
    title: `${pay.name} 餘額不夠扣款`,
    when: `${first === today ? '今天' : `${shortDate(first)} `}扣款 · 差 ${debitMoney(gap, currency)}`,
    meta: `餘額 ${debitMoney(balance, currency)} · 要扣 ${totalText} · ${cards}`,
    amount: null,
    progress: null,
    primary: { label: '查看帳戶', route: `/accounting/accounts/${pay.id}` },
    secondary: alone ? [{ label: '查看帳單', route: `/accounting/accounts/${debits[0].state.accountId}` }] : [],
    sortKey: first,
    wake: wakeOf(gap, debits, first, today, currency),
  };
}

/**
 * What wakes a snoozed task early, in the snooze's own terms (`snooze.ts` `wakes`): `count` wakes when it grows and
 * `members` when one is new, so nothing else does.
 * - `count`: the shortfall as shown (in the currency's smallest amount). A bigger gap wakes, whether the bills rose
 *   or the balance fell; an equal or smaller one (a part payment, a top-up that still leaves a gap) does not.
 * - `members`: the cards debited, so a card joining wakes and a card dropping out does not; plus, on the earliest
 *   debit day, a mark for that day. The mark is new when the day arrives (the task wakes once) and is part of what a
 *   snooze taken on that day stores (that snooze holds).
 */
function wakeOf(gap: bigint, debits: readonly Debit[], first: string, today: string, currency: string): NotifTask['wake'] {
  const cards = debits.map(debit => `card:${debit.state.accountId}`);
  return { count: Number(shown(gap, currency)), members: first === today ? [...cards, `day:${first}`] : cards };
}

/**
 * One 今天 task per debit account whose balance falls short, by at least the smallest amount its currency is shown in,
 * of what its cards' bills will take from it in the next `DEBIT_WARNING_DAYS` days (today included). A bill counts when
 * it is resolved with something left to pay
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
