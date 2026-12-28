## Why

In a saved report drawn as 圓環 and grouped by 標籤, an entry with several tags counts once in each of its tag rows (`overlapping: true`). The centre of the ring shows 合計 from `totals` (each entry once) while the arcs and the legend shares come from the rows, which add up to more. The table already notes this under its 合計 row, but nothing next to the ring says what the ring's 100 % is, so the centre and the arcs read as contradicting each other (issue #256).

## What Changes

- The ring has one base: the rows drawn on it added up, i.e. the rows above zero. The arcs already divided by it (so the ring is always exactly one circle); the legend shares now divide by it too, and a zero or negative row, which takes no share of the ring, reads —.
- When the rows overlap and the base is above zero, a line next to the ring reads 「合計依標籤計」 followed by that base, and the ring names that line as its description for assistive technology. When rows are left off the ring the same line counts them: 「（不含 N 項零或負值）」. The centre stays 合計 from `totals`.
- The table's 合計 row is unchanged (the rows netted). It differs from the ring's base only when a row is zero or negative.
- With only positive rows nothing changes for a ring whose rows do not overlap. With a zero or negative row its legend changes as above (the shares used to divide by the netted sum, which did not match the arcs). 總覽 is not touched: its donut is by category and has its own list.

Owner ruling 2026-12-27: option 1 of issue #256.

## Impact

- Spec: `frontend-accounting-reports` (one added requirement).
- Code: `frontend/src/app/components/accounting/reports/custom-report.{ts,html,scss}`, `report-math.ts` (`donutBase`, `donutShare`), tests. No API change.
