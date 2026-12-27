## ADDED Requirements

### Requirement: Debit balance warning tasks

The page SHALL show one task in 今天 for each debit account whose balance is strictly below the sum of its cards' bills still to pay with a debit day from today through three days ahead. The task SHALL be counted and SHALL name the earliest debit day, the shortfall, the balance, the sum and the cards; an estimated amount SHALL carry 「（估算）」.

#### Scenario: Balance short of one bill
- **GIVEN** 測試活存 with a balance of 20,000, and 甲卡 debited from it on 12/29 with 32,000 left to pay
- **WHEN** the page renders on 12/27
- **THEN** 今天 SHALL show 「測試活存 餘額不夠扣款」 with 「12/29 扣款 · 差 $12,000」 and 「餘額 $20,000 · 要扣 $32,000 · 甲卡」, and the count SHALL include it
- **AND** the row SHALL offer 查看帳戶 (the debit account) and 查看帳單 (the card)

#### Scenario: Balance equal to the bill
- **GIVEN** a debit account with a balance of 32,000 and one bill of 32,000 inside the window
- **THEN** no task SHALL show

#### Scenario: One unit short
- **GIVEN** a debit account with a balance of `31999.9999` and one bill of 32,000 inside the window
- **THEN** the task SHALL show (amounts are compared as exact decimals, not as floating-point numbers)

#### Scenario: Two cards on one debit account
- **GIVEN** a debit account with a balance of 30,000, 甲卡 debited on 12/29 with 20,000 and 乙卡 debited on 12/30 with 15,000
- **WHEN** the page renders on 12/27
- **THEN** one task SHALL show with 「12/29 扣款 · 差 $5,000」 and both cards with their amounts
- **AND** the row SHALL NOT offer 查看帳單

#### Scenario: Partly paid
- **GIVEN** a bill of 32,000 with 20,000 already paid and a debit account with a balance of 15,000
- **THEN** no task SHALL show (only the 12,000 left to pay counts)

#### Scenario: Estimated bill
- **GIVEN** a card without an imported bank statement whose ledger estimate is 28,000, and a debit account with a balance of 20,000
- **THEN** the task SHALL show 「要扣 $28,000（估算）」

#### Scenario: Debit day today
- **GIVEN** a bill debited today that the debit account cannot cover
- **THEN** the task SHALL read 「今天扣款」

#### Scenario: Four days ahead
- **GIVEN** a bill whose debit day is four days after today
- **THEN** it SHALL NOT count

#### Scenario: Debit day passed
- **GIVEN** a debit balance warning task for a bill debited yesterday
- **WHEN** the center reloads
- **THEN** the task SHALL be gone, whether or not the bill was paid

#### Scenario: Topped up
- **GIVEN** a debit balance warning task for 測試活存
- **WHEN** a transfer brings its balance to the sum or above and the center reloads
- **THEN** the task SHALL be gone and the count SHALL drop by one

#### Scenario: Snoozed and the balance moves
- **GIVEN** a snoozed debit balance warning task
- **WHEN** only the debit account's balance changes
- **THEN** the task SHALL stay snoozed

#### Scenario: Snoozed and the sum changes
- **GIVEN** a snoozed debit balance warning task
- **WHEN** the summed amount or the earliest debit day changes
- **THEN** the task SHALL show again

### Requirement: Bills that never raise a debit balance warning

A bill SHALL NOT count toward a debit balance warning when its card has no debit account, when the bill is unread or cannot be computed, when nothing is left to pay, when the debit account is archived, a credit account, valuation-backed or without a readable balance, or when the card's currency differs from the debit account's. The page SHALL NOT convert currencies for this comparison, and the auto-pay switch and its caps SHALL NOT change the result.

#### Scenario: Card without a debit account
- **GIVEN** a card with a bill inside the window and no debit account
- **THEN** no task SHALL show

#### Scenario: Amount unknown
- **GIVEN** a card whose bill cannot be read
- **THEN** no task SHALL show for it, and other cards on the same debit account SHALL still be summed

#### Scenario: Archived debit account
- **GIVEN** a card whose debit account is archived
- **THEN** no task SHALL show

#### Scenario: Currency mismatch
- **GIVEN** a USD card whose debit account is a TWD account
- **THEN** no task SHALL show

#### Scenario: Auto-pay switch off
- **GIVEN** the auto-pay switch is off and a debit account cannot cover a bill inside the window
- **THEN** the task SHALL show
