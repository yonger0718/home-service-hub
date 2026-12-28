## Why

Below 760 px a collapsed holdings row shows the day change as the per-share amount and hides its percent (issue #162). The amount is the wider of the two for a high-priced share and says less at a glance: the percent is what compares one holding with the next.

## What Changes

- Below 760 px the day change of a collapsed holdings row is the percent alone, without brackets. The per-share amount is not shown there; from 760 px up the row is unchanged (`amount (percent)`).
- The percent takes the trend colour of what it prints: a percent that prints `0.0%` is not coloured, whatever the amount's sign. The separator before it takes the same colour.
- A missing percent reads — and is not coloured.

Owner ruling 2026-12-27: issue #162, "the phone holdings row shows the day-change percent instead of the amount".

Not in this change: the rest of the issue's density question. A row whose amounts carry an ISO code twice can still cut the day change short at 390 px, and more rows do at 360 px; the percent is about as long as a small per-share amount, so it does not settle that.

## Impact

- Spec: `frontend-portfolio-dashboard` (requirement "Phone summary density" modified).
- Code: `frontend/src/app/components/portfolio/dashboard/dashboard.{ts,html,scss}`, tests. No API change.
