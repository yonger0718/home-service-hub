import { Component, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { describe, expect, it } from 'vitest';

import { AccountsOverviewComponent } from './accounts-overview';
import { AccountsOverview } from './accounts-overview.service';

@Component({
  imports: [AccountsOverviewComponent],
  template: `<app-accounts-overview [data]="data()" />`,
})
class HostComponent {
  readonly data = signal<AccountsOverview>({
    currency: 'TWD',
    groups: [
      { name: '現金', subtotal: 0, partial: false },
      { name: '外幣', subtotal: null, partial: true },
      { name: '信用卡', subtotal: -500, partial: false },
      { name: '銀行', subtotal: 1000, partial: false },
    ],
    importFailed: false,
    excludedCount: 0,
  });
}

describe('AccountsOverviewComponent', () => {
  function render(initial?: Partial<AccountsOverview>) {
    const fixture = TestBed.createComponent(HostComponent);
    if (initial) {
      fixture.componentInstance.data.update(prev => ({ ...prev, ...initial }));
    }
    fixture.detectChanges();
    return fixture;
  }

  it('orders groups by |subtotal| descending with null last, sets bar widths and neg class', () => {
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('.ao-heading')?.textContent?.trim()).toBe('資產與負債');
    expect(el.querySelector('.ao-sub')?.textContent?.trim()).toBe('各分組合計，換算成 TWD');

    const rows = Array.from(el.querySelectorAll('.ao-row'));
    expect(rows.map(r => r.querySelector('.ao-name')?.textContent?.trim())).toEqual(['銀行', '信用卡', '現金', '外幣']);

    // 1000 → 100%
    const bar0 = rows[0].querySelector<HTMLElement>('.ao-bar')!;
    expect(bar0.style.width).toBe('100%');
    expect(bar0.classList.contains('neg')).toBe(false);
    expect(rows[0].querySelector('.ao-amt')?.textContent?.trim()).toBe('+$1,000');
    expect(rows[0].querySelector('.ao-amt')?.classList.contains('neg')).toBe(false);

    // -500 → 50% with neg
    const bar1 = rows[1].querySelector<HTMLElement>('.ao-bar')!;
    expect(bar1.style.width).toBe('50%');
    expect(bar1.classList.contains('neg')).toBe(true);
    expect(rows[1].querySelector('.ao-amt')?.textContent?.trim()).toBe('−$500');
    expect(rows[1].querySelector('.ao-amt')?.classList.contains('neg')).toBe(true);

    // 0 → 0%
    const bar2 = rows[2].querySelector<HTMLElement>('.ao-bar')!;
    expect(bar2.style.width).toBe('0%');
    expect(rows[2].querySelector('.ao-amt')?.textContent?.trim()).toBe('$0');

    // null → no bar, — and 部分帳戶未換算
    expect(rows[3].querySelector('.ao-bar')).toBeNull();
    expect(rows[3].querySelector('.ao-amt')?.textContent?.trim()).toBe('—');
    expect(rows[3].querySelector('.ao-hint')?.textContent?.trim()).toBe('部分帳戶未換算');

    // Closing line
    expect(el.querySelector('.ao-closing')?.textContent?.trim()).toBe('選左邊的帳戶看明細，或按 ＋ 新增');
  });

  it('marks a group whose subtotal leaves some accounts out, once per row', () => {
    const fixture = render({
      groups: [
        { name: '甲組', subtotal: 1000, partial: true },
        { name: '乙組', subtotal: 500, partial: false },
        { name: '丙組', subtotal: null, partial: true },
      ],
    });
    const rows = Array.from((fixture.nativeElement as HTMLElement).querySelectorAll('.ao-row'));
    const hints = (row: Element) => Array.from(row.querySelectorAll('.ao-hint')).map(hint => hint.textContent?.trim());
    expect(hints(rows[0])).toEqual(['部分帳戶未換算']);
    expect(rows[0].querySelector('.ao-bar')).not.toBeNull();
    expect(rows[0].querySelector('.ao-amt')?.textContent?.trim()).toBe('+$1,000');
    expect(hints(rows[1])).toEqual([]);
    expect(hints(rows[2])).toEqual(['部分帳戶未換算']);
    expect(rows[2].querySelector('.ao-bar')).toBeNull();
  });

  it('keeps ties in list order and floors tiny non-zero bars at 2%', () => {
    const fixture = render({
      groups: [
        { name: '甲組', subtotal: 1000, partial: false },
        { name: '乙組', subtotal: -1000, partial: false },
        { name: '丙組', subtotal: 1, partial: false },
      ],
    });
    const el = fixture.nativeElement as HTMLElement;
    const rows = Array.from(el.querySelectorAll('.ao-row'));
    expect(rows.map(r => r.querySelector('.ao-name')?.textContent?.trim())).toEqual(['甲組', '乙組', '丙組']);
    expect(rows[2].querySelector<HTMLElement>('.ao-bar')!.style.width).toBe('2%');
  });

  it('omits 需要處理 when nothing is flagged and renders each line when set', () => {
    const fixture = render({ importFailed: false, excludedCount: 0 });
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.ao-todos')).toBeNull();

    fixture.componentInstance.data.update(prev => ({ ...prev, importFailed: true }));
    fixture.detectChanges();
    expect(Array.from(el.querySelectorAll('.ao-todo')).map(item => item.textContent?.trim())).toEqual(['最近一次匯入失敗']);

    fixture.componentInstance.data.update(prev => ({ ...prev, importFailed: false, excludedCount: 2 }));
    fixture.detectChanges();
    expect(Array.from(el.querySelectorAll('.ao-todo')).map(item => item.textContent?.trim())).toEqual(['2 個帳戶未換算，未計入淨值']);

    fixture.componentInstance.data.update(prev => ({ ...prev, importFailed: true }));
    fixture.detectChanges();
    const todos = el.querySelector('.ao-todos')!;
    expect(todos.querySelector('.ao-heading')?.textContent?.trim()).toBe('需要處理');
    expect(Array.from(todos.querySelectorAll('.ao-todo')).map(item => item.textContent?.trim())).toEqual([
      '最近一次匯入失敗',
      '2 個帳戶未換算，未計入淨值',
    ]);
    // Nothing in the pane links anywhere: every line is a statement about the list on the left.
    expect(el.querySelector('a')).toBeNull();
  });
});
