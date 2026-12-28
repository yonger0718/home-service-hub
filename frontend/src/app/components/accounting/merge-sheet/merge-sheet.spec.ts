import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, TestRequest, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { LedgerEntry, SplitMergeResult } from '../../../models/accounting.model';
import { makeEntry, makeEntryDetail } from '../testing/fixtures';
import { CONFLICT, changedBody, conflictBody, goneBody, matchItemBody, matchesBody, otherLineBody, token } from '../testing/merge-release-fixtures';
import { MergeSheetComponent } from './merge-sheet';

const ANCHOR = makeEntryDetail({ id: 42, name: '午餐', amount: '-320.0000', entry_date: '2026-10-10', account_id: 1, account_name: '測試卡' });
const ROWS: LedgerEntry[] = [
  makeEntry({ id: 50, name: '飲料', amount: '-180.0000', entry_date: '2026-10-10', account_id: 1, account_name: '測試卡' }),
  makeEntry({ id: 51, name: '甜點', amount: '-90.0000', entry_date: '2026-10-11', account_id: 2, account_name: '錢包' }),
  makeEntry({ id: 52, name: '停車', amount: '-60.0000', entry_date: '2026-10-17', account_id: 1, account_name: '測試卡' }),
  makeEntry({ id: 53, name: '早餐', amount: '-75.0000', entry_date: '2026-10-03', account_id: 1, account_name: '測試卡' }),
  makeEntry({ id: 54, name: '回饋', kind: 'reward', amount: '5.0000', entry_date: '2026-10-10' }),
];
const MERGED: SplitMergeResult = { group_id: 8, member_ids: [42, 50], name: '午餐', merchant: null, description: null, released_matches: [] };

describe('MergeSheetComponent (與其他記錄合併)', () => {
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.resetTestingModule();
    TestBed.configureTestingModule({
      imports: [MergeSheetComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  function open(): { fixture: ComponentFixture<MergeSheetComponent>; list: TestRequest; merged: ReturnType<typeof vi.fn>; closed: ReturnType<typeof vi.fn> } {
    const fixture = TestBed.createComponent(MergeSheetComponent);
    fixture.componentRef.setInput('entry', ANCHOR);
    const merged = vi.fn();
    const closed = vi.fn();
    fixture.componentInstance.merged.subscribe(merged);
    fixture.componentInstance.closed.subscribe(closed);
    fixture.detectChanges();
    const list = http.expectOne(request => request.url === '/api/accounting/entries');
    return { fixture, list, merged, closed };
  }

  function render(rows: LedgerEntry[] = ROWS, total = rows.length) {
    const opened = open();
    opened.list.flush({ items: rows, total, limit: 500, offset: 0 });
    opened.fixture.detectChanges();
    return opened;
  }

  const el = (fixture: ComponentFixture<MergeSheetComponent>) => fixture.nativeElement as HTMLElement;
  const text = (fixture: ComponentFixture<MergeSheetComponent>, selector: string) =>
    el(fixture).querySelector(selector)?.textContent?.replace(/\s+/g, ' ').trim();
  const names = (fixture: ComponentFixture<MergeSheetComponent>) =>
    Array.from(el(fixture).querySelectorAll('.merge-row .target-name')).map(node => node.textContent?.trim());
  function pick(fixture: ComponentFixture<MergeSheetComponent>, index: number): void {
    const box = el(fixture).querySelectorAll<HTMLInputElement>('.merge-row input')[index];
    box.click();
    fixture.detectChanges();
  }
  function press(fixture: ComponentFixture<MergeSheetComponent>, selector: string): void {
    el(fixture).querySelector<HTMLButtonElement>(selector)!.click();
    fixture.detectChanges();
  }
  const mergeRequest = () => http.expectOne(request => request.url === '/api/accounting/splits/merge');

  it('reads the records 7 days around the opened one and lists the ones the server would take, nearest first', () => {
    const { fixture, list } = open();
    expect(text(fixture, '[role=status]')).toBe('讀取中');
    expect(list.request.params.get('date_from')).toBe('2026-10-03');
    expect(list.request.params.get('date_to')).toBe('2026-10-17');
    expect(list.request.params.get('limit')).toBe('500');
    list.flush({ items: ROWS, total: ROWS.length, limit: 500, offset: 0 });
    fixture.detectChanges();
    expect(names(fixture)).toEqual(['飲料', '甜點', '早餐', '停車']);
    expect(text(fixture, '.merge-row .target-sub')).toBe('測試卡 · 2026/10/10 · 飲食 › 午餐');
    expect(text(fixture, '.merge-anchor-name')).toBe('午餐');
    expect(text(fixture, '.merge-scope')).toBe('只列出前後 7 天內、同幣別、還沒有分組的支出、收入、應收、應付記錄。');
    const dialog = el(fixture).querySelector('.sheet')!;
    expect(dialog.getAttribute('role')).toBe('dialog');
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(text(fixture, '#merge-sheet-title')).toBe('與其他記錄合併');
  });

  it('says so when nothing can be merged, and when the read brought only part of the records', () => {
    const empty = render([]);
    expect(text(empty.fixture, '.merge-empty')).toBe('前後 7 天內沒有可以合併的記錄。');
    const partial = render(ROWS, 900);
    expect(text(partial.fixture, '.merge-scope')).toContain('記錄很多，只列出最近的 500 筆裡符合的。');
  });

  it('a failed read offers 重試, which reads again', () => {
    const { fixture, list } = open();
    list.flush('x', { status: 500, statusText: 'Server Error' });
    fixture.detectChanges();
    expect(text(fixture, '.merge-load-error')).toBe('讀取失敗');
    press(fixture, '.merge-retry');
    http.expectOne(request => request.url === '/api/accounting/entries').flush({ items: ROWS, total: 5, limit: 500, offset: 0 });
    fixture.detectChanges();
    expect(names(fixture).length).toBe(4);
  });

  it('合併 is off until a record is picked; it sends the opened record first, without the confirmation', () => {
    const { fixture, merged } = render();
    const go = () => el(fixture).querySelector<HTMLButtonElement>('.sheet-merge')!;
    expect(go().disabled).toBe(true);
    expect(go().textContent?.trim()).toBe('合併');
    pick(fixture, 0);
    pick(fixture, 1);
    expect(go().textContent?.trim()).toBe('合併 3 筆');
    press(fixture, '.sheet-merge');
    const request = mergeRequest();
    expect(request.request.method).toBe('POST');
    expect(request.request.body).toEqual({ entry_ids: [42, 50, 51] });
    expect(request.request.params.keys()).toEqual([]);
    request.flush({ ...MERGED, member_ids: [42, 50, 51] });
    expect(merged).toHaveBeenCalledWith({ ...MERGED, member_ids: [42, 50, 51] });
  });

  it('picks more than 7 days apart: a warning with its words, and 合併 stays off', () => {
    const { fixture } = render();
    pick(fixture, 2); // 10/03
    pick(fixture, 3); // 10/17
    expect(text(fixture, '.merge-warning')).toBe('選的記錄日期相差超過 7 天，不能合併成一組。');
    expect(el(fixture).querySelector<HTMLButtonElement>('.sheet-merge')!.disabled).toBe(true);
    pick(fixture, 3);
    expect(el(fixture).querySelector('.merge-warning')).toBeNull();
    expect(el(fixture).querySelector<HTMLButtonElement>('.sheet-merge')!.disabled).toBe(false);
  });

  it('409 matches_unconfirmed: shows the server\'s preview; 取消對應並合併 sends the same records with the confirmation', () => {
    const { fixture, merged } = render();
    pick(fixture, 0);
    press(fixture, '.sheet-merge');
    mergeRequest().flush(conflictBody('matches_unconfirmed', matchesBody([matchItemBody(), otherLineBody({ statement_id: 8, statement_status: 'reconciled' })])), CONFLICT);
    fixture.detectChanges();
    expect(el(fixture).querySelector('.merge-rows')).toBeNull();
    expect(text(fixture, '.match-preview-title')).toBe('要先取消 2 筆帳單對應');
    expect(el(fixture).querySelectorAll('.match-preview-row').length).toBe(2);
    expect(text(fixture, '.match-preview-row .match-preview-statement')).toBe('帳單日 2026/11/05');
    expect(text(fixture, '.match-preview-row .match-preview-sub')).toBe('入帳日 2026/10/28');
    expect(Array.from(el(fixture).querySelectorAll('.match-preview-warning')).map(node => node.textContent?.trim())).toEqual([
      '重新配對的結果可能和現在不同。',
      '其中 1 張帳單你已確認過。取消對應後帳單仍是「已確認」，但會標示「需重新檢查」；下次對帳若配不回去，會再出現待處理項目。帳單金額與已繳狀態不變。',
    ]);
    expect(text(fixture, '.sheet-back')).toBe('先不要');
    expect(text(fixture, '.sheet-confirm')).toBe('取消對應並合併');
    http.expectNone(request => request.url === '/api/accounting/splits/merge');

    press(fixture, '.sheet-confirm');
    const confirmed = mergeRequest();
    expect(confirmed.request.body).toEqual({ entry_ids: [42, 50] });
    expect(confirmed.request.params.keys().sort()).toEqual(['confirm_token', 'release_matches']);
    expect(confirmed.request.params.get('release_matches')).toBe('true');
    // the code of the list on screen, as the server sent it
    expect(confirmed.request.params.get('confirm_token')).toBe(token());
    confirmed.flush({ ...MERGED, released_matches: [{ entry_id: 42, group_id: null, account_id: 3, statement_id: 7, line_id: 31 }] });
    expect(merged).toHaveBeenCalledTimes(1);
  });

  it('a merged total that reads as a statement line: the row is marked and the sentence follows the general one', () => {
    const { fixture } = render();
    pick(fixture, 0);
    press(fixture, '.sheet-merge');
    mergeRequest().flush(conflictBody('matches_unconfirmed', matchesBody([matchItemBody({ reads_as_group: true })])), CONFLICT);
    fixture.detectChanges();
    expect(Array.from(el(fixture).querySelectorAll('.match-preview-mark')).map(node => node.textContent)).toEqual(['會被當成整組金額']);
    const notes = Array.from(el(fixture).querySelectorAll('.match-preview-warning')).map(node => node.textContent?.trim());
    expect(notes[0]).toBe('重新配對的結果可能和現在不同。');
    expect(notes[1]).toContain('合併後的總額和帳單上 1 行的金額太接近');
    expect(notes[1]).toContain('可以在收件匣手動把那一行對回原本那一筆。');
    expect(text(fixture, '.sheet-confirm')).toBe('取消對應並合併');
  });

  /** Picks 飲料, presses 合併 and is shown the matches to confirm. */
  function listed(detail: Record<string, unknown> = matchesBody()) {
    const opened = render();
    pick(opened.fixture, 0);
    press(opened.fixture, '.sheet-merge');
    mergeRequest().flush(conflictBody('matches_unconfirmed', detail), CONFLICT);
    opened.fixture.detectChanges();
    return opened;
  }
  const AGAIN = '剛才列出的對應已經不算數。要再試，請再按一次「合併」；還有要取消的對應時會重新列出。';

  it('a refused confirm withdraws the list: the sentence with its link, back on the rows, and no confirm to press again', () => {
    const { fixture, merged } = listed();
    press(fixture, '.sheet-confirm');
    mergeRequest().flush(
      conflictBody('statement_matched', {
        matches: [{ entry_id: 50, group_id: null, account_id: 3, statement_id: 7, line_id: 31, action_id: 900 }],
        also_automatic: 1,
        how: 'x',
      }),
      CONFLICT,
    );
    fixture.detectChanges();
    expect(text(fixture, '.merge-problem')).toBe(
      '這筆記錄的帳單對應是手動處理的，要先撤銷。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。' +
        '另外有 1 筆自動對應；手動的那筆撤銷之後再試，會先列出要取消的對應。',
    );
    const link = el(fixture).querySelector<HTMLAnchorElement>('.merge-link')!;
    expect(link.textContent?.trim()).toBe('查看帳單');
    expect(link.getAttribute('href')).toBe('/accounting/accounts/3/statements/7');
    expect(text(fixture, '.merge-again')).toBe(AGAIN);
    // the list and its confirm are gone; the rows are back with the pick kept
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.sheet-confirm')).toBeNull();
    expect(el(fixture).querySelectorAll<HTMLInputElement>('.merge-row input')[0].checked).toBe(true);
    expect(merged).not.toHaveBeenCalled();
    // nothing is sent by the sheet itself: an unconfirmed merge would write when nothing is in the way any more
    http.expectNone(request => request.url === '/api/accounting/splits/merge');
    // the component's own confirm is closed too, not only its button
    fixture.componentInstance.confirm();
    http.expectNone(request => request.url === '/api/accounting/splits/merge');
  });

  const refusals: [string, () => void][] = [
    [
      'settlement_matched',
      () =>
        mergeRequest().flush(
          conflictBody('settlement_matched', {
            matches: [{ entry_id: 50, group_id: null, account_id: 3, statement_id: 7, line_id: 31, reason: 'settlement_line' }],
            how: 'x',
          }),
          CONFLICT,
        ),
    ],
    ['retry', () => mergeRequest().flush(conflictBody('retry', 'a statement of these matches is being reconciled; try again'), CONFLICT)],
    ['403', () => mergeRequest().flush({ message: 'scope' }, { status: 403, statusText: 'Forbidden' })],
    ['a server error', () => mergeRequest().flush('boom', { status: 500, statusText: 'Server Error' })],
    ['a list that does not hold together', () => mergeRequest().flush(conflictBody('matches_unconfirmed', changedBody([matchItemBody()], { count: 2 })), CONFLICT)],
    ['a list not marked as changed', () => mergeRequest().flush(conflictBody('matches_unconfirmed', matchesBody([matchItemBody({ line_id: 34 })])), CONFLICT)],
  ];
  it.each(refusals)('after a confirm answered with %s, the next press is 合併 from the rows: a call without the confirmation', (_name, answer) => {
    const { fixture, merged } = listed();
    press(fixture, '.sheet-confirm');
    answer();
    fixture.detectChanges();
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.sheet-confirm')).toBeNull();
    expect(text(fixture, '.merge-problem')).toBeTruthy();
    expect(text(fixture, '.merge-again')).toBe(AGAIN);
    http.expectNone(request => request.url === '/api/accounting/splits/merge');

    press(fixture, '.sheet-merge');
    const again = mergeRequest();
    expect(again.request.body).toEqual({ entry_ids: [42, 50] });
    expect(again.request.params.keys()).toEqual([]);
    // matches still in the way: they are listed anew, with their own code
    again.flush(conflictBody('matches_unconfirmed', matchesBody([matchItemBody({ line_id: 34 })], { confirm_token: token('d') })), CONFLICT);
    fixture.detectChanges();
    expect(el(fixture).querySelector('.merge-changed')).toBeNull();
    expect(el(fixture).querySelector('.merge-again')).toBeNull();
    press(fixture, '.sheet-confirm');
    const confirmed = mergeRequest();
    expect(confirmed.request.params.get('confirm_token')).toBe(token('d'));
    confirmed.flush(MERGED);
    expect(merged).toHaveBeenCalledTimes(1);
  });

  it('a confirm answered with a changed list: the new list is shown, marked, and needs a new press with its own code', () => {
    const { fixture, merged } = listed();
    press(fixture, '.sheet-confirm');
    const first = mergeRequest();
    expect(first.request.params.get('confirm_token')).toBe(token());
    first.flush(conflictBody('matches_unconfirmed', changedBody([matchItemBody({ line_id: 36, amount: '-40.0000' }), otherLineBody({ line_id: 35 })])), CONFLICT);
    fixture.detectChanges();
    expect(text(fixture, '.merge-changed')).toBe('帳單對應剛剛有變動，還沒有寫入任何東西。請再看一次下面的內容。');
    expect(text(fixture, '.match-preview-title')).toBe('要先取消 2 筆帳單對應');
    expect(el(fixture).querySelector('.merge-problem')).toBeNull();
    expect(merged).not.toHaveBeenCalled();
    // nothing is resent for the owner
    http.expectNone(request => request.url === '/api/accounting/splits/merge');

    press(fixture, '.sheet-confirm');
    const second = mergeRequest();
    expect(second.request.body).toEqual({ entry_ids: [42, 50] });
    expect(second.request.params.get('release_matches')).toBe('true');
    expect(second.request.params.get('confirm_token')).toBe(token('b'));
    second.flush(MERGED);
    expect(merged).toHaveBeenCalledTimes(1);
  });

  it('a confirm answered that no match is in the way any more: says so, back on the rows; 合併 then merges without a confirmation', () => {
    const { fixture, merged } = listed();
    press(fixture, '.sheet-confirm');
    mergeRequest().flush(conflictBody('matches_unconfirmed', goneBody()), CONFLICT);
    fixture.detectChanges();
    expect(text(fixture, '.merge-problem')).toBe('這些對應已經不在了，還沒有寫入任何東西。要合併，請再按一次「合併」。');
    expect(el(fixture).querySelector('.merge-again')).toBeNull();
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.sheet-confirm')).toBeNull();
    http.expectNone(request => request.url === '/api/accounting/splits/merge');

    press(fixture, '.sheet-merge');
    const plain = mergeRequest();
    expect(plain.request.params.keys()).toEqual([]);
    plain.flush(MERGED);
    expect(merged).toHaveBeenCalledTimes(1);
  });

  it('a list without a confirmation code is not shown: no figure, no confirm', () => {
    const { fixture } = listed(matchesBody([matchItemBody()], { confirm_token: undefined }));
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.sheet-confirm')).toBeNull();
    expect(text(fixture, '.merge-problem')).toBe('讀不到要取消的帳單對應，現在不能合併。請重新載入後再試。');
    // the first call carried no confirmation, so no list was withdrawn
    expect(el(fixture).querySelector('.merge-again')).toBeNull();
  });

  it('先不要 forgets the list: 合併 afterwards asks again, without the old code', () => {
    const { fixture } = listed();
    press(fixture, '.sheet-back');
    fixture.componentInstance.confirm();
    http.expectNone(request => request.url === '/api/accounting/splits/merge');
    press(fixture, '.sheet-merge');
    const again = mergeRequest();
    expect(again.request.params.keys()).toEqual([]);
    again.flush(MERGED);
  });

  it('先不要 goes back to the rows with the picks kept; nothing was written', () => {
    const { fixture, closed } = render();
    pick(fixture, 1);
    press(fixture, '.sheet-merge');
    mergeRequest().flush(conflictBody('matches_unconfirmed', matchesBody()), CONFLICT);
    fixture.detectChanges();
    press(fixture, '.sheet-back');
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelectorAll<HTMLInputElement>('.merge-row input')[1].checked).toBe(true);
    expect(closed).not.toHaveBeenCalled();
  });

  it('a preview that does not hold together shows no figures and offers no confirm', () => {
    const { fixture } = render();
    pick(fixture, 0);
    press(fixture, '.sheet-merge');
    mergeRequest().flush(conflictBody('matches_unconfirmed', matchesBody([matchItemBody()], { count: 4 })), CONFLICT);
    fixture.detectChanges();
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    expect(el(fixture).querySelector('.sheet-confirm')).toBeNull();
    expect(text(fixture, '.merge-problem')).toBe('讀不到要取消的帳單對應，現在不能合併。請重新載入後再試。');
  });

  it('a coded refusal names the record; a 403 says that this permission cannot merge', () => {
    const { fixture } = render();
    pick(fixture, 0);
    press(fixture, '.sheet-merge');
    mergeRequest().flush(conflictBody('already_grouped', 'entry 50 already belongs to group 9'), CONFLICT);
    fixture.detectChanges();
    expect(text(fixture, '.merge-problem')).toBe('選的記錄裡有一筆已經在別的群組裡；請重新載入後再選。（「飲料」）');
    press(fixture, '.sheet-merge');
    mergeRequest().flush({ message: 'scope' }, { status: 403, statusText: 'Forbidden' });
    fixture.detectChanges();
    expect(text(fixture, '.merge-problem')).toBe('目前的權限不能合併記錄。');
  });

  it('Esc closes the sheet from the rows, and only leaves the confirm step from there', () => {
    const { fixture, closed } = render();
    const esc = () => {
      el(fixture).querySelector('.sheet')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      fixture.detectChanges();
    };
    pick(fixture, 0);
    press(fixture, '.sheet-merge');
    mergeRequest().flush(conflictBody('matches_unconfirmed', matchesBody()), CONFLICT);
    fixture.detectChanges();
    esc();
    expect(closed).not.toHaveBeenCalled();
    expect(el(fixture).querySelector('app-match-preview')).toBeNull();
    esc();
    expect(closed).toHaveBeenCalledTimes(1);
  });

  it('takes at most 49 other records', () => {
    const many = Array.from({ length: 52 }, (_, index) => makeEntry({ id: 100 + index, name: `記錄 ${index}`, entry_date: '2026-10-10' }));
    const { fixture } = render(many);
    const boxes = () => Array.from(el(fixture).querySelectorAll<HTMLInputElement>('.merge-row input'));
    for (let index = 0; index < 49; index++) {
      boxes()[index].click();
    }
    fixture.detectChanges();
    expect(boxes().filter(box => box.checked).length).toBe(49);
    expect(boxes()[50].disabled).toBe(true);
    expect(text(fixture, '.sheet-merge')).toBe('合併 50 筆');
  });
});
