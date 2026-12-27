## ADDED Requirements

### Requirement: The import page shows the check of a Firstrade file

After the preview of a Firstrade file the import page SHALL show the count of new rows and the count of every other outcome that has rows, the coverage days, the number of held rows with the reason, and the gap warning with both days when there is one.

#### Scenario: Held rows
- **GIVEN** a preview whose `import_check` counts 4 new and 2 held rows
- **THEN** the page SHALL show 新增 4 and 扣住 2 with the reason that the two most recent market days come with a later file

#### Scenario: Only new rows
- **GIVEN** a preview whose `import_check` counts 2 new rows and no other
- **THEN** the page SHALL show 新增 2 and no other count

#### Scenario: Nothing new
- **GIVEN** a preview whose `import_check` counts 3 duplicate rows and no other
- **THEN** the page SHALL show 新增 0 and 重複 3

#### Scenario: Gap
- **GIVEN** a preview with a `coverage_gap` warning from 2026-03-06 to 2026-03-16
- **THEN** the page SHALL show a warning naming both days

### Requirement: The import page explains tax rows and the deadline

When `import_check.withholding.rows` is above zero the preview SHALL show one line with the number of tax rows, how many this import adds with their total, and that a dividend with withheld tax is two rows. A tax row in the cash table SHALL read 預扣稅. When a dry run answer carries `valid_until` the preview SHALL show until when, in Taipei time, the import is valid, and that a change of the ledger ends it earlier.

#### Scenario: Tax rows
- **GIVEN** a preview whose `withholding` is rows 2, new 2, new_amount `9.00`
- **THEN** the page SHALL show 其中扣稅 2 筆 with 本次新增 2 筆 and US$9.00

#### Scenario: Deadline
- **GIVEN** a preview whose `valid_until` is `2026-03-12T04:00:00+00:00`
- **THEN** the page SHALL show 最晚到台北 3/12 12:00 前匯入有效, whatever the time zone of the browser

#### Scenario: Older answer
- **GIVEN** a preview without `withholding` and without `valid_until`
- **THEN** the page SHALL show neither line

### Requirement: The import of a Firstrade file sends the value of its preview

The import action SHALL send the `confirmation` of the preview of the file that is selected. Selecting another file SHALL drop the value. Without a value for the selected file the import action SHALL NOT be available for a Firstrade file.

#### Scenario: Import after preview
- **GIVEN** a preview returned a value
- **WHEN** the owner presses 匯入
- **THEN** one request SHALL be sent with `dry_run=false` and that value

#### Scenario: Another file
- **WHEN** another file is selected after a preview
- **THEN** the earlier value SHALL NOT be sent with it

### Requirement: A refused import asks for a new preview

On `409 confirmation_required` or `409 preview_changed` the page SHALL say that the ledger or the file changed since the preview and that nothing was written, SHALL drop the value, and SHALL require a new preview before the next import. Other refusals SHALL be shown as a message. No answer SHALL cause a second request by itself.

#### Scenario: Ledger changed
- **WHEN** the import is answered `409 preview_changed`
- **THEN** the page SHALL show the message, no second request SHALL be sent, and 匯入 SHALL NOT be available until a new preview
