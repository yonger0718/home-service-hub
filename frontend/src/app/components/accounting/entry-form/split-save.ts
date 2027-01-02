import { Observable } from 'rxjs';

import {
  EntryDetail,
  EntryInput,
  LedgerAccount,
  SplitInput,
  SplitMemberInput,
  SplitResult,
} from '../../../models/accounting.model';
import { AccountingService } from '../../../services/accounting.service';
import { currencyDecimals } from '../format';
import { evalOrNull, isWritableKind, rulesForDate } from './entry-draft';
import { buildEntryInput } from './entry-save';
import { ChildDraft, ParentDraft, normalizePosted } from './split-draft';

/** The loaded single entry's draft as it was before the owner edited anything (a rules-only save compares to it). */
export interface SavedDraft {
  child: ChildDraft;
  parent: ParentDraft;
}

/** What the form was opened on: the single entry it updates / converts, the split group it upserts. */
export interface SaveContext {
  entryId: number | null;
  groupId: number | null;
  saved?: SavedDraft | null;
}

/** The five save routes (spec §2.7), plus `rules`: a loaded single entry whose only change is its reward rules (#293). */
export type EntrySavePlan =
  | { kind: 'create'; input: EntryInput }
  | { kind: 'update'; id: number; input: EntryInput; dropChildren: boolean }
  | { kind: 'rules'; id: number; input: EntryInput }
  | { kind: 'create-split'; input: SplitInput }
  | { kind: 'convert-split'; id: number; input: SplitInput; dropChildren: boolean }
  | { kind: 'update-split'; groupId: number; input: SplitInput; dropChildren: boolean };

/**
 * #396: true when a stored entry in the form lost a fee / discount kind it was loaded with (the owner cleared it, or
 * changed the account, which clears both). Only then does the update confirm the drop; a child someone else added
 * after the load is not in `loaded.childKinds`, so the API refuses that save and the owner reloads.
 */
function dropsLoadedChild(children: readonly ChildDraft[]): boolean {
  return children.some(child => child.id !== null && !!child.loaded?.childKinds.some(kind => child[kind] === null));
}

/**
 * The child's rule ids that may be sent: rules of its own account valid on `date`, plus the rules the stored row was
 * already linked to while it stays on its original account (the server accepts those even when disabled or expired).
 */
export function permittedRuleIds(child: ChildDraft, date: string): number[] {
  const offered = new Set(
    rulesForDate(
      child.availableRules.filter(rule => rule.account_id === child.accountId),
      date,
    ).map(rule => rule.id),
  );
  if (child.loaded?.originalAccountId === child.accountId) {
    for (const id of child.loaded.attachedRuleIds) {
      offered.add(id);
    }
  }
  return child.ruleIds.filter(id => offered.has(id));
}

/**
 * A full member payload with every field explicit. Untouched loaded dates and time are re-sent raw; the parent's are
 * used for a single entry, a new child, or once the owner changed the parent dates. An unchanged online-FX original
 * quantity is re-sent exactly (`amount` / `fx_rate` null). Throws the owner-facing message of an invalid child.
 */
export function fullChild(
  child: ChildDraft,
  parent: ParentDraft,
  accounts: readonly LedgerAccount[],
  partyId: number | null,
  single: boolean,
): EntryInput {
  if (child.protected || !isWritableKind(child.kind)) {
    throw new Error('受保護子項只可更新備註資料');
  }
  const kind = child.kind;
  const account = accounts.find(candidate => candidate.id === child.accountId);
  if (!account) {
    throw new Error('請選擇帳戶');
  }
  const original = child.loaded?.onlineFx;
  const unchangedOriginal =
    !!child.fx?.use_online &&
    !!original &&
    child.amountExpr === original.amountExpr &&
    child.fx.original_currency === original.originalCurrency;
  const amount =
    unchangedOriginal && original
      ? Number(original.originalAmount)
      : evalOrNull(child.amountExpr, currencyDecimals(child.fx?.original_currency ?? account.currency));
  if (amount === null || !Number.isFinite(amount) || amount <= 0) {
    throw new Error('請輸入有效金額');
  }
  const fx = child.fx;
  const manual = fx?.manual === 'amount' ? fx.amount : fx?.manual === 'rate' ? fx.fx_rate : null;
  if (fx && !fx.use_online && (!manual?.trim() || !Number.isFinite(Number(manual)) || Number(manual) <= 0)) {
    throw new Error('請輸入匯率或轉換後金額');
  }
  const parentDates = single || parent.dateTouched || !child.loaded;
  const dates = parentDates || !child.loaded ? parent : child.loaded;
  const input = buildEntryInput({
    kind,
    account,
    amount,
    fx,
    categoryId: child.categoryId,
    counterpartyId: partyId,
    name: child.name,
    merchant: '',
    description: child.description,
    projectId: child.projectId,
    tags: [...child.tags],
    entryDate: dates.entryDate,
    entryTime: dates.entryTime ?? '',
    postedDate: dates.postedDate ?? '',
    invoiceNumber: child.invoice.number,
    invoiceRandom: child.invoice.random,
    fee: child.fee,
    discount: child.discount,
    ruleIds: permittedRuleIds(child, dates.entryDate),
  });
  const party = kind === 'receivable' || kind === 'payable';
  return {
    ...input,
    ...(fx?.use_online ? { amount: null, fx_rate: null } : {}),
    ...(unchangedOriginal && original
      ? { original_amount: original.originalAmount, original_currency: original.originalCurrency }
      : {}),
    entry_date: dates.entryDate,
    entry_time: dates.entryTime,
    posted_date: parentDates ? normalizePosted(dates.entryDate, dates.postedDate) : dates.postedDate,
    // A split member keeps its own stored merchant (the group's is the parent's); a single entry uses the parent's.
    merchant: single ? (party ? null : parent.merchant.trim() || null) : (child.loaded?.merchant ?? null),
  };
}

/** The split body: protected children as keep members (metadata only), every other child as a full member. */
export function toSplitInput(
  children: readonly ChildDraft[],
  parent: ParentDraft,
  accounts: readonly LedgerAccount[],
  partyIds: ReadonlyMap<string, number>,
): SplitInput {
  return {
    name: parent.name.trim() || null,
    merchant: parent.merchant.trim() || null,
    description: parent.description.trim() || null,
    entry_date: parent.entryDate,
    entry_time: parent.entryTime,
    posted_date: normalizePosted(parent.entryDate, parent.postedDate),
    project_id: null,
    tags: [],
    members: children.map(child => {
      if (child.protected) {
        if (child.id === null) {
          throw new Error('受保護子項缺少記錄編號');
        }
        return {
          id: child.id,
          keep: true as const,
          client_key: child.key,
          name: child.name.trim() || null,
          project_id: child.projectId,
          tags: [...child.tags],
          description: child.description.trim() || null,
        };
      }
      const full: SplitMemberInput = {
        ...fullChild(child, parent, accounts, partyIds.get(child.key) ?? child.counterpartyId, false),
        client_key: child.key,
      };
      if (child.id !== null) {
        full.id = child.id;
      }
      return full;
    }),
  };
}

/**
 * Chooses the route: a loaded group always upserts (one member dissolves); otherwise one child is a plain create /
 * update, and two or more create a split or convert the opened entry (its anchor must be present, alone persisted).
 */
export function planEntrySave(
  children: readonly ChildDraft[],
  parent: ParentDraft,
  accounts: readonly LedgerAccount[],
  partyIds: ReadonlyMap<string, number>,
  context: SaveContext,
): EntrySavePlan {
  if (children.length === 0) {
    throw new Error('至少保留一項');
  }
  if (context.groupId !== null) {
    if (!children.some(child => child.id !== null)) {
      throw new Error('至少保留一項原有記錄');
    }
    return {
      kind: 'update-split', groupId: context.groupId, input: toSplitInput(children, parent, accounts, partyIds),
      dropChildren: dropsLoadedChild(children),
    };
  }
  if (children.length === 1) {
    const child = children[0];
    const input = fullChild(child, parent, accounts, partyIds.get(child.key) ?? child.counterpartyId, true);
    if (context.entryId === null) {
      return { kind: 'create', input };
    }
    return onlyRulesChanged(input, context.saved ?? null, accounts)
      ? { kind: 'rules', id: context.entryId, input }
      : { kind: 'update', id: context.entryId, input, dropChildren: dropsLoadedChild(children) };
  }
  const input = toSplitInput(children, parent, accounts, partyIds);
  if (context.entryId !== null) {
    if (
      children.filter(child => child.id === context.entryId).length !== 1 ||
      children.some(child => child.id !== null && child.id !== context.entryId)
    ) {
      throw new Error('原記錄不可移除或替換');
    }
    return { kind: 'convert-split', id: context.entryId, input, dropChildren: dropsLoadedChild(children) };
  }
  if (children.some(child => child.id !== null)) {
    throw new Error('新增多類別不可包含既有編號');
  }
  return { kind: 'create-split', input };
}

/**
 * True when `input` differs from the loaded entry's own payload only in `reward_rule_ids`. Such a save goes to
 * PUT /entries/{id}/reward-rules, which leaves the row and its fee / discount children (and their statement coverage)
 * alone; PUT /entries/{id} would recreate the children (#293). Anything else, or no loaded draft, keeps the full update.
 */
function onlyRulesChanged(input: EntryInput, saved: SavedDraft | null, accounts: readonly LedgerAccount[]): boolean {
  if (!saved) {
    return false;
  }
  let before: EntryInput;
  try {
    before = fullChild(saved.child, saved.parent, accounts, saved.child.counterpartyId, true);
  } catch {
    return false;
  }
  const rules = (ids: readonly number[]) => JSON.stringify([...ids].sort((a, b) => a - b));
  if (rules(input.reward_rule_ids) === rules(before.reward_rule_ids)) {
    return false;
  }
  return JSON.stringify({ ...input, reward_rule_ids: [] }) === JSON.stringify({ ...before, reward_rule_ids: [] });
}

export function executeEntrySave(
  service: AccountingService,
  plan: EntrySavePlan,
  confirmFirstReward = false,
  firstRewardToken?: string,
  confirmToken: string | null = null,
): Observable<EntryDetail | SplitResult> {
  switch (plan.kind) {
    case 'create':
      return service.createEntry(plan.input);
    case 'update':
      return service.updateEntry(plan.id, plan.input, plan.dropChildren, confirmFirstReward, firstRewardToken);
    case 'rules':
      return service.updateEntryRewardRules(plan.id, plan.input.reward_rule_ids, confirmFirstReward, firstRewardToken);
    case 'create-split':
      return service.createSplit(plan.input);
    case 'update-split':
      return service.updateSplit(plan.groupId, plan.input, plan.dropChildren, confirmToken, confirmFirstReward, firstRewardToken);
    case 'convert-split':
      return service.convertEntryToSplit(plan.id, plan.input, plan.dropChildren, confirmFirstReward, firstRewardToken);
  }
}
