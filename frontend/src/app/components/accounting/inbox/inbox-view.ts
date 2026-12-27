import { HttpErrorResponse } from '@angular/common/http';

import { slashDate } from '../dates';
import { formatMagnitude, formatMoney } from '../format';
import { actionErrorMessage, apiErrorText, splitApiCode } from '../statements/statement-view';
import {
  InboxAccount,
  InboxButton,
  InboxCandidate,
  InboxGroupCandidate,
  InboxItem,
  InboxItemAction,
  InboxLearn,
  InboxQuestion,
  InboxRuleHint,
} from './inbox.model';

/** One row of the inbox: a single case, or the unfolded cases that share a `group_key`. */
export interface InboxCard {
  key: string;
  question: InboxQuestion;
  account: InboxAccount;
  items: InboxItem[];
  actions: InboxButton[];
  rule_hint: InboxRuleHint | null;
  /** True when "以後都這樣" can be offered: a rule hint exists and one of the card's buttons is a `learnableAnswer` (spec §6.1). */
  learnable: boolean;
}

export interface InboxCards {
  ask: InboxCard[];
  proposed: InboxCard[];
  balanceGap: InboxCard[];
  settlement: InboxCard[];
  dividend: InboxCard[];
  other: InboxCard[];
}

export const AMOUNT_ANY_LABEL = '金額不同也算';

/** Policy proposal actions as the card names them; an unknown action shows its raw name. */
const PROPOSAL_ACTION_LABELS: Record<string, string> = {
  match: '對到已記的',
  create_entry: '記一筆',
  create_system_entry: '系統記錄',
  adjust_amount: '改成銀行的數',
  book_settlement: '入帳交割款',
  book_dividend: '入帳股利',
  group_entries: '併入拆帳',
};

/**
 * One 併入拆帳 set: a `group_foreign` set 「車票 3,000 + 代墊車票 3,000 = JPY 6,000」 by the members' original amounts (no
 * sign: the line says the direction; whole units for JPY and TWD, two decimals otherwise: 「= USD 18.50」), a
 * `group_sum` set 「晚餐 $300 + 代墊晚餐 $280 = $580」 by their amounts in `currency`, whatever originals its members
 * carry.
 */
export function groupSetLabel(set: InboxGroupCandidate, currency: string): string {
  const foreign = set.reason === 'group_foreign';
  const money = (value: number) => formatMoney(Math.abs(value), currency);
  const magnitude = (m: InboxGroupCandidate['members'][number]) =>
    foreign ? formatMagnitude(m.original_amount, m.original_currency) : money(Number(m.amount));
  const parts = set.members.map((m) => `${m.title} ${magnitude(m)}`).join(' + ');
  const sum = set.members.reduce((total, m) => total + Math.abs(Number(foreign ? m.original_amount : m.amount)), 0);
  const original = set.members[0].original_currency;
  return `${parts} = ${foreign ? `${original} ${formatMagnitude(sum, original)}` : money(sum)}`;
}

/** The proposed set of a pending `group_entries` proposal, as the item lists it; null when the item does not list it. */
function proposedSet(item: InboxItem): InboxGroupCandidate | null {
  const ids = item.proposal?.params['entry_ids'];
  if (item.proposal?.action !== 'group_entries' || !Array.isArray(ids)) {
    return null;
  }
  const sorted = (list: readonly unknown[]) => [...(list as number[])].sort((a, b) => a - b).join();
  const key = sorted(ids);
  return item.group?.candidates.find((c) => sorted(c.entry_ids) === key) ?? null;
}

/**
 * The members of a foreign group's difference (after 併入拆帳): an amount_differs item listing the case action
 * `adjust_amount`, no single entry, and candidates that are all members of a split (the server lists the members the
 * case counts). Empty for every other item. One member alone is never the line, so 對到… never offers them.
 */
export function groupAdjustMembers(item: InboxItem): InboxCandidate[] {
  const group =
    item.question === 'amount_differs' &&
    item.actions.includes('adjust_amount') &&
    item.entry === null &&
    item.candidates.length > 0 &&
    item.candidates.every((candidate) => candidate.group_id != null);
  return group ? item.candidates : [];
}

export function proposalLabel(action: string | undefined): string {
  return action ? (PROPOSAL_ACTION_LABELS[action] ?? action) : '';
}

/** The dividend family (#264): a `dividend` case waits for the receipt; the ambiguous and mismatch shapes are answered on the statement page or in the portfolio. */
function dividendText(kind: string): string {
  switch (kind) {
    case 'ambiguous':
      return '多筆股利收據可能是它 — 到對帳單頁選';
    case 'line_unmatched':
      return '股利金額與證券收據不符 — 查證券端手續費，或忽略';
    default:
      return '股利入帳，等證券連動';
  }
}

export const INBOX_ERRORS: Record<string, string> = {
  stale_case: '對象已變，重新整理',
  candidate_changed: '對象已變，重新整理',
  case_closed: '已經處理過了',
  not_offered: '這個答案已不適用',
  not_conserved: '金額對不上，不能直接對',
  protected: '這筆是轉帳／交割，不能改金額',
  owner_may_record: '你已經記過了',
  historical_statement: '舊對帳單不能改',
  locked_until_cutover: 'cutover 後才能改',
  rule_pattern_mismatch: '這幾筆描述不同，不能一起學',
  rule_pattern_empty: '描述只有數字，不能學',
  not_learnable: '這種答案不能學',
  no_line: '這筆已不在對帳單上',
  case_moved: '對象已變，重新整理',
  entry_claimed: '這筆記錄已對到別行',
  entry_in_group: '這筆是分期或回饋群組的成員，不能直接對',
  accrual_not_estimated: '這筆回饋已變動，請重新整理',
  line_outside_period: '這筆入帳日不在本期帳單內',
};

/** The fallback for a failure whose text is not a business code (a type name, a sentence). */
export const INBOX_GENERIC_ERROR = '沒成功，請重新整理再試';

/** A business code: lower-case words joined by `_`. */
const CODE_PATTERN = /^[a-z_]+$/;

/** Registry action names (the 已處理 list) in the owner's words; an unknown name is shown as is (`actionLabel`). */
export const ACTION_LABELS: Record<string, string> = {
  create_entry: '記為新記錄',
  match: '對到記錄',
  adjust_amount: '改成銀行的數',
  adjust_transfer: '照帳單改轉帳',
  pair_transfer: '配成轉帳',
  defer_next_period: '等下期',
  dismiss: '忽略',
  anchor_opening: '對齊銀行期初',
  create_system_entry: '系統記錄',
  backfill_entry: '系統補記',
  replace_stand_in: '取代系統記錄',
  accept_early_reward: '接受提早入帳',
  revert: '撤銷',
};

export function actionLabel(action: string): string {
  return ACTION_LABELS[action] ?? action;
}

/**
 * Whether this answer to this question may become an owner rule — the server's `learnable()` pair rule
 * (`inbox_service.py`): bank_only + 記為／忽略, amount_differs + 改成銀行的數. Anything else is a 422 `not_learnable`.
 */
export function learnableAnswer(question: InboxQuestion, button: InboxItemAction): button is InboxButton {
  return (
    (question === 'bank_only' && (button === 'record' || button === 'dismiss')) ||
    (question === 'amount_differs' && button === 'accept_bank_amount')
  );
}

/**
 * The `learn` of an apply request (spec §6.1 / §7.2): null when 以後都這樣 is unticked; else the line's amount is kept
 * unless 金額不同也算 is ticked — and never for 改成銀行的數, whose rule has no amount.
 */
export function inboxLearn(ticked: boolean, amountAny: boolean, button: InboxButton): InboxLearn {
  return ticked ? { amount_exact: button === 'accept_bank_amount' ? false : !amountAny } : null;
}

/** An inbox button, not the case action `adjust_amount` an item may also list (posted by the review flow only). */
export function isInboxButton(action: InboxItemAction): action is InboxButton {
  return action !== 'adjust_amount';
}

function makeCard(account: InboxAccount, key: string, first: InboxItem): InboxCard {
  // A merged card takes actions and rule_hint from its first member: the server groups only same-question items
  // that share a group_key.
  return {
    key,
    question: first.question,
    account,
    items: [first],
    actions: first.actions.filter(isInboxButton),
    rule_hint: first.rule_hint,
    learnable: first.rule_hint !== null && first.actions.some((a) => learnableAnswer(first.question, a)),
  };
}

/** Unfolded items merge by `group_key` within an account; everything else is one card each. Order is preserved. */
export function buildCards(accounts: InboxAccount[]): InboxCards {
  const out: InboxCards = { ask: [], proposed: [], balanceGap: [], settlement: [], dividend: [], other: [] };
  for (const account of accounts) {
    const grouped = new Map<string, InboxCard>();
    for (const item of account.items) {
      const merge = !item.folded && item.group_key !== null;
      const existing = merge ? grouped.get(item.group_key as string) : undefined;
      if (existing) {
        existing.items.push(item);
        continue;
      }
      const card = makeCard(account, merge ? (item.group_key as string) : `case:${item.case_id}`, item);
      if (merge) {
        grouped.set(item.group_key as string, card);
      }
      bucket(out, item.question).push(card);
    }
  }
  return out;
}

/** True for a question the owner must answer (the 待處理 bucket): not proposed / balance_gap / settlement / dividend / other. */
export function isAskQuestion(question: InboxQuestion): boolean {
  switch (question) {
    case 'proposed':
    case 'balance_gap':
    case 'settlement':
    case 'dividend':
    case 'other':
      return false;
    default:
      return true;
  }
}

function bucket(cards: InboxCards, question: InboxQuestion): InboxCard[] {
  if (isAskQuestion(question)) return cards.ask;
  switch (question) {
    case 'proposed':
      return cards.proposed;
    case 'balance_gap':
      return cards.balanceGap;
    case 'settlement':
      return cards.settlement;
    case 'dividend':
      return cards.dividend;
    default:
      return cards.other;
  }
}

/** #392: 「title $amount」(等 N 筆) for the settlement entries the line may be part of; null when there are none
 *  (or an older API omits the field). */
function partOfText(item: InboxItem, currency: string): string | null {
  const partOf = item.part_of ?? [];
  if (!partOf.length) return null;
  const first = partOf[0];
  const more = partOf.length > 1 ? `等 ${partOf.length} 筆` : '';
  return `「${first.title} ${formatMoney(Math.abs(Number(first.amount)), currency)}」${more}`;
}

export function questionText(item: InboxItem, currency: string): string {
  switch (item.question) {
    case 'bank_only': {
      const partOf = partOfText(item, currency);
      if (partOf === null) return '銀行有、你沒記';
      // #392: recording the line would book it twice; the owner re-records the entry per transfer instead.
      const as = Number(item.line?.amount ?? 0) < 0 ? '支出' : '收入';
      return `可能是${partOf}的一部分 — 先把那筆改成分筆，別直接記為${as}`;
    }
    case 'transfer':
      return '轉帳／繳費，你沒記 — 在時間軸記一筆轉帳，或對到已記的';
    case 'ledger_only':
      return '你記了，銀行沒有';
    case 'amount_differs': {
      const bank = Number(item.line?.amount ?? 0);
      const members = groupAdjustMembers(item); // a foreign group: the line against the members' sum
      const entry = members.length
        ? members.reduce((sum, member) => sum + Number(member.amount), 0)
        : Number((item.entry ?? item.candidates[0])?.amount ?? 0);
      return `銀行 ${formatMoney(bank, currency)}，你記 ${formatMoney(entry, currency)}（差 ${formatMoney(Math.abs(bank - entry), currency)}）`;
    }
    case 'date_differs': {
      const entryDate = (item.entry ?? item.candidates[0])?.date;
      return `你記 ${entryDate ? shortSlash(entryDate) : ''}，銀行 ${item.line ? shortSlash(item.line.date) : ''} 扣`;
    }
    case 'ambiguous':
      return `有 ${item.candidates.length} 筆可能是它`;
    case 'other':
      // A bank-early reward card carries its own question (how to fix the rule or accept the credit).
      return item.note || `需要在 API 處理（案件 #${item.case_id}）`;
    case 'balance_gap':
      return '期初差額';
    case 'settlement':
      return '交割款，等證券連動';
    case 'dividend':
      return dividendText(item.kind);
    case 'proposed': {
      const set = proposedSet(item);
      const text = `系統有提議：${proposalLabel(item.proposal?.action)}${set ? `（${groupSetLabel(set, currency)}）` : ''}`;
      const partOf = partOfText(item, currency); // the server sends it only for a proposal that records the line
      return partOf === null ? text : `${text} — 可能是${partOf}的一部分，套用會重複記`;
    }
  }
}

/** `2026-10-02` → `10/2` (M/D, no zero padding). */
function shortSlash(iso: string): string {
  const [, month, day] = slashDate(iso).split('/');
  return `${Number(month)}/${Number(day)}`;
}

export function cardTitle(card: InboxCard, currency: string): string {
  const first = card.items[0];
  const base = first.line
    ? `${slashDate(first.line.date)} ${first.line.merchant} ${formatMoney(first.line.amount, currency, { sign: true })}`
    : first.entry
      ? `${slashDate(first.entry.date)} ${first.entry.title} ${formatMoney(first.entry.amount, currency, { sign: true })}`
      : `案件 #${first.case_id}`;
  return card.items.length > 1 ? `${base} ×${card.items.length} 筆` : base;
}

export function lineKind(item: InboxItem): 'expense' | 'income' {
  return Number(item.line?.amount ?? 0) < 0 ? 'expense' : 'income';
}

export function buttonLabel(button: InboxButton, item: InboxItem, currency: string): string {
  switch (button) {
    case 'record':
      return lineKind(item) === 'expense' ? '記為支出…' : '記為收入…';
    case 'match_candidate':
      return item.question === 'date_differs' && item.line ? `對到 ${shortSlash(item.line.date)} 那行` : '已記在別處，對到…';
    case 'accept_bank_amount':
      return `改成銀行的 ${formatMoney(item.line?.amount, currency, { sign: true })}`;
    case 'defer':
      return '等下期';
    case 'dismiss':
      return ['amount_differs', 'date_differs', 'ambiguous'].includes(item.question) ? '不是同一筆' : '忽略';
    case 'anchor':
      return '對齊銀行期初';
    case 'accept_early':
      return '接受提早入帳';
    case 'record_reward':
      return '記成另一筆回饋';
    case 'apply_proposal':
      return '套用';
    case 'reject_proposal':
      return '退回';
  }
}

export function learnLabel(hint: InboxRuleHint, _button: InboxButton): string {
  return `以後「${hint.merchant_pattern}」都這樣`;
}

export function recordAnswer(kind: 'expense' | 'income', categoryName: string): string {
  return `${kind === 'expense' ? '記為支出' : '記為收入'} ${categoryName}`;
}

export function matchAnswer(title: string): string {
  return `對到 ${title}`;
}

/** A business code, or an `HttpErrorResponse` carrying one (409 text, 422 `detail[].msg`), in the owner's words. */
export function inboxErrorMessage(codeOrErr: string | null | unknown): string {
  if (typeof codeOrErr === 'string') {
    return INBOX_ERRORS[codeOrErr] ?? (CODE_PATTERN.test(codeOrErr) ? '沒成功：' + codeOrErr : INBOX_GENERIC_ERROR);
  }
  const text = apiErrorText(codeOrErr);
  if (text) {
    const known = INBOX_ERRORS[splitApiCode(text).code];
    if (known) {
      return known;
    }
  } else if (codeOrErr instanceof HttpErrorResponse) {
    const detail = (codeOrErr.error as { detail?: unknown } | null)?.detail;
    if (Array.isArray(detail)) {
      for (const item of detail as { msg?: unknown }[]) {
        const msg = typeof item?.msg === 'string' ? item.msg : '';
        const code = Object.keys(INBOX_ERRORS).find((key) => msg.includes(key));
        if (code) {
          return INBOX_ERRORS[code];
        }
      }
    }
  }
  return actionErrorMessage(codeOrErr);
}
