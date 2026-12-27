import { HttpErrorResponse } from '@angular/common/http';
import { describe, expect, it } from 'vitest';

import { formatMoney } from '../../accounting/format';
import { questionText } from '../../accounting/inbox/inbox-view';
import {
  InboxCandidate,
  InboxEntry,
  InboxPeerCandidate,
  InboxTransfer,
  InboxTransferLeg,
  ReconciliationAction,
} from '../../accounting/inbox/inbox.model';
import {
  makeGroupAdjustItem,
  makeGroupItem,
  makeGroupMember,
  makeGroupSet,
  makeInboxAccount,
  makeItem as baseItem,
} from '../../accounting/inbox/testing';
import { InboxItem } from '../../accounting/inbox/inbox.model';
import {
  compareRows,
  adjustEntries,
  flowActions,
  flowAnswerLabel,
  flowCard,
  flowChip,
  flowEntry,
  flowError,
  flowGroupSets,
  flowExcluded,
  flowHeadline,
  flowLearnScope,
  flowLearnable,
  flowNote,
  adjustTransferToast,
  flowPartOf,
  groupAnswerLabel,
  groupSetLabel,
  isCaseAction,
  legRowLabel,
  peerRowLabel,
  transferLeg,
  transferLegs,
} from './recon-flow-view';

const entry = (over: Partial<InboxEntry> = {}): InboxEntry => ({
  id: 7,
  date: '2026-09-20',
  title: '測試咖啡',
  amount: '-2066.0000',
  account_id: 1,
  ...over,
});
const line = (date: string, amount: string, merchant = '測試咖啡') => ({
  id: 5,
  date,
  merchant,
  amount,
  line_kind: 'purchase',
});
/** `makeItem` with a fictional merchant (its default is a real store name). */
const makeItem = (over: Partial<InboxItem> = {}): InboxItem =>
  baseItem({
    line: { id: 5, date: '2026-09-03', merchant: '測試便利店', amount: '-120.0000', line_kind: 'purchase' },
    rule_hint: {
      merchant_pattern: '測試便利店',
      line_kind: 'purchase',
      flow_sign: '-',
      amount: '120.0000',
      default_category_id: null,
    },
    ...over,
  });
const candidate = (over: Partial<InboxCandidate> = {}): InboxCandidate => ({
  entry_id: 9,
  date: '2026-09-20',
  title: '測試咖啡',
  amount: '-2066.0000',
  reason: null,
  residual: null,
  date_distance: null,
  ...over,
});

describe('recon-flow-view', () => {
  it('bank_only chip and headline', () => {
    const item = makeItem();
    expect(flowChip('bank_only')).toBe('銀行有，你沒記');
    expect(flowHeadline(item, 'TWD')).toBe(`測試便利店 ${formatMoney('-120', 'TWD', { sign: true })}`);
  });

  it('ledger_only chip and headline', () => {
    const item = makeItem({ question: 'ledger_only', line: null, entry: entry() });
    expect(flowChip('ledger_only')).toBe('你記了，銀行沒有');
    expect(flowHeadline(item, 'TWD')).toBe(`測試咖啡 ${formatMoney('-2066', 'TWD', { sign: true })}`);
  });

  it('amount_differs chip and headline, expense', () => {
    const item = makeItem({ question: 'amount_differs', line: line('2026-09-20', '-2096'), entry: entry() });
    expect(flowChip('amount_differs')).toBe('金額不同');
    expect(flowHeadline(item, 'TWD')).toBe(`銀行多扣了 ${formatMoney(30, 'TWD')}`);
    const less = makeItem({ question: 'amount_differs', line: line('2026-09-20', '-2000'), entry: entry() });
    expect(flowHeadline(less, 'TWD')).toBe(`銀行少扣了 ${formatMoney(66, 'TWD')}`);
  });

  it('amount_differs headline, income', () => {
    const more = makeItem({
      question: 'amount_differs',
      line: line('2026-09-20', '500'),
      entry: entry({ amount: '480' }),
    });
    expect(flowHeadline(more, 'TWD')).toBe(`銀行多入了 ${formatMoney(20, 'TWD')}`);
    const less = makeItem({
      question: 'amount_differs',
      line: line('2026-09-20', '500'),
      entry: entry({ amount: '520' }),
    });
    expect(flowHeadline(less, 'TWD')).toBe(`銀行少入了 ${formatMoney(20, 'TWD')}`);
  });

  it('date_differs chip and headline', () => {
    expect(flowChip('date_differs')).toBe('日期不同');
    const late = makeItem({ question: 'date_differs', line: line('2026-09-28', '-2066'), entry: entry() });
    expect(flowHeadline(late, 'TWD')).toBe('同一筆，晚了 8 天入帳');
    const early = makeItem({ question: 'date_differs', line: line('2026-09-18', '-2066'), entry: entry() });
    expect(flowHeadline(early, 'TWD')).toBe('同一筆，早了 2 天入帳');
    const missing = makeItem({ question: 'date_differs', line: null, entry: entry() });
    expect(flowHeadline(missing, 'TWD')).toBe('同一筆，日期不同');
  });

  it('amount_differs without a line, without an entry, or with equal amounts: 金額不同', () => {
    const noLine = makeItem({ question: 'amount_differs', line: null, entry: entry() });
    expect(flowHeadline(noLine, 'TWD')).toBe('金額不同');
    const noEntry = makeItem({ question: 'amount_differs', line: line('2026-09-20', '-2096'), entry: null });
    expect(flowHeadline(noEntry, 'TWD')).toBe('金額不同');
    const equal = makeItem({
      question: 'amount_differs',
      line: line('2026-09-20', '-2066.00'),
      entry: entry({ amount: '-2066.0000' }),
    });
    expect(flowHeadline(equal, 'TWD')).toBe('金額不同');
  });

  it('date_differs: equal dates, entry only in candidates[0], no entry at all', () => {
    const same = makeItem({ question: 'date_differs', line: line('2026-09-20', '-2066'), entry: entry() });
    expect(flowHeadline(same, 'TWD')).toBe('同一筆，日期不同');
    const viaCandidate = makeItem({
      question: 'date_differs',
      line: line('2026-09-28', '-2066'),
      entry: null,
      candidates: [candidate()],
    });
    expect(flowHeadline(viaCandidate, 'TWD')).toBe('同一筆，晚了 8 天入帳');
    const none = makeItem({ question: 'date_differs', line: line('2026-09-28', '-2066'), entry: null });
    expect(flowHeadline(none, 'TWD')).toBe('同一筆，日期不同');
  });

  it('ledger_only without an entry falls back to the question text', () => {
    const item = makeItem({ question: 'ledger_only', line: null, entry: null });
    expect(flowHeadline(item, 'TWD')).toBe('你記了，銀行沒有');
  });

  it('headline money keeps its sign (literal)', () => {
    const item = makeItem({ question: 'ledger_only', line: null, entry: entry() });
    expect(flowHeadline(item, 'TWD')).toBe('測試咖啡 \u2212$2,066');
  });

  it('transfer and ambiguous', () => {
    expect(flowChip('transfer')).toBe('轉帳／繳費');
    expect(flowHeadline(makeItem({ question: 'transfer' }), 'TWD')).toBe('轉帳或繳費，你沒記');
    expect(flowChip('ambiguous')).toBe('多筆可能');
    const item = makeItem({ question: 'ambiguous', candidates: [candidate(), candidate({ entry_id: 10 })] });
    expect(flowHeadline(item, 'TWD')).toBe('有 2 筆可能是它');
  });

  it('flowEntry falls back to the first candidate for amount_differs', () => {
    const item = makeItem({ question: 'amount_differs', candidates: [candidate()] });
    expect(flowEntry(item)).toEqual({ id: 9, date: '2026-09-20', title: '測試咖啡', amount: '-2066.0000' });
    expect(flowEntry(makeItem())).toBeNull();
    expect(flowEntry(makeItem({ question: 'amount_differs', entry: entry() }))?.id).toBe(7);
  });

  it('compareRows for bank_only has the ledger side missing', () => {
    const rows = compareRows(makeItem(), 'TWD');
    expect(rows.map((r) => r.label)).toEqual(['日期', '商家', '金額']);
    expect(rows.every((r) => r.ledgerMissing && !r.bankMissing && !r.differs)).toBe(true);
    expect(rows[1].ledger).toBe('沒有對應記錄');
    expect(rows[0].ledger).toBe('—');
    expect(rows[1].bank).toBe('測試便利店');
    expect(rows[0].bank).toBe('2026/09/03');
  });

  it('compareRows marks only 金額 as differing for amount_differs', () => {
    const item = makeItem({ question: 'amount_differs', line: line('2026-09-20', '-2096'), entry: entry() });
    const rows = compareRows(item, 'TWD');
    expect(rows.map((r) => r.differs)).toEqual([false, false, true]);
    expect(rows[2].bank).toBe(formatMoney('-2096', 'TWD', { sign: true }));
    expect(rows[2].ledger).toBe(formatMoney('-2066', 'TWD', { sign: true }));
  });

  it('compareRows compares amounts as numbers (-2066.00 equals -2066.0000)', () => {
    const item = makeItem({
      question: 'amount_differs',
      line: line('2026-09-20', '-2066.00'),
      entry: entry({ amount: '-2066.0000' }),
    });
    expect(compareRows(item, 'TWD')[2].differs).toBe(false);
  });

  it('compareRows marks 日期 for date_differs and handles a missing bank side', () => {
    const item = makeItem({ question: 'date_differs', line: line('2026-09-28', '-2066'), entry: entry() });
    expect(compareRows(item, 'TWD').map((r) => r.differs)).toEqual([true, false, false]);
    const ledgerOnly = makeItem({ question: 'ledger_only', line: null, entry: entry() });
    const rows = compareRows(ledgerOnly, 'TWD');
    expect(rows.every((r) => r.bankMissing && !r.ledgerMissing && !r.differs)).toBe(true);
    expect(rows[1].bank).toBe('沒有對應記錄');
  });

  it('flowNote', () => {
    const partOf = makeItem({ part_of: [entry({ amount: '-5000' })] });
    expect(flowNote(partOf, 'TWD')).toBe(questionText(partOf, 'TWD'));
    expect(flowNote(makeItem({ question: 'transfer' }), 'TWD')).toBe('已經記過的話，選「已記在別處，對到…」；還沒記就先略過。');
    expect(flowNote(makeItem({ note: '提早入帳' }), 'TWD')).toBe('提早入帳');
    expect(flowNote(makeItem(), 'TWD')).toBeNull();
  });

  it('flowLearnable and flowCard', () => {
    const plain = makeItem({ rule_hint: null });
    expect(flowLearnable(plain)).toBe(false);
    expect(flowLearnable(makeItem())).toBe(true);
    expect(flowLearnable(makeItem({ actions: ['defer'] }))).toBe(false);
    const account = makeInboxAccount();
    const card = flowCard(plain, account);
    expect(card.items).toEqual([plain]);
    expect(card.learnable).toBe(false);
    expect(card.key).toBe('1');
    expect(card.account).toBe(account);
    expect(flowCard(makeItem(), account).learnable).toBe(true);
  });

  const NO_PEER_HINT =
    '另一個帳戶還沒有對得上的那一筆（帳單可能還沒匯入）。已經記過的話選「已記在別處，對到…」；不然先略過，另一邊進來後再配。';
  const peer = (over: Partial<InboxPeerCandidate> = {}): InboxPeerCandidate => ({
    line_id: 31,
    statement_id: 12,
    account_name: '測試銀行',
    posted_date: '2026-09-04',
    amount: '1000.0000',
    ...over,
  });
  const transfer = (over: Partial<InboxTransfer> = {}): InboxTransfer => ({
    adjust_transfer: null,
    pair_transfer: null,
    ...over,
  });

  it('flowActions: the transfer and amount answers join the server order', () => {
    const leg = makeItem({
      question: 'amount_differs',
      actions: ['match_candidate', 'dismiss'],
      transfer: transfer({ adjust_transfer: { entry_id: 7, line_id: 5, candidate_entry_ids: [] } }),
    });
    expect(flowActions(leg)).toEqual(['adjust_transfer', 'match_candidate', 'dismiss']);

    const ambiguous = makeItem({
      question: 'ambiguous',
      actions: ['match_candidate', 'dismiss'],
      candidates: [
        candidate({ entry_id: 21 }),
        candidate({ entry_id: 22 }),
        candidate({ entry_id: 23 }),
      ],
      transfer: transfer({
        adjust_transfer: { entry_id: null, line_id: 5, candidate_entry_ids: [21, 22] },
      }),
    });
    // ambiguous: 對到… stays first (the primary answer), the transfer and amount answers follow it.
    expect(flowActions(ambiguous)).toEqual([
      'match_candidate',
      'adjust_transfer',
      'adjust_amount',
      'dismiss',
    ]);

    const paired = makeItem({
      question: 'transfer',
      actions: ['match_candidate', 'dismiss'],
      transfer: transfer({ pair_transfer: { peer_candidates: [peer()] } }),
    });
    expect(flowActions(paired)).toEqual(['pair_transfer', 'match_candidate', 'dismiss']);

    const lonely = makeItem({
      question: 'transfer',
      actions: ['match_candidate', 'dismiss'],
      transfer: transfer({ pair_transfer: { peer_candidates: [] } }),
    });
    expect(flowActions(lonely)).toEqual(['match_candidate', 'dismiss']);

    const allLegs = makeItem({
      question: 'ambiguous',
      actions: ['match_candidate', 'dismiss'],
      candidates: [candidate({ entry_id: 21 }), candidate({ entry_id: 22 })],
      transfer: transfer({
        adjust_transfer: { entry_id: null, line_id: 5, candidate_entry_ids: [21, 22] },
      }),
    });
    expect(flowActions(allLegs)).toEqual(['match_candidate', 'adjust_transfer', 'dismiss']);

    const old = makeItem({ question: 'transfer', actions: ['match_candidate', 'dismiss'] });
    expect(flowActions(old)).toBe(old.actions);
  });

  it('transferLegs and adjustEntries split the candidates', () => {
    const base = {
      question: 'ambiguous' as const,
      candidates: [
        candidate({ entry_id: 21 }),
        candidate({ entry_id: 22 }),
        candidate({ entry_id: 23 }),
      ],
    };
    const ambiguous = makeItem({
      ...base,
      transfer: transfer({
        adjust_transfer: { entry_id: null, line_id: 5, candidate_entry_ids: [21, 22] },
      }),
    });
    expect(transferLegs(ambiguous).map((c) => c.entry_id)).toEqual([21, 22]);
    expect(adjustEntries(ambiguous).map((c) => c.entry_id)).toEqual([23]);
    const known = makeItem({
      ...base,
      transfer: transfer({
        adjust_transfer: { entry_id: 21, line_id: 5, candidate_entry_ids: [] },
      }),
    });
    expect(transferLegs(known)).toEqual([]);
    expect(adjustEntries(makeItem({ ...base, question: 'amount_differs' }))).toEqual([]);
    expect(transferLegs(makeItem(base))).toEqual([]);
  });

  it('flowAnswerLabel: buttons as the inbox names them, case actions as the owner reads them', () => {
    const known = makeItem({
      transfer: transfer({ adjust_transfer: { entry_id: 7, line_id: 5, candidate_entry_ids: [] } }),
    });
    const unknown = makeItem({
      transfer: transfer({
        adjust_transfer: { entry_id: null, line_id: 5, candidate_entry_ids: [21] },
      }),
    });
    expect(flowAnswerLabel('adjust_transfer', known, 'TWD')).toBe('照帳單改這筆轉帳');
    expect(flowAnswerLabel('adjust_transfer', unknown, 'TWD')).toBe('照帳單改轉帳…');
    expect(flowAnswerLabel('pair_transfer', known, 'TWD')).toBe('配成轉帳…');
    expect(flowAnswerLabel('adjust_amount', known, 'TWD')).toBe('改金額…');
    expect(flowAnswerLabel('dismiss', makeItem(), 'TWD')).toBe('忽略');
    expect(isCaseAction('adjust_amount')).toBe(true);
    expect(isCaseAction('dismiss')).toBe(false);
  });

  it('flowNote: the transfer hint follows the peer candidates', () => {
    const none = makeItem({
      question: 'transfer',
      transfer: transfer({ pair_transfer: { peer_candidates: [] } }),
    });
    expect(flowNote(none, 'TWD')).toBe(NO_PEER_HINT);
    const some = makeItem({
      question: 'transfer',
      transfer: transfer({ pair_transfer: { peer_candidates: [peer()] } }),
    });
    expect(flowNote(some, 'TWD')).toBe('選「配成轉帳…」把兩個帳戶的這筆對起來。');
  });

  it('flowNote: a transfer question the API offers no pairing for keeps the plain hint (the peer may exist)', () => {
    const plain = '已經記過的話，選「已記在別處，對到…」；還沒記就先略過。';
    expect(flowNote(makeItem({ question: 'transfer', transfer: transfer({ pair_transfer: null }) }), 'TWD')).toBe(plain);
    expect(flowNote(makeItem({ question: 'transfer', transfer: null }), 'TWD')).toBe(plain);
  });

  it('flowNote: one transfer leg known says what 照帳單改這筆轉帳 changes, with the bank amount', () => {
    const leg = makeItem({
      question: 'amount_differs',
      line: line('2026-09-05', '-20000.0000', '測試轉出'),
      transfer: transfer({ adjust_transfer: { entry_id: 7, line_id: 5, candidate_entry_ids: [7] } }),
    });
    const sentence = '會同時改另一個帳戶的那一筆。兩邊金額都改成 $20,000；日期各自跟自己的帳單，另一邊沒有帳單就不動。';
    expect(flowNote(leg, 'TWD')).toBe(sentence);
    // The item's own note follows on a new line of the same box.
    expect(flowNote({ ...leg, note: '測試備註' }, 'TWD')).toBe(`${sentence}\n測試備註`);
    // Ambiguous (the leg is picked later): no sentence, the item note as before.
    const ambiguous = makeItem({
      question: 'ambiguous',
      line: line('2026-09-05', '-20000.0000', '測試轉出'),
      candidates: [candidate({ entry_id: 21 })],
      transfer: transfer({ adjust_transfer: { entry_id: null, line_id: 5, candidate_entry_ids: [21] } }),
    });
    expect(flowNote(ambiguous, 'TWD')).toBeNull();
  });

  it('peerRowLabel: 日期 from → to 金額, ordered by the peer amount sign', () => {
    // The peer line is money in: it went from this account to the peer.
    expect(peerRowLabel(peer({ amount: '19970.0000' }), '測試卡', 'TWD')).toBe('2026/09/04 測試卡 → 測試銀行 $19,970');
    // The peer line is money out: it came from the peer to this account.
    expect(peerRowLabel(peer({ amount: '-19970.0000' }), '測試卡', 'TWD')).toBe('2026/09/04 測試銀行 → 測試卡 $19,970');
  });

  it('flowError: dirty_disabled (pairing that needs a re-check the system has off) in plain words', () => {
    expect(flowError('dirty_disabled')).toEqual({ text: '沒成功：這筆轉帳現在不能自動配，先略過或到帳單頁處理', reload: false });
  });

  it('flowLearnScope counts the case answers among the step answers', () => {
    const leg = makeItem({
      question: 'bank_only',
      actions: ['record', 'dismiss'],
      transfer: transfer({ adjust_transfer: { entry_id: 7, line_id: 5, candidate_entry_ids: [] } }),
    });
    expect(flowLearnScope(leg, 'TWD')).toBe('只有「記為支出…」「忽略」會記住');
  });

  it('flowError: the transfer and amount refusals', () => {
    expect(flowError('peer_leg_claimed')).toEqual({
      text: '沒成功：另一個帳戶的那一筆已經配給別的轉帳了',
      reload: false,
    });
    expect(flowError('entry_out_of_scope')).toEqual({ text: '這一題的資料剛剛變了', reload: true });
    expect(flowError('fx_pair_required')).toEqual({
      text: '沒成功：缺少外幣金額資料，不能直接改',
      reload: false,
    });
    const invalid = new HttpErrorResponse({
      status: 422,
      error: { detail: [{ msg: 'bad body' }] },
    });
    expect(flowError(invalid)).toEqual({
      text: '沒成功：答案沒有送出去，請再試一次',
      reload: false,
    });
  });

  it('flowError: no plain sentence carries a code', () => {
    const codes = [
      'peer_leg_claimed',
      'peer_ambiguous',
      'not_standalone',
      'cross_currency',
      'peer_is_card',
      'kind_sign',
      'fx_pair_required',
      'has_settlements',
      'peer_not_live',
      'peer_statement_busy',
      'owner_deleted',
      'duplicate_effect',
      'wrong_account',
      'wrong_currency',
      'not_member',
      'foreign_zero',
      'not_found',
      'case_closed',
    ];
    for (const code of codes) {
      const out = flowError(code);
      expect(out.text, code).not.toBe('沒成功：答案沒有送出去，請再試一次');
      expect(out.text, code).not.toMatch(/[a-z_]{4,}/);
      expect(out.reload, code).toBe(false);
    }
    for (const code of [
      'line_claimed',
      'line_not_in_case',
      'line_not_printed',
      'peer_out_of_scope',
    ]) {
      expect(flowError(code).reload, code).toBe(true);
    }
  });

  it('flowActions: 記為… last on a part-of line, the server order otherwise', () => {
    const actions = ['record', 'match_candidate', 'dismiss'] as const;
    const partOf = makeItem({ actions: [...actions], part_of: [entry({ amount: '-5000' })], rule_hint: null });
    expect(flowPartOf(partOf)).toBe(true);
    expect(flowActions(partOf)).toEqual(['match_candidate', 'dismiss', 'record']);
    const plain = makeItem({ actions: [...actions] });
    expect(flowPartOf(plain)).toBe(false);
    expect(flowActions(plain)).toBe(plain.actions);
  });

  it('flowLearnScope names the answers that learn, as the buttons read', () => {
    expect(flowLearnScope(makeItem({ actions: ['record', 'match_candidate', 'dismiss'] }), 'TWD')).toBe(
      '只有「記為支出…」「忽略」會記住',
    );
    expect(flowLearnScope(makeItem({ actions: ['record', 'dismiss'] }), 'TWD')).toBe('「記為支出…」「忽略」都會記住');
    expect(flowLearnScope(makeItem({ actions: ['defer'] }), 'TWD')).toBeNull();
    expect(flowLearnScope(makeItem({ rule_hint: null }), 'TWD')).toBeNull();
  });

  it('flowExcluded: the compared entry of an amount question only', () => {
    const candidates = [
      { entry_id: 9, date: '2026-09-01', title: '測試', amount: '-10', reason: null, residual: null, date_distance: 0 },
    ];
    expect(flowExcluded(makeItem({ question: 'amount_differs', entry: entry() }))).toBe(entry().id);
    expect(flowExcluded(makeItem({ question: 'amount_differs', entry: null, candidates }))).toBe(9);
    expect(flowExcluded(makeItem({ question: 'date_differs', entry: entry() }))).toBeNull();
    expect(flowExcluded(makeItem({ question: 'bank_only' }))).toBeNull();
  });

  it('flowError: a changed question offers a reload; the rest is plain words, never a code', () => {
    for (const code of ['stale_case', 'candidate_changed', 'case_moved', 'not_offered']) {
      expect(flowError(code), code).toEqual({ text: '這一題的資料剛剛變了', reload: true });
    }
    expect(flowError('protected')).toEqual({ text: '沒成功：這筆是轉帳或交割款，不能改金額', reload: false });
    expect(flowError('brand_new_code')).toEqual({ text: '沒成功：答案沒有送出去，請再試一次', reload: false });
    expect(flowError(null).text).not.toMatch(/[a-z_]{4,}/);
    const conflict = new HttpErrorResponse({ status: 409, error: { message: 'stale_case: case 3' } });
    expect(flowError(conflict).reload).toBe(true);
    const invalid = new HttpErrorResponse({ status: 422, error: { detail: [{ msg: 'Value error, entry_claimed' }] } });
    expect(flowError(invalid).text).toBe('沒成功：這筆記錄已經對到別的行了');
    expect(flowError(new HttpErrorResponse({ status: 500 })).text).toBe('沒成功：答案沒有送出去，請再試一次');
  });

  describe('併入拆帳', () => {
    const jpySet = makeGroupSet(
      [
        makeGroupMember({ id: 70, title: '車票', amount: '-19.2000', original_amount: '3000', original_currency: 'JPY' }),
        makeGroupMember({ id: 71, title: '代墊車票', amount: '-19.2000', original_amount: '3000', original_currency: 'JPY' }),
      ],
      { reason: 'group_foreign', residual: '0.06' },
    );
    const plainSet = makeGroupSet([
      makeGroupMember({ id: 72, title: '晚餐', amount: '-300.0000' }),
      makeGroupMember({ id: 73, title: '代墊晚餐', amount: '-280.0000' }),
    ]);
    const tripleSet = makeGroupSet([
      makeGroupMember({ id: 74, title: '甲', amount: '-100.0000' }),
      makeGroupMember({ id: 75, title: '乙', amount: '-200.0000' }),
      makeGroupMember({ id: 76, title: '丙', amount: '-50.0000' }),
    ]);
    const oneSet = makeGroupItem([plainSet]);
    const twoSets = makeGroupItem([plainSet, tripleSet]);

    it('labels a foreign set by its original amounts and a plain set by its amounts', () => {
      expect(groupSetLabel(jpySet, 'USD')).toBe('車票 3,000 + 代墊車票 3,000 = JPY 6,000');
      expect(groupSetLabel(plainSet, 'TWD')).toBe('晚餐 $300 + 代墊晚餐 $280 = $580');
      expect(groupSetLabel(tripleSet, 'TWD')).toBe('甲 $100 + 乙 $200 + 丙 $50 = $350');
    });

    it('a set where one member has no original amount reads by the account amounts', () => {
      const mixed = makeGroupSet([
        makeGroupMember({ id: 77, title: '車票', amount: '-19.0000', original_amount: '3000', original_currency: 'JPY' }),
        makeGroupMember({ id: 78, title: '咖啡', amount: '-5.0000' }),
      ]);
      expect(groupSetLabel(mixed, 'TWD')).toBe('車票 $19 + 咖啡 $5 = $24');
    });

    it('leads with 併入拆帳 for one set and 併入拆帳… for several, and not on a proposed item', () => {
      expect(flowActions(oneSet)[0]).toBe('group_entries');
      expect(flowActions(oneSet)).toEqual(['group_entries', 'match_candidate', 'dismiss']);
      expect(flowAnswerLabel('group_entries', oneSet, 'TWD')).toBe('併入拆帳');
      expect(flowAnswerLabel('group_entries', twoSets, 'TWD')).toBe('併入拆帳…');
      expect(flowActions({ ...oneSet, question: 'proposed' })).not.toContain('group_entries');
      expect(flowActions({ ...oneSet, group: null })).not.toContain('group_entries');
      expect(flowActions({ ...oneSet, group: { candidates: [], truncated: false } })).not.toContain('group_entries');
      expect(isCaseAction('group_entries')).toBe(true);
      expect(flowGroupSets(twoSets)).toHaveLength(2);
    });

    it('does not repeat the answer when the server lists it too, and drops it when no set is listed', () => {
      const listed = { ...oneSet, actions: ['group_entries', 'match_candidate', 'dismiss'] } as unknown as InboxItem;
      expect(flowActions(listed)).toEqual(['group_entries', 'match_candidate', 'dismiss']);
      expect(flowActions({ ...listed, group: null })).toEqual(['match_candidate', 'dismiss']);
    });

    it('never offers 以後都這樣 for it', () => {
      expect(flowLearnable(oneSet)).toBe(false);
      expect(flowLearnScope(oneSet, 'TWD')).toBeNull();
    });

    it('names the one listed set in the note, and says nothing extra for several', () => {
      expect(flowNote(oneSet, 'TWD')).toBe('可併成拆帳：晚餐 $300 + 代墊晚餐 $280 = $580');
      expect(flowNote(twoSets, 'TWD')).toBeNull();
    });

    it('a pending proposal names the proposed set when the item lists it', () => {
      const proposal = (ids: number[]) => ({ id: 3, action: 'group_entries', params: { entry_ids: ids }, author: 'x', rationale: '' });
      const proposed = (ids: number[]) => ({ ...twoSets, question: 'proposed' as const, proposal: proposal(ids) });
      expect(flowHeadline(proposed([76, 75, 74]), 'TWD')).toBe(
        '系統有提議：併入拆帳（甲 $100 + 乙 $200 + 丙 $50 = $350）',
      );
      expect(flowHeadline(proposed([73, 72]), 'TWD')).toBe(
        '系統有提議：併入拆帳（晚餐 $300 + 代墊晚餐 $280 = $580）',
      );
      expect(flowHeadline(proposed([1, 2]), 'TWD')).toBe('系統有提議：併入拆帳');
    });

    it('candidate_changed on this answer says which things changed; not_groupable says why it is refused', () => {
      expect(flowError('candidate_changed', 'group_entries')).toEqual({ text: '這幾筆帳已經變動，請重新整理', reload: true });
      expect(flowError('candidate_changed', 'adjust_amount')).toEqual({ text: '這一題的資料剛剛變了', reload: true });
      expect(flowError('not_groupable')).toEqual({ text: '沒成功：這幾筆帳不能併成拆帳', reload: false });
      const refusal = new HttpErrorResponse({ status: 422, error: { detail: 'not_groupable: has_children' } });
      expect(flowError(refusal, 'group_entries')).toEqual({ text: '沒成功：這幾筆帳不能併成拆帳', reload: false });
    });
  });

  describe('併入拆帳 sets as the flow names them', () => {
    const jpy = (id: number, title: string, amount: string) =>
      makeGroupMember({ id, title, amount, original_amount: '-3000.0000', original_currency: 'JPY' });

    it('a group_sum set reads by the account amounts even when its members carry originals', () => {
      const twoCurrencies = makeGroupSet([
        jpy(80, '車票', '-19.0000'),
        makeGroupMember({ id: 81, title: '咖啡', amount: '-6.0000', original_amount: '-5.0000', original_currency: 'EUR' }),
      ]);
      expect(groupSetLabel(twoCurrencies, 'USD')).toBe('車票 US$19.00 + 咖啡 US$6.00 = US$25.00');
      const sameCurrency = makeGroupSet([jpy(82, '車票', '-19.0000'), jpy(83, '代墊車票', '-19.0000')]);
      expect(groupSetLabel(sameCurrency, 'USD')).toBe('車票 US$19.00 + 代墊車票 US$19.00 = US$38.00');
      expect(groupSetLabel({ ...sameCurrency, reason: 'group_foreign' }, 'USD')).toBe('車票 3,000 + 代墊車票 3,000 = JPY 6,000');
    });

    it('a group_foreign set in a currency with cents prints two decimals, also for round amounts', () => {
      const usd = (id: number, title: string, original: string) =>
        makeGroupMember({ id, title, amount: '-400.0000', original_amount: original, original_currency: 'USD' });
      const set = { ...makeGroupSet([usd(84, '車票', '-12.5000'), usd(85, '咖啡', '-6.0000')]), reason: 'group_foreign' as const };
      expect(groupSetLabel(set, 'TWD')).toBe('車票 12.50 + 咖啡 6.00 = USD 18.50');
    });

    it('a foreign set names the difference the grouping leaves; none when it is zero or the set sums', () => {
      const foreign = makeGroupSet([jpy(70, '車票', '-19.1700'), jpy(71, '代墊車票', '-19.1700')], {
        reason: 'group_foreign',
        residual: '-0.0600',
      });
      expect(groupAnswerLabel(foreign, 'USD')).toBe('車票 3,000 + 代墊車票 3,000 = JPY 6,000，差額 US$0.06');
      expect(groupAnswerLabel({ ...foreign, residual: '0.0000' }, 'USD')).toBe('車票 3,000 + 代墊車票 3,000 = JPY 6,000');
      const plain = makeGroupSet([makeGroupMember({ id: 72, title: '晚餐' }), makeGroupMember({ id: 73, title: '宵夜', amount: '-280.0000' })]);
      expect(groupAnswerLabel(plain, 'TWD')).toBe('晚餐 $300 + 宵夜 $280 = $580');
      expect(flowNote(makeGroupItem([foreign]), 'USD')).toBe('可併成拆帳：車票 3,000 + 代墊車票 3,000 = JPY 6,000，差額 US$0.06');
    });

    it('puts the members\' date (M/D) first when asked', () => {
      const plain = makeGroupSet([makeGroupMember({ id: 72, title: '晚餐', date: '2026-09-07' }), makeGroupMember({ id: 73, title: '宵夜', amount: '-280.0000', date: '2026-09-07' })]);
      expect(groupAnswerLabel(plain, 'TWD', true)).toBe('9/7 晚餐 $300 + 宵夜 $280 = $580');
    });
  });

  describe('a foreign group\'s difference (after 併入拆帳)', () => {
    const item = makeGroupAdjustItem();

    it('offers 改金額… over the members and compares no single entry', () => {
      expect(flowActions(item)).toEqual(['adjust_amount', 'match_candidate', 'dismiss']);
      expect(flowAnswerLabel('adjust_amount', item, 'USD')).toBe('改金額…');
      expect(adjustEntries(item).map((c) => c.entry_id)).toEqual([70, 71]);
      expect(flowEntry(item)).toBeNull();
      expect(flowExcluded(item)).toBeNull();
      expect(flowHeadline(item, 'USD')).toBe('金額不同');
    });

    it('an amount_differs item with a single entry is not one', () => {
      expect(adjustEntries(makeItem({ question: 'amount_differs', candidates: item.candidates, actions: ['match_candidate'] }))).toEqual([]);
    });
  });

  // ----- #433: the transfer answers name the accounts -----------------------------------------------------------

  const leg433 = (over: Partial<InboxTransferLeg> = {}): InboxTransferLeg => ({
    entry_id: 21,
    account_name: '測試銀行卡',
    counter_account_name: '測試銀行',
    direction: 'in',
    ...over,
  });

  it('legRowLabel: 日期 來源 → 目的 原金額 改成 銀行金額, amounts without a sign', () => {
    const c = candidate({ entry_id: 21, date: '2026-09-30', title: '測試轉帳 甲', amount: '19970.0000' });
    // An in leg on the card: the money came from the counter account.
    expect(legRowLabel(c, leg433(), '20000.0000', 'TWD')).toBe('2026/09/30 測試銀行 → 測試銀行卡 $19,970 改成 $20,000');
    // An out leg: from this leg's account to the counter.
    const out = candidate({ entry_id: 22, date: '2026-09-30', title: '測試轉帳 乙', amount: '-19950.0000' });
    expect(legRowLabel(out, leg433({ entry_id: 22, account_name: '測試銀行', counter_account_name: '測試銀行卡', direction: 'out' }), '-20000.0000', 'TWD'))
      .toBe('2026/09/30 測試銀行 → 測試銀行卡 $19,950 改成 $20,000');
    // The live card leg (AGENT-598 finding 1): account is the card, money out to the bank.
    const card = candidate({ entry_id: 23, date: '2026-09-30', title: '測試轉帳 丙', amount: '-19970.0000' });
    expect(legRowLabel(card, leg433({ entry_id: 23, direction: 'out' }), '-20000.0000', 'TWD'))
      .toBe('2026/09/30 測試銀行卡 → 測試銀行 $19,970 改成 $20,000');
    // No single other leg, or no leg data at all (an older payload): the title stands in for the accounts.
    expect(legRowLabel(c, leg433({ counter_account_name: null }), '20000.0000', 'TWD')).toBe('2026/09/30 測試轉帳 甲 $19,970 改成 $20,000');
    expect(legRowLabel(c, undefined, '20000.0000', 'TWD')).toBe('2026/09/30 測試轉帳 甲 $19,970 改成 $20,000');
  });

  it('transferLeg: the leg of an entry, if the payload carries it', () => {
    const adjust = { entry_id: null, line_id: 5, candidate_entry_ids: [21, 22] };
    const item = makeItem({ transfer: transfer({ adjust_transfer: { ...adjust, legs: [leg433(), leg433({ entry_id: 22 })] } }) });
    expect(transferLeg(item, 22)?.entry_id).toBe(22);
    expect(transferLeg(item, 99)).toBeUndefined();
    expect(transferLeg(makeItem({ transfer: transfer({ adjust_transfer: adjust }) }), 21)).toBeUndefined();
    expect(transferLeg(makeItem({ transfer: null }), 21)).toBeUndefined();
  });

  it('flowNote: one transfer leg known names the other account when the API knows it', () => {
    const named = makeItem({
      question: 'amount_differs',
      line: line('2026-09-05', '-20000.0000', '測試轉出'),
      transfer: transfer({
        adjust_transfer: { entry_id: 7, line_id: 5, candidate_entry_ids: [7], legs: [leg433({ entry_id: 7, direction: 'out' })] },
      }),
    });
    const sentence = '會同時改測試銀行的那一筆。兩邊金額都改成 $20,000；日期各自跟自己的帳單，另一邊沒有帳單就不動。';
    expect(flowNote(named, 'TWD')).toBe(sentence);
    expect(flowNote({ ...named, note: '測試備註' }, 'TWD')).toBe(`${sentence}\n測試備註`);
    // No single other leg: the E1 sentence.
    const unnamed = makeItem({
      ...named,
      transfer: transfer({
        adjust_transfer: { entry_id: 7, line_id: 5, candidate_entry_ids: [7], legs: [leg433({ entry_id: 7, counter_account_name: null })] },
      }),
    });
    expect(flowNote(unnamed, 'TWD')).toBe('會同時改另一個帳戶的那一筆。兩邊金額都改成 $20,000；日期各自跟自己的帳單，另一邊沒有帳單就不動。');
  });

  it('adjustTransferToast: adds the peer sentence only when the action resolved the peer question', () => {
    const out = (peer: number | null | undefined) => ({ id: 1, peer_case_id: peer }) as unknown as ReconciliationAction;
    expect(adjustTransferToast(out(9))).toBe('已照帳單改轉帳。另一個帳戶的那一題也處理了');
    expect(adjustTransferToast(out(null))).toBe('已照帳單改轉帳');
    expect(adjustTransferToast(out(undefined))).toBe('已照帳單改轉帳');
    // A replayed 200 carries the original action's peer_case_id (AGENT-598 finding 3).
    const replayed = { id: 1, replayed: true, peer_case_id: 7 } as unknown as ReconciliationAction;
    expect(adjustTransferToast(replayed)).toBe('已照帳單改轉帳。另一個帳戶的那一題也處理了');
  });
});
