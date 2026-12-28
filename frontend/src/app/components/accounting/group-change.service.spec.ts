import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SplitMergeResult, SplitReleaseResult } from '../../models/accounting.model';
import { AccountingService } from '../../services/accounting.service';
import { ToastService } from '../../services/toast.service';
import { GroupChangeService } from './group-change.service';
import { CONFLICT, conflictBody, matchesBody } from './testing/merge-release-fixtures';

const RELEASED = [
  { entry_id: 42, group_id: 4, account_id: 3, statement_id: 7, line_id: 32 },
  { entry_id: 43, group_id: 4, account_id: 3, statement_id: 7, line_id: 32 },
  { entry_id: 44, group_id: null, account_id: 5, statement_id: 9, line_id: 40 },
];

function mergeResult(over: Partial<SplitMergeResult> = {}): SplitMergeResult {
  return { group_id: 8, member_ids: [42, 43], name: '午餐', merchant: '測試餐廳', description: null, released_matches: [], ...over };
}

function releaseResult(over: Partial<SplitReleaseResult> = {}): SplitReleaseResult {
  return {
    group_id: 4, member_ids: [42, 43], name: '東京旅行', merchant: '成田機場', description: '整趟行程', remergeable: true,
    filled: [], released_matches: [], ...over,
  };
}

const RECONCILE_7 = '/api/accounting/accounts/3/statements/7/reconcile';
const RECONCILE_9 = '/api/accounting/accounts/5/statements/9/reconcile';
const RECONCILED = { claims: 1, cases_opened: [], explained: 0, unmatched_entries: 0, skipped: null, policy: { applied: 0, proposed: 0 } };

describe('GroupChangeService (after 合併 / 分開)', () => {
  let svc: GroupChangeService;
  let toast: ToastService;
  let http: HttpTestingController;
  let changed: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    TestBed.resetTestingModule();
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting()] });
    svc = TestBed.inject(GroupChangeService);
    toast = TestBed.inject(ToastService);
    http = TestBed.inject(HttpTestingController);
    changed = vi.spyOn(TestBed.inject(AccountingService), 'markEntriesChanged');
  });

  afterEach(() => http.verify());

  const runUndo = () => toast.runAction(toast.current()!.id);
  const label = (id: number) => (id === 42 ? '機票 −$1,200' : '計程車 −$300');

  it('a merge without freed matches: the notice, 完成 with 復原, no reconcile', () => {
    svc.merged(mergeResult());
    expect(svc.outcome()).toEqual({ action: 'merge', memberIds: [42, 43], heading: '已把 2 筆記錄合併成一組。', lines: [] });
    expect(toast.current()).toEqual(
      expect.objectContaining({ kind: 'done', text: '已合併成一組（2 筆）', action: expect.objectContaining({ label: '復原' }) }),
    );
    http.expectNone(() => true);
  });

  it('freed matches: each statement is reconciled once, then the notice says so and what 復原 covers', () => {
    svc.merged(mergeResult({ released_matches: RELEASED }));
    expect(svc.outcome()?.lines).toEqual(['已取消 2 筆對應，正在重新對帳…', '復原只會把群組拆開，帳單對應要等下次對帳。']);
    const first = http.expectOne(RECONCILE_7);
    const second = http.expectOne(RECONCILE_9);
    expect(first.request.method).toBe('POST');
    first.flush(RECONCILED);
    second.flush(RECONCILED);
    expect(svc.outcome()?.lines).toEqual([
      '已取消 2 筆對應，相關的 2 張帳單已經重新對過；配對結果可能和原本不同，請到收件匣確認。',
      '復原只會把群組拆開，帳單對應要等下次對帳。',
    ]);
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it('a reconcile that fails or re-derives nothing is counted and not sent again', () => {
    svc.merged(mergeResult({ released_matches: RELEASED }));
    http.expectOne(RECONCILE_7).flush({ ...RECONCILED, skipped: 'parse_review' });
    http.expectOne(RECONCILE_9).flush({ code: 'conflict', message: 'reconcile_busy' }, CONFLICT);
    expect(svc.outcome()?.lines[0]).toBe('已取消 2 筆對應，但有 2 張帳單沒有重新對過；下次對帳時會重新嘗試配對。');
    http.expectNone(() => true);
  });

  it('復原 of a merge releases the new group without a confirmation, closes the notice and tells open pages', () => {
    svc.merged(mergeResult());
    const before = svc.undone();
    runUndo();
    expect(toast.current()).toEqual(expect.objectContaining({ kind: 'progress', text: '復原中…' }));
    const request = http.expectOne('/api/accounting/splits/8/release');
    expect(request.request.method).toBe('POST');
    expect(request.request.params.keys()).toEqual([]);
    request.flush(releaseResult({ group_id: 8 }));
    expect(toast.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已復原：群組已拆開', action: null }));
    expect(svc.outcome()).toBeNull();
    expect(svc.undone()).toBe(before + 1);
  });

  it('復原 of a merge whose records were matched again: an error that names the page with the dialog, nothing resent', () => {
    svc.merged(mergeResult());
    runUndo();
    http.expectOne('/api/accounting/splits/8/release').flush(conflictBody('matches_unconfirmed', matchesBody()), CONFLICT);
    expect(toast.current()).toEqual(
      expect.objectContaining({ kind: 'error', text: '復原沒成功：這些記錄又對到帳單了。請到群組頁按「分開」，會先列出要取消的對應。', action: null }),
    );
    expect(svc.outcome()).not.toBeNull();
    http.expectNone(() => true);
  });

  it('a release: what was filled, and 復原 merges the former members back with the group\'s three fields', () => {
    svc.released(releaseResult({ filled: [{ entry_id: 43, fields: ['merchant'] }] }), label);
    expect(svc.outcome()).toEqual({
      action: 'release',
      memberIds: [42, 43],
      heading: '已分開成 2 筆記錄，群組已移除。',
      lines: ['這 1 筆原本沒有自己的名稱或商家，已補上群組的：計程車 −$300（商家）。'],
    });
    expect(toast.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已分開成 2 筆記錄', action: expect.objectContaining({ label: '復原' }) }));
    runUndo();
    const request = http.expectOne('/api/accounting/splits/merge');
    expect(request.request.body).toEqual({ entry_ids: [42, 43], name: '東京旅行', merchant: '成田機場', description: '整趟行程' });
    expect(request.request.params.keys()).toEqual([]);
    request.flush(mergeResult({ group_id: 11 }));
    expect(toast.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已復原：記錄已合回一組' }));
    expect(svc.outcome()).toBeNull();
  });

  it('a release that cannot be merged back: no 復原, and the notice says why', () => {
    svc.released(releaseResult({ remergeable: false, released_matches: RELEASED.slice(2) }), label);
    expect(toast.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已分開成 2 筆記錄', action: null }));
    http.expectOne(RECONCILE_9).flush(RECONCILED);
    expect(svc.outcome()?.lines).toEqual([
      '已取消 1 筆對應，相關的 1 張帳單已經重新對過；配對結果可能和原本不同，請到收件匣確認。',
      '這個群組分開後不能用「合併」還原（幣別不同、日期相差超過 7 天，或超過 50 筆），所以不會有「復原」。',
    ]);
  });

  it('a refused 復原 of a release says why in the owner\'s words', () => {
    svc.released(releaseResult(), label);
    runUndo();
    http.expectOne('/api/accounting/splits/merge').flush(conflictBody('already_grouped', 'entry 43 already belongs to group 9'), CONFLICT);
    expect(toast.current()?.text).toBe('復原沒成功：選的記錄裡有一筆已經在別的群組裡；請重新載入後再選。');
  });

  it('✕ closes the notice; a reconcile answered afterwards does not bring it back', () => {
    svc.merged(mergeResult({ released_matches: RELEASED.slice(2) }));
    svc.dismiss();
    expect(svc.outcome()).toBeNull();
    http.expectOne(RECONCILE_9).flush(RECONCILED);
    expect(svc.outcome()).toBeNull();
  });
});
