## ADDED Requirements

### Requirement: The folder job only previews

`python -m worker firstrade-batches` SHALL post every file of the configured Drive folder that it has not handled to `POST /api/portfolio/imports/batches` and SHALL call no other writing route of the import batches except the run report and the mail days. It SHALL NOT call the confirmation route. It SHALL NOT delete, move or rename a file in the folder.

#### Scenario: A new Firstrade file
- **GIVEN** the folder holds one file the job has not seen
- **WHEN** the job runs
- **THEN** it SHALL post the file's bytes once and record the file's Drive id and SHA-256 as handled
- **AND** the batch SHALL be in state `waiting`

#### Scenario: A second run
- **GIVEN** a file the job has handled and whose bytes are unchanged
- **WHEN** the job runs again
- **THEN** it SHALL NOT post the file

#### Scenario: A file of another kind
- **GIVEN** the folder holds a file the service answers `422 not_firstrade` for
- **WHEN** the job runs
- **THEN** the file SHALL be counted as skipped and recorded as handled, and the run SHALL succeed

### Requirement: One run at a time, and a latch after repeated failures

The job SHALL hold a file lock for the whole run and exit without work when another run holds it. When the intake of the folder's files failed on three different days, with no run in between whose intake worked, it SHALL write a latch file and do nothing on later runs until the latch file is removed. Several failed runs on one day SHALL count once; the days need not follow each other. A problem with the mail days alone, of any kind, SHALL fail the run and SHALL NOT count.

#### Scenario: Latched
- **GIVEN** the intake failed on three different days with no good intake in between
- **WHEN** the job runs again
- **THEN** it SHALL post nothing and exit with a non-zero status

#### Scenario: An outage of a few hours
- **GIVEN** twelve runs failed on one day
- **WHEN** the job runs on the next day
- **THEN** it SHALL NOT be latched

#### Scenario: Only the mail days are wrong
- **GIVEN** the mail days file is not in the agreed form on five days in a row
- **WHEN** a new file lies in the folder
- **THEN** the job SHALL post it

### Requirement: Folder runs are reported with counts only

At the end of a run the job SHALL send `POST /api/portfolio/imports/batches/folder-runs` with the result (`ok` or `failed`), an error kind when failed, and the numbers of files seen, posted, already known, skipped and failed. The service SHALL accept only the job's fixed error kinds. The service SHALL store the run. No file name, symbol or amount SHALL be sent or stored.

#### Scenario: A run with one skipped file
- **WHEN** a run posts one file and skips one
- **THEN** the stored run SHALL have `files_posted` 1 and `files_skipped` 1

### Requirement: Mail days are stored as days only

`PUT /api/portfolio/imports/batches/mail-days` (write scope) SHALL accept a list of calendar days and store each once. A body with any other field SHALL be refused. Days older than 60 days SHALL be ignored.

#### Scenario: The same day twice
- **WHEN** the same day is sent in two requests
- **THEN** one row SHALL exist for it

#### Scenario: Something else in the body
- **WHEN** the body carries a field other than the list of days
- **THEN** the answer SHALL be `422` and nothing SHALL be stored

### Requirement: One merged reminder for mail days without a file

`GET /api/portfolio/imports/batches/summary` SHALL carry `mail_reminder`: the number of stored mail days that are not covered and after which three US market days have ended, with the first and last of them, or null when there is none. A day SHALL count as covered when a waiting or confirmed batch's coverage contains it or the broker's latest ledger trade day is on or after it.

#### Scenario: Three market days later, no file
- **GIVEN** a mail day of Monday 2026-03-02 and no batch
- **WHEN** the summary is read on Friday 2026-03-06 after the New York day began
- **THEN** `mail_reminder.days` SHALL be 1 with first and last day `2026-03-02`

#### Scenario: Too early
- **GIVEN** the same mail day
- **WHEN** the summary is read on Wednesday 2026-03-04
- **THEN** `mail_reminder` SHALL be null

#### Scenario: Several days, one reminder
- **GIVEN** uncovered mail days 2026-03-02 and 2026-03-03
- **WHEN** the summary is read on 2026-03-10
- **THEN** `mail_reminder` SHALL report 2 days, first `2026-03-02`, last `2026-03-03`

#### Scenario: A file arrived
- **GIVEN** a waiting batch whose coverage contains the mail day
- **WHEN** the summary is read
- **THEN** that day SHALL NOT be in the reminder

### Requirement: The summary carries the last folder run

The summary SHALL carry `last_folder_run`: its end time, result and counts, or null when no run is stored. It SHALL also carry `coverage_gaps`, the number of waiting batches with a coverage gap warning.

#### Scenario: After a run
- **WHEN** a run was reported
- **THEN** the summary SHALL show its result and counts

### Requirement: The notifier block carries counts and days only

The daily message SHALL carry one block for the Firstrade import when there is something to say: waiting batches with the sums of their new, flagged and held rows, the number of files the last run skipped, a coverage gap among waiting batches, the mail reminder, and a folder run that failed or has been missing for more than two days. It SHALL carry no symbol, amount, quantity or file name.

#### Scenario: A waiting batch
- **GIVEN** one waiting batch with 3 new rows and 1 held row
- **WHEN** the daily message is built
- **THEN** the block SHALL name 1 waiting batch, 3 new rows and 1 held row

#### Scenario: Nothing to say
- **GIVEN** no waiting batch, no skipped file, no reminder and a recent successful run
- **WHEN** the daily message is built
- **THEN** it SHALL carry no Firstrade block

### Requirement: An unchanged state is not sent again

A line of the block whose state did not change since it was sent on an earlier day SHALL NOT be sent again, except the waiting batches line, which SHALL be repeated every third day. A second message on the same day MAY carry the lines already sent that day.

#### Scenario: Nothing changed
- **GIVEN** the reminder state was sent yesterday and is unchanged
- **WHEN** the daily message is built
- **THEN** the reminder line SHALL NOT be in it

#### Scenario: Still waiting
- **GIVEN** the same waiting batch was last sent three days ago
- **WHEN** the daily message is built
- **THEN** the waiting line SHALL be in it
