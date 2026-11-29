import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, Router, convertToParamMap, provideRouter } from '@angular/router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  FuturesDay,
  FuturesDetail,
  FuturesDetailSummary,
  FuturesFill,
  FuturesPositions,
} from '../../../models/portfolio.model';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { FuturesCumulativeCardComponent } from './cumulative/cumulative-card';
import { PortfolioFuturesDetailComponent } from './futures-detail';

/** Stands in for the 累計損益 card, which loads its own series (its spec covers it). */
@Component({ selector: 'app-futures-cumulative-card', template: '' })
class CumulativeCardStubComponent {}

function summary(over: Partial<FuturesDetailSummary> = {}): FuturesDetailSummary {
  return {
    futures_realized: '12000.0000',
    premium_net: '-300.0000',
    fees_and_tax: '450.0000',
    deposits_net: '100000.0000',
    source: 'monthly',
    complete: true,
    reason: null,
    missing_days: 0,
    findings_count: 0,
    ...over,
  };
}

function fill(over: Partial<FuturesFill> = {}): FuturesFill {
  return {
    kind: 'future',
    order_no: 'sA1B2-01',
    product: '範例期貨',
    month: '2026/03',
    strike: null,
    right: null,
    action: '平賣',
    qty: 2,
    price: '20500',
    tax: '20.0000',
    fee: '10.0000',
    pnl: '1500.0000',
    closes: [],
    ...over,
  };
}

function day(over: Partial<FuturesDay> = {}): FuturesDay {
  return {
    date: '2026-03-05',
    no_trade: false,
    fills: [fill()],
    fills_total: { tax: '20.0000', fee: '10.0000', pnl: '1500.0000' },
    deposits: [],
    ...over,
  };
}

function detail(over: Partial<FuturesDetail> = {}): FuturesDetail {
  return { month: '2026-03', summary: summary(), days: [day()], positions: null, ...over };
}

function setup(query: Record<string, string> = {}, phone = false) {
  const navigate = vi.fn(() => Promise.resolve(true));
  TestBed.configureTestingModule({
    providers: [
      provideHttpClient(),
      provideHttpClientTesting(),
      provideRouter([]),
      { provide: ActivatedRoute, useValue: { snapshot: { queryParamMap: convertToParamMap(query) } } },
    ],
  }).overrideComponent(PortfolioFuturesDetailComponent, {
    remove: { imports: [FuturesCumulativeCardComponent] },
    add: { imports: [CumulativeCardStubComponent] },
  });
  const router = TestBed.inject(Router);
  vi.spyOn(router, 'navigate').mockImplementation(navigate);
  if (phone) TestBed.inject(LayoutModeService).set('phone');
  const http = TestBed.inject(HttpTestingController);
  const fixture = TestBed.createComponent(PortfolioFuturesDetailComponent);
  fixture.detectChanges();
  const el = fixture.nativeElement as HTMLElement;
  return {
    fixture,
    el,
    http,
    navigate,
    text: () => el.textContent!.replace(/\s+/g, ' '),
    months: (months: string[]) => {
      http.expectOne('/api/portfolio/futures/months').flush({ months });
      fixture.detectChanges();
    },
    detailReq: (month: string) => http.expectOne(r => r.url === '/api/portfolio/futures/detail' && r.params.get('month') === month),
  };
}

function loaded(body: FuturesDetail, query: Record<string, string> = {}, phone = false) {
  const s = setup(query, phone);
  s.months([body.month]);
  s.detailReq(body.month).flush(body);
  s.fixture.detectChanges();
  return s;
}

describe('PortfolioFuturesDetailComponent', () => {
  afterEach(() => {
    try {
      TestBed.inject(LayoutModeService).set(null);
      TestBed.inject(HttpTestingController).verify();
    } finally {
      // a failed test must not leave the module instantiated for the next one
      TestBed.resetTestingModule();
    }
  });

  describe('本月摘要 (C8)', () => {
    const tile = (el: HTMLElement, k: string) => el.querySelector(`[data-testid="summary-${k}"]`) as HTMLElement;
    const coloured = (e: Element) => e.classList.contains('up') || e.classList.contains('down');

    it('four tiles in order: 期貨平倉損益, 權利金收支, 手續費＋期交稅, 出入金', () => {
      const { el } = loaded(detail());
      const labels = Array.from(el.querySelectorAll('[data-testid="summary-tiles"] .fd-tile-label')).map(l => l.textContent!.trim());
      expect(labels).toEqual(['期貨平倉損益', '權利金收支', '手續費＋期交稅', '出入金']);
      expect(el.querySelector('select')).toBeNull();
    });

    it('期貨平倉損益 is signed with the gain/loss colour', () => {
      const up = loaded(detail());
      expect(tile(up.el, 'realized').textContent!.trim()).toBe('+$12,000');
      expect(tile(up.el, 'realized').classList.contains('up')).toBe(true);
      TestBed.inject(HttpTestingController).verify();
      TestBed.resetTestingModule();
      const down = loaded(detail({ summary: summary({ futures_realized: '-4000.0000' }) }));
      expect(tile(down.el, 'realized').textContent!.trim()).toBe('−$4,000');
      expect(tile(down.el, 'realized').classList.contains('down')).toBe(true);
    });

    it('權利金收支 and 出入金 are signed without colour; 手續費＋期交稅 has neither', () => {
      const { el } = loaded(detail({ summary: summary({ premium_net: '3000.0000', deposits_net: '-20000.0000' }) }));
      expect(tile(el, 'premium').textContent!.trim()).toBe('+$3,000');
      expect(coloured(tile(el, 'premium'))).toBe(false);
      expect(tile(el, 'deposits').textContent!.trim()).toBe('−$20,000');
      expect(coloured(tile(el, 'deposits'))).toBe(false);
      expect(tile(el, 'fees').textContent!.trim()).toBe('$450');
      expect(coloured(tile(el, 'fees'))).toBe(false);
    });

    it('a negative 權利金收支 keeps its minus and still no colour', () => {
      const { el } = loaded(detail());
      expect(tile(el, 'premium').textContent!.trim()).toBe('−$300');
      expect(coloured(tile(el, 'premium'))).toBe(false);
    });

    it('chip: 依月對帳單 for a monthly summary, 依日對帳單加總 for a daily sum', () => {
      const m = loaded(detail());
      expect(m.el.querySelector('[data-testid="summary-source"]')!.textContent!.trim()).toBe('依月對帳單');
      TestBed.inject(HttpTestingController).verify();
      TestBed.resetTestingModule();
      const d = loaded(detail({ summary: summary({ source: 'daily_sum' }) }));
      expect(d.el.querySelector('[data-testid="summary-source"]')!.textContent!.trim()).toBe('依日對帳單加總');
    });

    it('findings: a warning block with N and 到匯入頁 › to the 永豐期貨 card', () => {
      const { el } = loaded(detail({ summary: summary({ source: 'daily_sum', complete: false, reason: 'findings', findings_count: 2 }) }));
      const warn = el.querySelector('[data-testid="summary-findings"]')!;
      expect(warn.getAttribute('role')).toBe('status');
      expect(warn.textContent).toContain('有 2 份對帳單有差異，數字可能不完整。');
      const link = warn.querySelector<HTMLAnchorElement>('a')!;
      expect(link.textContent!.replace(/\s+/g, ' ').trim()).toBe('到匯入頁 ›');
      expect(link.getAttribute('href')).toBe('/portfolio/import#sinopac-futures');
    });

    it('an older API without findings_count: the warning drops the count, never 「undefined 份」', () => {
      const s = summary({ source: 'daily_sum', complete: false, reason: 'findings' });
      delete (s as Partial<FuturesDetailSummary>).findings_count;
      const { el } = loaded(detail({ summary: s }));
      const warn = el.querySelector('[data-testid="summary-findings"]')!;
      expect(warn.querySelector('.fd-findings-text')!.textContent!.trim()).toBe('有對帳單有差異，數字可能不完整。');
      expect(warn.textContent).not.toContain('undefined');
      expect(warn.querySelector('a')!.getAttribute('href')).toBe('/portfolio/import#sinopac-futures');
    });

    it('no warning block without findings', () => {
      const daily = loaded(detail({ summary: summary({ source: 'daily_sum', complete: true, reason: null }) }));
      expect(daily.el.querySelector('[data-testid="summary-findings"]')).toBeNull();
      expect(daily.text()).not.toContain('數字可能不完整');
    });

    it('the 缺 N 天 note still shows under the tiles', () => {
      const { el, text } = loaded(detail({ summary: summary({ missing_days: 2 }) }));
      expect(text()).toContain('缺 2 天日對帳單，明細不完整');
      expect(text()).toContain('摘要以月對帳單為準');
      const tiles = el.querySelector('[data-testid="summary-tiles"]')!;
      const note = el.querySelector('[data-testid="summary-missing"]')!;
      expect(tiles.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });
  });

  describe('fill days (C9, C10)', () => {
    const q = (root: Element, k: string) => root.querySelector(`[data-testid="${k}"]`) as HTMLElement;
    const t = (e: Element | null) => (e?.textContent ?? '').replace(/\s+/g, ' ').trim();
    const coloured = (e: Element) => e.classList.contains('up') || e.classList.contains('down');
    const cards = (el: HTMLElement) => Array.from(el.querySelectorAll('[data-testid="fill-card"]'));
    const rows = (el: HTMLElement) => Array.from(el.querySelectorAll('tr[data-testid="fill-row"]'));

    const closeFut = fill({ action: '平賣', pnl: '1500.0000' });
    const lossFut = fill({ action: '平買', pnl: '-800.0000' });
    const openFut = fill({ action: '新買', pnl: '0.0000' });
    const optIn = fill({ kind: 'option', product: '範例選', strike: '21000', right: 'Call', action: '新賣', price: '150', pnl: '3000.0000' });
    const optOut = fill({ kind: 'option', product: '範例選', strike: '21500', right: 'Put', action: '新買', price: '6', pnl: '-300.0000' });

    it('the day card: title 「MM/DD 週X」 and 「N 筆成交」 at the right', () => {
      const { el } = loaded(detail({ days: [day({ date: '2026-10-22', fills: [closeFut, openFut, optIn] })] }), {}, true);
      const card = q(el, 'fill-day');
      expect(t(card.querySelector('.card-title'))).toBe('10/22 週四');
      expect(t(q(card, 'day-count'))).toBe('3 筆成交');
    });

    it('weekday text comes from the date, 週一 … 週日', () => {
      const dates = ['2026-10-18', '2026-10-19', '2026-10-20', '2026-10-21', '2026-10-22', '2026-10-16', '2026-10-17'];
      const { el } = loaded(detail({ days: dates.map(date => day({ date })) }), {}, true);
      const titles = Array.from(el.querySelectorAll('[data-testid="fill-day"] .card-title')).map(t);
      expect(titles).toEqual(['10/18 週日', '10/19 週一', '10/20 週二', '10/21 週三', '10/22 週四', '10/16 週五', '10/17 週六']);
    });

    it('phone: three lines per fill; options add strike and Call/Put; prices get separators, decimals as stored', () => {
      const dec = fill({ price: '1234.50' });
      const { el } = loaded(detail({ days: [day({ fills: [closeFut, optIn, dec] })] }), {}, true);
      const [fut, opt, d] = cards(el);
      expect(t(q(fut, 'fill-name'))).toBe('範例期貨 2026/03');
      expect(t(q(fut, 'fill-trade'))).toBe('平賣 2 口 · 成交價 20,500');
      expect(t(q(fut, 'fill-costs'))).toBe('期交稅 $20 · 手續費 $10');
      expect(t(q(opt, 'fill-name'))).toBe('範例選 2026/03 21000 Call');
      expect(t(q(opt, 'fill-trade'))).toBe('新賣 2 口 · 成交價 150');
      expect(t(q(d, 'fill-trade'))).toBe('平賣 2 口 · 成交價 1,234.50');
      expect(el.querySelectorAll('table').length).toBe(0);
    });

    it('fill kinds: 平倉損益 coloured, 新倉 a dash, 收／付權利金 signed without colour', () => {
      const { el } = loaded(detail({ days: [day({ fills: [closeFut, lossFut, openFut, optIn, optOut] })] }), {}, true);
      const got = cards(el).map(c => ({
        amount: t(q(c, 'fill-pnl')),
        kind: t(q(c, 'fill-kind')),
        up: q(c, 'fill-pnl').classList.contains('up'),
        down: q(c, 'fill-pnl').classList.contains('down'),
      }));
      expect(got).toEqual([
        { amount: '+$1,500', kind: '平倉損益', up: true, down: false },
        { amount: '−$800', kind: '平倉損益', up: false, down: true },
        { amount: '—', kind: '新倉', up: false, down: false },
        { amount: '+$3,000', kind: '收權利金', up: false, down: false },
        { amount: '−$300', kind: '付權利金', up: false, down: false },
      ]);
    });

    it('a futures 平賣 with pnl 0.0000 shows $0, kind 平倉損益, no colour class', () => {
      const flat = fill({ action: '平賣', pnl: '0.0000' });
      const phone = loaded(detail({ days: [day({ fills: [flat] })] }), {}, true);
      const card = cards(phone.el)[0];
      expect(t(q(card, 'fill-pnl'))).toBe('$0');
      expect(t(q(card, 'fill-kind'))).toBe('平倉損益');
      expect(coloured(q(card, 'fill-pnl'))).toBe(false);
      TestBed.inject(HttpTestingController).verify();
      TestBed.resetTestingModule();
      const desk = loaded(detail({ days: [day({ fills: [flat] })] }));
      const row = rows(desk.el)[0];
      expect(t(q(row, 'fill-pnl'))).toBe('$0');
      expect(t(q(row, 'fill-kind'))).toBe('平倉損益');
      expect(coloured(q(row, 'fill-pnl'))).toBe(false);
    });

    it('an option fill with pnl 0 is 收權利金', () => {
      const { el } = loaded(detail({ days: [day({ fills: [fill({ ...optIn, pnl: '0.0000' })] })] }), {}, true);
      expect(t(q(cards(el)[0], 'fill-kind'))).toBe('收權利金');
    });

    it('phone toggle: fixed 「平倉明細」, chevron down / up, aria-expanded, one 平掉 line per closed lot', () => {
      const closing = fill({ closes: [{ date: '2026-03-02', qty: 1, price: '20400' }, { date: '2026-03-03', qty: 1, price: '20450' }] });
      const { el, fixture } = loaded(detail({ days: [day({ fills: [closing, openFut] })] }), {}, true);
      const [withCloses, opening] = cards(el);
      expect(q(opening, 'close-toggle')).toBeNull();
      const btn = () => q(cards(el)[0], 'close-toggle') as HTMLButtonElement;
      expect(btn().tagName).toBe('BUTTON');
      expect(t(btn())).toBe('平倉明細');
      expect(btn().getAttribute('aria-expanded')).toBe('false');
      const chevron = () => btn().querySelector('i')!;
      expect(chevron().classList.contains('pi-chevron-down')).toBe(true);
      expect(chevron().getAttribute('aria-hidden')).toBe('true');
      expect(withCloses.querySelectorAll('[data-testid="close-line"]').length).toBe(0);
      btn().click();
      fixture.detectChanges();
      expect(t(btn())).toBe('平倉明細');
      expect(btn().getAttribute('aria-expanded')).toBe('true');
      expect(chevron().classList.contains('pi-chevron-up')).toBe(true);
      expect(chevron().classList.contains('pi-chevron-down')).toBe(false);
      const lines = Array.from(cards(el)[0].querySelectorAll('[data-testid="close-line"]')).map(t);
      expect(lines).toEqual(['平掉 03/02 新買 1 口 · 成交價 20,400', '平掉 03/03 新買 1 口 · 成交價 20,450']);
      // the expansion sits under line 3 (the costs line), inside the fill's main column (not the amount side)
      const costs = q(cards(el)[0], 'fill-costs');
      const first = cards(el)[0].querySelector('[data-testid="close-line"]')!;
      expect(costs.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      const main = cards(el)[0].querySelector('.fd-fill-main')!;
      expect(main.contains(costs)).toBe(true);
      Array.from(cards(el)[0].querySelectorAll('[data-testid="close-line"]')).forEach(line => expect(main.contains(line)).toBe(true));
      expect(cards(el)[0].querySelector('.fd-fill-side [data-testid="close-line"]')).toBeNull();
      btn().click();
      fixture.detectChanges();
      expect(btn().getAttribute('aria-expanded')).toBe('false');
      expect(cards(el)[0].querySelectorAll('[data-testid="close-line"]').length).toBe(0);
    });

    it('a 平買 fill closes 新賣 lots', () => {
      const closing = fill({ action: '平買', pnl: '-800.0000', closes: [{ date: '2026-03-02', qty: 2, price: '20980' }] });
      const { el, fixture } = loaded(detail({ days: [day({ fills: [closing] })] }), {}, true);
      (q(el, 'close-toggle') as HTMLButtonElement).click();
      fixture.detectChanges();
      expect(t(q(el, 'close-line'))).toBe('平掉 03/02 新賣 2 口 · 成交價 20,980');
    });

    it('an option closing fill (平買 with right) is 收／付權利金 by sign and still gets the toggle', () => {
      const optClose = fill({ ...optOut, action: '平買', pnl: '-200.0000', closes: [{ date: '2026-03-02', qty: 2, price: '150' }] });
      const optCloseGain = fill({ ...optIn, action: '平賣', pnl: '400.0000', closes: [{ date: '2026-03-01', qty: 1, price: '90' }] });
      const phone = loaded(detail({ days: [day({ fills: [optClose, optCloseGain] })] }), {}, true);
      const [loss, gain] = cards(phone.el);
      expect(t(q(loss, 'fill-kind'))).toBe('付權利金');
      expect(t(q(loss, 'fill-pnl'))).toBe('−$200');
      expect(coloured(q(loss, 'fill-pnl'))).toBe(false);
      expect(t(q(gain, 'fill-kind'))).toBe('收權利金');
      expect(coloured(q(gain, 'fill-pnl'))).toBe(false);
      expect(q(loss, 'close-toggle')).not.toBeNull();
      expect(q(gain, 'close-toggle')).not.toBeNull();
      (q(loss, 'close-toggle') as HTMLButtonElement).click();
      phone.fixture.detectChanges();
      expect(t(q(cards(phone.el)[0], 'close-line'))).toBe('平掉 03/02 新賣 2 口 · 成交價 150');
      TestBed.inject(HttpTestingController).verify();
      TestBed.resetTestingModule();

      const desk = loaded(detail({ days: [day({ fills: [optClose] })] }));
      const row = rows(desk.el)[0];
      expect(t(q(row, 'fill-kind'))).toBe('付權利金');
      expect(q(row, 'close-toggle')).not.toBeNull();
    });

    it('desktop: fills stay a table; 損益 = amount + kind; last column the button; expansion is the row below', () => {
      const closing = fill({ closes: [{ date: '2026-03-02', qty: 1, price: '20400' }] });
      const { el, fixture } = loaded(detail({ days: [day({ fills: [closing, openFut, optIn, optOut] })] }));
      const heads = Array.from(el.querySelectorAll('[data-testid="fill-day"] thead th')).map(t);
      expect(heads).toEqual(['商品', '月份', '履約價', '權別', '動作', '口數', '成交價', '期交稅', '手續費', '損益', '']);
      const r = rows(el);
      expect(r).toHaveLength(4);
      expect(r.map(x => [t(q(x, 'fill-pnl')), t(q(x, 'fill-kind'))])).toEqual([
        ['+$1,500', '平倉損益'],
        ['—', '新倉'],
        ['+$3,000', '收權利金'],
        ['−$300', '付權利金'],
      ]);
      expect(q(r[0], 'fill-pnl').classList.contains('up')).toBe(true);
      expect(coloured(q(r[2], 'fill-pnl'))).toBe(false);
      expect(coloured(q(r[3], 'fill-pnl'))).toBe(false);
      expect(t(r[0].querySelectorAll('td')[6])).toBe('20,500');
      const btn = () => rows(el)[0].querySelector('td:last-child [data-testid="close-toggle"]') as HTMLButtonElement;
      expect(t(btn())).toBe('平倉明細');
      expect(btn().querySelector('i.pi-chevron-down')).not.toBeNull();
      expect(btn().getAttribute('aria-expanded')).toBe('false');
      expect(q(r[1], 'close-toggle')).toBeNull();
      btn().click();
      fixture.detectChanges();
      expect(btn().getAttribute('aria-expanded')).toBe('true');
      expect(btn().querySelector('i.pi-chevron-up')).not.toBeNull();
      const below = rows(el)[0].nextElementSibling!;
      expect(below.getAttribute('data-testid')).toBe('close-row');
      expect(t(q(below, 'close-line'))).toBe('平掉 03/02 新買 1 口 · 成交價 20,400');
    });

    it('phone 當日合計: costs at the left, total signed without colour, 權利金／平倉損益 under it', () => {
      const { el } = loaded(detail({ days: [day({ fills_total: { tax: '45.0000', fee: '105.0000', pnl: '-7000.0000' } })] }), {}, true);
      const total = q(el, 'day-total');
      expect(t(total.querySelector('b'))).toBe('當日合計');
      expect(t(q(total, 'day-total-costs'))).toBe('期交稅 $45 · 手續費 $105');
      expect(t(q(total, 'day-total-pnl'))).toBe('−$7,000');
      expect(coloured(q(total, 'day-total-pnl'))).toBe(false);
      expect(total.textContent).toContain('權利金／平倉損益');
      // last row of the card
      const card = q(el, 'fill-day');
      const lastFill = cards(el).at(-1)!;
      expect(card.contains(total)).toBe(true);
      expect(lastFill.compareDocumentPosition(total) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it('desktop 當日合計 row in the table foot, total without colour', () => {
      const { el } = loaded(detail({ days: [day({ fills_total: { tax: '45.0000', fee: '105.0000', pnl: '7000.0000' } })] }));
      const total = el.querySelector('tfoot [data-testid="day-total"]') as HTMLElement;
      expect(total.textContent).toContain('當日合計');
      expect(total.textContent).toContain('$45');
      expect(total.textContent).toContain('$105');
      expect(t(q(total, 'day-total-pnl'))).toBe('+$7,000');
      expect(coloured(q(total, 'day-total-pnl'))).toBe(false);
      expect(total.textContent).toContain('權利金／平倉損益');
    });

    it('fills_total null on a day with fills: no 當日合計 row, the fills still render', () => {
      const phone = loaded(detail({ days: [day({ fills_total: null })] }), {}, true);
      expect(phone.el.querySelector('[data-testid="day-total"]')).toBeNull();
      expect(phone.text()).not.toContain('當日合計');
      expect(cards(phone.el)).toHaveLength(1);
      TestBed.inject(HttpTestingController).verify();
      TestBed.resetTestingModule();
      const desk = loaded(detail({ days: [day({ fills_total: null })] }));
      expect(desk.el.querySelector('[data-testid="day-total"]')).toBeNull();
      expect(desk.el.querySelector('tfoot')).toBeNull();
      expect(rows(desk.el)).toHaveLength(1);
    });

    it.each([['phone', true], ['desktop', false]] as const)('%s: a deposit on a fill day is a row inside that card, above 當日合計, signed and uncoloured', (_, phoneMode) => {
      const deposits = [{ direction: 'in' as const, amount: '50000.0000' }, { direction: 'out' as const, amount: '20000.0000' }];
      const { el } = loaded(detail({ days: [day({ deposits })] }), {}, phoneMode);
      const card = q(el, 'fill-day');
      const deps = Array.from(card.querySelectorAll('[data-testid="day-deposit"]')) as HTMLElement[];
      // The card title already gives the day: only 入金 / 出金 at the left, the signed amount at the right.
      const parts = (d: Element) => ['row-text', 'row-amount'].map(k => t(q(d, k))).join(' ');
      expect(deps.map(parts)).toEqual(['入金 +$50,000', '出金 −$20,000']);
      deps.forEach(d => expect(q(d, 'row-date')).toBeNull());
      deps.forEach(d => expect(t(d)).not.toContain('03/05'));
      deps.forEach(d => expect(coloured(q(d, 'row-amount'))).toBe(false));
      const total = q(card, 'day-total');
      expect(deps[1].compareDocumentPosition(total) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(el.querySelector('[data-testid="quiet-days"]')).toBeNull();
    });
  });

  describe('quiet days (C11)', () => {
    const t = (e: Element | null) => (e?.textContent ?? '').replace(/\s+/g, ' ').trim();
    const fillDay = (date: string) => day({ date });
    const quiet = (date: string, deposits: FuturesDay['deposits'] = []) =>
      day({ date, no_trade: true, fills: [], fills_total: null, deposits });
    /** The page's day blocks in order: 'F:MM/DD' for a fill card, 'Q:[rows]' for a quiet list. */
    const blocks = (el: HTMLElement) =>
      Array.from(el.querySelectorAll('[data-testid="fill-day"], [data-testid="quiet-days"]')).map(b =>
        b.getAttribute('data-testid') === 'fill-day'
          ? `F:${t(b.querySelector('.card-title'))}`
          : `Q:${Array.from(b.querySelectorAll('[data-testid="quiet-row"]')).map(t).join(' | ')}`,
      );

    it('a run of quiet days between two fill days is one list, API order; deposits signed, no 沒有成交 on a deposit day', () => {
      const { el } = loaded(
        detail({
          days: [
            fillDay('2026-10-22'),
            quiet('2026-10-21'),
            quiet('2026-10-20', [{ direction: 'in', amount: '50000.0000' }]),
            quiet('2026-10-19', [{ direction: 'out', amount: '20000.0000' }, { direction: 'in', amount: '10000.0000' }]),
            fillDay('2026-10-16'),
          ],
        }),
        {},
        true,
      );
      expect(blocks(el)).toEqual([
        'F:10/22 週四',
        'Q:10/21 週三 沒有成交 | 10/20 週二 入金 +$50,000 | 10/19 週一 出金 −$20,000 | 10/19 週一 入金 +$10,000',
        'F:10/16 週五',
      ]);
    });

    it('quiet rows: date bold, text, amount; amounts carry no gain/loss colour', () => {
      const { el } = loaded(detail({ days: [quiet('2026-10-19', [{ direction: 'out', amount: '20000.0000' }]), quiet('2026-10-18')] }));
      const [dep, none] = Array.from(el.querySelectorAll('[data-testid="quiet-row"]')) as HTMLElement[];
      const part = (r: Element, k: string) => t(r.querySelector(`[data-testid="${k}"]`));
      expect([part(dep, 'row-date'), part(dep, 'row-text'), part(dep, 'row-amount')]).toEqual(['10/19 週一', '出金', '−$20,000']);
      const amount = dep.querySelector('[data-testid="row-amount"]')!;
      expect(amount.classList.contains('up') || amount.classList.contains('down')).toBe(false);
      expect([part(none, 'row-date'), part(none, 'row-text'), part(none, 'row-amount')]).toEqual(['10/18 週日', '沒有成交', '']);
      expect(el.querySelector('[data-testid="fill-day"]')).toBeNull();
      expect(t(el)).not.toContain('當日無交易');
    });

    it('a day with no_trade false but no fills is a quiet day', () => {
      const odd = day({ date: '2026-10-21', no_trade: false, fills: [], fills_total: null, deposits: [] });
      const { el } = loaded(detail({ days: [fillDay('2026-10-22'), odd, quiet('2026-10-20')] }), {}, true);
      expect(blocks(el)).toEqual(['F:10/22 週四', 'Q:10/21 週三 沒有成交 | 10/20 週二 沒有成交']);
      expect(el.querySelectorAll('[data-testid="fill-day"]')).toHaveLength(1);
    });

    it('newest days all quiet: the runs keep every day once', () => {
      const { el } = loaded(detail({ days: [quiet('2026-10-23'), quiet('2026-10-22'), fillDay('2026-10-21'), quiet('2026-10-20')] }), {}, true);
      expect(blocks(el)).toEqual(['Q:10/23 週五 沒有成交 | 10/22 週四 沒有成交', 'F:10/21 週三', 'Q:10/20 週二 沒有成交']);
    });

    it('all fill days: one card each, no quiet list', () => {
      const { el } = loaded(detail({ days: [fillDay('2026-10-22'), fillDay('2026-10-21')] }));
      expect(blocks(el)).toEqual(['F:10/22 週四', 'F:10/21 週三']);
    });

    it('a single quiet day, and a single fill day', () => {
      const a = loaded(detail({ days: [quiet('2026-10-22')] }), {}, true);
      expect(blocks(a.el)).toEqual(['Q:10/22 週四 沒有成交']);
      TestBed.inject(HttpTestingController).verify();
      TestBed.resetTestingModule();
      const b = loaded(detail({ days: [fillDay('2026-10-22')] }), {}, true);
      expect(blocks(b.el)).toEqual(['F:10/22 週四']);
    });
  });

  describe('留倉', () => {
    const t = (e: Element | null) => (e?.textContent ?? '').replace(/\s+/g, ' ').trim();
    const q = (root: Element, k: string) => root.querySelector(`[data-testid="${k}"]`) as HTMLElement;
    const coloured = (e: Element) => e.classList.contains('up') || e.classList.contains('down');
    const lot = (over: Partial<FuturesPositions['items'][number]>): FuturesPositions['items'][number] => ({
      opened: '2026-01-20',
      product: '範例期貨',
      month: '2026/03',
      strike: null,
      right: null,
      side: '買',
      qty: 1,
      entry_price: '20000',
      mark_price: '20100',
      unrealized: '100.0000',
      premium_value: '0.0000',
      ...over,
    });
    const positions = (over: Partial<FuturesPositions> = {}): FuturesPositions => ({
      date: '2026-01-28',
      month_end_may_differ: true,
      items: [
        lot({}),
        lot({ opened: '2026-01-22', product: '範例選', strike: '21000', right: 'Call', side: '賣', qty: 2, entry_price: '150', mark_price: '154', unrealized: '-400.0000', premium_value: '-200.0000' }),
        lot({ opened: '2026-01-26', entry_price: '21050', unrealized: '-50.0000' }),
        lot({ opened: '2026-01-27', side: '賣', entry_price: '20120', unrealized: '20.0000' }),
      ],
      ...over,
    });
    const groups = (el: HTMLElement) => Array.from(el.querySelectorAll('[data-testid="pos-group"]')) as HTMLElement[];

    it('header 「留倉」 with 「MM/DD 日對帳單」 at the right; 月底留倉可能不同 kept; 權利金市值 gone', () => {
      const { el, text } = loaded(detail({ positions: positions() }), {}, true);
      const card = q(el, 'positions-card');
      expect(t(card.querySelector('.card-title'))).toBe('留倉');
      expect(t(q(card, 'positions-source'))).toBe('01/28 日對帳單');
      expect(text()).toContain('月底留倉可能不同');
      expect(text()).not.toContain('權利金市值');
      expect(text()).not.toContain('留倉：');
    });

    it('lots group by contract and side in first-seen order, non-adjacent lots included; qty and 未平倉損益 summed', () => {
      const { el } = loaded(detail({ positions: positions() }), {}, true);
      const g = groups(el);
      expect(g.map(x => t(q(x, 'pos-name')))).toEqual(['範例期貨 2026/03', '範例選 2026/03 21000 Call', '範例期貨 2026/03']);
      const [fut, opt, short] = g;
      expect(t(q(fut, 'pos-line'))).toBe('買 2 口 · 行情價 20,100');
      expect(t(q(fut, 'pos-unrealized'))).toBe('+$50');
      expect(q(fut, 'pos-unrealized').classList.contains('up')).toBe(true);
      expect(fut.textContent).toContain('未平倉損益');
      expect(t(q(opt, 'pos-line'))).toBe('賣 2 口 · 行情價 154');
      expect(t(q(opt, 'pos-unrealized'))).toBe('−$400');
      expect(q(opt, 'pos-unrealized').classList.contains('down')).toBe(true);
      expect(t(q(short, 'pos-line'))).toBe('賣 1 口 · 行情價 20,100');
    });

    it('lot rows: 「MM/DD 新倉 · N 口 · 成交價 P」 with the lot 未平倉損益 signed in normal colour', () => {
      const { el } = loaded(detail({ positions: positions() }), {}, true);
      const lots = Array.from(groups(el)[0].querySelectorAll('[data-testid="pos-lot"]'));
      expect(lots.map(l => t(q(l, 'lot-text')))).toEqual(['01/20 新倉 · 1 口 · 成交價 20,000', '01/26 新倉 · 1 口 · 成交價 21,050']);
      expect(lots.map(l => t(q(l, 'lot-unrealized')))).toEqual(['+$100', '−$50']);
      lots.forEach(l => expect(coloured(q(l, 'lot-unrealized'))).toBe(false));
    });

    it('a group with one lot still shows the lot row, with no amount', () => {
      const { el } = loaded(detail({ positions: positions() }), {}, true);
      const lots = Array.from(groups(el)[1].querySelectorAll('[data-testid="pos-lot"]'));
      expect(lots).toHaveLength(1);
      expect(t(q(lots[0], 'lot-text'))).toBe('01/22 新倉 · 2 口 · 成交價 150');
      expect(q(lots[0], 'lot-unrealized')).toBeNull();
    });

    it.each([['phone', true], ['desktop', false]] as const)('%s: an older API without opened: the lot line has no date part', (_, phoneMode) => {
      const old = lot({ entry_price: '20980' });
      delete (old as Partial<FuturesPositions['items'][number]>).opened;
      const { el, text } = loaded(detail({ positions: positions({ items: [old] }) }), {}, phoneMode);
      const row = q(el, 'pos-lot');
      if (phoneMode) {
        expect(t(q(row, 'lot-text'))).toBe('新倉 · 1 口 · 成交價 20,980');
      } else {
        expect(Array.from(row.querySelectorAll('td')).map(t)).toEqual(['新倉', '', '1', '20,980', '', '']);
      }
      expect(text()).not.toContain('undefined');
    });

    it('desktop: a table with the group row and its lot rows under it', () => {
      const { el, text } = loaded(detail({ positions: positions() }));
      const card = q(el, 'positions-card');
      const heads = Array.from(card.querySelectorAll('thead th')).map(t);
      expect(heads).toEqual(['商品', '買賣', '口數', '成交價', '行情價', '未平倉損益']);
      const kinds = Array.from(card.querySelectorAll('tbody tr')).map(r => r.getAttribute('data-testid'));
      expect(kinds).toEqual(['pos-group', 'pos-lot', 'pos-lot', 'pos-group', 'pos-lot', 'pos-group', 'pos-lot']);
      const [fut, futLot1] = Array.from(card.querySelectorAll('tbody tr')) as HTMLElement[];
      expect(Array.from(fut.querySelectorAll('td')).map(t)).toEqual(['範例期貨 2026/03', '買', '2', '', '20,100', '+$50']);
      expect(q(fut, 'pos-unrealized').classList.contains('up')).toBe(true);
      expect(Array.from(futLot1.querySelectorAll('td')).map(t)).toEqual(['01/20 新倉', '', '1', '20,000', '', '+$100']);
      expect(coloured(q(futLot1, 'lot-unrealized'))).toBe(false);
      const optLot = card.querySelectorAll('tbody tr')[4];
      expect(q(optLot, 'lot-unrealized')).toBeNull();
      expect(text()).not.toContain('權利金市值');
      expect(text()).toContain('月底留倉可能不同');
    });

    it.each([['phone', true], ['desktop', false]] as const)('%s: no lots, the empty text stays', (_, phoneMode) => {
      const { el, text } = loaded(detail({ positions: positions({ items: [], month_end_may_differ: false }) }), {}, phoneMode);
      expect(text()).toContain('無留倉');
      expect(groups(el)).toHaveLength(0);
      expect(text()).not.toContain('月底留倉可能不同');
    });

    it('hides the card when positions is null', () => {
      const { text, el } = loaded(detail({ positions: null }));
      expect(text()).not.toContain('留倉');
      expect(el.querySelector('[data-testid="positions-card"]')).toBeNull();
    });
  });

  it('defaults to newest month and honours query param', () => {
    const a = setup();
    a.months(['2026-03', '2026-02']);
    a.detailReq('2026-03').flush(detail());
    TestBed.inject(HttpTestingController).verify();
    TestBed.resetTestingModule();

    const b = setup({ month: '2026-02' });
    b.months(['2026-03', '2026-02']);
    b.detailReq('2026-02').flush(detail({ month: '2026-02' }));
  });

  describe('month stepper (C7)', () => {
    const older = (el: HTMLElement) => el.querySelector('[data-testid="month-older"]') as HTMLButtonElement;
    const newer = (el: HTMLElement) => el.querySelector('[data-testid="month-newer"]') as HTMLButtonElement;
    const label = (el: HTMLElement) => el.querySelector('[data-testid="month-label"]')!.textContent!.trim();

    it('shows 「2026 年 10 月」 between the arrows; the newest month has no newer one', () => {
      const s = setup();
      s.months(['2026-10', '2026-09', '2026-08']);
      s.detailReq('2026-10').flush(detail({ month: '2026-10' }));
      s.fixture.detectChanges();
      expect(s.el.querySelector('select')).toBeNull();
      expect(label(s.el)).toBe('2026 年 10 月');
      expect(newer(s.el).disabled).toBe(true);
      expect(newer(s.el).getAttribute('aria-label')).toBe('下個月（沒有資料）');
      expect(older(s.el).disabled).toBe(false);
      expect(older(s.el).getAttribute('aria-label')).toBe('上個月');
    });

    it('‹ goes to the next older month and › back, updating ?month= with replaceUrl', () => {
      const s = setup();
      s.months(['2026-10', '2026-09', '2026-08']);
      s.detailReq('2026-10').flush(detail({ month: '2026-10' }));
      s.fixture.detectChanges();
      older(s.el).click();
      s.fixture.detectChanges();
      expect(s.navigate).toHaveBeenLastCalledWith([], expect.objectContaining({ queryParams: { month: '2026-09' }, replaceUrl: true }));
      s.detailReq('2026-09').flush(detail({ month: '2026-09' }));
      s.fixture.detectChanges();
      expect(label(s.el)).toBe('2026 年 9 月');
      expect(older(s.el).disabled).toBe(false);
      expect(newer(s.el).disabled).toBe(false);
      expect(newer(s.el).getAttribute('aria-label')).toBe('下個月');
      newer(s.el).click();
      s.fixture.detectChanges();
      expect(s.navigate).toHaveBeenLastCalledWith([], expect.objectContaining({ queryParams: { month: '2026-10' }, replaceUrl: true }));
      s.detailReq('2026-10').flush(detail({ month: '2026-10' }));
    });

    it('the oldest month has no older one', () => {
      const s = setup({ month: '2026-08' });
      s.months(['2026-10', '2026-09', '2026-08']);
      s.detailReq('2026-08').flush(detail({ month: '2026-08' }));
      s.fixture.detectChanges();
      expect(older(s.el).disabled).toBe(true);
      expect(older(s.el).getAttribute('aria-label')).toBe('上個月（沒有資料）');
      expect(newer(s.el).disabled).toBe(false);
      older(s.el).click();
      expect(s.navigate).not.toHaveBeenCalled();
    });

    const focused = (s: { fixture: { nativeElement: HTMLElement } }) => (s.fixture.nativeElement.ownerDocument.activeElement as HTMLElement | null)?.getAttribute('data-testid');

    it('no stepper while the months list is still loading', () => {
      const s = setup();
      expect(s.el.querySelector('[data-testid="month-picker"]')).toBeNull();
      expect(s.text()).toContain('載入中…');
      s.months(['2026-03']);
      expect(s.el.querySelector('[data-testid="month-picker"]')).not.toBeNull();
      s.detailReq('2026-03').flush(detail());
    });

    it('‹ landing on the oldest month moves focus to the month label; › stays focused when it remains enabled', () => {
      const s = setup({ month: '2026-09' });
      document.body.appendChild(s.el);
      s.months(['2026-10', '2026-09', '2026-08']);
      s.detailReq('2026-09').flush(detail({ month: '2026-09' }));
      s.fixture.detectChanges();
      older(s.el).focus();
      older(s.el).click();
      s.fixture.detectChanges();
      s.detailReq('2026-08').flush(detail({ month: '2026-08' }));
      s.fixture.detectChanges();
      expect(older(s.el).disabled).toBe(true);
      expect(focused(s)).toBe('month-label');
      newer(s.el).focus();
      newer(s.el).click();
      s.fixture.detectChanges();
      s.detailReq('2026-09').flush(detail({ month: '2026-09' }));
      s.fixture.detectChanges();
      expect(focused(s)).toBe('month-newer');
      s.el.remove();
    });

    it('› landing on the newest month moves focus to the month label', () => {
      const s = setup({ month: '2026-09' });
      document.body.appendChild(s.el);
      s.months(['2026-10', '2026-09', '2026-08']);
      s.detailReq('2026-09').flush(detail({ month: '2026-09' }));
      s.fixture.detectChanges();
      newer(s.el).focus();
      newer(s.el).click();
      s.fixture.detectChanges();
      s.detailReq('2026-10').flush(detail({ month: '2026-10' }));
      s.fixture.detectChanges();
      expect(newer(s.el).disabled).toBe(true);
      expect(focused(s)).toBe('month-label');
      s.el.remove();
    });

    it('‹ not reaching the oldest keeps focus on the button', () => {
      const s = setup();
      document.body.appendChild(s.el);
      s.months(['2026-10', '2026-09', '2026-08']);
      s.detailReq('2026-10').flush(detail({ month: '2026-10' }));
      s.fixture.detectChanges();
      older(s.el).focus();
      older(s.el).click();
      s.fixture.detectChanges();
      s.detailReq('2026-09').flush(detail({ month: '2026-09' }));
      s.fixture.detectChanges();
      expect(focused(s)).toBe('month-older');
      s.el.remove();
    });

    it('a ?month= not in the list steps to its nearest listed neighbours', () => {
      const s = setup({ month: '2026-09' });
      s.months(['2026-11', '2026-10', '2026-07', '2026-06']);
      s.detailReq('2026-09').flush({ detail: 'x' }, { status: 404, statusText: 'Not Found' });
      s.fixture.detectChanges();
      expect(label(s.el)).toBe('2026 年 9 月');
      older(s.el).click();
      s.fixture.detectChanges();
      expect(s.navigate).toHaveBeenLastCalledWith([], expect.objectContaining({ queryParams: { month: '2026-07' } }));
      s.detailReq('2026-07').flush(detail({ month: '2026-07' }));
      s.fixture.detectChanges();
      TestBed.inject(HttpTestingController).verify();
      TestBed.resetTestingModule();

      const t = setup({ month: '2026-09' });
      t.months(['2026-11', '2026-10', '2026-07', '2026-06']);
      t.detailReq('2026-09').flush({ detail: 'x' }, { status: 404, statusText: 'Not Found' });
      t.fixture.detectChanges();
      newer(t.el).click();
      expect(t.navigate).toHaveBeenLastCalledWith([], expect.objectContaining({ queryParams: { month: '2026-10' } }));
      t.detailReq('2026-10').flush(detail({ month: '2026-10' }));
    });

    it('a ?month= older than every listed month: ‹ is disabled, › goes to the oldest listed', () => {
      const s = setup({ month: '2025-01' });
      s.months(['2026-03', '2026-02']);
      s.detailReq('2025-01').flush({ detail: 'x' }, { status: 404, statusText: 'Not Found' });
      s.fixture.detectChanges();
      expect(older(s.el).disabled).toBe(true);
      expect(older(s.el).getAttribute('aria-label')).toBe('上個月（沒有資料）');
      newer(s.el).click();
      expect(s.navigate).toHaveBeenLastCalledWith([], expect.objectContaining({ queryParams: { month: '2026-02' } }));
      s.detailReq('2026-02').flush(detail({ month: '2026-02' }));
    });

    it('one listed month: both arrows are disabled', () => {
      const { el } = loaded(detail());
      expect(older(el).disabled).toBe(true);
      expect(newer(el).disabled).toBe(true);
    });
  });

  describe('累計損益 card (D1)', () => {
    const card = (el: HTMLElement) => el.querySelector('app-futures-cumulative-card');

    it('renders above the month stepper once the months load', () => {
      const s = setup();
      expect(card(s.el)).toBeNull();
      s.months(['2026-03']);
      const picker = s.el.querySelector('[data-testid="month-picker"]')!;
      expect(card(s.el)).not.toBeNull();
      expect(card(s.el)!.compareDocumentPosition(picker) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(card(s.el)!.nextElementSibling).toBe(picker);
      s.detailReq('2026-03').flush(detail());
      s.fixture.detectChanges();
      expect(card(s.el)).not.toBeNull();
    });

    it('stepping to another month keeps the same card instance (one series request per visit)', () => {
      const s = setup();
      s.months(['2026-03', '2026-02']);
      s.detailReq('2026-03').flush(detail());
      s.fixture.detectChanges();
      const first = card(s.el);
      expect(first).not.toBeNull();
      s.el.querySelector<HTMLButtonElement>('[data-testid="month-older"]')!.click();
      s.fixture.detectChanges();
      expect(card(s.el)).toBe(first);
      s.detailReq('2026-02').flush(detail({ month: '2026-02' }));
      s.fixture.detectChanges();
      expect(s.el.querySelector('[data-testid="month-label"]')!.textContent).toContain('2 月');
      expect(card(s.el)).toBe(first);
    });

    it('is not rendered in the 尚無期貨對帳單 state', () => {
      const s = setup();
      s.months([]);
      expect(s.el.querySelector('[data-testid="fd-empty"]')).not.toBeNull();
      expect(card(s.el)).toBeNull();
    });

    it('is not rendered when the months request fails', () => {
      const s = setup();
      s.http.expectOne('/api/portfolio/futures/months').flush('boom', { status: 500, statusText: 'Server Error' });
      s.fixture.detectChanges();
      expect(s.el.querySelector('[data-testid="fd-error"]')).not.toBeNull();
      expect(card(s.el)).toBeNull();
    });
  });

  describe('states', () => {
    it('404 month shows no-statement copy', () => {
      const s = setup({ month: '2025-01' });
      s.months(['2026-03']);
      s.detailReq('2025-01').flush({ detail: 'x' }, { status: 404, statusText: 'Not Found' });
      s.fixture.detectChanges();
      expect(s.text()).toContain('這個月份沒有期貨對帳單');
      expect(s.text()).not.toContain('期貨資料載入失敗');
      expect(s.el.querySelector('[data-testid="month-picker"]')).not.toBeNull();
    });

    it('500: a red banner 期貨資料載入失敗 with 重試; 重試 asks for the same month again', () => {
      const s = setup();
      s.months(['2026-03']);
      s.detailReq('2026-03').flush('boom', { status: 500, statusText: 'Server Error' });
      s.fixture.detectChanges();
      const banner = s.el.querySelector('app-banner .banner--error');
      expect(banner?.querySelector('.banner-title')?.textContent?.trim()).toBe('期貨資料載入失敗');
      expect(s.el.querySelector('[data-testid="month-picker"]')).not.toBeNull();
      const retry = banner!.querySelector<HTMLButtonElement>('.banner-action')!;
      expect(retry.textContent!.trim()).toBe('重試');
      retry.click();
      s.fixture.detectChanges();
      s.detailReq('2026-03').flush(detail());
      s.fixture.detectChanges();
      expect(s.el.querySelector('app-banner')).toBeNull();
      expect(s.text()).toContain('本月摘要');
    });

    it('malformed month param falls back to the newest month', () => {
      const s = setup({ month: '2026-13' });
      s.months(['2026-03', '2026-02']);
      s.detailReq('2026-03').flush(detail());
      s.fixture.detectChanges();
      expect(s.el.querySelector('[data-testid="fd-error"]')).toBeNull();
    });

    it('no months: 尚無期貨對帳單, one line on what will show, a link 到匯入頁 › to the 永豐期貨 card; no detail request', () => {
      const s = setup();
      s.months([]);
      const empty = s.el.querySelector('[data-testid="fd-empty"]')!;
      expect(empty.querySelector('b')?.textContent?.trim()).toBe('尚無期貨對帳單');
      expect(empty.querySelector('p')?.textContent?.trim()).toBe('永豐期貨對帳單匯入後，這裡會按月份列出每天的成交、出入金和留倉。');
      const link = empty.querySelector<HTMLAnchorElement>('a')!;
      expect(link.textContent!.replace(/\s+/g, ' ').trim()).toBe('到匯入頁 ›');
      expect(link.querySelector('[aria-hidden="true"]')?.textContent).toBe('›');
      expect(link.getAttribute('href')).toBe('/portfolio/import#sinopac-futures');
      s.http.expectNone(r => r.url === '/api/portfolio/futures/detail');
    });

    it('months request failure: the red banner with 重試; 重試 asks for the months again, then the newest month', () => {
      const s = setup();
      s.http.expectOne('/api/portfolio/futures/months').flush('boom', { status: 500, statusText: 'Server Error' });
      s.fixture.detectChanges();
      const banner = s.el.querySelector('app-banner .banner--error')!;
      expect(banner.querySelector('.banner-title')?.textContent?.trim()).toBe('期貨資料載入失敗');
      expect(s.el.querySelector('[data-testid="month-picker"]')).toBeNull();
      banner.querySelector<HTMLButtonElement>('.banner-action')!.click();
      s.fixture.detectChanges();
      s.months(['2026-03']);
      s.detailReq('2026-03').flush(detail());
      s.fixture.detectChanges();
      expect(s.el.querySelector('app-banner')).toBeNull();
      expect(s.el.querySelector('[data-testid="month-picker"]')).not.toBeNull();
    });
  });
});

describe('期貨明細 stylesheet', () => {
  it('「到匯入頁 ›」 keeps a visible gap before ›: the flex link sets a gap (flex drops the &ngsp; space)', () => {
    const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/futures-detail/futures-detail.scss'), 'utf8');
    const start = css.indexOf('\n.fd-findings-link {');
    expect(start).toBeGreaterThan(-1);
    const rule = css.slice(start, css.indexOf('\n}', start + 1)).replace(/\s+/g, ' ');
    expect(rule).toContain('display: inline-flex;');
    expect(rule).toMatch(/(?<![\w-])(column-)?gap: 0\.25em;/);
  });

  it('from 760px up the 摘要 warning is one row: text left, 「到匯入頁 ›」 pushed right and centred', () => {
    const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/futures-detail/futures-detail.scss'), 'utf8');
    const flat = css.replace(/\s+/g, ' ');
    const m = /\.fd-findings-main \{[^}]*@media \(min-width: 760px\) \{([^}]*)\}/.exec(flat);
    expect(m).not.toBeNull();
    expect(m![1]).toContain('align-items: center;');
    expect(m![1]).toContain('flex-direction: row;');
    const l = /\.fd-findings-link \{[^}]*@media \(min-width: 760px\) \{([^}]*)\}/.exec(flat);
    expect(l).not.toBeNull();
    expect(l![1]).toContain('margin-left: auto;');
    expect(/\.fd-findings-link \{[^}]*min-height: 32px;/.test(flat)).toBe(true);
    // The icon is centred on the single row too, as on the dashboard card's wide banner.
    const box = /\.fd-findings \{[^}]*@media \(min-width: 760px\) \{([^}]*)\}/.exec(flat);
    expect(box).not.toBeNull();
    expect(box![1]).toContain('align-items: center;');
  });
});
