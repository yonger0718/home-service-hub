import { LedgerAccount } from '../../../models/accounting.model';
import { pad, shiftMonth } from '../accounting-ui';
import { Period, dueDate, shiftPeriod, statementPeriod } from '../cycle';
import { addDays, daysBetween, shortDate } from '../dates';
import { BusinessCalendar, WEEKENDS_ONLY, nextBusinessDay } from './business-days';

export type BillingCard = Pick<
  LedgerAccount,
  | 'id' | 'name' | 'is_credit' | 'is_archived' | 'closing_day' | 'due_rule' | 'due_value' | 'combined_account_id'
  | 'combined_child_ids'
>;

/** A card's statement closing day or payment due day; `period` is the statement cycle it belongs to. */
export interface BillingEvent {
  accountId: number;
  name: string;
  kind: 'closing' | 'due';
  date: string;
  period: Period;
  /** Closing date of the cycle after `period`: payments from then on belong to the next statement. */
  nextClosing: string;
  /**
   * Combined cards (副卡, `combined_account_id` = this card), archived ones included, whose period spend rolls into
   * this statement; omitted when there are none.
   */
  childIds?: number[];
  /**
   * A due event's debit day: the first business day on or after `date`. Present only when it differs from `date`
   * (a weekend or holiday due date). Countdowns, pills and overdue states use it; the calendar grid keeps `date`.
   */
  payDate?: string;
}

/** The day a due event's payment moves: `payDate` when the due date was shifted, otherwise `date`. */
export function payDateOf(event: Pick<BillingEvent, 'date' | 'payDate'>): string {
  return event.payDate ?? event.date;
}

/** The `payDate` field of a due event: present only when the bank debits later than the printed due date. */
function payField(due: string, calendar: BusinessCalendar): { payDate?: string } {
  const pay = nextBusinessDay(due, calendar);
  return pay === due ? {} : { payDate: pay };
}

/**
 * Cycles walked back from the one containing the month's 1st: a due day can follow its closing by up to ~3 months
 * (`days_after_closing` ≤ 90). That anchor cycle always closes inside the month, so no later cycle can contribute.
 */
const CYCLES_BEFORE = 3;
/** The 近 7 天 window: today and the six days after it. */
export const UPCOMING_DAYS = 7;

/** A 副卡: combined into another card's statement (a self-reference counts as none). */
function isCombinedChild(account: BillingCard): boolean {
  const master = account.combined_account_id;
  return master !== null && master !== undefined && master !== account.id;
}

/**
 * Non-archived credit accounts that bill on their own: the only ones with billing events. A combined card (副卡)
 * has none of its own; its spend rolls into its master's statement. A null `closing_day` means the statement is the
 * calendar month (closing on its last day), as `cycle.ts` treats it.
 */
export function billingCards<T extends BillingCard>(accounts: T[]): T[] {
  return accounts.filter(account => account.is_credit && !account.is_archived && !isCombinedChild(account));
}

/**
 * Per master card id: its combined cards' ids. The cards of `accounts` come first, in list order; then the ones only
 * the master names (`combined_child_ids`). An archived card counts either way: the bank still bills the purchases it
 * made in the cycle on the master's statement, and the account list the screens read leaves archived cards out, so
 * the master's own list is the only place they show.
 */
function childrenByMaster(accounts: BillingCard[]): Map<number, number[]> {
  const children = new Map<number, number[]>();
  const add = (master: number, id: number) => {
    const ids = children.get(master) ?? [];
    if (!ids.includes(id)) {
      children.set(master, [...ids, id]);
    }
  };
  for (const account of accounts) {
    if (isCombinedChild(account)) {
      add(account.combined_account_id as number, account.id);
    }
  }
  for (const account of accounts) {
    for (const id of account.combined_child_ids ?? []) {
      add(account.id, id);
    }
  }
  return children;
}

/** The `childIds` field of a master's events: present only when it has combined cards. */
function childField(children: Map<number, number[]>, id: number): { childIds?: number[] } {
  const ids = children.get(id);
  return ids ? { childIds: ids } : {};
}

/**
 * Closing and due events falling inside `month` (`YYYY-MM`), sorted by date (due before closing on the same
 * day, then in card order). A card without a due rule has closing events only. `calendar` decides each due
 * event's `payDate`.
 */
export function billingEvents(cards: BillingCard[], month: string, calendar: BusinessCalendar = WEEKENDS_ONLY): BillingEvent[] {
  const events: BillingEvent[] = [];
  const children = childrenByMaster(cards);
  for (const card of billingCards(cards)) {
    const closingDay = card.closing_day ?? null;
    const anchor = statementPeriod(closingDay, `${month}-01`);
    for (let delta = -CYCLES_BEFORE; delta <= 0; delta++) {
      const period = shiftPeriod(closingDay, anchor, delta);
      const nextClosing = shiftPeriod(closingDay, period, 1).end;
      const base = { accountId: card.id, name: card.name, period, nextClosing, ...childField(children, card.id) };
      if (period.end.slice(0, 7) === month) {
        events.push({ ...base, kind: 'closing', date: period.end });
      }
      const due = dueDate(period.end, card.due_rule, card.due_value);
      if (due !== null && due.slice(0, 7) === month) {
        events.push({ ...base, kind: 'due', date: due, ...payField(due, calendar) });
      }
    }
  }
  const kindOrder = { due: 0, closing: 1 };
  return events
    .map((event, index) => ({ event, index }))
    .sort(
      (a, b) =>
        a.event.date.localeCompare(b.event.date) || kindOrder[a.event.kind] - kindOrder[b.event.kind] || a.index - b.index,
    )
    .map(({ event }) => event);
}

/**
 * Due events whose debit day falls from `today` through `today + 6`. Scans the previous, current and next month: a
 * due printed at the end of last month can still debit this month.
 */
export function upcomingDues(cards: BillingCard[], today: string, calendar: BusinessCalendar = WEEKENDS_ONLY): BillingEvent[] {
  const [year, month] = today.split('-').map(Number);
  const last = addDays(today, UPCOMING_DAYS - 1);
  return [-1, 0, 1]
    .flatMap(delta => {
      const [y, m] = shiftMonth(year, month, delta);
      return billingEvents(cards, `${y}-${pad(m)}`, calendar);
    })
    .filter(
    event => event.kind === 'due' && payDateOf(event) >= today && payDateOf(event) <= last,
  );
}

/** The reminder centre leaves out cards whose current statement falls due further away than this. */
export const REMINDER_HORIZON_DAYS = 45;

/**
 * Each card's current statement as a due event: the last closed cycle (the one before the cycle containing `today`;
 * the closing day itself still belongs to the open cycle), whether its due date is ahead or already past. Cards
 * without a due rule have no due event and are left out.
 */
export function currentDues(cards: BillingCard[], today: string, calendar: BusinessCalendar = WEEKENDS_ONLY): BillingEvent[] {
  const events: BillingEvent[] = [];
  const children = childrenByMaster(cards);
  for (const card of billingCards(cards)) {
    const closingDay = card.closing_day ?? null;
    const period = shiftPeriod(closingDay, statementPeriod(closingDay, today), -1);
    const due = dueDate(period.end, card.due_rule, card.due_value);
    if (due !== null) {
      const nextClosing = shiftPeriod(closingDay, period, 1).end;
      events.push({
        accountId: card.id, name: card.name, kind: 'due', date: due, period, nextClosing,
        ...childField(children, card.id), ...payField(due, calendar),
      });
    }
  }
  return events;
}

/** The reminder centre's statements: `currentDues` falling due at most `REMINDER_HORIZON_DAYS` from `today`. */
export function reminderDues(cards: BillingCard[], today: string, calendar: BusinessCalendar = WEEKENDS_ONLY): BillingEvent[] {
  return currentDues(cards, today, calendar).filter(event => daysBetween(today, event.date) <= REMINDER_HORIZON_DAYS);
}

/** Reminder centre countdown: `還有 N 天` (N ≥ 2), `明天`, `今天`, `已逾期 N 天`. */
export function dueCountdown(due: string, today: string): string {
  const days = daysBetween(today, due);
  if (days < 0) {
    return `已逾期 ${-days} 天`;
  }
  return days === 0 ? '今天' : days === 1 ? '明天' : `還有 ${days} 天`;
}

/** Accounts-list pill: `MM/DD 繳費截止`, `明天繳費截止`, `今天繳費截止`, `已逾期`. */
export function duePillText(due: string, today: string): string {
  const days = daysBetween(today, due);
  if (days < 0) {
    return '已逾期';
  }
  return days === 0 ? '今天繳費截止' : days === 1 ? '明天繳費截止' : `${shortDate(due)} 繳費截止`;
}

/**
 * Last day whose card payments count toward `event`'s statement: the day before the next closing (or the debit
 * day, when a `days_after_closing` rule puts it later), capped at `today` and never before the closing date. A
 * payment made after the due date still clears the bill until the next statement closes.
 */
export function paymentWindowEnd(event: Pick<BillingEvent, 'date' | 'payDate' | 'period' | 'nextClosing'>, today: string): string {
  const dayBeforeNext = addDays(event.nextClosing, -1);
  const payDate = payDateOf(event);
  const last = payDate > dayBeforeNext ? payDate : dayBeforeNext;
  const capped = today < last ? today : last;
  return capped < event.period.end ? event.period.end : capped;
}

/** A statement's figures: `remaining > 0` is the only case the billing hints show. */
export interface BillBalance {
  /** The cycle's bill (bank statement total, or the ledger's estimate): positive for a bill, ≤ 0 for a zero or credit-heavy statement. */
  statement: number;
  /** Σ `transfer_in` to the card from the closing date through `paymentWindowEnd` (inclusive). */
  paid: number;
  remaining: number;
}

/** Amounts are 4-dp decimal strings: round the float sums back to 4 dp so a fully paid bill is exactly 0. */
const round4 = (value: number) => Math.round(value * 1e4) / 1e4 || 0;

export function billBalance(spend: string, payments: string[]): BillBalance {
  const statement = round4(-Number(spend));
  const paid = round4(payments.reduce((sum, amount) => sum + Number(amount), 0));
  return { statement, paid, remaining: round4(statement - paid) };
}
