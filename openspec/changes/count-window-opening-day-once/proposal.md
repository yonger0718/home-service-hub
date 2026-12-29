## Why

The portfolio's windowed XIRR (`portfolio_xirr_1m`, `_3m`, `_1y`, `_ytd`) opens a window with a `portfolio_snapshot` row and then added every flow dated from the window's first day on. A snapshot row is an end-of-day figure, so when a row exists for the first day, a buy of that day is in the row's market value and was added again as a flow, and a sell of that day was out of the value and added as an inflow on top (issue #608). When the row was older than the first day, the trades after the row and before the first day were in neither.

With invented numbers: the first day's row holds 1,000 of market value, 400 of which were bought that day. The window was computed as if 1,400 had been put in for a position worth 1,000.

The error lasts one day per trade and per window, the day the trade is exactly one month, three months or one year back, and comes back each time such a date comes round.

## What Changes

- The opening value of a portfolio window is dated the day of the snapshot row it comes from, not the window's first day.
- The flows of a portfolio window are the trades and dividends dated after the row's day, up to and including today. What happened on the row's day is in the row.
- Nothing else changes: which row opens a window (the latest on or before the first day, at most 7 days back), a window with no such row (`null`), a window whose row left a holding out (`null` and listed in `portfolio_xirr_incomplete`), the lifetime `portfolio_xirr`, and the per-holding windows. A per-holding window opens with the quantity held before the first day, so there the first day's trades are flows and were always counted once.

A window whose row is on its first day and that has no flow on that day gives the figure it gave before.

## Impact

- Spec: `stock-portfolio-xirr` (the portfolio-level requirement modified).
- Code: `services/stock-portfolio-service/app/services/portfolio_service.py` (`_calculate_windowed_xirr`, the portfolio windows in `get_portfolio_summary`), tests. No schema change, no response key changed.
- Stored data: none. The windows are computed when the summary is read.
