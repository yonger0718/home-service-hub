import { HttpErrorResponse } from '@angular/common/http';

import type { EntryKind, LedgerEntry, ReleasedMatch, SplitReleaseResult } from '../../models/accounting.model';
import { daysBetween, slashDate } from './dates';
import { formatMoney } from './format';
import { writeErrorMessage } from './http-errors';
import { codedJson, isDate, isDecimal, isId, isText } from './moze-reward';

/**
 * 與其他記錄合併 (`POST /splits/merge`) and 分開 (`POST /splits/{id}/release`): existing records are put into one
 * 多類別 group, or a group is taken apart. Only the group link changes; no amount, date, account or category.
 *
 * A record the reconciliation matched by itself is in the way of both: the server answers 409 `matches_unconfirmed`
 * with the matches it would free, and frees them only on a second call that carries `?release_matches=true`. This
 * file reads those answers strictly (a body that does not hold together shows no figures and offers no confirm) and
 * words every refusal of the two routes for the owner. Nothing here sends a request.
 */

export type GroupAction = 'merge' | 'release';

const VERB: Record<GroupAction, string> = { merge: '合併', release: '分開' };

export const MATCHES_UNCONFIRMED_CODE = 'matches_unconfirmed';
export const STATEMENT_MATCHED_CODE = 'statement_matched';
export const INVOICE_LINKED_CODE = 'invoice_linked';
export const SETTLEMENT_MATCHED_CODE = 'settlement_matched';

/** The fields a release may fill on a member from the group, in display order. */
const FILL_LABELS: Record<string, string> = { name: '名稱', merchant: '商家' };

/** One statement line whose automatic match the confirmed call frees. */
export interface MatchPreviewItem {
  statementId: number;
  accountId: number;
  /** The statement's closing date (else the end of its period). */
  statementDate: string;
  lineId: number;
  /** The line's posting date. */
  lineDate: string;
  /** The line's signed amount (a purchase is negative) in `currency`. */
  amount: string;
  currency: string;
  /** The line is matched to the group as a whole, not to one record. */
  groupLevel: boolean;
  /** Apart, no single record equals the line: the next reconciliation is expected to open it in the inbox. */
  backToInbox: boolean;
  /** Such a line whose records the inbox cannot offer to put together again (`併入拆帳`). */
  noGroupHint: boolean;
  /** How many records the line is matched to, not counting their fee / discount children. */
  records: number;
  /** How many fee children of records the line covers too. */
  fees: number;
  /** How many discount children of records the line covers too. */
  discounts: number;
  /** The owner already confirmed this statement (已確認): it stays confirmed and is marked 需重新檢查. */
  statementConfirmed: boolean;
  /** A matched record's posting date lies outside the statement's period: a 差額 can show until the line is matched again. */
  outsidePeriod: boolean;
  /** Merge only: the merged total is so close to this line that the matcher reads the line as the whole group. */
  readsAsGroup: boolean;
}

/** The matches a confirmed merge / release frees, as the server lists them. */
export interface MatchPreview {
  count: number;
  matches: MatchPreviewItem[];
  backToInbox: number;
  noGroupHint: number;
  /** How many different statements among the matches the owner already confirmed. */
  confirmedStatements: number;
  /** How many matches hold a record outside the statement's period. */
  outsidePeriod: number;
  /** Merge only: how many lines will be read as the whole group and not be matched back to their record. */
  readsAsGroup: number;
  /** The members a release fills from the group (always empty for a merge). */
  wouldFill: FillPreview[];
  /** The server's code of exactly this list; the confirmation sends it back unchanged, once. */
  confirmToken: string;
}

/** A member whose blank name / merchant takes the group's value at the release. */
export interface FillPreview {
  entryId: number;
  fields: string[];
}

/** `GET /splits/{id}/release-preview`: what 分開 does, read before the owner confirms. */
export interface ReleasePreview {
  groupId: number;
  name: string | null;
  merchant: string | null;
  memberIds: number[];
  /** False: a merge of the former members would be refused, so the release cannot be undone by one. */
  remergeable: boolean;
  wouldFill: FillPreview[];
  matches: MatchPreview | null;
}

// ---------------------------------------------------------------------------------------------------------------------
// The server contract: `GET /splits/{id}/release-preview` and the detail of 409 `matches_unconfirmed`. Every field
// name of those bodies is read in this block and nowhere else: a rename is a change here only.
// ---------------------------------------------------------------------------------------------------------------------

const STATEMENT_STATUSES: readonly string[] = ['open', 'reconciled'];

const isBool = (value: unknown): value is boolean => typeof value === 'boolean';
const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;
const isIdOrNull = (value: unknown): value is number | null => value === null || isId(value);
const isChildKind = (value: unknown): value is 'fee' | 'discount' => value === 'fee' || value === 'discount';

/**
 * Which call a `matches_unconfirmed` detail belongs to. The two differ in what they can carry: a merge has no group
 * yet, so no line is matched to "the group" and nothing is filled; a release never reads a line as a new group.
 * `groupId` is the group being released.
 */
type PreviewOf = { action: 'merge'; confirming: boolean } | { action: 'release'; groupId: number };

/** `confirm_token`: 64 lowercase hex characters, opaque to the app. */
const isConfirmToken = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);

interface ParsedItem {
  item: MatchPreviewItem;
  status: string;
  /** The records the line's rows name. */
  entryIds: number[];
}

function matchItem(value: unknown, of: PreviewOf): ParsedItem | null {
  const item = value as Record<string, unknown> | null;
  if (
    !item || typeof item !== 'object' || !isId(item['statement_id']) || !isId(item['account_id']) ||
    !isDate(item['statement_date']) || !isId(item['line_id']) || !isDate(item['line_date']) ||
    !isDecimal(item['amount']) || !isText(item['currency']) || !isBool(item['group_level']) ||
    !isBool(item['back_to_inbox']) || !isBool(item['no_group_hint']) ||
    typeof item['statement_status'] !== 'string' || !STATEMENT_STATUSES.includes(item['statement_status']) ||
    !isBool(item['outside_period']) || !isBool(item['reads_as_group']) || !Array.isArray(item['rows']) || item['rows'].length === 0
  ) {
    return null;
  }
  const rows = item['rows'] as Record<string, unknown>[];
  const entryIds: number[] = [];
  const children = { fee: 0, discount: 0 };
  for (const row of rows) {
    if (!row || !isIdOrNull(row['entry_id']) || !isIdOrNull(row['group_id']) || (row['entry_id'] === null && row['group_id'] === null)) {
      return null;
    }
    // `child`: null for a record, else which child of a record the row is; a child is always a ledger row.
    const child = row['child'];
    if (isChildKind(child) && row['entry_id'] !== null) {
      children[child]++;
    } else if (child !== null) {
      return null;
    }
    if (row['entry_id'] !== null) {
      entryIds.push(row['entry_id']);
    }
  }
  // A line goes back to the inbox only when it is matched to the released group as a whole and to two or more of
  // its records; the missing group hint is a statement about such a line only.
  if ((item['no_group_hint'] && !item['back_to_inbox']) || (item['back_to_inbox'] && (!item['group_level'] || rows.length < 2))) {
    return null;
  }
  if (of.action === 'merge') {
    // No group exists before a merge: no line is matched to it, so none returns to the inbox as a group line.
    if (item['group_level'] || item['back_to_inbox'] || item['no_group_hint']) {
      return null;
    }
  } else if (item['reads_as_group'] || item['group_level'] !== rows.some(row => row['group_id'] === of.groupId)) {
    // Only a merge makes a new total a line could be read as; and `group_level` says exactly that a row of the line
    // is the released group's.
    return null;
  }
  return {
    status: item['statement_status'],
    entryIds,
    item: {
      statementId: item['statement_id'], accountId: item['account_id'], statementDate: item['statement_date'],
      lineId: item['line_id'], lineDate: item['line_date'], amount: item['amount'], currency: item['currency'],
      groupLevel: item['group_level'], backToInbox: item['back_to_inbox'], noGroupHint: item['no_group_hint'],
      records: rows.length - children.fee - children.discount,
      fees: children.fee,
      discounts: children.discount,
      statementConfirmed: item['statement_status'] === 'reconciled',
      outsidePeriod: item['outside_period'],
      readsAsGroup: item['reads_as_group'],
    },
  };
}

/**
 * The detail of `matches_unconfirmed` (also the `matches` of the release preview) → the preview, or null when it does
 * not hold together. Every rule below is one the server's body always satisfies; a body that breaks one is not
 * shown, because a figure of it could be wrong.
 *
 * - at least one match, and `count` of them; each statement line once; every field present with its type;
 * - a statement is one statement: the lines of one `statement_id` agree on its account, date, status and currency;
 * - `back_to_inbox`, `no_group_hint`, `outside_period`, `reads_as_group` equal the number of lines so marked, and
 *   `confirmed_statements` the number of different confirmed statements;
 * - per line: `no_group_hint` only with `back_to_inbox`; `back_to_inbox` only on a line matched to the group as a
 *   whole and to two or more records;
 * - a record is matched to one line: no record is named twice in the list;
 * - a row says what it is: `child` is null (a record), `fee` or `discount` (a child of a record, always a ledger row);
 * - merge: no group-level line (so no line back to the inbox), and nothing to fill;
 * - release: no line reads as a group; `group_level` exactly when a row of the line is the released group's; the
 *   members to fill are members of the group (`memberIds`);
 * - `rematch_may_differ` is true and the confirmation is `release_matches`, the only one this app sends;
 * - `confirm_token` is a code of the documented shape (without it nothing can be confirmed); `changed` is true
 *   exactly in the answer to a confirming merge, and false in a release preview and in the answer to a plain merge.
 */
function matchesDetail(value: unknown, of: PreviewOf, memberIds: readonly number[] | null): MatchPreview | null {
  const body = value as Record<string, unknown> | null;
  if (!body || typeof body !== 'object' || !Array.isArray(body['matches']) || body['matches'].length === 0) {
    return null;
  }
  const matches: MatchPreviewItem[] = [];
  const statements = new Map<number, string>();
  const records = new Set<number>();
  for (const raw of body['matches']) {
    const parsed = matchItem(raw, of);
    if (parsed === null || parsed.entryIds.some(id => records.has(id) || !records.add(id))) {
      return null;
    }
    const { item, status } = parsed;
    const facts = JSON.stringify([item.accountId, item.statementDate, status, item.currency]);
    const known = statements.get(item.statementId);
    if (known !== undefined && known !== facts) {
      return null;
    }
    statements.set(item.statementId, facts);
    matches.push(item);
  }
  const back = matches.filter(match => match.backToInbox).length;
  const noHint = matches.filter(match => match.noGroupHint).length;
  const confirmed = new Set(matches.filter(match => match.statementConfirmed).map(match => match.statementId)).size;
  const outside = matches.filter(match => match.outsidePeriod).length;
  const asGroup = matches.filter(match => match.readsAsGroup).length;
  const wouldFill = fillList(body['would_fill'], memberIds);
  if (
    body['count'] !== matches.length || new Set(matches.map(match => match.lineId)).size !== matches.length ||
    body['back_to_inbox'] !== back || body['no_group_hint'] !== noHint ||
    body['confirmed_statements'] !== confirmed || body['outside_period'] !== outside || body['reads_as_group'] !== asGroup ||
    wouldFill === null || (of.action === 'merge' && wouldFill.length > 0) ||
    body['rematch_may_differ'] !== true || body['confirm'] !== 'release_matches' ||
    !isConfirmToken(body['confirm_token']) || body['changed'] !== (of.action === 'merge' && of.confirming)
  ) {
    return null;
  }
  return {
    count: matches.length, matches, backToInbox: back, noGroupHint: noHint, confirmedStatements: confirmed,
    outsidePeriod: outside, readsAsGroup: asGroup, wouldFill, confirmToken: body['confirm_token'],
  };
}

/**
 * The answer to a confirming merge when no match is in the way any more: `count` 0, no line, every total 0, nothing
 * to fill, `changed` true and the code of the empty list.
 */
function matchesGone(value: unknown): boolean {
  const body = value as Record<string, unknown> | null;
  return (
    !!body && typeof body === 'object' && body['count'] === 0 && Array.isArray(body['matches']) && body['matches'].length === 0 &&
    body['back_to_inbox'] === 0 && body['no_group_hint'] === 0 && body['confirmed_statements'] === 0 &&
    body['outside_period'] === 0 && body['reads_as_group'] === 0 &&
    Array.isArray(body['would_fill']) && body['would_fill'].length === 0 &&
    body['rematch_may_differ'] === true && body['confirm'] === 'release_matches' &&
    isConfirmToken(body['confirm_token']) && body['changed'] === true
  );
}

const FILL_FIELDS = Object.keys(FILL_LABELS);

/**
 * `would_fill` → the members to fill, or null. Members ascending by id, each once and (when `memberIds` is given)
 * a member of the group; `fields` a non-empty part of `name`, `merchant`, in that order.
 */
function fillList(value: unknown, memberIds: readonly number[] | null): FillPreview[] | null {
  if (!Array.isArray(value)) {
    return null;
  }
  const out: FillPreview[] = [];
  for (const raw of value as Record<string, unknown>[]) {
    const fields = raw?.['fields'];
    const last = out.at(-1);
    if (
      !raw || !isId(raw['entry_id']) || (memberIds !== null && !memberIds.includes(raw['entry_id'])) ||
      (last !== undefined && raw['entry_id'] <= last.entryId) ||
      !Array.isArray(fields) || fields.length === 0 ||
      JSON.stringify(fields) !== JSON.stringify(FILL_FIELDS.filter(field => fields.includes(field)))
    ) {
      return null;
    }
    out.push({ entryId: raw['entry_id'], fields: fields as string[] });
  }
  return out;
}

/**
 * The answer of `GET /splits/{groupId}/release-preview` → the preview, or null when it does not hold together: the
 * group asked for; its members ascending, each once; `remergeable` a boolean; name, merchant and description text or
 * null; the members to fill as `fillList` reads them, each naming only a value the group has; `matches` null or a
 * release's matches (`matchesDetail`) carrying the same members to fill.
 */
export function parseReleasePreview(answer: unknown, groupId: number): ReleasePreview | null {
  const body = answer as Record<string, unknown> | null;
  if (!body || typeof body !== 'object') {
    return null;
  }
  const ids = body['member_ids'];
  const textOrNull = (value: unknown): boolean => value === null || typeof value === 'string';
  if (
    body['group_id'] !== groupId || !Array.isArray(ids) || ids.length === 0 || !ids.every(isId) ||
    ids.some((id, index) => index > 0 && id <= ids[index - 1]) || !isBool(body['remergeable']) ||
    !textOrNull(body['name']) || !textOrNull(body['merchant']) || !textOrNull(body['description'])
  ) {
    return null;
  }
  const wouldFill = fillList(body['would_fill'], ids as number[]);
  const matches = body['matches'] === null ? null : matchesDetail(body['matches'], { action: 'release', groupId }, ids as number[]);
  if (wouldFill === null || (body['matches'] !== null && matches === null)) {
    return null;
  }
  // The matches carry the same list of members to fill as the preview itself.
  if (matches !== null && JSON.stringify(matches.wouldFill) !== JSON.stringify(wouldFill)) {
    return null;
  }
  // A fill needs a value to take: a field the group does not have cannot be listed.
  const name = (body['name'] as string | null)?.trim() || null;
  const merchant = (body['merchant'] as string | null)?.trim() || null;
  if (wouldFill.some(item => (item.fields.includes('name') && !name) || (item.fields.includes('merchant') && !merchant))) {
    return null;
  }
  return { groupId, name, merchant, memberIds: ids as number[], remergeable: body['remergeable'], wouldFill, matches };
}

// ---------------------------------------------------------------------------------------------------------------------

/** The business code of a 409 (`<code>` or `<code>: <detail>` in shared_lib's `message`, or a string `detail`). */
function conflictCode(err: unknown): { code: string; rest: string } | null {
  if (!(err instanceof HttpErrorResponse) || err.status !== 409) {
    return null;
  }
  const body = err.error as { message?: unknown; detail?: unknown } | null;
  const text = typeof body?.message === 'string' ? body.message : typeof body?.detail === 'string' ? body.detail : null;
  if (text === null) {
    return null;
  }
  const at = text.indexOf(':');
  return at < 0 ? { code: text.trim(), rest: '' } : { code: text.slice(0, at).trim(), rest: text.slice(at + 1).trim() };
}

/** Whether a failed merge / release is the server asking for the confirmation (whatever its body holds). */
export function isMatchesUnconfirmed(err: unknown): boolean {
  return conflictCode(err)?.code === MATCHES_UNCONFIRMED_CODE;
}

/** What a merge's 409 `matches_unconfirmed` says: the list to confirm, or (to a confirming call only) that no match is in the way any more. */
export type MergeAsk = { kind: 'list'; preview: MatchPreview } | { kind: 'gone' };

/**
 * A merge's 409 `matches_unconfirmed` → what it asks, or null (not that answer, or a body that does not hold
 * together as a merge's). `confirming`: the call carried the confirmation; its answer is a changed list, or an empty
 * one. A release never reads this answer: it reads the release preview.
 */
export function parseMergePreview(err: unknown, confirming: boolean): MergeAsk | null {
  const body = codedJson(err, MATCHES_UNCONFIRMED_CODE);
  if (confirming && matchesGone(body)) {
    return { kind: 'gone' };
  }
  const preview = matchesDetail(body, { action: 'merge', confirming }, null);
  return preview ? { kind: 'list', preview } : null;
}

/** One record / group a manual match holds, from a 409 `statement_matched`. */
export interface HeldMatch {
  entryId: number | null;
  groupId: number | null;
  accountId: number;
  statementId: number;
  lineId: number;
  /** The applied reconciliation action that holds the match; null when none can be found. */
  actionId: number | null;
}

export interface StatementMatched {
  matches: HeldMatch[];
  /** How many other lines an automatic match holds (they are not freed while a manual one stands). */
  alsoAutomatic: number;
}

/** A 409 `statement_matched` → the manual matches in the way, else null. */
export function parseStatementMatched(err: unknown): StatementMatched | null {
  const body = codedJson(err, STATEMENT_MATCHED_CODE) as Record<string, unknown> | null;
  if (!body || typeof body !== 'object' || !Array.isArray(body['matches']) || body['matches'].length === 0 || !isCount(body['also_automatic'])) {
    return null;
  }
  const matches: HeldMatch[] = [];
  for (const raw of body['matches'] as Record<string, unknown>[]) {
    if (
      !raw || !isIdOrNull(raw['entry_id']) || !isIdOrNull(raw['group_id']) || !isId(raw['account_id']) ||
      !isId(raw['statement_id']) || !isId(raw['line_id']) || !isIdOrNull(raw['action_id'])
    ) {
      return null;
    }
    matches.push({
      entryId: raw['entry_id'], groupId: raw['group_id'], accountId: raw['account_id'],
      statementId: raw['statement_id'], lineId: raw['line_id'], actionId: raw['action_id'],
    });
  }
  return { matches, alsoAutomatic: body['also_automatic'] };
}

// ---- what can be merged ---------------------------------------------------------------------------------------------

/** The entry dates of one merge lie at most this many days apart (the server's `MERGE_SPAN_DAYS`). */
export const MERGE_SPAN_DAYS = 7;
/** A merge holds 2 to 50 records (the server's `MAX_SPLIT_MEMBERS`). */
export const MERGE_MAX = 50;

const MERGE_KINDS: readonly EntryKind[] = ['expense', 'income', 'receivable', 'payable'];

/**
 * Whether the server would take this record into a merge, as far as its own fields say: a top-level 支出 / 收入 /
 * 應收 / 應付 row in no group, no transfer leg, not written by a schedule, not locked before the cutover. The server
 * decides; this only keeps rows it is sure to refuse out of the picker.
 */
export function mergeable(entry: LedgerEntry): boolean {
  return (
    MERGE_KINDS.includes(entry.kind) && entry.group === null && entry.parent_entry_id === null &&
    entry.transfer_group_id === null && !entry.locked && !entry.schedule && entry.source !== 'schedule'
  );
}

/**
 * The picker's rows for `anchor`: the other mergeable records in its currency within `MERGE_SPAN_DAYS` of its date,
 * nearest date first, then the anchor's own account first, then newest id first.
 */
export function mergeCandidates(anchor: LedgerEntry, items: readonly LedgerEntry[]): LedgerEntry[] {
  const distance = (entry: LedgerEntry): number => Math.abs(daysBetween(anchor.entry_date, entry.entry_date));
  return items
    .filter(entry => entry.id !== anchor.id && entry.currency === anchor.currency && mergeable(entry) && distance(entry) <= MERGE_SPAN_DAYS)
    .sort(
      (a, b) =>
        distance(a) - distance(b) ||
        Number(b.account_id === anchor.account_id) - Number(a.account_id === anchor.account_id) ||
        b.id - a.id,
    );
}

/** Days between the earliest and the latest of these dates (0 for one date). */
export function spanDays(dates: readonly string[]): number {
  const sorted = [...dates].sort();
  return sorted.length < 2 ? 0 : daysBetween(sorted[0], sorted[sorted.length - 1]);
}

export const MERGE_SPAN_TEXT = `選的記錄日期相差超過 ${MERGE_SPAN_DAYS} 天，不能合併成一組。`;

const SETTLEMENT_REASONS: readonly string[] = ['settlement_line', 'dividend_line', 'dividend_twin'];

/** A 409 `settlement_matched` → the matches the portfolio feed stands behind (each with its `reason`), else null. */
export function parseSettlementMatched(err: unknown): { matches: (HeldMatch & { reason: string })[] } | null {
  const body = codedJson(err, SETTLEMENT_MATCHED_CODE) as Record<string, unknown> | null;
  if (!body || typeof body !== 'object' || !Array.isArray(body['matches']) || body['matches'].length === 0) {
    return null;
  }
  const matches: (HeldMatch & { reason: string })[] = [];
  for (const raw of body['matches'] as Record<string, unknown>[]) {
    const reason = raw?.['reason'];
    if (
      !raw || !isIdOrNull(raw['entry_id']) || !isIdOrNull(raw['group_id']) || !isId(raw['account_id']) ||
      !isId(raw['statement_id']) || !isId(raw['line_id']) || typeof reason !== 'string' || !SETTLEMENT_REASONS.includes(reason)
    ) {
      return null;
    }
    matches.push({
      entryId: raw['entry_id'], groupId: raw['group_id'], accountId: raw['account_id'],
      statementId: raw['statement_id'], lineId: raw['line_id'], actionId: null, reason,
    });
  }
  return { matches };
}

// ---- the confirm dialog ---------------------------------------------------------------------------------------------

export interface MatchRowView {
  lineId: number;
  /** `帳單日 2026/12/05`. */
  statement: string;
  /** `入帳日 2026/11/28 · 對到 2 筆記錄與 1 筆手續費`. */
  sub: string;
  amount: string;
  /** Text marks (never colour alone): 整組對一行, 會回到收件匣, 會被當成整組金額, 帳單已確認, 不在帳單期間內. */
  marks: string[];
}

export interface MatchPreviewView {
  title: string;
  body: string;
  rows: MatchRowView[];
  /** The fixed sentences, in order. */
  notes: string[];
}

export const REMATCH_NOTE = '重新配對的結果可能和現在不同。';
export const BACK_TO_INBOX_NOTE = '帳單印成一行的群組，分開後那一行會回到收件匣。';
const NO_GROUP_HINT_TAIL = '收件匣可能不會提示「併入拆帳」；如果這個商家有自動記帳規則，下次對帳可能會再記一筆。';

/**
 * What one statement line is matched to, when that is more than one ledger row: records first, then the fee and the
 * discount children the line covers too, each named only when there is one. `對到 2 筆記錄`,
 * `對到 2 筆記錄與 1 筆手續費`, `對到 2 筆記錄、1 筆手續費與 1 筆折扣`. Null for a line matched to a single row.
 */
export function matchedRowsText(match: Pick<MatchPreviewItem, 'records' | 'fees' | 'discounts'>): string | null {
  if (match.records + match.fees + match.discounts < 2) {
    return null;
  }
  const parts = [
    match.records > 0 ? `${match.records} 筆記錄` : null,
    match.fees > 0 ? `${match.fees} 筆手續費` : null,
    match.discounts > 0 ? `${match.discounts} 筆折扣` : null,
  ].filter((part): part is string => part !== null);
  const last = parts.pop();
  return `對到 ${parts.length > 0 ? `${parts.join('、')}與 ` : ''}${last}`;
}

/** The confirm dialog's text for the matches a merge / release frees: one row per statement line and the fixed sentences. */
export function matchPreviewView(preview: MatchPreview, action: GroupAction): MatchPreviewView {
  const verb = VERB[action];
  const notes = [REMATCH_NOTE];
  // Certain for the lines so marked; a line without the mark is promised nothing (the sentence above stays).
  if (action === 'merge' && preview.readsAsGroup > 0) {
    notes.push(
      `合併後的總額和帳單上 ${preview.readsAsGroup} 行的金額太接近，系統會把那一行當成整組的金額，不會再配回原本那一筆。` +
        '那一行會回到收件匣（只有銀行有），這幾筆記錄會列在只有帳本有；可以在收件匣手動把那一行對回原本那一筆。',
    );
  }
  if (preview.backToInbox > 0) {
    notes.push(BACK_TO_INBOX_NOTE);
  }
  if (preview.noGroupHint > 0) {
    const which = preview.count === 1 ? '這一行' : `其中 ${preview.noGroupHint} 行`;
    notes.push(`${which}${verb}後，${NO_GROUP_HINT_TAIL}`);
  }
  if (preview.confirmedStatements > 0) {
    notes.push(
      `其中 ${preview.confirmedStatements} 張帳單你已確認過。取消對應後帳單仍是「已確認」，但會標示「需重新檢查」；` +
        '下次對帳若配不回去，會再出現待處理項目。帳單金額與已繳狀態不變。',
    );
  }
  if (preview.outsidePeriod > 0) {
    notes.push(`有 ${preview.outsidePeriod} 筆對應的記錄不在該帳單的期間內。重新配對之前，這張或前一張帳單對帳時可能出現「差額」。`);
  }
  return {
    title: `要先取消 ${preview.count} 筆帳單對應`,
    body: `這些記錄已自動對到帳單。${verb}後會先取消下列對應，下次對帳時會重新嘗試配對。`,
    rows: preview.matches.map(match => ({
      lineId: match.lineId,
      statement: `帳單日 ${slashDate(match.statementDate)}`,
      sub: [`入帳日 ${slashDate(match.lineDate)}`, matchedRowsText(match)]
        .filter((part): part is string => part !== null)
        .join(' · '),
      amount: formatMoney(match.amount, match.currency, { sign: true }),
      marks: [
        match.groupLevel ? '整組對一行' : null,
        match.backToInbox ? '會回到收件匣' : null,
        match.readsAsGroup && action === 'merge' ? '會被當成整組金額' : null,
        match.statementConfirmed ? '帳單已確認' : null,
        match.outsidePeriod ? '不在帳單期間內' : null,
      ].filter((mark): mark is string => mark !== null),
    })),
    notes,
  };
}

/** `取消對應並合併` / `取消對應並分開`, or the plain verb when no match is freed. */
export function confirmLabel(action: GroupAction, releasesMatches: boolean): string {
  return releasesMatches ? `取消對應並${VERB[action]}` : VERB[action];
}

export const CANCEL_LABEL = '先不要';

/** Shown instead of figures when the server's preview cannot be read: nothing to confirm. */
export function previewFailedText(action: GroupAction): string {
  return `讀不到要取消的帳單對應，現在不能${VERB[action]}。請重新載入後再試。`;
}

export const RELEASE_PREVIEW_FAILED_TEXT = '讀不到分開的內容，現在不能分開。請稍後再試。';
export const NOT_REMERGEABLE_TEXT = '這個群組分開後不能用「合併」還原（幣別不同、日期相差超過 7 天，或超過 50 筆），所以不會有「復原」。';
export const PREVIEW_CHANGED_TEXT = '帳單對應剛剛有變動，還沒有寫入任何東西。請再看一次下面的內容。';
/** Over a release preview read again after a refused release: the group is still there, so nothing was written. */
export const PREVIEW_REREAD_TEXT = '這是重新讀取的內容，還沒有寫入任何東西。請再看一次再確認。';
/** Under a refused release: what was listed is withdrawn; a new confirmation needs a new read. */
export const RELEASE_REFUSED_NEXT_TEXT = '要再試，請按「重新讀取」，看過最新的內容後再確認。';
export const REREAD_LABEL = '重新讀取';
/** Under a refused confirmed merge: the listed matches are withdrawn; the owner starts again from the picks. */
/** A confirmed merge found no match in the way any more: nothing was written; 合併 now merges without a confirmation. */
export const MERGE_MATCHES_GONE_TEXT = '這些對應已經不在了，還沒有寫入任何東西。要合併，請再按一次「合併」。';
export const MERGE_REFUSED_NEXT_TEXT = '剛才列出的對應已經不算數。要再試，請再按一次「合併」；還有要取消的對應時會重新列出。';

/** `名稱「東京旅行」、商家「成田機場」`: what one member takes from the group. */
export function fillText(fields: readonly string[], group: { name: string | null; merchant: string | null }): string {
  return Object.keys(FILL_LABELS)
    .filter(field => fields.includes(field))
    .map(field => {
      const value = field === 'name' ? group.name : group.merchant;
      return value ? `${FILL_LABELS[field]}「${value}」` : FILL_LABELS[field];
    })
    .join('、');
}

/** The head of the list of members a release fills; what is filled stays on the record afterwards. */
export function fillHead(count: number): string {
  return `這 ${count} 筆記錄沒有自己的名稱／商家，分開後會補上群組的，之後不會自動清掉：`;
}

// ---- refusals -------------------------------------------------------------------------------------------------------

export interface ProblemLink {
  label: string;
  /** Router commands of the statement page. */
  commands: (string | number)[];
}

/** A refused merge / release in the owner's words, with the pages that help (the statements of a manual match). */
export interface GroupActionProblem {
  text: string;
  links: ProblemLink[];
}

const NOT_MERGEABLE: Record<string, string> = {
  child: '手續費或折扣這類附帶記錄不能合併；請改選它所屬的那筆記錄。',
  transfer: '轉帳的記錄不能合併。',
  kind: '回饋、利息、手續費、退款、餘額調整這類系統記錄不能合併。',
  scheduled: '排程產生的記錄不能合併。',
  currency: '幣別不同的記錄不能合併成一組。',
  date_span: '這些記錄的日期相差超過 7 天，不能合併成一組。',
};

const NOT_RELEASABLE: Record<string, string> = {
  child: '這個群組裡有附帶記錄（手續費或折扣），不能分開。',
  transfer: '這個群組裡有轉帳的記錄，不能分開。',
  kind: '這個群組裡有回饋、利息、手續費、退款或餘額調整這類系統記錄，不能分開。',
};

function statementLinks(matches: readonly HeldMatch[]): ProblemLink[] {
  const seen = new Map<string, ProblemLink>();
  for (const match of matches) {
    const key = `${match.accountId}:${match.statementId}`;
    if (!seen.has(key)) {
      seen.set(key, { label: '', commands: ['/accounting/accounts', match.accountId, 'statements', match.statementId] });
    }
  }
  const links = [...seen.values()];
  links.forEach((link, index) => (link.label = links.length > 1 ? `查看帳單 ${index + 1}` : '查看帳單'));
  return links;
}

/**
 * The owner's sentence for a failed merge / release. `nameOf` names a record the refusal points at (the picker's
 * rows, the group's members); without a name the sentence stands alone. Codes this file does not know, a 403, a 422
 * and network failures fall through to the app's usual line (`writeErrorMessage`).
 */
export function groupActionProblem(
  err: unknown,
  action: GroupAction,
  nameOf: (entryId: number) => string | null = () => null,
): GroupActionProblem {
  const verb = VERB[action];
  const plain = (text: string): GroupActionProblem => ({ text, links: [] });
  if (err instanceof HttpErrorResponse && err.status === 404) {
    return plain(action === 'merge' ? '選的記錄有一筆已經不存在；請重新載入後再選。' : '這個群組已經不存在；請重新載入。');
  }
  // Both routes are the owner's: any token but the app's own is refused before anything is read.
  if (err instanceof HttpErrorResponse && err.status === 403) {
    return plain(`目前的權限不能${verb}記錄。`);
  }
  const conflict = conflictCode(err);
  if (conflict === null) {
    return plain(writeErrorMessage(err));
  }
  const named = (text: string): string => {
    const id = /\bentry (\d+)\b/.exec(conflict.rest)?.[1];
    const name = id ? nameOf(Number(id)) : null;
    return name ? `${text}（「${name}」）` : text;
  };
  switch (conflict.code) {
    case MATCHES_UNCONFIRMED_CODE:
      return plain(previewFailedText(action));
    case STATEMENT_MATCHED_CODE: {
      const held = parseStatementMatched(err);
      if (held === null) {
        return plain(`這些記錄的帳單對應是手動處理的，要先撤銷才能${verb}。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。`);
      }
      const parts: string[] = [];
      if (held.matches.some(match => match.actionId !== null)) {
        parts.push('這筆記錄的帳單對應是手動處理的，要先撤銷。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。');
      }
      if (held.matches.some(match => match.actionId === null)) {
        parts.push(`這筆記錄的帳單對應是手動處理的，但找不到可以撤銷的那一筆處理，所以不能${verb}。`);
      }
      if (held.alsoAutomatic > 0) {
        parts.push(`另外有 ${held.alsoAutomatic} 筆自動對應；手動的那筆撤銷之後再試，會先列出要取消的對應。`);
      }
      return { text: parts.join(''), links: statementLinks(held.matches) };
    }
    case SETTLEMENT_MATCHED_CODE: {
      // One sentence for every reason (settlement line, dividend line, the owner's twin of a booked dividend).
      const held = parseSettlementMatched(err);
      return {
        text: `這些記錄對到的是證券交割或股利。${verb}後，系統下次對帳可能會自己再記一筆，或刪掉已記的股利，所以這裡不能${verb}。`,
        links: held ? statementLinks(held.matches) : [],
      };
    }
    case INVOICE_LINKED_CODE:
      return plain('這組記錄連著一張電子發票。請先在記錄頁的發票卡片按「解除連結」，或改連到其中一筆，再分開。');
    case 'already_grouped':
      return plain(named('選的記錄裡有一筆已經在別的群組裡；請重新載入後再選。'));
    case 'not_mergeable': {
      const reason = conflict.rest.split(':', 1)[0].trim();
      return plain(Object.hasOwn(NOT_MERGEABLE, reason) ? named(NOT_MERGEABLE[reason]) : '這些記錄不能合併成一組。');
    }
    case 'not_releasable': {
      const reason = conflict.rest.split(':', 1)[0].trim();
      return plain(Object.hasOwn(NOT_RELEASABLE, reason) ? named(NOT_RELEASABLE[reason]) : '這個群組不能分開。');
    }
    case 'group_scheduled':
      return plain('排程產生的群組不能分開；要改請到排程。');
    case 'retry':
      // A merge is always refused back to the rows, where 合併 is the next press; a refused release says its own
      // next step (重新讀取), because the dialog no longer offers the confirm it refused.
      return plain(action === 'merge' ? '記錄或帳單對應剛剛有變動，沒有寫入任何東西。請再按一次合併。' : '記錄或帳單對應剛剛有變動，沒有寫入任何東西。');
    default:
      // locked_until_cutover, import_running and the codes of other routes keep the app's wording
      return plain(writeErrorMessage(err));
  }
}

// ---- after the write ------------------------------------------------------------------------------------------------

/** The distinct statements of the freed matches, in first-seen order (each is reconciled once). */
export function releasedStatements(released: readonly ReleasedMatch[]): { accountId: number; statementId: number }[] {
  const seen = new Map<number, { accountId: number; statementId: number }>();
  for (const match of released) {
    if (!seen.has(match.statement_id)) {
      seen.set(match.statement_id, { accountId: match.account_id, statementId: match.statement_id });
    }
  }
  return [...seen.values()];
}

/** How many statement lines were freed (a line matched to two records of a group is one line). */
export function releasedLineCount(released: readonly ReleasedMatch[]): number {
  return new Set(released.map(match => match.line_id)).size;
}

export type ReconcileState = { state: 'none' } | { state: 'running' } | { state: 'done'; total: number; failed: number };

/** What happened to the freed matches: how many, and whether their statements were reconciled again. */
export function releasedLine(count: number, reconcile: ReconcileState): string | null {
  if (count === 0) {
    return null;
  }
  const head = `已取消 ${count} 筆對應`;
  if (reconcile.state === 'running') {
    return `${head}，正在重新對帳…`;
  }
  if (reconcile.state === 'done' && reconcile.failed === 0) {
    return `${head}，相關的 ${reconcile.total} 張帳單已經重新對過；配對結果可能和原本不同，請到收件匣確認。`;
  }
  if (reconcile.state === 'done') {
    return `${head}，但有 ${reconcile.failed} 張帳單沒有重新對過；下次對帳時會重新嘗試配對。`;
  }
  return `${head}，下次對帳時會重新嘗試配對。`;
}

/** `復原只會把群組拆開，帳單對應要等下次對帳。` after a merge; `…合回去…` after a release. */
export function undoScopeLine(action: GroupAction): string {
  return `復原只會把群組${action === 'merge' ? '拆開' : '合回去'}，帳單對應要等下次對帳。`;
}

/** The members a release filled, by the labels the page had for them: `這 2 筆原本沒有…：午餐（名稱、商家）、…`. */
export function filledLine(filled: SplitReleaseResult['filled'], labelOf: (entryId: number) => string): string | null {
  const rows = filled.filter(item => item.fields.some(field => Object.hasOwn(FILL_LABELS, field)));
  if (rows.length === 0) {
    return null;
  }
  const parts = rows.map(item => {
    const fields = Object.keys(FILL_LABELS).filter(field => item.fields.includes(field)).map(field => FILL_LABELS[field]);
    return `${labelOf(item.entry_id)}（${fields.join('、')}）`;
  });
  return `這 ${rows.length} 筆原本沒有自己的名稱或商家，已補上群組的：${parts.join('、')}。`;
}

/** The toast after an undo that the server refused. */
export function undoFailedText(err: unknown, undone: GroupAction): string {
  // The undo of a merge is a release, and the other way round.
  const reverse: GroupAction = undone === 'merge' ? 'release' : 'merge';
  if (isMatchesUnconfirmed(err)) {
    return reverse === 'release'
      ? '復原沒成功：這些記錄又對到帳單了。請到群組頁按「分開」，會先列出要取消的對應。'
      : '復原沒成功：這些記錄又對到帳單了。請到其中一筆的記錄頁按「與其他記錄合併」，會先列出要取消的對應。';
  }
  return `復原沒成功：${groupActionProblem(err, reverse).text}`;
}
