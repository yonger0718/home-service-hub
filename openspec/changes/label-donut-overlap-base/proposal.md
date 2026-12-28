## Why

In a saved report drawn as 圓環 and grouped by 標籤, an entry with several tags counts once in each of its tag rows (`overlapping: true`). The centre of the ring shows 合計 from `totals` (each entry once) while the arcs and the legend shares come from the rows, which add up to more. The table already notes this under its 合計 row, but nothing next to the ring says what the ring's 100 % is, so the centre and the arcs read as contradicting each other (issue #256).

## What Changes

- The arcs keep taking their shares from the rows added up, so the ring is always exactly one circle (this is what the code already did; it is now specified and tested for overlapping rows).
- When the rows overlap, a line next to the ring reads 「合計依標籤計」 followed by the rows added up, and the ring names that line as its description for assistive technology. The centre stays 合計 from `totals`.
- The legend shares use the same base as the arcs (the rows added up).
- Nothing changes for a ring whose rows do not overlap, nor for 總覽 (its breakdown is by category and never overlaps).

Owner ruling 2026-12-27: option 1 of issue #256.

## Impact

- Spec: `frontend-accounting-reports` (one added requirement).
- Code: `frontend/src/app/components/accounting/reports/custom-report.{ts,html,scss}`, a comment in `report-math.ts`, tests. No API change.
