## 1. 國泰 pending dates

- [x] 1.1 More than three listed dates make one task `cathay:pending`: number of dates, range, kinds in a fixed order, 查看 to the import page card, no 已處理
- [x] 1.2 Three or fewer listed dates stay one task each
- [x] 1.3 A cut list: the server's total, 「MM/DD 起」, no kinds, no unlisted note on the page
- [x] 1.4 Snooze values (`NotifWake.listed`): the server's total and the listed dates with their status and reason; wake when a newly listed date is earlier than the latest date listed then (or the list then was whole), when the total's growth plus the dates gone from the list is above zero, or when a date listed then and now changed; a snooze stored without them wakes
- [x] 1.5 A stored snapshot with no listed date, a total that is not a whole number or a total below the listed dates is dropped; the folded task never writes one

## 2. Tests

- [x] 2.1 Source: 3, 4 and many dates, mixed kinds in any order, year end, cut list, run task after the folded task
- [x] 2.4 Snooze: full list (handled, new, handled and new, changed), cut list (backfill stays snoozed, handled and new wakes, total growth wakes, an older new date wakes), the unlisted swap that cannot be seen, an older stored snooze, storage round trip and malformed values
- [x] 2.5 Snooze: an older new date while the total fell, a new date between the listed ones, cut then full and full then cut, impossible stored snapshots, the writer's snapshot for an odd server total
- [x] 2.6 Snooze: later new dates against handled unlisted dates, both unequal cases (1 handled and 2 new wakes; 2 handled and 1 new stays snoozed)
- [x] 2.2 Service: the count for 3 against 4 dates, the 匯入 dot and the card view unchanged, the note for a cut list
- [x] 2.3 Page: one row with 查看 to `/portfolio/import#cathay`, counted once, no note

## 3. After the release

- [ ] 3.1 Archive this change once the SPA that carries it is live
