import type { LedgerAccount, LedgerEntry } from '../../models/accounting.model';
import { formatMoney, formatNumber } from './format';

/**
 * #509: a MOZE-era reward row is a `reward` entry MOZE booked for a purchase under a rule (no accrual). The API
 * never removes a purchase's link to such a rule while the row exists (409 `moze_reward_booked`), and deletes the
 * row only after the owner saw the server's preview (`GET /entries/{id}/moze-reward-delete-preview`, a route that
 * cannot delete) and confirmed with `DELETE /entries/{id}?moze_reward=true`.
 */

/** `EntryDetailOut.moze_rewards` and the items of a 409 `moze_reward_booked`: the reward row and its rule. */
export interface MozeRewardRef {
  entry_id: number;
  rule_id: number;
}

/** One row the confirmed delete removes: the reward row first (`role` `entry`), then any child deleted with it. */
export interface MozeDeleteRow {
  id: number;
  role: string;
  kind: string;
  name: string | null;
  amount: string;
  currency: string;
  account_id: number;
  account_name: string;
  entry_date: string;
}

/** The body of `GET /entries/{id}/moze-reward-delete-preview`: what the confirmed delete removes, as the server reads it. */
export interface MozeDeletePreview {
  count: number;
  rows: MozeDeleteRow[];
  purchase: { id: number; name: string | null; merchant: string | null; amount: string; currency: string; entry_date: string };
  rule: { id: number; name: string };
  /** The purchase's link to `rule` goes with the row. */
  unlink: boolean;
  /** The purchase is linked to `rule` at all. */
  linked: boolean;
  /** Other MOZE-era rows of the same purchase and rule: the link stays until the last one is deleted. */
  others_remaining: number;
  group: { id: number; kind: string; members_left: number } | null;
  /** A child sits on another account than the reward row: the confirming call also sends `cascade=true` (#390). */
  cascade: boolean;
}

/** A reward figure in its unit: `(value, account id, account name, currency) => text`. */
export type RewardFigure = (value: string, accountId: number, accountName: string, currency: string) => string;

export const MOZE_BOOKED_CODE = 'moze_reward_booked';
export const FIRST_REWARD_UNCONFIRMED_CODE = 'first_reward_unconfirmed';

/** The rules area's line once a rule is added beside a rule MOZE already booked (the add is allowed). */
export const MOZE_ADD_BESIDE_HINT = '這筆消費已有 MOZE 入帳的回饋，新加的規則會另外再算一筆。';
/** The delete dialog when the server's preview could not be read: nothing to confirm. */
export const MOZE_PREVIEW_FAILED_TEXT = '讀不到這筆回饋的刪除內容，現在不能刪除。請稍後再試。';

/** One actual new source accrual (ordinary split members may carry "0"; MOZE candidates are always nonzero). */
export interface FirstRewardItem {
  entry_id?: number;
  /** Zero-based submitted member position, or the new refund role; mutually exclusive with entry_id. */
  request_key?: string;
  entry_date?: string;
  entry_name?: string | null;
  rule_id: number;
  rule_name: string;
  window_start: string;
  window_end: string;
  amount: string;
}

export interface FirstRewardAdjustment extends Omit<FirstRewardItem, 'amount' | 'request_key' | 'entry_date' | 'entry_name'> {
  entry_id: number;
  accrual_id: number;
  before: string;
  after: string;
}

export interface FirstRewardPreview {
  first_reward_token: string;
  new_items: FirstRewardItem[];
  adjustments: FirstRewardAdjustment[];
  total: string;
}

/** Read the JSON detail of #585; reject incomplete rows and inconsistent net totals. */
export function parseFirstRewardUnconfirmed(err: unknown): FirstRewardPreview | null {
  const body = codedJson(err, FIRST_REWARD_UNCONFIRMED_CODE) as Partial<FirstRewardPreview> | null;
  if (!body || !Array.isArray(body.new_items) || !body.new_items.length ||
      !Array.isArray(body.adjustments) || !isText(body.first_reward_token) || !isDecimal(body.total)) {
    return null;
  }
  const validRow = (row: FirstRewardItem | FirstRewardAdjustment): boolean =>
    !!row && isId(row.rule_id) && isText(row.rule_name) &&
    isDate(row.window_start) && isDate(row.window_end) && row.window_start <= row.window_end;
  const validIdentity = (row: FirstRewardItem): boolean => {
    if ('accrual_id' in row) {
      return false;
    }
    if (isId(row.entry_id)) {
      return row.request_key === undefined;
    }
    return row.entry_id === undefined && typeof row.request_key === 'string' &&
      /^(members\.(0|[1-9]\d*)|refund)$/.test(row.request_key) && isDate(row.entry_date) &&
      (row.entry_name === null || typeof row.entry_name === 'string');
  };
  if (body.new_items.some(row => !validRow(row) || !validIdentity(row) || !isDecimal(row.amount)) ||
      body.new_items.every(row => sumDecimals([row.amount]) === '0.0000') ||
      body.adjustments.some(row => !validRow(row) || !isId(row.entry_id) || 'request_key' in row || !isId(row.accrual_id) ||
        !isDecimal(row.before) || !isDecimal(row.after) || sumDecimals([row.before]) === sumDecimals([row.after]))) {
    return null;
  }
  const identities = body.new_items.map(row => `${row.entry_id ?? row.request_key}/${row.rule_id}/${row.window_start}`);
  if (new Set(identities).size !== identities.length) {
    return null;
  }
  const deltas = body.adjustments.flatMap(row => [row.after, row.before.startsWith('-') ? row.before.slice(1) : `-${row.before}`]);
  if (sumDecimals([...body.new_items.map(row => row.amount), ...deltas]) !== sumDecimals([body.total])) {
    return null;
  }
  return { new_items: body.new_items, adjustments: body.adjustments, total: body.total, first_reward_token: body.first_reward_token };
}

export interface FirstRewardConfirmParts {
  heading: string;
  newHeading: string;
  newLines: string[];
  adjustmentsHeading: string;
  adjustmentLines: string[];
  emptyAdjustments: string;
  netLine: string;
}

/** Structured lines shared by the confirmation dialog and plain-text preview formatting. */
export function firstRewardConfirmParts(preview: FirstRewardPreview): FirstRewardConfirmParts {
  const rowLabel = (row: FirstRewardItem | FirstRewardAdjustment): string => {
    const item = row as FirstRewardItem;
    const role = item.request_key === 'refund' ? '新增退款' : `新增第 ${Number(item.request_key?.split('.')[1]) + 1} 項`;
    const source = row.entry_id !== undefined ? `記錄 #${row.entry_id}` :
      `${role}（${item.entry_date}）${item.entry_name ? `「${item.entry_name}」` : ''}`;
    return `${source}・${row.rule_name}（#${row.rule_id}，${row.window_start}～${row.window_end}）`;
  };
  return {
    heading: '這筆消費已有 MOZE 匯入的回饋，確定要記錄這次引擎回饋嗎？',
    newHeading: '新增回饋',
    newLines: preview.new_items.map(row => `${rowLabel(row)}：${row.amount}`),
    adjustmentsHeading: '既有回饋調整',
    adjustmentLines: preview.adjustments.map(row => `${rowLabel(row)}：${row.before} → ${row.after}`),
    emptyAdjustments: '無',
    netLine: `淨變動：${preview.total}`,
  };
}

/** Shared by entry, split, and transfer saves in the entry form's confirmation dialog. */
export function firstRewardConfirmText(preview: FirstRewardPreview): string {
  const parts = firstRewardConfirmParts(preview);
  return [
    parts.heading,
    parts.newHeading,
    ...parts.newLines,
    parts.adjustmentsHeading,
    ...(parts.adjustmentLines.length ? parts.adjustmentLines : [parts.emptyAdjustments]),
    parts.netLine,
  ].join('\n');
}

/** `<code>: <json>` of a 409 body (shared_lib `message`, or a string `detail`) → the parsed JSON, else null. */
export function codedJson(err: unknown, code: string): unknown {
  const e = err as { status?: number; error?: { message?: unknown; detail?: unknown } | null } | null;
  if (!e || e.status !== 409) {
    return null;
  }
  const text = e.error?.message ?? e.error?.detail;
  const prefix = `${code}: `;
  if (typeof text !== 'string' || !text.startsWith(prefix)) {
    return null;
  }
  try {
    return JSON.parse(text.slice(prefix.length)) as unknown;
  } catch {
    return null;
  }
}

/** A server decimal: digits with at most four decimals (the ledger's scale), no padding, sign optional. */
const DECIMAL = /^(-?)(\d+)(?:\.(\d{1,4}))?$/;
export const isId = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value > 0;
export const isDecimal = (value: unknown): value is string => typeof value === 'string' && DECIMAL.test(value);
export const isDate = (value: unknown): value is string => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value);
export const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isNullableText = (value: unknown): value is string | null => value === null || typeof value === 'string';

/** A 409 `moze_reward_booked: {"rewards": [{"entry_id", "rule_id"}, …]}` → the rows in the way; anything else → null. */
export function parseMozeBooked(err: unknown): MozeRewardRef[] | null {
  const body = codedJson(err, MOZE_BOOKED_CODE) as { rewards?: unknown } | null;
  const rewards = body?.rewards;
  if (!Array.isArray(rewards) || rewards.length === 0) {
    return null;
  }
  const refs: MozeRewardRef[] = [];
  for (const item of rewards as { entry_id?: unknown; rule_id?: unknown }[]) {
    if (!isId(item?.entry_id) || !isId(item?.rule_id)) {
      return null;
    }
    refs.push({ entry_id: item.entry_id, rule_id: item.rule_id });
  }
  return refs;
}

function deleteRow(value: unknown): MozeDeleteRow | null {
  const row = value as Partial<Record<keyof MozeDeleteRow, unknown>> | null;
  if (
    !row || !isId(row.id) || !isText(row.role) || !isText(row.kind) || !isNullableText(row.name) ||
    !isDecimal(row.amount) || !isText(row.currency) || !isId(row.account_id) || !isText(row.account_name) ||
    !isDate(row.entry_date)
  ) {
    return null;
  }
  return {
    id: row.id, role: row.role, kind: row.kind, name: row.name, amount: row.amount, currency: row.currency,
    account_id: row.account_id, account_name: row.account_name, entry_date: row.entry_date,
  };
}

/**
 * The answer of the preview route for the reward row `rewardId` → the preview, or null when it does not hold
 * together. It must: carry every field with its type; have `count` equal to the number of rows; start with the
 * row asked about, as `role` `entry` and `kind` `reward`; list only `child` rows after it (another top-level row
 * is never deleted with a MOZE-era reward); and carry amounts of at most four decimals, so that every row's
 * amount enters the total the dialog shows. A dialog never shows figures from a preview that fails this.
 */
export function parseMozeDeletePreview(answer: unknown, rewardId: number): MozeDeletePreview | null {
  const body = answer as Partial<Record<keyof MozeDeletePreview, unknown>> | null;
  if (!body || typeof body !== 'object' || !Array.isArray(body.rows)) {
    return null;
  }
  const rows: MozeDeleteRow[] = [];
  for (const item of body.rows) {
    const row = deleteRow(item);
    if (row === null) {
      return null;
    }
    rows.push(row);
  }
  const purchase = body.purchase as Partial<MozeDeletePreview['purchase']> | null | undefined;
  const rule = body.rule as Partial<MozeDeletePreview['rule']> | null | undefined;
  const group = body.group as Partial<NonNullable<MozeDeletePreview['group']>> | null | undefined;
  if (
    rows.length === 0 || body.count !== rows.length ||
    rows[0].id !== rewardId || rows[0].role !== 'entry' || rows[0].kind !== 'reward' ||
    rows.slice(1).some(row => row.role !== 'child' || row.id === rewardId) ||
    sumDecimals(rows.map(row => row.amount)) === null ||
    !purchase || !isId(purchase.id) || !isNullableText(purchase.name) || !isNullableText(purchase.merchant) ||
    !isDecimal(purchase.amount) || !isText(purchase.currency) || !isDate(purchase.entry_date) ||
    !rule || !isId(rule.id) || !isText(rule.name) ||
    typeof body.unlink !== 'boolean' || typeof body.linked !== 'boolean' || typeof body.cascade !== 'boolean' ||
    typeof body.others_remaining !== 'number' || !Number.isInteger(body.others_remaining) || body.others_remaining < 0 ||
    group === undefined ||
    (group !== null && (!isId(group.id) || !isText(group.kind) ||
      typeof group.members_left !== 'number' || !Number.isInteger(group.members_left) || group.members_left < 0))
  ) {
    return null;
  }
  return {
    count: rows.length,
    rows,
    purchase: {
      id: purchase.id, name: purchase.name, merchant: purchase.merchant, amount: purchase.amount,
      currency: purchase.currency, entry_date: purchase.entry_date,
    },
    rule: { id: rule.id, name: rule.name },
    unlink: body.unlink,
    linked: body.linked,
    others_remaining: body.others_remaining,
    group: group === null ? null : { id: group.id as number, kind: group.kind as string, members_left: group.members_left as number },
    cascade: body.cascade,
  };
}

/**
 * Exact sum of server decimals (up to four places) as a decimal text; no `Number` round-trip. Null when a value
 * is no such decimal: a total that left a row out is never shown.
 */
export function sumDecimals(values: readonly string[]): string | null {
  let total = 0n;
  for (const value of values) {
    const match = DECIMAL.exec(value);
    if (!match) {
      return null;
    }
    const units = BigInt(match[2]) * 10000n + BigInt((match[3] ?? '').padEnd(4, '0'));
    total += match[1] === '-' ? -units : units;
  }
  const sign = total < 0n ? '-' : '';
  const abs = total < 0n ? -total : total;
  return `${sign}${abs / 10000n}.${(abs % 10000n).toString().padStart(4, '0')}`;
}

/**
 * A reward figure in its unit, as the entry detail's 回饋 cards show it (#294): money when the reward account is a
 * card or a 1 點 = 1 元 account (or is not among the loaded accounts), else the number followed by the account's
 * name (points and miles accounts carry TWD as currency but are no money).
 */
export function rewardFigure(accounts: readonly LedgerAccount[]): RewardFigure {
  return (value, accountId, accountName, currency) => {
    const account = accounts.find(candidate => candidate.id === accountId);
    if (account === undefined || account.is_credit || account.cash_equivalent === true) {
      return formatMoney(value, currency);
    }
    return `${formatNumber(value, currency)} ${accountName}`;
  };
}

/**
 * `2 筆，共 350 測試點數`; one total per reward account, joined by `、` (figures in different units never add up).
 * The count alone when an amount is no server decimal.
 */
export function countAndTotal(
  rows: readonly Pick<LedgerEntry, 'amount' | 'currency' | 'account_id' | 'account_name'>[],
  figure: RewardFigure,
): string {
  const byAccount = new Map<number, { name: string; currency: string; amounts: string[] }>();
  for (const row of rows) {
    const slot = byAccount.get(row.account_id) ?? { name: row.account_name, currency: row.currency, amounts: [] };
    slot.amounts.push(row.amount);
    byAccount.set(row.account_id, slot);
  }
  const totals: string[] = [];
  for (const [id, slot] of byAccount) {
    const sum = sumDecimals(slot.amounts);
    if (sum === null) {
      return `${rows.length} 筆`;  // an amount that cannot be added: the count alone, never a partial total
    }
    totals.push(figure(sum, id, slot.name, slot.currency));
  }
  return `${rows.length} 筆，共 ${totals.join('、')}`;
}

/**
 * The rules area's line once the draft no longer carries a rule MOZE booked a reward under: which rules are held,
 * how many rewards and their total, and that the save will be refused. Shown before any save is tried.
 */
export function mozeHeldText(
  refs: readonly MozeRewardRef[],
  rewards: readonly LedgerEntry[],
  rules: readonly { id: number; name: string }[],
  figure: RewardFigure,
): string {
  const known = refs
    .map(ref => rewards.find(reward => reward.id === ref.entry_id))
    .filter((reward): reward is LedgerEntry => reward !== undefined);
  const names = [...new Set(refs.map(ref => rules.find(candidate => candidate.id === ref.rule_id)?.name ?? '原本的規則'))];
  const head = known.length === refs.length ? countAndTotal(known, figure) : `${refs.length} 筆`;
  return `${names.map(name => `「${name}」`).join('')}在 MOZE 已經入帳回饋（${head}），取消後無法儲存；要換規則，請先刪除那筆回饋記錄。`;
}

/**
 * The owner's line for a refused rule change: how many MOZE rewards stand in the way and their total, then each
 * with its rule. Ids come from the 409; names and amounts from the reward rows the page already loaded
 * (`EntryDetail.rewards`). A row the page does not have is counted and named by its rule only.
 */
export function mozeBookedText(
  refs: readonly MozeRewardRef[],
  rewards: readonly LedgerEntry[],
  rules: readonly { id: number; name: string }[],
  figure: RewardFigure,
): string {
  const known = refs
    .map(ref => rewards.find(reward => reward.id === ref.entry_id))
    .filter((reward): reward is LedgerEntry => reward !== undefined);
  const parts = refs.map(ref => {
    const rule = rules.find(candidate => candidate.id === ref.rule_id)?.name ?? '原本的規則';
    const reward = rewards.find(candidate => candidate.id === ref.entry_id);
    return reward ? `${rule} ${figure(reward.amount, reward.account_id, reward.account_name, reward.currency)}` : rule;
  });
  const head = known.length === refs.length ? countAndTotal(known, figure) : `${refs.length} 筆`;
  return `這筆消費在 MOZE 已經入帳回饋 ${head}（${parts.join('、')}）。要換規則，請先到這筆消費的明細，從回饋卡片打開那筆回饋記錄並刪除。`;
}
