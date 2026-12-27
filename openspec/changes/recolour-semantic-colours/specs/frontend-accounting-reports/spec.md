## MODIFIED Requirements

### Requirement: Projects and budgets tab

專案與預算 SHALL show each budget for the month as a bar with a marker at the month's time progress, the used and limit amounts, and 剩 N or 超出 N (in `--app-danger`); and each project as a card with its total, dates, budget use and category split, marking projects excluded from reports. 編輯預算 SHALL edit amounts from the selected month on.

#### Scenario: Over budget bar
- **WHEN** 購物 used 3,490 of 3,000
- **THEN** its bar SHALL be full, in `--app-danger`, and read 超出 490（116.3%）
