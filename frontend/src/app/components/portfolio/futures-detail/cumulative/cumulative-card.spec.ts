import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Component, input } from '@angular/core';
import { ComponentFixture, DeferBlockBehavior, DeferBlockState, TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { Observable, Subject, isObservable, of, throwError } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { FuturesCumulative, FuturesCumulativePoint } from '../../../../models/portfolio.model';
import { PortfolioService } from '../../../../services/portfolio.service';
import { BannerComponent } from '../../../ui/banner/banner';
import { BentoComponent } from '../../../ui/bento/bento';
import { SegToggleComponent } from '../../../ui/seg-toggle/seg-toggle';
import { FuturesCumulativeCardComponent } from './cumulative-card';
import { cutRange } from './cumulative-math';

/** Stands in for the Chart.js line: only the points it is given matter here. */
@Component({ selector: 'app-futures-cumulative-chart', template: '' })
class CumulativeChartStubComponent {
  readonly points = input.required<FuturesCumulativePoint[]>();
  readonly fit = input<'zero' | 'data'>('zero');
}

/** Fictional series: 全部 = 6 points, 1Y (from 2025-11-25) = 4, 3M (from 2026-08-25) = 3; latest +$2,000 on 11/25. */
const POINTS: FuturesCumulativePoint[] = [
  { date: '2024-08-31', pnl: '0.0000' },
  { date: '2025-03-31', pnl: '-1000.0000' },
  { date: '2026-01-31', pnl: '500.0000' },
  { date: '2026-09-30', pnl: '1000.0000' },
  { date: '2026-10-31', pnl: '1500.0000' },
  { date: '2026-11-25', pnl: '2000.0000' },
];

function series(over: Partial<FuturesCumulative> = {}): FuturesCumulative {
  return { start: '2024-08', points: POINTS, latest: POINTS[POINTS.length - 1], ends_early: null, ...over };
}

function single(point: FuturesCumulativePoint): FuturesCumulative {
  return series({ points: [point], latest: point });
}

async function render(...results: (FuturesCumulative | Error | Observable<FuturesCumulative>)[]) {
  const getFuturesCumulative = vi.fn();
  for (const result of results) {
    getFuturesCumulative.mockReturnValueOnce(
      isObservable(result) ? result : result instanceof Error ? throwError(() => result) : of(result),
    );
  }
  TestBed.configureTestingModule({
    providers: [{ provide: PortfolioService, useValue: { getFuturesCumulative } }],
    deferBlockBehavior: DeferBlockBehavior.Manual,
  }).overrideComponent(FuturesCumulativeCardComponent, {
    set: { imports: [BentoComponent, BannerComponent, SegToggleComponent, CumulativeChartStubComponent] },
  });
  // The chart sits in a @defer block: its dependencies resolve asynchronously.
  await TestBed.compileComponents();
  const fixture = TestBed.createComponent(FuturesCumulativeCardComponent);
  fixture.detectChanges();
  await completeDeferred(fixture);
  const el = fixture.nativeElement as HTMLElement;
  const q = (id: string) => el.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  return {
    fixture,
    el,
    q,
    getFuturesCumulative,
    text: () => el.textContent!.replace(/\s+/g, ' '),
    chart: () => fixture.debugElement.query(By.directive(CumulativeChartStubComponent))?.componentInstance as CumulativeChartStubComponent | undefined,
    rangeButtons: () => Array.from(el.querySelectorAll<HTMLButtonElement>('[data-testid="fc-range"] button')),
    pick: async (label: string) => {
      Array.from(el.querySelectorAll<HTMLButtonElement>('[data-testid="fc-range"] button')).find(b => b.textContent!.trim() === label)!.click();
      fixture.detectChanges();
      await completeDeferred(fixture);
    },
  };
}

/** The chart sits in `@defer (on viewport)`: finish every pending block, as the viewport would in a browser. */
async function completeDeferred(fixture: ComponentFixture<unknown>): Promise<void> {
  for (const block of await fixture.getDeferBlocks()) await block.render(DeferBlockState.Complete);
  fixture.detectChanges();
}

/** jsdom has no IntersectionObserver; the `on viewport` trigger still registers one (it never fires here). */
class NoopIntersectionObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
  takeRecords(): [] {
    return [];
  }
}

describe('FuturesCumulativeCardComponent', () => {
  beforeEach(() => vi.stubGlobal('IntersectionObserver', NoopIntersectionObserver));
  afterEach(() => {
    TestBed.resetTestingModule();
    vi.unstubAllGlobals();
  });

  describe('head row', () => {
    it('title 累計損益 and subtitle 權益扣掉出入金 · 2024/08 起 (from start) on the left', async () => {
      const { q } = await render(series());
      expect(q('fc-title')!.tagName).toBe('H2');
      expect(q('fc-title')!.textContent!.trim()).toBe('累計損益');
      expect(q('fc-subtitle')!.textContent!.trim()).toBe('權益扣掉出入金 · 2024/08 起');
      expect(q('fc-head-main')!.contains(q('fc-title'))).toBe(true);
      expect(q('fc-head-main')!.contains(q('fc-subtitle'))).toBe(true);
    });

    it('right: the latest value +$2,000 with .up, 到 11/25 under it', async () => {
      const { q } = await render(series());
      const side = q('fc-head-side')!;
      expect(side.contains(q('fc-value'))).toBe(true);
      expect(side.contains(q('fc-asof'))).toBe(true);
      expect(q('fc-value')!.textContent!.trim()).toBe('+$2,000');
      expect(q('fc-value')!.classList.contains('up')).toBe(true);
      expect(q('fc-value')!.classList.contains('down')).toBe(false);
      expect(q('fc-asof')!.textContent!.trim()).toBe('到 11/25');
      expect(q('fc-value')!.compareDocumentPosition(q('fc-asof')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it('a negative latest value is −$1,000 with .down', async () => {
      const latest = { date: '2026-11-25', pnl: '-1000.0000' };
      const { q } = await render(series({ points: [...POINTS.slice(0, -1), latest], latest }));
      expect(q('fc-value')!.textContent!.trim()).toBe('−$1,000');
      expect(q('fc-value')!.classList.contains('down')).toBe(true);
      expect(q('fc-value')!.classList.contains('up')).toBe(false);
    });

    it('$0 (also a value that rounds to it) has neither colour', async () => {
      for (const pnl of ['0.0000', '0.4000']) {
        const latest = { date: '2026-11-25', pnl };
        const { q } = await render(series({ points: [...POINTS.slice(0, -1), latest], latest }));
        expect(q('fc-value')!.textContent!.trim()).toBe('$0');
        expect(q('fc-value')!.classList.contains('up')).toBe(false);
        expect(q('fc-value')!.classList.contains('down')).toBe(false);
        TestBed.resetTestingModule();
      }
    });
  });

  describe('order inside the card', () => {
    it('head row, chart, 缺月 line, then the range buttons last', async () => {
      const { q, el } = await render(series({ ends_early: '2026-09' }));
      const chart = el.querySelector('app-futures-cumulative-chart')!;
      const order = [q('fc-head'), chart, q('fc-gap'), q('fc-range')];
      for (let i = 1; i < order.length; i++) {
        expect(order[i - 1]!.compareDocumentPosition(order[i]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      }
      const card = el.querySelector('app-bento section')!;
      expect(card.lastElementChild).toBe(q('fc-range'));
    });
  });

  describe('range buttons', () => {
    it('three options 3M / 1Y / 全部 in one app-seg-toggle 累計損益區間; 全部 is checked by default and the chart gets every point', async () => {
      const { q, rangeButtons, chart } = await render(series());
      expect(q('fc-range')!.tagName).toBe('APP-SEG-TOGGLE');
      expect(q('fc-range')!.querySelector('[role="radiogroup"]')!.getAttribute('aria-label')).toBe('累計損益區間');
      expect(rangeButtons().map(b => b.textContent!.trim())).toEqual(['3M', '1Y', '全部']);
      expect(rangeButtons().map(b => b.getAttribute('aria-checked'))).toEqual(['false', 'false', 'true']);
      expect(chart()!.points()).toEqual(POINTS);
    });

    it('全部 passes fit zero; 3M and 1Y pass fit data', async () => {
      const s = await render(series());
      expect(s.chart()!.fit()).toBe('zero');
      await s.pick('3M');
      expect(s.chart()!.fit()).toBe('data');
      await s.pick('1Y');
      expect(s.chart()!.fit()).toBe('data');
      await s.pick('全部');
      expect(s.chart()!.fit()).toBe('zero');
    });

    it('3M passes cutRange(points, 3M) to the chart; the top-right value stays the latest point', async () => {
      const s = await render(series());
      await s.pick('3M');
      expect(s.rangeButtons().map(b => b.getAttribute('aria-checked'))).toEqual(['true', 'false', 'false']);
      expect(s.chart()!.points()).toEqual(cutRange(POINTS, '3M'));
      expect(s.chart()!.points().map(p => p.date)).toEqual(['2026-09-30', '2026-10-31', '2026-11-25']);
      expect(s.q('fc-value')!.textContent!.trim()).toBe('+$2,000');
      expect(s.q('fc-asof')!.textContent!.trim()).toBe('到 11/25');
    });

    it('the chart keeps the same points array across unrelated change detection; a new one only when the range or the data changes', async () => {
      const s = await render(series());
      const all = s.chart()!.points();
      s.fixture.detectChanges();
      s.fixture.detectChanges();
      expect(s.chart()!.points()).toBe(all);
      // Clicking the option that is already checked is not a range change.
      await s.pick('全部');
      expect(s.chart()!.points()).toBe(all);

      await s.pick('3M');
      const threeMonths = s.chart()!.points();
      expect(threeMonths).not.toBe(all);
      s.fixture.detectChanges();
      expect(s.chart()!.points()).toBe(threeMonths);

      const points = [...POINTS.slice(0, -1), { date: '2026-11-25', pnl: '2500.0000' }];
      s.fixture.componentInstance.data.set(series({ points, latest: points[points.length - 1] }));
      s.fixture.detectChanges();
      const fresh = s.chart()!.points();
      expect(fresh).not.toBe(threeMonths);
      expect(fresh).toEqual(cutRange(points, '3M'));
      s.fixture.detectChanges();
      expect(s.chart()!.points()).toBe(fresh);
    });

    it('1Y passes cutRange(points, 1Y)', async () => {
      const s = await render(series());
      await s.pick('1Y');
      expect(s.chart()!.points()).toEqual(cutRange(POINTS, '1Y'));
      expect(s.chart()!.points().length).toBe(4);
    });

    it('the stylesheet makes the range buttons 44px high under the range class', () => {
      const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/futures-detail/cumulative/cumulative-card.scss'), 'utf8');
      const start = css.indexOf('\n.fc-range {');
      expect(start).toBeGreaterThan(-1);
      const rule = css.slice(start, css.indexOf('\n}', start + 1)).replace(/\s+/g, ' ');
      expect(rule).toMatch(/::ng-deep \.seg-toggle button \{[^}]*min-height: 44px;/);
    });
  });

  describe('few points', () => {
    it('one point: value and 到 MM/DD show, no chart, 點數不足，還畫不出走勢', async () => {
      const s = await render(single({ date: '2024-08-31', pnl: '0.0000' }));
      expect(s.q('fc-value')!.textContent!.trim()).toBe('$0');
      expect(s.q('fc-asof')!.textContent!.trim()).toBe('到 08/31');
      expect(s.chart()).toBeUndefined();
      expect(s.el.querySelector('[data-testid="fc-chart-placeholder"]')).toBeNull();
      expect(s.q('fc-few')!.textContent!.trim()).toBe('點數不足，還畫不出走勢');
      expect(s.rangeButtons().length).toBe(3);
    });

    it('a range with fewer than 2 points shows the same text, keeps the buttons and 到 MM/DD; 全部 brings the chart back', async () => {
      const points = [
        { date: '2025-06-30', pnl: '500.0000' },
        { date: '2026-11-25', pnl: '2000.0000' },
      ];
      const s = await render(series({ points, latest: points[1] }));
      expect(s.chart()!.points()).toEqual(points);
      await s.pick('3M');
      expect(s.chart()).toBeUndefined();
      expect(s.q('fc-few')!.textContent!.trim()).toBe('點數不足，還畫不出走勢');
      expect(s.rangeButtons().map(b => b.textContent!.trim())).toEqual(['3M', '1Y', '全部']);
      expect(s.q('fc-value')!.textContent!.trim()).toBe('+$2,000');
      expect(s.q('fc-asof')!.textContent!.trim()).toBe('到 11/25');
      await s.pick('全部');
      expect(s.q('fc-few')).toBeNull();
      expect(s.chart()!.points()).toEqual(points);
    });
  });

  describe('deferred chart', () => {
    it('before the chart loads, a fixed-height placeholder holds its place', async () => {
      TestBed.configureTestingModule({
        providers: [{ provide: PortfolioService, useValue: { getFuturesCumulative: () => of(series()) } }],
        deferBlockBehavior: DeferBlockBehavior.Manual,
      }).overrideComponent(FuturesCumulativeCardComponent, {
        set: { imports: [BentoComponent, BannerComponent, SegToggleComponent, CumulativeChartStubComponent] },
      });
      await TestBed.compileComponents();
      const fixture = TestBed.createComponent(FuturesCumulativeCardComponent);
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;
      expect(el.querySelector('[data-testid="fc-chart-placeholder"]')).not.toBeNull();
      expect(el.querySelector('app-futures-cumulative-chart')).toBeNull();
      await completeDeferred(fixture);
      expect(el.querySelector('[data-testid="fc-chart-placeholder"]')).toBeNull();
      expect(el.querySelector('app-futures-cumulative-chart')).not.toBeNull();
    });
  });

  describe('缺月 and missing values', () => {
    it('ends_early 2026-09: the muted line 2026/09 缺月對帳單，之後的累計損益無法計算 under the chart', async () => {
      const { q } = await render(series({ ends_early: '2026-09' }));
      expect(q('fc-gap')!.textContent!.trim()).toBe('2026/09 缺月對帳單，之後的累計損益無法計算');
    });

    it('no 缺月 line when ends_early is null', async () => {
      const { q, text } = await render(series());
      expect(q('fc-gap')).toBeNull();
      expect(text()).not.toContain('缺月對帳單');
    });

    it('latest null (ends_early set): 「—」 in place of the value, no 到 text, the 缺月 line', async () => {
      const { q, text } = await render(series({ points: [], latest: null, ends_early: '2024-09' }));
      expect(q('fc-value')!.textContent!.trim()).toBe('—');
      expect(q('fc-value')!.classList.contains('up')).toBe(false);
      expect(q('fc-value')!.classList.contains('down')).toBe(false);
      expect(q('fc-asof')).toBeNull();
      expect(text()).not.toContain('到 ');
      expect(q('fc-gap')!.textContent!.trim()).toBe('2024/09 缺月對帳單，之後的累計損益無法計算');
      expect(q('fc-few')!.textContent!.trim()).toBe('點數不足，還畫不出走勢');
    });

    it('start null (no statements) renders nothing', async () => {
      const { el } = await render({ start: null, points: [], latest: null, ends_early: null });
      expect(el.querySelector('app-bento')).toBeNull();
      expect(el.textContent!.trim()).toBe('');
    });
  });

  describe('loading', () => {
    it('renders the card shell (title, chart placeholder, range-row block) with aria-busy and no data text', async () => {
      const response = new Subject<FuturesCumulative>();
      const { el, q, text } = await render(response);
      const shell = q('fc-loading')!;
      expect(shell).not.toBeNull();
      expect(shell.tagName).toBe('APP-BENTO');
      expect(shell.getAttribute('aria-busy')).toBe('true');
      expect(q('fc-title')!.textContent!.trim()).toBe('累計損益');
      expect(shell.querySelector('[data-testid="fc-chart-placeholder"]')).not.toBeNull();
      expect(q('fc-range-shell')).not.toBeNull();
      expect(shell.querySelector('section')!.lastElementChild).toBe(q('fc-range-shell'));
      // The subtitle and value lines keep their height but say nothing.
      expect(shell.querySelector('.fc-subtitle')).not.toBeNull();
      expect(shell.querySelector('.fc-value')).not.toBeNull();
      expect(q('fc-value')).toBeNull();
      expect(q('fc-asof')).toBeNull();
      expect(q('fc-subtitle')).toBeNull();
      expect(q('fc-range')).toBeNull();
      expect(text().trim()).toBe('累計損益');
      expect(text()).not.toContain('—');
      expect(text()).not.toContain('到');
      expect(el.querySelector('app-banner')).toBeNull();
    });

    it('the shell is replaced by the real elements when the data arrives', async () => {
      const response = new Subject<FuturesCumulative>();
      const s = await render(response);
      expect(s.q('fc-loading')).not.toBeNull();
      response.next(series());
      response.complete();
      s.fixture.detectChanges();
      await completeDeferred(s.fixture);
      expect(s.q('fc-loading')).toBeNull();
      expect(s.el.querySelector('[aria-busy]')).toBeNull();
      expect(s.q('fc-range-shell')).toBeNull();
      expect(s.q('fc-subtitle')!.textContent!.trim()).toBe('權益扣掉出入金 · 2024/08 起');
      expect(s.q('fc-value')!.textContent!.trim()).toBe('+$2,000');
      expect(s.q('fc-asof')!.textContent!.trim()).toBe('到 11/25');
      expect(s.q('fc-range')).not.toBeNull();
      expect(s.chart()!.points()).toEqual(POINTS);
      expect(s.el.querySelectorAll('app-bento').length).toBe(1);
    });

    it('start null after loading still renders nothing', async () => {
      const response = new Subject<FuturesCumulative>();
      const s = await render(response);
      response.next({ start: null, points: [], latest: null, ends_early: null });
      s.fixture.detectChanges();
      expect(s.el.querySelector('app-bento')).toBeNull();
      expect(s.el.textContent!.trim()).toBe('');
    });

    it('the stylesheet sizes the shell like the real card: placeholder 150px / 220px, range block 44px + toggle frame', () => {
      const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/futures-detail/cumulative/cumulative-card.scss'), 'utf8');
      const rule = (selector: string) => {
        const start = css.indexOf(`\n${selector} {`);
        expect(start).toBeGreaterThan(-1);
        return css.slice(start, css.indexOf('\n}', start + 1)).replace(/\s+/g, ' ');
      };
      expect(rule('.fc-chart-placeholder')).toMatch(/^ ?\S+ \{ height: 150px; @media \(min-width: 760px\) \{ height: 220px; \}/);
      // seg-toggle: 44px buttons + 3px padding and 1px border on each side; same top margin as .fc-range.
      expect(rule('.fc-range-shell')).toContain('height: 52px;');
      expect(rule('.fc-range-shell')).toContain('margin-top: var(--space-3);');
      expect(rule('.fc-range')).toContain('margin-top: var(--space-3);');
    });

    it('the few-points text holds the chart box height (150px / 220px), centred both ways', () => {
      const css = readFileSync(join(process.cwd(), 'src/app/components/portfolio/futures-detail/cumulative/cumulative-card.scss'), 'utf8');
      const start = css.indexOf('\n.fc-few {');
      expect(start).toBeGreaterThan(-1);
      const rule = css.slice(start, css.indexOf('\n}', start + 1)).replace(/\s+/g, ' ');
      expect(rule).toContain('min-height: 150px;');
      expect(rule).toMatch(/@media \(min-width: 760px\) \{ min-height: 220px; \}/);
      expect(rule).toContain('display: flex;');
      expect(rule).toContain('align-items: center;');
      expect(rule).toContain('justify-content: center;');
      expect(rule).toContain('text-align: center;');
    });
  });

  describe('teardown', () => {
    it('destroying the card before the response arrives does not throw and sets nothing afterwards', async () => {
      const response = new Subject<FuturesCumulative>();
      const { fixture } = await render(response);
      const card = fixture.componentInstance;
      expect(response.observed).toBe(true);
      fixture.destroy();
      expect(response.observed).toBe(false);
      expect(() => response.next(series())).not.toThrow();
      expect(card.state()).toBe('loading');
      expect(card.data()).toBeNull();
    });

    it('a 重試 in flight is dropped on destroy too', async () => {
      const retryResponse = new Subject<FuturesCumulative>();
      const s = await render(new Error('boom'), retryResponse);
      s.el.querySelector<HTMLButtonElement>('.banner-action')!.click();
      s.fixture.detectChanges();
      expect(retryResponse.observed).toBe(true);
      const card = s.fixture.componentInstance;
      s.fixture.destroy();
      expect(retryResponse.observed).toBe(false);
      expect(() => retryResponse.next(series())).not.toThrow();
      expect(card.state()).toBe('error');
      expect(card.data()).toBeNull();
    });
  });

  describe('load failure', () => {
    it('an app-banner 累計損益載入失敗 with 重試 inside the card; 重試 asks again and shows the card on success', async () => {
      const s = await render(new Error('boom'), series());
      const banner = s.el.querySelector('app-bento app-banner .banner--error')!;
      expect(banner).not.toBeNull();
      expect(banner.querySelector('.banner-title')!.textContent!.trim()).toBe('累計損益載入失敗');
      const retry = banner.querySelector<HTMLButtonElement>('.banner-action')!;
      expect(retry.textContent!.trim()).toBe('重試');
      expect(s.q('fc-title')!.textContent!.trim()).toBe('累計損益');
      expect(s.q('fc-range')).toBeNull();
      retry.click();
      s.fixture.detectChanges();
      await completeDeferred(s.fixture);
      expect(s.getFuturesCumulative).toHaveBeenCalledTimes(2);
      expect(s.el.querySelector('app-banner')).toBeNull();
      expect(s.q('fc-value')!.textContent!.trim()).toBe('+$2,000');
      expect(s.chart()!.points()).toEqual(POINTS);
    });

    it('a failed 重試 keeps the banner', async () => {
      const s = await render(new Error('boom'), new Error('again'));
      s.el.querySelector<HTMLButtonElement>('.banner-action')!.click();
      s.fixture.detectChanges();
      expect(s.getFuturesCumulative).toHaveBeenCalledTimes(2);
      expect(s.el.querySelector('app-banner .banner-title')!.textContent!.trim()).toBe('累計損益載入失敗');
    });
  });
});
