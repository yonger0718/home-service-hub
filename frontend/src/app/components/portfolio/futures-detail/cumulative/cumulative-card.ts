import { ChangeDetectionStrategy, Component, DestroyRef, OnInit, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';

import { FuturesCumulative, FuturesCumulativePoint } from '../../../../models/portfolio.model';
import { PortfolioService } from '../../../../services/portfolio.service';
import { BannerComponent } from '../../../ui/banner/banner';
import { BentoComponent } from '../../../ui/bento/bento';
import { displayedSign, formatMoney } from '../../../ui/format';
import { SegToggleComponent, SegToggleOption } from '../../../ui/seg-toggle/seg-toggle';
import { FuturesCumulativeChartComponent } from './cumulative-chart';
import { CumulativeRange, cutRange } from './cumulative-math';

type LoadState = 'loading' | 'ready' | 'error';

const RANGES: readonly CumulativeRange[] = ['3M', '1Y', 'ALL'];

/**
 * The 累計損益 card on 期貨明細 (spec D1): loads the series itself, shows the latest point at the top right (it does
 * not follow the range), the chart for the chosen range, the 缺月 line, and the 3M / 1Y / 全部 buttons last. While
 * loading it is an empty shell of the same height (aria-busy), so the stepper below does not move when the data
 * arrives. Renders nothing when there are no statements (`start` null: the page has its own empty state); a load
 * failure is a banner with 重試 inside the card, the rest of the page is unaffected.
 */
@Component({
  selector: 'app-futures-cumulative-card',
  imports: [BentoComponent, BannerComponent, SegToggleComponent, FuturesCumulativeChartComponent],
  templateUrl: './cumulative-card.html',
  styleUrl: './cumulative-card.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class FuturesCumulativeCardComponent implements OnInit {
  private readonly portfolio = inject(PortfolioService);
  private readonly destroyRef = inject(DestroyRef);

  readonly state = signal<LoadState>('loading');
  readonly data = signal<FuturesCumulative | null>(null);
  readonly range = signal<CumulativeRange>('ALL');
  /**
   * The points handed to the chart. A computed, so the array reference changes only with the data or the range: the
   * chart rebuilds Chart.js (and drops keyboard focus) on every new reference.
   */
  readonly shown = computed<FuturesCumulativePoint[]>(() => cutRange(this.data()?.points ?? [], this.range()));

  /** The top-right value: always the latest point, whatever the range; null → 「—」 without 到 MM/DD. */
  protected readonly headline = computed(() => {
    const latest = this.data()?.latest;
    if (!latest) return null;
    const text = formatMoney(latest.pnl, { sign: 'change' });
    return { text, sign: displayedSign(latest.pnl, text), asOf: `${latest.date.slice(5, 7)}/${latest.date.slice(8, 10)}` };
  });

  protected readonly rangeOptions: SegToggleOption[] = [
    { value: '3M', label: '3M' },
    { value: '1Y', label: '1Y' },
    { value: 'ALL', label: '全部' },
  ];

  /** 重試 in flight: the banner stays (its button disabled) until the answer, so the card does not blink away. */
  protected readonly retrying = signal(false);

  ngOnInit(): void {
    this.load();
  }

  protected retry(): void {
    if (this.retrying()) return;
    this.retrying.set(true);
    this.load();
  }

  protected pickRange(value: string): void {
    const range = RANGES.find(r => r === value);
    if (range) this.range.set(range);
  }

  /** `YYYY-MM` as `YYYY/MM`. */
  protected ym(month: string): string {
    return month.slice(0, 7).replace('-', '/');
  }

  private load(): void {
    this.portfolio
      .getFuturesCumulative()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: data => {
          this.data.set(data);
          this.state.set('ready');
          this.retrying.set(false);
        },
        error: () => {
          this.state.set('error');
          this.retrying.set(false);
        },
      });
  }
}
