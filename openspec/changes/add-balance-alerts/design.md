## Context

- `account.credit_limit` exists and is editable in 帳戶設定 › 信用卡. Nothing reads it for a warning today.
- The account API already returns `available_credit` on every account (`ledger_service._account_rows`): null unless the account is a credit account with a `credit_limit`; otherwise that account's own `credit_limit` plus the balance, where the balance is the sum over every account with the same `credit_sharing_id` (archived members included) when the account is in a sharing group. The accounts list and the account picker show it today. (The first draft said the SPA had no such figure; that was wrong.)
- An account's balance is `opening_balance + Σ ledger_entry.amount`; a card that owes money has a negative balance.
- `NotificationCenterService` already holds the account list (`accountList()`) for the bill source. Sources are pure functions in `components/notifications/sources/` returning `NotifTask[]`.
- The owner's stated pain with notifications before the center: too many counts. Every decision below is weighed against adding noise.

## Decisions

### D1. One column, meaning set by `is_credit`

`balance_alert_below NUMERIC(20,4) NULL`, `CHECK (balance_alert_below >= 0)`.

- Non-credit: alert when `balance < balance_alert_below`.
- Credit: alert when `available_credit < balance_alert_below`, with `available_credit` taken from the account API as it is (see D5).

One column and one settings row per account instead of two fields of which one is always meaningless. The cost: switching `is_credit` changes what the number means, so a write that changes `is_credit` clears the threshold unless the same request sets it.

Rejected: a percentage of the limit for cards. An amount reads the same on both kinds of account and matches how the owner thinks about a card ("less than 20,000 left").

Write path: a `PUT` that omits `balance_alert_below` keeps the stored value (as `cash_equivalent` does), so an older client body does not wipe it; an explicit `null` clears it; a `PUT` that changes `is_credit` without the key clears it. The SPA sends the key only when the value differs from the loaded one, and never while the row is disabled (an edit made before the row became disabled is dropped, the form shows the stored value again). When the save changes `is_credit` the loaded number belonged to the other kind: the typed value always goes out, the same number typed again included, and `null` replaces a stored value.

### D2. Tier and count (owner ruling 2026-12-25)

**Ruling: tier `today`, counted, off by default** (no account has a threshold until the owner sets one).

The reasoning behind the recommendation, kept for the record: tier `today`, counted. The owner sets each threshold by hand, so crossing one is by definition something they asked to be told about, and the default is off for every account.

Alternative: a 追蹤中 row (「2 個帳戶低於提醒值」), never counted. Quieter, but 追蹤中 is folded, so the alert is easy to miss, which defeats it.

### D3. Computed in the SPA

`balanceTasks({ accounts, today })` in `sources/balance.ts`, fed from `accountList()`. No endpoint, no stored alert state, nothing to acknowledge: the task exists exactly while the figure is below the threshold.

Trade-off: the alert is only as fresh as the account list the center last loaded. That is the same freshness as the bill tasks.

Amounts are compared in exact units of 0.0001 (`moneyUnits`, BigInt), never as floats: figures one unit apart differ, and equal shortfalls inside a sharing group tie.

### D4. Which accounts can alert

Skipped: archived accounts; `balance_kind: "valuation"`; non-credit accounts with `balance === null`; credit accounts with `available_credit === null`, which is every credit account with no `credit_limit` (the settings row is disabled with the hint 「先設定信用額度」); credit accounts in a combined-card family without a `credit_sharing_id` (D5; the settings row is disabled with the hint 「先設定共用額度」).

Included: `cash_equivalent` points accounts and accounts with `include_in_total = false`. The owner opted in per account.

Foreign-currency accounts compare in their own currency; no FX conversion.

### D5. Shared limits and combined cards (owner ruling 2026-12-25)

`credit_sharing_id` groups cards under one limit; `combined_account_id` bills child cards on a parent's statement.

**Ruling: the SPA does not compute available credit.** It reads `available_credit` from the account list. That figure is pooled already: each member of a sharing group gets its own `credit_limit` plus the sum of the balances of every member, archived ones included. A member without a `credit_limit` has `available_credit = null` and cannot alert.

**Ruling: at most one task per sharing group.** Among the listed members that have a threshold and an `available_credit` below it, the task goes to the one furthest below its threshold (largest `balance_alert_below - available_credit`); on a tie, the lowest account id. The task shows that member's own figures. Members can carry different limits and different thresholds; no further rule is needed, because each member is judged on its own `available_credit`.

**Ruling (2026-12-25, second message): a combined-card family without a sharing group never alerts.** An account belongs to a combined family when it is a master (`combined_child_ids` is not empty) or a child (`combined_account_id` names another account). Without a `credit_sharing_id` the API's `available_credit` is wrong for both: the child's balance is its purchases without the payments booked on the master, so its figure only falls and would alert falsely; the master's figure leaves the children's purchases out, so it is too high and would miss the alert. Such an account produces no task, and its settings row is disabled with the hint 「先設定共用額度」. A threshold already stored on it is kept, not cleared. A combined family whose accounts carry a `credit_sharing_id` follows the sharing-group rule above.

The accounts list and the account picker show the same unreliable figure for such families. That is not changed here; a separate issue assesses computing it from `family_balance`.

### D6. Snooze and wake

Task id `balance:<accountId>`. `wake: { key: <threshold> }`: changing the threshold wakes a snoozed task. The balance is deliberately not a wake value; it moves with every entry and would wake the task constantly.

A snooze does not outlive its task. The center already removes a snooze entry once a settled round no longer has that task while its source read ok, so a task snoozed, cleared by a top-up (or by lowering the threshold under the figure) and crossed again later shows again as new work. While the task stays below its threshold, a snooze holds whatever the balance does.

### D7. Row content

| Field | Non-credit | Credit |
|---|---|---|
| icon | `pi-wallet` | `pi-credit-card` |
| title | `{name} 餘額偏低` | `{name} 可用額度偏低` |
| when | `剩 {balance}` | `剩 {available_credit}` |
| meta | `提醒值 {threshold}` | `提醒值 {threshold} · 額度 {limit}` |
| amount | `null` | `null` |
| primary | 查看帳戶 → `/accounting/accounts/:id` | same |
| secondary | 調整提醒 → `/accounting/accounts/:id/settings#s-basic` | `…#s-card` |
| sortKey | `today` | `today` |

A negative balance on a non-credit account keeps its sign in the app's money format (`剩 −$1,200`, the minus sign of `formatMoney`); do not reword. `source: 'ledger'`, `from: 'balance'`.

`balance` is a source of its own (`SOURCE_NAMES.balance = '餘額提醒'`): it settles when the account list answers, and a failed account read names it in the failure line next to 帳單. The function returns non-credit accounts first, then cards; the page then applies its usual order inside the tier (`sortKey`, then task id).

The 調整提醒 link carries a fragment; 帳戶設定 scrolls to `#s-<section>` after it loads (it ignored fragments before).

### D8. Settings UI

A sheet row like `credit_limit` (`SheetRow` gains `'balance_alert_below'`), using the amount keypad; empty saves `null` and the row reads 未設定. Section map: `'basic'` for non-credit, `'card'` for credit. Field error under the row, as the other rows do.

### D9. Import

The MOZE backup import has no such field. It SHALL NOT clear `balance_alert_below`, whatever `settings_locally_edited` says.

## Risks

- Noise, if the owner sets thresholds on accounts whose balance sits near them. Mitigated by default-off, snooze, and D2's alternative.
- D5: the credit figure is the API's `available_credit`, so the alert is exactly as right as the number the accounts list already shows. The SPA must not derive its own.
