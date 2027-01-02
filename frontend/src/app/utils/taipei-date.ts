/** Calendar days belong to Taipei, regardless of the browser or host time zone. */
const taipeiDay = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit',
});

export function taipeiDateString(date: Date): string {
  const parts = taipeiDay.formatToParts(date);
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find(p => p.type === type)!.value;
  return `${part('year')}-${part('month')}-${part('day')}`;
}

export function todayTaipei(): string {
  return taipeiDateString(new Date());
}

/** Date pickers consume browser-local parts: this is a calendar selection, not an instant. */
export function todayTaipeiForPicker(): Date {
  const [year, month, day] = todayTaipei().split('-').map(Number);
  return new Date(year, month - 1, day);
}
