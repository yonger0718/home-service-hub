import { CathayPending, CathayRun, CathayRuns } from '../../../models/portfolio.model';
import { cathayFolds, cathayMore, cathayNoteMore, cathayRunState, cathayTasks, cathayView, dayStatusText, lastScheduledRun, runCodeText, runStamp } from './cathay';
import { NotifTask, summarize } from '../notif-task';
import { parseSnoozes, snoozeEntry, wakes } from '../snooze';

const at = (s: string) => new Date(s);
const run = (o: Partial<CathayRun> = {}): CathayRun => ({ run_at: '2026-10-28T06:41:00+08:00', result: 'ok', code: null, files_seen: 1, posted: 1, ...o });
const NONE: CathayPending = { items: [], total: 0, truncated: false };
const now = at('2026-10-28T07:00:00+08:00');
const okRuns: CathayRuns = { latest: run(), latest_ok: run() };
const day = (o: Partial<CathayPending['items'][number]> = {}) => ({
  trade_date: '2026-10-28', status: 'held' as const, reason: null, since: null, last_at: null, ...o,
});

describe('cathay run rule', () => {
  it('spec 3.4: at 07:00 with the latest run at yesterday 06:41 the run is stale and a 系統 task says the 06:40 run did not report', () => {
    const n = at('2026-10-28T07:00:00+08:00');
    const runs = { latest: run({ run_at: '2026-10-27T06:41:00+08:00' }), latest_ok: null };
    expect(cathayRunState(runs.latest, n)).toBe('stale');
    expect(cathayTasks(NONE, runs, n)).toEqual([expect.objectContaining({
      id: 'cathay:run', tier: 'system', source: 'portfolio', from: 'cathay', title: '國泰對帳單今天沒有執行',
      when: '06:40 的排程沒有回報', meta: '上次執行 昨天 06:41', primary: { label: '查看', route: '/portfolio/import', fragment: 'cathay' },
      wake: { key: 'stale|2026-10-27T22:40:00.000Z' } })]);
  });

  it.each([
    ['2026-10-28T06:54:00+08:00', 'ok'],
    ['2026-10-28T06:55:00+08:00', 'stale'],
  ])('latest yesterday 06:41, now %s → %s', (n, state) => {
    expect(cathayRunState(run({ run_at: '2026-10-27T06:41:00+08:00' }), at(n))).toBe(state);
  });

  it('latest today 06:41 ok at 07:00 → ok, no run task', () => {
    expect(cathayRunState(run(), now)).toBe('ok');
    expect(cathayTasks(NONE, okRuns, now)).toEqual([]);
  });

  it('the same instants written in UTC give the same verdicts (Review Focus: device zone)', () => {
    const latest = run({ run_at: '2026-10-26T22:41:00Z' });
    expect(cathayRunState(latest, at('2026-10-27T22:54:00Z'))).toBe('ok');
    expect(cathayRunState(latest, at('2026-10-27T22:55:00Z'))).toBe('stale');
  });

  it('lastScheduledRun: 06:54 → yesterday 06:40; 06:55 → today 06:40; 00:10 → yesterday 06:40', () => {
    expect(lastScheduledRun(at('2026-10-28T06:54:00+08:00')).toISOString()).toBe('2026-10-26T22:40:00.000Z');
    expect(lastScheduledRun(at('2026-10-28T06:55:00+08:00')).toISOString()).toBe('2026-10-27T22:40:00.000Z');
    expect(lastScheduledRun(at('2026-10-28T00:10:00+08:00')).toISOString()).toBe('2026-10-26T22:40:00.000Z');
  });

  it('a run exactly at the scheduled 06:40:00 is ok; one second earlier is stale (run_at < scheduled is strict)', () => {
    expect(cathayRunState(run({ run_at: '2026-10-28T06:40:00+08:00' }), now)).toBe('ok');
    expect(cathayRunState(run({ run_at: '2026-10-28T06:39:59+08:00' }), now)).toBe('stale');
  });

  it('latched yesterday and nothing since stays latched, not stale (notifier precedence)', () => {
    expect(cathayRunState(run({ run_at: '2026-10-27T06:41:00+08:00', result: 'latched' }), now)).toBe('latched');
  });

  it('an unreadable run_at is stale, never ok', () => {
    expect(cathayRunState(run({ run_at: 'not a time' }), now)).toBe('stale');
  });

  it('no run at all is stale with 還沒有執行紀錄', () => {
    expect(cathayRunState(null, now)).toBe('stale');
    expect(cathayTasks(NONE, { latest: null, latest_ok: null }, now)).toEqual([
      expect.objectContaining({ id: 'cathay:run', meta: '還沒有執行紀錄' })]);
  });

  it('failed today: 國泰對帳單匯入失敗, when 今天 06:41, meta 讀不到對帳單密碼檔 (password_file in plain words)', () => {
    const latest = run({ result: 'failed', code: 'password_file' });
    const [t] = cathayTasks(NONE, { latest, latest_ok: null }, now);
    expect(t).toMatchObject({ id: 'cathay:run', title: '國泰對帳單匯入失敗', when: '今天 06:41', meta: '讀不到對帳單密碼檔',
      icon: 'pi-exclamation-triangle', sortKey: '9999-12-31', wake: { key: `failed|${latest.run_at}` }, amount: null, progress: null, secondary: [] });
  });

  it('failed yesterday and nothing since stays failed (notifier precedence), when 昨天 06:41', () => {
    const latest = run({ result: 'failed', code: 'x', run_at: '2026-10-27T06:41:00+08:00' });
    expect(cathayRunState(latest, now)).toBe('failed');
    expect(cathayTasks(NONE, { latest, latest_ok: null }, now)[0]).toMatchObject({ title: '國泰對帳單匯入失敗', when: '昨天 06:41' });
  });

  it('latched: 國泰對帳單匯入已停用 with 排程已停用，之後不會自動匯入', () => {
    const latest = run({ result: 'latched' });
    expect(cathayRunState(latest, now)).toBe('latched');
    expect(cathayTasks(NONE, { latest, latest_ok: null }, now)[0]).toMatchObject({
      title: '國泰對帳單匯入已停用', meta: '排程已停用，之後不會自動匯入', wake: { key: `latched|${latest.run_at}` } });
  });

  it('a failed run without a code has no meta; an unknown code reads 錯誤代碼 <code>', () => {
    expect(cathayTasks(NONE, { latest: run({ result: 'failed' }), latest_ok: null }, now)[0].meta).toBeNull();
    expect(cathayTasks(NONE, { latest: run({ result: 'failed', code: 'drive:VerifyError' }), latest_ok: null }, now)[0].meta)
      .toBe('錯誤代碼 drive:VerifyError');
  });

  it.each([
    ['password_file', '讀不到對帳單密碼檔'],
    ['state_file', '狀態檔損壞'],
    ['decrypt', '密碼打不開對帳單'],
    ['pdf_malformed', '對帳單 PDF 損壞'],
    ['pdf_too_large', '對帳單 PDF 太大'],
    ['extract', '讀不出對帳單文字'],
    ['portfolio:body', '投資服務回應異常'],
    ['portfolio:422', '投資服務拒絕匯入（422）'],
    ['portfolio:500', '投資服務暫時無法匯入（500）'],
    ['portfolio:503', '投資服務暫時無法匯入（503）'],
    ['portfolio:408', '投資服務暫時無法匯入（408）'],
    ['portfolio:429', '投資服務暫時無法匯入（429）'],
    ['portfolio:ConnectTimeout', '錯誤代碼 portfolio:ConnectTimeout'],
    ['portfolio:4221', '錯誤代碼 portfolio:4221'],
    ['portfolio:42', '錯誤代碼 portfolio:42'],
    ['drive:VerifyError', '錯誤代碼 drive:VerifyError'],
    ['unknown_row', '錯誤代碼 unknown_row'],
    ['decrypt ', '錯誤代碼 decrypt '],
  ])('runCodeText(%s) → %s', (code, text) => {
    expect(runCodeText(code)).toBe(text);
  });

  it('runCodeText: no code (null or empty) → null', () => {
    expect(runCodeText(null)).toBeNull();
    expect(runCodeText('')).toBeNull();
  });

  it('runCodeText: a non-string code (an invalid body) → null, never a throw', () => {
    expect(runCodeText({ toString: null } as never)).toBeNull();
    expect(runCodeText(5 as never)).toBeNull();
    expect(runCodeText(undefined as never)).toBeNull();
  });

  it('runStamp: 今天 / 昨天 / MM/DD HH:mm by the Taipei calendar', () => {
    expect(runStamp('2026-10-28T06:41:00+08:00', now)).toBe('今天 06:41');
    expect(runStamp('2026-10-27T06:41:00+08:00', now)).toBe('昨天 06:41');
    expect(runStamp('2026-10-25T22:41:00Z', now)).toBe('10/26 06:41');
    expect(runStamp('2026-10-27T16:30:00Z', now)).toBe('今天 00:30');
  });
});

describe('cathay pending dates', () => {
  it('a held date: 已處理 command, 查看 secondary (to the card: #cathay), text from the reason', () => {
    const [t] = cathayTasks({ items: [{ trade_date: '2026-10-28', status: 'held', reason: 'unresolved_symbol:測試股票', since: '2026-10-29T06:41:00+08:00', last_at: '2026-10-29T06:41:00+08:00' }], total: 1, truncated: false }, okRuns, now);
    expect(t).toMatchObject({ id: 'cathay:2026-10-28', tier: 'system', source: 'portfolio', from: 'cathay', icon: 'pi-file', title: '國泰對帳單 10/28', when: '保留：名稱對不到代號 測試股票', meta: '10/29 起待處理',
      primary: { label: '已處理', command: { kind: 'ackCathay', tradeDate: '2026-10-28', name: '國泰對帳單 10/28' } },
      secondary: [{ label: '查看', route: '/portfolio/import', fragment: 'cathay' }], sortKey: '2026-10-28', wake: { key: 'held|unresolved_symbol:測試股票' }, amount: null, progress: null });
  });

  it('no since → no meta; since is read by the Taipei calendar', () => {
    expect(cathayTasks({ items: [day()], total: 1, truncated: false }, okRuns, now)[0].meta).toBeNull();
    expect(cathayTasks({ items: [day({ since: '2026-10-28T16:30:00Z' })], total: 1, truncated: false }, okRuns, now)[0].meta).toBe('10/29 起待處理');
  });

  it.each([
    [{ status: 'held', reason: null }, '保留'],
    [{ status: 'held', reason: 'unsupported_category' }, '保留：含融資融券交易'],
    [{ status: 'held', reason: '其他原因' }, '保留：需要確認'],
    [{ status: 'mismatch', reason: null }, '對不上 CSV'],
    [{ status: 'conflict', reason: null }, '收到內容不同的同日對帳單'],
  ] as const)('dayStatusText %o → %s', (d, text) => {
    expect(dayStatusText(d)).toBe(text);
  });

  it('a date whose status changed has a new wake key; a newer last_at alone does not', () => {
    const f = (d: ReturnType<typeof day>) => cathayTasks({ items: [d], total: 1, truncated: false }, okRuns, now)[0].wake;
    expect(f(day({ status: 'mismatch' }))).not.toEqual(f(day()));
    expect(f(day({ last_at: '2026-10-30T06:41:00+08:00' }))).toEqual(f(day({ last_at: '2026-10-29T06:41:00+08:00' })));
  });

  it('dates come oldest first and the run task last', () => {
    const items = [day({ trade_date: '2026-10-28' }), day({ trade_date: '2026-10-26' })];
    const runs = { latest: run({ result: 'failed' }), latest_ok: null };
    expect(cathayTasks({ items, total: 2, truncated: false }, runs, now).map(t => t.id))
      .toEqual(['cathay:2026-10-26', 'cathay:2026-10-28', 'cathay:run']);
  });

  it('cathayMore: total 73 with 50 items → 23; truncated with total 50 and 50 items → 0; not truncated → 0', () => {
    const items = Array.from({ length: 50 }, (_, i) => day({ trade_date: `2026-09-${String((i % 28) + 1).padStart(2, '0')}` }));
    expect(cathayMore({ items, total: 73, truncated: true })).toBe(23);
    expect(cathayMore({ items, total: 50, truncated: true })).toBe(0);
    expect(cathayMore({ items, total: 73, truncated: false })).toBe(0);
    expect(cathayMore({ items, total: 40, truncated: true })).toBe(0);
  });
});

describe('cathay pending dates fold beyond three (#421)', () => {
  const dates = (n: number, o: Partial<CathayPending['items'][number]> = {}) =>
    Array.from({ length: n }, (_, i) => day({ trade_date: `2026-10-${String(20 + i).padStart(2, '0')}`, ...o }));
  const pending = (items: CathayPending['items'], total = items.length): CathayPending => ({ items, total, truncated: total > items.length });
  const tasks = (p: CathayPending, runs: CathayRuns = okRuns) => cathayTasks(p, runs, now);

  it('3 dates: one task per date, as before (each with its own 已處理)', () => {
    const three = tasks(pending(dates(3)));
    expect(three.map(t => t.id)).toEqual(['cathay:2026-10-20', 'cathay:2026-10-21', 'cathay:2026-10-22']);
    expect(three.map(t => t.title)).toEqual(['國泰對帳單 10/20', '國泰對帳單 10/21', '國泰對帳單 10/22']);
    expect(three.every(t => 'command' in t.primary)).toBe(true);
    expect(cathayFolds(pending(dates(3)))).toBe(false);
    expect(summarize(three).total).toBe(3);
  });

  it('4 dates: ONE task that says how many and the range, 查看 to the import page card, no 已處理', () => {
    const four = tasks(pending(dates(4)));
    expect(four).toEqual([{
      id: 'cathay:pending', source: 'portfolio', from: 'cathay', tier: 'system', icon: 'pi-file',
      title: '國泰對帳單 · 4 天待處理', when: '10/20 – 10/23', meta: '保留 4 天', amount: null, progress: null,
      primary: { label: '查看', route: '/portfolio/import', fragment: 'cathay' }, secondary: [], sortKey: '2026-10-20',
      wake: { listed: { total: 4, items: { '2026-10-20': 'held|', '2026-10-21': 'held|', '2026-10-22': 'held|', '2026-10-23': 'held|' } } },
    }]);
    expect(cathayFolds(pending(dates(4)))).toBe(true);
    expect(summarize(four)).toMatchObject({ total: 1, tone: 'red', label: '通知，1 件要處理' });
  });

  it('many dates of several kinds: the kinds come in a fixed order whatever the order of the answer', () => {
    const items = [
      day({ trade_date: '2026-10-27', status: 'conflict' }),
      day({ trade_date: '2026-10-21', status: 'mismatch' }),
      day({ trade_date: '2026-10-24', reason: 'unsupported_category' }),
      day({ trade_date: '2026-10-20' }),
      day({ trade_date: '2026-10-23', status: 'mismatch' }),
      day({ trade_date: '2026-10-22', reason: 'unresolved_symbol:測試股票' }),
    ];
    const [t, ...rest] = tasks(pending(items));
    expect(rest).toEqual([]);
    expect(t).toMatchObject({ title: '國泰對帳單 · 6 天待處理', when: '10/20 – 10/27', meta: '保留 3 天、對不上 CSV 2 天、內容不同 1 天', sortKey: '2026-10-20' });
    expect(tasks(pending([...items].reverse()))).toEqual([t]);
  });

  it('a range across the year end reads oldest to newest', () => {
    const items = [day({ trade_date: '2027-01-04' }), day({ trade_date: '2026-12-30' }), day({ trade_date: '2026-12-31' }), day({ trade_date: '2027-01-05' })];
    expect(tasks(pending(items))[0]).toMatchObject({ when: '12/30 – 01/05', sortKey: '2026-12-30' });
  });

  it('a cut list (50 of 73): the title says the total, line 2 the oldest date 起, no kinds; no unlisted note is left', () => {
    const items = Array.from({ length: 50 }, (_, i) => day({ trade_date: new Date(Date.UTC(2026, 6, 1 + i)).toISOString().slice(0, 10) }));
    const p = pending(items, 73);
    expect(tasks(p)).toEqual([expect.objectContaining({ id: 'cathay:pending', title: '國泰對帳單 · 73 天待處理', when: '07/01 起', meta: null })]);
    expect(tasks(p)[0].wake.listed?.total).toBe(73);
    expect(Object.keys(tasks(p)[0].wake.listed?.items ?? {})).toHaveLength(50);
    expect(cathayNoteMore(p)).toBe(0);
    expect(cathayMore(p)).toBe(23);
  });

  it('3 listed of a cut list stay 3 rows and keep the unlisted note', () => {
    const p = pending(dates(3), 26);
    expect(tasks(p).map(t => t.id)).toEqual(['cathay:2026-10-20', 'cathay:2026-10-21', 'cathay:2026-10-22']);
    expect(cathayNoteMore(p)).toBe(23);
  });

  it('the run task still follows the folded task and is counted on its own', () => {
    const runs = { latest: run({ result: 'failed' }), latest_ok: null };
    const both = tasks(pending(dates(5)), runs);
    expect(both.map(t => t.id)).toEqual(['cathay:pending', 'cathay:run']);
    expect(summarize(both).total).toBe(2);
  });

  describe('snoozed folded task: wakes when a date is new since the snooze or a listed date changed', () => {
    const fold = (p: CathayPending): NotifTask => tasks(p)[0];
    const later = new Date(now.getTime() + 3_600_000);
    const until = new Date(now.getTime() + 86_400_000);
    const snoozed = (p: CathayPending) => snoozeEntry(fold(p), until);
    /** `n` consecutive dates from 2026-07-01 + `from` days: the server's oldest-first list. */
    const run50 = (from: number, n = 50) =>
      Array.from({ length: n }, (_, i) => day({ trade_date: new Date(Date.UTC(2026, 6, 1 + from + i)).toISOString().slice(0, 10) }));

    it('full list: nothing changed, or a date handled → stays snoozed', () => {
      const five = dates(5);
      const entry = snoozed(pending(five));
      expect(wakes(entry, fold(pending(five)), later)).toBe(false);
      expect(wakes(entry, fold(pending(five.slice(1))), later)).toBe(false);
      expect(wakes(entry, fold(pending(five.map(d => ({ ...d, last_at: '2026-10-30T06:41:00+08:00' })))), later)).toBe(false);
    });

    it('full list: a new date wakes it, also when another date was handled meanwhile (the number is the same)', () => {
      const five = dates(5);
      const entry = snoozed(pending(five));
      expect(wakes(entry, fold(pending([...five, day({ trade_date: '2026-10-25' })])), later)).toBe(true);
      expect(wakes(entry, fold(pending([...five.slice(1), day({ trade_date: '2026-10-25' })])), later)).toBe(true);
    });

    it('a date listed then and now whose status or reason changed wakes it', () => {
      const five = dates(5);
      const entry = snoozed(pending(five));
      expect(wakes(entry, fold(pending([{ ...five[0], status: 'mismatch' }, ...five.slice(1)])), later)).toBe(true);
      expect(wakes(entry, fold(pending([{ ...five[0], reason: 'unsupported_category' }, ...five.slice(1)])), later)).toBe(true);
      const cut = snoozed(pending(run50(0), 73));
      expect(wakes(cut, fold(pending([{ ...run50(0)[7], status: 'conflict' }, ...run50(0).filter((_, i) => i !== 7)], 73)), later)).toBe(true);
    });

    it('cut list: the oldest listed date is handled and an already pending date is listed in its place → stays snoozed', () => {
      // 50 oldest of 73 snoozed; day 1 handled: the answer is days 2–51 of 72. Day 51 was pending all along.
      const entry = snoozed(pending(run50(0), 73));
      expect(wakes(entry, fold(pending(run50(1), 72)), later)).toBe(false);
      // Three handled, three backfilled.
      expect(wakes(entry, fold(pending(run50(3), 70)), later)).toBe(false);
    });

    it('cut list: a listed date is handled while a new date arrives (the total is the same) → wakes', () => {
      const entry = snoozed(pending(run50(0), 73));
      expect(wakes(entry, fold(pending(run50(1), 73)), later)).toBe(true);
    });

    it('cut list: the total grew and the listed dates are the same → wakes', () => {
      const entry = snoozed(pending(run50(0), 73));
      expect(wakes(entry, fold(pending(run50(0), 74)), later)).toBe(true);
    });

    it('cut list: a new date older than the listed ones pushes one off the list → wakes', () => {
      const entry = snoozed(pending(run50(0), 73));
      expect(wakes(entry, fold(pending([day({ trade_date: '2026-06-30' }), ...run50(0, 49)], 74)), later)).toBe(true);
    });

    it('cut list: two unlisted dates handled and a date OLDER than the listed ones added → wakes (it would have been listed)', () => {
      // 07/01–08/19 of 73 snoozed. Now 06/30 and 07/01–08/18 of 72: the total fell by one and one date left the list.
      const entry = snoozed(pending(run50(0), 73));
      expect(wakes(entry, fold(pending([day({ trade_date: '2026-06-30' }), ...run50(0, 49)], 72)), later)).toBe(true);
    });

    it('cut list: a new date BETWEEN the listed ones wakes, whatever the total did', () => {
      const then = run50(0, 51).filter((_, i) => i !== 10);   // 50 listed, the 11th day of the run not pending
      const entry = snoozed(pending(then, 73));
      expect(wakes(entry, fold(pending(run50(0), 72)), later)).toBe(true);
      expect(wakes(entry, fold(pending(run50(0), 60)), later)).toBe(true);
    });

    it('cut list then, full list now: more later dates than were unlisted → wakes; as many → stays snoozed', () => {
      const entry = snoozed(pending(run50(0), 52));           // 2 unlisted
      expect(wakes(entry, fold(pending([...run50(4, 46), ...run50(60, 3)])), later)).toBe(true);
      expect(wakes(entry, fold(pending([...run50(4, 46), ...run50(60, 2)])), later)).toBe(false);
    });

    it('full list then, cut list now → wakes', () => {
      const entry = snoozed(pending(run50(0, 48)));
      expect(wakes(entry, fold(pending(run50(0), 53)), later)).toBe(true);
    });

    it('KNOWN BLIND SPOT: dates LATER than the listed ones become pending while at least as many UNLISTED dates are handled → stays snoozed until the snooze runs out', () => {
      const entry = snoozed(pending(run50(0), 73));
      // Day 73 handled, day 74 new: the answer is byte for byte the one the task was snoozed on.
      expect(wakes(entry, fold(pending(run50(0), 73)), later)).toBe(false);
      expect(wakes(entry, fold(pending(run50(0), 73)), until)).toBe(true);
      // The same with a listed date handled as well: the date listed in its place may be the new one or an old one.
      expect(wakes(entry, fold(pending(run50(1), 72)), later)).toBe(false);
      // Two unlisted dates handled, one later date new: the same 50 dates of 72.
      expect(wakes(entry, fold(pending(run50(0), 72)), later)).toBe(false);
    });

    it('not a blind spot: MORE later dates new than unlisted dates handled (1 handled, 2 new → the same 50 of 74) wakes, the total grew', () => {
      const entry = snoozed(pending(run50(0), 73));
      expect(wakes(entry, fold(pending(run50(0), 74)), later)).toBe(true);
    });

    it('the folded task never writes a snapshot the reader would refuse: whole numbers, total ≥ listed, also for an odd server total', () => {
      for (const total of [73, 73.5, 1e999, 49, -3]) {
        const listed = fold({ items: run50(0), total, truncated: true }).wake.listed!;
        expect(Number.isInteger(listed.total)).toBe(true);
        expect(listed.total).toBeGreaterThanOrEqual(Object.keys(listed.items).length);
        const entry = snoozeEntry(fold({ items: run50(0), total, truncated: true }), until);
        expect(parseSnoozes(JSON.stringify({ 'cathay:pending': entry }), later)).toEqual({ 'cathay:pending': entry });
      }
      expect(fold({ items: run50(0), total: 73.5, truncated: true }).title).toBe('國泰對帳單 · 73 天待處理');
    });

    it('a stored snooze without the listed dates (an older format) wakes the folded task: when in doubt, show it', () => {
      const task = fold(pending(dates(5)));
      const old = { ...snoozeEntry(task, until), wake: { count: 5, members: dates(5).map(d => `${d.trade_date}|held|`) } };
      expect(wakes(old, task, later)).toBe(true);
      expect(wakes({ ...old, wake: {} }, task, later)).toBe(true);
    });

    it('the snooze survives a round trip through storage, and a malformed one is dropped (the task shows)', () => {
      const p = pending(run50(0), 73);
      const entry = snoozed(p);
      const stored = parseSnoozes(JSON.stringify({ 'cathay:pending': entry }), later);
      expect(stored).toEqual({ 'cathay:pending': entry });
      expect(wakes(stored['cathay:pending'], fold(pending(run50(1), 72)), later)).toBe(false);
      expect(wakes(stored['cathay:pending'], fold(pending(run50(1), 73)), later)).toBe(true);
      for (const listed of [{ total: '73', items: {} }, { total: 73 }, { total: 73, items: ['2026-07-01'] }, { total: 73, items: { '2026-07-01': 1 } }, { total: 73, items: {} }, 'x', null]) {
        expect(parseSnoozes(JSON.stringify({ 'cathay:pending': { ...entry, wake: { listed } } }), later)).toEqual({});
      }
    });
  });
});

describe('cathayView', () => {
  it('healthy: runLine 今天 06:41 · 已匯入 1 份, no banner, no days', () => {
    expect(cathayView(NONE, okRuns, now)).toEqual({ state: 'ok', runLine: '今天 06:41 · 已匯入 1 份', banner: null,
      runDetails: null, lastOk: null, days: [], more: 0, dotLabel: null, pendingLabel: null });
  });

  it('files_seen 0 → 沒有新的對帳單; files_seen 3, posted 1 → … · 已匯入 1 份 · 收到 3 份', () => {
    expect(cathayView(NONE, { latest: run({ files_seen: 0, posted: 0 }), latest_ok: null }, now).runLine).toBe('今天 06:41 · 沒有新的對帳單');
    expect(cathayView(NONE, { latest: run({ files_seen: 3, posted: 1 }), latest_ok: null }, now).runLine).toBe('今天 06:41 · 已匯入 1 份 · 收到 3 份');
  });

  it('a held statement (files_seen 1, posted 0) never reads as 沒有新的對帳單: … · 已匯入 0 份 · 收到 1 份', () => {
    const line = cathayView(NONE, { latest: run({ files_seen: 1, posted: 0 }), latest_ok: null }, now).runLine;
    expect(line).toBe('今天 06:41 · 已匯入 0 份 · 收到 1 份');
  });

  it('failed: error banner with password_file in plain words, lastOk 上次成功 昨天 06:41, dotLabel 國泰對帳單匯入失敗', () => {
    const v = cathayView(NONE, { latest: run({ result: 'failed', code: 'password_file' }), latest_ok: run({ run_at: '2026-10-27T06:41:00+08:00' }) }, now);
    expect(v).toMatchObject({ state: 'failed', runLine: null, lastOk: '上次成功 昨天 06:41', dotLabel: '國泰對帳單匯入失敗',
      banner: { tone: 'error', heading: '國泰對帳單匯入失敗', detail: '今天 06:41 · 讀不到對帳單密碼檔' } });
  });

  it('latched: error banner; stale: warn banner; ok: dotLabel null', () => {
    const latched = cathayView(NONE, { latest: run({ result: 'latched' }), latest_ok: null }, now);
    expect(latched.banner).toEqual({ tone: 'error', heading: '國泰對帳單匯入已停用', detail: '今天 06:41 · 排程已停用，之後不會自動匯入' });
    const stale = cathayView(NONE, { latest: null, latest_ok: null }, now);
    expect(stale.banner).toEqual({ tone: 'warn', heading: '國泰對帳單今天沒有執行', detail: '06:40 的排程沒有回報 · 還沒有執行紀錄' });
    expect(stale.dotLabel).toBe('國泰對帳單今天沒有執行');
    expect(cathayView(NONE, okRuns, now).dotLabel).toBeNull();
  });

  it('failed with files_seen 3, posted 2: runDetails 最近一次執行：今天 06:41 · 失敗 · 收到 3 份 · 已匯入 2 份', () => {
    const v = cathayView(NONE, { latest: run({ result: 'failed', files_seen: 3, posted: 2 }), latest_ok: null }, now);
    expect(v.runDetails).toBe('最近一次執行：今天 06:41 · 失敗 · 收到 3 份 · 已匯入 2 份');
    expect(v.lastOk).toBeNull();
  });

  it('runDetails: latched → 已停用; stale after an ok run → 昨天 06:41 · 成功 · 收到 1 份 · 已匯入 1 份; no run → null; healthy → null', () => {
    expect(cathayView(NONE, { latest: run({ result: 'latched' }), latest_ok: null }, now).runDetails).toBe('最近一次執行：今天 06:41 · 已停用 · 收到 1 份 · 已匯入 1 份');
    const yest = run({ run_at: '2026-10-27T06:41:00+08:00' });
    expect(cathayView(NONE, { latest: yest, latest_ok: yest }, now).runDetails).toBe('最近一次執行：昨天 06:41 · 成功 · 收到 1 份 · 已匯入 1 份');
    expect(cathayView(NONE, { latest: null, latest_ok: null }, now).runDetails).toBeNull();
    expect(cathayView(NONE, okRuns, now).runDetails).toBeNull();
  });

  it('days: label, text and more', () => {
    const v = cathayView({ items: [day({ trade_date: '2026-10-28', status: 'conflict' })], total: 5, truncated: true }, okRuns, now);
    expect(v.days).toEqual([{ tradeDate: '2026-10-28', label: '10/28', text: '收到內容不同的同日對帳單' }]);
    expect(v.more).toBe(4);
  });

  it('pendingLabel: N 天的國泰對帳單待處理, N = the dates listed, or the server total when truncated; null without dates', () => {
    const two = [day({ trade_date: '2026-10-27' }), day({ trade_date: '2026-10-28' })];
    expect(cathayView({ items: two, total: 2, truncated: false }, okRuns, now).pendingLabel).toBe('2 天的國泰對帳單待處理');
    expect(cathayView({ items: two, total: 73, truncated: true }, okRuns, now).pendingLabel).toBe('73 天的國泰對帳單待處理');
    // An inconsistent answer (truncated, total below the items listed) never counts fewer than the dates shown.
    expect(cathayView({ items: two, total: 1, truncated: true }, okRuns, now).pendingLabel).toBe('2 天的國泰對帳單待處理');
    expect(cathayView(NONE, okRuns, now).pendingLabel).toBeNull();
  });
});
