import { HttpErrorResponse } from '@angular/common/http';
import { describe, expect, it } from 'vitest';

import {
  AMOUNT_ANY_LABEL,
  actionLabel,
  buildCards,
  buttonLabel,
  cardTitle,
  inboxErrorMessage,
  isAskQuestion,
  learnLabel,
  learnableAnswer,
  lineKind,
  matchAnswer,
  proposalLabel,
  questionText,
  recordAnswer,
} from './inbox-view';
import { InboxAccount, InboxItem, InboxQuestion } from './inbox.model';
import { makeGroupAdjustItem } from './testing';

function makeItem(overrides: Partial<InboxItem> = {}): InboxItem {
  return {
    case_id: 1,
    case_version: 1,
    kind: 'line_unmatched',
    status: 'open',
    question: 'bank_only',
    folded: false,
    group_key: null,
    statement: { id: 10, period_end: '2026-09-30' },
    line: { id: 5, date: '2026-09-03', merchant: '全家便利商店', amount: '-120.0000', line_kind: 'purchase' },
    entry: null,
    candidates: [],
    proposal: null,
    actions: ['record', 'defer', 'dismiss'],
    rule_hint: { merchant_pattern: '全家便利商店', line_kind: 'purchase', flow_sign: '-', amount: '120.0000', default_category_id: null },
    ...overrides,
  };
}

function makeAccount(items: InboxItem[]): InboxAccount {
  return { id: 1, name: '玉山', currency: 'TWD', is_credit: false, items };
}

const ENTRY = { id: 3, date: '2026-09-02', title: '午餐', amount: '-100.0000', account_id: 1 };

describe('buildCards', () => {
  it('merges unfolded items by group_key, keeps order and buckets by question', () => {
    const a = makeItem({ case_id: 1, group_key: 'g1' });
    const b = makeItem({ case_id: 2, group_key: 'g1' });
    const c = makeItem({ case_id: 3 });
    const d = makeItem({ case_id: 4, group_key: 'g1', folded: true });
    const e = makeItem({ case_id: 5, question: 'proposed' });
    const f = makeItem({ case_id: 6, question: 'balance_gap' });
    const g = makeItem({ case_id: 7, question: 'settlement' });
    const h = makeItem({ case_id: 8, question: 'other' });
    const i = makeItem({ case_id: 9, question: 'dividend', kind: 'dividend', folded: true, actions: [] });
    const cards = buildCards([makeAccount([a, b, c, d, e, f, g, h, i])]);
    expect(cards.ask.map((card) => card.key)).toEqual(['g1', 'case:3', 'case:4']);
    expect(cards.ask[0].items.map((item) => item.case_id)).toEqual([1, 2]);
    expect(cards.ask[0].actions).toEqual(['record', 'defer', 'dismiss']);
    expect(cards.ask[0].learnable).toBe(true);
    expect(cards.proposed.map((card) => card.key)).toEqual(['case:5']);
    expect(cards.balanceGap.map((card) => card.key)).toEqual(['case:6']);
    expect(cards.settlement.map((card) => card.key)).toEqual(['case:7']);
    expect(cards.other.map((card) => card.key)).toEqual(['case:8']);
    expect(cards.dividend.map((card) => card.key)).toEqual(['case:9']);
  });

  it('is learnable for accept_bank_amount on amount_differs, not without a hint', () => {
    const base = { question: 'amount_differs' as const, entry: ENTRY, actions: ['accept_bank_amount' as const, 'dismiss' as const] };
    expect(buildCards([makeAccount([makeItem({ ...base, actions: ['accept_bank_amount'] })])]).ask[0].learnable).toBe(true);
    expect(buildCards([makeAccount([makeItem({ ...base, actions: ['accept_bank_amount'], rule_hint: null })])]).ask[0].learnable).toBe(false);
  });

  it('is not learnable when no button is a learnable answer to its question', () => {
    const dismissOnly = makeItem({ question: 'amount_differs', actions: ['match_candidate', 'dismiss'] });
    expect(buildCards([makeAccount([dismissOnly])]).ask[0].learnable).toBe(false);
  });

  it('is not learnable without a rule hint', () => {
    expect(buildCards([makeAccount([makeItem({ rule_hint: null })])]).ask[0].learnable).toBe(false);
  });
});

describe('questionText', () => {
  it('names the settlement entry a bank_only line may be part of (#392)', () => {
    const receipt = { id: 9, date: '2026-09-03', title: '收款 代付晚餐', amount: '600.0000', account_id: 1 };
    const deposit = { id: 5, date: '2026-09-03', merchant: '跨行轉入', amount: '300.0000', line_kind: 'deposit' };
    expect(questionText(makeItem({ line: deposit, part_of: [receipt] }), 'TWD')).toBe(
      '可能是「收款 代付晚餐 $600」的一部分 — 先把那筆改成分筆，別直接記為收入',
    );
    const repayment = { ...receipt, title: '還款 房租', amount: '-600.0000' };
    const withdrawal = { ...deposit, merchant: '跨行轉出', amount: '-300.0000', line_kind: 'withdrawal' };
    expect(questionText(makeItem({ line: withdrawal, part_of: [repayment] }), 'TWD')).toBe(
      '可能是「還款 房租 $600」的一部分 — 先把那筆改成分筆，別直接記為支出',
    );
    expect(questionText(makeItem({ line: deposit, part_of: [receipt, { ...receipt, id: 10 }] }), 'TWD')).toBe(
      '可能是「收款 代付晚餐 $600」等 2 筆的一部分 — 先把那筆改成分筆，別直接記為收入',
    );
    // A pending proposal that would record the line: 套用 books the duplicate.
    const proposal = { id: 1, action: 'create_entry', params: {}, author: 'hermes', rationale: '' };
    expect(questionText(makeItem({ question: 'proposed', line: deposit, proposal, part_of: [receipt] }), 'TWD')).toBe(
      '系統有提議：記一筆 — 可能是「收款 代付晚餐 $600」的一部分，套用會重複記',
    );
    expect(questionText(makeItem({ question: 'proposed', line: deposit, proposal }), 'TWD')).toBe('系統有提議：記一筆');
    // An older API omits the field, and an empty list is the ordinary bank_only card.
    expect(questionText(makeItem({ line: deposit }), 'TWD')).toBe('銀行有、你沒記');
    expect(questionText(makeItem({ line: deposit, part_of: [] }), 'TWD')).toBe('銀行有、你沒記');
  });

  it('a pending group_entries proposal is named, with its set when the item lists it', () => {
    const member = (id: number, title: string, amount: string) => ({
      id, date: '2026-09-08', title, amount, original_amount: null, original_currency: null,
    });
    const set = {
      entry_ids: [70, 71],
      reason: 'group_sum' as const,
      residual: '0',
      members: [member(70, '晚餐', '-300.0000'), member(71, '代墊晚餐', '-280.0000')],
    };
    const proposal = (ids: number[]) => ({ id: 1, action: 'group_entries', params: { entry_ids: ids }, author: 'x', rationale: '' });
    const group = { candidates: [set], truncated: false };
    expect(proposalLabel('group_entries')).toBe('併入拆帳');
    expect(questionText(makeItem({ question: 'proposed', proposal: proposal([71, 70]), group }), 'TWD')).toBe(
      '系統有提議：併入拆帳（晚餐 $300 + 代墊晚餐 $280 = $580）',
    );
    expect(questionText(makeItem({ question: 'proposed', proposal: proposal([71, 99]), group }), 'TWD')).toBe('系統有提議：併入拆帳');
    expect(questionText(makeItem({ question: 'proposed', proposal: proposal([70, 71]) }), 'TWD')).toBe('系統有提議：併入拆帳');
  });

  it('a foreign group\'s difference compares the line with the members\' sum', () => {
    expect(questionText(makeGroupAdjustItem(), 'USD')).toBe('銀行 −US$38.40，你記 −US$38.34（差 US$0.06）');
  });

  it('words every question', () => {
    expect(questionText(makeItem(), 'TWD')).toBe('銀行有、你沒記');
    expect(questionText(makeItem({ question: 'transfer' }), 'TWD')).toBe('轉帳／繳費，你沒記 — 在時間軸記一筆轉帳，或對到已記的');
    expect(questionText(makeItem({ question: 'ledger_only' }), 'TWD')).toBe('你記了，銀行沒有');
    expect(questionText(makeItem({ question: 'amount_differs', entry: ENTRY }), 'TWD')).toBe('銀行 −$120，你記 −$100（差 $20）');
    expect(
      questionText(
        makeItem({
          question: 'amount_differs',
          candidates: [{ entry_id: 3, date: '2026-09-02', title: '午餐', amount: '-100.0000', reason: null, residual: null, date_distance: 1 }],
        }),
        'TWD',
      ),
    ).toBe('銀行 −$120，你記 −$100（差 $20）');
    expect(questionText(makeItem({ question: 'date_differs', entry: ENTRY }), 'TWD')).toBe('你記 9/2，銀行 9/3 扣');
    expect(
      questionText(makeItem({ question: 'ambiguous', candidates: [1, 2, 3].map((id) => ({ entry_id: id, date: '2026-09-02', title: 't', amount: '-1', reason: null, residual: null, date_distance: 0 })) }), 'TWD'),
    ).toBe('有 3 筆可能是它');
    expect(questionText(makeItem({ question: 'other', case_id: 42 }), 'TWD')).toBe('需要在 API 處理（案件 #42）');
    expect(questionText(makeItem({ question: 'balance_gap' }), 'TWD')).toBe('期初差額');
    expect(questionText(makeItem({ question: 'settlement' }), 'TWD')).toBe('交割款，等證券連動');
    expect(questionText(makeItem({ question: 'dividend', kind: 'dividend' }), 'TWD')).toBe('股利入帳，等證券連動');
    expect(questionText(makeItem({ question: 'dividend', kind: 'ambiguous' }), 'TWD')).toBe('多筆股利收據可能是它 — 到對帳單頁選');
    expect(questionText(makeItem({ question: 'dividend', kind: 'line_unmatched' }), 'TWD')).toBe('股利金額與證券收據不符 — 查證券端手續費，或忽略');
    expect(
      questionText(makeItem({ question: 'proposed', proposal: { id: 1, action: 'book_dividend', params: {}, author: 'policy', rationale: '' } }), 'TWD'),
    ).toBe('系統有提議：入帳股利');
    expect(
      questionText(makeItem({ question: 'proposed', proposal: { id: 1, action: 'match', params: {}, author: 'x', rationale: '' } }), 'TWD'),
    ).toBe('系統有提議：對到已記的');
    // Same words as the buttons and the 已處理 list.
    expect(
      questionText(makeItem({ question: 'proposed', proposal: { id: 1, action: 'create_system_entry', params: {}, author: 'policy', rationale: '' } }), 'TWD'),
    ).toBe('系統有提議：系統記錄');
    expect(
      questionText(makeItem({ question: 'proposed', proposal: { id: 1, action: 'adjust_amount', params: {}, author: 'policy', rationale: '' } }), 'TWD'),
    ).toBe('系統有提議：改成銀行的數');
    expect(
      questionText(makeItem({ question: 'proposed', proposal: { id: 1, action: 'attach_fee', params: {}, author: 'policy', rationale: '' } }), 'TWD'),
    ).toBe('系統有提議：attach_fee');
  });
});

describe('cardTitle', () => {
  it('titles line cards, entry cards and merged cards', () => {
    const [line] = buildCards([makeAccount([makeItem()])]).ask;
    expect(cardTitle(line, 'TWD')).toBe('2026/09/03 全家便利商店 −$120');
    const [entry] = buildCards([makeAccount([makeItem({ question: 'ledger_only', line: null, entry: { ...ENTRY, amount: '100.0000' } })])]).ask;
    expect(cardTitle(entry, 'TWD')).toBe('2026/09/02 午餐 +$100');
    const [merged] = buildCards([makeAccount([makeItem({ group_key: 'g' }), makeItem({ case_id: 2, group_key: 'g' })])]).ask;
    expect(cardTitle(merged, 'TWD')).toBe('2026/09/03 全家便利商店 −$120 ×2 筆');
  });
});

describe('buttonLabel', () => {
  it('labels every button', () => {
    const expense = makeItem();
    const income = makeItem({ line: { id: 6, date: '2026-09-04', merchant: '薪資', amount: '500.0000', line_kind: 'deposit' } });
    expect(buttonLabel('record', expense, 'TWD')).toBe('記為支出…');
    expect(buttonLabel('record', income, 'TWD')).toBe('記為收入…');
    expect(buttonLabel('match_candidate', makeItem({ question: 'date_differs' }), 'TWD')).toBe('對到 9/3 那行');
    expect(buttonLabel('match_candidate', expense, 'TWD')).toBe('已記在別處，對到…');
    expect(buttonLabel('accept_bank_amount', income, 'TWD')).toBe('改成銀行的 +$500');
    expect(buttonLabel('defer', expense, 'TWD')).toBe('等下期');
    expect(buttonLabel('dismiss', makeItem({ question: 'ambiguous' }), 'TWD')).toBe('不是同一筆');
    expect(buttonLabel('dismiss', expense, 'TWD')).toBe('忽略');
    expect(buttonLabel('anchor', expense, 'TWD')).toBe('對齊銀行期初');
    expect(buttonLabel('apply_proposal', expense, 'TWD')).toBe('套用');
    expect(buttonLabel('reject_proposal', expense, 'TWD')).toBe('退回');
  });
});

describe('answers and learn labels', () => {
  it('builds the stored answer text', () => {
    const hint = makeItem().rule_hint!;
    expect(learnLabel(hint, 'record')).toBe('以後「全家便利商店」都這樣');
    expect(AMOUNT_ANY_LABEL).toBe('金額不同也算');
    expect(recordAnswer('expense', '餐飲')).toBe('記為支出 餐飲');
    expect(recordAnswer('income', '薪資')).toBe('記為收入 薪資');
    expect(matchAnswer('午餐')).toBe('對到 午餐');
    expect(lineKind(makeItem())).toBe('expense');
    expect(lineKind(makeItem({ line: { id: 6, date: '2026-09-04', merchant: 'x', amount: '5', line_kind: 'deposit' } }))).toBe('income');
  });
});

describe('learnableAnswer', () => {
  it('mirrors the server pair rule: bank_only record/dismiss, amount_differs accept_bank_amount', () => {
    expect(learnableAnswer('bank_only', 'record')).toBe(true);
    expect(learnableAnswer('bank_only', 'dismiss')).toBe(true);
    expect(learnableAnswer('bank_only', 'accept_bank_amount')).toBe(false);
    expect(learnableAnswer('amount_differs', 'accept_bank_amount')).toBe(true);
    expect(learnableAnswer('amount_differs', 'dismiss')).toBe(false);
    expect(learnableAnswer('amount_differs', 'record')).toBe(false);
    expect(learnableAnswer('date_differs', 'dismiss')).toBe(false);
    expect(learnableAnswer('ledger_only', 'defer')).toBe(false);
    expect(learnableAnswer('transfer', 'match_candidate')).toBe(false);
  });
});

describe('actionLabel', () => {
  it('names registry actions in zh-TW, unknown names as is', () => {
    expect(actionLabel('create_entry')).toBe('記為新記錄');
    expect(actionLabel('match')).toBe('對到記錄');
    expect(actionLabel('adjust_amount')).toBe('改成銀行的數');
    expect(actionLabel('pair_transfer')).toBe('配成轉帳');
    expect(actionLabel('adjust_transfer')).toBe('照帳單改轉帳');
    expect(actionLabel('defer_next_period')).toBe('等下期');
    expect(actionLabel('dismiss')).toBe('忽略');
    expect(actionLabel('anchor_opening')).toBe('對齊銀行期初');
    expect(actionLabel('create_system_entry')).toBe('系統記錄');
    expect(actionLabel('backfill_entry')).toBe('系統補記');
    expect(actionLabel('replace_stand_in')).toBe('取代系統記錄');
    expect(actionLabel('revert')).toBe('撤銷');
    expect(actionLabel('link_entry')).toBe('link_entry');
  });
});

describe('inboxErrorMessage', () => {
  it('maps a string code, with a fallback for unknown codes', () => {
    expect(inboxErrorMessage('case_closed')).toBe('已經處理過了');
    expect(inboxErrorMessage('no_line')).toBe('這筆已不在對帳單上');
    expect(inboxErrorMessage('weird')).toBe('沒成功：weird');
  });

  it('maps the match refusals and falls back to plain words for a non-code', () => {
    expect(inboxErrorMessage('case_moved')).toBe('對象已變，重新整理');
    expect(inboxErrorMessage('entry_claimed')).toBe('這筆記錄已對到別行');
    expect(inboxErrorMessage('entry_in_group')).toBe('這筆是分期或回饋群組的成員，不能直接對');
    expect(inboxErrorMessage('some_new_code')).toBe('沒成功：some_new_code');
    expect(inboxErrorMessage('IntegrityError')).toBe('沒成功，請重新整理再試');
    expect(inboxErrorMessage('entry 12 is gone')).toBe('沒成功，請重新整理再試');
  });

  it('maps the accept_early_reward refusals', () => {
    expect(inboxErrorMessage('accrual_not_estimated')).toBe('這筆回饋已變動，請重新整理');
    expect(inboxErrorMessage('line_outside_period')).toBe('這筆入帳日不在本期帳單內');
    const err = new HttpErrorResponse({
      status: 409,
      error: { detail: 'accrual_not_estimated: accrual 3 is not an unconfirmed early accrual of case 1' },
    });
    expect(inboxErrorMessage(err)).toBe('這筆回饋已變動，請重新整理');
  });

  it('maps a 409 business code', () => {
    const err = new HttpErrorResponse({ status: 409, error: { detail: 'stale_case: case 1 is at version 3' } });
    expect(inboxErrorMessage(err)).toBe('對象已變，重新整理');
  });

  it('maps a 422 detail message', () => {
    const err = new HttpErrorResponse({ status: 422, error: { detail: [{ msg: 'rule_pattern_mismatch' }] } });
    expect(inboxErrorMessage(err)).toBe('這幾筆描述不同，不能一起學');
  });
});

describe('isAskQuestion', () => {
  it.each(['bank_only', 'transfer', 'ledger_only', 'amount_differs', 'date_differs', 'ambiguous'] as InboxQuestion[])(
    '%s is a question the owner must answer',
    (question) => expect(isAskQuestion(question)).toBe(true),
  );
  it.each(['proposed', 'balance_gap', 'settlement', 'dividend', 'other'] as InboxQuestion[])(
    '%s is not',
    (question) => expect(isAskQuestion(question)).toBe(false),
  );
});

describe('the case action on a foreign group\'s difference', () => {
  it('is the review flow\'s: the panel card keeps only the inbox buttons', () => {
    const account: InboxAccount = { id: 1, name: '美元卡', currency: 'USD', is_credit: true, items: [makeGroupAdjustItem()] };
    const [card] = buildCards([account]).ask;
    expect(card.actions).toEqual(['match_candidate', 'dismiss']);
    expect(card.items[0].actions).toEqual(['adjust_amount', 'match_candidate', 'dismiss']);
  });
});
