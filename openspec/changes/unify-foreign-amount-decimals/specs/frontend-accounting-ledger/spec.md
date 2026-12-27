## ADDED Requirements

### Requirement: Money text shows two decimals outside TWD and JPY

Every money text of the ledger pages and the notification page (balances, bill amounts, row amounts, totals, FX lines, debts) SHALL show TWD and JPY in whole units and every other currency with exactly two decimals, also for a round amount, rounded half away from zero for display only. Sign, currency mark and grouping separators SHALL stay as they are, and an amount that shows as zero SHALL carry no sign.

#### Scenario: Trailing zero is kept
- **GIVEN** a USD account with a balance of `120.5000`
- **THEN** its balance SHALL read `US$120.50`

#### Scenario: Round amount
- **GIVEN** a USD card bill with `100` left to pay
- **THEN** the bill row SHALL read `US$100.00`

#### Scenario: Below one dollar and thousands
- **THEN** `0.3` USD SHALL read `US$0.30`, `1234.5` USD SHALL read `US$1,234.50` and `-80.15` USD SHALL read `−US$80.15`

#### Scenario: Zero
- **THEN** `0` USD, and `-0.004` USD, SHALL read `US$0.00` without a sign

#### Scenario: TWD and JPY stay whole
- **THEN** `1200.4` TWD SHALL read `$1,200` and `5390` JPY SHALL read `¥5,390`

#### Scenario: Currency without a mark
- **THEN** `12.5` of a currency coded `XYZ` SHALL read `XYZ 12.50`

#### Scenario: Original amounts of a 併入拆帳 set
- **GIVEN** a `group_foreign` set whose members carry USD originals of 12.50 and 6
- **THEN** the set SHALL read `12.50 + 6.00 = USD 18.50` after the members' titles, and a set of JPY originals SHALL keep whole units (`3,000 + 3,000 = JPY 6,000`)

### Requirement: Typed numbers and abbreviated figures are not padded

A bare number without a currency mark that the owner types or edits (an amount field after a calculation, a fee, an installment amount) SHALL show up to two decimals without padding, and abbreviated figures (`k`, `M`, 萬, 億) SHALL keep their own form.

#### Scenario: Amount field is not padded
- **GIVEN** the entry form on a USD account
- **WHEN** `10+2.5` is committed in the amount field
- **THEN** the field SHALL read `12.5`

#### Scenario: Abbreviated month total
- **GIVEN** a USD account whose month shows an income of 12,500
- **THEN** the abbreviated figure SHALL read `+US$12.5k`

## MODIFIED Requirements

### Requirement: Accounts list page

The SPA SHALL provide the route `/accounting/accounts`. It SHALL list every non-archived account returned by `GET /api/accounting/accounts`, grouped by account group in group order, each group with a collapsible header showing its subtotal in the main currency. Each row SHALL show:

- its logo, and name: the uploaded image when `logo_hash` is set, else the bundled brand logo when `logo` is set, else its icon
- a second line: currency when not the main currency, and for credit accounts the available credit as the API returns it (when it is null, see Unknown available credit) and, when rules exist, the names and rates of enabled rules
- balance, formatted in the account's currency with grouping separators: TWD and JPY rounded to whole units (half away from zero), every other currency with exactly two decimals (`US$120.50`, `US$100.00`); rounding is display-only
- for accounts whose `combined_account_id` points at a 主帳戶, nesting under that master's row, which shows a count badge and the sum of its own and its children's balances

Negative balances SHALL be visually distinguished. A header SHALL show the total of accounts with `include_in_total` in the main currency, plus assets and liabilities (the sums of positive and negative balances). A collapsed 封存 section SHALL list archived accounts. A "+" in the page header SHALL open the new-account form.

The page SHALL show the latest import's timestamp, status and the number of entries needing review, taken from `GET /api/accounting/imports/latest`.

#### Scenario: Owner compares balances with MOZE
- **WHEN** the owner opens `/accounting/accounts` after an import
- **THEN** every account SHALL appear under its group with the balance computed by the backend, in its own currency

#### Scenario: No import yet
- **GIVEN** no import has run and no account exists
- **WHEN** the page loads
- **THEN** it SHALL show an empty state explaining that a MOZE backup import is required, with a link to the settings page

#### Scenario: Master account tree
- **GIVEN** three cards whose `combined_account_id` is `玉山信用卡`
- **WHEN** the page renders
- **THEN** `玉山信用卡` SHALL show a badge `3` and the three cards SHALL be indented beneath it

#### Scenario: Valuation balance
- **GIVEN** an account with `balance_kind: "valuation"` (a `valuation_source` is set, so `balance` is the portfolio's market total)
- **WHEN** the list, the account-settings hero, the account picker or the entry form's 當前餘額 shows its balance
- **THEN** a value SHALL be formatted like any balance and labelled `市值` (`市值（資料較舊）` when `stale` is true), a null `balance` SHALL read `市值暫不可得` in muted text (never red, never `0`) and that account SHALL be left out of the totals, and a 主帳戶 family containing it SHALL show no family total

#### Scenario: Brand logo in the list
- **GIVEN** an account with `logo` `cathay-united` and one with none
- **THEN** the first row SHALL render the bundled image (`assets/logos/…`) and no emoji; the second SHALL render its emoji
- **AND** an unknown slug or a failed image load SHALL render the emoji

#### Scenario: Uploaded logo wins over the bundled slug
- **GIVEN** an account with both `logo` `cathay-united` and a `logo_hash`
- **THEN** its row SHALL render the uploaded image (fetched with the scoped token, shown as a `blob:` URL) and not the bundled image
- **AND** a failed fetch SHALL fall back to the bundled image, then to the emoji

### Requirement: Entry detail view

The SPA SHALL provide `/accounting/entries/:id` showing: a header in the category colour with the icon and category path; name and total (with "內含手續費 $N" when children exist); the FX line (original amount × rate = converted, source) when converted; a grid of account, merchant or counterparty, date | project, kind, time; tags and attached rule chips; a 回饋 section (requirement "Entry reward section") in place of separate 紅利回饋 and 預估回饋 sections; a 關聯記錄 section with fee and discount children, the transfer counterpart, group siblings, the entry it settles or refunds and the entries settling or refunding it; for receivables and payables the open amount and a 新增收款 / 新增還款 action; the note; and an action bar 編輯 / 複製 / 退款 / 收款 / 刪除. Delete SHALL confirm inside the page and explain what else is deleted (children, the other transfer leg). Actions SHALL be disabled with the lock banner on locked entries.

The 新增收款 / 新增還款 form SHALL offer every non-archived account, those in the entry's currency first and the others labelled with their currency code. For an account in another currency it SHALL ask for the amount in that account's currency and the amount it settles in the entry's currency (default and maximum the open amount), show the conversion in the FX line's format, and send the second amount as `original_amount`. The second amount SHALL work at the ledger's four decimals: prefilled with the open amount to four decimals, so leaving it settles the entry exactly, and refused when empty, invalid or above the open amount. Switching to an account in another currency SHALL clear the first amount; switching back SHALL restore the same-currency default. The 已收 / 已還 figure SHALL sum the settled values (requirement "Settlement endpoint") of the settling entries, in the entry's currency.

#### Scenario: Receivable detail
- **GIVEN** a receivable of `-420` for Alan with `200` collected
- **WHEN** its detail opens
- **THEN** it SHALL show `剩餘 $220`, the collection under 關聯記錄, and an enabled 新增收款 action

#### Scenario: Settle from detail
- **WHEN** 新增收款 is tapped, account `錢包` and amount `220` entered, and saved
- **THEN** the settle endpoint SHALL be called and the detail SHALL show `已結清`

#### Scenario: Collect in another currency
- **GIVEN** a receivable of `-20` USD for Bea
- **WHEN** 新增收款 is tapped, TWD account `Line Bank (TWD)` chosen, `640` entered as the amount received and the settled amount left at `20`
- **THEN** the form SHALL show `US$20.00 × 32 = $640`, the settle endpoint SHALL receive `amount = 640` and `original_amount = 20`, and the detail SHALL show `已收 US$20.00` and `已結清`

#### Scenario: Full collection keeps the ledger's precision
- **GIVEN** a receivable of `-20.0001` USD
- **WHEN** 新增收款 is tapped, a TWD account chosen, `640` entered and the settled amount left at its default
- **THEN** the settle endpoint SHALL receive `original_amount = 20.0001` and the detail SHALL show `已結清`

#### Scenario: Remainder below one display unit
- **GIVEN** a receivable of `-20` USD with `0.0001` open
- **WHEN** 新增收款 is tapped, a TWD account chosen and `1` entered as the amount received
- **THEN** the settled amount SHALL default to `0.0001` and the settle endpoint SHALL receive `original_amount = 0.0001`; with the settled amount cleared nothing SHALL be sent and `請輸入金額` SHALL show
