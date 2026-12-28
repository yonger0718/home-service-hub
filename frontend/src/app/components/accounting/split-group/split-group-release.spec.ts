import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { provideLocationMocks } from '@angular/common/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { ActivatedRoute, ParamMap, Router, convertToParamMap, provideRouter } from '@angular/router';
import { BehaviorSubject, of } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { EntryDetail, EntryGroupSummary, SplitReleaseResult } from '../../../models/accounting.model';
import { ToastService } from '../../../services/toast.service';
import { GroupChangeService } from '../group-change.service';
import { makeEntryDetail, makeGroupMember } from '../testing/fixtures';
import {
  CONFLICT,
  changedBody,
  conflictBody,
  goneBody,
  groupLineBody,
  matchItemBody,
  matchesBody,
  otherLineBody,
  releasePreviewBody,
  token,
} from '../testing/merge-release-fixtures';
import { SplitGroupComponent } from './split-group';

const GROUP: EntryGroupSummary = {
  id: 4, kind: 'split', name: '東京旅行', merchant: '成田機場', description: '整趟行程', count: 2, total: '-1500.0000', currency: 'TWD',
};
const MEMBERS = [
  makeGroupMember({ id: 42, amount: '-1200.0000', name: '機票', account_id: 1, account_name: '測試卡', group: GROUP }),
  makeGroupMember({ id: 43, amount: '-300.0000', category: '交通/計程車', account_id: 1, account_name: '測試卡', group: GROUP }),
];
const RELEASED: SplitReleaseResult = {
  group_id: 4, member_ids: [42, 43], name: '東京旅行', merchant: '成田機場', description: '整趟行程', remergeable: true, filled: [], released_matches: [],
};
const PREVIEW = '/api/accounting/splits/4/release-preview';
const RELEASE = '/api/accounting/splits/4/release';

function splitDetail(overrides: Partial<EntryDetail> = {}): EntryDetail {
  return makeEntryDetail({ id: 42, amount: '-1200.0000', name: '機票', group: GROUP, group_members: MEMBERS, ...overrides });
}

describe('SplitGroupComponent: 分開', () => {
  let http: HttpTestingController;
  let params: BehaviorSubject<ParamMap>;
  let router: Router;

  beforeEach(async () => {
    TestBed.resetTestingModule();
    params = new BehaviorSubject(convertToParamMap({ id: '42' }));
    const query = convertToParamMap({});
    await TestBed.configureTestingModule({
      imports: [SplitGroupComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        provideLocationMocks(),
        { provide: ActivatedRoute, useValue: { paramMap: params, queryParamMap: of(query), snapshot: { queryParamMap: query } } },
      ],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
    router = TestBed.inject(Router);
  });

  afterEach(() => http.verify());

  function render(body: EntryDetail = splitDetail()): ComponentFixture<SplitGroupComponent> {
    const fixture = TestBed.createComponent(SplitGroupComponent);
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/42').flush(body);
    fixture.detectChanges();
    return fixture;
  }

  const el = (fixture: ComponentFixture<SplitGroupComponent>) => fixture.nativeElement as HTMLElement;
  const text = (fixture: ComponentFixture<SplitGroupComponent>, selector: string) =>
    el(fixture).querySelector(selector)?.textContent?.replace(/\s+/g, ' ').trim();
  function press(fixture: ComponentFixture<SplitGroupComponent>, selector: string): void {
    el(fixture).querySelector<HTMLButtonElement>(selector)!.click();
    fixture.detectChanges();
  }
  /** 分開, then the preview the server answers. */
  function openWith(fixture: ComponentFixture<SplitGroupComponent>, body: Record<string, unknown>): void {
    press(fixture, '.action-release');
    http.expectOne(PREVIEW).flush(body);
    fixture.detectChanges();
  }

  it('offers 分開 beside 刪除整組, with a label and a hint; not for a scheduled group, off for a locked one', () => {
    const button = el(render()).querySelector<HTMLButtonElement>('.action-release')!;
    expect(button.textContent?.trim()).toBe('分開');
    expect(button.getAttribute('aria-label')).toBe('分開');
    expect(button.getAttribute('title')).toBe('分開：每一筆變回獨立的記錄，不刪除任何一筆');
    expect(button.disabled).toBe(false);
    expect(el(render(splitDetail({ locked: true }))).querySelector<HTMLButtonElement>('.action-release')!.disabled).toBe(true);
    const scheduled = render(splitDetail({ schedule: { definition_id: 1, instance_id: 2, kind: 'recurring', sequence: 1, total: null } as never }));
    expect(el(scheduled).querySelector('.action-release')).toBeNull();
  });

  it('分開 reads the server\'s preview first (a GET) and writes nothing', () => {
    const fixture = render();
    press(fixture, '.action-release');
    expect(text(fixture, '.release-loading')).toBe('正在讀取分開的內容…');
    expect(el(fixture).querySelector('.release-go')).toBeNull();
    const request = http.expectOne(PREVIEW);
    expect(request.request.method).toBe('GET');
    request.flush(releasePreviewBody());
    fixture.detectChanges();
    const dialog = el(fixture).querySelector('.release-confirm')!;
    expect(dialog.getAttribute('role')).toBe('alertdialog');
    expect(dialog.getAttribute('aria-label')).toBe('分開這組記錄');
    expect(text(fixture, '.release-title')).toBe('把「東京旅行」分開成 2 筆獨立的記錄？');
    expect(text(fixture, '.release-keep')).toBe('每一筆都會保留，金額、帳戶、日期和分類都不變；只會移除群組。');
    expect(el(fixture).querySelector('.release-fill')).toBeNull();
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.release-no-undo')).toBeNull();
    expect(text(fixture, '.release-go')).toBe('分開');
    expect(text(fixture, '.release-cancel')).toBe('取消');
    http.expectNone(RELEASE);
  });

  it('lists the members that take the group\'s name / merchant, with the value and the field', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody({ would_fill: [{ entry_id: 42, fields: ['merchant'] }, { entry_id: 43, fields: ['name', 'merchant'] }] }));
    expect(text(fixture, '.release-fill-head')).toBe('這 2 筆記錄沒有自己的名稱／商家，分開後會補上群組的，之後不會自動清掉：');
    expect(Array.from(el(fixture).querySelectorAll('.release-fill li')).map(node => node.textContent?.replace(/\s+/g, ' ').trim())).toEqual([
      '機票 −$1,200：商家「成田機場」',
      '計程車 −$300：名稱「東京旅行」、商家「成田機場」',
    ]);
  });

  it('says before the action when a merge cannot undo it', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody({ remergeable: false }));
    expect(text(fixture, '.release-no-undo')).toBe(
      '這個群組分開後不能用「合併」還原（幣別不同、日期相差超過 7 天，或超過 50 筆），所以不會有「復原」。',
    );
  });

  it('without matches the confirm sends the release without the confirmation, then hands the page to the member', () => {
    const fixture = render();
    const navigate = vi.spyOn(router, 'navigate').mockResolvedValue(true);
    openWith(fixture, releasePreviewBody());
    press(fixture, '.release-go');
    const request = http.expectOne(RELEASE);
    expect(request.request.method).toBe('POST');
    expect(request.request.params.keys()).toEqual([]);
    request.flush(RELEASED);
    fixture.detectChanges();
    expect(TestBed.inject(GroupChangeService).outcome()?.heading).toBe('已分開成 2 筆記錄，群組已移除。');
    expect(TestBed.inject(ToastService).current()).toEqual(
      expect.objectContaining({ kind: 'done', text: '已分開成 2 筆記錄', action: expect.objectContaining({ label: '復原' }) }),
    );
    expect(el(fixture).querySelector('.release-confirm')).toBeNull();
    // the group is gone: the read finds a plain record and the page goes to its detail
    http.expectOne('/api/accounting/entries/42').flush(makeEntryDetail({ id: 42, name: '機票' }));
    expect(navigate).toHaveBeenCalledWith(['/accounting/entries', 42], expect.objectContaining({ replaceUrl: true }));
  });

  it('with matches: the server\'s list and sentences, and the confirm carries release_matches=true with the list\'s code', () => {
    const fixture = render();
    vi.spyOn(router, 'navigate').mockResolvedValue(true);
    openWith(fixture, releasePreviewBody({ matches: matchesBody([groupLineBody({ no_group_hint: true, statement_status: 'reconciled' }), otherLineBody({ statement_id: 8 })]) }));
    expect(text(fixture, '.match-preview-title')).toBe('要先取消 2 筆帳單對應');
    expect(text(fixture, '.match-preview-body')).toBe('這些記錄已自動對到帳單。分開後會先取消下列對應，下次對帳時會重新嘗試配對。');
    expect(Array.from(el(fixture).querySelectorAll('.match-preview-row')).map(row => row.querySelector('.match-preview-sub')?.textContent)).toEqual([
      '入帳日 2026/10/28 · 對到 2 筆記錄',
      '入帳日 2026/10/28',
    ]);
    expect(Array.from(el(fixture).querySelectorAll('.match-preview-row')[0].querySelectorAll('.match-preview-mark')).map(node => node.textContent)).toEqual([
      '整組對一行', '會回到收件匣', '帳單已確認',
    ]);
    expect(Array.from(el(fixture).querySelectorAll('.match-preview-warning')).map(node => node.textContent?.trim())).toEqual([
      '重新配對的結果可能和現在不同。',
      '帳單印成一行的群組，分開後那一行會回到收件匣。',
      '其中 1 行分開後，收件匣可能不會提示「併入拆帳」；如果這個商家有自動記帳規則，下次對帳可能會再記一筆。',
      '其中 1 張帳單你已確認過。取消對應後帳單仍是「已確認」，但會標示「需重新檢查」；下次對帳若配不回去，會再出現待處理項目。帳單金額與已繳狀態不變。',
    ]);
    expect(text(fixture, '.release-go')).toBe('取消對應並分開');
    expect(text(fixture, '.release-cancel')).toBe('先不要');
    press(fixture, '.release-go');
    const request = http.expectOne(candidate => candidate.url === RELEASE);
    expect(request.request.params.keys().sort()).toEqual(['confirm_token', 'release_matches']);
    expect(request.request.params.get('release_matches')).toBe('true');
    expect(request.request.params.get('confirm_token')).toBe(token());
    request.flush({ ...RELEASED, released_matches: [{ entry_id: 42, group_id: 4, account_id: 3, statement_id: 7, line_id: 32 }] });
    http.expectOne('/api/accounting/accounts/3/statements/7/reconcile').flush({ claims: 0, cases_opened: [1], explained: 0, unmatched_entries: 2, skipped: null, policy: { applied: 0, proposed: 0 } });
    http.expectOne('/api/accounting/entries/42').flush(makeEntryDetail({ id: 42 }));
  });

  it('matches made since the preview: the release is not sent again; the preview is read again and marked as changed', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody());
    press(fixture, '.release-go');
    http.expectOne(RELEASE).flush(conflictBody('matches_unconfirmed', matchesBody()), CONFLICT);
    fixture.detectChanges();
    http.expectNone(RELEASE);
    http.expectOne(PREVIEW).flush(releasePreviewBody({ matches: matchesBody() }));
    fixture.detectChanges();
    expect(text(fixture, '.release-changed')).toBe('帳單對應剛剛有變動，還沒有寫入任何東西。請再看一次下面的內容。');
    expect(text(fixture, '.match-preview-title')).toBe('要先取消 1 筆帳單對應');
    expect(text(fixture, '.release-go')).toBe('取消對應並分開');
    expect(TestBed.inject(GroupChangeService).outcome()).toBeNull();
  });

  const NEXT = '要再試，請按「重新讀取」，看過最新的內容後再確認。';
  const REREAD = '這是重新讀取的內容，還沒有寫入任何東西。請再看一次再確認。';
  const release = () => http.expectOne(candidate => candidate.url === RELEASE);
  /** Nothing of a preview is left on screen, and nothing to confirm with. */
  function expectWithdrawn(fixture: ComponentFixture<SplitGroupComponent>): void {
    expect(el(fixture).querySelector('.release-title')).toBeNull();
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.release-fill')).toBeNull();
    expect(el(fixture).querySelector('.release-go')).toBeNull();
    // the component's own confirm is closed too, not only its button
    fixture.componentInstance.confirmRelease();
    http.expectNone(candidate => candidate.url === RELEASE);
    http.expectNone(PREVIEW);
  }

  it('a refused release drops what it listed: how to undo the manual match, the statement link, and 重新讀取 instead of a confirm', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody());
    press(fixture, '.release-go');
    release().flush(
      conflictBody('statement_matched', {
        matches: [{ entry_id: 42, group_id: 4, account_id: 3, statement_id: 7, line_id: 31, action_id: 900 }],
        also_automatic: 0,
        how: 'x',
      }),
      CONFLICT,
    );
    fixture.detectChanges();
    expect(text(fixture, '.release-refused')).toBe(
      '這筆記錄的帳單對應是手動處理的，要先撤銷。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。',
    );
    const link = el(fixture).querySelector<HTMLAnchorElement>('.release-link')!;
    expect(link.textContent?.trim()).toBe('查看帳單');
    expect(link.getAttribute('href')).toBe('/accounting/accounts/3/statements/7');
    expect(text(fixture, '.release-next')).toBe(NEXT);
    expect(text(fixture, '.release-reread')).toBe('重新讀取');
    expect(text(fixture, '.release-cancel')).toBe('取消');
    expectWithdrawn(fixture);
  });

  const refusals: [string, () => void, string][] = [
    [
      'settlement_matched',
      () =>
        release().flush(
          conflictBody('settlement_matched', { matches: [{ entry_id: 42, group_id: 4, account_id: 3, statement_id: 7, line_id: 31, reason: 'settlement_line' }], how: 'x' }),
          CONFLICT,
        ),
      '這些記錄對到的是證券交割或股利。分開後，系統下次對帳可能會自己再記一筆，或刪掉已記的股利，所以這裡不能分開。',
    ],
    ['retry', () => release().flush(conflictBody('retry', 'a statement of these matches is being reconciled; try again'), CONFLICT), '記錄或帳單對應剛剛有變動，沒有寫入任何東西。'],
    ['403', () => release().flush({ message: 'scope' }, { status: 403, statusText: 'Forbidden' }), '目前的權限不能分開記錄。'],
    ['a server error', () => release().flush('boom', { status: 500, statusText: 'Server Error' }), ''],
  ];
  it.each(refusals)('a confirmed release answered with %s: the listed matches are withdrawn; a new confirm needs a preview read now', (_name, answer, sentence) => {
    const fixture = render();
    vi.spyOn(router, 'navigate').mockResolvedValue(true);
    openWith(fixture, releasePreviewBody({ matches: matchesBody([groupLineBody()]) }));
    press(fixture, '.release-go');
    answer();
    fixture.detectChanges();
    if (sentence) {
      expect(text(fixture, '.release-refused')).toBe(sentence);
    } else {
      expect(text(fixture, '.release-refused')).toBeTruthy();
    }
    expect(text(fixture, '.release-next')).toBe(NEXT);
    expectWithdrawn(fixture);
    expect(TestBed.inject(GroupChangeService).outcome()).toBeNull();

    // 重新讀取: the preview as it is now, said to be a new read; its own code confirms it
    press(fixture, '.release-reread');
    expect(el(fixture).querySelector('.release-refused')).toBeNull();
    http.expectOne(PREVIEW).flush(releasePreviewBody({ matches: matchesBody([groupLineBody({ line_id: 36 })], { confirm_token: token('d') }) }));
    fixture.detectChanges();
    expect(text(fixture, '.release-changed')).toBe(REREAD);
    expect(text(fixture, '.release-go')).toBe('取消對應並分開');
    http.expectNone(candidate => candidate.url === RELEASE);
    press(fixture, '.release-go');
    const confirmed = release();
    expect(confirmed.request.params.get('release_matches')).toBe('true');
    expect(confirmed.request.params.get('confirm_token')).toBe(token('d'));
    confirmed.flush(RELEASED);
    http.expectOne('/api/accounting/entries/42').flush(makeEntryDetail({ id: 42 }));
  });

  it('a confirmed release answered with a changed list: not sent again; the preview is read again, marked as changed, and needs a new press with its own code', () => {
    const fixture = render();
    vi.spyOn(router, 'navigate').mockResolvedValue(true);
    openWith(fixture, releasePreviewBody({ matches: matchesBody([groupLineBody()]) }));
    press(fixture, '.release-go');
    const first = release();
    expect(first.request.params.get('confirm_token')).toBe(token());
    first.flush(conflictBody('matches_unconfirmed', changedBody([groupLineBody({ line_id: 36 })])), CONFLICT);
    fixture.detectChanges();
    // while the preview is read again there is no list and no confirm
    expect(el(fixture).querySelector('.release-go')).toBeNull();
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    http.expectNone(candidate => candidate.url === RELEASE);
    http.expectOne(PREVIEW).flush(releasePreviewBody({ matches: matchesBody([groupLineBody({ line_id: 36 }), otherLineBody({ line_id: 37 })], { confirm_token: token('b') }) }));
    fixture.detectChanges();
    expect(text(fixture, '.release-changed')).toBe('帳單對應剛剛有變動，還沒有寫入任何東西。請再看一次下面的內容。');
    expect(text(fixture, '.match-preview-title')).toBe('要先取消 2 筆帳單對應');
    http.expectNone(candidate => candidate.url === RELEASE);
    expect(TestBed.inject(GroupChangeService).outcome()).toBeNull();

    press(fixture, '.release-go');
    const second = release();
    expect(second.request.params.get('confirm_token')).toBe(token('b'));
    second.flush(RELEASED);
    http.expectOne('/api/accounting/entries/42').flush(makeEntryDetail({ id: 42 }));
  });

  it('a confirmed release answered that no match is in the way any more: the preview read again lists none; 分開 then goes without a confirmation', () => {
    const fixture = render();
    vi.spyOn(router, 'navigate').mockResolvedValue(true);
    openWith(fixture, releasePreviewBody({ matches: matchesBody([groupLineBody()]) }));
    press(fixture, '.release-go');
    release().flush(conflictBody('matches_unconfirmed', goneBody()), CONFLICT);
    fixture.detectChanges();
    http.expectOne(PREVIEW).flush(releasePreviewBody());
    fixture.detectChanges();
    expect(text(fixture, '.release-changed')).toBe('帳單對應剛剛有變動，還沒有寫入任何東西。請再看一次下面的內容。');
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(text(fixture, '.release-go')).toBe('分開');
    press(fixture, '.release-go');
    const plain = release();
    expect(plain.request.params.keys()).toEqual([]);
    plain.flush(RELEASED);
    http.expectOne('/api/accounting/entries/42').flush(makeEntryDetail({ id: 42 }));
  });

  it('a preview whose matches carry no confirmation code is not shown: no figure, no confirm', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody({ matches: matchesBody([groupLineBody()], { confirm_token: undefined }) }));
    expect(text(fixture, '.release-failed')).toBe('讀不到分開的內容，現在不能分開。請稍後再試。');
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.release-go')).toBeNull();
  });

  it('a preview that is a merge\'s (a line read as a group) or names one statement two ways is not shown', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody({ matches: matchesBody([matchItemBody({ reads_as_group: true })]) }));
    expect(text(fixture, '.release-failed')).toBe('讀不到分開的內容，現在不能分開。請稍後再試。');
    expect(el(fixture).querySelector('.release-go')).toBeNull();
    press(fixture, '.release-retry');
    http.expectOne(PREVIEW).flush(
      releasePreviewBody({ matches: matchesBody([groupLineBody(), otherLineBody({ statement_status: 'reconciled' })], { confirmed_statements: 1 }) }),
    );
    fixture.detectChanges();
    expect(text(fixture, '.release-failed')).toBe('讀不到分開的內容，現在不能分開。請稍後再試。');
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.release-go')).toBeNull();
  });

  it('重新讀取 that cannot be read: no confirm; 重試 reads again and the preview is still said to be a new read', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody());
    press(fixture, '.release-go');
    release().flush(conflictBody('retry', 'split 4 changed concurrently; read it again'), CONFLICT);
    fixture.detectChanges();
    press(fixture, '.release-reread');
    http.expectOne(PREVIEW).flush('x', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    expect(text(fixture, '.release-failed')).toBe('讀不到分開的內容，現在不能分開。請稍後再試。');
    expect(el(fixture).querySelector('.release-go')).toBeNull();
    press(fixture, '.release-retry');
    http.expectOne(PREVIEW).flush(releasePreviewBody());
    fixture.detectChanges();
    expect(text(fixture, '.release-changed')).toBe(REREAD);
    expect(text(fixture, '.release-go')).toBe('分開');
  });

  it('a preview the server refuses: the reason, no confirm and no 重試', () => {
    const fixture = render();
    press(fixture, '.action-release');
    http.expectOne(PREVIEW).flush(conflictBody('invoice_linked', { group_id: 4, invoice_id: 12, how: 'x' }), CONFLICT);
    fixture.detectChanges();
    expect(text(fixture, '.release-failed')).toBe('這組記錄連著一張電子發票。請先在記錄頁的發票卡片按「解除連結」，或改連到其中一筆，再分開。');
    expect(el(fixture).querySelector('.release-go')).toBeNull();
    expect(el(fixture).querySelector('.release-retry')).toBeNull();
  });

  it('a settlement line in the way: why not, with the statement link', () => {
    const fixture = render();
    press(fixture, '.action-release');
    http.expectOne(PREVIEW).flush(
      conflictBody('settlement_matched', { matches: [{ entry_id: 42, group_id: 4, account_id: 3, statement_id: 7, line_id: 31, reason: 'settlement_line' }], how: 'x' }),
      CONFLICT,
    );
    fixture.detectChanges();
    expect(text(fixture, '.release-failed')).toBe('這些記錄對到的是證券交割或股利。分開後，系統下次對帳可能會自己再記一筆，或刪掉已記的股利，所以這裡不能分開。');
    expect(el(fixture).querySelector<HTMLAnchorElement>('.release-link')?.getAttribute('href')).toBe('/accounting/accounts/3/statements/7');
  });

  it('a preview that cannot be read (server error, or a body that does not hold together): no confirm, 重試 reads again', () => {
    const fixture = render();
    press(fixture, '.action-release');
    http.expectOne(PREVIEW).flush('x', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    expect(text(fixture, '.release-failed')).toBe('讀不到分開的內容，現在不能分開。請稍後再試。');
    expect(el(fixture).querySelector('.release-go')).toBeNull();
    press(fixture, '.release-retry');
    http.expectOne(PREVIEW).flush(releasePreviewBody({ member_ids: [] }));
    fixture.detectChanges();
    expect(text(fixture, '.release-failed')).toBe('讀不到分開的內容，現在不能分開。請稍後再試。');
    press(fixture, '.release-retry');
    http.expectOne(PREVIEW).flush(releasePreviewBody());
    fixture.detectChanges();
    expect(text(fixture, '.release-go')).toBe('分開');
  });

  it('a 403 on the release says that this permission cannot release', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody());
    press(fixture, '.release-go');
    http.expectOne(RELEASE).flush({ message: 'scope' }, { status: 403, statusText: 'Forbidden' });
    fixture.detectChanges();
    expect(text(fixture, '.release-refused')).toBe('目前的權限不能分開記錄。');
    expect(el(fixture).querySelector('.release-go')).toBeNull();
  });

  it('取消 and Esc close the dialog without a write; a preview answered afterwards is dropped', () => {
    const fixture = render();
    openWith(fixture, releasePreviewBody());
    press(fixture, '.release-cancel');
    expect(el(fixture).querySelector('.release-confirm')).toBeNull();
    press(fixture, '.action-release');
    const pending = http.expectOne(PREVIEW);
    el(fixture).querySelector('.entry-detail')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    fixture.detectChanges();
    expect(el(fixture).querySelector('.release-confirm')).toBeNull();
    pending.flush(releasePreviewBody());
    fixture.detectChanges();
    expect(el(fixture).querySelector('.release-confirm')).toBeNull();
    http.expectNone(RELEASE);
  });

  it('shows the notice of a merge on the group page, and reads the member again after a 復原', () => {
    const fixture = render();
    const changes = TestBed.inject(GroupChangeService);
    changes.merged({ group_id: 4, member_ids: [42, 43], name: null, merchant: null, description: null, released_matches: [] });
    fixture.detectChanges();
    expect(text(fixture, '.notice-title')).toBe('已把 2 筆記錄合併成一組。');
    const toast = TestBed.inject(ToastService);
    toast.runAction(toast.current()!.id);
    http.expectOne(RELEASE).flush(RELEASED);
    fixture.detectChanges();
    http.expectOne('/api/accounting/entries/42').flush(splitDetail());
    fixture.detectChanges();
    expect(el(fixture).querySelector('.group-change-notice')).toBeNull();
  });
});
