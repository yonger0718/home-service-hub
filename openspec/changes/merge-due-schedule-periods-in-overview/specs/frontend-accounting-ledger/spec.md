## MODIFIED Requirements

### Requirement: Empty pane shows the month

At ≥ 1280 px, when no entry or account is selected, the accounting right pane SHALL show the month overview: the category distribution with amounts and the next three due items (card bills and schedules). Below 1280 px the one-line empty state SHALL remain. While the overview is shown, the list pane's summary strip SHALL hide its category distribution (the 支出 / 收入 / 結餘 figures stay); below 1280 px the strip keeps the distribution. In the timeline's 日曆 view the "Calendar layout on wide screens" requirements govern the right pane instead, from 1024 px.

#### Scenario: Timeline without a selection
- **GIVEN** the timeline month is 2026-10
- **WHEN** `/accounting` opens at 1440 px in the 清單 view with nothing selected
- **THEN** the right pane SHALL show October's category amounts and the next three due items

#### Scenario: Distribution shown once
- **GIVEN** `/accounting` at 1440 px in the 清單 view with nothing selected
- **THEN** the category distribution SHALL render in the overview only, not in the list pane's summary strip

#### Scenario: Calendar view at 1100 px
- **WHEN** `/accounting` opens at 1100 px in the 日曆 view with no day selected
- **THEN** the right pane SHALL show 本月摘要 rather than the one-line empty state

## ADDED Requirements

### Requirement: Overview dues count a schedule's due periods once

In the overview's due items, a schedule's pending periods due today or earlier SHALL make one item, grouped by the same function the 通知 page builds its schedule tasks from. With more than one such period the item SHALL read 「名稱 · N 期未入帳」 with the oldest due date and the sum in the first currency met from the oldest period on. A pending period due later SHALL stay its own item. A partly posted period SHALL make no item. Periods SHALL be merged before the earliest items are picked.

#### Scenario: Three overdue periods
- **GIVEN** 測試月費 has unposted periods due 8/20, 9/20 and 10/20, a card bill due 10/28 and 測試房租 due 11/01, today 10/24
- **WHEN** the overview renders
- **THEN** the due items SHALL be 「測試月費 · 3 期未入帳」 with the sum of the three, the card bill, and 測試房租

#### Scenario: Same count as the notification page
- **GIVEN** any 待完成交易 queue
- **WHEN** the overview's due items and the 通知 page's schedule tasks are built from it
- **THEN** every schedule task with a due period SHALL have exactly one due item, with the same number of periods

#### Scenario: A later period of the same schedule
- **GIVEN** 測試月費 has unposted periods due 9/24 and 10/24 and one due 11/24, today 10/24
- **WHEN** the overview renders
- **THEN** the due items SHALL be 「測試月費 · 2 期未入帳」 and the 11/24 period as its own item
