import { LedgerAccount } from '../../models/accounting.model';

/**
 * Why a credit account cannot raise a 可用額度 alert: it has no credit limit (the API then gives no
 * `available_credit`), or it is in a combined-card family with no shared-limit group. In such a family the API's
 * `available_credit` is each card's own limit plus its own balance: a combined card's balance never gets the payments
 * booked on its master, and the master's never gets the cards' purchases, so one figure only falls and the other
 * stays too high (owner ruling 2026-12-25). With a shared-limit group the figure is pooled and usable.
 */
export type CreditAlertBlock = 'no_limit' | 'no_sharing';

/** What the disabled settings row tells the owner to do first. */
export const CREDIT_ALERT_BLOCK_HINT: Readonly<Record<CreditAlertBlock, string>> = {
  no_limit: '先設定信用額度',
  no_sharing: '先設定共用額度',
};

/** A master (cards are combined into it) or a card combined into another account; a self-reference counts as none. */
export function inCombinedFamily(
  account: Pick<LedgerAccount, 'combined_account_id' | 'combined_child_ids'> & { readonly id: number | null },
): boolean {
  const master = account.combined_account_id;
  return (account.combined_child_ids?.length ?? 0) > 0 || (master !== null && master !== undefined && master !== account.id);
}

/** The first reason that applies, the missing limit before the missing group; null when the card can alert. */
export function creditAlertBlock(card: {
  readonly hasLimit: boolean;
  readonly inFamily: boolean;
  readonly shared: boolean;
}): CreditAlertBlock | null {
  if (!card.hasLimit) {
    return 'no_limit';
  }
  return card.inFamily && !card.shared ? 'no_sharing' : null;
}
