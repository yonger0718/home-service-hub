import { HttpErrorResponse } from '@angular/common/http';
import { describe, expect, it } from 'vitest';

import { formatMoney } from './format';
import {
  BACK_TO_INBOX_NOTE,
  MatchPreview,
  REMATCH_NOTE,
  confirmLabel,
  fillHead,
  fillText,
  filledLine,
  groupActionProblem,
  isMatchesUnconfirmed,
  matchPreviewView,
  matchedRowsText,
  mergeCandidates,
  mergeable,
  parseMergePreview,
  parseReleasePreview,
  parseStatementMatched,
  previewFailedText,
  releasedLine,
  releasedLineCount,
  releasedStatements,
  spanDays,
  undoFailedText,
  undoScopeLine,
} from './merge-release';
import { makeEntry } from './testing/fixtures';
import {
  changedBody,
  conflictError,
  goneBody,
  groupLineBody,
  matchItemBody,
  matchesBody,
  otherLineBody,
  releasePreviewBody,
  token,
} from './testing/merge-release-fixtures';

const unconfirmed = (detail: unknown) => conflictError('matches_unconfirmed', detail);
/** The list a merge's 409 asks to confirm (`confirming`: as the answer to a confirming call), or null. */
function mergeList(detail: unknown, confirming = false): MatchPreview | null {
  const ask = parseMergePreview(unconfirmed(detail), confirming);
  return ask?.kind === 'list' ? ask.preview : null;
}
/** The matches of group 4's release preview, or null when the preview is refused. */
function releaseList(items: Record<string, unknown>[], overrides: Record<string, unknown> = {}): MatchPreview | null {
  return parseReleasePreview(releasePreviewBody({ matches: matchesBody(items, overrides) }), 4)?.matches ?? null;
}

describe('merge-release: the matches_unconfirmed preview', () => {
  it('reads a member-level match: every field, one record, no marks', () => {
    const preview = mergeList(matchesBody());
    expect(preview).toEqual({
      confirmToken: token(),
      count: 1,
      backToInbox: 0,
      noGroupHint: 0,
      confirmedStatements: 0,
      outsidePeriod: 0,
      readsAsGroup: 0,
      wouldFill: [],
      matches: [{
        statementId: 7, accountId: 3, statementDate: '2026-11-05', lineId: 31, lineDate: '2026-10-28', amount: '-500.0000',
        currency: 'TWD', groupLevel: false, backToInbox: false, noGroupHint: false, records: 1, fees: 0, discounts: 0,
        statementConfirmed: false, outsidePeriod: false, readsAsGroup: false,
      }],
    });
  });

  it('reads a group-level line that goes back to the inbox, with and without the group hint', () => {
    const preview = releaseList([groupLineBody(), groupLineBody({ line_id: 33, no_group_hint: true, rows: [{ entry_id: 44, group_id: 4, child: null }, { entry_id: 45, group_id: 4, child: null }] })]);
    expect(preview?.count).toBe(2);
    expect(preview?.backToInbox).toBe(2);
    expect(preview?.noGroupHint).toBe(1);
    expect(preview?.matches.map(match => [match.groupLevel, match.backToInbox, match.noGroupHint, match.records])).toEqual([
      [true, true, false, 2],
      [true, true, true, 2],
    ]);
  });

  it('is the confirmation request whatever its body holds, and only a 409 with that code', () => {
    expect(isMatchesUnconfirmed(unconfirmed('not json'))).toBe(true);
    expect(isMatchesUnconfirmed(conflictError('retry', 'try again'))).toBe(false);
    expect(isMatchesUnconfirmed(new HttpErrorResponse({ status: 500 }))).toBe(false);
    expect(parseMergePreview(conflictError('statement_matched', matchesBody()), false)).toBeNull();
  });

  const broken: [string, unknown][] = [
    ['no JSON', 'not json'],
    ['no matches', matchesBody([])],
    ['count beside the list', matchesBody([matchItemBody()], { count: 2 })],
    ['a line listed twice', matchesBody([matchItemBody(), matchItemBody()])],
    ['a record on two lines', matchesBody([matchItemBody(), matchItemBody({ line_id: 34 })])],
    ['rematch_may_differ not true', matchesBody([matchItemBody()], { rematch_may_differ: false })],
    ['another confirmation', matchesBody([matchItemBody()], { confirm: 'force' })],
    ['an amount that is no decimal', matchesBody([matchItemBody({ amount: '5e2' })])],
    ['an amount as a number', matchesBody([matchItemBody({ amount: -500 })])],
    ['a date in another shape', matchesBody([matchItemBody({ statement_date: '2026/11/05' })])],
    ['a missing line date', matchesBody([matchItemBody({ line_date: undefined })])],
    ['no currency', matchesBody([matchItemBody({ currency: '' })])],
    ['a statement id of zero', matchesBody([matchItemBody({ statement_id: 0 })])],
    ['group_level as text', matchesBody([matchItemBody({ group_level: 'false' })])],
    ['no rows', matchesBody([matchItemBody({ rows: [] })])],
    ['a row that names nothing', matchesBody([matchItemBody({ rows: [{ entry_id: null, group_id: null, child: null }] })])],
    ['a row without child', matchesBody([matchItemBody({ rows: [{ entry_id: 42, group_id: null }] })])],
    ['a child of an unknown kind', matchesBody([matchItemBody({ rows: [{ entry_id: 42, group_id: null, child: 'tax' }] })])],
    ['child as a flag', matchesBody([matchItemBody({ rows: [{ entry_id: 42, group_id: null, child: true }] })])],
    ['a child that is no ledger row', matchesBody([matchItemBody({ rows: [{ entry_id: 42, group_id: null, child: null }, { entry_id: null, group_id: 9, child: 'fee' }] })])],
    ['an unknown statement status', matchesBody([matchItemBody({ statement_status: 'paid' })])],
    ['no statement status', matchesBody([matchItemBody({ statement_status: undefined })])],
    ['outside_period missing', matchesBody([matchItemBody({ outside_period: undefined })])],
    ['confirmed_statements beside the statuses', matchesBody([matchItemBody({ statement_status: 'reconciled' })], { confirmed_statements: 0 })],
    ['outside_period count beside the marks', matchesBody([matchItemBody({ outside_period: true })], { outside_period: 0 })],
    ['would_fill missing', matchesBody([matchItemBody()], { would_fill: undefined })],
    ['reads_as_group missing on a line', matchesBody([matchItemBody({ reads_as_group: undefined })])],
    ['reads_as_group as a number on a line', matchesBody([matchItemBody({ reads_as_group: 1 })])],
    ['reads_as_group count beside the marks', matchesBody([matchItemBody({ reads_as_group: true })], { reads_as_group: 0 })],
    ['reads_as_group count missing', matchesBody([matchItemBody()], { reads_as_group: undefined })],
  ];
  it.each(broken)('refuses a body with %s', (_name, detail) => {
    expect(parseMergePreview(unconfirmed(detail), false)).toBeNull();
  });

  // One statement is one statement: its lines cannot disagree about it.
  const second = (overrides: Record<string, unknown>) => otherLineBody(overrides);
  const twoFaced: [string, unknown][] = [
    ['open and confirmed at once', matchesBody([matchItemBody(), second({ statement_status: 'reconciled' })])],
    ['open and confirmed at once, the count saying one confirmed statement', matchesBody([matchItemBody(), second({ statement_status: 'reconciled' })], { confirmed_statements: 1 })],
    ['two accounts', matchesBody([matchItemBody(), second({ account_id: 9 })])],
    ['two statement dates', matchesBody([matchItemBody(), second({ statement_date: '2026-12-05' })])],
    ['two currencies', matchesBody([matchItemBody(), second({ currency: 'USD' })])],
  ];
  it.each(twoFaced)('refuses one statement with %s', (_name, detail) => {
    expect(parseMergePreview(unconfirmed(detail), false)).toBeNull();
  });

  it('reads two lines of one statement that agree, and counts a confirmed statement once', () => {
    const preview = mergeList(matchesBody([matchItemBody({ statement_status: 'reconciled' }), second({ statement_status: 'reconciled' })]));
    expect(preview?.count).toBe(2);
    expect(preview?.confirmedStatements).toBe(1);
  });

  // What only a release can carry: a merge has no group yet.
  const notAMerge: [string, unknown][] = [
    ['a line matched to a group as a whole', matchesBody([groupLineBody({ back_to_inbox: false })])],
    ['a line that goes back to the inbox', matchesBody([groupLineBody()])],
    ['a line without the group hint', matchesBody([groupLineBody({ no_group_hint: true })])],
    ['members to fill', matchesBody([matchItemBody()], { would_fill: [{ entry_id: 42, fields: ['name'] }] })],
  ];
  it.each(notAMerge)('refuses a merge body with %s', (_name, detail) => {
    expect(parseMergePreview(unconfirmed(detail), false)).toBeNull();
    expect(parseMergePreview(unconfirmed(detail), true)).toBeNull();
  });

  // What only a merge can carry, and what a line of a release must be.
  const notARelease: [string, Record<string, unknown>[], Record<string, unknown>][] = [
    ['a line that reads as a group', [matchItemBody({ reads_as_group: true })], {}],
    ['a reads_as_group count without such a line', [matchItemBody()], { reads_as_group: 1 }],
    ['back_to_inbox count beside the marks', [groupLineBody()], { back_to_inbox: 0 }],
    ['no_group_hint count beside the marks', [groupLineBody()], { no_group_hint: 1 }],
    ['no_group_hint without back_to_inbox', [groupLineBody({ back_to_inbox: false, no_group_hint: true })], {}],
    ['back_to_inbox on a line that is not the group\'s', [matchItemBody({ back_to_inbox: true })], {}],
    ['back_to_inbox on a group line of one record', [groupLineBody({ rows: [{ entry_id: 42, group_id: 4, child: null }] })], {}],
    ['group_level on a line with no row of the group', [matchItemBody({ group_level: true })], {}],
    ['group_level on a line of another group', [groupLineBody({ rows: [{ entry_id: 42, group_id: 5, child: null }, { entry_id: 43, group_id: 5, child: null }] })], {}],
    ['a row of the group on a line not marked group_level', [matchItemBody({ rows: [{ entry_id: 42, group_id: 4, child: null }] })], {}],
    ['a record twice on one line', [groupLineBody({ rows: [{ entry_id: 42, group_id: 4, child: null }, { entry_id: 42, group_id: 4, child: null }] })], {}],
    ['a record on the group\'s line and on its own', [groupLineBody(), matchItemBody({ line_id: 34 })], {}],
    ['changed set', [groupLineBody()], { changed: true }],
  ];
  it.each(notARelease)('refuses a release preview with %s', (_name, items, overrides) => {
    expect(releaseList(items, overrides)).toBeNull();
    expect(parseReleasePreview(releasePreviewBody({ matches: matchesBody(items, overrides) }), 4)).toBeNull();
  });

  it('reads a release line of one member (not the group as a whole) beside a group line', () => {
    const preview = releaseList([matchItemBody(), groupLineBody({ back_to_inbox: false, rows: [{ entry_id: 43, group_id: 4, child: null }] })]);
    expect(preview?.matches.map(match => [match.groupLevel, match.backToInbox])).toEqual([[false, false], [true, false]]);
  });
});

describe('merge-release: the confirmation code', () => {
  it('is read from the list and kept as it came', () => {
    expect(mergeList(matchesBody([matchItemBody()], { confirm_token: token('d') }))?.confirmToken).toBe(token('d'));
    expect(releaseList([groupLineBody()], { confirm_token: token('e') })?.confirmToken).toBe(token('e'));
  });

  const noCode: [string, unknown][] = [
    ['missing', undefined],
    ['empty', ''],
    ['too short', token().slice(1)],
    ['too long', `${token()}a`],
    ['in capitals', token('A')],
    ['not hex', token('g')],
    ['a number', 7],
  ];
  it.each(noCode)('a list whose code is %s is refused: nothing to confirm with', (_name, value) => {
    expect(parseMergePreview(unconfirmed(matchesBody([matchItemBody()], { confirm_token: value })), false)).toBeNull();
    expect(releaseList([groupLineBody()], { confirm_token: value })).toBeNull();
  });

  it('the answer to a plain merge is not marked changed, the answer to a confirming merge is', () => {
    expect(mergeList(matchesBody())).not.toBeNull();
    expect(mergeList(changedBody([matchItemBody()]))).toBeNull();
    expect(mergeList(matchesBody([matchItemBody()], { changed: undefined }))).toBeNull();
    expect(mergeList(changedBody([matchItemBody()]), true)?.confirmToken).toBe(token('b'));
    expect(mergeList(matchesBody(), true)).toBeNull();
  });

  it('a confirming merge can be told that no match is in the way any more; a plain merge cannot', () => {
    expect(parseMergePreview(unconfirmed(goneBody()), true)).toEqual({ kind: 'gone' });
    expect(parseMergePreview(unconfirmed(goneBody()), false)).toBeNull();
  });

  const notGone: [string, Record<string, unknown>][] = [
    ['no code', goneBody({ confirm_token: undefined })],
    ['not marked changed', goneBody({ changed: false })],
    ['a count beside the empty list', goneBody({ count: 1 })],
    ['a total that is not zero', goneBody({ outside_period: 1 })],
    ['members to fill', goneBody({ would_fill: [{ entry_id: 42, fields: ['name'] }] })],
    ['another confirmation', goneBody({ confirm: 'force' })],
  ];
  it.each(notGone)('refuses an empty list with %s', (_name, detail) => {
    expect(parseMergePreview(unconfirmed(detail), true)).toBeNull();
  });
});

describe('merge-release: the confirm dialog text', () => {
  it('lists one row per line with the statement date, the posting date and the signed amount', () => {
    const preview = mergeList(matchesBody())!;
    const view = matchPreviewView(preview, 'merge');
    expect(view.title).toBe('要先取消 1 筆帳單對應');
    expect(view.body).toBe('這些記錄已自動對到帳單。合併後會先取消下列對應，下次對帳時會重新嘗試配對。');
    expect(view.rows).toEqual([{
      lineId: 31, statement: '帳單日 2026/11/05', sub: '入帳日 2026/10/28', amount: formatMoney('-500.0000', 'TWD', { sign: true }),
      marks: [],
    }]);
    expect(view.notes).toEqual([REMATCH_NOTE]);
    expect(REMATCH_NOTE).toBe('重新配對的結果可能和現在不同。');
  });

  it('a release names the lines that go back to the inbox and the ones the inbox may not offer to regroup', () => {
    const preview = releaseList([groupLineBody(), groupLineBody({ line_id: 33, no_group_hint: true, rows: [{ entry_id: 44, group_id: 4, child: null }, { entry_id: 45, group_id: 4, child: null }] })])!;
    const view = matchPreviewView(preview, 'release');
    expect(view.title).toBe('要先取消 2 筆帳單對應');
    expect(view.body).toContain('分開後會先取消下列對應');
    expect(view.rows[0].sub).toBe('入帳日 2026/10/28 · 對到 2 筆記錄');
    expect(view.rows[0].marks).toEqual(['整組對一行', '會回到收件匣']);
    expect(view.notes).toEqual([
      '重新配對的結果可能和現在不同。',
      '帳單印成一行的群組，分開後那一行會回到收件匣。',
      '其中 1 行分開後，收件匣可能不會提示「併入拆帳」；如果這個商家有自動記帳規則，下次對帳可能會再記一筆。',
    ]);
    expect(BACK_TO_INBOX_NOTE).toBe('帳單印成一行的群組，分開後那一行會回到收件匣。');
  });

  it('counts the fee and discount children a line covers apart from the records', () => {
    const rows = [
      { entry_id: 42, group_id: 4, child: null },
      { entry_id: 43, group_id: 4, child: null },
      { entry_id: 60, group_id: null, child: 'fee' },
      { entry_id: 61, group_id: null, child: 'discount' },
    ];
    const preview = releaseList([groupLineBody({ rows }), otherLineBody({ rows: [{ entry_id: 50, group_id: null, child: null }, { entry_id: 62, group_id: null, child: 'fee' }] })])!;
    expect(preview.matches.map(match => [match.records, match.fees, match.discounts])).toEqual([[2, 1, 1], [1, 1, 0]]);
    expect(matchPreviewView(preview, 'release').rows.map(row => row.sub)).toEqual([
      '入帳日 2026/10/28 · 對到 2 筆記錄、1 筆手續費與 1 筆折扣',
      '入帳日 2026/10/28 · 對到 1 筆記錄與 1 筆手續費',
    ]);
  });

  it.each([
    [[1, 0, 0], null],
    [[0, 1, 0], null],
    [[0, 0, 1], null],
    [[2, 0, 0], '對到 2 筆記錄'],
    [[2, 1, 0], '對到 2 筆記錄與 1 筆手續費'],
    [[2, 0, 1], '對到 2 筆記錄與 1 筆折扣'],
    [[2, 1, 1], '對到 2 筆記錄、1 筆手續費與 1 筆折扣'],
    [[3, 2, 2], '對到 3 筆記錄、2 筆手續費與 2 筆折扣'],
    [[1, 1, 0], '對到 1 筆記錄與 1 筆手續費'],
    [[1, 0, 2], '對到 1 筆記錄與 2 筆折扣'],
    [[0, 2, 0], '對到 2 筆手續費'],
    [[0, 1, 1], '對到 1 筆手續費與 1 筆折扣'],
  ])('names what a line is matched to: %j → %s', ([records, fees, discounts], text) => {
    expect(matchedRowsText({ records, fees, discounts })).toBe(text);
  });

  it('says 這一行 when the only line is the one without a group hint', () => {
    const preview = releaseList([groupLineBody({ no_group_hint: true })])!;
    expect(matchPreviewView(preview, 'release').notes[2]).toBe(
      '這一行分開後，收件匣可能不會提示「併入拆帳」；如果這個商家有自動記帳規則，下次對帳可能會再記一筆。',
    );
  });

  it('a confirmed statement and a record outside the period are marked on the row and explained once', () => {
    const preview = mergeList(
      matchesBody([
        matchItemBody({ statement_status: 'reconciled' }),
        otherLineBody({ statement_status: 'reconciled', outside_period: true }),
        otherLineBody({ line_id: 35, statement_id: 8, statement_status: 'reconciled', rows: [{ entry_id: 51, group_id: null, child: null }] }),
      ]),
    )!;
    expect(preview.confirmedStatements).toBe(2);
    expect(preview.outsidePeriod).toBe(1);
    const view = matchPreviewView(preview, 'merge');
    expect(view.rows.map(row => row.marks)).toEqual([['帳單已確認'], ['帳單已確認', '不在帳單期間內'], ['帳單已確認']]);
    expect(view.notes).toEqual([
      '重新配對的結果可能和現在不同。',
      '其中 2 張帳單你已確認過。取消對應後帳單仍是「已確認」，但會標示「需重新檢查」；下次對帳若配不回去，會再出現待處理項目。帳單金額與已繳狀態不變。',
      '有 1 筆對應的記錄不在該帳單的期間內。重新配對之前，這張或前一張帳單對帳時可能出現「差額」。',
    ]);
  });

  it('a merge whose total reads as a statement line: the line is marked and the dialog says what the owner will find', () => {
    const preview = mergeList(matchesBody([matchItemBody({ amount: '-990.0000', reads_as_group: true }), otherLineBody({ amount: '-40.0000' })]))!;
    expect(preview.readsAsGroup).toBe(1);
    expect(preview.matches.map(match => match.readsAsGroup)).toEqual([true, false]);
    const view = matchPreviewView(preview, 'merge');
    expect(view.rows.map(row => row.marks)).toEqual([['會被當成整組金額'], []]);
    expect(view.notes).toEqual([
      '重新配對的結果可能和現在不同。',
      '合併後的總額和帳單上 1 行的金額太接近，系統會把那一行當成整組的金額，不會再配回原本那一筆。' +
        '那一行會回到收件匣（只有銀行有），這幾筆記錄會列在只有帳本有；可以在收件匣手動把那一行對回原本那一筆。',
    ]);
  });

  it('names the buttons by what the call does', () => {
    expect(confirmLabel('merge', true)).toBe('取消對應並合併');
    expect(confirmLabel('release', true)).toBe('取消對應並分開');
    expect(confirmLabel('release', false)).toBe('分開');
    expect(previewFailedText('merge')).toBe('讀不到要取消的帳單對應，現在不能合併。請重新載入後再試。');
  });
});

describe('merge-release: the release preview', () => {
  it('reads a preview with nothing to fill and no match', () => {
    expect(parseReleasePreview(releasePreviewBody(), 4)).toEqual({
      groupId: 4, name: '東京旅行', merchant: '成田機場', memberIds: [42, 43], remergeable: true, wouldFill: [], matches: null,
    });
  });

  it('reads the members to fill (fields in display order) and the matches', () => {
    const preview = parseReleasePreview(
      releasePreviewBody({
        remergeable: false,
        would_fill: [{ entry_id: 42, fields: ['merchant'] }, { entry_id: 43, fields: ['name', 'merchant'] }],
        matches: matchesBody([groupLineBody()], {
          would_fill: [{ entry_id: 42, fields: ['merchant'] }, { entry_id: 43, fields: ['name', 'merchant'] }],
        }),
      }),
      4,
    );
    expect(preview?.remergeable).toBe(false);
    expect(preview?.wouldFill).toEqual([{ entryId: 42, fields: ['merchant'] }, { entryId: 43, fields: ['name', 'merchant'] }]);
    expect(preview?.matches?.backToInbox).toBe(1);
    expect(fillText(['name', 'merchant'], preview!)).toBe('名稱「東京旅行」、商家「成田機場」');
    expect(fillText(['merchant'], preview!)).toBe('商家「成田機場」');
    expect(fillHead(2)).toBe('這 2 筆記錄沒有自己的名稱／商家，分開後會補上群組的，之後不會自動清掉：');
  });

  const broken: [string, Record<string, unknown>][] = [
    ['another group', releasePreviewBody({ group_id: 5 })],
    ['no members', releasePreviewBody({ member_ids: [] })],
    ['a member listed twice', releasePreviewBody({ member_ids: [42, 42] })],
    ['members out of order', releasePreviewBody({ member_ids: [43, 42] })],
    ['members to fill out of order', releasePreviewBody({ would_fill: [{ entry_id: 43, fields: ['name'] }, { entry_id: 42, fields: ['name'] }] })],
    ['fields to fill out of order', releasePreviewBody({ would_fill: [{ entry_id: 42, fields: ['merchant', 'name'] }] })],
    ['a field to fill named twice', releasePreviewBody({ would_fill: [{ entry_id: 42, fields: ['name', 'name'] }] })],
    ['matches that are a merge\'s (no row of this group, a line read as a group)', releasePreviewBody({ matches: matchesBody([matchItemBody({ reads_as_group: true })]) })],
    ['matches without a confirmation code', releasePreviewBody({ matches: matchesBody([groupLineBody()], { confirm_token: undefined }) })],
    ['remergeable missing', releasePreviewBody({ remergeable: undefined })],
    ['would_fill missing', releasePreviewBody({ would_fill: undefined })],
    ['a fill of a record outside the group', releasePreviewBody({ would_fill: [{ entry_id: 99, fields: ['name'] }] })],
    ['a fill of an unknown field', releasePreviewBody({ would_fill: [{ entry_id: 42, fields: ['amount'] }] })],
    ['a fill without fields', releasePreviewBody({ would_fill: [{ entry_id: 42, fields: [] }] })],
    ['a member filled twice', releasePreviewBody({ would_fill: [{ entry_id: 42, fields: ['name'] }, { entry_id: 42, fields: ['merchant'] }] })],
    ['a name to fill that the group does not have', releasePreviewBody({ name: null, would_fill: [{ entry_id: 42, fields: ['name'] }] })],
    ['a merchant to fill that is blank', releasePreviewBody({ merchant: '  ', would_fill: [{ entry_id: 42, fields: ['merchant'] }] })],
    ['matches missing', releasePreviewBody({ matches: undefined })],
    ['matches that do not hold together', releasePreviewBody({ matches: matchesBody([matchItemBody()], { count: 3 }) })],
    ['a name that is no text', releasePreviewBody({ name: 7 })],
    ['a description that is no text', releasePreviewBody({ description: 7 })],
    [
      'matches whose list of members to fill differs from the preview\'s',
      releasePreviewBody({ would_fill: [{ entry_id: 42, fields: ['name'] }], matches: matchesBody([groupLineBody()]) }),
    ],
  ];
  it.each(broken)('refuses a preview with %s', (_name, body) => {
    expect(parseReleasePreview(body, 4)).toBeNull();
  });

  it('refuses an answer that is no object', () => {
    expect(parseReleasePreview(null, 4)).toBeNull();
    expect(parseReleasePreview('ok', 4)).toBeNull();
  });
});

describe('merge-release: refusals in the owner\'s words', () => {
  const held = (actionId: number | null, also = 0) =>
    conflictError('statement_matched', {
      matches: [{ entry_id: 42, group_id: null, account_id: 3, statement_id: 7, line_id: 31, action_id: actionId }],
      also_automatic: also,
      how: 'A statement line is matched to these records by the owner or the policy; release the match first.',
    });

  it('a manual match with an action: where to revert it, and a link to the statement', () => {
    const problem = groupActionProblem(held(900), 'merge');
    expect(problem.text).toBe(
      '這筆記錄的帳單對應是手動處理的，要先撤銷。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。',
    );
    expect(problem.links).toEqual([{ label: '查看帳單', commands: ['/accounting/accounts', 3, 'statements', 7] }]);
  });

  it('a manual match without an action: says that nothing can revert it', () => {
    expect(groupActionProblem(held(null), 'release').text).toBe(
      '這筆記錄的帳單對應是手動處理的，但找不到可以撤銷的那一筆處理，所以不能分開。',
    );
    expect(groupActionProblem(held(null), 'merge').text).toContain('所以不能合併。');
  });

  it('mixed with automatic matches: says how many, and that they are listed after the revert', () => {
    expect(groupActionProblem(held(900, 2), 'release').text).toBe(
      '這筆記錄的帳單對應是手動處理的，要先撤銷。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。' +
        '另外有 2 筆自動對應；手動的那筆撤銷之後再試，會先列出要取消的對應。',
    );
  });

  it('two statements give two numbered links, each once', () => {
    const err = conflictError('statement_matched', {
      matches: [
        { entry_id: 42, group_id: null, account_id: 3, statement_id: 7, line_id: 31, action_id: 900 },
        { entry_id: 43, group_id: null, account_id: 3, statement_id: 7, line_id: 32, action_id: 900 },
        { entry_id: 44, group_id: null, account_id: 5, statement_id: 9, line_id: 40, action_id: null },
      ],
      also_automatic: 0,
      how: '',
    });
    const problem = groupActionProblem(err, 'merge');
    expect(problem.links).toEqual([
      { label: '查看帳單 1', commands: ['/accounting/accounts', 3, 'statements', 7] },
      { label: '查看帳單 2', commands: ['/accounting/accounts', 5, 'statements', 9] },
    ]);
    expect(problem.text).toContain('要先撤銷');
    expect(problem.text).toContain('找不到可以撤銷的那一筆處理');
  });

  it('a statement_matched body that does not hold together still says where to revert, without links', () => {
    const problem = groupActionProblem(conflictError('statement_matched', { matches: [] }), 'merge');
    expect(problem.text).toContain('提醒中心 › 待處理 › 已處理');
    expect(problem.links).toEqual([]);
    expect(parseStatementMatched(conflictError('statement_matched', { matches: [{ entry_id: 42 }], also_automatic: 0 }))).toBeNull();
  });

  it('a match the portfolio feed stands behind: one sentence for every reason, and a link to the statement', () => {
    const settlement = (reason: string) =>
      conflictError('settlement_matched', {
        matches: [{ entry_id: 42, group_id: 4, account_id: 3, statement_id: 7, line_id: 31, reason }],
        how: 'x',
      });
    const links = [{ label: '查看帳單', commands: ['/accounting/accounts', 3, 'statements', 7] }];
    for (const reason of ['settlement_line', 'dividend_line', 'dividend_twin']) {
      expect(groupActionProblem(settlement(reason), 'release')).toEqual({
        text: '這些記錄對到的是證券交割或股利。分開後，系統下次對帳可能會自己再記一筆，或刪掉已記的股利，所以這裡不能分開。',
        links,
      });
    }
    expect(groupActionProblem(settlement('settlement_line'), 'merge').text).toBe(
      '這些記錄對到的是證券交割或股利。合併後，系統下次對帳可能會自己再記一筆，或刪掉已記的股利，所以這裡不能合併。',
    );
    // a reason the app does not know: the sentence, and no link built from a body it cannot vouch for
    expect(groupActionProblem(settlement('other'), 'merge').links).toEqual([]);
  });

  const coded: [string, string | undefined, 'merge' | 'release', string][] = [
    ['invoice_linked', '{"group_id": 4, "invoice_id": 12, "how": "Unlink"}', 'release', '這組記錄連著一張電子發票。請先在記錄頁的發票卡片按「解除連結」，或改連到其中一筆，再分開。'],
    ['already_grouped', 'entry 43 already belongs to group 9', 'merge', '選的記錄裡有一筆已經在別的群組裡；請重新載入後再選。（「晚餐」）'],
    ['not_mergeable', 'child: entry 43', 'merge', '手續費或折扣這類附帶記錄不能合併；請改選它所屬的那筆記錄。（「晚餐」）'],
    ['not_mergeable', 'transfer: entry 50', 'merge', '轉帳的記錄不能合併。'],
    ['not_mergeable', 'kind: entry 50 (reward)', 'merge', '回饋、利息、手續費、退款、餘額調整這類系統記錄不能合併。'],
    ['not_mergeable', 'scheduled: entry 50', 'merge', '排程產生的記錄不能合併。'],
    ['not_mergeable', 'currency: the entries are in JPY, TWD; one merge holds one currency', 'merge', '幣別不同的記錄不能合併成一組。'],
    ['not_mergeable', 'date_span: the entry dates run from 2026-10-01 to 2026-10-20; one merge spans at most 7 days', 'merge', '這些記錄的日期相差超過 7 天，不能合併成一組。'],
    ['not_mergeable', 'weather: entry 50', 'merge', '這些記錄不能合併成一組。'],
    ['not_releasable', 'child: entry 50', 'release', '這個群組裡有附帶記錄（手續費或折扣），不能分開。'],
    ['not_releasable', 'transfer: entry 50', 'release', '這個群組裡有轉帳的記錄，不能分開。'],
    ['not_releasable', 'kind: entry 50 (reward)', 'release', '這個群組裡有回饋、利息、手續費、退款或餘額調整這類系統記錄，不能分開。'],
    ['not_releasable', 'weather: entry 50', 'release', '這個群組不能分開。'],
    ['group_scheduled', 'group 4 belongs to a schedule', 'release', '排程產生的群組不能分開；要改請到排程。'],
    ['retry', 'a statement of these matches is being reconciled; try again', 'merge', '記錄或帳單對應剛剛有變動，沒有寫入任何東西。請再按一次合併。'],
    ['retry', 'split 4 changed concurrently; read it again', 'release', '記錄或帳單對應剛剛有變動，沒有寫入任何東西。'],
    ['locked_until_cutover', undefined, 'merge', 'MOZE 匯入資料，切換後可編輯'],
    ['matches_unconfirmed', 'not json', 'release', '讀不到要取消的帳單對應，現在不能分開。請重新載入後再試。'],
  ];
  it.each(coded)('%s (%s) on %s', (code, detail, action, text) => {
    const problem = groupActionProblem(conflictError(code, detail), action, id => (id === 43 ? '晚餐' : null));
    expect(problem).toEqual({ text, links: [] });
  });

  it('a record or a group that is gone (404)', () => {
    const gone = new HttpErrorResponse({ status: 404, error: { code: 'not_found', message: 'entry 43 not found' } });
    expect(groupActionProblem(gone, 'merge').text).toBe('選的記錄有一筆已經不存在；請重新載入後再選。');
    expect(groupActionProblem(gone, 'release').text).toBe('這個群組已經不存在；請重新載入。');
  });

  it('a 403 says that this permission cannot do it; a network failure and a server error keep the app\'s usual line', () => {
    const forbidden = new HttpErrorResponse({ status: 403, error: { message: 'scope' } });
    expect(groupActionProblem(forbidden, 'release')).toEqual({ text: '目前的權限不能分開記錄。', links: [] });
    expect(groupActionProblem(forbidden, 'merge').text).toBe('目前的權限不能合併記錄。');
    expect(groupActionProblem(new HttpErrorResponse({ status: 0 }), 'merge').text).toBe('無法連線到伺服器');
    expect(groupActionProblem(new HttpErrorResponse({ status: 500 }), 'merge').text).toBe('儲存失敗，請稍後再試');
  });
});

describe('merge-release: what can be merged', () => {
  const anchor = makeEntry({ id: 42, entry_date: '2026-10-10', account_id: 1, currency: 'TWD' });

  it('keeps top-level 支出 / 收入 / 應收 / 應付 rows in no group, no transfer, no schedule, not locked', () => {
    expect(mergeable(makeEntry())).toBe(true);
    expect(mergeable(makeEntry({ kind: 'receivable' }))).toBe(true);
    expect(mergeable(makeEntry({ kind: 'reward' }))).toBe(false);
    expect(mergeable(makeEntry({ kind: 'transfer_out' }))).toBe(false);
    expect(mergeable(makeEntry({ parent_entry_id: 3 }))).toBe(false);
    expect(mergeable(makeEntry({ transfer_group_id: 'x' }))).toBe(false);
    expect(mergeable(makeEntry({ locked: true }))).toBe(false);
    expect(mergeable(makeEntry({ source: 'schedule' }))).toBe(false);
    expect(mergeable(makeEntry({ group: { id: 4, kind: 'split', name: null, merchant: null, description: null, count: 2, total: '0', currency: 'TWD' } }))).toBe(false);
  });

  it('lists the other records in the same currency within 7 days: nearest date, then the same account, then newest', () => {
    const rows = mergeCandidates(anchor, [
      anchor,
      makeEntry({ id: 50, entry_date: '2026-10-17', account_id: 1 }),
      makeEntry({ id: 51, entry_date: '2026-10-18', account_id: 1 }),
      makeEntry({ id: 52, entry_date: '2026-10-10', account_id: 2 }),
      makeEntry({ id: 53, entry_date: '2026-10-10', account_id: 1 }),
      makeEntry({ id: 54, entry_date: '2026-10-10', account_id: 1 }),
      makeEntry({ id: 55, entry_date: '2026-10-09', currency: 'JPY' }),
      makeEntry({ id: 56, entry_date: '2026-10-03', account_id: 2 }),
      makeEntry({ id: 57, entry_date: '2026-10-11', kind: 'reward' }),
    ]);
    expect(rows.map(row => row.id)).toEqual([54, 53, 52, 50, 56]);
  });

  it('measures the span of the picked dates', () => {
    expect(spanDays(['2026-10-10'])).toBe(0);
    expect(spanDays(['2026-10-12', '2026-10-05', '2026-10-10'])).toBe(7);
    expect(spanDays(['2026-10-03', '2026-10-17'])).toBe(14);
  });
});

describe('merge-release: after the write', () => {
  const released = [
    { entry_id: 42, group_id: 4, account_id: 3, statement_id: 7, line_id: 32 },
    { entry_id: 43, group_id: 4, account_id: 3, statement_id: 7, line_id: 32 },
    { entry_id: 44, group_id: null, account_id: 5, statement_id: 9, line_id: 40 },
  ];

  it('counts lines once and names each statement once', () => {
    expect(releasedLineCount(released)).toBe(2);
    expect(releasedStatements(released)).toEqual([{ accountId: 3, statementId: 7 }, { accountId: 5, statementId: 9 }]);
    expect(releasedStatements([])).toEqual([]);
  });

  it('says what happened to the freed matches', () => {
    expect(releasedLine(0, { state: 'none' })).toBeNull();
    expect(releasedLine(2, { state: 'none' })).toBe('已取消 2 筆對應，下次對帳時會重新嘗試配對。');
    expect(releasedLine(2, { state: 'running' })).toBe('已取消 2 筆對應，正在重新對帳…');
    expect(releasedLine(2, { state: 'done', total: 2, failed: 0 })).toBe(
      '已取消 2 筆對應，相關的 2 張帳單已經重新對過；配對結果可能和原本不同，請到收件匣確認。',
    );
    expect(releasedLine(2, { state: 'done', total: 2, failed: 1 })).toBe(
      '已取消 2 筆對應，但有 1 張帳單沒有重新對過；下次對帳時會重新嘗試配對。',
    );
  });

  it('names the members a release filled and what 復原 covers', () => {
    const label = (id: number) => (id === 42 ? '機票 −$1,200' : '計程車 −$300');
    expect(filledLine([{ entry_id: 42, fields: ['name', 'merchant'] }, { entry_id: 43, fields: ['merchant'] }], label)).toBe(
      '這 2 筆原本沒有自己的名稱或商家，已補上群組的：機票 −$1,200（名稱、商家）、計程車 −$300（商家）。',
    );
    expect(filledLine([], label)).toBeNull();
    expect(undoScopeLine('merge')).toBe('復原只會把群組拆開，帳單對應要等下次對帳。');
    expect(undoScopeLine('release')).toBe('復原只會把群組合回去，帳單對應要等下次對帳。');
  });

  it('a 復原 the server answers with a confirmation request sends the owner to the page with the dialog', () => {
    const again = conflictError('matches_unconfirmed', matchesBody());
    expect(undoFailedText(again, 'merge')).toBe('復原沒成功：這些記錄又對到帳單了。請到群組頁按「分開」，會先列出要取消的對應。');
    expect(undoFailedText(again, 'release')).toBe(
      '復原沒成功：這些記錄又對到帳單了。請到其中一筆的記錄頁按「與其他記錄合併」，會先列出要取消的對應。',
    );
    expect(undoFailedText(conflictError('not_mergeable', 'date_span: x'), 'release')).toBe(
      '復原沒成功：這些記錄的日期相差超過 7 天，不能合併成一組。',
    );
  });
});
