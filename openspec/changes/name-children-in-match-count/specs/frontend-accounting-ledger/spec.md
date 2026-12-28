## ADDED Requirements

### Requirement: Match rows name records, fees and discounts apart

In the match confirmation, a row whose line is matched to two or more ledger rows SHALL say after the posting date what they are, counted from `rows[].child`: 「N 筆記錄」 (null), 「N 筆手續費」 (`fee`), 「N 筆折扣」 (`discount`), in that order, each only when above zero, joined by 「、」 with 「與」 before the last, after 「對到」. A line matched to one row SHALL say none of it. Merge and release SHALL use one sentence builder.

#### Scenario: Two members and a fee child
- **GIVEN** a release preview whose line carries two rows with `child` null and one with `child` `fee`
- **THEN** the row SHALL read 「入帳日 2026/10/28 · 對到 2 筆記錄與 1 筆手續費」

#### Scenario: A fee and a discount
- **GIVEN** a line with two rows of `child` null, one `fee` and one `discount`
- **THEN** the row SHALL end 「對到 2 筆記錄、1 筆手續費與 1 筆折扣」

#### Scenario: Records only
- **GIVEN** a line with two rows of `child` null
- **THEN** the row SHALL end 「對到 2 筆記錄」, as before

#### Scenario: One row
- **GIVEN** a line matched to a single row, a record or a child
- **THEN** the row SHALL show the posting date alone

### Requirement: The child of a preview row is read strictly

The app SHALL read `rows[].child` as it reads every field of a preview: null, `fee` or `discount`, and a child only on a row that names an entry. A row without `child`, with another value, or with a child and no `entry_id` SHALL make the preview unreadable: no figure and no confirm button.

#### Scenario: Row without the field
- **WHEN** a merge answers `matches_unconfirmed` with a row that has no `child`
- **THEN** the sheet SHALL show 「讀不到要取消的帳單對應，現在不能合併。請重新載入後再試。」 and no confirm button
