## 1. 國泰 pending dates

- [x] 1.1 More than three listed dates make one task `cathay:pending`: number of dates, range, kinds in a fixed order, 查看 to the import page card, no 已處理
- [x] 1.2 Three or fewer listed dates stay one task each
- [x] 1.3 A cut list: the server's total, 「MM/DD 起」, no kinds, no unlisted note on the page
- [x] 1.4 Snooze values: the number and one member per date with its status and reason

## 2. Tests

- [x] 2.1 Source: 3, 4 and many dates, mixed kinds in any order, year end, cut list, run task after the folded task, snooze wake rules
- [x] 2.2 Service: the count for 3 against 4 dates, the 匯入 dot and the card view unchanged, the note for a cut list
- [x] 2.3 Page: one row with 查看 to `/portfolio/import#cathay`, counted once, no note

## 3. After the release

- [ ] 3.1 Archive this change once the SPA that carries it is live
