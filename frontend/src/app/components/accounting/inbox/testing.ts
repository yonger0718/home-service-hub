import { InboxCard, buildCards } from './inbox-view';
import {
  InboxAccount,
  InboxApplyOut,
  InboxCandidate,
  InboxCounts,
  InboxGroup,
  InboxGroupCandidate,
  InboxGroupMember,
  InboxItem,
  InboxOut,
} from './inbox.model';
import { EinvoiceTarget, InboxEinvoice } from './einvoice.model';

/** Synthetic inbox DTOs for specs: a bank_only 全家 line by default; pass only what the test is about. */
export function makeItem(overrides: Partial<InboxItem> = {}): InboxItem {
  return {
    case_id: 1,
    case_version: 1,
    kind: 'line_unmatched',
    status: 'open',
    question: 'bank_only',
    folded: false,
    group_key: null,
    statement: { id: 10, period_end: '2026-09-30' },
    line: {
      id: 5,
      date: '2026-09-03',
      merchant: '全家便利商店',
      amount: '-120.0000',
      line_kind: 'purchase',
    },
    entry: null,
    candidates: [],
    proposal: null,
    actions: ['record', 'match_candidate', 'dismiss'],
    rule_hint: {
      merchant_pattern: '全家便利商店',
      line_kind: 'purchase',
      flow_sign: '-',
      amount: '120.0000',
      default_category_id: null,
    },
    ...overrides,
  };
}

export function makeInboxAccount(overrides: Partial<InboxAccount> = {}): InboxAccount {
  return { id: 1, name: '玉山', currency: 'TWD', is_credit: false, items: [], ...overrides };
}

export function makeInbox(accounts: InboxAccount[], counts: Partial<InboxCounts> = {}): InboxOut {
  return {
    generated_at: '2026-10-22T00:00:00Z',
    counts: {
      ask: 0,
      ask_items: 0,
      proposed: 0,
      balance_gap: 0,
      settlement: 0,
      dividend: 0,
      other: 0,
      einvoice_ask: 0,
      ...counts,
    },
    accounts,
    einvoices: [],
  };
}

/** The first ask card the panel would build from these items (a merged card when they share a group_key). */
export function makeCard(items: InboxItem[], account: Partial<InboxAccount> = {}): InboxCard {
  return buildCards([makeInboxAccount({ ...account, items })]).ask[0];
}

/** An `/inbox/apply` answer where every listed case applied. */
export function applied(...caseIds: number[]): InboxApplyOut {
  return {
    results: caseIds.map((case_id) => ({
      case_id,
      status: 'applied',
      action_id: 900 + case_id,
      code: null,
    })),
    rule_id: null,
    rule_error: null,
  };
}

/** Text content with whitespace collapsed. */
export function text(node: Element | null | undefined): string {
  return node?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
}

/** The button in `scope` whose text is exactly `label`. */
export function button(scope: Element, label: string): HTMLButtonElement {
  return Array.from(scope.querySelectorAll<HTMLButtonElement>('button')).find(
    (node) => text(node) === label,
  )!;
}

/** A tile of an `app-category-picker` grid by its name (the text after its icon). */
export function categoryTile(scope: Element, name: string): HTMLButtonElement {
  return Array.from(scope.querySelectorAll<HTMLButtonElement>('app-category-picker .cat')).find(
    (node) => node.lastChild?.textContent?.trim() === name,
  )!;
}

/** A candidate of an inbox e-invoice (fictional): an entry of −120 on 2026-10-05 in 測試銀行. */
export function makeEinvoiceTarget(overrides: Partial<EinvoiceTarget> = {}): EinvoiceTarget {
  return { kind: 'entry', id: 501, account_name: '測試銀行', date: '2026-10-05', amount: '-120', currency: 'TWD',
    category: '餐飲', name: '測試午餐', ...overrides };
}

/** An inbox e-invoice (fictional): ambiguous, 測試商店 $120 on 2026-10-05, one item, no candidates. */
export function makeEinvoice(overrides: Partial<InboxEinvoice> = {}): InboxEinvoice {
  return { id: 1, number: 'AB00000001', issue_date: '2026-10-05', seller_name: '測試商店', seller_tax_id: '00000001',
    total_amount: '120', status_raw: '開立', state: 'ambiguous', items: [{ name: '測試品項', subtotal: '120' }],
    candidates: [], offer_mute: false, ...overrides };
}

/** A member of a 併入拆帳 set (fictional): −$300 晚餐 on 2026-09-08, no original amount. */
export function makeGroupMember(overrides: Partial<InboxGroupMember> = {}): InboxGroupMember {
  return { id: 70, date: '2026-09-08', title: '晚餐', amount: '-300.0000', original_amount: null,
    original_currency: null, ...overrides };
}

/** One listed set; `entry_ids` follow the members. */
export function makeGroupSet(
  members: InboxGroupMember[],
  overrides: Partial<InboxGroupCandidate> = {},
): InboxGroupCandidate {
  return { entry_ids: members.map((m) => m.id), reason: 'group_sum', residual: '0', members, ...overrides };
}

/** The `group` field of a hinted item. */
export function makeGroup(candidates: InboxGroupCandidate[], truncated = false): InboxGroup {
  return { candidates, truncated };
}

/** A line_unmatched item that lists `candidates` (no rule hint, no group key, as the API sends it). */
export function makeGroupItem(candidates: InboxGroupCandidate[], overrides: Partial<InboxItem> = {}): InboxItem {
  return makeItem({
    line: { id: 5, date: '2026-09-08', merchant: '測試餐廳', amount: '-580.0000', line_kind: 'purchase' },
    actions: ['match_candidate', 'dismiss'],
    rule_hint: null,
    group: makeGroup(candidates),
    ...overrides,
  });
}

/** A member of a foreign group whose difference is still open (fictional): 車票 JPY 3,000 at −US$19.17 in split 900. */
export function makeGroupAdjustCandidate(overrides: Partial<InboxCandidate> = {}): InboxCandidate {
  return { entry_id: 70, date: '2026-09-08', title: '車票', amount: '-19.1700', reason: 'foreign', residual: '-0.0600',
    date_distance: null, group_id: 900, original_amount: '-3000.0000', original_currency: 'JPY', ...overrides };
}

/**
 * The foreign group's amount_differs after 併入拆帳, as the API sends it (fictional): the line −US$38.40 (JPY 6,000), no
 * entry, the members 70 車票 and 71 代墊車票 as candidates with the difference −0.06, and the case action 改金額….
 */
export function makeGroupAdjustItem(overrides: Partial<InboxItem> = {}): InboxItem {
  return makeItem({
    kind: 'amount_delta',
    question: 'amount_differs',
    line: { id: 5, date: '2026-09-08', merchant: 'YAMANEKO RAIL', amount: '-38.4000', line_kind: 'purchase' },
    candidates: [makeGroupAdjustCandidate(), makeGroupAdjustCandidate({ entry_id: 71, title: '代墊車票' })],
    actions: ['adjust_amount', 'match_candidate', 'dismiss'],
    rule_hint: null,
    ...overrides,
  });
}
