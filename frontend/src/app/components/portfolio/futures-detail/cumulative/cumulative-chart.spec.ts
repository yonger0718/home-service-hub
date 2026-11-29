import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Component, Input } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { Tooltip } from 'chart.js';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { FuturesCumulativePoint } from '../../../../models/portfolio.model';
import { AppearanceService } from '../../../../services/appearance.service';
import { hoverGuidePlugin } from '../../dashboard/chart-guide.plugin';
import { FuturesCumulativeChartComponent, cumulativeLinePositioner } from './cumulative-chart';
import { formatMoney } from '../../../ui/format';
import { cumulativeAria, dayNumber } from './cumulative-math';

@Component({
  selector: 'p-chart',
  standalone: true,
  template: '',
})
class ChartStubComponent {
  @Input() type = '';
  @Input() data: any;
  @Input() options: any;
  @Input() plugins: unknown;
  chart = {
    update: vi.fn(),
    setActiveElements: vi.fn(),
    tooltip: {
      setActiveElements: vi.fn(),
      getActiveElements: vi.fn((): { datasetIndex: number; index: number }[] => []),
    },
    getDatasetMeta: vi.fn(() => ({ data: [{ x: 10, y: 11 }, { x: 20, y: 21 }, { x: 30, y: 31 }, { x: 40, y: 41 }] })),
  };
}

/** Fictional series: unequal gaps (months, then five days), a dip below zero, latest +$2,000. */
const POINTS: FuturesCumulativePoint[] = [
  { date: '2024-08-31', pnl: '0.0000' },
  { date: '2025-03-31', pnl: '-1000.0000' },
  { date: '2026-11-20', pnl: '1500.0000' },
  { date: '2026-11-25', pnl: '2000.0000' },
];
const FIRST = dayNumber('2024-08-31');
const LAST = dayNumber('2026-11-25');

describe('FuturesCumulativeChartComponent', () => {
  let fixture: ComponentFixture<FuturesCumulativeChartComponent>;
  const root = document.documentElement;

  beforeEach(async () => {
    root.style.setProperty('--app-text', ' #101010');
    root.style.setProperty('--app-accent-soft', ' #202020');
    root.style.setProperty('--app-surface', ' #fafafa');
    await TestBed.configureTestingModule({ imports: [FuturesCumulativeChartComponent] })
      .overrideComponent(FuturesCumulativeChartComponent, { set: { imports: [ChartStubComponent] } })
      .compileComponents();
  });

  afterEach(() => {
    root.style.removeProperty('--app-text');
    root.style.removeProperty('--app-accent-soft');
    root.style.removeProperty('--app-surface');
    root.style.removeProperty('--app-text-muted');
    vi.restoreAllMocks();
  });

  function render(points: FuturesCumulativePoint[] = POINTS, fit?: 'zero' | 'data') {
    fixture = TestBed.createComponent(FuturesCumulativeChartComponent);
    fixture.componentRef.setInput('points', points);
    if (fit) fixture.componentRef.setInput('fit', fit);
    fixture.detectChanges();
    const stub = fixture.debugElement.query(By.directive(ChartStubComponent)).componentInstance as ChartStubComponent;
    const host = fixture.nativeElement as HTMLElement;
    const wrapper = host.querySelector<HTMLElement>('.cumulative-chart')!;
    const live = () => host.querySelector('[aria-live="polite"]')!.textContent?.trim();
    return { stub, chart: stub.chart, wrapper, live };
  }

  describe('data', () => {
    it('plots each point at its day number, with no forward-fill and the gaps kept unequal', () => {
      const { stub } = render();
      const line = stub.data.datasets[0];

      expect(line.data).toEqual(POINTS.map(p => ({ x: dayNumber(p.date), y: Number(p.pnl) })));
      expect(line.data).toHaveLength(POINTS.length);
      expect(line.data[3].x - line.data[2].x).toBe(5);
      expect(line.data[1].x - line.data[0].x).toBe(212);
      expect(line).toMatchObject({ tension: 0, fill: 'origin' });
    });

    it('draws the $0 line as a dashed two-point dataset across the whole range', () => {
      const { stub } = render();
      const zero = stub.data.datasets[1];

      expect(zero.data).toEqual([{ x: FIRST, y: 0 }, { x: LAST, y: 0 }]);
      expect(zero.borderDash?.length).toBeGreaterThan(0);
      expect(zero.pointRadius).toBe(0);
    });

    it('marks only the latest point with a dot ringed in the card surface colour', () => {
      const { stub } = render();
      const line = stub.data.datasets[0];

      expect(line.pointRadius).toEqual([0, 0, 0, 4]);
      expect(line.pointBorderWidth).toEqual([1, 1, 1, 2]);
      expect(line.pointHoverBorderWidth).toEqual([1, 1, 1, 2]);
      expect(line.pointBorderColor).toEqual(['#101010', '#101010', '#101010', '#fafafa']);
      expect(line.pointHoverBorderColor).toEqual(['#101010', '#101010', '#101010', '#fafafa']);
      expect(line.pointBackgroundColor).toBe('#101010');
      expect(line.pointHoverRadius).toBe(4);
    });

    it('keeps the latest dot from being clipped at the edges of the plot', () => {
      const { stub } = render();
      const padding = stub.options.layout.padding;

      expect(stub.data.datasets[0].clip).toBe(false);
      expect(padding.right).toBeGreaterThanOrEqual(6);
      expect(padding.top).toBeGreaterThanOrEqual(6);
      expect(padding.left).toBeGreaterThanOrEqual(6);
    });

    it('leaves room above the plot for the 「$0」 label when every value is negative (zero line at the top)', () => {
      const { stub } = render();
      const y = stub.options.scales.y;

      // The label is mirrored into the plot and lifted 8px above the line; with the zero line at the top edge it needs
      // that offset plus the 11px font's height inside the canvas.
      expect(stub.options.layout.padding.top).toBeGreaterThanOrEqual(-y.ticks.labelOffset + 10);
      expect(stub.options.layout.padding.top).toBeGreaterThanOrEqual(18);
    });

    it('rebuilds when the points change', () => {
      const { stub } = render();
      fixture.componentRef.setInput('points', POINTS.slice(2));
      fixture.detectChanges();

      expect(stub.data.datasets[0].data).toEqual([{ x: dayNumber('2026-11-20'), y: 1500 }, { x: LAST, y: 2000 }]);
      expect(stub.data.datasets[1].data).toEqual([{ x: dayNumber('2026-11-20'), y: 0 }, { x: LAST, y: 0 }]);
    });

    it('passes the hover guide plugin to p-chart', () => {
      const { stub } = render();

      expect(stub.plugins).toContain(hoverGuidePlugin);
    });
  });

  describe('axes', () => {
    it('uses a linear x axis that labels only its first and last day', () => {
      const { stub } = render();
      const x = stub.options.scales.x;
      const scale = { min: FIRST, max: LAST, ticks: [{ value: FIRST }, { value: FIRST + 300 }, { value: FIRST + 600 }, { value: LAST }] };

      expect(x.type).toBe('linear');
      expect(x.min).toBe(FIRST);
      expect(x.max).toBe(LAST);
      x.afterBuildTicks(scale);
      expect(scale.ticks).toEqual([{ value: FIRST }, { value: LAST }]);
      expect(x.ticks.callback(FIRST)).toBe('2024/08/31');
      expect(x.ticks.callback(LAST)).toBe('2026/11/25');
    });

    it('draws no axis line, grid or tick marks under the plot, only the two date labels', () => {
      const { stub } = render();
      const x = stub.options.scales.x;

      expect(x.border.display).toBe(false);
      expect(x.grid).toMatchObject({ display: false, drawTicks: false });
    });

    it('labels the y axis only with $0, drawn inside the plot, with no grid lines', () => {
      const { stub } = render();
      const y = stub.options.scales.y;
      const scale = { min: -2000, max: 3000, ticks: [{ value: -2000 }, { value: 0 }, { value: 1000 }, { value: 3000 }] };

      y.afterBuildTicks(scale);
      expect(scale.ticks).toEqual([{ value: 0 }]);
      expect(y.ticks.callback(0)).toBe('$0');
      expect(y.grid).toMatchObject({ display: false, drawTicks: false });
      expect(y.border.display).toBe(false);
      // Mirrored: the label sits inside the plot area, so the y axis takes no width of its own.
      expect(y.ticks.mirror).toBe(true);
      expect(y.ticks.labelOffset).toBeLessThan(0);
    });

    it('matches the nearest point along x, not by index', () => {
      const { stub } = render();

      expect(stub.options.interaction).toEqual({ mode: 'nearest', axis: 'x', intersect: false });
    });
  });

  describe('fit data (3M / 1Y)', () => {
    const series = (...values: number[]): FuturesCumulativePoint[] =>
      values.map((v, i) => ({ date: `2026-1${i}-15`, pnl: `${v}.0000` }));
    const UP = series(12345, 17000, 22345);
    const DOWN = series(-12345, -17000, -22345);
    const CROSS = series(-500, 400, 1500);
    const at = (index: number) => [{ datasetIndex: 0, index }];

    it('leaves the default (fit zero) options and data as they are: no y.min / y.max', () => {
      const { stub } = render(UP);
      const y = stub.options.scales.y;

      expect('min' in y).toBe(false);
      expect('max' in y).toBe(false);
      expect(stub.data.datasets).toHaveLength(2);
      expect(stub.data.datasets[0].fill).toBe('origin');
    });

    it('fit zero set explicitly is the same as the default', () => {
      const { stub } = render(UP, 'zero');

      expect('min' in stub.options.scales.y).toBe(false);
      expect(stub.data.datasets).toHaveLength(2);
    });

    it('with $0 outside the range: y.min / y.max hug the data, one dataset filled to the start, y holds the top label only', () => {
      const { stub } = render(UP, 'data');
      const y = stub.options.scales.y;
      const scale = { ticks: [{ value: 12000 }, { value: 15000 }, { value: 24000 }] };

      expect(y.min).toBe(12000);
      expect(y.max).toBe(24000);
      expect(stub.data.datasets).toHaveLength(1);
      expect(stub.data.datasets[0].fill).toBe('start');
      expect(stub.data.datasets[0].label).toBe('累計損益');
      expect(stub.data.datasets[0].yAxisID ?? 'y').toBe('y');
      y.afterBuildTicks(scale);
      expect(scale.ticks).toEqual([{ value: 24000 }]);
      expect(y.ticks.callback(24000)).toBe('+$24,000');
      expect(y.ticks.callback(24000)).toBe(formatMoney(24000, { sign: 'change' }));
    });

    it('puts the bottom amount on its own scale yLow, same range, no grid or border, one tick at the axis min', () => {
      const { stub } = render(UP, 'data');
      const { y, yLow } = stub.options.scales;
      const scale = { ticks: [{ value: 12000 }, { value: 15000 }, { value: 24000 }] };

      expect(yLow).toMatchObject({ position: 'left', min: y.min, max: y.max });
      expect(yLow.grid.display).toBe(false);
      expect(yLow.border.display).toBe(false);
      expect(yLow.ticks).toMatchObject({ mirror: true, labelOffset: 9, font: { size: 11 } });
      yLow.afterBuildTicks(scale);
      expect(scale.ticks).toEqual([{ value: 12000 }]);
      expect(yLow.ticks.callback(12000)).toBe('+$12,000');
      expect(yLow.ticks.callback(12000)).toBe(formatMoney(12000, { sign: 'change' }));
    });

    it('has no yLow in $0 mode or for fit zero', () => {
      expect('yLow' in render(CROSS, 'data').stub.options.scales).toBe(false);
      expect('yLow' in render(UP).stub.options.scales).toBe(false);
    });

    it('draws the top amount in the 「$0」 label style', () => {
      const { stub } = render(UP, 'data');
      const y = stub.options.scales.y;

      expect(y.ticks).toMatchObject({ mirror: true, labelOffset: -8, font: { size: 11 } });
      expect(y.ticks.color).toBe(render(POINTS).stub.options.scales.y.ticks.color);
      expect(y.grid).toMatchObject({ display: false, drawTicks: false });
    });

    it('two-label mode has no backdrop on either label; $0 mode and fit zero never had any', () => {
      const two = render(UP, 'data').stub.options.scales;
      const all = [
        two.y.ticks,
        two.yLow.ticks,
        render(DOWN, 'data').stub.options.scales.y.ticks,
        render(CROSS, 'data').stub.options.scales.y.ticks,
        render(UP).stub.options.scales.y.ticks,
      ];
      for (const ticks of all) {
        expect(ticks.showLabelBackdrop).toBeFalsy();
        expect('backdropColor' in ticks).toBe(false);
      }
    });

    it('opens an 18px band under the plot from the x tick length, only in two-label mode, with no x tick padding', () => {
      const x = (points: FuturesCumulativePoint[], fit?: 'zero' | 'data') => render(points, fit).stub.options.scales.x;

      for (const scale of [x(UP, 'data'), x(DOWN, 'data')]) {
        expect(scale.grid).toEqual({ display: false, drawTicks: true, tickLength: 18 });
        expect(scale.ticks.padding).toBeUndefined();
      }
      for (const scale of [x(UP, 'zero'), x(UP), x(CROSS, 'data')]) {
        expect(scale.grid).toEqual({ display: false, drawTicks: false });
        expect(scale.ticks.padding).toBeUndefined();
      }
    });

    it('keeps the 18px band above the plot for the top label', () => {
      expect(render(UP, 'data').stub.options.layout.padding.top).toBe(18);
      expect(render(DOWN, 'data').stub.options.layout.padding.top).toBe(18);
    });

    it('does not clip the dashed $0 line, which can sit on a plot edge', () => {
      for (const { stub } of [render(UP), render(CROSS, 'data'), render(series(0, 600, 1100), 'data')]) {
        expect(stub.data.datasets[1].label).toBe('$0');
        expect(stub.data.datasets[1].clip).toBe(false);
      }
    });

    it('takes the $0 branch when $0 is exactly the axis end', () => {
      const { stub } = render(series(0, 600, 1100), 'data');
      const y = stub.options.scales.y;
      const scale = { ticks: [{ value: 0 }, { value: 1200 }] };

      expect(y.min).toBe(0);
      expect(y.max).toBe(1200);
      expect(stub.data.datasets).toHaveLength(2);
      y.afterBuildTicks(scale);
      expect(scale.ticks).toEqual([{ value: 0 }]);
      expect(y.ticks.callback(0)).toBe('$0');
    });

    it('re-reads the two labels\' colour when the theme switches', () => {
      root.style.setProperty('--app-text-muted', ' #777777');
      const { stub } = render(UP, 'data');
      expect(stub.options.scales.y.ticks.color).toBe('#777777');
      expect(stub.options.scales.yLow.ticks.color).toBe('#777777');
      root.style.setProperty('--app-text-muted', ' #999999');

      TestBed.inject(AppearanceService).dark$.next(true);
      fixture.detectChanges();

      expect(stub.options.scales.y.ticks.color).toBe('#999999');
      expect(stub.options.scales.yLow.ticks.color).toBe('#999999');
    });

    it('labels an all-negative range as formatMoney writes it', () => {
      const { stub } = render(DOWN, 'data');
      const y = stub.options.scales.y;
      const scale = { ticks: [] as { value: number }[] };

      expect(y.min).toBe(-24000);
      expect(y.max).toBe(-12000);
      expect(stub.data.datasets).toHaveLength(1);
      expect(stub.data.datasets[0].fill).toBe('start');
      y.afterBuildTicks(scale);
      expect(scale.ticks).toEqual([{ value: -12000 }]);
      expect(y.ticks.callback(-12000)).toBe(formatMoney(-12000, { sign: 'change' }));
      expect(y.ticks.callback(-12000)).toContain('12,000');
      const low = { ticks: [] as { value: number }[] };
      stub.options.scales.yLow.afterBuildTicks(low);
      expect(low.ticks).toEqual([{ value: -24000 }]);
      expect(stub.options.scales.yLow.ticks.callback(-24000)).toBe(formatMoney(-24000, { sign: 'change' }));
    });

    it('with $0 inside the range: still the $0 line, fill to origin, the single 「$0」 tick, round-unit min / max', () => {
      const { stub } = render(CROSS, 'data');
      const y = stub.options.scales.y;
      const scale = { ticks: [{ value: -500 }, { value: 0 }, { value: 1500 }] };

      expect(y.min).toBe(-500);
      expect(y.max).toBe(1500);
      expect(stub.data.datasets).toHaveLength(2);
      expect(stub.data.datasets[0].fill).toBe('origin');
      expect(stub.data.datasets[1].label).toBe('$0');
      y.afterBuildTicks(scale);
      expect(scale.ticks).toEqual([{ value: 0 }]);
      expect(y.ticks.callback(0)).toBe('$0');
    });

    it.each([['UP', UP], ['CROSS', CROSS]] as const)('keeps the line as dataset 0 with the same tooltip and keys (%s)', (_name, points) => {
      const { stub, chart, wrapper, live } = render([...points], 'data');
      const tooltip = stub.options.plugins.tooltip;
      const last = points.length - 1;
      const item = { datasetIndex: 0, dataIndex: last, parsed: { x: dayNumber(points[last].date), y: Number(points[last].pnl) } };

      expect(stub.data.datasets[0].label).toBe('累計損益');
      expect(tooltip.filter({ datasetIndex: 0 })).toBe(true);
      expect(tooltip.filter({ datasetIndex: 1 })).toBe(false);
      expect(tooltip.position).toBe('cumulativeLine');
      expect(tooltip.callbacks.label(item)).toBe('累計損益 ' + formatMoney(points[last].pnl, { sign: 'change' }));
      expect(stub.options.interaction).toEqual({ mode: 'nearest', axis: 'x', intersect: false });
      wrapper.dispatchEvent(new FocusEvent('focus'));
      fixture.detectChanges();
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(last));
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
      fixture.detectChanges();
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(last - 1));
      expect(live()).toContain(formatMoney(points[last - 1].pnl, { sign: 'change' }));
    });

    it('rebuilds the axis when the fit input changes', () => {
      const { stub } = render(UP, 'zero');
      fixture.componentRef.setInput('fit', 'data');
      fixture.detectChanges();

      expect(stub.options.scales.y.min).toBe(12000);
      expect(stub.data.datasets).toHaveLength(1);
    });
  });

  describe('colours and tooltip', () => {
    it('draws the line in the text colour over the soft accent fill', () => {
      const { stub } = render();

      expect(stub.data.datasets[0]).toMatchObject({ borderColor: '#101010', backgroundColor: '#202020' });
    });

    it('drops the $0 line from the tooltip and reads the point as date and signed amount', () => {
      const { stub } = render();
      const tooltip = stub.options.plugins.tooltip;
      const item = { datasetIndex: 0, dataIndex: 3, parsed: { x: LAST, y: 2000 } };

      expect(tooltip.filter({ datasetIndex: 1 })).toBe(false);
      expect(tooltip.filter({ datasetIndex: 0 })).toBe(true);
      expect(tooltip.displayColors).toBe(false);
      expect(tooltip.callbacks.title([item])).toBe('2026/11/25');
      expect(tooltip.callbacks.label(item)).toBe('累計損益 +$2,000');
    });

    it('positions the tooltip on the line point even when the $0 point at the same x is active', () => {
      const { stub } = render();
      const point = (x: number, y: number) => ({ x, y, tooltipPosition: () => ({ x, y }), hasValue: () => true });
      const active = [
        { datasetIndex: 1, index: 1, element: point(300, 120) },
        { datasetIndex: 0, index: 3, element: point(300, 20) },
      ];

      expect(stub.options.plugins.tooltip.position).toBe('cumulativeLine');
      expect((Tooltip.positioners as any).cumulativeLine).toBe(cumulativeLinePositioner);
      expect(cumulativeLinePositioner.call({} as any, active as any, { x: 280, y: 90 })).toEqual({ x: 300, y: 20 });
      expect(cumulativeLinePositioner.call({} as any, [active[0]] as any, { x: 280, y: 90 })).toBe(false);
      expect(cumulativeLinePositioner.call({} as any, [], { x: 280, y: 90 })).toBe(false);
    });

    it('rebuilds line colours when the theme switches', () => {
      const { stub, chart } = render();
      root.style.setProperty('--app-text', ' #303030');

      TestBed.inject(AppearanceService).dark$.next(true);
      fixture.detectChanges();

      expect(stub.data.datasets[0].borderColor).toBe('#303030');
      expect(chart.update).toHaveBeenLastCalledWith('none');
    });
  });

  describe('keyboard', () => {
    const at = (index: number) => [{ datasetIndex: 0, index }];

    it('makes the wrapper a focusable image labelled with the summary', () => {
      const { wrapper } = render();

      expect(wrapper.getAttribute('tabindex')).toBe('0');
      expect(wrapper.getAttribute('role')).toBe('img');
      expect(wrapper.getAttribute('aria-label')).toBe(cumulativeAria(POINTS));
      expect(wrapper.getAttribute('aria-label')).toBe('累計損益走勢，2024/08 到 11/25，最低 −$1,000，最新 +$2,000，使用左右鍵檢視各點');
    });

    it('shows the latest point on focus, moves and clamps with the arrow keys, clears on blur', () => {
      const { chart, wrapper, live } = render();

      wrapper.dispatchEvent(new FocusEvent('focus'));
      fixture.detectChanges();
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(3));
      expect(chart.tooltip.setActiveElements).toHaveBeenLastCalledWith(at(3), { x: 40, y: 41 });
      expect(chart.update).toHaveBeenLastCalledWith('none');
      expect(live()).toBe('2026/11/25 · 累計損益 +$2,000');

      const focusCalls = chart.setActiveElements.mock.calls.length;
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
      expect(chart.setActiveElements).toHaveBeenCalledTimes(focusCalls);
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(3));

      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
      fixture.detectChanges();
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(2));
      expect(chart.tooltip.setActiveElements).toHaveBeenLastCalledWith(at(2), { x: 30, y: 31 });
      expect(live()).toBe('2026/11/20 · 累計損益 +$1,500');

      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
      fixture.detectChanges();
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(0));
      expect(live()).toBe('2024/08/31 · 累計損益 $0');

      const firstCalls = chart.setActiveElements.mock.calls.length;
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
      expect(chart.setActiveElements).toHaveBeenCalledTimes(firstCalls);
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(0));

      chart.update.mockClear();
      wrapper.dispatchEvent(new FocusEvent('blur'));
      fixture.detectChanges();
      expect(chart.setActiveElements).toHaveBeenLastCalledWith([]);
      expect(chart.tooltip.setActiveElements).toHaveBeenLastCalledWith([], { x: 0, y: 0 });
      expect(chart.update).toHaveBeenCalledWith('none');
      expect(live()).toBe('');
    });

    it('continues from the point the pointer last activated, ignoring the $0 line', () => {
      const { chart, wrapper } = render();
      wrapper.dispatchEvent(new FocusEvent('focus'));

      chart.tooltip.getActiveElements.mockReturnValue([{ datasetIndex: 1, index: 0 }, { datasetIndex: 0, index: 1 }]);
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(2));

      chart.tooltip.getActiveElements.mockReturnValue([{ datasetIndex: 1, index: 1 }]);
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(1));
    });

    it('starts again from the latest point after the points change', () => {
      const { chart, wrapper } = render();
      wrapper.dispatchEvent(new FocusEvent('focus'));
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));
      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(1));

      fixture.componentRef.setInput('points', POINTS.slice(1));
      fixture.detectChanges();
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }));

      expect(chart.setActiveElements).toHaveBeenLastCalledWith(at(1));
    });

    it('ignores other keys', () => {
      const { chart, wrapper } = render();
      wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp' }));

      expect(chart.setActiveElements).not.toHaveBeenCalled();
    });
  });

  describe('stylesheet', () => {
    const css = readFileSync(
      join(process.cwd(), 'src/app/components/portfolio/futures-detail/cumulative/cumulative-chart.scss'),
      'utf8',
    ).replace(/\/\*[\s\S]*?\*\//g, '').replace(/\s+/g, ' ');

    it('is 150px high on a phone and 220px from the page breakpoint up', () => {
      expect(css).toMatch(/\.cumulative-chart \{[^}]*height: 150px;/);
      expect(css).toMatch(/\.cumulative-chart \{[^}]*position: relative;/);
      expect(css).toMatch(/@media \(min-width: 760px\) \{ height: 220px; \}/);
    });

    it('lets a flex or grid parent shrink the chart (the 淨值走勢 recipe)', () => {
      expect(css).toMatch(/p-chart \{ inset: 0; position: absolute !important; \}/);
      expect(css).toMatch(/canvas \{ height: 100% !important; width: 100% !important; \}/);
    });
  });
});
