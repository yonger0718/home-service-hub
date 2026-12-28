import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, TestRequest, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { errorLoggingInterceptor } from '../../interceptors/error-logging.interceptor';
import { MATCH_MEDIA } from '../../services/layout-mode.service';
import { NavBadgeService } from '../../services/nav-badge.service';
import { NotificationCenterService } from '../../services/notification-center.service';
import { ToastService } from '../../services/toast.service';
import { makeInbox, makeInboxAccount, makeItem } from '../accounting/inbox/testing';
import { InboxOut } from '../accounting/inbox/inbox.model';
import { makeAccount, makeInstance } from '../accounting/testing/fixtures';
import { NOTIF_PRIMARY_CONTROL } from './notif-row/notif-row';
import { NotificationsComponent } from './notifications';

/**
 * The page over the REAL NotificationCenterService, BillingService, AccountingService, InboxService, StatementsService
 * and ToastService, with HttpTestingController: the write / read interleavings of the plan's Review Focus. The app's
 * error-logging interceptor (which re-sends a failed read once, never a write, #411) is installed only in its own describe
 * block.
 */

/** Saturday 2026-10-24. */
const TODAY = '2026-10-24';
/** 測試銀行卡 closes on the 5th; its statement fell due Tue 2026-10-20. */
const CARD = makeAccount({ id: 11, name: '測試銀行卡', is_credit: true, closing_day: 5, due_rule: 'fixed_day', due_value: 20 });
/** 測試房租 (definition 1), instance 7, due today: one 入帳 row, id `sched:1`. */
const RENT = makeInstance({ id: 7, definition_id: 1, definition_name: '測試房租', due_date: TODAY, rule_date: TODAY });
const API = '/api/accounting';
const RENT_ROW = 'app-notif-row[data-task-id="sched:1"]';
/** 測試月費 (definition 3), two overdue instances: one 全部入帳 row, id `sched:3`. */
const FEE = [
  makeInstance({ id: 31, definition_id: 3, definition_name: '測試月費', seq: 1, due_date: '2026-10-20', rule_date: '2026-10-20' }),
  makeInstance({ id: 32, definition_id: 3, definition_name: '測試月費', seq: 2, due_date: '2026-10-22', rule_date: '2026-10-22' }),
];
const FEE_ROW = 'app-notif-row[data-task-id="sched:3"]';

interface RoundRequests {
  accounts: TestRequest;
  counterparties: TestRequest;
  queue: TestRequest;
  inbox: TestRequest;
  latest: TestRequest;
  actions: TestRequest;
  /** The portfolio and system reads (股利 first page, 國泰 pending + latest run, recalc status): see `flushPortfolio`. */
  dividends: TestRequest;
  cathayPending: TestRequest;
  cathayRuns: TestRequest;
  futuresPending: TestRequest;
  futuresRuns: TestRequest;
  recalc: TestRequest;
  /** 自動扣繳: the reconciliation settings (the switch) and the auto-pay rows. */
  autoPaySettings: TestRequest;
  autoPayRows: TestRequest;
}

async function microtasks(): Promise<void> {
  for (let i = 0; i < 10; i++) {
    await Promise.resolve();
  }
}

describe('NotificationsComponent with the real services (入帳 interleavings)', () => {
  let http: HttpTestingController;
  let center: NotificationCenterService;
  let toasts: ToastService;
  let fixture: ComponentFixture<NotificationsComponent>;
  let root: HTMLElement;
  let quiet: { mockRestore(): void };

  const get = (url: string) => (req: { method: string; url: string }) => req.method === 'GET' && req.url === url;
  const isPost = (req: { method: string; url: string }) => req.method === 'POST' && req.url === `${API}/schedules/instances/7/post`;

  async function settle(): Promise<void> {
    TestBed.tick();
    await microtasks();
    TestBed.tick();
    await fixture?.whenStable();
  }

  /** The task-source reads of the round just started. */
  function take(): RoundRequests {
    const queue = http.expectOne(get(`${API}/schedules/instances`));
    expect(queue.request.params.get('queue')).toBe('true');
    const dividends = http.expectOne(get('/api/portfolio/dividends'));
    expect(dividends.request.params.get('limit')).toBe('100');
    expect(dividends.request.params.get('offset')).toBe('0');
    return {
      accounts: http.expectOne(get(`${API}/accounts`)),
      counterparties: http.expectOne(get(`${API}/counterparties`)),
      queue,
      inbox: http.expectOne(get(`${API}/reconciliation/inbox`)),
      latest: http.expectOne(get(`${API}/imports/latest`)),
      actions: http.expectOne(get(`${API}/reconciliation/actions`)),
      dividends,
      cathayPending: http.expectOne(get('/api/portfolio/imports/cathay-statement/pending')),
      cathayRuns: http.expectOne(get('/api/portfolio/imports/cathay-statement/runs/latest')),
      futuresPending: http.expectOne(get('/api/portfolio/imports/sinopac-futures-statement/pending')),
      futuresRuns: http.expectOne(get('/api/portfolio/imports/sinopac-futures-statement/runs/latest')),
      recalc: http.expectOne(get('/api/portfolio/imports/recalc/status')),
      autoPaySettings: http.expectOne(get(`${API}/settings/reconciliation`)),
      autoPayRows: http.expectOne(get(`${API}/reconciliation/auto-pay`)),
    };
  }

  const flushedPortfolio = new WeakSet<RoundRequests>();
  const flushedAutoPay = new WeakSet<RoundRequests>();

  /** The round's 自動扣繳 reads with the quiet answers (switch off, no row), once per round. */
  function flushAutoPay(round: RoundRequests): void {
    if (flushedAutoPay.has(round)) {
      return;
    }
    flushedAutoPay.add(round);
    round.autoPaySettings.flush({ auto_pay: { enabled: false, enabled_from: null } });
    round.autoPayRows.flush([]);
  }

  /**
   * The round's portfolio and system reads with the quiet answers (no dividend, no pending 國泰 date, a healthy run 5
   * minutes before the clock, an idle recalc chain), once per round; a superseded round's are answered too.
   */
  function flushPortfolio(round: RoundRequests): void {
    if (flushedPortfolio.has(round)) {
      return;
    }
    flushedPortfolio.add(round);
    const latest = { run_at: new Date(Date.now() - 5 * 60_000).toISOString(), result: 'ok', code: null, files_seen: 1, posted: 1 };
    round.dividends.flush({ items: [], total: 0 });
    round.cathayPending.flush({ items: [], total: 0, truncated: false });
    round.cathayRuns.flush({ latest, latest_ok: latest });
    round.futuresPending.flush({ items: [], total: 0, truncated: false });
    round.futuresRuns.flush({ latest, latest_ok: latest });
    round.recalc.flush({ state: 'idle' });
    flushAutoPay(round);
  }

  /** Answers any open card-statement reads (1,000 spent, no payment). */
  async function flushSide(): Promise<void> {
    await settle();
    for (const req of http.match(get(`${API}/accounts/11/summary`))) {
      req.flush({
        account_id: 11, currency: 'TWD', date_from: '', date_to: '', spend: '-1000.0000', income: '0', rewards: '0',
        net: '-1000.0000', end_balance: '-1000.0000', count: 1,
      });
    }
    for (const req of http.match(get(`${API}/accounts/11/entries`))) {
      req.flush({ items: [], total: 0, limit: 100, offset: 0 });
    }
    await settle();
  }

  /** Flushes every read of `round` except `skip`, with `queue` as the schedule queue, then the card reads. */
  async function flushRound(round: RoundRequests, queue: unknown[], skip: readonly (keyof RoundRequests)[] = []): Promise<void> {
    const open = (key: keyof RoundRequests) => !skip.includes(key);
    if (open('accounts')) round.accounts.flush([CARD]);
    if (open('counterparties')) round.counterparties.flush([]);
    if (open('queue')) round.queue.flush(queue);
    if (open('inbox')) round.inbox.flush(makeInbox([]));
    if (open('autoPaySettings') && open('autoPayRows')) flushAutoPay(round);
    if (open('latest')) {
      round.latest.flush('', { status: 404, statusText: 'Not Found' });
      // With the interceptor the 404 is sent once more.
      for (const again of http.match(get(`${API}/imports/latest`))) {
        again.flush('', { status: 404, statusText: 'Not Found' });
      }
    }
    if (open('actions')) round.actions.flush([]);
    flushPortfolio(round);
    await flushSide();
  }

  const rentRow = () => root.querySelector<HTMLElement>(RENT_ROW);
  const rentButton = () => rentRow()?.querySelector<HTMLButtonElement>(NOTIF_PRIMARY_CONTROL) ?? null;

  /** The 國泰 date 10/28 held, `cathay:2026-10-28`, and its 已處理 POST. */
  const HELD = {
    items: [{ trade_date: '2026-10-28', status: 'held', reason: null, since: '2026-10-28T22:50:00Z', last_at: '2026-10-28T22:50:00Z' }],
    total: 1,
    truncated: false,
  };
  const isAck = (req: { method: string; url: string }) =>
    req.method === 'POST' && req.url === '/api/portfolio/imports/cathay-statement/days/2026-10-28/ack';
  const cathayRow = () => root.querySelector<HTMLElement>('app-notif-row[data-task-id="cathay:2026-10-28"]');
  const cathayButton = () => cathayRow()?.querySelector<HTMLButtonElement>(NOTIF_PRIMARY_CONTROL) ?? null;

  /** The round's portfolio and system reads with `pending` as the 國泰 pending answer (the rest quiet). */
  function flushPortfolioWith(round: RoundRequests, pending: typeof HELD): void {
    flushedPortfolio.add(round);
    const latest = { run_at: new Date(Date.now() - 5 * 60_000).toISOString(), result: 'ok', code: null, files_seen: 1, posted: 1 };
    round.dividends.flush({ items: [], total: 0 });
    round.cathayPending.flush(pending);
    round.cathayRuns.flush({ latest, latest_ok: latest });
    round.futuresPending.flush({ items: [], total: 0, truncated: false });
    round.futuresRuns.flush({ latest, latest_ok: latest });
    round.recalc.flush({ state: 'idle' });
    flushAutoPay(round);
  }

  /** Page open at Thu 2026-10-29 07:00 Taipei (the 06:40 run ok today) with round 1 settled and 10/28 held. */
  async function openWithCathay(interceptor = false): Promise<void> {
    vi.setSystemTime(new Date('2026-10-29T07:00:00+08:00'));
    boot(interceptor);
    center.start();
    TestBed.tick();
    http.expectOne(get(`${API}/calendar/business-days`)).flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
    fixture = TestBed.createComponent(NotificationsComponent);
    fixture.autoDetectChanges();
    root = fixture.nativeElement as HTMLElement;
    const round1 = take();
    flushPortfolioWith(round1, HELD);
    await flushRound(round1, []);
    expect(center.settledRound()).toBe(1);
    expect(cathayButton()?.getAttribute('aria-label')).toBe('已處理：國泰對帳單 10/28');
    expect(cathayButton()!.disabled).toBe(false);
  }

  /** Page open after round 1 has settled with the rent row; then a window focus 31 s later starts round 2. */
  async function openThenFocus(interceptor = false): Promise<RoundRequests> {
    boot(interceptor);
    center.start(); // the shell's call
    TestBed.tick();
    http.expectOne(get(`${API}/calendar/business-days`)).flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
    fixture = TestBed.createComponent(NotificationsComponent);
    fixture.autoDetectChanges();
    root = fixture.nativeElement as HTMLElement;
    await flushRound(take(), [RENT]);
    expect(center.settledRound()).toBe(1);
    expect(rentButton()?.tagName).toBe('BUTTON');
    expect(rentButton()!.disabled).toBe(false);

    vi.setSystemTime(new Date(2026, 9, 24, 10, 0, 31));
    window.dispatchEvent(new Event('focus'));
    TestBed.tick();
    expect(center.round()).toBe(2);
    return take();
  }

  /** The app's own HTTP setup when `interceptor` (the error-logging interceptor re-sends a failed read once, never a write, #411). */
  function boot(interceptor: boolean): void {
    TestBed.configureTestingModule({
      providers: [
        interceptor ? provideHttpClient(withInterceptors([errorLoggingInterceptor])) : provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: MATCH_MEDIA,
          useValue: (q: string) =>
            ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }) as unknown as MediaQueryList,
        },
      ],
    });
    http = TestBed.inject(HttpTestingController);
    center = TestBed.inject(NotificationCenterService);
    toasts = TestBed.inject(ToastService);
  }

  beforeEach(() => {
    // Failed writes and reads log with console.error on purpose; keep the run quiet.
    quiet = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date(2026, 9, 24, 10, 0, 0));
  });

  afterEach(() => {
    try {
      http.verify();
    } finally {
      // A failed test must not leave the module instantiated for the next one.
      TestBed.resetTestingModule();
      vi.useRealTimers();
      quiet.mockRestore();
    }
  });

  it("the reviewer's interleaving: old queue GET in flight, POST commits but answers 500", async () => {
    const round2 = await openThenFocus();
    // Round 2 waits on its queue GET (A) only.
    await flushRound(round2, [], ['queue']);
    const a = round2.queue;
    expect(center.settledRound()).toBe(1);

    rentButton()!.click();
    await settle();
    const post = http.expectOne(isPost);
    expect(rentButton()!.disabled).toBe(true);
    // The server committed, then the answer was lost as a 500.
    post.flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
    await settle();
    expect(toasts.current()).toEqual(
      expect.objectContaining({ kind: 'error', text: '測試房租 入帳失敗', action: expect.objectContaining({ label: '重試' }) }),
    );
    // The failure re-reads at once: round 3 supersedes round 2.
    expect(center.round()).toBe(3);
    const round3 = take(); // B among them
    expect(rentButton()!.disabled).toBe(true);

    // A answers with the pre-write list: dropped, nothing settles, the row stays busy.
    a.flush([RENT]);
    await settle();
    expect(center.settledRound()).toBe(1);
    expect(rentRow()).not.toBeNull();
    expect(rentButton()!.disabled).toBe(true);

    // B answers without the instance (it was posted) and the rest of round 3 lands.
    await flushRound(round3, []);
    expect(center.settledRound()).toBe(3);
    expect(rentRow()).toBeNull();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'error', action: expect.objectContaining({ label: '重試' }) }));
  });

  it('重試 after the 500 that in fact committed resends instance 7; the server refuses it (409 already_posted): 此期已入帳 as done, no duplicate', async () => {
    const round2 = await openThenFocus();
    await flushRound(round2, [], ['queue']);
    rentButton()!.click();
    await settle();
    http.expectOne(isPost).flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
    await settle();
    const round3 = take();
    round2.queue.flush([RENT]);
    await flushRound(round3, []);
    expect(rentRow()).toBeNull();

    // The brief's rule: 重試 re-sends the captured instance even though the row left the list.
    toasts.runAction(toasts.current()!.id);
    await settle();
    const again = http.expectOne(isPost);
    // The server posts an instance once: a second post of 7 is refused, and no entry is written. The entry exists,
    // so it reads as done.
    again.flush({ detail: 'already_posted' }, { status: 409, statusText: 'Conflict' });
    await settle();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '測試房租：此期已入帳', action: null }));
    // That failure re-reads too (round 4); nothing else is sent.
    expect(center.round()).toBe(4);
    await flushRound(take(), []);
    http.expectNone(isPost);
    expect(rentRow()).toBeNull();
  });

  it("the same with a 200: the effect's round replaces the old GET's answer and the toast is 「已入帳：測試房租」", async () => {
    const round2 = await openThenFocus();
    await flushRound(round2, [], ['queue']);
    const a = round2.queue;

    rentButton()!.click();
    await settle();
    http.expectOne(isPost).flush({ ...RENT, status: 'posted' });
    await settle();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已入帳：測試房租' }));
    // The write bumped entriesChanged: the service's effect started round 3 (the page called nothing).
    expect(center.round()).toBe(3);
    const round3 = take();
    expect(rentButton()!.disabled).toBe(true);

    // B answers first without the instance; then A, late, with the pre-write list: it does not bring the row back.
    round3.queue.flush([]);
    await settle();
    expect(rentRow()).toBeNull();
    a.flush([RENT]);
    await settle();
    expect(rentRow()).toBeNull();
    expect(center.settledRound()).toBe(1);

    await flushRound(round3, [], ['queue']);
    expect(center.settledRound()).toBe(3);
    expect(rentRow()).toBeNull();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已入帳：測試房租' }));
    http.expectNone(isPost);
  });

  it('a 500 that did not commit: after round 3 the row is back, enabled, and 重試 posts instance 7 again', async () => {
    const round2 = await openThenFocus();
    await flushRound(round2, [], ['queue']);
    rentButton()!.click();
    await settle();
    http.expectOne(isPost).flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
    await settle();
    const round3 = take();
    round2.queue.flush([]); // even a stale answer that leaves it out is dropped
    await settle();
    expect(rentRow()).not.toBeNull();
    expect(rentButton()!.disabled).toBe(true);

    // 重試 while the re-read runs: the toast again, nothing sent.
    toasts.runAction(toasts.current()!.id);
    await settle();
    http.expectNone(isPost);
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'error', action: expect.objectContaining({ label: '重試' }) }));

    await flushRound(round3, [RENT]);
    expect(center.settledRound()).toBe(3);
    expect(rentRow()).not.toBeNull();
    expect(rentButton()!.disabled).toBe(false);

    toasts.runAction(toasts.current()!.id);
    await settle();
    const again = http.expectOne(isPost);
    expect(rentButton()!.disabled).toBe(true);
    again.flush({ ...RENT, status: 'posted' });
    await settle();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已入帳：測試房租' }));
    expect(center.round()).toBe(4);
    await flushRound(take(), []);
    expect(rentRow()).toBeNull();
  });

  it('a re-read that fails after a successful write: the row leaves (its source is dropped), the done toast stays', async () => {
    const round2 = await openThenFocus();
    await flushRound(round2, [RENT]);
    expect(center.settledRound()).toBe(2);
    rentButton()!.click();
    await settle();
    http.expectOne(isPost).flush({ ...RENT, status: 'posted' });
    await settle();
    const round3 = take();
    round3.queue.flush({ message: 'boom' }, { status: 500, statusText: 'Internal Server Error' });
    await flushRound(round3, [], ['queue']);
    expect(center.settledRound()).toBe(3);
    expect(center.failedSources()).toEqual(['schedules']);
    expect(rentRow()).toBeNull();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已入帳：測試房租' }));
  });

  it('the page destroyed mid-write: the write still completes, the toast shows without an action, the count re-reads', async () => {
    const round2 = await openThenFocus();
    await flushRound(round2, [RENT]);
    rentButton()!.click();
    await settle();
    const post = http.expectOne(isPost);
    fixture.destroy();
    post.flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
    await settle();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'error', text: '測試房租 入帳失敗', action: null }));
    expect(center.round()).toBe(3);
    await flushRound(take(), []);
    expect(center.settledRound()).toBe(3);
    expect(center.tasks().some(task => task.id === 'sched:1')).toBe(false);
  });

  describe('稍後提醒 over the real center (PR E2)', () => {
    async function openRent(): Promise<void> {
      localStorage.clear();
      boot(false);
      center.start();
      TestBed.tick();
      http.expectOne(get(`${API}/calendar/business-days`)).flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
      fixture = TestBed.createComponent(NotificationsComponent);
      fixture.autoDetectChanges();
      root = fixture.nativeElement as HTMLElement;
      await flushRound(take(), [RENT]);
      expect(rentRow()).not.toBeNull();
    }
    async function snooze(option: string): Promise<void> {
      rentRow()!.querySelector<HTMLButtonElement>('.notif-snooze .pk-trigger')!.click();
      await settle();
      document.querySelector<HTMLElement>(`.pk-option[data-value="${option}"]`)!.click();
      await settle();
    }

    afterEach(() => localStorage.clear());

    it('3 小時後: the row, the count and the badge summary drop; the line shows; at 13:00 the row is back with no new read', async () => {
      await openRent();
      const before = center.summary().total;
      await snooze('3h');
      expect(rentRow()).toBeNull();
      expect(center.summary().total).toBe(before - 1);
      expect(toasts.current()).toEqual(
        expect.objectContaining({ kind: 'done', text: '已延後到 10/24 13:00：測試房租', action: expect.objectContaining({ label: '復原' }) }),
      );
      expect(root.querySelector('.notif-snoozed')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('另有 1 件稍後提醒 · 現在顯示');
      expect(JSON.parse(localStorage.getItem('hh-notif-snooze')!)['sched:1'].until).toBe(new Date(2026, 9, 24, 13, 0).toISOString());

      vi.setSystemTime(new Date(2026, 9, 24, 12, 59));
      vi.advanceTimersByTime(1);
      await settle();
      expect(rentRow()).toBeNull();

      vi.setSystemTime(new Date(2026, 9, 24, 13, 0));
      vi.advanceTimersByTime(3 * 3_600_000);
      await settle();
      expect(rentRow()).not.toBeNull();
      expect(center.summary().total).toBe(before);
      expect(root.querySelector('.notif-snoozed')).toBeNull();
      expect(localStorage.getItem('hh-notif-snooze')).toBeNull();
    });

    it('復原 on the toast brings the row back at once', async () => {
      await openRent();
      await snooze('tomorrow');
      expect(rentRow()).toBeNull();
      toasts.runAction(toasts.current()!.id);
      await settle();
      expect(rentRow()).not.toBeNull();
      expect(localStorage.getItem('hh-notif-snooze')).toBeNull();
    });

    it('現在顯示 cancels every snooze (toast 已取消 1 件延後); 復原 hides the row again with the same end', async () => {
      await openRent();
      await snooze('monday');
      const until = JSON.parse(localStorage.getItem('hh-notif-snooze')!)['sched:1'].until;
      root.querySelector<HTMLButtonElement>('.notif-snoozed button')!.click();
      await settle();
      expect(rentRow()).not.toBeNull();
      expect(root.querySelector('.notif-snoozed')).toBeNull();
      expect(localStorage.getItem('hh-notif-snooze')).toBeNull();
      expect(toasts.current()).toEqual(
        expect.objectContaining({ kind: 'done', text: '已取消 1 件延後', action: expect.objectContaining({ label: '復原' }) }),
      );
      toasts.runAction(toasts.current()!.id);
      await settle();
      expect(rentRow()).toBeNull();
      expect(JSON.parse(localStorage.getItem('hh-notif-snooze')!)['sched:1'].until).toBe(until);
    });
  });

  it('spec 3.4: 已處理 posts the ack and the task disappears', async () => {
    await openWithCathay();
    const before = center.summary().total;
    expect(before).toBeGreaterThan(0);
    cathayButton()!.click();
    await settle();
    const post = http.expectOne(isAck);
    expect(cathayButton()!.disabled).toBe(true);
    post.flush({ trade_date: '2026-10-28', ack_status: 'held' });
    await settle();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已處理：國泰對帳單 10/28', action: null }));
    // No accounting write bumped a change signal: the round is the page's own invalidate().
    expect(center.round()).toBe(2);
    const round2 = take();
    expect(cathayRow()).not.toBeNull();
    expect(cathayButton()!.disabled).toBe(true);
    await flushRound(round2, []); // pending { items: [], total: 0, truncated: false }
    expect(center.settledRound()).toBe(2);
    expect(cathayRow()).toBeNull();
    expect(center.summary().total).toBe(before - 1);
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已處理：國泰對帳單 10/28' }));
    http.expectNone(isAck);
  });

  it('a 500 that committed, then 重試 answered 404: done toast, the row leaves, two POSTs in total (one per press)', async () => {
    await openWithCathay();
    cathayButton()!.click();
    await settle();
    // Every ack request the press put on the wire (the controller's count, not one this test keeps).
    const first = http.match(isAck);
    expect(first).toHaveLength(1);
    first[0].flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
    await settle();
    http.expectNone(isAck);
    const failure = toasts.current()!;
    expect(failure).toEqual(
      expect.objectContaining({ kind: 'error', text: '國泰對帳單 10/28 標記失敗', action: expect.objectContaining({ label: '重試' }) }),
    );
    // The failure re-reads; the ack had committed, so the date is gone.
    expect(center.round()).toBe(2);
    await flushRound(take(), []);
    expect(cathayRow()).toBeNull();

    toasts.runAction(failure.id);
    await settle();
    const second = http.match(isAck);
    expect(second).toHaveLength(1);
    second[0].flush({ detail: 'Not Found' }, { status: 404, statusText: 'Not Found' });
    await settle();
    expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '國泰對帳單 10/28：已經不需要處理', action: null }));
    expect(center.round()).toBe(3);
    await flushRound(take(), []);
    expect(cathayRow()).toBeNull();
    http.expectNone(isAck);
  });

  it('portfolio reads all fail: 無法讀取：股利、匯入、國泰對帳單 with the ledger rows and their count intact', async () => {
    boot(false);
    center.start();
    TestBed.tick();
    http.expectOne(get(`${API}/calendar/business-days`)).flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
    fixture = TestBed.createComponent(NotificationsComponent);
    fixture.autoDetectChanges();
    root = fixture.nativeElement as HTMLElement;
    await flushRound(take(), [RENT]);
    expect(center.settledRound()).toBe(1);
    const rowIds = () => Array.from(root.querySelectorAll('app-notif-row')).map(r => r.getAttribute('data-task-id'));
    const ledgerIds = rowIds();
    const total = center.summary().total;
    expect(ledgerIds).toContain('sched:1');
    expect(total).toBe(ledgerIds.length);

    center.invalidate();
    TestBed.tick();
    const round2 = take();
    flushedPortfolio.add(round2);
    const boom = { status: 500, statusText: 'Server Error' };
    round2.dividends.flush('boom', boom);
    round2.cathayPending.flush('boom', boom);
    // One source over two reads: the failed pending read cancels its sibling.
    if (!round2.cathayRuns.cancelled) {
      round2.cathayRuns.flush('boom', boom);
    }
    // 永豐期貨 answers: only the sources named above fail.
    const quiet = { run_at: new Date(Date.now() - 5 * 60_000).toISOString(), result: 'ok', code: null, files_seen: 1, posted: 1 };
    round2.futuresPending.flush({ items: [], total: 0, truncated: false });
    round2.futuresRuns.flush({ latest: quiet, latest_ok: quiet });
    round2.recalc.flush('boom', boom);
    await flushRound(round2, [RENT]);
    expect(center.settledRound()).toBe(2);
    expect(center.failedSources()).toEqual(['dividends', 'imports', 'cathay']);
    expect(root.querySelector('.notif-failed')?.textContent).toContain('無法讀取：股利、匯入、國泰對帳單');
    expect(rowIds()).toEqual(ledgerIds);
    expect(center.summary().total).toBe(total);
    expect(TestBed.inject(NavBadgeService).summary().total).toBe(total);
    expect(root.querySelector('.page-subtitle')?.textContent).toContain(`${total} 件要處理`);
  });

  describe('a truncated 國泰 pending answer (Review Focus: truncated or inconsistent pending)', () => {
    /** Page open at Thu 2026-10-29 07:00 Taipei, no card, nothing else to do, with `pending` as the 國泰 answer. */
    async function openWithPending(pending: typeof HELD, tasks = 0): Promise<void> {
      vi.setSystemTime(new Date('2026-10-29T07:00:00+08:00'));
      boot(false);
      center.start();
      TestBed.tick();
      http.expectOne(get(`${API}/calendar/business-days`)).flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
      fixture = TestBed.createComponent(NotificationsComponent);
      fixture.autoDetectChanges();
      root = fixture.nativeElement as HTMLElement;
      const round1 = take();
      flushPortfolioWith(round1, pending);
      round1.accounts.flush([]);
      await flushRound(round1, [], ['accounts']);
      expect(center.settledRound()).toBe(1);
      expect(center.summary().total).toBe(tasks);
    }
    const note = () => root.querySelector('.notif-overflow--portfolio');

    it('truncated with no items and total 0: no note, and the page may show the all-clear', async () => {
      await openWithPending({ items: [], total: 0, truncated: true });
      expect(note()).toBeNull();
      expect(root.querySelector('.notif-empty h2')?.textContent?.trim()).toBe('都處理好了');
    });

    it('#421: 5 listed dates are ONE row counted once, with 查看 to the import page card and no 已處理', async () => {
      const items = ['2026-10-22', '2026-10-23', '2026-10-26', '2026-10-27', '2026-10-28'].map(d => ({ ...HELD.items[0], trade_date: d }));
      await openWithPending({ items, total: 5, truncated: false }, 1);
      const rows = [...root.querySelectorAll('app-notif-row')];
      expect(rows.map(r => r.getAttribute('data-task-id'))).toEqual(['cathay:pending']);
      const text = rows[0].textContent?.replace(/\s+/g, ' ') ?? '';
      expect(text).toContain('國泰對帳單 · 5 天待處理');
      expect(text).toContain('10/22 – 10/28');
      expect(text).toContain('保留 5 天');
      const control = rows[0].querySelector<HTMLAnchorElement>(NOTIF_PRIMARY_CONTROL)!;
      expect(control.tagName).toBe('A');
      expect(control.getAttribute('href')).toBe('/portfolio/import#cathay');
      expect(rows[0].querySelector('app-btn.notif-primary')).toBeNull();
      expect(center.summary().total).toBe(1);
      expect(root.querySelector('.page-subtitle')?.textContent).toContain('1 件要處理');
      expect(note()).toBeNull();
    });

    it('#421: a cut list of 5 listed dates and a total of 9 is one row that says 9, with no unlisted note', async () => {
      const items = ['2026-10-22', '2026-10-23', '2026-10-26', '2026-10-27', '2026-10-28'].map(d => ({ ...HELD.items[0], trade_date: d }));
      await openWithPending({ items, total: 9, truncated: true }, 1);
      const rows = [...root.querySelectorAll('app-notif-row')];
      expect(rows.map(r => r.getAttribute('data-task-id'))).toEqual(['cathay:pending']);
      expect(rows[0].textContent?.replace(/\s+/g, ' ')).toContain('國泰對帳單 · 9 天待處理');
      expect(rows[0].textContent?.replace(/\s+/g, ' ')).toContain('10/22 起');
      expect(center.summary().total).toBe(1);
      expect(note()).toBeNull();
    });

    it('truncated with total 5 and no items: the note says 5 and the page does NOT say 都處理好了 beside it', async () => {
      await openWithPending({ items: [], total: 5, truncated: true });
      expect(note()?.textContent?.replace(/\s+/g, ' ').trim()).toBe('還有 5 天未列出，處理完上面的會接著顯示');
      expect(root.querySelector('.notif-empty')).toBeNull();
      expect(root.textContent).not.toContain('都處理好了');
    });
  });

  describe('with the app\'s error-logging interceptor (a failed write is sent once, #411)', () => {
    const posts: TestRequest[] = [];
    const takePost = () => {
      const req = http.expectOne(isPost);
      posts.push(req);
      return req;
    };

    beforeEach(() => {
      posts.length = 0;
      for (const method of ['group', 'groupEnd', 'error', 'warn', 'log'] as const) {
        vi.spyOn(console, method).mockImplementation(() => undefined);
      }
    });
    afterEach(() => vi.restoreAllMocks());

    it('POST 500 is not re-sent: one POST, 重試 offered; 重試 answered 409 already_posted (the first had committed) shows one done toast, two POSTs in all', async () => {
      await flushRound(await openThenFocus(true), [RENT]);
      expect(center.settledRound()).toBe(2);
      rentButton()!.click();
      await settle();
      takePost().flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
      await settle();
      http.expectNone(isPost);
      expect(posts.length).toBe(1);
      const failure = toasts.current()!;
      expect(failure).toEqual(expect.objectContaining({ kind: 'error', text: '測試房租 入帳失敗', action: expect.objectContaining({ label: '重試' }) }));
      // An error bumps nothing: the page's own re-read (round 3).
      expect(center.round()).toBe(3);
      await flushRound(take(), [RENT]);
      expect(rentButton()!.disabled).toBe(false);

      toasts.runAction(failure.id);
      await settle();
      takePost().flush({ detail: 'already_posted' }, { status: 409, statusText: 'Conflict' });
      await settle();
      expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '測試房租：此期已入帳', action: null }));
      const reread = take();
      expect(rentButton()!.disabled).toBe(true);
      reread.queue.flush([RENT]); // even a list that still has it: the row waits for the round to settle
      await settle();
      expect(rentButton()!.disabled).toBe(true);
      await flushRound(reread, [], ['queue']);
      expect(rentButton()!.disabled).toBe(false);
      http.expectNone(isPost);
      expect(posts.length).toBe(2);
      expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '測試房租：此期已入帳' }));
    });

    it('catch-up 500 is not re-sent: one POST, 重試 offered; 重試 answered { posted: [], failed: null } shows 「測試月費：沒有待入帳的期數」', async () => {
      const isCatchUp = (req: { method: string; url: string }) =>
        req.method === 'POST' && req.url === `${API}/schedules/definitions/3/catch-up`;
      await flushRound(await openThenFocus(true), FEE);
      const button = () => root.querySelector(FEE_ROW)?.querySelector<HTMLButtonElement>(NOTIF_PRIMARY_CONTROL) ?? null;
      expect(button()?.textContent).toContain('全部入帳');
      button()!.click();
      await settle();
      http.expectOne(isCatchUp).flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
      await settle();
      http.expectNone(isCatchUp);
      const failure = toasts.current()!;
      expect(failure).toEqual(expect.objectContaining({ kind: 'error', action: expect.objectContaining({ label: '重試' }) }));
      await flushRound(take(), FEE);

      toasts.runAction(failure.id);
      await settle();
      http.expectOne(isCatchUp).flush({ posted: [], failed: null, definition: {} });
      await settle();
      expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '測試月費：沒有待入帳的期數', action: null }));
      expect(button()!.disabled).toBe(true);
      await flushRound(take(), []);
      expect(root.querySelector(FEE_ROW)).toBeNull();
      http.expectNone(isCatchUp);
    });

    it("with the app's error-logging interceptor a failed ack is sent once", async () => {
      await openWithCathay(true);
      cathayButton()!.click();
      await settle();
      // The controller's count of ack requests on the wire: the interceptor must not have added a second one.
      const first = http.match(isAck);
      expect(first).toHaveLength(1);
      first[0].flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
      await settle();
      http.expectNone(isAck);
      const failure = toasts.current()!;
      expect(failure).toEqual(
        expect.objectContaining({ kind: 'error', text: '國泰對帳單 10/28 標記失敗', action: expect.objectContaining({ label: '重試' }) }),
      );
      // Not committed: the re-read still lists the date, and the row is pressable again once it settles.
      expect(center.round()).toBe(2);
      const round2 = take();
      flushPortfolioWith(round2, HELD);
      await flushRound(round2, []);
      expect(cathayButton()!.disabled).toBe(false);

      toasts.runAction(failure.id);
      await settle();
      const second = http.match(isAck);
      expect(second).toHaveLength(1);
      second[0].flush({ trade_date: '2026-10-28', ack_status: 'held' });
      await settle();
      expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已處理：國泰對帳單 10/28', action: null }));
      await flushRound(take(), []);
      expect(cathayRow()).toBeNull();
      http.expectNone(isAck);
    });

    it('重試 pressed twice sends one write', async () => {
      await flushRound(await openThenFocus(true), [RENT]);
      rentButton()!.click();
      await settle();
      takePost().flush({ message: 'Internal Server Error' }, { status: 500, statusText: 'Internal Server Error' });
      await settle();
      http.expectNone(isPost);
      const failure = toasts.current()!;
      expect(failure).toEqual(expect.objectContaining({ kind: 'error', action: expect.objectContaining({ label: '重試' }) }));
      await flushRound(take(), [RENT]);
      expect(rentButton()!.disabled).toBe(false);

      toasts.runAction(failure.id);
      toasts.runAction(failure.id);
      await settle();
      rentButton()!.click(); // the row is busy again
      await settle();
      const second = takePost();
      http.expectNone(isPost);
      second.flush({ ...RENT, status: 'posted' });
      await settle();
      expect(posts.length).toBe(2);
      expect(toasts.current()).toEqual(expect.objectContaining({ kind: 'done', text: '已入帳：測試房租' }));
      await flushRound(take(), []);
      expect(rentRow()).toBeNull();
    });
  });
  describe('states over the real services', () => {
    /** The page opened with nothing yet answered (round 1). */
    async function openFresh(): Promise<RoundRequests> {
      boot(false);
      center.start();
      TestBed.tick();
      http.expectOne(get(`${API}/calendar/business-days`)).flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
      fixture = TestBed.createComponent(NotificationsComponent);
      fixture.autoDetectChanges();
      root = fixture.nativeElement as HTMLElement;
      return take();
    }

    /** Every account-level read of the round, with `inbox`; the card statements are not answered. */
    async function answerReads(round: RoundRequests, inbox: InboxOut): Promise<void> {
      round.accounts.flush([CARD]);
      round.counterparties.flush([]);
      round.queue.flush([]);
      round.inbox.flush(inbox);
      round.latest.flush('', { status: 404, statusText: 'Not Found' });
      round.actions.flush([]);
      flushPortfolio(round);
      await settle();
    }

    /** The card's summary and, unless `holdPayments`, its entries (the payments read). */
    async function answerCard(spend: string, holdPayments = false): Promise<TestRequest[]> {
      for (const req of http.match(get(`${API}/accounts/11/summary`))) {
        req.flush({
          account_id: 11, currency: 'TWD', date_from: '', date_to: '', spend, income: '0', rewards: '0',
          net: spend, end_balance: spend, count: 1,
        });
      }
      await settle();
      const held = holdPayments ? [] : http.match(get(`${API}/accounts/11/entries`));
      for (const req of held) {
        req.flush({ items: [], total: 0, limit: 100, offset: 0 });
      }
      await settle();
      return held;
    }

    const loadingRow = () => root.querySelector('.notif-loading');
    const emptyBlock = () => root.querySelector('.notif-empty');
    const billRow = () => root.querySelector('app-notif-row[data-task-id^="bill:"]');

    it("first open with a slow card statement: 讀取中… until the card's last read lands, then the bill row, 都處理好了 never in between", async () => {
      const round = await openFresh();
      await answerReads(round, makeInbox([]));
      await answerCard('-1000.0000', true);
      expect(center.loaded()).toBe(false);
      expect(loadingRow()).not.toBeNull();
      expect(emptyBlock()).toBeNull();
      http.match(get(`${API}/accounts/11/entries`)).forEach(req => req.flush({ items: [], total: 0, limit: 100, offset: 0 }));
      await settle();
      expect(center.loaded()).toBe(true);
      expect(billRow()).not.toBeNull();
      expect(loadingRow()).toBeNull();
      expect(emptyBlock()).toBeNull();
    });

    it('first open with nothing to do: 都處理好了 only after the card statements answered', async () => {
      const round = await openFresh();
      await answerReads(round, makeInbox([]));
      await answerCard('0', true);
      expect(emptyBlock()).toBeNull();
      expect(loadingRow()).not.toBeNull();
      http.match(get(`${API}/accounts/11/entries`)).forEach(req => req.flush({ items: [], total: 0, limit: 100, offset: 0 }));
      await settle();
      expect(center.loaded()).toBe(true);
      expect(emptyBlock()?.querySelector('h2')?.textContent).toContain('都處理好了');
      expect(loadingRow()).toBeNull();
    });

    it('a later round that finds a new due card: no all-clear, zero chips while its statement reads are held; then the bill', async () => {
      const round1 = await openFresh();
      round1.accounts.flush([]);
      round1.counterparties.flush([]);
      round1.queue.flush([]);
      round1.inbox.flush(makeInbox([]));
      round1.latest.flush('', { status: 404, statusText: 'Not Found' });
      round1.actions.flush([]);
      flushPortfolio(round1);
      await settle();
      expect(center.settledRound()).toBe(1);
      expect(emptyBlock()).not.toBeNull();
      const chipText = () => [...root.querySelectorAll('.notif-chips button')].map(b => b.textContent?.trim()).join('|');
      const sub = () => root.querySelector('.page-subtitle')?.textContent?.trim();
      expect(sub()).toBe('沒有要處理的事');

      center.invalidate();
      TestBed.tick();
      expect(center.round()).toBe(2);
      const round2 = take();
      round2.accounts.flush([CARD]);
      round2.counterparties.flush([]);
      round2.queue.flush([]);
      round2.inbox.flush(makeInbox([]));
      round2.latest.flush('', { status: 404, statusText: 'Not Found' });
      round2.actions.flush([]);
      flushPortfolio(round2);
      await settle();
      await answerCard('-1000.0000', true);
      expect(center.loading()).toBe(true);
      expect(emptyBlock()).toBeNull();
      expect(root.textContent).not.toContain('都處理好了');
      expect(sub()).toBe('讀取中…');
      expect(chipText()).not.toMatch(/\d/);
      expect(root.querySelectorAll('p.notif-loading[role="status"]').length).toBe(1);

      http.match(get(`${API}/accounts/11/entries`)).forEach(req => req.flush({ items: [], total: 0, limit: 100, offset: 0 }));
      await settle();
      expect(center.loading()).toBe(false);
      expect(billRow()).not.toBeNull();
      expect(emptyBlock()).toBeNull();
      expect(loadingRow()).toBeNull();
      expect(chipText()).toContain('1');
      expect(sub()).toContain('1 件');
    });

    it('an inbox answering counts.ask_items 3 with 1000 folded items: the uncounted catch-all note and the partial line, no 都處理好了', async () => {
      const round = await openFresh();
      const folded = Array.from({ length: 1000 }, (_, i) => makeItem({ case_id: 5000 + i, folded: true, question: 'proposed' }));
      await answerReads(round, makeInbox([makeInboxAccount({ id: 12, name: '測試帳戶', items: folded })], { ask_items: 3, ask: 3 }));
      await answerCard('0');
      expect(center.loaded()).toBe(true);
      expect(emptyBlock()).toBeNull();
      // The catch-all is a plain note, not a counted row: nothing to do is counted, the all-clear still does not show.
      expect(root.querySelector('p.notif-overflow')?.textContent).toContain('還有 3 筆對帳項目未列出');
      expect(root.querySelectorAll('app-notif-row').length).toBe(0);
      expect(center.summary().total).toBe(0);
      expect(root.querySelector('.page-subtitle')?.textContent?.trim()).toBe('還有對帳項目未列出');
    });

    it('a truncated inbox counts one per statement: page, section heading, chips and the sidebar facade all say 1 while the catch-all note shows', async () => {
      const round = await openFresh();
      const listed = Array.from({ length: 6 }, (_, i) =>
        makeItem({ case_id: 7000 + i, question: 'bank_only', statement: { id: 31, period_end: '2026-10-05' } }),
      );
      await answerReads(round, makeInbox([makeInboxAccount({ id: 12, name: '測試銀行卡', items: listed })], { ask_items: 10, ask: 10 }));
      for (const req of http.match(get(`${API}/accounts/12/statements`))) {
        req.flush([]);
      }
      await answerCard('0');
      const nav = TestBed.inject(NavBadgeService);
      expect(center.truncated()).toBe(true);
      expect(root.querySelectorAll('app-notif-row').length).toBe(1);
      expect(root.querySelector('app-notif-row')?.textContent).toContain('6 筆要你決定');
      expect(root.querySelector('section.notif-section h2')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('要你確認 1');
      expect(root.querySelector('.notif-chips button')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('全部1');
      expect(root.querySelector('.page-subtitle')?.textContent).toContain('1 件要處理');
      expect(center.summary().total).toBe(1);
      expect(nav.summary().total).toBe(1);
      expect(nav.summary().label).toBe('通知，1 件要處理');
      const note = root.querySelector('p.notif-overflow');
      expect(note?.textContent?.replace(/\s+/g, ' ').trim()).toBe('還有 4 筆對帳項目未列出 · 到提醒中心查看 ›');
      expect(note?.closest('section')).toBeNull();
    });

    it('a truncated inbox with counts.einvoice_ask 2: the 電子發票 · 2 張要確認 task is counted (statement rows + 1) on page and facade, the overflow note stays uncounted', async () => {
      const round = await openFresh();
      const listed = Array.from({ length: 6 }, (_, i) =>
        makeItem({ case_id: 7100 + i, question: 'bank_only', statement: { id: 31, period_end: '2026-10-05' } }),
      );
      await answerReads(round, makeInbox([makeInboxAccount({ id: 12, name: '測試銀行卡', items: listed })], { ask_items: 10, ask: 10, einvoice_ask: 2 }));
      for (const req of http.match(get(`${API}/accounts/12/statements`))) {
        req.flush([]);
      }
      await answerCard('0');
      const nav = TestBed.inject(NavBadgeService);
      expect(center.truncated()).toBe(true);
      const rows = Array.from(root.querySelectorAll('app-notif-row'));
      expect(rows.length).toBe(2);
      expect(rows.some((row) => row.textContent?.includes('電子發票 · 2 張要確認'))).toBe(true);
      expect(root.querySelector('.notif-chips button')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('全部2');
      expect(root.querySelector('.page-subtitle')?.textContent).toContain('2 件要處理');
      expect(center.summary().total).toBe(2);
      expect(nav.summary().total).toBe(2);
      const note = root.querySelector('p.notif-overflow');
      expect(note?.textContent?.replace(/\s+/g, ' ').trim()).toBe('還有 4 筆對帳項目未列出 · 到提醒中心查看 ›');
      expect(note?.closest('section')).toBeNull();
    });

    it('ONE failed source: page subtitle, chips, section heading and the sidebar facade all say 1', async () => {
      const round = await openFresh();
      round.accounts.flush([CARD]);
      round.counterparties.flush('boom', { status: 500, statusText: 'Server Error' });
      round.queue.flush([RENT]);
      round.inbox.flush(makeInbox([]));
      round.latest.flush('', { status: 404, statusText: 'Not Found' });
      round.actions.flush([]);
      flushPortfolio(round);
      await settle();
      await answerCard('0');
      expect(center.failedSources()).toEqual(['debts']);
      const nav = TestBed.inject(NavBadgeService);
      expect(nav.summary().total).toBe(1);
      expect(root.querySelector('.page-subtitle')?.textContent?.trim()).toBe('部分資料無法讀取 · 1 件要處理');
      expect(root.querySelector('.notif-chips button')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('全部1');
      expect(root.querySelector('section.notif-section h2')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('今天 1');
      expect(root.querySelectorAll('app-notif-row').length).toBe(nav.summary().total);
      expect(root.querySelector('.notif-failed')?.textContent).toContain('無法讀取：借還款');
    });

    it('FIVE failed sources with one bill row counted: the row shows with its numbers (page chips, heading, subtitle) equal to the facade count', async () => {
      const round = await openFresh();
      const cardB = makeAccount({ id: 12, name: '測試二號卡', is_credit: true, closing_day: 5, due_rule: 'fixed_day', due_value: 20 });
      round.accounts.flush([CARD, cardB]);
      round.counterparties.flush('boom', { status: 500, statusText: 'Server Error' });
      round.queue.flush('boom', { status: 500, statusText: 'Server Error' });
      round.inbox.flush('boom', { status: 500, statusText: 'Server Error' });
      round.latest.flush('boom', { status: 500, statusText: 'Server Error' });
      round.actions.flush([]);
      flushPortfolio(round);
      await settle();
      for (const req of http.match(get(`${API}/accounts/11/summary`))) {
        req.flush('boom', { status: 500, statusText: 'Server Error' });
      }
      for (const req of http.match(get(`${API}/accounts/12/summary`))) {
        req.flush({
          account_id: 12, currency: 'TWD', date_from: '', date_to: '', spend: '-1000.0000', income: '0', rewards: '0',
          net: '-1000.0000', end_balance: '-1000.0000', count: 1,
        });
      }
      await settle();
      for (const req of http.match(get(`${API}/accounts/12/entries`))) {
        req.flush({ items: [], total: 0, limit: 100, offset: 0 });
      }
      for (const req of http.match(get(`${API}/accounts/11/entries`))) {
        req.flush('boom', { status: 500, statusText: 'Server Error' });
      }
      await settle();
      const nav = TestBed.inject(NavBadgeService);
      expect(center.failedSources().length).toBe(5);
      expect(nav.summary().total).toBe(1);
      expect(root.querySelectorAll('app-notif-row').length).toBe(1);
      const chips = Array.from(root.querySelectorAll<HTMLElement>('.notif-chips button'));
      expect(Array.from(root.querySelectorAll('.chip-count')).map(c => c.textContent?.trim())[0]).toBe(String(nav.summary().total));
      expect(chips[0].getAttribute('aria-label')).toBe('全部，1 件');
      expect(root.querySelector('section.notif-section h2 .sec-count')?.textContent?.trim()).toBe('1');
      expect(root.querySelector('.page-subtitle')?.textContent?.trim()).toBe('部分資料無法讀取 · 1 件要處理 · 1 件已逾期');
    });

    it('a failed inbox with nothing else: the failure line and no 都處理好了; 重試 re-reads and the all-clear returns when it answers', async () => {
      const round = await openFresh();
      round.accounts.flush([CARD]);
      round.counterparties.flush([]);
      round.queue.flush([]);
      round.inbox.flush('boom', { status: 500, statusText: 'Server Error' });
      round.latest.flush('', { status: 404, statusText: 'Not Found' });
      round.actions.flush([]);
      flushPortfolio(round);
      await settle();
      await answerCard('0');
      expect(center.loaded()).toBe(true);
      expect(emptyBlock()).toBeNull();
      expect(root.querySelector('.notif-failed')?.textContent).toContain('無法讀取：對帳');
      root.querySelector<HTMLButtonElement>('.notif-failed .banner-action')!.click();
      await settle();
      await answerReads(take(), makeInbox([]));
      await answerCard('0');
      expect(root.querySelector('.notif-failed')).toBeNull();
      expect(emptyBlock()).not.toBeNull();
    });
  });

  describe('餘額提醒 over the real center (add-balance-alerts)', () => {
    /** 國泰活存: 3,200 left against a threshold of 5,000 → `balance:3`. */
    const BANK = makeAccount({ id: 3, name: '國泰活存', balance: '3200.0000', balance_alert_below: '5000.0000' });
    /** A card with no due rule (so no statement read): limit 100,000, 12,000 available, threshold 20,000 → `balance:21`. */
    const LOW_CARD = makeAccount({
      id: 21, name: '測試聯名卡', is_credit: true, balance: '-88000.0000', credit_limit: '100000.0000',
      available_credit: '12000.0000', balance_alert_below: '20000.0000',
    });
    const row = (id: number) => root.querySelector<HTMLElement>(`app-notif-row[data-task-id="balance:${id}"]`);
    const text = (node: Element | null | undefined) => node?.textContent?.replace(/\s+/g, ' ').trim();
    let clock = new Date(2026, 9, 24, 10, 0, 0).getTime();

    /** Every read of the round with `accounts` as the account list and nothing else to do. */
    async function answer(round: RoundRequests, accounts: unknown[] | null): Promise<void> {
      if (accounts) {
        round.accounts.flush(accounts);
      } else {
        round.accounts.flush('boom', { status: 500, statusText: 'Server Error' });
      }
      round.counterparties.flush([]);
      round.queue.flush([]);
      round.inbox.flush(makeInbox([]));
      round.latest.flush('', { status: 404, statusText: 'Not Found' });
      round.actions.flush([]);
      flushPortfolio(round);
      await settle();
    }

    /** `cardReads`: the list holds card 11 with a due rule, so its statement reads are answered too. */
    async function open(accounts: unknown[] | null, cardReads = false): Promise<void> {
      localStorage.clear();
      clock = new Date(2026, 9, 24, 10, 0, 0).getTime();
      boot(false);
      center.start();
      TestBed.tick();
      http.expectOne(get(`${API}/calendar/business-days`)).flush({ holidays: [], workdays: [], last_known_day: '2027-12-31' });
      fixture = TestBed.createComponent(NotificationsComponent);
      fixture.autoDetectChanges();
      root = fixture.nativeElement as HTMLElement;
      await answer(take(), accounts);
      if (cardReads) {
        await flushSide();
      }
      expect(center.settledRound()).toBe(1);
    }

    /** The center reloads (a window focus 31 s later) and the account list answers with `accounts`. */
    async function reload(accounts: unknown[]): Promise<void> {
      const before = center.round();
      clock += 31_000;
      vi.setSystemTime(new Date(clock));
      window.dispatchEvent(new Event('focus'));
      TestBed.tick();
      expect(center.round()).toBe(before + 1);
      await answer(take(), accounts);
      expect(center.settledRound()).toBe(before + 1);
    }

    async function snooze(id: number, option: string): Promise<void> {
      row(id)!.querySelector<HTMLButtonElement>('.notif-snooze .pk-trigger')!.click();
      await settle();
      document.querySelector<HTMLElement>(`.pk-option[data-value="${option}"]`)!.click();
      await settle();
    }

    afterEach(() => localStorage.clear());

    it('扣款餘額預警: a debit account short of a card bill due in two days is one 財務 row in 今天 with both links, counted once', async () => {
      const pay = makeAccount({ id: 3, name: '測試活存', balance: '500.0000' });
      // Card 11 closes on the 5th and is debited on Monday 2026-10-26; its statement read answers 1,000, an estimate.
      const debited = makeAccount({
        id: 11, name: '測試銀行卡', is_credit: true, closing_day: 5, due_rule: 'fixed_day', due_value: 26, auto_pay_account_id: 3,
      });
      await open([pay, debited], true);
      const nav = TestBed.inject(NavBadgeService);
      const task = root.querySelector<HTMLElement>('app-notif-row[data-task-id="debit:3"]')!;
      expect(text(task.closest('section.notif-section')?.querySelector('h2'))).toBe('今天 1');
      expect(text(task.querySelector('.notif-title'))).toBe('測試活存 餘額不夠扣款');
      expect(text(task.querySelector('.notif-tag'))).toBe('財務');
      expect(text(task.querySelector('.notif-when'))).toBe('10/26 扣款 · 差 $500');
      expect(text(task.querySelector('.notif-meta'))).toBe('· 餘額 $500 · 要扣 $1,000（估算） · 測試銀行卡');
      expect(task.querySelector('.notif-amount')).toBeNull();
      const primary = task.querySelector<HTMLAnchorElement>('a.notif-primary')!;
      expect(text(primary)).toBe('查看帳戶');
      expect(primary.getAttribute('href')).toBe('/accounting/accounts/3');
      const secondary = task.querySelector<HTMLAnchorElement>('a.notif-secondary')!;
      expect(text(secondary)).toBe('查看帳單');
      expect(secondary.getAttribute('href')).toBe('/accounting/accounts/11');
      expect(task.querySelector('.notif-snooze')).not.toBeNull();

      expect(center.summary().total).toBe(1);
      expect(center.failedSources()).toEqual([]);
      expect(nav.summary().total).toBe(1);
      expect(nav.summary().label).toBe('通知，1 件要處理');
      expect(text(root.querySelector('.notif-chips button'))).toBe('全部1');
    });

    it('a bank account below its threshold: one 財務 row in 今天 with 剩 / 提醒值 and both links, counted once everywhere', async () => {
      await open([BANK]);
      const nav = TestBed.inject(NavBadgeService);
      expect(root.querySelectorAll('app-notif-row').length).toBe(1);
      const task = row(3)!;
      expect(text(task.closest('section.notif-section')?.querySelector('h2'))).toBe('今天 1');
      expect(text(task.querySelector('.notif-title'))).toBe('國泰活存 餘額偏低');
      expect(text(task.querySelector('.notif-tag'))).toBe('財務');
      expect(text(task.querySelector('.notif-when'))).toBe('剩 $3,200');
      expect(text(task.querySelector('.notif-meta'))).toBe('· 提醒值 $5,000');
      expect(task.querySelector('.notif-amount')).toBeNull();
      const primary = task.querySelector<HTMLAnchorElement>('a.notif-primary')!;
      expect(text(primary)).toBe('查看帳戶');
      expect(primary.getAttribute('href')).toBe('/accounting/accounts/3');
      const secondary = task.querySelector<HTMLAnchorElement>('a.notif-secondary')!;
      expect(text(secondary)).toBe('調整提醒');
      expect(secondary.getAttribute('href')).toBe('/accounting/accounts/3/settings#s-basic');
      expect(task.querySelector('.notif-snooze')).not.toBeNull();

      expect(center.summary().total).toBe(1);
      expect(center.failedSources()).toEqual([]);
      expect(nav.summary().total).toBe(1);
      expect(nav.summary().label).toBe('通知，1 件要處理');
      expect(text(root.querySelector('.notif-chips button'))).toBe('全部1');
      expect(root.querySelector('.page-subtitle')?.textContent).toContain('1 件要處理');
    });

    it('at the threshold there is no row and the page says 都處理好了', async () => {
      await open([{ ...BANK, balance: '5000.0000' }]);
      expect(row(3)).toBeNull();
      expect(center.summary().total).toBe(0);
      expect(root.querySelector('.notif-empty h2')?.textContent).toContain('都處理好了');
    });

    it('topped up: after the center reloads the row is gone and the count drops by one', async () => {
      await open([BANK, LOW_CARD]);
      expect(center.summary().total).toBe(2);
      await reload([{ ...BANK, balance: '8000.0000' }, LOW_CARD]);
      expect(row(3)).toBeNull();
      expect(row(21)).not.toBeNull();
      expect(center.summary().total).toBe(1);
      expect(TestBed.inject(NavBadgeService).summary().total).toBe(1);
    });

    it("a card close to its limit: 可用額度偏低 with the API's available credit, the card settings anchor", async () => {
      await open([LOW_CARD]);
      const task = row(21)!;
      expect(text(task.closest('section.notif-section')?.querySelector('h2'))).toBe('今天 1');
      expect(text(task.querySelector('.notif-title'))).toBe('測試聯名卡 可用額度偏低');
      expect(text(task.querySelector('.notif-when'))).toBe('剩 $12,000');
      expect(text(task.querySelector('.notif-meta'))).toBe('· 提醒值 $20,000 · 額度 $100,000');
      expect(task.querySelector<HTMLAnchorElement>('a.notif-secondary')!.getAttribute('href')).toBe('/accounting/accounts/21/settings#s-card');
      expect(center.summary().total).toBe(1);
    });

    it('two cards on one limit give exactly one row; a combined family the API gives no figure for gives none', async () => {
      const group = '5b1f0c1e-0000-4000-8000-000000000001';
      await open([
        { ...LOW_CARD, credit_sharing_id: group, available_credit: '10000.0000' },
        { ...LOW_CARD, id: 22, name: '測試副卡', credit_sharing_id: group, available_credit: '10000.0000', balance_alert_below: null },
        { ...LOW_CARD, id: 50, name: '測試主卡', combined_child_ids: [51, 52], available_credit: null, credit_sharing_id: group },
        { ...LOW_CARD, id: 51, name: '測試子卡', combined_account_id: 50, available_credit: null },
      ]);
      expect(Array.from(root.querySelectorAll('app-notif-row')).map(r => r.getAttribute('data-task-id'))).toEqual(['balance:21']);
      expect(text(row(21)!.querySelector('.notif-when'))).toBe('剩 $10,000');
      expect(center.summary().total).toBe(1);
    });

    it('snoozed: a new entry that lowers the balance keeps it hidden; a changed threshold shows it again', async () => {
      await open([BANK]);
      await snooze(3, 'tomorrow');
      expect(row(3)).toBeNull();
      expect(center.summary().total).toBe(0);
      expect(JSON.parse(localStorage.getItem('hh-notif-snooze')!)['balance:3']).toEqual(
        expect.objectContaining({ from: 'balance', tier: 'today', wake: { key: '5000' } }),
      );

      await reload([{ ...BANK, balance: '2100.0000' }]);
      expect(row(3)).toBeNull();
      expect(center.summary().total).toBe(0);
      expect(center.snoozedCount()).toBe(1);

      await reload([{ ...BANK, balance: '2100.0000', balance_alert_below: '4000.0000' }]);
      expect(text(row(3)!.querySelector('.notif-meta'))).toBe('· 提醒值 $4,000');
      expect(center.summary().total).toBe(1);
      expect(localStorage.getItem('hh-notif-snooze')).toBeNull();
    });

    it('snoozed, then the threshold lowered under the balance: no row, and the snooze is dropped with its task', async () => {
      await open([BANK]);
      await snooze(3, 'tomorrow');
      await reload([{ ...BANK, balance_alert_below: '3000.0000' }]); // 3,200 is above the new threshold
      expect(row(3)).toBeNull();
      expect(center.summary().total).toBe(0);
      expect(center.snoozedCount()).toBe(0);
      expect(localStorage.getItem('hh-notif-snooze')).toBeNull();
    });

    it('a failed account read: no balance row, 無法讀取 names 帳單 and 餘額提醒', async () => {
      await open(null);
      expect(root.querySelectorAll('app-notif-row').length).toBe(0);
      expect(center.failedSources()).toEqual(['bills', 'balance']);
      expect(root.querySelector('.notif-failed')?.textContent).toContain('無法讀取：帳單、餘額提醒');
      expect(root.querySelector('.notif-empty')).toBeNull();
    });
  });
});
