import { HttpErrorResponse } from '@angular/common/http';

/**
 * Invented server bodies of 合併 / 分開 for specs. Every field name of the preview contract is written here and
 * nowhere else in the specs, so a rename is a change to this file and to the parser block in `merge-release.ts`.
 */

/** One item of `matches_unconfirmed.matches`: a line of statement 7 (account 3) matched to entry 42. */
export function matchItemBody(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    statement_id: 7,
    account_id: 3,
    statement_date: '2026-11-05',
    statement_status: 'open',
    line_id: 31,
    line_date: '2026-10-28',
    amount: '-500.0000',
    currency: 'TWD',
    group_level: false,
    back_to_inbox: false,
    no_group_hint: false,
    outside_period: false,
    reads_as_group: false,
    rows: [{ entry_id: 42, group_id: null, child: null }],
    ...overrides,
  };
}

/** Another line (34), matched to another record (50): a record is matched to one line only. */
export function otherLineBody(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return matchItemBody({ line_id: 34, rows: [{ entry_id: 50, group_id: null, child: null }], ...overrides });
}

/** An invented `confirm_token` (64 lowercase hex characters); `token('b')` is another one. */
export function token(fill = 'a'): string {
  return `0000${fill.repeat(60)}`;
}

/**
 * The detail of `matches_unconfirmed` (and the `matches` of the release preview); the counts follow the items. As the
 * answer to a call without the confirmation: `changed` false.
 */
export function matchesBody(items: Record<string, unknown>[] = [matchItemBody()], overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    count: items.length,
    matches: items,
    rematch_may_differ: true,
    back_to_inbox: items.filter(item => item['back_to_inbox'] === true).length,
    no_group_hint: items.filter(item => item['no_group_hint'] === true).length,
    confirmed_statements: new Set(items.filter(item => item['statement_status'] === 'reconciled').map(item => item['statement_id'])).size,
    outside_period: items.filter(item => item['outside_period'] === true).length,
    reads_as_group: items.filter(item => item['reads_as_group'] === true).length,
    would_fill: [],
    confirm: 'release_matches',
    confirm_token: token(),
    changed: false,
    ...overrides,
  };
}

/** What a confirming merge is answered when its code is not the code of the matches now: the new list, `changed`. */
export function changedBody(items: Record<string, unknown>[], overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return matchesBody(items, { confirm_token: token('b'), changed: true, ...overrides });
}

/** What a confirming call is answered when no match is in the way any more. */
export function goneBody(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return changedBody([], { confirm_token: token('c'), ...overrides });
}

/** A line matched to group 4 as a whole (two records), which goes back to the inbox when the group is released. */
export function groupLineBody(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return matchItemBody({
    line_id: 32,
    amount: '-1500.0000',
    group_level: true,
    back_to_inbox: true,
    rows: [{ entry_id: 42, group_id: 4, child: null }, { entry_id: 43, group_id: 4, child: null }],
    ...overrides,
  });
}

/** `GET /splits/4/release-preview` of a two-member group with nothing to fill and no match. */
export function releasePreviewBody(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    group_id: 4,
    name: '東京旅行',
    merchant: '成田機場',
    description: null,
    member_ids: [42, 43],
    remergeable: true,
    would_fill: [],
    matches: null,
    ...overrides,
  };
}

/**
 * shared_lib's 409 body, as the recorded answers under `contracts/merge-release` have it: `message` is `<code>` or
 * `<code>: <detail>` (a JSON detail is serialised).
 */
export function conflictBody(code: string, detail?: unknown): { code: number; message: string; trace_id: null } {
  const text = detail === undefined ? code : `${code}: ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`;
  return { code: 409, message: text, trace_id: null };
}

export function conflictError(code: string, detail?: unknown): HttpErrorResponse {
  return new HttpErrorResponse({ status: 409, statusText: 'Conflict', error: conflictBody(code, detail) });
}

export const CONFLICT = { status: 409, statusText: 'Conflict' };
