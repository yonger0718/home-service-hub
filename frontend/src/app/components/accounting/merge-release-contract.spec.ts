import { describe, expect, it } from 'vitest';

import { SplitMergeResult, SplitReleaseResult } from '../../models/accounting.model';
import {
  MatchPreview,
  ReleasePreview,
  fillText,
  filledLine,
  groupActionProblem,
  isMatchesUnconfirmed,
  matchPreviewView,
  parseMergePreview,
  parseReleasePreview,
  parseSettlementMatched,
  parseStatementMatched,
  releasedLineCount,
  releasedStatements,
} from './merge-release';
import { CONTRACT, CONTRACT_INDEX, contractError } from './testing/merge-release-contract';

/**
 * The parsers and sentences against the bodies the service really sends (`contracts/merge-release`, recorded and
 * guarded by the service's own test). The other specs build bodies by hand and prove what the parser refuses; this
 * one proves that it takes what is real. A rule of the parser the service does not keep fails here.
 *
 * Ids, dates and amounts are read from the fixture where a test needs them: the files are regenerated, and a new
 * id must not break a test that is about the shape.
 */

const REMATCH = '重新配對的結果可能和現在不同。';
const BACK = '帳單印成一行的群組，分開後那一行會回到收件匣。';

/** The `detail` of a coded 409 fixture, as the service serialised it. */
function detail(name: string): Record<string, unknown> {
  return CONTRACT[name].detail as Record<string, unknown>;
}

function body<T>(name: string): T {
  return CONTRACT[name].body as T;
}

/** The release preview of a 200 fixture, parsed for the group the request asked for. */
function releasePreview(name: string): ReleasePreview | null {
  const answer = body<{ group_id: number }>(name);
  expect(CONTRACT[name].request.path).toBe(`/splits/${answer.group_id}/release-preview`);
  return parseReleasePreview(answer, answer.group_id);
}

function mergeList(name: string, confirming: boolean): MatchPreview | null {
  const ask = parseMergePreview(contractError(name), confirming);
  return ask?.kind === 'list' ? ask.preview : null;
}

const marks = (preview: MatchPreview, action: 'merge' | 'release') => matchPreviewView(preview, action).rows.map(row => row.marks);

describe('merge-release contract: the files', () => {
  it('reads every scenario the service records, and no other', () => {
    expect(Object.keys(CONTRACT).sort()).toEqual([...CONTRACT_INDEX].sort());
    for (const [name, fixture] of Object.entries(CONTRACT)) {
      expect(fixture.scenario).toBe(name);
    }
  });

  it('a coded refusal is the service\'s error body: the code and the detail are in its message', () => {
    for (const fixture of Object.values(CONTRACT).filter(item => item.status === 409)) {
      const wire = fixture.body as { code: number; message: string };
      expect(wire.code).toBe(409);
      expect(wire.message.startsWith(`${fixture.code}: `)).toBe(true);
      expect(JSON.parse(wire.message.slice(`${fixture.code}: `.length))).toEqual(fixture.detail);
    }
  });
});

describe('merge-release contract: a merge with matches in the way', () => {
  it('the plain merge\'s list: two member-level lines on two statements, one read as the group, and the code', () => {
    const name = 'merge-409-matches-unconfirmed';
    expect(CONTRACT[name].request.query).toEqual({});
    expect(isMatchesUnconfirmed(contractError(name))).toBe(true);
    const preview = mergeList(name, false);
    expect(preview).not.toBeNull();
    expect(preview!.count).toBe(2);
    expect(preview!.confirmToken).toBe(detail(name)['confirm_token']);
    expect(preview!.confirmToken).toMatch(/^[0-9a-f]{64}$/);
    expect([preview!.readsAsGroup, preview!.backToInbox, preview!.noGroupHint, preview!.confirmedStatements, preview!.outsidePeriod]).toEqual([1, 0, 0, 0, 0]);
    expect(new Set(preview!.matches.map(match => match.statementId)).size).toBe(2);
    expect(preview!.wouldFill).toEqual([]);
    expect(marks(preview!, 'merge')).toEqual([['會被當成整組金額'], []]);
    const view = matchPreviewView(preview!, 'merge');
    expect(view.title).toBe('要先取消 2 筆帳單對應');
    expect(view.notes[0]).toBe(REMATCH);
    expect(view.notes[1]).toContain('合併後的總額和帳單上 1 行的金額太接近');
    expect(view.notes.length).toBe(2);
    // it is the answer to a plain call: read as the answer to a confirming one it is refused
    expect(parseMergePreview(contractError(name), true)).toBeNull();
  });

  it('the confirmation sent back is that list\'s code, and the 201 names what was released', () => {
    const sent = CONTRACT['merge-201'].request;
    expect(sent.query).toEqual({ release_matches: 'true', confirm_token: detail('merge-409-matches-unconfirmed')['confirm_token'] });
    expect(sent.json).toEqual(CONTRACT['merge-409-matches-unconfirmed'].request.json);
    const answer = body<SplitMergeResult>('merge-201');
    expect(CONTRACT['merge-201'].status).toBe(201);
    expect(Object.keys(answer).sort()).toEqual(['description', 'group_id', 'member_ids', 'merchant', 'name', 'released_matches']);
    expect(answer.released_matches.map(match => Object.keys(match).sort())).toEqual(
      answer.released_matches.map(() => ['account_id', 'entry_id', 'group_id', 'line_id', 'statement_id']),
    );
    expect(releasedLineCount(answer.released_matches)).toBe(2);
    expect(releasedStatements(answer.released_matches)).toEqual(
      answer.released_matches.map(match => ({ accountId: match.account_id, statementId: match.statement_id })),
    );
  });

  it('a confirming merge answered with a changed list: read only as that, with the new code', () => {
    const name = 'merge-409-confirm-changed';
    expect(CONTRACT[name].request.query['release_matches']).toBe('true');
    const preview = mergeList(name, true);
    expect(preview).not.toBeNull();
    expect(preview!.count).toBe(2);
    expect(preview!.confirmToken).toBe(detail(name)['confirm_token']);
    expect(preview!.confirmToken).not.toBe(CONTRACT[name].request.query['confirm_token']);
    expect(marks(preview!, 'merge')).toEqual([[], []]);
    expect(parseMergePreview(contractError(name), false)).toBeNull();
  });

  it('a confirming merge answered that no match is in the way any more', () => {
    const name = 'merge-409-confirm-gone';
    expect(isMatchesUnconfirmed(contractError(name))).toBe(true);
    expect(parseMergePreview(contractError(name), true)).toEqual({ kind: 'gone' });
    expect(parseMergePreview(contractError(name), false)).toBeNull();
  });
});

describe('merge-release contract: the release preview', () => {
  it('without matches: the members to fill, in the service\'s order', () => {
    const name = 'release-preview-200-fill';
    const answer = body<{ member_ids: number[]; would_fill: { entry_id: number; fields: string[] }[]; name: string; merchant: string }>(name);
    const preview = releasePreview(name);
    expect(preview).not.toBeNull();
    expect(preview!.matches).toBeNull();
    expect(preview!.memberIds).toEqual(answer.member_ids);
    expect(preview!.remergeable).toBe(true);
    expect(preview!.wouldFill).toEqual(answer.would_fill.map(item => ({ entryId: item.entry_id, fields: item.fields })));
    expect(preview!.wouldFill.map(item => item.fields)).toEqual([['name', 'merchant'], ['merchant'], ['name']]);
    expect(fillText(['name', 'merchant'], preview!)).toBe(`名稱「${answer.name}」、商家「${answer.merchant}」`);
  });

  it('a group printed as one line: matched to the group as a whole, back to the inbox, with the code and the fills', () => {
    const name = 'release-preview-200-group-line';
    const preview = releasePreview(name);
    expect(preview).not.toBeNull();
    const matches = preview!.matches!;
    expect(matches.count).toBe(1);
    expect(matches.confirmToken).toBe(body<{ matches: { confirm_token: string } }>(name).matches.confirm_token);
    expect([matches.backToInbox, matches.noGroupHint, matches.readsAsGroup]).toEqual([1, 0, 0]);
    expect(matches.wouldFill).toEqual(preview!.wouldFill);
    expect(preview!.wouldFill.length).toBe(2);
    const view = matchPreviewView(matches, 'release');
    expect(view.rows.map(row => row.marks)).toEqual([['整組對一行', '會回到收件匣']]);
    expect(view.rows[0].sub.endsWith(' · 對到 2 筆記錄')).toBe(true);
    expect(view.notes).toEqual([REMATCH, BACK]);
  });

  it('a line the inbox cannot offer again, covering a member\'s fee child too', () => {
    const name = 'release-preview-200-no-group-hint';
    const preview = releasePreview(name);
    expect(preview).not.toBeNull();
    const matches = preview!.matches!;
    expect([matches.count, matches.backToInbox, matches.noGroupHint]).toEqual([1, 1, 1]);
    // the fee child is a row of the line, named apart from the group's two members
    expect(preview!.memberIds.length).toBe(2);
    expect([matches.matches[0].records, matches.matches[0].fees, matches.matches[0].discounts]).toEqual([2, 1, 0]);
    const view = matchPreviewView(matches, 'release');
    expect(view.rows[0].sub.endsWith(' · 對到 2 筆記錄與 1 筆手續費')).toBe(true);
    expect(view.rows.map(row => row.marks)).toEqual([['整組對一行', '會回到收件匣']]);
    expect(view.notes).toEqual([
      REMATCH,
      BACK,
      '這一行分開後，收件匣可能不會提示「併入拆帳」；如果這個商家有自動記帳規則，下次對帳可能會再記一筆。',
    ]);
  });

  it('member-level lines of one confirmed statement, one record outside its period', () => {
    const name = 'release-preview-200-confirmed-outside-period';
    const preview = releasePreview(name);
    expect(preview).not.toBeNull();
    const matches = preview!.matches!;
    expect([matches.count, matches.confirmedStatements, matches.outsidePeriod, matches.backToInbox]).toEqual([2, 1, 1, 0]);
    expect(matches.matches.map(match => [match.groupLevel, match.statementConfirmed, match.records])).toEqual([[false, true, 1], [false, true, 1]]);
    expect(marks(matches, 'release')).toEqual([['帳單已確認'], ['帳單已確認', '不在帳單期間內']]);
    const notes = matchPreviewView(matches, 'release').notes;
    expect(notes.length).toBe(3);
    expect(notes[1]).toContain('其中 1 張帳單你已確認過。');
    expect(notes[2]).toContain('有 1 筆對應的記錄不在該帳單的期間內。');
  });
});

describe('merge-release contract: the release', () => {
  it('the plain release asks with the list and the code the preview showed', () => {
    const name = 'release-409-matches-unconfirmed';
    expect(isMatchesUnconfirmed(contractError(name))).toBe(true);
    expect(detail(name)).toEqual(body<{ matches: unknown }>('release-preview-200-group-line').matches);
  });

  it('the confirmation sent back is the preview\'s code, and the 200 names what was filled and released', () => {
    const shown = body<{ matches: { confirm_token: string }; would_fill: unknown }>('release-preview-200-group-line');
    expect(CONTRACT['release-200'].request.query).toEqual({ release_matches: 'true', confirm_token: shown.matches.confirm_token });
    const answer = body<SplitReleaseResult>('release-200');
    expect(CONTRACT['release-200'].status).toBe(200);
    expect(Object.keys(answer).sort()).toEqual([
      'description', 'filled', 'group_id', 'member_ids', 'merchant', 'name', 'released_matches', 'remergeable',
    ]);
    expect(answer.remergeable).toBe(true);
    expect(answer.filled).toEqual(shown.would_fill);
    // one line matched to the two members of the group: one line, one statement
    expect(answer.released_matches.length).toBe(2);
    expect(releasedLineCount(answer.released_matches)).toBe(1);
    expect(releasedStatements(answer.released_matches)).toEqual([
      { accountId: answer.released_matches[0].account_id, statementId: answer.released_matches[0].statement_id },
    ]);
    expect(filledLine(answer.filled, id => `#${id}`)).toBe(
      `這 2 筆原本沒有自己的名稱或商家，已補上群組的：#${answer.filled[0].entry_id}（名稱）、#${answer.filled[1].entry_id}（商家）。`,
    );
  });
});

describe('merge-release contract: refusals that name a match', () => {
  const link = (match: { account_id: number; statement_id: number }) => [
    { label: '查看帳單', commands: ['/accounting/accounts', match.account_id, 'statements', match.statement_id] },
  ];
  const first = (name: string) => (detail(name)['matches'] as { account_id: number; statement_id: number; action_id?: number | null }[])[0];

  it('a match an owner action holds: the way to revert it, and the statement', () => {
    const name = 'release-409-statement-matched-action';
    const held = parseStatementMatched(contractError(name));
    expect(held).not.toBeNull();
    expect(held!.alsoAutomatic).toBe(0);
    expect(held!.matches.length).toBe(2);
    expect(held!.matches.every(match => match.actionId === first(name).action_id && match.actionId !== null)).toBe(true);
    expect(groupActionProblem(contractError(name), 'release')).toEqual({
      text: '這筆記錄的帳單對應是手動處理的，要先撤銷。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。',
      links: link(first(name)),
    });
  });

  it('a match the owner made by hand, beside an automatic one', () => {
    const name = 'merge-409-statement-matched-owner';
    const held = parseStatementMatched(contractError(name));
    expect(held).not.toBeNull();
    expect(held!.matches.map(match => match.actionId)).toEqual([null]);
    expect(held!.alsoAutomatic).toBe(1);
    expect(groupActionProblem(contractError(name), 'merge')).toEqual({
      text:
        '這筆記錄的帳單對應是手動處理的，但找不到可以撤銷的那一筆處理，所以不能合併。' +
        '另外有 1 筆自動對應；手動的那筆撤銷之後再試，會先列出要取消的對應。',
      links: link(first(name)),
    });
  });

  it.each([
    ['release-preview-409-settlement-line', 'settlement_line', 'release', '分開'],
    ['merge-409-settlement-dividend-line', 'dividend_line', 'merge', '合併'],
    ['merge-409-settlement-dividend-twin', 'dividend_twin', 'merge', '合併'],
  ] as const)('%s: the reason %s is known, the sentence and the statement link', (name, reason, action, verb) => {
    const held = parseSettlementMatched(contractError(name));
    expect(held).not.toBeNull();
    expect(new Set(held!.matches.map(match => match.reason))).toEqual(new Set([reason]));
    expect(groupActionProblem(contractError(name), action)).toEqual({
      text: `這些記錄對到的是證券交割或股利。${verb}後，系統下次對帳可能會自己再記一筆，或刪掉已記的股利，所以這裡不能${verb}。`,
      links: link(first(name)),
    });
  });
});
