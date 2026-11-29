import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  ViewChild,
  computed,
  inject,
  input,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ActiveElement, ChartType, Point, Tooltip, TooltipPositionerFunction } from 'chart.js';
import { ChartModule, UIChart } from 'primeng/chart';

import { FuturesCumulativePoint } from '../../../../models/portfolio.model';
import { AppearanceService } from '../../../../services/appearance.service';
import { formatMoney } from '../../../ui/format';
import { hoverGuidePlugin } from '../../dashboard/chart-guide.plugin';
import { CumulativeAxis, cumulativeAria, dayLabel, dayNumber, fitAxis } from './cumulative-math';

declare module 'chart.js' {
  interface TooltipPositionerMap {
    cumulativeLine: TooltipPositionerFunction<ChartType>;
  }
}

/**
 * Tooltip anchor on the line's own point. With `mode: 'nearest', axis: 'x'` the $0 dataset's point at the same x
 * (the first and last day) joins the active elements, and the built-in 'average' positioner would put the tooltip
 * halfway between the line and $0. False (no position) when no line point is active, as the built-ins do.
 */
export const cumulativeLinePositioner: TooltipPositionerFunction<ChartType> = function (
  items: readonly ActiveElement[],
  _eventPosition: Point,
) {
  const own = items.find(item => item.datasetIndex === 0)?.element;
  if (!own) return false;
  const { x, y } = own.tooltipPosition(false);
  return { x, y };
};

// Chart.js 4's documented extension point: `Tooltip.positioners` is the one map every chart's tooltip reads, and
// PrimeNG's `chart.js/auto` re-exports the same module, so assigning it once here covers every instance.
Tooltip.positioners.cumulativeLine = cumulativeLinePositioner;

/** Radius of the latest-point dot, plus its ring, in px: the layout padding keeps it inside the canvas. */
const LATEST_DOT = { radius: 4, ring: 2 };
const EDGE_PADDING = LATEST_DOT.radius + LATEST_DOT.ring;
/** Room above the plot for the 「$0」 label (lifted 8px above the zero line, 11px text) when the zero line is at the top. */
const ZERO_LABEL_TOP = 18;
/**
 * Two-label mode ($0 outside the axis): the top amount sits in a band of this height above the plot (the layout's top
 * padding), the bottom amount in a band of the same height below it, between the plot and the date labels.
 */
const LABEL_BAND = 18;

/** Tick text of the two-label scales: the amount with its sign. */
const signedMoney = (value: number | string): string => formatMoney(Number(value), { sign: 'change' });

/**
 * The 累計損益 line (spec D1, builder's call 7): the 淨值走勢 chart approach on a true time axis. x = day number on a
 * `linear` scale (no date adapter is installed), points only on statement dates joined by straight lines, a dashed
 * $0 line as a second two-point dataset that the tooltip and the keys skip. Needs at least 2 points; the card
 * renders its own text below that.
 */
@Component({
  selector: 'app-futures-cumulative-chart',
  imports: [ChartModule],
  templateUrl: './cumulative-chart.html',
  styleUrl: './cumulative-chart.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class FuturesCumulativeChartComponent {
  private readonly appearance = inject(AppearanceService);
  private readonly cdr = inject(ChangeDetectorRef);

  readonly points = input.required<FuturesCumulativePoint[]>();
  /** 'zero': the y axis always includes $0 (全部). 'data': it hugs the points (3M / 1Y); $0 only when inside. */
  readonly fit = input<'zero' | 'data'>('zero');
  /** The fitted axis, null for fit 'zero' or no points. */
  private readonly axis = computed<CumulativeAxis | null>(() => {
    const points = this.points();
    if (this.fit() !== 'data' || points.length === 0) return null;
    return fitAxis(points.map(point => Number(point.pnl)));
  });

  @ViewChild('cumulativeChart') cumulativeChart?: UIChart;

  /** Bumped on every theme switch so data and options read the colour tokens again. */
  private readonly theme = signal(0);
  readonly chartData = computed(() => {
    this.theme();
    return this.buildData(this.points(), this.axis());
  });
  readonly chartOptions = computed(() => {
    this.theme();
    return this.buildOptions(this.points(), this.axis());
  });
  readonly chartPlugins = [hoverGuidePlugin];
  readonly ariaLabel = computed(() => cumulativeAria(this.points()));

  /** Live-region text for the focused point; the chart itself is a canvas behind role="img". */
  readonly focusedPointText = signal('');
  /** Point shown while the chart has keyboard focus, tied to the series it indexes; null when none. */
  private focused: { points: FuturesCumulativePoint[]; index: number } | null = null;

  constructor() {
    this.appearance.dark$.pipe(takeUntilDestroyed()).subscribe(() => this.refreshChartTheme());
  }

  onChartFocus(): void {
    this.showChartPoint(this.points().length - 1);
  }

  onChartKeydown(event: KeyboardEvent): void {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const points = this.points();
    const last = points.length - 1;
    // The pointer may have moved the tooltip since the last key press: continue from what is shown (line only).
    const active = this.cumulativeChart?.chart?.tooltip?.getActiveElements?.() as { datasetIndex: number; index: number }[] | undefined;
    const hovered = active?.find(element => element.datasetIndex === 0)?.index;
    const current = this.focused?.points === points ? this.focused.index : last;
    const from = hovered ?? current;
    const step = event.key === 'ArrowLeft' ? -1 : 1;
    const target = Math.min(last, Math.max(0, from + step));
    // Clamped at an end that is already shown and announced: nothing to redraw.
    if (target === from && this.focused?.points === points && this.focused.index === from) return;
    this.showChartPoint(target);
  }

  onChartBlur(): void {
    this.focused = null;
    this.focusedPointText.set('');
    const chart = this.cumulativeChart?.chart;
    if (!chart) return;
    chart.setActiveElements([]);
    chart.tooltip?.setActiveElements([], { x: 0, y: 0 });
    chart.update('none');
  }

  private showChartPoint(index: number): void {
    const chart = this.cumulativeChart?.chart;
    const points = this.points();
    const point = points[index];
    if (!chart || !point) return;
    this.focused = { points, index };
    const active = [{ datasetIndex: 0, index }];
    const element = chart.getDatasetMeta?.(0)?.data?.[index];
    chart.setActiveElements(active);
    chart.tooltip?.setActiveElements(active, { x: element?.x ?? 0, y: element?.y ?? 0 });
    chart.update('none');
    this.focusedPointText.set(`${dayLabel(dayNumber(point.date))} · ${this.pnlText(point.pnl)}`);
  }

  private refreshChartTheme(): void {
    this.theme.update(n => n + 1);
    // OnPush: the subscription runs outside the input-binding cycle, so markForCheck() makes the new data/options
    // reach <p-chart>'s setter (which reinits Chart.js with the new colours) instead of only redrawing the old ones.
    this.cdr.markForCheck();
    this.cumulativeChart?.chart?.update?.('none');
  }

  private buildData(points: FuturesCumulativePoint[], axis: CumulativeAxis | null): any {
    const line = this.cssVar('--app-text');
    const fill = this.cssVar('--app-accent-soft');
    const muted = this.cssVar('--app-text-muted');
    const surface = this.cssVar('--app-surface');
    const data = points.map(point => ({ x: dayNumber(point.date), y: Number(point.pnl) }));
    const [first, last] = [data[0]?.x ?? 0, data[data.length - 1]?.x ?? 0];
    // Only the latest point carries a dot (radius 4, ringed in the card surface); the others show on hover only.
    const isLatest = (index: number) => index === data.length - 1;
    const borderWidth = data.map((_, i) => (isLatest(i) ? LATEST_DOT.ring : 1));
    const borderColor = data.map((_, i) => (isLatest(i) ? surface : line));
    const showZero = !axis || axis.zero;
    const lineSet = {
      label: '累計損益',
      data,
      borderColor: line,
      backgroundColor: fill,
      pointBackgroundColor: line,
      pointBorderColor: borderColor,
      pointBorderWidth: borderWidth,
      pointHoverBackgroundColor: line,
      pointHoverBorderColor: borderColor,
      pointHoverBorderWidth: borderWidth,
      borderWidth: 2,
      tension: 0,
      fill: showZero ? 'origin' : 'start',
      pointRadius: data.map((_, i) => (isLatest(i) ? LATEST_DOT.radius : 0)),
      pointHoverRadius: 4,
      // The dot sits on the plot's right edge; layout padding gives it room, this stops the area clip cutting it.
      clip: false,
    };
    const zero = {
      label: '$0',
      data: [{ x: first, y: 0 }, { x: last, y: 0 }],
      borderColor: muted,
      borderWidth: 1,
      borderDash: [4, 4],
      // With round-unit axes an end is often exactly 0: the line then sits on the plot edge and would lose half its stroke.
      clip: false,
      tension: 0,
      fill: false,
      pointRadius: 0,
      pointHoverRadius: 0,
      pointHitRadius: 0,
    };
    return { datasets: showZero ? [lineSet, zero] : [lineSet] };
  }

  private buildOptions(points: FuturesCumulativePoint[], axis: CumulativeAxis | null): any {
    const muted = this.cssVar('--app-text-muted');
    const first = points.length ? dayNumber(points[0].date) : 0;
    const last = points.length ? dayNumber(points[points.length - 1].date) : 0;
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      layout: { padding: { top: Math.max(EDGE_PADDING, ZERO_LABEL_TOP, LABEL_BAND), right: EDGE_PADDING, left: EDGE_PADDING } },
      // Not 'index': the two-point $0 dataset would line up with the line's first two points by index.
      interaction: { mode: 'nearest', axis: 'x', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          position: 'cumulativeLine',
          displayColors: false,
          filter: (item: { datasetIndex: number }) => item.datasetIndex === 0,
          callbacks: {
            title: (items: { parsed: { x: number } }[]) => (items[0] ? dayLabel(items[0].parsed.x) : ''),
            label: (item: { parsed: { y: number } }) => this.pnlText(item.parsed?.y),
          },
        },
      },
      scales: {
        x: {
          type: 'linear',
          min: first,
          max: last,
          // No axis line, grid or tick marks: only the two date labels (the draft has no baseline under the plot).
          // Two-label mode: the bottom amount sits in a LABEL_BAND-high band between the plot and the date labels. The
          // band is the tick length, not `ticks.padding`: Chart.js adds the tick-mark length once to the axis height
          // and puts the labels below it (no mark is drawn, `display` is false), whereas `ticks.padding` counts twice
          // in the height and also insets the plot sideways.
          grid: axis && !axis.zero ? { display: false, drawTicks: true, tickLength: LABEL_BAND } : { display: false, drawTicks: false },
          border: { display: false },
          // Only the first and last date are labelled (D1).
          afterBuildTicks: (scale: { min: number; max: number; ticks: { value: number }[] }) => {
            scale.ticks = [{ value: scale.min }, { value: scale.max }];
          },
          ticks: {
            color: muted,
            font: { size: 11 },
            autoSkip: false,
            maxRotation: 0,
            align: 'inner',
            callback: (value: number | string) => dayLabel(Number(value)),
          },
        },
        y: axis ? this.fittedY(axis, muted) : this.zeroY(muted),
        ...(axis && !axis.zero ? { yLow: this.bottomY(axis, muted) } : {}),
      },
    };
  }

  /** The parts all three y-axis variants share: no grid, border or tick marks, and the 「$0」-style label. */
  private baseY(muted: string): any {
    return {
      grid: { display: false, drawTicks: false },
      border: { display: false },
      ticks: { color: muted, font: { size: 11 }, mirror: true, padding: 0, labelOffset: -8 },
    };
  }

  /** Only 「$0」, inside the plot just above the dashed line (the draft); no grid, so the y axis takes no width. */
  private zeroY(muted: string): any {
    const base = this.baseY(muted);
    return {
      ...base,
      afterBuildTicks: (scale: { ticks: { value: number }[] }) => {
        scale.ticks = [{ value: 0 }];
      },
      ticks: { ...base.ticks, callback: (value: number | string) => formatMoney(Number(value)) },
    };
  }

  /**
   * Axis hugging the data. $0 inside it: as {@link zeroY}. Outside: the top of the axis, signed, in the 「$0」 label's
   * style, in the band above the plot (the bottom amount is on {@link bottomY}); no backdrop, the line never reaches
   * either band.
   */
  private fittedY(axis: CumulativeAxis, muted: string): any {
    if (axis.zero) return { ...this.zeroY(muted), min: axis.min, max: axis.max };
    const base = this.baseY(muted);
    return {
      ...base,
      min: axis.min,
      max: axis.max,
      afterBuildTicks: (scale: { ticks: { value: number }[] }) => {
        scale.ticks = [{ value: axis.max }];
      },
      ticks: { ...base.ticks, callback: signedMoney },
    };
  }

  /**
   * Two-label mode only: a second, invisible scale over the same range whose one tick (the axis minimum) is pushed
   * down into the band under the plot. `labelOffset` is one number per scale, so the bottom label needs its own scale.
   */
  private bottomY(axis: CumulativeAxis, muted: string): any {
    const base = this.baseY(muted);
    return {
      ...base,
      position: 'left',
      min: axis.min,
      max: axis.max,
      afterBuildTicks: (scale: { ticks: { value: number }[] }) => {
        scale.ticks = [{ value: axis.min }];
      },
      ticks: {
        ...base.ticks,
        labelOffset: LABEL_BAND / 2,
        callback: signedMoney,
      },
    };
  }

  private pnlText(value: string | number | undefined): string {
    return `累計損益 ${formatMoney(value, { sign: 'change' })}`;
  }

  private cssVar(name: string): string {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }
}
