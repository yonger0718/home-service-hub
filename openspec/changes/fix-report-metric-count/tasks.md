## 1. Accounting report breakdown `metric_count`

- [x] Add `metric_count: int` to `BreakdownTotalsOut` and compute it in `report_service.breakdown` and `_compare`
- [x] Add integration tests in `tests/integration/reports/test_breakdown_api.py` for mixed expense/income, multi-tag entries, and `compare.totals.metric_count`
- [x] Document `metric_count` in `services/accounting-service/README.md`
- [x] Add optional `metric_count?: number` to `BreakdownTotals`, switch `CustomReportComponent.count` to `totals.metric_count ?? totals.count`, and update `sample-report-data.ts`
- [x] Add `custom-report.spec.ts` tests for `metric_count` and fallback when absent
