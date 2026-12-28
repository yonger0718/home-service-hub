import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { beforeEach, describe, expect, it } from 'vitest';

import { GroupChangeService } from '../group-change.service';
import { GroupChangeNoticeComponent } from './group-change-notice';

describe('GroupChangeNoticeComponent', () => {
  let changes: GroupChangeService;

  beforeEach(() => {
    TestBed.configureTestingModule({ imports: [GroupChangeNoticeComponent], providers: [provideHttpClient(), provideHttpClientTesting()] });
    changes = TestBed.inject(GroupChangeService);
  });

  function render(entryId: number | null) {
    const fixture = TestBed.createComponent(GroupChangeNoticeComponent);
    fixture.componentRef.setInput('entryId', entryId);
    fixture.detectChanges();
    return fixture;
  }

  it('shows nothing without an outcome, or on the page of a record the change did not touch', () => {
    expect(render(42).nativeElement.querySelector('.group-change-notice')).toBeNull();
    changes.merged({ group_id: 8, member_ids: [42, 43], name: null, merchant: null, description: null, released_matches: [] });
    expect(render(99).nativeElement.querySelector('.group-change-notice')).toBeNull();
    expect(render(null).nativeElement.querySelector('.group-change-notice')).toBeNull();
  });

  it('shows the heading and the lines on a member\'s page as a status, and ✕ (labelled) closes it', () => {
    changes.released(
      { group_id: 4, member_ids: [42, 43], name: '東京旅行', merchant: null, description: null, remergeable: false, filled: [{ entry_id: 43, fields: ['name'] }], released_matches: [] },
      id => `記錄 ${id}`,
    );
    const fixture = render(43);
    const el = fixture.nativeElement as HTMLElement;
    const notice = el.querySelector('.group-change-notice');
    expect(notice?.getAttribute('role')).toBe('status');
    expect(el.querySelector('.notice-title')?.textContent).toBe('已分開成 2 筆記錄，群組已移除。');
    expect(Array.from(el.querySelectorAll('.notice-line')).map(node => node.textContent)).toEqual([
      '這 1 筆原本沒有自己的名稱或商家，已補上群組的：記錄 43（名稱）。',
      '這個群組分開後不能用「合併」還原（幣別不同、日期相差超過 7 天，或超過 50 筆），所以不會有「復原」。',
    ]);
    const close = el.querySelector<HTMLButtonElement>('.notice-close')!;
    expect(close.getAttribute('aria-label')).toBe('關閉這則說明');
    expect(close.getAttribute('title')).toBe('關閉這則說明');
    close.click();
    fixture.detectChanges();
    expect(el.querySelector('.group-change-notice')).toBeNull();
    expect(changes.outcome()).toBeNull();
  });
});
