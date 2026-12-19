## MODIFIED Requirements

### Requirement: Reports header and button clearance

From 1024 px the reports page header SHALL be one row: the title with the statistics rules line on the left, and the period control on the right. Below 1024 px the period control SHALL stay under the title; from 760 px the period control wraps to its own row, and below 760 px the title, a one-line subtitle and the gear SHALL share one row.

The reports page and the saved-report page SHALL NOT add bottom clearance of their own: the shell's page padding is the only space under the last row.

#### Scenario: Desktop header
- **WHEN** `/accounting/reports` opens at 1440 px
- **THEN** the period stepper SHALL be on the title's row and no separate period row SHALL appear

#### Scenario: Phone header on one row
- **WHEN** `/accounting/reports` opens at 390 px
- **THEN** the title, the one-line subtitle and the gear SHALL sit on one row, with the period control beneath

#### Scenario: Last column visible
- **WHEN** a saved report's table is scrolled to its end at 1440 px
- **THEN** nothing SHALL cover the 增減 column of the total row
