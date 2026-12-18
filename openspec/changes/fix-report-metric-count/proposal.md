## Why

The custom report page's 每筆平均 card (and the 合計 card foot without a comparison) divided the chosen metric's period total by `totals.count`, which counts every counted entry in the period across both expense and income. For `metric=expense` in a period that also has income entries, the average was diluted and the entry count exceeded the table's 合計 row; summing the table's row counts cannot replace it because `group_by=tag` counts multi-tag entries once per tag.

## What Changes

- Add `totals.metric_count` (and `compare.totals.metric_count` when `compare` is set) to `GET /reports/breakdown`: the number of rated entries matching the requested metric's row filter, counting each entry once regardless of grouping (reusing `totals.count` for `net` and `count`).
- Expose optional `metric_count?: number` on `BreakdownTotals` in the SPA, update `CustomReportComponent` to read `totals.metric_count ?? totals.count`, and keep `sample-report-data.ts` consistent.
- Add API integration tests and SPA unit tests covering mixed expense/income periods, multi-tag entries, comparison windows, and the absent-field fallback.

## Impact

- **API**: `services/accounting-service/app/schemas/reports.py`, `services/accounting-service/app/services/report_service.py`, `services/accounting-service/tests/integration/reports/test_breakdown_api.py`, `services/accounting-service/README.md`.
- **Frontend**: `frontend/src/app/models/reports.model.ts`, `frontend/src/app/components/accounting/reports/custom-report.ts`, `frontend/src/app/components/accounting/reports/sample-report-data.ts`, `frontend/src/app/components/accounting/reports/custom-report.spec.ts`.
- **Data / Migration**: none.
