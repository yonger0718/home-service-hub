## ADDED Requirements

### Requirement: Pinned accounts in the account picker

The account picker SHALL list a 「釘選」 section first, holding the pinned accounts it may offer that are not archived, in the order of the account list. A pinned account SHALL leave its own group, so no account is listed twice; a group left empty SHALL NOT be shown. Without a pinned account, or facing an API that does not report `is_pinned`, the picker SHALL be as it was. This applies wherever the picker is used: the entry form, both sides of a transfer and a schedule's repayment account.

#### Scenario: Two pinned accounts
- **GIVEN** accounts 測試帳戶一 and 測試帳戶二 in one group and 測試帳戶三 in another, the last two pinned
- **WHEN** the picker opens
- **THEN** 釘選 SHALL list 測試帳戶二 then 測試帳戶三, the first group SHALL list only 測試帳戶一, and the second group SHALL NOT be shown

#### Scenario: No pins
- **WHEN** no account is pinned
- **THEN** the picker SHALL show no 釘選 section

#### Scenario: Foreign-currency account
- **GIVEN** a pinned account in another currency
- **THEN** its row in 釘選 SHALL show its currency and balance like any other row

### Requirement: Pinned accounts follow the picker's other rules

A pinned account that is archived SHALL NOT be in 釘選; where the picker offers archived accounts it SHALL stay in 已封存. An account the picker excludes SHALL NOT be offered, pinned or not. The search box SHALL narrow 釘選 like every other section. ↑ and ↓ SHALL move through the rows in the order on screen, 釘選 first. 最近使用 SHALL leave out pinned accounts.

#### Scenario: Archived pinned account
- **GIVEN** a pinned account that is archived
- **THEN** it SHALL NOT be in 釘選, and after it is un-archived it SHALL be

#### Scenario: Other side of a transfer
- **GIVEN** a pinned account already chosen as the transfer's other side
- **THEN** the picker SHALL NOT offer it

#### Scenario: Search
- **WHEN** the owner types part of a pinned account's name
- **THEN** 釘選 SHALL show only the matching pinned accounts, and SHALL NOT be shown when none matches

#### Scenario: Recent chips
- **GIVEN** a pinned account among this device's recently used accounts
- **THEN** 最近使用 SHALL NOT show a chip for it

### Requirement: Pinned categories on the main page

On its main page the category picker SHALL list the pinned main categories first, then the pinned sub-categories, then every other main category, each group in the order set in 設定 › 類別 (pinned sub-categories by their main category's place, then their own). A pinned main category SHALL be listed once. A pinned sub-category SHALL be labelled 「主分類 › 子分類」, and one tap on it SHALL select it exactly as choosing its main category and then it would. Pinned tiles SHALL carry a pin mark.

#### Scenario: Order
- **GIVEN** main categories 甲, 乙, 丙 in that order, 丙 pinned, and 甲's sub-category 子 pinned
- **THEN** the main page SHALL list 丙, 「甲 › 子」, 甲, 乙

#### Scenario: One tap
- **WHEN** the owner taps 「甲 › 子」
- **THEN** the form's category SHALL be 子, with its default account and project applied

#### Scenario: Same name under two main categories
- **GIVEN** pinned sub-categories named 同名 under 甲 and under 乙
- **THEN** the main page SHALL show 「甲 › 同名」 and 「乙 › 同名」

#### Scenario: No pins
- **WHEN** no category of the tree is pinned
- **THEN** the main page SHALL be as it was

### Requirement: Pinned sub-categories inside their main category

After the owner opens a main category, its pinned sub-categories SHALL come first and the others SHALL keep their order. A pinned sub-category SHALL be there as well as on the main page.

#### Scenario: Pinned first
- **GIVEN** sub-categories 一, 二, 三 in that order with 二 and 三 pinned
- **WHEN** the owner opens their main category
- **THEN** the page SHALL list 二, 三, 一

### Requirement: Pinned categories stay with their record type and visibility

The picker SHALL show only the pins of the record type on screen: a pinned expense category SHALL NOT show under 收入, 應收 or 應付. A hidden category, and every sub-category of a hidden main category, SHALL NOT be shown as pinned. Hiding SHALL NOT clear the pin.

#### Scenario: Expense pin under income
- **GIVEN** a pinned expense category and a pinned income category
- **WHEN** the owner switches the form to 收入
- **THEN** only the income category SHALL be shown as pinned

#### Scenario: Hidden pinned category
- **GIVEN** a pinned category that is hidden
- **THEN** the picker SHALL NOT show it, and after it is shown again it SHALL be listed as pinned

### Requirement: Pin switch in account settings

帳戶設定 SHALL show a 「釘選」 switch in 其他, above 封存帳戶, with the hint 「選帳戶時排在最前面；切換後立即儲存」. Toggling it SHALL save at once through `PUT /accounts/{id}/pin`. It SHALL NOT be part of the page's unsaved input: the 未儲存 count SHALL NOT change and 儲存 SHALL NOT send it. If the write fails the switch SHALL go back and a message 「釘選沒有儲存，請再試一次」 SHALL show. The row SHALL be absent for a new account and when the API does not report `is_pinned`.

#### Scenario: Pin from settings
- **WHEN** the owner turns 釘選 on
- **THEN** `{"pinned": true}` SHALL be sent to the pin route, no account save SHALL be sent, and the page SHALL show no unsaved input

#### Scenario: Unsaved input is kept
- **GIVEN** the owner has typed a new 備註 and not saved
- **WHEN** the owner toggles 釘選
- **THEN** the typed 備註 SHALL remain and SHALL still count as one unsaved item

#### Scenario: Failed write
- **WHEN** the pin write fails
- **THEN** the switch SHALL return to its previous state and the message SHALL show

### Requirement: Pin button on category rows

Every row of 設定 › 類別, main category or sub-category, SHALL carry a 「釘選」 button before 隱藏. It SHALL be a button reachable by keyboard, state its state with `aria-pressed`, and look different when on. Pressing it SHALL save at once through `PUT /categories/{id}/pin` and re-read the list. A hidden category SHALL keep the button and its state. The button SHALL be absent when the API does not report `is_pinned`.

#### Scenario: Pin a sub-category
- **WHEN** the owner presses 釘選 on an unpinned sub-category row
- **THEN** `{"pinned": true}` SHALL be sent for that category and, after the list is re-read, the button SHALL have `aria-pressed="true"`

#### Scenario: Unpin
- **WHEN** the owner presses 釘選 on a pinned row
- **THEN** `{"pinned": false}` SHALL be sent for that category

#### Scenario: Failed write
- **WHEN** the pin write fails
- **THEN** the row SHALL keep its state and the page SHALL show a message
