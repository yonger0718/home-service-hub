# frontend-notification-center Specification

## Purpose
The 通知 page of the SPA and its entry points: one list of the tasks that need the owner's action across accounting, portfolio and system sources, grouped by urgency and counted, with snooze on the device, the one-case-at-a-time reconciliation flow and the e-invoice flow.

## Requirements

### Requirement: Notification page and entry points

The SPA SHALL provide `/notifications`. The sidebar SHALL show a 通知 item above the navigation groups in both the expanded sidebar and the rail; hiding groups SHALL never hide it. Below 760 px every page header SHALL show a bell icon button linking to `/notifications`. The accounting timeline SHALL NOT show a bell link in its month bar.

#### Scenario: Sidebar entry
- **WHEN** the app renders at 1440 px
- **THEN** a 通知 item SHALL appear above the 投資 group and link to `/notifications`

#### Scenario: Phone header entry
- **WHEN** `/portfolio/dividends` renders at 390 px
- **THEN** the header SHALL show a bell button labelled with the current count, before the gear

#### Scenario: No timeline bell on wide layout
- **WHEN** the accounting timeline renders at 1024 px
- **THEN** the month bar SHALL NOT show a bell link to `/notifications`

### Requirement: Tasks grouped by urgency

The page SHALL list tasks in the sections 已逾期, 今天, 要你確認 and 系統, in that order, oldest first within a section, followed by a folded 追蹤中 section and a link to items handled in the last 7 days. One task SHALL stand for one card bill, one schedule definition (with its count and sum of open instances), one statement to reconcile, one batch of dividends past their payment date, one MOZE import to review, or one system failure. Chips 全部 / 財務 / 投資 SHALL filter by source and show their counts.

#### Scenario: Overdue schedule instances form one task
- **GIVEN** Netflix has instances due 8/20, 9/20 and 10/20, all unposted, today 10/24
- **WHEN** the page renders
- **THEN** 已逾期 SHALL show one row 「Netflix · 3 期未入帳」 with the sum and the primary action 全部入帳

#### Scenario: Statement to reconcile
- **GIVEN** a statement with 10 inbox items that need an answer
- **WHEN** the page renders
- **THEN** 要你確認 SHALL show one row for that statement with 「10 筆要你決定」 and a progress bar of matched lines

#### Scenario: Source filter
- **WHEN** the owner picks 投資
- **THEN** only dividend, import and 國泰 daily statement tasks SHALL remain

### Requirement: Notification count

The count SHALL be the number of tasks in 已逾期, 今天, 要你確認 and 系統 that are not snoozed; 追蹤中 SHALL never count. It SHALL render on the 通知 entry points only, in `--c-red-ink` when any counted task is 已逾期 or 系統 and in `--app-primary` otherwise, with the label `通知，N 件要處理` plus `，M 件已逾期` when M > 0. A source that fails to load SHALL contribute nothing and SHALL be named in a muted line at the bottom of the page.

#### Scenario: Count on review data
- **GIVEN** 3 overdue tasks, 1 due today, 2 to confirm and 1 system failure, and 3 debts being tracked
- **WHEN** the sidebar renders
- **THEN** 通知 SHALL show `7` in the red tone

#### Scenario: Failed source
- **WHEN** the inbox request fails
- **THEN** the count SHALL leave reconciliation out and the page SHALL show 「無法讀取：對帳」

#### Scenario: Badges off
- **GIVEN** badges are turned off in Settings
- **THEN** no count SHALL render, and the page SHALL still list every task

### Requirement: Snooze on this device

Each counted task SHALL offer 稍後提醒 with 3 小時後, 明天 09:00 and 下週一 09:00. A snoozed task SHALL leave the list and the count until the time passes, its count grows, its amount or due date changes, or it becomes 已逾期; a lower count SHALL NOT bring it back. 現在顯示 SHALL cancel every snooze and offer 復原. Snoozes SHALL be stored in `localStorage` key `hh-notif-snooze` and never sent to the server.

#### Scenario: Snooze until tomorrow
- **WHEN** the owner snoozes the 房租 task until 明天 09:00
- **THEN** the task SHALL disappear and the count SHALL drop by one until 09:00 the next day

#### Scenario: New instance wakes a snoozed task
- **GIVEN** the Netflix task is snoozed with 3 instances
- **WHEN** a fourth instance becomes due
- **THEN** the task SHALL reappear with 4 instances

#### Scenario: Lower count keeps the snooze
- **GIVEN** the Netflix task is snoozed with 3 instances
- **WHEN** the oldest instance is posted and 2 remain
- **THEN** the task SHALL stay hidden

#### Scenario: Fewer missing futures statements keep the snooze
- **GIVEN** the 永豐期貨對帳單 10/27 task 缺 3 份日對帳單 is snoozed
- **WHEN** the reason becomes 缺 2 份日對帳單
- **THEN** the task stays hidden; 缺 4 份日對帳單, or any other change of the reason, SHALL bring it back

#### Scenario: Overdue wakes a snoozed task
- **GIVEN** the 房租 task due today is snoozed until 下週一 09:00
- **WHEN** the next day it is 已逾期
- **THEN** the task SHALL reappear in 已逾期

#### Scenario: Show snoozed tasks
- **GIVEN** two tasks are snoozed
- **THEN** the list SHALL end with 「另有 2 件稍後提醒 · 現在顯示」
- **WHEN** the owner presses 現在顯示
- **THEN** both tasks SHALL reappear, the line SHALL leave and the toast SHALL read 「已取消 2 件延後」 with 復原

#### Scenario: Everything snoozed
- **GIVEN** the only five tasks are snoozed, the earliest until 10/25 09:00
- **THEN** the card SHALL read 「目前沒有要處理的事」 and 「5 件稍後提醒，最早 10/25 09:00 回來」
- **AND** the subtitle SHALL read 「沒有要處理的事 · 5 件稍後提醒」

#### Scenario: Sunday menu
- **GIVEN** it is Sunday 10:00
- **THEN** 稍後提醒 SHALL offer 3 小時後 and 明天 09:00 only

### Requirement: One case at a time reconciliation

`/notifications/recon/:statementId` SHALL show a statement's open questions one inbox item at a time: a label and headline, a 日期 / 商家 / 金額 comparison of bank line and ledger entry with differing fields highlighted, the answers as full-width buttons (first one primary), 以後都這樣 as a switch where learning applies, 略過，稍後再看 and progress `n / total`. It SHALL open in the right pane of `/notifications` at ≥ 1024 px and full screen below, and SHALL read the list again after every answer.

#### Scenario: Keyboard
- **WHEN** the flow is open at 1440 px and no text field has focus
- **THEN** keys 1–4 SHALL pick an answer, S SHALL skip, ← and → SHALL move without answering and Esc SHALL close

#### Scenario: Keys while a sheet is open
- **WHEN** the record, match or pick sheet is open
- **THEN** the flow's keys SHALL do nothing

#### Scenario: Held key
- **WHEN** an answer key (1–4) or S is held down and repeats
- **THEN** the repeats SHALL be ignored, so one press sends at most one answer

#### Scenario: Answering moves on
- **WHEN** the owner presses 1 on the first question
- **THEN** the answer SHALL be applied through `POST /reconciliation/inbox/apply` and the second question SHALL show with progress `2 / 10`

#### Scenario: Refused because the question changed
- **WHEN** an answer is refused with `stale_case`
- **THEN** the flow SHALL show 「這一題的資料剛剛變了」 with 重新讀取, which reads the list again without sending the answer, and SHALL show no refusal code

#### Scenario: Which answers are remembered
- **GIVEN** a `bank_only` question with 記為支出…, 已記在別處，對到… and 忽略
- **WHEN** the step is shown
- **THEN** the switch SHALL sit before the answers and its line SHALL name 記為支出… and 忽略 as the answers that are remembered

#### Scenario: Record sheet shares the switch
- **WHEN** the owner unticks 以後…都這樣 in the record sheet and cancels it
- **THEN** the flow's switch SHALL be off

#### Scenario: Stop midway
- **WHEN** the owner closes after answering 4 of 10
- **THEN** the statement's task SHALL remain with 「6 筆要你決定」

#### Scenario: End state
- **WHEN** the last open question is answered or skipped
- **THEN** the screen SHALL show how many were handled and how many remain, with 繼續對帳 and 回到通知

### Requirement: Related questions handled together

When two open questions of a statement reference the same ledger entry (a bank-line question and the entry's own 你記了，銀行沒有), the flow SHALL show the bank-line question with a note naming the other one and SHALL apply the answer to that one case; the API rejects a request that mixes questions. The other question SHALL not be asked when the answer closed it, and SHALL be asked next when it is still open.

#### Scenario: Amount difference and missing bank line on one entry
- **GIVEN** an `amount_differs` question and a `ledger_only` question on entry 812
- **WHEN** the owner chooses 改成銀行的金額
- **THEN** one apply request SHALL carry the `amount_differs` case only, and after the list is read again the `ledger_only` question SHALL not be shown

#### Scenario: Not the same entry
- **GIVEN** the same pair
- **WHEN** the owner chooses 不是同一筆
- **THEN** the `ledger_only` question SHALL be the next one asked

### Requirement: Transfer and amount answers

When an item carries `transfer.adjust_transfer`, the flow SHALL offer 照帳單改這筆轉帳 (leg known: one tap) or 照帳單改轉帳… (pick the leg); when `transfer.pair_transfer.peer_candidates` is non-empty, 配成轉帳… with rows 「date from → to amount」, the amount without a sign; on an `ambiguous` case with a non-leg candidate, 改金額…. On `ambiguous` 對到… stays first. These SHALL call `POST /reconciliation/cases/{id}/actions` and show a refusal in plain words, never as a code.

#### Scenario: Pair a transfer
- **GIVEN** a `needs_peer` case with one peer candidate on 玉山銀行
- **WHEN** the owner picks 配成轉帳… and the candidate
- **THEN** the SPA SHALL post `{action: 'pair_transfer', params: {peer_line_id}}`, toast 「已配成轉帳：<account> <M/D>」 with 復原 and move to the next question

#### Scenario: Transfer leg known
- **GIVEN** an `amount_differs` case whose `adjust_transfer.entry_id` is set
- **WHEN** the owner picks 照帳單改這筆轉帳
- **THEN** the SPA SHALL post `{entry_id, line_id}` at once (no picker; the note said the other account's leg changes too, naming that account when `legs` gives it: both take the bank amount's size, each its own statement's date) and toast 「已照帳單改轉帳」 with 復原, or 「已照帳單改轉帳。另一個帳戶的那一題也處理了」 when the response's `peer_case_id` is set

#### Scenario: Ambiguous transfer leg
- **GIVEN** an `ambiguous` case where `adjust_transfer.entry_id` is null with two `candidate_entry_ids` and one other candidate
- **THEN** the answers SHALL read 已記在別處，對到…, 照帳單改轉帳…, 改金額…, 不是同一筆
- **WHEN** the owner picks 照帳單改轉帳…
- **THEN** the SPA SHALL ask which entry first (rows 「date 來源 → 目的 |amount| 改成 |bank amount|」 from `legs`, the title when no counter account) and send its id

#### Scenario: Transfer without a peer
- **GIVEN** a `needs_peer` case whose `peer_candidates` is empty
- **WHEN** the question shows
- **THEN** there SHALL be no 配成轉帳 answer and the hint SHALL say the other account's line has not arrived yet

### Requirement: Portfolio and system task sources

The page SHALL also read portfolio and system sources: pending dividends past their `payment_date`, the import failure behind the 匯入 dot, the 國泰 daily statement's pending dates and latest run (`/api/portfolio/imports/cathay-statement/pending`, `/runs/latest`), and skipped card-statement auto-pay (`GET /reconciliation/auto-pay`, rows paying in the last 30 days).

#### Scenario: Dividends past payment date
- **GIVEN** 玉山金 and 台積電 dividends are pending with payment dates before today
- **THEN** one 要你確認 task SHALL read 「股利待確認收款 · 2 筆」 and link to 股利

#### Scenario: Stale 國泰 run
- **GIVEN** at 07:00 the latest run is yesterday 06:41
- **THEN** a 系統 task SHALL say the 06:40 run did not report

#### Scenario: Held 國泰 date
- **GIVEN** `pending` returns 2026-10-28 with status `held`
- **WHEN** the owner presses 已處理 on that task
- **THEN** the SPA SHALL post the ack and the task SHALL disappear

#### Scenario: Auto-pay over the cap
- **GIVEN** the latest auto-pay row of the 國泰 CUBE statement is skipped with `over_cap`
- **THEN** a 系統 task SHALL read 「自動扣繳未執行：超過單筆上限」 and link to the statement

### Requirement: Empty state

When no task is counted, the page SHALL show 都處理好了, the next upcoming item from 追蹤中 if any, and a link to 追蹤中.

#### Scenario: Nothing to do
- **GIVEN** only tracking items exist
- **WHEN** the page renders
- **THEN** it SHALL show 都處理好了 and the nearest upcoming bill

### Requirement: E-invoice task and flow

E-invoices awaiting a decision (inbox `einvoices` in state `ambiguous` or `near`) SHALL form one 要你確認 task, 「電子發票 · N 張要確認」, counting 1 in the notification count, and naming up to three sellers.

The task SHALL open `/notifications/einvoices`: in the right pane at ≥ 1024 px, full screen below.

#### Scenario: One task in the count
- **GIVEN** 3 invoices to decide and 6 other counted tasks
- **THEN** 通知 SHALL show 7

### Requirement: E-invoice flow screen

The e-invoice flow SHALL show one invoice at a time with progress `n / N`:

- a kind chip with its reason;
- the invoice: seller, date, number, tax id, items and total;
- one answer button per candidate, 「連結 <name>」, with account, date, category and unsigned amount, and a chip naming what differs from the invoice (日期差 N 天, 金額差 $N); the first is solid unless the invoice is 差一點 beyond $50 or 20 % of its total;
- 都不是, 選其他帳… (rows laid out as the answers) and 記成新的一筆.

#### Scenario: Foreign-currency invoice against a main-currency candidate
- **WHEN** a 差一點 invoice totals 100.50 (fractional, a foreign-currency amount) and its first candidate records a whole 101
- **THEN** the answer SHALL show no 金額差 chip, the reason SHALL read 「商家名稱對得上，金額不同」 and no answer SHALL be solid

#### Scenario: Two candidates
- **GIVEN** an `ambiguous` invoice 路易莎咖啡 $85 on 10/22 with candidates 咖啡 −$85 on 玉山 Pi 卡 on 10/22 and 咖啡 −$85 in 現金 on 10/21
- **WHEN** the flow shows it
- **THEN** it SHALL read 有兩筆都像, list both candidates with keys 1 and 2, mark the second 「日期差 1 天」, and offer 3 都不是

#### Scenario: Near beyond the threshold
- **GIVEN** a `near` invoice $129 whose only candidate is −$200
- **WHEN** the flow shows it
- **THEN** it SHALL read 「商家名稱對得上，金額不同」, mark the candidate 「金額差 $71」 and show no solid answer

### Requirement: E-invoice flow answers

Keys 1–N SHALL pick candidates and N+1 都不是. S, ← → and Esc SHALL work as in the reconciliation flow. 連結 SHALL call `POST /einvoices/{id}/link` and 都不是 `POST /einvoices/{id}/dismiss`. 記成新的一筆 SHALL open the entry form prefilled with the invoice's date, amount, name (the item if one, else the seller), seller as merchant and number. The end state SHALL count linked, 都不是 and skipped invoices, and link to the invoices without an entry.

#### Scenario: Linking moves on
- **WHEN** the owner presses 1
- **THEN** `POST /einvoices/{id}/link` SHALL be sent with the first candidate's `entry_id`, or its `group_id` when the candidate is a group, and the next invoice SHALL show with progress `2 / 3`

#### Scenario: Undoing a link
- **WHEN** the owner links 路易莎咖啡 $85 and presses 復原 on the toast 「已連結：路易莎咖啡 $85」
- **THEN** `unlink` then `undismiss` SHALL be sent and the flow SHALL show that invoice again with its candidates

### Requirement: Invoices without an entry

When `remind_unmatched` is on, `unmatched` invoices SHALL form one 追蹤中 row, 「有發票沒有帳 · N 張」, with the top sellers and their counts. The row SHALL never count. It SHALL open `/notifications/einvoices?state=unmatched`, which groups the invoices by seller, ordered by count, then by total.

- **Group header:** the seller, the count, the tax id or 沒有統編, the number of earlier 不用記帳 when there were any, and the total.
- **Rows:** date, items and amount, with 記一筆, 選帳… and 不用記帳.

#### Scenario: Reminders off
- **GIVEN** `remind_unmatched` is false
- **THEN** no 有發票沒有帳 row SHALL appear, and the e-invoice task for invoices to decide SHALL still appear

#### Scenario: Recorded from the page
- **WHEN** the owner taps 記一筆 on an invoice and saves the prefilled entry
- **THEN** the invoice SHALL be linked by the save and SHALL leave the page on the next read

#### Scenario: Questions fill the read
- **GIVEN** `counts.einvoice_unmatched` is 3 and the read lists no unmatched invoice
- **THEN** the page SHALL ask to confirm the e-invoice questions first, link to the e-invoice flow, and SHALL NOT read 都整理好了

### Requirement: Unmatched invoice bulk dismiss, seller mute and undo

On the page for invoices without an entry:

- **Groups of two or more:** 「這 N 張都不用記帳」.
- **Seller mute:** when the seller has a tax id and an invoice carries `offer_mute`, 「這家以後都不提醒」 SHALL dismiss with `mute_seller: true`.
- **Undo:** every dismissal and mute SHALL show one toast with 復原.

#### Scenario: Mute a seller
- **GIVEN** 博客來 (統編 96922355) has 3 unmatched invoices and was marked 不用記帳 3 times before
- **WHEN** the owner taps 這家以後都不提醒
- **THEN** one dismiss request with `mute_seller: true` SHALL be sent, the 博客來 group SHALL disappear, and a toast 「以後不再提醒 博客來」 with 復原 SHALL show

#### Scenario: No tax id
- **GIVEN** 麥當勞 南京店 has no tax id
- **THEN** its group SHALL offer no mute and SHALL read 「沒有統編的商家無法設定不提醒」

#### Scenario: Undo a mute
- **GIVEN** the owner muted a seller from its group
- **WHEN** the owner taps 復原
- **THEN** `DELETE /einvoices/mutes/{tax_id}` SHALL be sent first and then `undismiss` for the invoice dismissed with the mute, and the group SHALL come back

#### Scenario: Bulk dismiss fails midway
- **GIVEN** a group of two invoices
- **WHEN** 這 2 張都不用記帳 dismisses the first and the second fails
- **THEN** the first SHALL stay dismissed, the toast SHALL say one was marked and the second failed, and its 復原 SHALL undismiss only the first

### Requirement: Balance alert tasks

The page SHALL show one task in 今天 for each account whose figure is below its `balance_alert_below`: the balance for a non-credit account, the `available_credit` returned by the account API for a credit account (the page SHALL NOT compute available credit itself). The task SHALL count, SHALL be snoozable, SHALL belong to the 財務 source, and SHALL disappear when the figure is at or above the threshold.

#### Scenario: Bank account below its threshold
- **GIVEN** 國泰活存 with a balance of 3,200 and a threshold of 5,000
- **WHEN** the page renders
- **THEN** 今天 SHALL show 「國泰活存 餘額偏低」 with 「剩 $3,200」 and 「提醒值 $5,000」, and the count SHALL include it

#### Scenario: One unit below a large threshold
- **GIVEN** a non-credit account with `balance_alert_below = 1000000000000.0001` and a balance of `1000000000000.0000`
- **THEN** the task SHALL show (amounts are compared as exact decimals, not as floating-point numbers)

#### Scenario: At the threshold
- **GIVEN** an account with a balance of 5,000 and a threshold of 5,000
- **THEN** no task SHALL show

#### Scenario: Card close to its limit
- **GIVEN** a card with a credit limit of 100,000, an `available_credit` of 12,000 and a threshold of 20,000
- **WHEN** the page renders
- **THEN** 今天 SHALL show 「可用額度偏低」 for that card with 「剩 $12,000」

#### Scenario: Topped up
- **GIVEN** a balance alert task for 國泰活存
- **WHEN** a transfer brings its balance to 8,000 and the center reloads
- **THEN** the task SHALL be gone and the count SHALL drop by one

### Requirement: Accounts that never raise a balance alert

Archived accounts, valuation-backed accounts, accounts whose balance is unavailable and credit accounts whose `available_credit` is null (no credit limit) SHALL produce no balance alert task.

#### Scenario: Card without a limit
- **GIVEN** a credit account with a threshold and no credit limit
- **THEN** no task SHALL show

#### Scenario: Archived account
- **GIVEN** an archived account below its threshold
- **THEN** no task SHALL show

### Requirement: One balance alert per shared credit limit group

Accounts sharing one credit limit SHALL produce at most one balance alert task: the member whose `available_credit` is furthest below its own threshold, the lowest account id on a tie.

#### Scenario: Two cards on one limit
- **GIVEN** two cards in one sharing group, each with an `available_credit` of 10,000, one of them with a threshold of 20,000
- **WHEN** the page renders
- **THEN** exactly one task SHALL show, with 「剩 $10,000」

#### Scenario: Equal shortfalls
- **GIVEN** two cards in one group, the first with threshold 0.30 and available credit 0.20, the second with threshold 0.20 and available credit 0.10
- **THEN** the task SHALL be the one of the lower account id (both are 0.10 below)

#### Scenario: Two members below their thresholds
- **GIVEN** two cards in one sharing group, card A with an `available_credit` of 10,000 and a threshold of 20,000, card B with an `available_credit` of 10,000 and a threshold of 50,000
- **WHEN** the page renders
- **THEN** exactly one task SHALL show, for card B

### Requirement: Combined cards without a shared limit group raise no balance alert

A credit account that belongs to a combined-card family (a master with combined cards, or a card combined into another account) and is in no shared credit limit group SHALL produce no balance alert task, because its `available_credit` does not reflect the family. In a shared credit limit group the family SHALL follow the group rule.

#### Scenario: Combined cards without a shared limit group
- **GIVEN** a master card and a card combined into it, neither in a shared credit limit group, each with a threshold above its `available_credit`
- **THEN** no task SHALL show for either

#### Scenario: Combined cards in a shared limit group
- **GIVEN** a master card and a card combined into it, both in one shared credit limit group, one of them with a threshold above its `available_credit`
- **THEN** exactly one task SHALL show for the group

### Requirement: Balance alert snooze

A snoozed balance alert task SHALL wake when its account's threshold changes and SHALL NOT wake when only the balance changes.

#### Scenario: Snoozed task and a changed threshold
- **GIVEN** a snoozed balance alert task
- **WHEN** the owner changes that account's threshold
- **THEN** the task SHALL show again if the figure is still below the new threshold

#### Scenario: Snoozed task and a new entry
- **GIVEN** a snoozed balance alert task
- **WHEN** a new expense lowers the balance further
- **THEN** the task SHALL stay snoozed

#### Scenario: Snoozed task that went away and came back
- **GIVEN** a snoozed balance alert task whose account rose to its threshold or above, so the task left the page
- **WHEN** the account later falls below its threshold again
- **THEN** the task SHALL show again without waiting for the earlier snooze to end
