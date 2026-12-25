## Why

The ledger knows every account's balance and every card's `credit_limit`, and the notification center is the one place the owner looks for things to act on, but nothing tells the owner that a bank account is running low or a card is close to its limit. MOZE added 帳戶餘額與可用額度提醒 in 4.2.1; this change brings the same idea into the notification center. Only the feature's name is taken from MOZE's release notes: the behaviour below is designed for Home Hub.

The owner asked for this draft on 2026-12-24 and ruled on D2 and D5 on 2026-12-25 (recorded in `design.md`). The draft was written against `28a4262` and re-checked against `main` at `41d563ef` before work started.

## What Changes

- **One nullable threshold per account**, `balance_alert_below`, in the account's own currency. On a non-credit account it is compared with the balance; on a credit account with the `available_credit` the account API already returns (the account's `credit_limit` plus the balance, pooled across a shared-limit group). The SPA does not recompute that figure.
- **A notification source** `balance`: one task per account whose figure is below its threshold, shown in 今天, counted, snoozable, gone as soon as the figure is back at or above the threshold. Computed in the SPA from the account list the center already loads; no new endpoint.
- **Account settings rows**: 餘額低於…時提醒 under 基本 for non-credit accounts, 可用額度低於…時提醒 under 信用卡 for credit accounts. 未設定 means off, which is the default for every account.

## Non-goals

- "The debit account cannot cover the card bill due on the 28th." The data exists (auto-pay rows carry the debit day, amount and account) and it is probably the more useful alert, but it is a forecast, not a threshold; it deserves its own change.
- Push, e-mail or LINE delivery. The task appears in the center and its count only.
- Valuation-backed accounts (`balance_kind: "valuation"`) and portfolio cash accounts.
- A global default threshold or per-group thresholds.
- Fixing the available credit shown for a combined-card family without a shared limit group (accounts list, account picker). Such accounts get no alert here; the figure itself is a separate issue.

## Impact

- **API**: `services/accounting-service/app/models/ledger.py` (`Account`), a new alembic revision, `app/schemas` account in / out models, account write validation in the account service, `tests/integration` account tests, `services/accounting-service/README.md`.
- **Frontend**: `models/accounting.model.ts` (`LedgerAccount`), `components/accounting/account-settings/*`, new `components/notifications/sources/balance.ts` (+ spec), `components/notifications/notif-task.ts` (`NotifSourceKey`), `services/notification-center.service.ts`.
- **Specs**: `accounting-ledger`, `frontend-accounting-ledger`, `frontend-notification-center`. The last capability is introduced by `add-notification-center`, which is not archived yet; archive that change first or fold this delta into it.
- **Data / Migration**: one nullable column, no backfill. The revision follows `e6a2c9d4f1b8`; the service keeps a single head.
