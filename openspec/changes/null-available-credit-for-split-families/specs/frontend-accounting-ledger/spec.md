## ADDED Requirements

### Requirement: Unknown available credit

For a credit account with a `credit_limit` and a null `available_credit`, the accounts list SHALL show 「可用額度 —」 followed by 「先設定共用額度」, and the account picker SHALL show 「可用額度 —」, never red and never the card's own balance. For a credit account without a `credit_limit`, in a combined-card family or not, the list SHALL show no 可用額度 and the picker SHALL show the card's own balance, red when negative.

#### Scenario: Combined card without a figure in the list
- **GIVEN** a combined card with a credit limit and a null `available_credit`
- **WHEN** the accounts list renders
- **THEN** its second line SHALL read 「可用額度 — · 先設定共用額度」

#### Scenario: Card without a credit limit in the list
- **GIVEN** a credit account with no credit limit, in a combined-card family or in none
- **THEN** its second line SHALL show neither 「可用額度」 nor 「先設定共用額度」

#### Scenario: Card with a limit in the account picker
- **GIVEN** a credit account with a credit limit, a balance of -3,000 and a null `available_credit`
- **WHEN** the account picker shows it, on the trigger or in the list
- **THEN** it SHALL read 「可用額度 —」 and SHALL NOT show the balance

#### Scenario: Card without a limit in the account picker
- **GIVEN** a credit account with no credit limit and a balance of -3,000, in a combined-card family or in none
- **WHEN** the account picker shows it, on the trigger or in the list
- **THEN** it SHALL show the balance of -3,000, in red in the list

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

### Requirement: Balance alert row on combined cards

On a credit account that has a credit limit, belongs to a combined-card family (a master with combined cards, or a card combined into another account) and is not in one shared credit limit group with the whole family, 可用額度低於…時提醒 SHALL be disabled with the hint 「先設定共用額度」, and a stored threshold SHALL be kept. With the whole family in one group the row SHALL be enabled. The row SHALL follow the unsaved form.

#### Scenario: Combined card without a shared limit group
- **GIVEN** a card combined into another account, with a credit limit and no shared credit limit group
- **THEN** 可用額度低於…時提醒 SHALL be disabled and SHALL show 「先設定共用額度」

#### Scenario: Combined card in a shared limit group
- **GIVEN** a card combined into another account, with a credit limit, in one shared credit limit group with its whole family
- **THEN** 可用額度低於…時提醒 SHALL be enabled

#### Scenario: Only some members in the group
- **GIVEN** a master card with two combined cards, sharing its limit with only one of them
- **THEN** 可用額度低於…時提醒 SHALL be disabled and SHALL show 「先設定共用額度」
- **AND** ticking the second card in 額度共用 SHALL enable it

#### Scenario: Family across two groups
- **GIVEN** a card with a credit limit whose shared credit limit group does not hold its 主帳戶, which is in another group
- **THEN** 可用額度低於…時提醒 SHALL be disabled and SHALL show 「先設定共用額度」
