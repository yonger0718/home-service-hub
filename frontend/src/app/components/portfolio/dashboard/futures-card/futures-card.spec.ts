import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { of, throwError } from 'rxjs';
import { describe, expect, it, vi } from 'vitest';

import { FuturesSummary } from '../../../../models/portfolio.model';
import { PortfolioService } from '../../../../services/portfolio.service';
import { futuresStaleSince } from '../../futures-stale';
import { FuturesCardComponent } from './futures-card';

function summary(over: Partial<FuturesSummary> = {}): FuturesSummary {
  return {
    as_of: '2026-11-23',
    prev_trading_day: '2026-11-21',
    value: { total_equity: '500000', balance: '500000', source_date: '2026-11-23', source_kind: 'daily', positions_open: false, frozen: false },
    latest_daily: {
      statement_date: '2026-11-23',
      withdrawable: '300000',
      initial_margin: '100000',
      maintenance_margin: '80000',
      excess_margin: '120000',
      margin_call: '0',
    },
    month: { month: '2026-11', pnl: '12000', pnl_complete: true, pnl_reason: null, futures_realized: '8000' },
    ...over,
  };
}

function render(result: FuturesSummary | Error) {
  const getFuturesSummary = vi.fn(() => (result instanceof Error ? throwError(() => result) : of(result)));
  TestBed.configureTestingModule({ providers: [provideRouter([]), { provide: PortfolioService, useValue: { getFuturesSummary } }] });
  const fixture = TestBed.createComponent(FuturesCardComponent);
  const emitted: (string | null)[] = [];
  fixture.componentInstance.staleSince.subscribe(v => emitted.push(v));
  fixture.detectChanges();
  const el = fixture.nativeElement as HTMLElement;
  return { fixture, el, emitted, text: () => el.textContent!.replace(/\s+/g, ' ') };
}

/** An element's child texts joined by one space (inter-element whitespace is not rendered; the gap is CSS). */
function parts(n: Element): string {
  return Array.from(n.children).map(c => c.textContent!.replace(/\s+/g, ' ').trim()).join(' ');
}

describe('FuturesCardComponent', () => {
  const detailLink = (el: HTMLElement) => Array.from(el.querySelectorAll<HTMLAnchorElement>('a')).find(a => a.textContent?.includes('明細'));

  it('shows detail link when data present: 明細 › (the › is decoration)', () => {
    const link = detailLink(render(summary()).el);
    expect(link?.getAttribute('href')).toMatch(/\/portfolio\/futures$/);
    expect(link?.textContent?.replace(/\s+/g, ' ').trim()).toBe('明細 ›');
    expect(link?.querySelector('[aria-hidden="true"]')?.textContent).toBe('›');
  });

  it('hides detail link when no statements', () => {
    expect(detailLink(render(summary({ value: null, latest_daily: null, month: null })).el)).toBeUndefined();
  });

  it('hides detail link on error', () => {
    expect(detailLink(render(new Error('x')).el)).toBeUndefined();
  });

  it('dates the margins at the right of the 保證金 heading when the latest daily is older than the monthly source', () => {
    const base = summary();
    const { el, text } = render(summary({ value: { ...base.value!, source_kind: 'monthly', source_date: '2026-11-30' }, latest_daily: { ...base.latest_daily!, statement_date: '2026-11-23' } }));
    const head = el.querySelector('[data-testid="futures-margin-head"]')!;
    expect(head.querySelector('.futures-margin-title')!.textContent!.trim()).toBe('保證金');
    expect(head.querySelector('[data-testid="futures-margin-date"]')!.textContent!.trim()).toBe('資料到 11/23');
    expect(text()).not.toContain('保證金資料日');
  });

  it('shows no margin date when the daily is the source date', () => {
    const { el, text } = render(summary());
    expect(el.querySelector('[data-testid="futures-margin-head"]')!.textContent!.trim()).toBe('保證金');
    expect(el.querySelector('[data-testid="futures-margin-date"]')).toBeNull();
    expect(text()).not.toContain('保證金資料日');
  });

  it('does not colour a positive equity red, keeps the negative style', () => {
    const pos = render(summary());
    expect(pos.el.querySelector('[data-testid="futures-equity"]')!.classList.contains('up')).toBe(false);
    TestBed.resetTestingModule();
    const base = summary();
    const neg = render(summary({ value: { ...base.value!, total_equity: '-500' } }));
    expect(neg.el.querySelector('[data-testid="futures-equity"]')!.classList.contains('down')).toBe(true);
  });

  it('reloads when the refresh token changes, not on the first input', () => {
    const { fixture, el } = render(summary());
    const service = TestBed.inject(PortfolioService) as unknown as { getFuturesSummary: ReturnType<typeof vi.fn> };
    expect(service.getFuturesSummary).toHaveBeenCalledTimes(1);
    fixture.componentRef.setInput('refresh', 0);
    fixture.detectChanges();
    expect(service.getFuturesSummary).toHaveBeenCalledTimes(1);
    fixture.componentRef.setInput('refresh', 1);
    fixture.detectChanges();
    expect(service.getFuturesSummary).toHaveBeenCalledTimes(2);
    expect(el.textContent).toContain('永豐期貨');
  });

  it('renders summary fields', () => {
    const { text } = render(summary());
    const t = text();
    expect(t).toContain('永豐期貨');
    expect(t).toContain('權益總值');
    expect(t).toContain('$500,000');
    expect(t).toContain('保證金');
    expect(t).toContain('可動用（可出金）');
    expect(t).toContain('$300,000');
    expect(t).toContain('原始 / 維持');
    expect(t).toContain('$100,000 / $80,000');
    expect(t).toContain('超額 / 追繳');
    expect(t).toContain('$120,000 / $0');
    expect(t).toContain('本月損益（含未平倉）');
    expect(t).toContain('+$12,000');
    expect(t).toContain('其中期貨已平倉');
    expect(t).toContain('+$8,000');
    expect(t).toContain('資料到 11/23');
    expect(t).not.toContain('留倉中');
    expect(t).not.toContain('本月期貨平倉損益');
    expect(t).not.toContain('保證金資料日');
    expect(t).not.toContain('資料日 ');
    expect(t).not.toContain('風險指標');
  });

  it('no longer reads value.frozen: no 數字停在 note, no banner', () => {
    const base = summary();
    const { el, text } = render(summary({ value: { ...base.value!, frozen: true, source_date: '2026-10-31', source_kind: 'monthly' } }));
    expect(text()).not.toContain('數字停在');
    expect(el.querySelector('[data-testid="futures-stale"]')).toBeNull();
    expect(parts(el.querySelector('[data-testid="futures-status"]')!)).toBe('沒有留倉 資料到 10/31 · 月對帳單');
  });

  it('empty state is one compact line: title and text on one row, no full card title block', () => {
    const { el, text } = render(summary({ value: null, latest_daily: null, month: null }));
    const line = el.querySelector('[data-testid="futures-compact"]');
    expect(line).not.toBeNull();
    expect(line!.textContent!.replace(/\s+/g, ' ').trim()).toBe('永豐期貨 · 尚無期貨對帳單');
    expect(el.querySelectorAll('h2').length).toBe(1);
    expect(el.querySelector('.card-title')).toBeNull();
    expect(el.querySelector('.futures-cols')).toBeNull();
    expect(text()).not.toContain('權益總值');
  });

  it('negative equity renders', () => {
    const base = summary();
    const { el, text } = render(summary({ value: { ...base.value!, total_equity: '-1234' } }));
    expect(text()).toContain('−$1,234');
    expect(el.querySelector('[data-testid="futures-equity"]')!.classList.contains('down')).toBe(true);
  });

  it('a null month P&L shows 「—」 and nothing else', () => {
    const base = summary();
    const { el, text } = render(summary({ month: { ...base.month!, pnl: null, pnl_complete: false, pnl_reason: 'no_baseline' } }));
    expect(el.querySelector('[data-testid="futures-pnl"]')!.textContent!.trim()).toBe('—');
    expect(text()).not.toContain('沒有上月底基準');
  });

  it('findings marks incomplete', () => {
    const base = summary();
    const { text } = render(summary({ month: { ...base.month!, pnl_complete: false, pnl_reason: 'findings' } }));
    expect(text()).toContain('+$12,000');
    expect(text()).toContain('可能不完整');
  });

  it('margin rows show dash without a daily statement', () => {
    const { text } = render(summary({ latest_daily: null }));
    expect(text()).toContain('可動用（可出金）—');
    expect(text()).toContain('原始 / 維持—');
    expect(text()).toContain('超額 / 追繳—');
  });

  function marginRow(el: HTMLElement): HTMLElement {
    return el.querySelector('[data-testid="futures-margin-row"]') as HTMLElement;
  }

  function daily(over: Partial<NonNullable<FuturesSummary['latest_daily']>>): FuturesSummary {
    const base = summary();
    return summary({ latest_daily: { ...base.latest_daily!, ...over } });
  }

  it('a margin call above zero warns: amber row class, ⚠ icon (aria-hidden) and the word 追繳', () => {
    const { el } = render(daily({ excess_margin: '-110000', margin_call: '110000' }));
    const row = marginRow(el);
    expect(row.classList.contains('futures-row--warn')).toBe(true);
    const tag = row.querySelector('[data-testid="futures-margin-warn"]')!;
    expect(tag.textContent!.trim()).toBe('追繳');
    const icon = tag.querySelector('i.pi.pi-exclamation-triangle')!;
    expect(icon.getAttribute('aria-hidden')).toBe('true');
    expect(row.textContent!.replace(/\s+/g, ' ')).toContain('−$110,000 / $110,000');
  });

  it('a negative excess margin with no call yet warns with 注意追繳', () => {
    const { el } = render(daily({ excess_margin: '-5000', margin_call: '0' }));
    const row = marginRow(el);
    expect(row.classList.contains('futures-row--warn')).toBe(true);
    expect(row.querySelector('[data-testid="futures-margin-warn"]')!.textContent!.trim()).toBe('注意追繳');
  });

  it('a margin call alone (excess ≥ 0) still warns with 追繳', () => {
    const { el } = render(daily({ excess_margin: '0', margin_call: '1' }));
    expect(marginRow(el).classList.contains('futures-row--warn')).toBe(true);
    expect(marginRow(el).querySelector('[data-testid="futures-margin-warn"]')!.textContent!.trim()).toBe('追繳');
  });

  it('boundary: 超額 $0 and 追繳 $0 is the plain state (no warning, no icon, no accent class)', () => {
    const { el } = render(daily({ excess_margin: '0', margin_call: '0' }));
    const row = marginRow(el);
    expect(row.classList.contains('futures-row--warn')).toBe(false);
    expect(row.querySelector('[data-testid="futures-margin-warn"]')).toBeNull();
    expect(el.querySelector('.pi-exclamation-triangle')).toBeNull();
    expect(el.querySelector('.margin-call')).toBeNull();
    expect(row.textContent!.replace(/\s+/g, ' ')).toContain('$0 / $0');
  });

  it('the normal state carries no accent / danger class on the margin values', () => {
    const { el } = render(summary());
    expect(marginRow(el).classList.contains('futures-row--warn')).toBe(false);
    expect(el.querySelector('.margin-call')).toBeNull();
    expect(el.querySelector('[data-testid="futures-margin-warn"]')).toBeNull();
  });

  it('two groups in order: equity and month P&L first; the 保證金 heading and margins second', () => {
    const base = summary();
    const { el } = render(
      summary({
        value: { ...base.value!, positions_open: true, source_kind: 'monthly', source_date: '2026-11-30' },
        latest_daily: { ...base.latest_daily!, statement_date: '2026-11-23' },
      }),
    );
    const main = el.querySelector('[data-testid="futures-col-main"]')!;
    const margin = el.querySelector('[data-testid="futures-col-margin"]')!;
    expect(main.compareDocumentPosition(margin) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const mainText = main.textContent!.replace(/\s+/g, ' ');
    expect(mainText).toContain('權益總值');
    expect(mainText).toContain('本月損益（含未平倉）');
    expect(mainText).toContain('其中期貨已平倉');
    expect(mainText).not.toContain('保證金');
    expect(mainText).not.toContain('資料到');
    const marginText = margin.textContent!.replace(/\s+/g, ' ');
    expect(marginText).toContain('可動用（可出金）');
    expect(marginText).toContain('原始 / 維持');
    expect(marginText).toContain('超額 / 追繳');
    // The heading (with its 資料到 note) comes first in the margin column.
    const head = margin.querySelector('[data-testid="futures-margin-head"]')!;
    expect(margin.firstElementChild).toBe(head);
    expect(parts(head)).toBe('保證金 資料到 11/23');
    expect(margin.lastElementChild).toBe(marginRow(el));
  });

  it('a negative excess of −1 warns (注意追繳) and a call of 1 warns (追繳)', () => {
    const neg = render(daily({ excess_margin: '-1', margin_call: '0' }));
    expect(marginRow(neg.el).classList.contains('futures-row--warn')).toBe(true);
    expect(marginRow(neg.el).querySelector('[data-testid="futures-margin-warn"]')!.textContent!.trim()).toBe('注意追繳');
    TestBed.resetTestingModule();
    const call = render(daily({ excess_margin: '-1', margin_call: '1' }));
    expect(marginRow(call.el).classList.contains('futures-row--warn')).toBe(true);
    expect(marginRow(call.el).querySelector('[data-testid="futures-margin-warn"]')!.textContent!.trim()).toBe('追繳');
  });

  it('judges the warning on the displayed figure: sub-dollar amounts shown as $0 stay calm', () => {
    const { el } = render(daily({ excess_margin: '-0.4', margin_call: '0.4' }));
    expect(marginRow(el).classList.contains('futures-row--warn')).toBe(false);
    expect(el.querySelector('[data-testid="futures-margin-warn"]')).toBeNull();
  });

  it('has no margin date note when there is no daily statement', () => {
    const { el, text } = render(summary({ latest_daily: null }));
    expect(el.querySelector('[data-testid="futures-margin-head"]')!.textContent!.trim()).toBe('保證金');
    expect(el.querySelector('[data-testid="futures-margin-date"]')).toBeNull();
    expect(text()).not.toContain('保證金資料日');
  });

  it('one shared grid: cells in one-column order, each keyed to its two-column slot', () => {
    const base = summary();
    const { el } = render(
      summary({
        value: { ...base.value!, source_kind: 'monthly', source_date: '2026-11-30' },
        latest_daily: { ...base.latest_daily!, statement_date: '2026-11-23' },
      }),
    );
    const grid = el.querySelector('.futures-grid')!;
    const cells = [...grid.querySelectorAll<HTMLElement>('[data-cell]')];
    expect(cells.map(c => c.dataset['cell'])).toEqual(['l1', 'l2', 'l3', 'l4', 'r1', 'r2', 'r3', 'r4']);
    const text = (c: HTMLElement) => c.textContent!.replace(/\s+/g, ' ').trim();
    expect(text(cells[0])).toContain('權益總值');
    expect(text(cells[1])).toContain('本月損益（含未平倉）');
    expect(text(cells[2])).toContain('其中期貨已平倉');
    expect(text(cells[3])).toContain('累計損益（扣掉出入金）');
    expect(parts(cells[4])).toBe('保證金 資料到 11/23');
    expect(text(cells[5])).toContain('可動用（可出金）');
    expect(text(cells[6])).toContain('原始 / 維持');
    expect(text(cells[7])).toContain('超額 / 追繳');
    // Every cell belongs to the one grid (the group wrappers are display: contents), and nothing caps its width.
    for (const c of cells) expect(c.closest('.futures-grid')).toBe(grid);
    expect(el.querySelector('.futures-cols, .futures-cols--wide')).toBeNull();
  });

  it('has no stacked input any more (the container query decides the columns)', () => {
    const { fixture } = render(summary());
    expect(() => fixture.componentRef.setInput('stacked', true)).toThrow();
  });

  it('shows a compact error line when the summary fails to load', () => {
    const { el } = render(new Error('boom'));
    const line = el.querySelector('[data-testid="futures-compact"]')!;
    expect(line.textContent!.replace(/\s+/g, ' ').trim()).toBe('永豐期貨 · 期貨資料載入失敗');
    expect(line.querySelector('[role="alert"]')!.textContent).toContain('期貨資料載入失敗');
  });

  describe('stale rule (futuresStaleSince)', () => {
    const at = (positionsOpen: boolean, prev: string | null | undefined | 'missing') => {
      const base = summary();
      const s = summary({ value: { ...base.value!, source_date: '2026-11-16', positions_open: positionsOpen } });
      // The shared fixture carries the field (the API has it since PR B); an API before it has no such key.
      if (prev === 'missing') delete s.prev_trading_day;
      else s.prev_trading_day = prev;
      return s;
    };

    it.each([
      [true, 'missing', null],
      [true, undefined, null],
      [true, null, null],
      [true, '2026-11-16', null],
      [true, '2026-11-13', null],
      [true, '2026-11-17', '2026-11-16'],
      [true, 'not-a-date', null],
      [true, '2026/11/17', null],
      [true, '2026-11-17T00:00:00Z', null],
      [false, 'missing', null],
      [false, null, null],
      [false, '2026-11-16', null],
      [false, '2026-11-17', null],
    ] as const)('留倉 %s, prev_trading_day %s → %s', (open, prev, expected) => {
      const s = at(open, prev);
      if (prev === 'missing') expect('prev_trading_day' in s).toBe(false);
      expect(futuresStaleSince(s)).toBe(expected);
    });

    it('no value or no summary is never stale', () => {
      expect(futuresStaleSince(summary({ value: null, latest_daily: null, month: null, prev_trading_day: '2026-11-24' }))).toBeNull();
      expect(futuresStaleSince(null)).toBeNull();
    });
  });

  describe('C1 status line', () => {
    const status = (el: HTMLElement) => el.querySelector('[data-testid="futures-status"]') as HTMLElement | null;
    const flat = parts;

    it('留倉中 chip (primary tint) and 資料到 MM/DD when positions are open and the data is current', () => {
      const base = summary();
      const { el } = render(summary({ value: { ...base.value!, positions_open: true }, prev_trading_day: '2026-11-23' }));
      const line = status(el)!;
      expect(flat(line)).toBe('留倉中 資料到 11/23');
      const chip = line.querySelector('.futures-chip')!;
      expect(chip.textContent!.trim()).toBe('留倉中');
      expect(chip.classList.contains('futures-chip--open')).toBe(true);
      expect(el.querySelector('[data-testid="futures-stale"]')).toBeNull();
    });

    it('沒有留倉 chip (neutral) when no positions are open', () => {
      const { el } = render(summary());
      const line = status(el)!;
      expect(flat(line)).toBe('沒有留倉 資料到 11/23');
      expect(line.querySelector('.futures-chip')!.classList.contains('futures-chip--open')).toBe(false);
    });

    it('沒有留倉 is never stale, even when the data is older than the previous trading day', () => {
      const base = summary();
      const { el } = render(summary({ value: { ...base.value!, source_date: '2026-09-30' }, prev_trading_day: '2026-11-23' }));
      expect(flat(status(el)!)).toBe('沒有留倉 資料到 09/30');
      expect(el.querySelector('[data-testid="futures-stale"]')).toBeNull();
    });

    it('adds 「 · 月對帳單」 when the source is a monthly statement', () => {
      const base = summary();
      const { el } = render(summary({ value: { ...base.value!, positions_open: true, source_kind: 'monthly', source_date: '2026-11-30' } }));
      expect(flat(status(el)!)).toBe('留倉中 資料到 11/30 · 月對帳單');
    });

    it('sits under the title, before the rows', () => {
      const { el } = render(summary());
      const line = status(el)!;
      const grid = el.querySelector('.futures-grid')!;
      expect(line.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });
  });

  it('「到匯入頁 ›」 keeps a visible gap before ›: the flex link sets a gap (flex drops the &ngsp; space)', () => {
    const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/dashboard/futures-card/futures-card.scss'), 'utf8');
    const start = css.indexOf('\n.futures-stale-link {');
    expect(start).toBeGreaterThan(-1);
    const rule = css.slice(start, css.indexOf('\n}', start + 1)).replace(/\s+/g, ' ');
    expect(rule).toContain('display: inline-flex;');
    expect(rule).toMatch(/(?<![\w-])(column-)?gap: 0\.25em;/);
  });

  describe('C2 stale banner', () => {
    const stale = () => {
      const base = summary();
      return summary({ value: { ...base.value!, positions_open: true, source_date: '2026-11-16' }, latest_daily: { ...base.latest_daily!, statement_date: '2026-11-16' }, prev_trading_day: '2026-11-23' });
    };

    it('replaces the C1 line with a status banner: icon, title, body and the import link', () => {
      const { el } = render(stale());
      expect(el.querySelector('[data-testid="futures-status"]')).toBeNull();
      const banner = el.querySelector('[data-testid="futures-stale"]') as HTMLElement;
      expect(banner.getAttribute('role')).toBe('status');
      expect(banner.querySelector('.futures-stale-icon')!.getAttribute('aria-hidden')).toBe('true');
      expect(banner.querySelector('.futures-stale-title')!.textContent!.trim()).toBe('留倉中，11/16 之後沒有新對帳單');
      expect(banner.querySelector('.futures-stale-body')!.textContent!.trim()).toBe('權益和本月損益停在 11/16，總資產裡的期貨權益也是。');
      const link = banner.querySelector<HTMLAnchorElement>('a.futures-stale-link')!;
      expect(link.textContent!.replace(/\s+/g, ' ').trim()).toBe('到匯入頁 ›');
      expect(link.querySelector('[aria-hidden="true"]')!.textContent).toBe('›');
      expect(link.getAttribute('href')).toBe('/portfolio/import#sinopac-futures');
    });

    it('keeps the rows, the 可能不完整 note and the 明細 link under the banner', () => {
      const s = stale();
      s.month = { ...s.month!, pnl_complete: false, pnl_reason: 'findings' };
      const { el, text } = render(s);
      expect(text()).toContain('權益總值');
      expect(text()).toContain('可能不完整');
      const banner = el.querySelector('[data-testid="futures-stale"]')!;
      expect(banner.compareDocumentPosition(el.querySelector('.futures-grid')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(Array.from(el.querySelectorAll('a')).some(a => a.textContent?.includes('明細'))).toBe(true);
    });
  });

  describe('C3 rows', () => {
    it('其中期貨已平倉 is an indented sub-row of 本月損益 with gain / loss colour', () => {
      const { el } = render(summary());
      const sub = el.querySelector('[data-testid="futures-realized-row"]')!;
      expect(sub.classList.contains('futures-row--sub')).toBe(true);
      expect(sub.querySelector('.futures-label')!.textContent!.trim()).toBe('其中期貨已平倉');
      const value = sub.querySelector('.futures-value')!;
      expect(value.textContent!.trim()).toBe('+$8,000');
      expect(value.classList.contains('up')).toBe(true);
    });

    it('a negative realized figure takes the down colour, zero none', () => {
      const base = summary();
      const neg = render(summary({ month: { ...base.month!, futures_realized: '-300' } }));
      expect(neg.el.querySelector('[data-testid="futures-realized-row"] .futures-value')!.classList.contains('down')).toBe(true);
      TestBed.resetTestingModule();
      const zero = render(summary({ month: { ...base.month!, futures_realized: '0' } }));
      const v = zero.el.querySelector('[data-testid="futures-realized-row"] .futures-value')!;
      expect(v.classList.contains('up') || v.classList.contains('down')).toBe(false);
    });

    it('本月損益 keeps its gain / loss colour', () => {
      const base = summary();
      const { el } = render(summary({ month: { ...base.month!, pnl: '-500' } }));
      expect(el.querySelector('[data-testid="futures-pnl"] .down')!.textContent!.trim()).toBe('−$500');
    });
  });

  describe('D2 累計損益 row', () => {
    const row = (el: HTMLElement) => el.querySelector<HTMLElement>('[data-testid="futures-cumulative-row"]')!;
    const val = (el: HTMLElement) => row(el).querySelector<HTMLElement>('.futures-value')!;

    it('is a top-level l4 row right after 其中期貨已平倉, labelled 累計損益（扣掉出入金）', () => {
      const { el } = render(summary({ cumulative: { date: '2026-11-23', pnl: '2000' } }));
      const r = row(el);
      expect(r.dataset['cell']).toBe('l4');
      expect(r.classList.contains('futures-row--sub')).toBe(false);
      expect(r.previousElementSibling).toBe(el.querySelector('[data-testid="futures-realized-row"]'));
      expect(r.querySelector('.futures-label')!.textContent).toContain('累計損益（扣掉出入金）');
    });

    it('shows the signed amount with the gain / loss colour', () => {
      const up = render(summary({ cumulative: { date: '2026-11-23', pnl: '2000' } }));
      expect(val(up.el).textContent!.trim()).toBe('+$2,000');
      expect(val(up.el).querySelector('.up')).not.toBeNull();
      TestBed.resetTestingModule();
      const down = render(summary({ cumulative: { date: '2026-11-23', pnl: '-1000' } }));
      expect(val(down.el).textContent!.trim()).toBe('−$1,000');
      expect(val(down.el).querySelector('.down')).not.toBeNull();
    });

    it('shows 「—」 when cumulative is null or missing', () => {
      const nul = render(summary({ cumulative: null }));
      expect(val(nul.el).textContent!.trim()).toBe('—');
      expect(val(nul.el).querySelector('.up, .down')).toBeNull();
      TestBed.resetTestingModule();
      const missing = render(summary());
      expect(val(missing.el).textContent!.trim()).toBe('—');
    });

    const note = (el: HTMLElement) => row(el).querySelector<HTMLElement>('[data-testid="futures-cumulative-date"]');

    it('adds 「到 MM/DD」 only when the point date differs from the equity source date', () => {
      const diff = render(summary({ cumulative: { date: '2026-11-20', pnl: '2000' } }));
      expect(note(diff.el)!.textContent!.trim()).toBe('到 11/20');
      expect(note(diff.el)!.classList.contains('futures-label-cumulative-date')).toBe(true);
      TestBed.resetTestingModule();
      const same = render(summary({ cumulative: { date: '2026-11-23', pnl: '2000' } }));
      expect(note(same.el)).toBeNull();
      TestBed.resetTestingModule();
      const none = render(summary({ cumulative: null }));
      expect(note(none.el)).toBeNull();
    });

    it('T5: bracket is a small note inside the main label span, the date sits beside it as a whole', () => {
      const { el } = render(summary({ cumulative: { date: '2026-11-20', pnl: '2000' } }));
      const label = row(el).querySelector<HTMLElement>('.futures-label--cumulative')!;
      expect(row(el).classList.contains('futures-row--cumulative')).toBe(true);
      expect(label.classList.contains('futures-label')).toBe(true);
      expect(label.textContent!.replace(/\s+/g, '')).toBe('累計損益（扣掉出入金）到11/20');
      const main = label.querySelector<HTMLElement>('.futures-label-main')!;
      expect(main.textContent).toBe('累計損益（扣掉出入金）');
      expect(main.querySelector('small.futures-label-note')!.textContent).toBe('（扣掉出入金）');
      expect(note(el)!.parentElement).toBe(label);
      expect(row(el).dataset['cell']).toBe('l4');
      TestBed.resetTestingModule();
      const same = render(summary({ cumulative: { date: '2026-11-23', pnl: '2000' } }));
      expect(same.el.querySelector('.futures-label--cumulative')!.textContent).toBe('累計損益（扣掉出入金）');
    });

    it('T5: stylesheet keeps the amount on the first line and wraps the date as a whole', () => {
      const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/dashboard/futures-card/futures-card.scss'), 'utf8');
      const rule = (sel: string) => {
        const start = css.indexOf('\n' + sel + ' {');
        expect(start).toBeGreaterThan(-1);
        return css.slice(start, css.indexOf('\n}', start + 1)).replace(/\s+/g, ' ');
      };
      expect(rule('.futures-row--cumulative')).toContain('flex-wrap: nowrap;');
      const label = rule('.futures-label--cumulative');
      expect(label).toContain('flex: 1 1 0;');
      expect(label).toContain('flex-wrap: wrap;');
      expect(label).toContain('min-width: 0;');
      expect(rule('.futures-label-main')).toContain('white-space: nowrap;');
      expect(rule('.futures-label-cumulative-date')).toContain('white-space: nowrap;');
      expect(rule('.futures-row--cumulative > .futures-value')).toMatch(/flex: 0 0 auto;.*white-space: nowrap;/);
      expect(css).not.toMatch(/futures-label-cumulative-date \{[^}]*margin-left/);
    });

    it('shows a zero as $0 with no sign and no gain / loss colour', () => {
      const { el } = render(summary({ cumulative: { date: '2026-11-23', pnl: '0.0000' } }));
      expect(val(el).textContent!.trim()).toBe('$0');
      expect(val(el).querySelector('.up, .down')).toBeNull();
      expect(val(el).classList.contains('up') || val(el).classList.contains('down')).toBe(false);
    });

    it('renders under the stale banner', () => {
      const base = summary();
      const { el } = render(
        summary({
          value: { ...base.value!, positions_open: true, source_date: '2026-11-16' },
          latest_daily: { ...base.latest_daily!, statement_date: '2026-11-16' },
          prev_trading_day: '2026-11-23',
          cumulative: { date: '2026-11-16', pnl: '2000' },
        }),
      );
      expect(el.querySelector('[data-testid="futures-stale"]')).not.toBeNull();
      expect(val(el).textContent!.trim()).toBe('+$2,000');
    });

    it('renders with a monthly source too, noting the earlier point date', () => {
      const base = summary();
      const { el } = render(
        summary({ value: { ...base.value!, positions_open: true, source_kind: 'monthly', source_date: '2026-11-30' }, cumulative: { date: '2026-11-27', pnl: '2000' } }),
      );
      expect(val(el).textContent!.trim()).toBe('+$2,000');
      expect(note(el)!.textContent!.trim()).toBe('到 11/27');
    });

    it('the no-statement compact line is unchanged', () => {
      const { el, text } = render(summary({ value: null, latest_daily: null, month: null, cumulative: null }));
      expect(el.querySelector('[data-testid="futures-cumulative-row"]')).toBeNull();
      expect(text()).toContain('尚無期貨對帳單');
    });
  });

  describe('staleSince output', () => {
    it('emits the stale source date after the load', () => {
      const base = summary();
      const { emitted } = render(summary({ value: { ...base.value!, positions_open: true, source_date: '2026-11-16' }, prev_trading_day: '2026-11-23' }));
      expect(emitted).toEqual(['2026-11-16']);
    });

    it('emits null when the data is current', () => {
      expect(render(summary({ prev_trading_day: '2026-11-23' })).emitted).toEqual([null]);
    });

    it('emits null when there is no statement yet', () => {
      expect(render(summary({ value: null, latest_daily: null, month: null })).emitted).toEqual([null]);
    });

    it('emits null on a load error', () => {
      expect(render(new Error('boom')).emitted).toEqual([null]);
    });

    it('emits again after every reload', () => {
      const base = summary();
      const { fixture, emitted } = render(summary({ value: { ...base.value!, positions_open: true, source_date: '2026-11-16' }, prev_trading_day: '2026-11-23' }));
      // As the dashboard binds it: the first value is the initial load's, a changed one reloads.
      fixture.componentRef.setInput('refresh', 0);
      fixture.detectChanges();
      fixture.componentRef.setInput('refresh', 1);
      fixture.detectChanges();
      expect(emitted).toEqual(['2026-11-16', '2026-11-16']);
    });
  });
});
