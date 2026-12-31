## Why

Annualising returns over short windows (1 month, 3 months, year-to-date) magnifies small moves into extreme annualised percentages that are misleading at a glance (issue #609). For windows shorter than a year, showing the un-annualised period return over the span the XIRR actually covers gives a direct, intuitive measure of performance while keeping 1 year and lifetime (5Y) on the standard annualised XIRR basis.

## What Changes

- Backend (`services/stock-portfolio-service`):
  - Add pure helper `_period_return(xirr, first_day, last_day)` computing `(1 + xirr) ** (days / 365) - 1`, rounded to 6 decimal places, returning `None` when `xirr` is `None` or `days <= 0`.
  - Determine `days` from the date of the first cash flow in the window's flow list to today (the terminal flow):
    - Portfolio windows: the opening snapshot row's `opening_date` (which may lie before the nominal window start).
    - Holding windows: `window_start` when held before the window start, or the first in-window buy date when opened inside the window.
  - Expose new additive fields on `GET /api/portfolio/summary` while keeping all existing `portfolio_xirr*` and `xirr*` fields unchanged:
    - `PortfolioSummary`: `portfolio_period_return_1m`, `portfolio_period_return_3m`, `portfolio_period_return_ytd`, `portfolio_period_return_start_1m`, `portfolio_period_return_start_3m`, `portfolio_period_return_start_ytd`.
    - `StockHolding`: `period_return_1m`, `period_return_3m`, `period_return_ytd`.
  - Withheld (incomplete) windows return `None` for both the period return and its start date.
- Frontend (`frontend/src/app/components/portfolio/dashboard/`):
  - Add the new fields to `PortfolioSummary` and `StockHolding` models.
  - Add `selectedReturn(source)` returning `{ value, annualised }`: `1M`, `3M`, `YTD` read the period return (`annualised = false`); `1Y`, `5Y` read XIRR (`annualised = true`).
  - Summary KPI card: label 「期間報酬」 for `1M`/`3M`/`YTD` with `自 YYYY-MM-DD` in the meta line when `portfolio_period_return_start_*` is present, and 「年化報酬率 XIRR」 for `1Y`/`5Y`. Incomplete windows continue to show 「—」 with `資料不完整`; null period returns show 「—」 with aria-label referencing `期間報酬`.
  - Expanded holding detail cards: label 「期間報酬」 for `1M`/`3M`/`YTD` and 「XIRR」 for `1Y`/`5Y`.

## Impact

- Spec: `stock-portfolio-xirr` (one requirement added, dashboard UI requirement modified).
- Code: `services/stock-portfolio-service/app/services/portfolio_service.py`, `app/schemas/portfolio.py`, `tests/unit/test_period_return_609.py`; `frontend/src/app/models/portfolio.model.ts`, `frontend/src/app/components/portfolio/dashboard/dashboard.{ts,html,spec.ts}`.
- Stored data: none. Daily snapshots continue to store lifetime XIRR only.
