## ADDED Requirements

### Requirement: Debit balance warning tasks

The page SHALL show one task in 今天 for each debit account whose balance falls short of the sum of its cards' bills still to pay with a debit day from today through three days ahead, when the shortfall is at least the smallest amount the account's currency is shown in (one whole unit for TWD and JPY, 0.01 for other currencies). The task SHALL be counted and SHALL name the earliest debit day, the shortfall, the balance, the sum and the cards; an estimated amount SHALL carry 「（估算）」.

#### Scenario: Balance short of one bill
- **GIVEN** 測試活存 with a balance of 20,000, and 甲卡 debited from it on 12/29 with 32,000 left to pay
- **WHEN** the page renders on 12/27
- **THEN** 今天 SHALL show 「測試活存 餘額不夠扣款」 with 「12/29 扣款 · 差 $12,000」 and 「餘額 $20,000 · 要扣 $32,000 · 甲卡」, and the count SHALL include it
- **AND** the row SHALL offer 查看帳戶 (the debit account) and 查看帳單 (the card)

#### Scenario: Balance equal to the bill
- **GIVEN** a debit account with a balance of 32,000 and one bill of 32,000 inside the window
- **THEN** no task SHALL show

#### Scenario: Short by less than one dollar
- **GIVEN** a TWD debit account with a balance of `31999.9999`, or of `31999.0001`, and one bill of 32,000 inside the window
- **THEN** no task SHALL show (the row would read 「差 $0」)

#### Scenario: Short by exactly one dollar
- **GIVEN** a TWD debit account with a balance of `31999.0000` and one bill of 32,000 inside the window
- **THEN** the task SHALL show with 「差 $1」 (amounts are compared as exact decimals, not as floating-point numbers)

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

### Requirement: Debit balance warning amounts follow the account's currency

Every amount of a debit balance warning task (the shortfall, the balance, the sum and each card's amount) SHALL be shown in the debit account's currency: whole units for TWD and JPY, and for any other currency two decimals with the currency's mark. The shortfall shown SHALL never be zero.

#### Scenario: TWD account
- **GIVEN** a TWD debit account with a balance of 20,000 and one bill of 32,000 inside the window
- **THEN** the task SHALL show 「差 $12,000」, 「餘額 $20,000」 and 「要扣 $32,000」

#### Scenario: USD account short by cents
- **GIVEN** a USD debit account with a balance of 120.50 and a USD card with 121.27 left to pay inside the window
- **THEN** the task SHALL show 「差 US$0.77」 and 「餘額 US$120.50 · 要扣 US$121.27」

#### Scenario: USD account short by less than one cent
- **GIVEN** a USD debit account with a balance of `0.2960` and a USD card with 0.30 left to pay inside the window
- **THEN** no task SHALL show

#### Scenario: Two USD cards, one estimated
- **GIVEN** a USD debit account with a balance of 300.00, a USD card with 250.40 left to pay and a second USD card with an estimated 80.15
- **THEN** the task SHALL show 「差 US$30.55」 and the second card as 「US$80.15（估算）」

### Requirement: Snoozed debit balance warning wakes only when it got worse

A snoozed debit balance warning task SHALL show again before its snooze ends only when the shortfall shown is bigger than when it was snoozed, when a card is among the debits that was not there when it was snoozed, or when the earliest debit day arrives. It SHALL stay snoozed when the shortfall is equal or smaller and when a card drops out.

#### Scenario: Balance falls
- **GIVEN** a task snoozed with a shortfall of 500
- **WHEN** the debit account's balance falls so that the shortfall is 590
- **THEN** the task SHALL show again

#### Scenario: Bill rises
- **GIVEN** a task snoozed with a shortfall of 500
- **WHEN** the bill rises so that the shortfall is 2,000
- **THEN** the task SHALL show again

#### Scenario: Part payment or top-up that still leaves a gap
- **GIVEN** a task snoozed with a shortfall of 500
- **WHEN** a payment or a top-up brings the shortfall to 100
- **THEN** the task SHALL stay snoozed

#### Scenario: Another card joins
- **GIVEN** a task snoozed with one card
- **WHEN** a second card's bill enters the window for the same debit account
- **THEN** the task SHALL show again, even when the shortfall did not grow

#### Scenario: A card drops out
- **GIVEN** a task snoozed with two cards
- **WHEN** one of them no longer counts and the shortfall is not bigger
- **THEN** the task SHALL stay snoozed

#### Scenario: Debit day arrives
- **GIVEN** a task snoozed two days before its earliest debit day
- **WHEN** that day arrives and the snooze has not ended
- **THEN** the task SHALL show again

#### Scenario: Snoozed again on the debit day
- **GIVEN** a task snoozed on its earliest debit day
- **WHEN** the center reloads later that day with the same or a smaller shortfall
- **THEN** the task SHALL stay snoozed
- **AND** it SHALL show again when the shortfall grows

### Requirement: Bills that never raise a debit balance warning

A bill SHALL NOT count toward a debit balance warning when its card has no debit account, when nothing is left to pay, when the debit account is archived, a credit account, valuation-backed or without a readable balance, or when the card's currency or the bill's own currency differs from the debit account's. The page SHALL NOT convert currencies for this comparison, and the auto-pay switch and its caps SHALL NOT change the result.

#### Scenario: Card without a debit account
- **GIVEN** a card with a bill inside the window and no debit account
- **THEN** no task SHALL show

#### Scenario: Archived debit account
- **GIVEN** a card whose debit account is archived
- **THEN** no task SHALL show

#### Scenario: Card in another currency
- **GIVEN** a USD card whose debit account is a TWD account
- **THEN** no task SHALL show

#### Scenario: Bill in another currency
- **GIVEN** a card whose bill is in USD and whose debit account is a TWD account
- **THEN** no task SHALL show

#### Scenario: Auto-pay switch off
- **GIVEN** the auto-pay switch is off and a debit account cannot cover a bill inside the window
- **THEN** the task SHALL show

### Requirement: Debit balance warning uses figures from a completed read only

A bill SHALL count toward a debit balance warning only when its figures come from a completed read. A bill that is unread or whose read failed SHALL be left out, and a bill whose re-read is still unanswered when the 帳單 source is marked failed SHALL be left out until its answer lands; the other bills of the same debit account SHALL still be summed. While a re-read is in flight and the source is not marked failed, the task SHALL stay as it was.

#### Scenario: Amount unknown
- **GIVEN** a card whose bill cannot be read
- **THEN** no task SHALL show for it, and other cards on the same debit account SHALL still be summed

#### Scenario: Re-read in flight
- **GIVEN** a debit balance warning task, and a reload whose statement read has not answered yet
- **WHEN** the read is still inside its time limit
- **THEN** the task SHALL stay as it was

#### Scenario: Re-read given up on
- **GIVEN** a debit balance warning task for a bill read as unpaid, and a reload whose re-read of that bill does not answer within the time limit
- **THEN** the page SHALL show 無法讀取：帳單 and the task SHALL be gone (the earlier unpaid figure is not set against the balance just read)

#### Scenario: Late answer says paid
- **GIVEN** a re-read given up on
- **WHEN** its answer lands and the bill is paid
- **THEN** no task SHALL show

#### Scenario: Late answer says still unpaid
- **GIVEN** a re-read given up on
- **WHEN** its answer lands and the debit account still cannot cover the bill
- **THEN** the task SHALL show again with the figures just read

#### Scenario: Another card was read
- **GIVEN** two cards on one debit account, the re-read of one given up on and the other read
- **THEN** the task SHALL count the card that was read alone
