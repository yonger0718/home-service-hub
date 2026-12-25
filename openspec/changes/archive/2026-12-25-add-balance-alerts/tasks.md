## 1. Rulings

- [x] Owner rulings on design D2 (tier and count) and D5 (shared limits), 2026-12-25; recorded in `design.md`
- [x] Read how the account API builds `available_credit` for a `credit_sharing_id` group; D5 updated

## 2. Accounting service

- [x] Alembic revision after `e6a2c9d4f1b8` (single head): `account.balance_alert_below NUMERIC(20,4) NULL` with `ck_account_balance_alert_nonneg`
- [x] `Account` model, account in / out schemas, account write path: accept, validate `>= 0`, clear on an `is_credit` change that does not set it
- [x] MOZE backup import leaves the column untouched
- [x] Integration tests: round trip, negative rejected, cleared on `is_credit` flip, survives an import
- [x] Migration test in the style of the existing revision tests; README field list

## 3. Notification source

- [x] `LedgerAccount.balance_alert_below?: string | null`
- [x] `sources/balance.ts`: `balanceTasks` per design D3–D7, non-credit first
- [x] `sources/balance.spec.ts`: below / equal / above, archived, valuation, null balance, card without limit (`available_credit` null), negative balance, foreign currency, sharing group yields one task on the member furthest below its threshold (tie: lowest id), the source never derives available credit from `credit_limit`
- [x] `NotifSourceKey` gains `'balance'`; wire into `NotificationCenterService.allTasks` under the `accounts` guard
- [x] Combined-card family without a sharing group (owner ruling 2026-12-25): neither the master nor a combined card raises a task; with a sharing group the group rule applies unchanged; a card in no family and no group still alerts on its own. `balance.spec.ts` covers the four cases
- [x] Snooze: threshold change wakes; balance change does not
- [x] `notifications.integration.spec.ts`: the task renders in 今天 and counts once

## 4. Account settings

- [x] 餘額低於…時提醒 row in 基本 (non-credit) and 可用額度低於…時提醒 row in 信用卡 (credit), sheet + keypad, 未設定 when empty
- [x] Credit row disabled with 「先設定信用額度」 while `credit_limit` is empty
- [x] Credit row disabled with 「先設定共用額度」 on a master or a combined card without a sharing group (checked after the credit limit); a threshold already stored there is left alone. `account-settings.spec.ts` covers master and combined card, with and without a group
- [x] `account-settings.spec.ts`: save, clear, disabled state, dirty-form behaviour
- [x] Rendered check at 1440 and 390, light and dark (run at 1440 / 1024 / 768 / 760 / 390 with stubbed, invented data; one finding, the 調整提醒 landing scroll at 760–768 px, is issue #559)

## 5. Close

- [x] `pytest`, `npm test`, `npm run build`
- [x] Archive `add-notification-center` first, or fold the `frontend-notification-center` delta into it (archived first)
