import { HttpErrorResponse } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, ElementRef, Injector, OnDestroy, OnInit, afterNextRender, computed, inject, signal } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Subscription } from 'rxjs';

import { FuturesClose, FuturesDay, FuturesDeposit, FuturesDetail, FuturesDetailSummary, FuturesFill } from '../../../models/portfolio.model';
import { LayoutModeService } from '../../../services/layout-mode.service';
import { PortfolioService } from '../../../services/portfolio.service';
import { FUTURES_CARD_FRAGMENT } from '../../notifications/sources/sinopac-futures';
import { PageHeaderComponent } from '../../shell/page-header/page-header';
import { BannerComponent } from '../../ui/banner/banner';
import { BentoComponent } from '../../ui/bento/bento';
import { Amount, displayedSign, formatMoney } from '../../ui/format';
import { FuturesCumulativeCardComponent } from './cumulative/cumulative-card';

const MONTH_KEY = /^\d{4}-(0[1-9]|1[0-2])$/;

type LoadState = 'loading' | 'ready' | 'no-months' | 'not-found' | 'error';

/** Weekday text by `Date#getUTCDay()` (0 = Sunday); a fixed table, not locale APIs. */
const WEEKDAYS = ['週日', '週一', '週二', '週三', '週四', '週五', '週六'] as const;

/** One line of a quiet-day list: 「MM/DD 週X　text　amount」 (a deposit row inside a fill day's card shows no date). */
export interface DayRow {
  /** 「MM/DD 週X」. */
  date: string;
  /** 沒有成交 / 入金 / 出金. */
  text: string;
  /** Signed amount for a deposit, '' for 沒有成交. */
  amount: string;
}

/** The days in API order: each day with fills is a card; a run of days without fills is one compact list. */
export type DayBlock = { kind: 'fills'; day: FuturesDay } | { kind: 'quiet'; rows: DayRow[] };

/** C9 fill kinds: the right-hand amount, its label, and the gain/loss sign (0 = plain text colour). */
export interface FillKind {
  label: '平倉損益' | '新倉' | '收權利金' | '付權利金';
  amount: string;
  sign: -1 | 0 | 1;
}

export interface PositionLot {
  /** Missing from an older API (see FuturesPosition.opened). */
  opened?: string;
  qty: number;
  entry_price: string;
  unrealized: string;
}

/** 留倉 lots of one contract and side (product, month, strike, right, side), in first-seen order. */
export interface PositionGroup {
  key: string;
  name: string;
  side: '買' | '賣';
  /** Sum of the lots' qty. */
  qty: number;
  /** The lots' shared 行情價 (the first lot's). */
  mark_price: string;
  /** Sum of the lots' 未平倉損益. */
  unrealized: number;
  lots: PositionLot[];
}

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
  imports: [PageHeaderComponent, BentoComponent, BannerComponent, RouterLink, FuturesCumulativeCardComponent],
  templateUrl: './futures-detail.html',
  styleUrl: './futures-detail.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class PortfolioFuturesDetailComponent implements OnInit, OnDestroy {
  private readonly portfolio = inject(PortfolioService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly layoutMode = inject(LayoutModeService);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly injector = inject(Injector);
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

  /** C11: fill days in order, consecutive days without fills merged into one list (API order kept, newest first). */
  protected readonly dayBlocks = computed<DayBlock[]>(() => {
    const blocks: DayBlock[] = [];
    for (const day of this.detail()?.days ?? []) {
      if (day.fills.length > 0) {
        blocks.push({ kind: 'fills', day });
        continue;
      }
      const rows = day.deposits.length > 0 ? this.depositRows(day) : [{ date: this.dayTitle(day.date), text: '沒有成交', amount: '' }];
      const last = blocks.at(-1);
      if (last?.kind === 'quiet') last.rows.push(...rows);
      else blocks.push({ kind: 'quiet', rows });
    }
    return blocks;
  });

  /** 留倉 grouped by contract and side; only qty and 未平倉損益 are summed. */
  protected readonly positionGroups = computed<PositionGroup[]>(() => {
    const groups = new Map<string, PositionGroup>();
    for (const p of this.detail()?.positions?.items ?? []) {
      const key = [p.product, p.month, p.strike ?? '', p.right ?? '', p.side].join('|');
      let g = groups.get(key);
      if (!g) {
        g = { key, name: this.contractName(p), side: p.side, qty: 0, mark_price: p.mark_price, unrealized: 0, lots: [] };
        groups.set(key, g);
      }
      g.qty += p.qty;
      g.unrealized += Number(p.unrealized);
      g.lots.push({ opened: p.opened, qty: p.qty, entry_price: p.entry_price, unrealized: p.unrealized });
    }
    return [...groups.values()];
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

  /**
   * The stepper's ‹ / ›: when the step lands on an end, the pressed arrow becomes disabled and would drop keyboard
   * focus, so focus moves to the month label once the view has updated.
   */
  protected step(direction: 'older' | 'newer'): void {
    const target = direction === 'older' ? this.olderMonth() : this.newerMonth();
    if (target === null) return;
    this.pick(target);
    const atEnd = (direction === 'older' ? this.olderMonth() : this.newerMonth()) === null;
    if (!atEnd) return;
    afterNextRender(
      () => this.host.nativeElement.querySelector<HTMLElement>('[data-testid="month-label"]')?.focus(),
      { injector: this.injector },
    );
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

  /** 「MM/DD 週X」. */
  protected dayTitle(date: string): string {
    const [y, m, d] = date.split('-').map(Number);
    return `${this.md(date)} ${WEEKDAYS[new Date(Date.UTC(y, m - 1, d)).getUTCDay()]}`;
  }

  /** A price as stored, with thousands separators on the integer part; the decimals are left as they are. */
  protected price(text: string): string {
    const [int, frac] = text.split('.');
    const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    return frac === undefined ? grouped : `${grouped}.${frac}`;
  }

  /** `product month`, options add `strike Call|Put`. */
  protected contractName(c: Pick<FuturesFill, 'product' | 'month' | 'strike' | 'right'>): string {
    return [c.product, c.month, c.strike, c.right].filter(part => part !== null && part !== '').join(' ');
  }

  /** The C9 table: futures 平倉 coloured 平倉損益, futures 新倉 a dash, options 收／付權利金 by sign, never coloured. */
  protected fillKind(fill: FuturesFill): FillKind {
    if (fill.kind === 'option') {
      return { label: Number(fill.pnl) < 0 ? '付權利金' : '收權利金', amount: this.money(fill.pnl, true), sign: 0 };
    }
    if (fill.action === '新買' || fill.action === '新賣') return { label: '新倉', amount: '—', sign: 0 };
    return { label: '平倉損益', amount: this.money(fill.pnl, true), sign: this.sign(fill.pnl) };
  }

  /** One expanded line per closed lot; the lot's action is the opposite of the fill's (平賣 → 新買, 平買 → 新賣). */
  protected closeLine(fill: FuturesFill, c: FuturesClose): string {
    const opening = fill.action === '平賣' || fill.action === '新賣' ? '新買' : '新賣';
    return `平掉 ${this.md(c.date)} ${opening} ${c.qty} 口 · 成交價 ${this.price(c.price)}`;
  }

  /** A day's deposits as rows: 入金 +$…, 出金 −$… (no colour). */
  protected depositRows(day: FuturesDay): DayRow[] {
    const date = this.dayTitle(day.date);
    return day.deposits.map(d => ({ date, text: this.depositLabel(d), amount: this.depositAmount(d) }));
  }

  protected depositAmount(d: FuturesDeposit): string {
    const n = Math.abs(Number(d.amount));
    return this.money(d.direction === 'in' ? n : -n, true);
  }

  protected lotText(lot: PositionLot): string {
    return `${this.lotOpened(lot)} · ${lot.qty} 口 · 成交價 ${this.price(lot.entry_price)}`;
  }

  /** 「MM/DD 新倉」, or just 「新倉」 when an older API sends no `opened`. */
  protected lotOpened(lot: PositionLot): string {
    return lot.opened ? `${this.md(lot.opened)} 新倉` : '新倉';
  }

  /** The C8 warning; an older API without `findings_count` gets the line without the count. */
  protected findingsText(s: FuturesDetailSummary): string {
    return typeof s.findings_count === 'number'
      ? `有 ${s.findings_count} 份對帳單有差異，數字可能不完整。`
      : '有對帳單有差異，數字可能不完整。';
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
