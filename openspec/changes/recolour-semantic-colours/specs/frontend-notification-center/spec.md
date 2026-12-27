## MODIFIED Requirements

### Requirement: Notification count

The count SHALL be the number of tasks in 已逾期, 今天, 要你確認 and 系統 that are not snoozed; 追蹤中 SHALL never count. It SHALL render on the 通知 entry points only, in `--app-danger` when any counted task is 已逾期 or 系統 and in `--app-primary` otherwise, with the label `通知，N 件要處理` plus `，M 件已逾期` when M > 0. A source that fails to load SHALL contribute nothing and SHALL be named in a muted line at the bottom of the page.

#### Scenario: Count on review data
- **GIVEN** 3 overdue tasks, 1 due today, 2 to confirm and 1 system failure, and 3 debts being tracked
- **WHEN** the sidebar renders
- **THEN** 通知 SHALL show `7` in the danger tone

#### Scenario: Failed source
- **WHEN** the inbox request fails
- **THEN** the count SHALL leave reconciliation out and the page SHALL show 「無法讀取：對帳」

#### Scenario: Badges off
- **GIVEN** badges are turned off in Settings
- **THEN** no count SHALL render, and the page SHALL still list every task
