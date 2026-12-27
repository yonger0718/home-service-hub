// frontend/src/app/components/accounting/account-picker/picker-groups.ts
import { AccountGroup, LedgerAccount } from '../../../models/accounting.model';

export const UNGROUPED = '未分組';
export const ARCHIVED_GROUP = '已封存';
export const PINNED_GROUP = '釘選';
export const PINNED_KEY = 'pinned';

/** Pinned on the server; an API older than the field (no `is_pinned`) reads as not pinned. */
export function isPinnedAccount(account: LedgerAccount): boolean {
  return account.is_pinned === true;
}

export interface PickerGroup {
  key: string;
  name: string;
  accounts: LedgerAccount[];
}

export interface PickerFilter {
  allowArchived: boolean;
  exclude: readonly number[];
  query: string;
}

/** Accounts the picker may offer at all (before the search box narrows them). */
export function visibleAccounts(accounts: LedgerAccount[], filter: Omit<PickerFilter, 'query'>): LedgerAccount[] {
  const excluded = new Set(filter.exclude);
  return accounts.filter(account => !excluded.has(account.id) && (filter.allowArchived || !account.is_archived));
}

/**
 * Picker sections (spec §3.1): 釘選 first (the pinned accounts that are not archived, in the order of `accounts`;
 * each leaves its own group, so no account is listed twice and a group left empty is not shown), then `groups` in
 * `sort_order` (or, without them, `group_name` in order of first appearance), then 未分組, then 已封存 (only when
 * allowed; a pinned archived account stays there). Search matches the account or its group name, any case, in every
 * section. Without a pin the result is what it was before pins existed.
 */
export function pickerGroups(accounts: LedgerAccount[], groups: AccountGroup[] | null, filter: PickerFilter): PickerGroup[] {
  const query = filter.query.trim().toLowerCase();
  const matches = (account: LedgerAccount) =>
    !query ||
    account.name.toLowerCase().includes(query) ||
    (account.group_name ?? UNGROUPED).toLowerCase().includes(query);
  const shown = visibleAccounts(accounts, filter).filter(matches);
  const open = shown.filter(account => !account.is_archived);
  const pinned = open.filter(isPinnedAccount);
  const unpinned = open.filter(account => !isPinnedAccount(account));
  const archived = shown.filter(account => account.is_archived);

  const known = new Set((groups ?? []).map(group => group.id));
  const keyOf = (account: LedgerAccount): string => {
    if (groups) {
      return account.group_id !== null && known.has(account.group_id) ? `g${account.group_id}` : 'none';
    }
    return account.group_name ? `n${account.group_name}` : 'none';
  };
  const order: { key: string; name: string }[] = groups
    ? [...groups].sort((a, b) => a.sort_order - b.sort_order).map(group => ({ key: `g${group.id}`, name: group.name }))
    : [];
  if (!groups) {
    for (const account of accounts.filter(account => !account.is_archived)) {
      const key = keyOf(account);
      if (key !== 'none' && !order.some(entry => entry.key === key)) {
        order.push({ key, name: account.group_name! });
      }
    }
  }
  order.push({ key: 'none', name: UNGROUPED });

  const sections = order
    .map(entry => ({ ...entry, accounts: unpinned.filter(account => keyOf(account) === entry.key) }))
    .filter(section => section.accounts.length > 0);
  if (pinned.length > 0) {
    sections.unshift({ key: PINNED_KEY, name: PINNED_GROUP, accounts: pinned });
  }
  if (archived.length > 0) {
    sections.push({ key: 'archived', name: ARCHIVED_GROUP, accounts: archived });
  }
  return sections;
}
