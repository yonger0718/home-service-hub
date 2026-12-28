## ADDED Requirements

### Requirement: 國泰 pending dates fold beyond three

With more than three pending 國泰 dates listed, the page SHALL show one 系統 task for them, counted once: 「國泰對帳單 · N 天待處理」, the oldest and newest date, and the number of dates per kind in a fixed order. It SHALL have no 已處理; 查看 SHALL lead to the import page's 國泰 card. When the server cut its list, N SHALL be its total, the line SHALL read 「MM/DD 起」 without kinds, and no unlisted note SHALL show. Three or fewer dates SHALL stay one task each.

#### Scenario: Three dates
- **GIVEN** `pending` returns 2026-10-20, 2026-10-21 and 2026-10-22, all `held`
- **THEN** 系統 SHALL show three tasks, each with its own 已處理, and the count SHALL include three

#### Scenario: Five dates
- **GIVEN** `pending` returns five dates from 2026-10-20 to 2026-10-24, three `held`, one `mismatch` and one `conflict`
- **THEN** 系統 SHALL show one task 「國泰對帳單 · 5 天待處理」 with 「10/20 – 10/24」 and 「保留 3 天、對不上 CSV 1 天、內容不同 1 天」
- **AND** the count SHALL include it once and its 查看 SHALL open `/portfolio/import#cathay`

#### Scenario: A cut list
- **GIVEN** `pending` returns the 50 oldest of 73 dates, the oldest 2026-07-01
- **THEN** the task SHALL read 「國泰對帳單 · 73 天待處理」 with 「07/01 起」
- **AND** the page SHALL NOT show 「還有 23 天未列出」

### Requirement: Folded 國泰 task snooze

A snoozed folded 國泰 task SHALL come back early when a date is new since the snooze (the growth of the server's total plus the dates listed at the snooze and no longer listed is above zero), or when a date listed then and now changed its status or reason. A handled date, and a date only listed in place of a handled one, SHALL NOT bring it back. A change among unlisted dates that leaves the total equal cannot be seen and SHALL NOT wake it. A snooze stored without these values SHALL wake.

#### Scenario: A date handled on a full list
- **GIVEN** the folded task for five dates is snoozed until tomorrow
- **WHEN** one of the five dates is handled
- **THEN** the task SHALL stay snoozed

#### Scenario: A new date on a full list
- **GIVEN** the folded task for five dates is snoozed until tomorrow
- **WHEN** a sixth date becomes pending, or one date is handled and another becomes pending
- **THEN** the task SHALL come back at once

#### Scenario: A listed date handled on a cut list
- **GIVEN** the folded task for the 50 oldest of 73 dates is snoozed
- **WHEN** the oldest date is handled and `pending` returns dates 2 to 51 of 72
- **THEN** the task SHALL stay snoozed, although date 51 is listed for the first time

#### Scenario: A listed date handled and a new date on a cut list
- **GIVEN** the folded task for the 50 oldest of 73 dates is snoozed
- **WHEN** `pending` returns dates 2 to 51 and the total is still 73
- **THEN** the task SHALL come back at once

#### Scenario: The total grew
- **GIVEN** the folded task for the 50 oldest of 73 dates is snoozed
- **WHEN** `pending` returns the same 50 dates of 74
- **THEN** the task SHALL come back at once

#### Scenario: A listed date changed
- **GIVEN** the folded task is snoozed and 2026-10-21 was `held`
- **WHEN** 2026-10-21 is still listed and is now `conflict`
- **THEN** the task SHALL come back at once

#### Scenario: An unlisted swap is not visible
- **GIVEN** the folded task for the 50 oldest of 73 dates is snoozed
- **WHEN** an unlisted date is handled and another date becomes pending, so `pending` returns the same 50 dates of 73
- **THEN** the task SHALL stay snoozed until the snooze runs out

#### Scenario: A snooze stored by an older build
- **GIVEN** a stored snooze of the folded task without the total and the listed dates
- **THEN** the task SHALL show
