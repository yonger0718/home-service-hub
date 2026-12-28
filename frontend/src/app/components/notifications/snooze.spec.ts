import { NotifTask, NotifWake } from './notif-task';
import { SNOOZE_OPTIONS, SnoozeEntry, optionHint, parseSnoozes, snoozeChoices, snoozeEntry, snoozeUntil, untilText, wakes } from './snooze';

/** Local time (the device clock), so the tests hold in any TZ. */
const at = (y: number, mo: number, d: number, h = 10, mi = 0) => new Date(y, mo - 1, d, h, mi);
const SAT = at(2026, 10, 24); // Saturday 10:00

function task(over: Partial<NotifTask> = {}): NotifTask {
  return {
    id: 'sched:7',
    source: 'ledger',
    from: 'schedules',
    tier: 'today',
    icon: '🔁',
    title: '測試月費',
    when: '今天',
    meta: null,
    amount: null,
    progress: null,
    primary: { label: '入帳', route: '/x' },
    secondary: [],
    sortKey: '2026-10-24',
    wake: { count: 3 },
    ...over,
  };
}

const entry = (wake: NotifWake, over: Partial<SnoozeEntry> = {}): SnoozeEntry => ({
  until: at(2026, 10, 25, 9).toISOString(),
  tier: 'today',
  from: 'schedules',
  wake,
  ...over,
});

describe('snooze options', () => {
  it('labels are 3 小時後, 明天 09:00, 下週一 09:00', () => {
    expect(SNOOZE_OPTIONS.map((o) => o.label)).toEqual(['3 小時後', '明天 09:00', '下週一 09:00']);
  });

  it('3 小時後 is now + 3 h', () => {
    expect(snoozeUntil('3h', SAT)).toEqual(at(2026, 10, 24, 13));
  });

  it('明天 09:00 is the next calendar day, also late at night', () => {
    expect(snoozeUntil('tomorrow', SAT)).toEqual(at(2026, 10, 25, 9));
    expect(snoozeUntil('tomorrow', at(2026, 10, 24, 23, 30))).toEqual(at(2026, 10, 25, 9));
    expect(snoozeUntil('tomorrow', at(2026, 10, 31, 12))).toEqual(at(2026, 11, 1, 9));
  });

  it('下週一 09:00 is the first Monday after today: from Saturday, Sunday and Monday', () => {
    expect(snoozeUntil('monday', SAT)).toEqual(at(2026, 10, 26, 9));
    expect(snoozeUntil('monday', at(2026, 10, 25, 20))).toEqual(at(2026, 10, 26, 9));
    expect(snoozeUntil('monday', at(2026, 10, 26, 8))).toEqual(at(2026, 11, 2, 9));
  });

  it('option hints: the date and weekday; the time only for 3 小時後 (owner design review 2026-11-26)', () => {
    expect(optionHint('3h', at(2026, 10, 24, 13))).toBe('10/24（六）13:00');
    expect(optionHint('tomorrow', at(2026, 10, 25, 9))).toBe('10/25（日）');
    expect(optionHint('monday', at(2026, 10, 26, 9))).toBe('10/26（一）');
  });

  it('snoozeChoices: three options with their end and hint; on a Sunday 下週一 09:00 is 明天 09:00, so only 明天 09:00 shows', () => {
    expect(snoozeChoices(SAT)).toEqual([
      { value: '3h', label: '3 小時後', until: at(2026, 10, 24, 13), hint: '10/24（六）13:00' },
      { value: 'tomorrow', label: '明天 09:00', until: at(2026, 10, 25, 9), hint: '10/25（日）' },
      { value: 'monday', label: '下週一 09:00', until: at(2026, 10, 26, 9), hint: '10/26（一）' },
    ]);
    const sun = at(2026, 10, 25, 10);
    expect(snoozeChoices(sun).map((c) => [c.value, c.hint])).toEqual([
      ['3h', '10/25（日）13:00'],
      ['tomorrow', '10/26（一）'],
    ]);
  });

  it('untilText is MM/DD HH:mm in local time', () => {
    expect(untilText(at(2026, 10, 24, 13))).toBe('10/24 13:00');
    expect(untilText(at(2026, 11, 2, 9, 5))).toBe('11/02 09:05');
  });
});

describe('wakes', () => {
  const now = SAT;

  it('stays asleep with the same values; wakes once the time has passed', () => {
    expect(wakes(entry({ count: 3 }), task(), now)).toBe(false);
    expect(wakes(entry({ count: 3 }), task(), at(2026, 10, 25, 9))).toBe(true);
  });

  it('count: more wakes, fewer does not (owner ruling)', () => {
    expect(wakes(entry({ count: 3 }), task({ wake: { count: 4 } }), now)).toBe(true);
    expect(wakes(entry({ count: 3 }), task({ wake: { count: 2 } }), now)).toBe(false);
  });

  it('amount or due change wakes, either way', () => {
    const bill = (w: NotifWake) => task({ id: 'bill:1:2026-10-24', from: 'bills', wake: w });
    expect(wakes(entry({ amount: '1000', due: '2026-10-24' }, { from: 'bills' }), bill({ amount: '900', due: '2026-10-24' }), now)).toBe(true);
    expect(wakes(entry({ amount: '1000', due: '2026-10-24' }, { from: 'bills' }), bill({ amount: '1000', due: '2026-10-27' }), now)).toBe(true);
    expect(wakes(entry({ amount: '1000', due: '2026-10-24' }, { from: 'bills' }), bill({ amount: '1000', due: '2026-10-24' }), now)).toBe(false);
  });

  it('members: a new id wakes, a removed one does not', () => {
    const div = (m: string[]) => task({ id: 'div', from: 'dividends', tier: 'confirm', wake: { members: m } });
    const e = entry({ members: ['1', '2'] }, { from: 'dividends', tier: 'confirm' });
    expect(wakes(e, div(['1', '2', '3']), now)).toBe(true);
    expect(wakes(e, div(['2', '3']), now)).toBe(true);
    expect(wakes(e, div(['1']), now)).toBe(false);
  });

  it('key change wakes', () => {
    expect(wakes(entry({ key: 'held|a' }), task({ wake: { key: 'mismatch|a' } }), now)).toBe(true);
    expect(wakes(entry({ key: 'held|a' }), task({ wake: { key: 'held|a' } }), now)).toBe(false);
  });

  it('becoming 已逾期 wakes (owner ruling); already overdue or another tier does not', () => {
    expect(wakes(entry({ count: 3 }), task({ tier: 'overdue' }), now)).toBe(true);
    expect(wakes(entry({ count: 3 }, { tier: 'overdue' }), task({ tier: 'overdue' }), now)).toBe(false);
    expect(wakes(entry({ count: 3 }, { tier: 'confirm' }), task({ tier: 'confirm' }), now)).toBe(false);
  });

  it('a field absent on either side never wakes', () => {
    expect(wakes(entry({}), task({ wake: { count: 9 } }), now)).toBe(false);
    expect(wakes(entry({ count: 3 }), task({ wake: {} }), now)).toBe(false);
  });

  describe('listed (a list the server may cut, #421)', () => {
    const L = (total: number, ...ids: string[]) => ({ listed: { total, items: Object.fromEntries(ids.map(id => [id, 's'])) } });
    const woken = (was: NotifWake, is: NotifWake) => wakes(entry(was), task({ wake: is }), now);

    it.each([
      ['nothing changed', L(9, 'a', 'b', 'c'), L(9, 'a', 'b', 'c'), false],
      ['one handled, one backfilled (gone 1, total −1)', L(9, 'a', 'b', 'c'), L(8, 'b', 'c', 'd'), false],
      ['one handled on a full list', L(3, 'a', 'b', 'c'), L(2, 'b', 'c'), false],
      ['the total grew', L(9, 'a', 'b', 'c'), L(10, 'a', 'b', 'c'), true],
      ['one listed handled, one new (gone 1, total the same)', L(9, 'a', 'b', 'c'), L(9, 'b', 'c', 'd'), true],
      ['two handled, one new (gone 2, total −1)', L(9, 'a', 'b', 'c'), L(8, 'c', 'd', 'e'), true],
      ['an unlisted one handled and a later one new: not visible', L(9, 'a', 'b', 'c'), L(9, 'a', 'b', 'c'), false],
      ['two unlisted handled and one later one new: not visible', L(9, 'a', 'b', 'c'), L(8, 'a', 'b', 'c'), false],
      ['one unlisted handled and two later ones new: the total grew', L(9, 'a', 'b', 'c'), L(10, 'a', 'b', 'c'), true],
    ] as const)('%s → %s', (_name, was, is, expected) => {
      expect(woken(was, is)).toBe(expected);
    });

    it.each([
      // Cut snapshot b–d of 9. `a` sorts before the last item listed then, so it would have been listed: it is new.
      ['two unlisted handled, one new before the old cutoff (gone 1, total −1)', L(9, 'b', 'c', 'd'), L(8, 'a', 'b', 'c'), true],
      ['a new item between the items listed then, total the same or lower', L(9, 'a', 'c', 'd'), L(8, 'a', 'b', 'c'), true],
      // `e` sorts after the old cutoff: it may have been pending and unlisted all along.
      ['a listed one handled, a later one listed in its place', L(9, 'b', 'c', 'd'), L(8, 'c', 'd', 'e'), false],
      // Full snapshot (total = listed): every pending item was listed, so any other item is new, whatever its place.
      ['full then, one handled and a later one new', L(3, 'a', 'b', 'c'), L(3, 'b', 'c', 'd'), true],
      ['full then, cut now', L(3, 'a', 'b', 'c'), L(5, 'a', 'b', 'c'), true],
      // Cut then (2 unlisted), full now: 3 later items cannot all be the 2 unlisted ones; 2 can.
      ['cut then, full now, more later items than were unlisted', L(5, 'a', 'b', 'c'), L(4, 'c', 'd', 'e', 'f'), true],
      ['cut then, full now, as many later items as were unlisted', L(5, 'a', 'b', 'c'), L(3, 'c', 'd', 'e'), false],
    ] as const)('%s → %s', (_name, was, is, expected) => {
      expect(woken(was, is)).toBe(expected);
    });

    it('an empty snapshot in memory wakes (no task writes one)', () => {
      expect(woken({ listed: { total: 9, items: {} } }, L(9, 'a', 'b', 'c'))).toBe(true);
    });

    it('a stored listed that cannot be a real snapshot is dropped, so the task shows', () => {
      const good = { until: at(2026, 10, 25, 9).toISOString(), tier: 'system', from: 'cathay', wake: L(9, 'a', 'b', 'c') };
      const stored = (listed: unknown) => parseSnoozes(JSON.stringify({ x: { ...good, wake: { listed } } }), now);
      expect(stored(good.wake.listed)).toEqual({ x: good });
      expect(stored({ total: 3, items: { a: 's', b: 's', c: 's' } })).toEqual({ x: { ...good, wake: L(3, 'a', 'b', 'c') } });
      for (const bad of [
        { total: 73, items: {} },                        // nothing listed
        { total: 0, items: {} },
        { total: 2, items: { a: 's', b: 's', c: 's' } }, // fewer in all than listed
        { total: 3.5, items: { a: 's', b: 's', c: 's' } },
        { total: -1, items: { a: 's' } },
        { total: 1e999, items: { a: 's' } },
      ]) {
        expect(stored(bad)).toEqual({});
      }
    });

    it('a state change wakes only for an item listed then and now', () => {
      const was = { listed: { total: 9, items: { a: 's', b: 's' } } };
      expect(woken(was, { listed: { total: 9, items: { a: 's', b: 't' } } })).toBe(true);
      // `c` is listed for the first time (in place of the handled `a`): its state is not a change.
      expect(woken(was, { listed: { total: 8, items: { b: 's', c: 't' } } })).toBe(false);
    });

    it('a task with listed wakes from a snooze stored without it; a task without listed ignores a stored one', () => {
      expect(woken({ count: 3 }, L(3, 'a'))).toBe(true);
      expect(woken({}, L(3, 'a'))).toBe(true);
      expect(woken(L(3, 'a'), { count: 3 })).toBe(false);
    });
  });

  it('snoozeEntry keeps until, tier, source and wake', () => {
    const until = at(2026, 10, 24, 13);
    expect(snoozeEntry(task(), until)).toEqual({ until: until.toISOString(), tier: 'today', from: 'schedules', wake: { count: 3 } });
  });
});

describe('a snoozed balance alert (add-balance-alerts D6)', () => {
  const now = at(2026, 10, 24, 12);
  const alert = (over: Partial<NotifTask> = {}) =>
    task({ id: 'balance:3', from: 'balance', title: '國泰活存 餘額偏低', when: '剩 $3,200', meta: '提醒值 $5,000', wake: { key: '5000' }, ...over });
  const snoozed = snoozeEntry(alert(), at(2026, 10, 25, 9));

  it('stores the threshold as its only wake value', () => {
    expect(snoozed).toEqual({ until: at(2026, 10, 25, 9).toISOString(), tier: 'today', from: 'balance', wake: { key: '5000' } });
  });

  it('stays hidden while only the balance moves; a new threshold wakes it', () => {
    expect(wakes(snoozed, alert({ when: '剩 $900' }), now)).toBe(false);
    expect(wakes(snoozed, alert({ when: '剩 −$1,200' }), now)).toBe(false);
    expect(wakes(snoozed, alert({ meta: '提醒值 $4,000', wake: { key: '4000' } }), now)).toBe(true);
    expect(wakes(snoozed, alert(), at(2026, 10, 25, 9))).toBe(true); // its time has come
  });

  it('survives the stored round trip (`balance` is a known source)', () => {
    expect(parseSnoozes(JSON.stringify({ 'balance:3': snoozed }), now)).toEqual({ 'balance:3': snoozed });
  });
});

describe('parseSnoozes', () => {
  const good = entry({ count: 3 });

  it('reads a stored map and drops expired entries', () => {
    const raw = JSON.stringify({ 'sched:7': good, 'sched:8': { ...good, until: at(2026, 10, 24, 9).toISOString() } });
    expect(parseSnoozes(raw, SAT)).toEqual({ 'sched:7': good });
  });

  it('corrupt or empty values read as nothing', () => {
    expect(parseSnoozes(null, SAT)).toEqual({});
    expect(parseSnoozes('{', SAT)).toEqual({});
    expect(parseSnoozes('[]', SAT)).toEqual({});
    expect(parseSnoozes('"x"', SAT)).toEqual({});
  });

  it('drops malformed entries and keeps the rest', () => {
    const raw = JSON.stringify({
      a: { ...good, until: 'nope' },
      b: { ...good, tier: 'sometime' },
      c: { ...good, from: 'nowhere' },
      c2: { ...good, from: 'toString' },
      b2: { ...good, tier: 'constructor' },
      d: { ...good, wake: null },
      e: { ...good, wake: { count: '3' } },
      f: { ...good, wake: { members: [1] } },
      g: 'x',
      ok: good,
    });
    expect(parseSnoozes(raw, SAT)).toEqual({ ok: good });
  });
});
