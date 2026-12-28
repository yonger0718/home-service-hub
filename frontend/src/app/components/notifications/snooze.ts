import { NotifListed, NotifSourceKey, NotifTask, NotifTier, NotifWake, SOURCE_NAMES, TIER_LABELS } from './notif-task';

/** 稍後提醒's choices (spec "Snooze on this device"). */
export type SnoozeOption = '3h' | 'tomorrow' | 'monday';

export const SNOOZE_OPTIONS: readonly { readonly value: SnoozeOption; readonly label: string }[] = [
  { value: '3h', label: '3 小時後' },
  { value: 'tomorrow', label: '明天 09:00' },
  { value: 'monday', label: '下週一 09:00' },
];

/** The `localStorage` key (device-local; never sent to the server). */
export const SNOOZE_KEY = 'hh-notif-snooze';

/** One snoozed task: until when, and what it looked like when snoozed (the wake rule compares against it). */
export interface SnoozeEntry {
  readonly until: string;
  readonly tier: NotifTier;
  readonly from: NotifSourceKey;
  readonly wake: NotifWake;
}

export type SnoozeMap = Readonly<Record<string, SnoozeEntry>>;

const HOUR = 3_600_000;

/**
 * The option's end in the device's local time: 3 小時後 = now + 3 h; 明天 09:00 = the next calendar day at 09:00;
 * 下週一 09:00 = the first Monday strictly after today, 09:00 (from a Monday: the next week's).
 */
export function snoozeUntil(option: SnoozeOption, now: Date): Date {
  if (option === '3h') {
    return new Date(now.getTime() + 3 * HOUR);
  }
  const days = option === 'tomorrow' ? 1 : (8 - now.getDay()) % 7 || 7;
  return new Date(now.getFullYear(), now.getMonth(), now.getDate() + days, 9, 0);
}

const pad = (n: number) => String(n).padStart(2, '0');

/** `10/24 13:00` (local time). */
export function untilText(until: Date): string {
  return `${pad(until.getMonth() + 1)}/${pad(until.getDate())} ${pad(until.getHours())}:${pad(until.getMinutes())}`;
}

const WEEKDAYS = '日一二三四五六';

/**
 * The option's hint in the menu (owner design review 2026-11-26): `10/24（六）13:00` for 3 小時後, the date and
 * weekday alone (`10/25（日）`) for the 09:00 options, whose label already says the time.
 */
export function optionHint(option: SnoozeOption, until: Date): string {
  const day = `${pad(until.getMonth() + 1)}/${pad(until.getDate())}（${WEEKDAYS[until.getDay()]}）`;
  return option === '3h' ? `${day}${pad(until.getHours())}:${pad(until.getMinutes())}` : day;
}

export interface SnoozeChoice {
  readonly value: SnoozeOption;
  readonly label: string;
  readonly until: Date;
  readonly hint: string;
}

/** The menu at `now`: on a Sunday 下週一 09:00 is the same time as 明天 09:00, so only 明天 09:00 is offered. */
export function snoozeChoices(now: Date): SnoozeChoice[] {
  const choices = SNOOZE_OPTIONS.map((o) => {
    const until = snoozeUntil(o.value, now);
    return { value: o.value, label: o.label, until, hint: optionHint(o.value, until) };
  });
  const tomorrow = choices.find((c) => c.value === 'tomorrow')!.until.getTime();
  return choices.filter((c) => c.value !== 'monday' || c.until.getTime() !== tomorrow);
}

export function snoozeEntry(task: NotifTask, until: Date): SnoozeEntry {
  return { until: until.toISOString(), tier: task.tier, from: task.from, wake: task.wake };
}

/**
 * A list the server may cut (`NotifWake.listed`): whether an item is provably new since the snooze, or an item listed
 * then and now changed its state. The server lists the FIRST items in id order (the 國泰 dates: the oldest), so:
 *
 * 1. an item listed now and not then, which sorts before the last item listed then, is new: had it been pending it
 *    would have been listed (when the snapshot was the whole list, any item not in it is new);
 * 2. `growth + gone > 0` means at least one new item, where `gone` items were listed then and are not now (each was
 *    handled, or pushed off the list by an earlier new item) and `growth` is `is.total − was.total`;
 * 3. an item listed then and now with another state.
 *
 * An item merely listed in place of a handled one (after the old last item; gone 1, growth −1) is none of these.
 * Still invisible: items after the old last item become pending while at least as many unlisted items are handled,
 * and no other condition holds (more new ones than handled ones wake through 2).
 */
function listedWakes(was: NotifListed, is: NotifListed): boolean {
  const then = Object.keys(was.items);
  // No stored value reaches here empty (`isListed`), and no task writes one; when in doubt, show the task.
  if (then.length === 0) return true;
  const whole = was.total <= then.length;
  const last = then.reduce((a, b) => (a > b ? a : b));
  const listedNew = Object.keys(is.items).some((id) => !Object.hasOwn(was.items, id) && (whole || id < last));
  const gone = then.filter((id) => !Object.hasOwn(is.items, id)).length;
  return (
    listedNew ||
    is.total - was.total + gone > 0 ||
    then.some((id) => Object.hasOwn(is.items, id) && is.items[id] !== was.items[id])
  );
}

/**
 * Whether a snoozed task comes back now: its time has passed; it became 已逾期 (owner ruling 2026-11-25); its count
 * grew (a lower count does not wake); its amount or due date changed; one of its members is new; its key changed; or
 * its `listed` says so (`listedWakes`). A value absent on either side never wakes, except `listed`: a task that has
 * it wakes from a snooze stored without it (when in doubt, show the task).
 */
export function wakes(entry: SnoozeEntry, task: NotifTask, now: Date): boolean {
  if (now.getTime() >= Date.parse(entry.until)) {
    return true;
  }
  if (task.tier === 'overdue' && entry.tier !== 'overdue') {
    return true;
  }
  const was = entry.wake;
  const is = task.wake;
  const both = <K extends keyof NotifWake>(key: K) => was[key] !== undefined && is[key] !== undefined;
  return (
    (both('count') && is.count! > was.count!) ||
    (both('amount') && is.amount !== was.amount) ||
    (both('due') && is.due !== was.due) ||
    (both('members') && is.members!.some((id) => !was.members!.includes(id))) ||
    (both('key') && is.key !== was.key) ||
    (is.listed !== undefined && (was.listed === undefined || listedWakes(was.listed, is.listed)))
  );
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

/** A snapshot a task can have written: at least one item, a whole total that is not below the items listed. */
function isListed(v: unknown): v is NotifListed {
  if (!isRecord(v) || !isRecord(v['items'])) return false;
  const states = Object.values(v['items']);
  return (
    states.length > 0 &&
    states.every((state) => typeof state === 'string') &&
    Number.isInteger(v['total']) &&
    (v['total'] as number) >= states.length
  );
}

function isWake(v: unknown): v is NotifWake {
  if (!isRecord(v)) return false;
  const { count, amount, due, members, key, listed } = v;
  return (
    (listed === undefined || isListed(listed)) &&
    (count === undefined || (typeof count === 'number' && Number.isFinite(count))) &&
    (amount === undefined || typeof amount === 'string') &&
    (due === undefined || typeof due === 'string') &&
    (key === undefined || typeof key === 'string') &&
    (members === undefined || (Array.isArray(members) && members.every((m) => typeof m === 'string')))
  );
}

function isEntry(v: unknown): v is SnoozeEntry {
  return (
    isRecord(v) &&
    typeof v['until'] === 'string' &&
    Number.isFinite(Date.parse(v['until'])) &&
    typeof v['tier'] === 'string' &&
    Object.hasOwn(TIER_LABELS, v['tier']) &&
    typeof v['from'] === 'string' &&
    Object.hasOwn(SOURCE_NAMES, v['from']) &&
    isWake(v['wake'])
  );
}

/** The stored map: a corrupt value reads as `{}`; malformed and expired entries are dropped. */
export function parseSnoozes(raw: string | null, now: Date): SnoozeMap {
  if (!raw) return {};
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return {};
  }
  if (!isRecord(parsed)) return {};
  const out: Record<string, SnoozeEntry> = {};
  for (const [id, value] of Object.entries(parsed)) {
    if (isEntry(value) && Date.parse(value.until) > now.getTime()) {
      out[id] = value;
    }
  }
  return out;
}
