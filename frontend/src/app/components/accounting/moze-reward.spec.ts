import { HttpErrorResponse } from '@angular/common/http';
import { describe, expect, it } from 'vitest';

import { LedgerAccount, LedgerEntry } from '../../models/accounting.model';
import { conflictReason, writeErrorMessage } from './http-errors';
import {
  MozeDeletePreview, countAndTotal, firstRewardConfirmText, mozeBookedText, mozeHeldText,
  parseFirstRewardUnconfirmed, parseMozeBooked, parseMozeDeletePreview, rewardFigure, sumDecimals,
} from './moze-reward';

const conflict = (message: string): HttpErrorResponse =>
  new HttpErrorResponse({ status: 409, error: { code: 409, message, trace_id: 't-1' } });

const PREVIEW: MozeDeletePreview = {
  count: 1,
  rows: [{
    id: 71, role: 'entry', kind: 'reward', name: '測試回饋', amount: '200.0000', currency: 'TWD', account_id: 8,
    account_name: '測試點數', entry_date: '2026-04-01',
  }],
  purchase: { id: 42, name: '測試消費', merchant: null, amount: '-3000.0000', currency: 'TWD', entry_date: '2026-03-05' },
  rule: { id: 101, name: '規則甲' },
  unlink: true, linked: true, others_remaining: 0, group: null, cascade: false,
};
const unconfirmed = (body: unknown): HttpErrorResponse => conflict(`moze_reward_unconfirmed: ${JSON.stringify(body)}`);

const ACCOUNTS = [
  { id: 3, name: '測試卡', currency: 'TWD', is_credit: true },
  { id: 8, name: '測試點數', currency: 'TWD', is_credit: false },
  { id: 9, name: '測試現金回饋', currency: 'TWD', is_credit: false, cash_equivalent: true },
] as unknown as LedgerAccount[];
const reward = (id: number, amount: string, accountId = 8, accountName = '測試點數'): LedgerEntry =>
  ({ id, amount, currency: 'TWD', account_id: accountId, account_name: accountName, name: '測試回饋' }) as unknown as LedgerEntry;

describe('parseMozeBooked', () => {
  it('reads the reward rows a refused rule change names', () => {
    const err = conflict('moze_reward_booked: {"rewards": [{"entry_id": 71, "rule_id": 101}, {"entry_id": 72, "rule_id": 102}]}');
    expect(parseMozeBooked(err)).toEqual([{ entry_id: 71, rule_id: 101 }, { entry_id: 72, rule_id: 102 }]);
  });

  it('is null for any other answer', () => {
    expect(parseMozeBooked(conflict('retry: entry 4 changed'))).toBeNull();
    expect(parseMozeBooked(conflict('moze_reward_booked'))).toBeNull();
    expect(parseMozeBooked(conflict('moze_reward_booked: {"rewards": []}'))).toBeNull();
    expect(parseMozeBooked(conflict('moze_reward_booked: {"rewards": [{"entry_id": "71", "rule_id": 101}]}'))).toBeNull();
    expect(parseMozeBooked(conflict('moze_reward_booked: not json'))).toBeNull();
    expect(parseMozeBooked(new HttpErrorResponse({ status: 422, error: { message: 'moze_reward_booked: {"rewards": [{"entry_id": 1, "rule_id": 1}]}' } }))).toBeNull();
    expect(parseMozeBooked(new Error('offline'))).toBeNull();
  });
});

describe('parseMozeDeletePreview', () => {
  const child = { ...PREVIEW.rows[0], id: 72, role: 'child', kind: 'fee', name: null, amount: '-1.0000', account_id: 3, account_name: '測試卡' };

  it('reads a complete preview for the row asked about', () => {
    expect(parseMozeDeletePreview(PREVIEW, 71)).toEqual(PREVIEW);
  });

  it('keeps the group and the children of a larger preview', () => {
    const body = {
      ...PREVIEW, count: 2, cascade: true, unlink: false, others_remaining: 1,
      group: { id: 5, kind: 'reward_claim', members_left: 3 }, rows: [...PREVIEW.rows, child],
    };
    expect(parseMozeDeletePreview(body, 71)).toEqual(body);
  });

  it.each([
    ['count and rows disagree', { ...PREVIEW, count: 2 }],
    ['no rows', { ...PREVIEW, count: 0, rows: [] }],
    ['an amount that is no number', { ...PREVIEW, rows: [{ ...PREVIEW.rows[0], amount: 'NaN' }] }],
    ['an amount that is no text', { ...PREVIEW, rows: [{ ...PREVIEW.rows[0], amount: 200 }] }],
    ['an amount with more than four decimals', { ...PREVIEW, rows: [{ ...PREVIEW.rows[0], amount: '7.12345' }] }],
    ['an amount with padding', { ...PREVIEW, rows: [{ ...PREVIEW.rows[0], amount: ' 200.0000' }] }],
    ['a child amount with more than four decimals', { ...PREVIEW, count: 2, rows: [...PREVIEW.rows, { ...child, amount: '-1.00001' }] }],
    ['a first row that is not the row itself', { ...PREVIEW, rows: [{ ...PREVIEW.rows[0], role: 'child' }] }],
    ['a first row that is no reward', { ...PREVIEW, rows: [{ ...PREVIEW.rows[0], kind: 'expense' }] }],
    ['a first row that is no reward, with a long amount', { ...PREVIEW, rows: [{ ...PREVIEW.rows[0], kind: 'expense', amount: '7.12345' }] }],
    ['a later row that is another top-level row', { ...PREVIEW, count: 2, rows: [...PREVIEW.rows, { ...child, role: 'transfer_leg' }] }],
    ['a later row that is a second entry row', { ...PREVIEW, count: 2, rows: [...PREVIEW.rows, { ...child, role: 'entry' }] }],
    ['the row itself listed twice', { ...PREVIEW, count: 2, rows: [...PREVIEW.rows, { ...child, id: 71 }] }],
    ['a date that is no date', { ...PREVIEW, rows: [{ ...PREVIEW.rows[0], entry_date: 'soon' }] }],
    ['no purchase', { ...PREVIEW, purchase: null }],
    ['a rule without a name', { ...PREVIEW, rule: { id: 101 } }],
    ['unlink that is no boolean', { ...PREVIEW, unlink: 'yes' }],
    ['a negative others_remaining', { ...PREVIEW, others_remaining: -1 }],
    ['no group key', { ...PREVIEW, group: undefined }],
    ['a group without its fields', { ...PREVIEW, group: { id: 5 } }],
    ['a group with a fractional members_left', { ...PREVIEW, group: { id: 5, kind: 'reward_claim', members_left: 1.5 } }],
    ['no cascade', { ...PREVIEW, cascade: undefined }],
    ['null', null],
    ['a text', 'ok'],
    ['an error answer', conflict('reward_not_deletable: no rule')],
  ] as [string, unknown][])('rejects %s, so no dialog shows its figures', (_name, body) => {
    expect(parseMozeDeletePreview(body, 71)).toBeNull();
  });

  it('rejects a preview of another row', () => {
    expect(parseMozeDeletePreview(PREVIEW, 99)).toBeNull();
  });
});

describe('sumDecimals', () => {
  it('adds server decimals exactly', () => {
    expect(sumDecimals(['200.0000', '150.0000'])).toBe('350.0000');
    expect(sumDecimals(['0.1000', '0.2000'])).toBe('0.3000');
    expect(sumDecimals(['9007199254740993.0001', '1.0001'])).toBe('9007199254740994.0002');
    expect(sumDecimals(['-5.5', '2'])).toBe('-3.5000');
    expect(sumDecimals([])).toBe('0.0000');
  });

  it('gives no sum at all when one value cannot be added', () => {
    expect(sumDecimals(['200.0000', '7.12345'])).toBeNull();
    expect(sumDecimals(['200.0000', 'x'])).toBeNull();
    expect(sumDecimals(['200.0000', ' 5'])).toBeNull();
  });
});

describe('rewardFigure and countAndTotal', () => {
  const figure = rewardFigure(ACCOUNTS);

  it('shows points as a number with the account name and card or cash-equivalent rewards as money', () => {
    expect(figure('200.0000', 8, '測試點數', 'TWD')).toBe('200 測試點數');
    expect(figure('30.0000', 3, '測試卡', 'TWD')).toBe('$30');
    expect(figure('30.0000', 9, '測試現金回饋', 'TWD')).toBe('$30');
    expect(figure('30.0000', 77, '沒載入的帳戶', 'TWD')).toBe('$30');
  });

  it('gives the count and one total per reward account', () => {
    expect(countAndTotal([reward(71, '200.0000')], figure)).toBe('1 筆，共 200 測試點數');
    expect(countAndTotal([reward(71, '200.0000'), reward(72, '150.0000')], figure)).toBe('2 筆，共 350 測試點數');
    expect(countAndTotal([reward(71, '200.0000'), reward(72, '30.0000', 3, '測試卡')], figure)).toBe('2 筆，共 200 測試點數、$30');
  });

  it('gives the count alone, never a partial total, when an amount cannot be added', () => {
    expect(countAndTotal([reward(71, '200.0000'), reward(72, '7.12345')], figure)).toBe('2 筆');
  });
});

describe('mozeBookedText', () => {
  const figure = rewardFigure(ACCOUNTS);
  const rules = [{ id: 101, name: '規則甲' }, { id: 102, name: '規則丙' }];

  it('says how many rewards stand in the way, their total and each with its rule', () => {
    const text = mozeBookedText([{ entry_id: 71, rule_id: 101 }], [reward(71, '200.0000')], rules, figure);
    expect(text).toBe(
      '這筆消費在 MOZE 已經入帳回饋 1 筆，共 200 測試點數（規則甲 200 測試點數）。要換規則，請先到這筆消費的明細，從回饋卡片打開那筆回饋記錄並刪除。',
    );
    const two = mozeBookedText(
      [{ entry_id: 71, rule_id: 101 }, { entry_id: 72, rule_id: 102 }], [reward(71, '200.0000'), reward(72, '150.0000')], rules, figure);
    expect(two).toContain('2 筆，共 350 測試點數（規則甲 200 測試點數、規則丙 150 測試點數）');
  });

  it('counts a row the page has not loaded and names it by its rule, without inventing an amount', () => {
    const text = mozeBookedText([{ entry_id: 71, rule_id: 101 }, { entry_id: 99, rule_id: 555 }], [reward(71, '200.0000')], rules, figure);
    expect(text).toContain('已經入帳回饋 2 筆（規則甲 200 測試點數、原本的規則）');
    expect(text).not.toContain('共');
  });
});

describe('mozeHeldText', () => {
  const figure = rewardFigure(ACCOUNTS);
  const rules = [{ id: 101, name: '規則甲' }, { id: 102, name: '規則丙' }];

  it('names the held rules with the count and total', () => {
    expect(mozeHeldText([{ entry_id: 71, rule_id: 101 }], [reward(71, '200.0000')], rules, figure))
      .toBe('「規則甲」在 MOZE 已經入帳回饋（1 筆，共 200 測試點數），取消後無法儲存；要換規則，請先刪除那筆回饋記錄。');
    expect(mozeHeldText(
      [{ entry_id: 71, rule_id: 101 }, { entry_id: 72, rule_id: 102 }], [reward(71, '200.0000'), reward(72, '150.0000')], rules, figure,
    )).toContain('「規則甲」「規則丙」在 MOZE 已經入帳回饋（2 筆，共 350 測試點數）');
  });

  it('gives the count alone for a row the page has not loaded', () => {
    expect(mozeHeldText([{ entry_id: 99, rule_id: 101 }], [], rules, figure)).toContain('「規則甲」在 MOZE 已經入帳回饋（1 筆），');
  });
});

describe('the 409 codes of #509 in the generic write error line', () => {
  it('has the owner\'s words for each', () => {
    expect(conflictReason('moze_reward_booked')).toContain('先到這筆消費的明細');
    expect(conflictReason('moze_reward_unconfirmed')).toContain('MOZE 匯入的回饋記錄');
    expect(conflictReason('reward_not_deletable')).toContain('不能刪除');
    expect(conflictReason('reward_not_alone')).toContain('綁在一起');
    expect(conflictReason('not_moze_reward')).toContain('不是 MOZE 匯入的回饋記錄');
    expect(writeErrorMessage(conflict('moze_reward_booked: {"rewards": [{"entry_id": 71, "rule_id": 101}]}')))
      .toBe(conflictReason('moze_reward_booked'));
    expect(writeErrorMessage(unconfirmed(PREVIEW))).not.toContain('{');
  });
});

describe('parseFirstRewardUnconfirmed and firstRewardConfirmText (#585)', () => {
  const row = { entry_id: 9, rule_id: 12, rule_name: '規則乙', amount: '1',
    window_start: '2026-02-16', window_end: '2026-03-15' };
  const adjustment = { accrual_id: 41, entry_id: 19, rule_id: 12, rule_name: '規則乙',
    window_start: row.window_start, window_end: row.window_end, before: '8', after: '4' };
  const preview = { new_items: [row, { ...row, entry_id: 10, amount: '5' }], adjustments: [adjustment], total: '2', first_reward_token: '0000-plan' };
  const error = (body: unknown): HttpErrorResponse => conflict(`first_reward_unconfirmed: ${JSON.stringify(body)}`);

  it('reads actual new rows and existing adjustments with the exact net total', () => {
    expect(parseFirstRewardUnconfirmed(error(preview))).toEqual(preview);
    expect(parseFirstRewardUnconfirmed(error({ new_items: [row], adjustments: [], total: '1', first_reward_token: '0000-plan' })))
      .toEqual({ new_items: [row], adjustments: [], total: '1', first_reward_token: '0000-plan' });
    const floor = { first_reward_token: '0000-plan', new_items: [{ ...row, amount: '0.5' }],
      adjustments: [{ ...adjustment, before: '0', after: '0.5' }], total: '1' };
    expect(parseFirstRewardUnconfirmed(error(floor))).toEqual(floor);
    const mixed = {
      first_reward_token: '0000-mixed-plan',
      new_items: [
        { ...row, entry_id: 9, amount: '10' },
        { ...row, entry_id: 10, rule_id: 13, rule_name: '獨立捨去', amount: '0' },
      ],
      adjustments: [],
      total: '10',
    };
    expect(parseFirstRewardUnconfirmed(error(mixed))).toEqual(mixed);
    expect(firstRewardConfirmText(mixed)).toContain('記錄 #10・獨立捨去（#13，2026-02-16～2026-03-15）：0');
  });

  it('reads a new member once by stable submitted position at its final amount, without database ids', () => {
    const member = { request_key: 'members.1', entry_date: '2026-03-10', entry_name: '測試項目',
      rule_id: 12, rule_name: '規則乙', window_start: row.window_start, window_end: row.window_end, amount: '4' };
    const body = { first_reward_token: '0000-plan', new_items: [{ ...row, amount: '6' }, member], adjustments: [], total: '10' };
    expect(parseFirstRewardUnconfirmed(error(body))).toEqual(body);
    expect(firstRewardConfirmText(body)).toContain('新增第 2 項（2026-03-10）「測試項目」・規則乙（#12，2026-02-16～2026-03-15）：4');
    expect(firstRewardConfirmText(body)).not.toContain('#undefined');
    const unnamed = { ...body, new_items: [{ ...member, entry_name: null }], total: '4' };
    expect(parseFirstRewardUnconfirmed(error(unnamed))).toEqual(unnamed);
    expect(firstRewardConfirmText(unnamed)).toContain('新增第 2 項（2026-03-10）・規則乙');
    const refund = { ...unnamed, new_items: [{ ...member, request_key: 'refund', entry_name: null }] };
    expect(parseFirstRewardUnconfirmed(error(refund))).toEqual(refund);
    expect(firstRewardConfirmText(refund)).toContain('新增退款（2026-03-10）');
    for (const newMember of [
      { ...member, entry_id: 99 }, { ...member, accrual_id: 41 }, { ...member, request_key: '' }, { ...member, request_key: 'members.-1' },
      { ...member, request_key: 'members.01' }, { ...member, request_key: 'members.1.fee' },
      { ...member, entry_date: undefined }, { ...member, entry_name: undefined },
    ]) {
      expect(parseFirstRewardUnconfirmed(error({ ...body, new_items: [newMember], total: '4' }))).toBeNull();
    }
    expect(parseFirstRewardUnconfirmed(error({ ...body, new_items: [member, member], total: '8' }))).toBeNull();
    expect(parseFirstRewardUnconfirmed(error({ ...preview, adjustments: [{ ...adjustment, request_key: 'members.1' }] }))).toBeNull();
    expect(parseFirstRewardUnconfirmed(error({ ...preview, first_reward_token: undefined }))).toBeNull();
  });

  it('rejects malformed rows, all-zero allocations and a total that omits adjustments', () => {
    const zeroMember = { request_key: 'members.1', entry_date: '2026-03-10', entry_name: '測試項目',
      rule_id: 12, rule_name: '規則乙', window_start: row.window_start, window_end: row.window_end, amount: '0' };
    for (const body of [
      { ...preview, total: '6' }, { ...preview, adjustments: null },
      { ...preview, new_items: [] }, { ...preview, new_items: [null] },
      { ...preview, new_items: [{ ...row, amount: '0' }] },
      { first_reward_token: '0000-plan', new_items: [{ ...row, amount: '0' }], adjustments: [], total: '0' },
      { first_reward_token: '0000-plan', new_items: [zeroMember], adjustments: [], total: '0' },
      { ...preview, new_items: [{ ...row, window_end: 'bad' }] },
      { ...preview, adjustments: [{ ...adjustment, accrual_id: null }] },
      { ...preview, adjustments: [{ ...adjustment, after: '8.0000' }] },
      { ...preview, adjustments: [{ ...adjustment, before: 'bad' }] },
    ]) {
      expect(parseFirstRewardUnconfirmed(error(body))).toBeNull();
    }
    expect(parseFirstRewardUnconfirmed(conflict('first_reward_unconfirmed: old text'))).toBeNull();
    expect(parseFirstRewardUnconfirmed(conflict('first_reward_unconfirmed'))).toBeNull();
    expect(parseFirstRewardUnconfirmed(conflict('moze_reward_booked: {}'))).toBeNull();
    expect(parseFirstRewardUnconfirmed(new HttpErrorResponse({ status: 422, error: error(preview).error }))).toBeNull();
  });

  it('renders new rows, existing before/after amounts, and net separately in Traditional Chinese', () => {
    expect(firstRewardConfirmText(preview)).toBe([
      '這筆消費已有 MOZE 匯入的回饋，確定要記錄這次引擎回饋嗎？',
      '新增回饋',
      '記錄 #9・規則乙（#12，2026-02-16～2026-03-15）：1',
      '記錄 #10・規則乙（#12，2026-02-16～2026-03-15）：5',
      '既有回饋調整',
      '記錄 #19・規則乙（#12，2026-02-16～2026-03-15）：8 → 4',
      '淨變動：2',
    ].join('\n'));
    expect(firstRewardConfirmText({ new_items: [row], adjustments: [], total: '1', first_reward_token: '0000-plan' }))
      .toContain('既有回饋調整\n無\n淨變動：1');
  });
});
