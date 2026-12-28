## 1. One rule for a schedule's due periods

- [x] 1.1 Move the grouping of the 通知 page's schedule tasks into a shared pure function; the tasks are built from it and stay the same
- [x] 1.2 近期到期 builds one row per group with a due period, with the page's title for more than one period and the sum
- [x] 1.3 A period due later keeps its own row; a partly posted period makes no row

## 2. Tests

- [x] 2.1 The 通知 page's schedule tests pass unchanged
- [x] 2.2 Merged row: three overdue periods; overdue plus today; one period; first-currency sum
- [x] 2.3 Same queue through both: one row per schedule task with a due period, same id, same count

## 3. After the release

- [ ] 3.1 Archive this change once the SPA that carries it is live
