import { HttpErrorResponse } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, OnDestroy, OnInit, computed, inject, signal } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Subscription } from 'rxjs';

import { FuturesDay, FuturesDeposit, FuturesDetail, FuturesFill } from '../../../models/portfolio.model';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { PortfolioService } from '../../../services/portfolio.service';
import { FUTURES_CARD_FRAGMENT } from '../../notifications/sources/sinopac-futures';
import { PageHeaderComponent } from '../../shell/page-header/page-header';
import { BannerComponent } from '../../ui/banner/banner';
import { BentoComponent } from '../../ui/bento/bento';
import { Amount, displayedSign, formatMoney } from '../../ui/format';

const MONTH_KEY = /^\d{4}-(0[1-9]|1[0-2])$/;

type LoadState = 'loading' | 'ready' | 'no-months' | 'not-found' | 'error';

interface SummaryTile {
  label: string;
  key: string;
  value: string;
  /** Trend sign for the up/down colour; 0 for tiles that are not profit or loss. */
  sign: -1 | 0 | 1;
}

/**
 * 期貨明細: one month of the 永豐期貨 statements (summary, per-day fills with their closing links, the open
 * positions). The month is the `month` query param, else the newest one; the stepper keeps the URL in step.
 */
@Component({
  selector: 'app-portfolio-futures-detail',
  imports: [PageHeaderComponent, BentoComponent, BannerComponent, RouterLink],
  templateUrl: './futures-detail.html',
  styleUrl: './futures-detail.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class PortfolioFuturesDetailComponent implements OnInit, OnDestroy {
  private readonly portfolio = inject(PortfolioService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly layoutMode = inject(LayoutModeService);
  private monthsSub?: Subscription;
  private detailSub?: Subscription;

  protected readonly isPhone = computed(() => this.layoutMode.mode() === 'phone');
  /** The import page's 永豐期貨對帳單 card (it scrolls into view and is outlined once). */
  protected readonly importCard = FUTURES_CARD_FRAGMENT;
  protected readonly state = signal<LoadState>('loading');
  protected readonly monthsFailed = signal(false);
  protected readonly months = signal<string[]>([]);
  protected readonly selected = signal<string | null>(null);
  protected readonly detail = signal<FuturesDetail | null>(null);
  private readonly expanded = signal<ReadonlySet<string>>(new Set());

  /**
   * The stepper's ‹: the nearest listed month older than the shown one (the shown month need not be listed, e.g. a
   * `?month=` with no statement). Month keys are `YYYY-MM`, so string order is date order.
   */
  protected readonly olderMonth = computed<string | null>(() => {
    const at = this.selected();
    if (at === null) return null;
    return this.months().reduce<string | null>((best, m) => (m < at && (best === null || m > best) ? m : best), null);
  });

  /** The stepper's ›: the nearest listed month newer than the shown one. */
  protected readonly newerMonth = computed<string | null>(() => {
    const at = this.selected();
    if (at === null) return null;
    return this.months().reduce<string | null>((best, m) => (m > at && (best === null || m < best) ? m : best), null);
  });

  protected readonly summaryTiles = computed<SummaryTile[]>(() => {
    const s = this.detail()?.summary;
    if (!s) return [];
    // Only 期貨平倉損益 takes the gain/loss colour; 權利金收支 and 出入金 are signed, 手續費＋期交稅 is a plain cost.
    const tile = (label: string, key: string, value: string, signed: boolean, coloured = false): SummaryTile => ({
      label,
      key,
      value: this.money(value, signed),
      sign: coloured ? this.sign(value) : 0,
    });
    return [
      tile('期貨平倉損益', 'realized', s.futures_realized, true, true),
      tile('權利金收支', 'premium', s.premium_net, true),
      tile('手續費＋期交稅', 'fees', s.fees_and_tax, false),
      tile('出入金', 'deposits', s.deposits_net, true),
    ];
  });

  ngOnInit(): void {
    this.loadMonths();
  }

  /** 重試 on the months banner: the page starts over (months, then the wanted or newest month). */
  protected retryMonths(): void {
    this.monthsFailed.set(false);
    this.state.set('loading');
    this.loadMonths();
  }

  /** 重試 on a month's banner: the same month again. */
  protected retryDetail(): void {
    const month = this.selected();
    if (month !== null) this.loadDetail(month);
  }

  private loadMonths(): void {
    this.monthsSub?.unsubscribe();
    this.monthsSub = this.portfolio.getFuturesMonths().subscribe({
      next: ({ months }) => {
        this.months.set(months);
        if (months.length === 0) {
          this.state.set('no-months');
          return;
        }
        const wanted = this.route.snapshot.queryParamMap.get('month');
        this.loadDetail(wanted !== null && MONTH_KEY.test(wanted) ? wanted : months[0]);
      },
      error: () => {
        this.monthsFailed.set(true);
        this.state.set('error');
      },
    });
  }

  ngOnDestroy(): void {
    this.monthsSub?.unsubscribe();
    this.detailSub?.unsubscribe();
  }

  protected pick(month: string | null): void {
    if (month === null || month === this.selected()) return;
    void this.router.navigate([], { relativeTo: this.route, queryParams: { month }, replaceUrl: true });
    this.loadDetail(month);
  }

  private loadDetail(month: string): void {
    this.detailSub?.unsubscribe();
    this.selected.set(month);
    this.state.set('loading');
    this.expanded.set(new Set());
    this.detailSub = this.portfolio.getFuturesDetail(month).subscribe({
      next: detail => {
        this.detail.set(detail);
        this.state.set('ready');
      },
      error: (err: unknown) => {
        this.detail.set(null);
        this.state.set(err instanceof HttpErrorResponse && err.status === 404 ? 'not-found' : 'error');
      },
    });
  }

  protected monthLabel(key: string): string {
    return `${key.slice(0, 4)} 年 ${Number(key.slice(5, 7))} 月`;
  }

  protected md(date: string): string {
    return `${date.slice(5, 7)}/${date.slice(8, 10)}`;
  }

  protected money(value: Amount, change = false): string {
    return formatMoney(value, { sign: change ? 'change' : undefined });
  }

  protected sign(value: Amount): -1 | 0 | 1 {
    return displayedSign(value, formatMoney(value));
  }

  /** A futures opening fill (新買 / 新賣) realizes nothing: no 平倉損益 label and a dash instead of $0. */
  protected isFuturesOpening(fill: FuturesFill): boolean {
    return fill.kind === 'future' && (fill.action === '新買' || fill.action === '新賣');
  }

  protected pnlLabel(fill: FuturesFill): string {
    return fill.kind === 'option' ? '權利金' : '平倉損益';
  }

  protected strikeText(fill: { strike: string | null }): string {
    return fill.strike ?? '—';
  }

  protected rightText(fill: { right: 'Call' | 'Put' | null }): string {
    return fill.right ?? '—';
  }

  protected depositLabel(d: FuturesDeposit): string {
    return d.direction === 'in' ? '入金' : '出金';
  }

  protected fillKey(day: FuturesDay, index: number): string {
    return `${day.date}#${index}`;
  }

  protected isOpen(key: string): boolean {
    return this.expanded().has(key);
  }

  protected toggle(key: string): void {
    const next = new Set(this.expanded());
    if (!next.delete(key)) next.add(key);
    this.expanded.set(next);
  }
}
