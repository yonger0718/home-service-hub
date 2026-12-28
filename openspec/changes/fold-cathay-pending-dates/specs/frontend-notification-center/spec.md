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

#### Scenario: Snoozed and a new date arrives
- **GIVEN** the folded task for five dates is snoozed until tomorrow
- **WHEN** a sixth date becomes pending
- **THEN** the task SHALL come back at once
- **AND** handling one of the five dates instead SHALL NOT bring it back
