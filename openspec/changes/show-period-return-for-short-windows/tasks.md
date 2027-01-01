## 1. Backend

- [x] 1.1 Extract `_windowed_flows` and `_windowed_first_day` in `portfolio_service.py` without changing how XIRR is computed
- [x] 1.2 Add `_period_return(xirr, first_day, last_day)` helper
- [x] 1.3 Add `portfolio_period_return_1m/_3m/_ytd`, `portfolio_period_return_start_1m/_3m/_ytd`, and holding `period_return_1m/_3m/_ytd` to `app/schemas/portfolio.py` and populate them in `get_portfolio_summary`
- [x] 1.4 Add unit tests in `tests/unit/test_period_return_609.py`

## 2. Frontend

- [x] 2.1 Add the new period-return fields to `frontend/src/app/models/portfolio.model.ts`
- [x] 2.2 Add `selectedReturn`, `selectedPortfolioReturn`, and `selectedPeriodReturnStart` to `dashboard.ts`
- [x] 2.3 Update summary KPI card and expanded holding card in `dashboard.html` to show 「期間報酬」 and start date for `1M`/`3M`/`YTD` and keep 「年化報酬率 XIRR」 / 「XIRR」 for `1Y`/`5Y`
- [x] 2.4 Add and update unit tests in `dashboard.spec.ts`

## 3. Verification

- [x] 3.1 Validate OpenSpec change with `openspec validate show-period-return-for-short-windows --strict`
- [ ] 3.2 Run Angular dashboard unit tests and backend pytest suite in CI / local dev environment
