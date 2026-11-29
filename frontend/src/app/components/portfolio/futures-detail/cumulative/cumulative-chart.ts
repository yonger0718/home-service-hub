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
import { ChartModule, UIChart } from 'primeng/chart';

import { FuturesCumulativePoint } from '../../../../models/portfolio.model';
import { AppearanceService } from '../../../../services/appearance.service';
import { formatMoney } from '../../../ui/format';
import { hoverGuidePlugin } from '../../dashboard/chart-guide.plugin';
import { cumulativeAria, dayLabel, dayNumber } from './cumulative-math';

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

  @ViewChild('cumulativeChart') cumulativeChart?: UIChart;

  /** Bumped on every theme switch so data and options read the colour tokens again. */
  private readonly theme = signal(0);
  readonly chartData = computed(() => {
    this.theme();
    return this.buildData(this.points());
  });
  readonly chartOptions = computed(() => {
    this.theme();
    return this.buildOptions(this.points());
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
    const step = event.key === 'ArrowLeft' ? -1 : 1;
    this.showChartPoint(Math.min(last, Math.max(0, (hovered ?? current) + step)));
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

  private buildData(points: FuturesCumulativePoint[]): any {
    const line = this.cssVar('--app-text');
    const fill = this.cssVar('--app-accent-soft');
    const muted = this.cssVar('--app-text-muted');
    const data = points.map(point => ({ x: dayNumber(point.date), y: Number(point.pnl) }));
    const [first, last] = [data[0]?.x ?? 0, data[data.length - 1]?.x ?? 0];
    return {
      datasets: [
        {
          label: '累計損益',
          data,
          borderColor: line,
          backgroundColor: fill,
          pointBackgroundColor: line,
          pointBorderColor: line,
          pointHoverBackgroundColor: line,
          pointHoverBorderColor: line,
          borderWidth: 2,
          tension: 0,
          fill: 'origin',
          pointRadius: 0,
          pointHoverRadius: 4,
        },
        {
          label: '$0',
          data: [{ x: first, y: 0 }, { x: last, y: 0 }],
          borderColor: muted,
          borderWidth: 1,
          borderDash: [4, 4],
          tension: 0,
          fill: false,
          pointRadius: 0,
          pointHoverRadius: 0,
          pointHitRadius: 0,
        },
      ],
    };
  }

  private buildOptions(points: FuturesCumulativePoint[]): any {
    const muted = this.cssVar('--app-text-muted');
    const grid = this.cssVar('--app-border');
    const first = points.length ? dayNumber(points[0].date) : 0;
    const last = points.length ? dayNumber(points[points.length - 1].date) : 0;
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      // Not 'index': the two-point $0 dataset would line up with the line's first two points by index.
      interaction: { mode: 'nearest', axis: 'x', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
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
          grid: { display: false },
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
        y: {
          grid: { color: grid },
          ticks: {
            color: muted,
            font: { size: 11 },
            callback: (value: number | string) => formatMoney(Number(value)),
          },
        },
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
