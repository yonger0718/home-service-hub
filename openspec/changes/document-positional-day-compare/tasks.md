## 1. Spec

- [x] 1.1 Add the requirement "Day rows compare by position" to `accounting-reports`, each statement checked against `report_service._compare`, `_bucket_starts` and `report_rules.compare_window`

## 2. Tests

- [x] 2.1 Requested range holding Feb 29 (`last_year`): later days shift by one, the last day has no counterpart
- [x] 2.2 Comparison window holding Feb 29 (`last_year`): later days shift by one, the window's last day is in no row and stays in `compare.totals`
- [x] 2.3 Range starting on Feb 29 (`last_year`): no shift; range ending on Feb 29: the 29th has no counterpart
- [x] 2.4 `previous` against a shorter month, whole month and to date; a comparison day whose current day has no row
- [x] 2.5 `previous` against a longer month
- [x] 2.6 `previous` for a range not starting on the 1st

## 3. Close

- [ ] 3.1 Archive this change after the pull request merges (nothing to deploy)
