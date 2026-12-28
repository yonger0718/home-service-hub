## ADDED Requirements

### Requirement: Day rows compare by position

With `compare` and `group_by=day`, `GET /reports/breakdown` SHALL pair the i-th day of the requested range with the i-th day of the comparison window, each counted from its window's first day, never by calendar date. A day past the comparison window's last day SHALL have a null `compare_amount`. A comparison day past the requested range's last day, or paired with a day that has no row, SHALL be in no row and stay in `compare.totals`.

#### Scenario: Last year, the requested range holds Feb 29
- **WHEN** `2024-02-27..2024-03-02` is read by day with `compare=last_year` (window `2023-02-27..2023-03-02`, five days against four)
- **THEN** 02-27 and 02-28 SHALL pair with the same dates of 2023, `2024-02-29` with `2023-03-01`, `2024-03-01` with `2023-03-02`, and `2024-03-02` SHALL have a null `compare_amount`

#### Scenario: Last year, the comparison window holds Feb 29
- **WHEN** `2025-02-27..2025-03-02` is read by day with `compare=last_year` (window `2024-02-27..2024-03-02`, four days against five)
- **THEN** 02-27 and 02-28 SHALL pair with the same dates of 2024, `2025-03-01` with `2024-02-29` and `2025-03-02` with `2024-03-01`
- **AND** the amount of `2024-03-02` SHALL be in no row and SHALL count in `compare.totals`

#### Scenario: Last year, the range starts or ends on Feb 29
- **WHEN** `2024-02-29..2024-03-02` is read by day with `compare=last_year`
- **THEN** the window SHALL be `2023-02-28..2023-03-02`, three days against three: `2024-02-29` SHALL pair with `2023-02-28` and the March days with the same dates of 2023
- **AND** a range ending on Feb 29 (`2024-02-01..2024-02-29`, window `2023-02-01..2023-02-28`) SHALL leave `2024-02-29` with a null `compare_amount`

#### Scenario: Previous month is shorter
- **WHEN** `2025-03-01..2025-03-31` is read by day with `compare=previous` (window `2025-02-01..2025-02-28`)
- **THEN** each of 03-01 to 03-28 SHALL pair with the same day of February and 03-29, 03-30 and 03-31 SHALL have a null `compare_amount`

#### Scenario: Previous month is longer
- **WHEN** `2025-09-01..2025-09-30` is read by day with `compare=previous` (window `2025-08-01..2025-08-31`)
- **THEN** each September day SHALL pair with the same day of August, and the amount of `2025-08-31` SHALL be in no row and SHALL count in `compare.totals`

#### Scenario: Period to date
- **WHEN** a range inside one calendar month, starting on the 1st and ending before the month's last day, is read by day with `compare=previous`
- **THEN** the days SHALL pair with the same days of the earlier month: `2025-03-01..2025-03-10` with `2025-02-01..2025-02-10`
- **AND** where the earlier month is shorter than the range, the days past its end SHALL have a null `compare_amount`: of `2025-03-01..2025-03-30` (window `2025-02-01..2025-02-28`), 03-29 and 03-30

#### Scenario: Previous for a range not starting on the 1st
- **WHEN** `2025-05-05..2025-05-14` is read by day with `compare=previous` (window `2025-04-25..2025-05-04`)
- **THEN** both windows SHALL have ten days and every day SHALL pair: `2025-05-05` with `2025-04-25`, `2025-05-14` with `2025-05-04`

#### Scenario: A day without a row
- **GIVEN** a comparison day with an amount whose paired day of the requested range has no counted entry
- **THEN** the response SHALL have no row for that day (day rows exist only for days with entries) and the comparison amount SHALL count only in `compare.totals`

#### Scenario: What a day row is named
- **WHEN** a day row carries a `compare_amount`
- **THEN** its `key` and `label` SHALL be the day of the requested range, the response SHALL give the comparison window as `compare.date_from` and `compare.date_to`, and the paired comparison day SHALL not be part of the row
