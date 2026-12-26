import { LedgerAccount } from '../../models/accounting.model';

/**
 * Why a credit account cannot raise a 可用額度 alert, i.e. why the API gives it no `available_credit`: it has no credit
 * limit, or it is in a combined-card family that is not wholly in one shared-limit group (#554). In such a family the
 * payments are booked on the master and the purchases on each card, so no member's own figure means anything.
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

/**
 * Every other member of the combined family of `self`, archived cards and nested chains included: the accounts linked
 * to it through any run of 主帳戶 links. `self` is read as given (a form not saved yet), not from `accounts`.
 */
export function otherFamilyMembers(
  self: Pick<LedgerAccount, 'combined_account_id' | 'combined_child_ids'> & { readonly id: number | null },
  accounts: readonly Pick<LedgerAccount, 'id' | 'combined_account_id'>[],
): ReadonlySet<number> {
  const family = new Set<number>(self.combined_child_ids ?? []);
  if (self.combined_account_id !== null) {
    family.add(self.combined_account_id);
  }
  const others = accounts.filter(account => account.id !== self.id);
  for (let size = -1; size !== family.size; ) {
    size = family.size;
    for (const { id, combined_account_id: master } of others) {
      if (master === null) {
        continue;
      }
      if (master === self.id || family.has(master)) {
        family.add(id);
      } else if (family.has(id)) {
        family.add(master);
      }
    }
  }
  if (self.id !== null) {
    family.delete(self.id);
  }
  return family;
}

/** The first reason that applies, the missing limit before the missing group; null when the card can alert. */
export function creditAlertBlock(card: {
  readonly hasLimit: boolean;
  /** The other members of its combined family (`otherFamilyMembers`); empty outside a family. */
  readonly family: ReadonlySet<number>;
  /** The other accounts in its shared-limit group. */
  readonly sharing: readonly number[];
}): CreditAlertBlock | null {
  if (!card.hasLimit) {
    return 'no_limit';
  }
  return [...card.family].every(id => card.sharing.includes(id)) ? null : 'no_sharing';
}
