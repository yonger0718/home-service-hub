import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { provideLocationMocks } from '@angular/common/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { ActivatedRoute, ParamMap, convertToParamMap, provideRouter } from '@angular/router';
import { BehaviorSubject, of } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { EntryDetail, SplitMergeResult } from '../../../models/accounting.model';
import { ToastService } from '../../../services/toast.service';
import { GroupChangeService } from '../group-change.service';
import { makeEntry, makeEntryDetail } from '../testing/fixtures';
import { EntryDetailComponent } from './entry-detail';

const ENTRY = makeEntryDetail({ id: 42, name: '午餐', amount: '-320.0000', entry_date: '2026-10-10', account_id: 1, account_name: '測試卡' });
const OTHER = makeEntry({ id: 50, name: '飲料', amount: '-180.0000', entry_date: '2026-10-10', account_id: 1, account_name: '測試卡' });
const MERGED: SplitMergeResult = { group_id: 8, member_ids: [42, 50], name: '午餐', merchant: null, description: null, released_matches: [] };

describe('EntryDetailComponent: 與其他記錄合併', () => {
  let http: HttpTestingController;
  let params: BehaviorSubject<ParamMap>;

  beforeEach(async () => {
    TestBed.resetTestingModule();
    params = new BehaviorSubject(convertToParamMap({ id: '42' }));
    const query = convertToParamMap({});
    await TestBed.configureTestingModule({
      imports: [EntryDetailComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        provideLocationMocks(),
        { provide: ActivatedRoute, useValue: { paramMap: params, queryParamMap: of(query), snapshot: { queryParamMap: query } } },
      ],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  /** Answers the reads the page makes for a record (the record, the accounts, and whatever cards it holds). */
  function answer(body: EntryDetail): void {
    http.expectOne('/api/accounting/entries/42').flush(body);
    http.match(request => request.url === '/api/accounting/accounts').forEach(request => request.flush([]));
    http.match(request => request.method === 'GET' && request.url !== '/api/accounting/entries').forEach(request => request.flush([]));
  }

  function render(body: EntryDetail = ENTRY): ComponentFixture<EntryDetailComponent> {
    const fixture = TestBed.createComponent(EntryDetailComponent);
    fixture.detectChanges();
    answer(body);
    fixture.detectChanges();
    return fixture;
  }

  const el = (fixture: ComponentFixture<EntryDetailComponent>) => fixture.nativeElement as HTMLElement;
  const button = (fixture: ComponentFixture<EntryDetailComponent>) => el(fixture).querySelector<HTMLButtonElement>('.action-merge');

  it('offers 合併 with its full name as the label and a hint', () => {
    const merge = button(render())!;
    expect(merge.textContent?.trim()).toBe('合併');
    expect(merge.getAttribute('aria-label')).toBe('與其他記錄合併');
    expect(merge.getAttribute('title')).toBe('與其他記錄合併成一組（多類別），每一筆都保留');
  });

  it.each([
    ['a record already in a group', { group: { id: 4, kind: 'split', name: null, merchant: null, description: null, count: 2, total: '-500.0000', currency: 'TWD' } }],
    ['a transfer leg', { kind: 'transfer_out', transfer_group_id: '6f1c3a52-0000-4000-8000-000000000001' }],
    ['a child row', { parent_entry_id: 7 }],
    ['a system record', { kind: 'reward' }],
    ['a locked record', { locked: true }],
    ['a record a schedule wrote', { source: 'schedule' }],
  ])('does not offer it for %s', (_name, fields) => {
    expect(button(render(makeEntryDetail({ ...ENTRY, ...(fields as Partial<EntryDetail>) })))).toBeNull();
  });

  it('opens the sheet for this record; a merge closes it, raises the notice with 復原 and reads the record again', () => {
    const fixture = render();
    button(fixture)!.click();
    fixture.detectChanges();
    expect(el(fixture).querySelector('app-merge-sheet')).not.toBeNull();
    http.expectOne(request => request.url === '/api/accounting/entries').flush({ items: [OTHER], total: 1, limit: 500, offset: 0 });
    fixture.detectChanges();
    el(fixture).querySelector<HTMLInputElement>('.merge-row input')!.click();
    fixture.detectChanges();
    el(fixture).querySelector<HTMLButtonElement>('.sheet-merge')!.click();
    http.expectOne('/api/accounting/splits/merge').flush(MERGED);
    fixture.detectChanges();
    expect(el(fixture).querySelector('app-merge-sheet')).toBeNull();
    expect(TestBed.inject(ToastService).current()).toEqual(
      expect.objectContaining({ kind: 'done', text: '已合併成一組（2 筆）', action: expect.objectContaining({ label: '復原' }) }),
    );
    answer(ENTRY);
    fixture.detectChanges();
    expect(el(fixture).querySelector('.notice-title')?.textContent).toBe('已把 2 筆記錄合併成一組。');
  });

  it('closing the sheet writes nothing', () => {
    const fixture = render();
    button(fixture)!.click();
    fixture.detectChanges();
    http.expectOne(request => request.url === '/api/accounting/entries').flush({ items: [OTHER], total: 1, limit: 500, offset: 0 });
    fixture.detectChanges();
    el(fixture).querySelector<HTMLButtonElement>('.sheet-cancel')!.click();
    fixture.detectChanges();
    expect(el(fixture).querySelector('app-merge-sheet')).toBeNull();
    expect(TestBed.inject(GroupChangeService).outcome()).toBeNull();
  });

  it('shows the notice of a release on a former member\'s page, and reads the record again after 復原', () => {
    const fixture = render();
    const changes = TestBed.inject(GroupChangeService);
    changes.released(
      { group_id: 4, member_ids: [42, 50], name: '東京旅行', merchant: null, description: null, remergeable: true, filled: [], released_matches: [] },
      id => `記錄 ${id}`,
    );
    fixture.detectChanges();
    expect(el(fixture).querySelector('.notice-title')?.textContent).toBe('已分開成 2 筆記錄，群組已移除。');
    const toast = TestBed.inject(ToastService);
    toast.runAction(toast.current()!.id);
    http.expectOne('/api/accounting/splits/merge').flush(MERGED);
    fixture.detectChanges();
    answer(ENTRY);
    fixture.detectChanges();
    expect(el(fixture).querySelector('.group-change-notice')).toBeNull();
  });
});
