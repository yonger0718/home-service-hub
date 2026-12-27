import { Injectable, Signal, computed, inject, signal, untracked } from '@angular/core';

import { AccountingService } from '../../../services/accounting.service';
import { Period } from '../cycle';
import { BillingEvent, billBalance, payDateOf, paymentWindowEnd } from './billing-math';

/**
 * Payments to a card read per payment window (closing → `paymentWindowEnd`), one page per card (the master and each
 * combined card), no paging. Far more than happen in practice; a card with more than this many `transfer_in` rows in
 * the window would understate `paid` (and overstate `remaining`).
 */
export const BILL_PAYMENT_LIMIT = 100;

/** A due event's resolved statement (the same figures for the calendar, the reminder centre and the accounts list). */
export interface BillState {
  accountId: number;
  name: string;
  period: Period;
  /** The payment due date (`YYYY-MM-DD`). */
  due: string;
  /** The bank's debit day: the first business day on or after `due` (equal to `due` when nothing shifts). */
  payDate: string;
  currency: string;
  /**
   * Bank statement total when imported, otherwise −Σ period charges of the master and its combined cards: positive
   * for a bill, ≤ 0 for a zero or credit-heavy statement.
   */
  statement: number;
  /**
   * Σ `transfer_in` to the master and its combined cards (副卡) from the closing date through `paymentWindowEnd` (the
   * day before the next closing, capped at the day of the read): a late payment still clears the bill, and a payment
   * recorded on a 副卡 counts as much as one on the master.
   */
  paid: number;
  remaining: number;
  /**
   * True when no bank statement is imported for the cycle yet, so `statement` (and `remaining`) is the ledger's
   * estimate: it can differ from the bank's bill when the bank posts a line in another cycle.
   */
  estimated: boolean;
}

/** Suffix of a bill figure the ledger estimated (`BillState.estimated`). */
export const ESTIMATE_MARK = '（估算）';

/** `ESTIMATE_MARK` for an estimated bill, otherwise nothing: appended to the figure every screen prints. */
export function estimateMark(bill: Pick<BillState, 'estimated'>): string {
  return bill.estimated ? ESTIMATE_MARK : '';
}

/**
 * One round's reads: per card of the statement (the master and its combined cards) a period summary and a page of
 * payments. The state is committed once all have landed; `null` = that read failed.
 */
interface Pending {
  generation: number;
  /** The round's inputs beyond its key (combined cards, period start): a change starts a new round at once. */
  fingerprint: string;
  id: number;
  /** Per account id: its billed ledger sum (`charges`, fallback `spend`), currency, and (for the master) bank statement total. */
  summaries: Map<number, { billed: string; currency: string; statementTotal: string | null } | null>;
  /** Per account id: the amounts of its `transfer_in` entries in the payment window. */
  payments: Map<number, string[] | null>;
  /** True once every read of the round has landed (ok or failed) and the state was committed. */
  committed: boolean;
}

/** A caller of `ensure` / `refresh` waiting for the latest round of each of its keys to commit. */
interface Waiter {
  keys: readonly string[];
  resolve: () => void;
}

/** Cache key of a due event's statement: the card, the cycle and the due date (a changed due rule is a new key). */
export function billKey(event: Pick<BillingEvent, 'accountId' | 'period' | 'date'>): string {
  return `${event.accountId}:${event.period.end}:${event.date}`;
}

/** A completed round's failure: undefined when none, null for a failed read, `幣別不同` for a currency mismatch. */
function failureOf(round: Pending, cards: number[]): string | null | undefined {
  const summaries = cards.map(id => round.summaries.get(id));
  if (cards.some(id => round.payments.get(id) === null) || summaries.some(summary => summary === null)) {
    return null;
  }
  const currency = summaries[0]?.currency;
  return summaries.some(summary => summary?.currency !== currency) ? '幣別不同' : undefined;
}

/**
 * A round's inputs beyond its key: the combined cards (sorted), the period start and the debit day. The calendar
 * landing after a round started changes `payDate`, so the same statement starts a new round with the right stamp.
 */
function fingerprint(event: BillingEvent): string {
  return `${[...(event.childIds ?? [])].sort((a, b) => a - b).join(',')}|${event.period.start}|${event.payDate ?? ''}`;
}

/**
 * The single source of statement figures: one summary read + one payments read per card of a due event and change
 * round, shared by every consumer. A round ends on `entriesChanged` or `accountsChanged`; the previous figures stay shown until
 * the new round has fully landed, and the answers of a superseded round are dropped.
 */
@Injectable({ providedIn: 'root' })
export class BillingService {
  private readonly accounting = inject(AccountingService);
  private readonly states = signal<ReadonlyMap<string, BillState | null>>(new Map());
  /**
   * Keys whose latest round failed: a failed read (reason null) or a combined card in another currency than the
   * master's (`幣別不同`; the charges cannot be added without a conversion).
   */
  private readonly failures = signal<ReadonlyMap<string, string | null>>(new Map());
  private readonly rounds = new Map<string, Pending>();
  /** Keys whose latest round has not committed yet (`rounds` itself is not reactive). */
  private readonly unanswered = signal<ReadonlySet<string>>(new Set());
  private waiters: Waiter[] = [];
  private requestId = 0;

  /**
   * Monotonic change round (both counters only grow). Consumers read it in the effect that calls `ensure`, so a write
   * re-resolves what they show.
   */
  readonly generation: Signal<number> = computed(() => this.accounting.entriesChanged() + this.accounting.accountsChanged());

  /**
   * Requests the statements of `dues` not yet asked for in the current change round. The payment window is capped at
   * `today` when read; a day rollover alone does not re-read (a payment only appears through an entry write, which
   * starts a new round), so a future-dated payment is picked up on the next change round.
   *
   * Resolves when no statement of `dues` has a read in flight: the latest round of each (whoever started it) has
   * committed, a failed read included. Never rejects; callers that only want the signals ignore it.
   */
  ensure(dues: readonly BillingEvent[], today: string): Promise<void> {
    const generation = untracked(this.generation);
    for (const event of dues) {
      const round = this.rounds.get(billKey(event));
      if (round?.generation !== generation || round.fingerprint !== fingerprint(event)) {
        this.start(event, today, generation);
      }
    }
    return this.settled(dues);
  }

  /** Reads the statement again in a new round (the reminder centre's 重試 after a failed read). */
  retry(event: BillingEvent, today: string): void {
    this.start(event, today, untracked(this.generation));
  }

  /**
   * Reads every statement of `dues` again in a new round, even one already read in the current change round: payments
   * made on another device, or a failed read, show up without a local write. As with any round, the previous figures
   * stay shown until the new answers have fully landed, and an older round's answers are dropped. Resolves as
   * `ensure` does.
   */
  refresh(dues: readonly BillingEvent[], today: string): Promise<void> {
    const generation = untracked(this.generation);
    for (const event of dues) {
      this.start(event, today, generation);
    }
    return this.settled(dues);
  }

  /** A promise resolved once the latest round of every key of `dues` has committed (at once when none is in flight). */
  private settled(dues: readonly BillingEvent[]): Promise<void> {
    const keys = [...new Set(dues.map(billKey))];
    return new Promise<void>(resolve => {
      const waiter: Waiter = { keys, resolve };
      if (this.landed(waiter)) {
        resolve();
      } else {
        this.waiters.push(waiter);
      }
    });
  }

  private landed(waiter: Waiter): boolean {
    return waiter.keys.every(key => this.rounds.get(key)?.committed ?? true);
  }

  private start(event: BillingEvent, today: string, generation: number): void {
    const key = billKey(event);
    const round: Pending = {
      generation, fingerprint: fingerprint(event), id: ++this.requestId, summaries: new Map(), payments: new Map(),
      committed: false,
    };
    this.rounds.set(key, round);
    if (!untracked(this.unanswered).has(key)) {
      this.unanswered.update(keys => new Set(keys).add(key));
    }
    const cards = [event.accountId, ...(event.childIds ?? [])];
    const commit = () => {
      if (cards.some(id => !round.summaries.has(id) || !round.payments.has(id))) {
        return;
      }
      const failure = failureOf(round, cards);
      this.failures.update(failures => {
        const next = new Map(failures);
        if (failure === undefined) {
          next.delete(key);
        } else {
          next.set(key, failure);
        }
        return next;
      });
      this.states.update(states => new Map(states).set(key, this.resolve(event, round, cards)));
      round.committed = true;
      this.unanswered.update(keys => {
        const next = new Set(keys);
        next.delete(key);
        return next;
      });
      const waiting = this.waiters;
      this.waiters = waiting.filter(waiter => !this.landed(waiter));
      for (const waiter of waiting) {
        if (!this.waiters.includes(waiter)) {
          waiter.resolve();
        }
      }
    };
    const current = () => this.rounds.get(key)?.id === round.id;
    // Combined cards (副卡) are read with the master, over the same period and window, as part of the same round.
    const paidTo = paymentWindowEnd(event, today);
    for (const accountId of cards) {
      this.accounting.getAccountSummary(accountId, event.period.start, event.period.end).subscribe({
        next: summary => {
          if (current()) {
            round.summaries.set(accountId, {
              billed: summary.charges ?? summary.spend,
              currency: summary.currency,
              statementTotal: accountId === event.accountId ? (summary.statement_total ?? null) : null,
            });
            commit();
          }
        },
        error: () => {
          if (current()) {
            round.summaries.set(accountId, null);
            commit();
          }
        },
      });
      this.accounting
        .getEntries(accountId, { kind: 'transfer_in', date_from: event.period.end, date_to: paidTo, limit: BILL_PAYMENT_LIMIT })
        .subscribe({
          next: page => {
            if (current()) {
              round.payments.set(accountId, page.items.map(entry => entry.amount));
              commit();
            }
          },
          error: () => {
            if (current()) {
              round.payments.set(accountId, null);
              commit();
            }
          },
        });
    }
  }

  /** The due event's statement once resolved (reactive); null while unresolved or when a read failed. */
  bill(event: BillingEvent): BillState | null {
    return this.states().get(billKey(event)) ?? null;
  }

  /**
   * True while the due event's latest round has a read still unanswered (reactive): `bill` then still returns the
   * previous round's figures, or null on a first read. A consumer that must not act on figures older than a re-read
   * it gave up waiting for checks this.
   */
  pending(event: BillingEvent): boolean {
    return this.unanswered().has(billKey(event));
  }

  /** True when the due event's latest round failed (it then has no figures: never "all clear"). */
  failed(event: BillingEvent): boolean {
    return this.failures().has(billKey(event));
  }

  /** Why the latest round failed beyond a failed read (`幣別不同`); null for a read error or when it did not fail. */
  failureReason(event: BillingEvent): string | null {
    return this.failures().get(billKey(event)) ?? null;
  }

  /** True once the due event's statement has landed or failed (at least once); false while it is first being read. */
  isSettled(event: BillingEvent): boolean {
    return this.states().has(billKey(event));
  }

  /**
   * The statement: the master's bank `statement_total` when present (covering the whole card family), otherwise
   * −Σ period charges of the master and its combined cards, less the payments to any of them. Unresolved (and
   * failed, see `failureOf`) when any read failed or a combined card's currency differs from the master's.
   */
  private resolve(event: BillingEvent, round: Pending, cards: number[]): BillState | null {
    const summaries = cards.map(id => round.summaries.get(id));
    const payments = cards.map(id => round.payments.get(id));
    const master = summaries[0];
    if (!master || payments.some(page => !Array.isArray(page)) || summaries.some(summary => !summary || summary.currency !== master.currency)) {
      return null;
    }
    const signedTotal =
      master.statementTotal !== null
        ? -Number(master.statementTotal)
        : summaries.reduce((sum, summary) => sum + Number(summary!.billed), 0);
    return {
      accountId: event.accountId,
      name: event.name,
      period: event.period,
      due: event.date,
      payDate: payDateOf(event),
      currency: master.currency,
      ...billBalance(String(signedTotal), payments.flatMap(page => page!)),
      estimated: master.statementTotal === null,
    };
  }
}
