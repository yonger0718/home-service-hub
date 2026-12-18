## ADDED Requirements

### Requirement: Breakdown totals carry the metric's own count
`GET /reports/breakdown` SHALL include `totals.metric_count` (and `compare.totals.metric_count` when `compare` is set), reporting the integer count of rated entries matching the requested metric's row filter in that window, counting each entry once regardless of `group_by` or `split_by`.

#### Scenario: Expense metric with income in the period
- **WHEN** a period contains rated expense-side and income entries and `GET /reports/breakdown` is read with `metric=expense`
- **THEN** `totals.count` counts all rated counted entries while `totals.metric_count` counts only the expense-side entries

#### Scenario: Net and count metrics equal totals.count
- **WHEN** `GET /reports/breakdown` is read with `metric=net` or `metric=count`
- **THEN** `totals.metric_count` equals `totals.count`

#### Scenario: Multi-tag entry counted once
- **WHEN** an expense entry carrying two tags is grouped with `group_by=tag` and `metric=expense`
- **THEN** the sum of `rows[].count` exceeds `totals.metric_count` and `totals.metric_count` counts that entry once

#### Scenario: Comparison totals carry their own metric_count
- **WHEN** `GET /reports/breakdown` is read with `compare` set
- **THEN** `compare.totals.metric_count` reports the comparison window's own metric-filtered entry count
