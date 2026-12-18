import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { pullGrab } from '../../sheet-pull.testing';
import { EinvoiceTarget, InboxEinvoice } from '../einvoice.model';
import { AppEinvoiceTargetSheetComponent } from './einvoice-target-sheet';

const INVOICE = {
  id: 7,
  seller_name: '示範早餐店',
  issue_date: '2026-09-03',
  total_amount: '120',
  candidates: [],
  offer_mute: false,
  state: 'unmatched',
} as unknown as InboxEinvoice;

const row = (id: number, kind: 'entry' | 'group' = 'entry'): EinvoiceTarget => ({
  kind,
  id,
  account_name: '玉山',
  date: '2026-09-03',
  amount: '120.0000',
  currency: 'TWD',
  category: null,
  name: '早餐',
});

describe('AppEinvoiceTargetSheetComponent', () => {
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [AppEinvoiceTargetSheetComponent],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  function render(invoice: InboxEinvoice = INVOICE) {
    const fixture = TestBed.createComponent(AppEinvoiceTargetSheetComponent);
    fixture.componentRef.setInput('invoice', invoice);
    const picked = vi.fn();
    fixture.componentInstance.picked.subscribe(picked);
    fixture.detectChanges();
    const req = http.expectOne((r) => r.url === '/api/accounting/einvoices/7/targets');
    return { fixture, el: fixture.nativeElement as HTMLElement, picked, req };
  }

  it('shows 讀取中, then lists targets and emits picked', () => {
    const { fixture, el, picked, req } = render();
    expect(el.textContent).toContain('讀取中');
    req.flush([row(3), row(4, 'group')]);
    fixture.detectChanges();
    const rows = el.querySelectorAll<HTMLButtonElement>('.target-row');
    expect(rows.length).toBe(2);
    rows[0].click();
    expect(picked).toHaveBeenCalledWith({ entry_id: 3 });
    rows[1].click();
    expect(picked).toHaveBeenCalledWith({ group_id: 4 });
  });

  it("rows read as the flow's answers: name / account · date · category / amount without a sign, with 日期差 and 金額差", () => {
    const { fixture, el, req } = render();
    req.flush([
      row(3),
      { ...row(4), amount: '-130.0000', date: '2026-09-05', category: '餐飲', name: null },
    ]);
    fixture.detectChanges();
    const rows = Array.from(el.querySelectorAll<HTMLElement>('.target-row'));
    const parts = (r: HTMLElement) => [
      r.querySelector('.target-name')?.textContent?.trim(),
      r.querySelector('.target-sub')?.textContent?.trim(),
      r.querySelector('.target-amount')?.textContent?.trim(),
      Array.from(r.querySelectorAll('.target-diff')).map((c) => c.textContent?.trim()),
    ];
    expect(parts(rows[0])).toEqual(['早餐', '玉山 · 09/03', '$120', []]);
    expect(parts(rows[1])).toEqual([
      '餐飲',
      '玉山 · 09/05 · 餐飲',
      '$130',
      ['日期差 2 天', '金額差 $10'],
    ]);
  });

  it('omits 金額差 for a fractional invoice against a whole target while keeping 日期差', () => {
    const { fixture, el, req } = render({ ...INVOICE, total_amount: '9.99' });
    req.flush([{ ...row(5), amount: '-330.0000', date: '2026-09-05', name: '雲端月費' }]);
    fixture.detectChanges();
    const r = el.querySelector<HTMLElement>('.target-row')!;
    expect(Array.from(r.querySelectorAll('.target-diff')).map((c) => c.textContent?.trim())).toEqual(['日期差 2 天']);
  });

  it('says so when there is nothing to link', () => {
    const { fixture, el, req } = render();
    req.flush([]);
    fixture.detectChanges();
    expect(el.textContent).toContain('沒有可連結的帳');
  });

  it('says so when the read fails', () => {
    const { fixture, el, req } = render();
    req.flush('x', { status: 500, statusText: 'err' });
    fixture.detectChanges();
    expect(el.textContent).toContain('讀取失敗');
  });

  it('a pull on the grab bar closes the sheet', () => {
    const { fixture, el, picked, req } = render();
    req.flush([row(3)]);
    fixture.detectChanges();
    const closed = vi.fn();
    fixture.componentInstance.closed.subscribe(closed);
    pullGrab(el.querySelector<HTMLElement>('.sheet .grab')!);
    fixture.detectChanges();
    expect(closed).toHaveBeenCalledTimes(1);
    expect(picked).not.toHaveBeenCalled();
  });
});
