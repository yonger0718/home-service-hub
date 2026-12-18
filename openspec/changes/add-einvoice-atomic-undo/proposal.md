## Why

Undoing an owner e-invoice link in the confirm flow currently takes two separate requests (`POST /einvoices/{id}/unlink` followed by `POST /einvoices/{id}/undismiss`), and undoing 都不是 calls `undismiss`. If only the unlink succeeds, the invoice is left `dismissed(owner)`. Even when both succeed, `undismiss` leaves the invoice `unmatched` until the next daily matcher run, so it drops out of the confirm list in the meantime. Issue #454 (frontend follow-up #461).

## What Changes

- Backend: add `einvoice_service.restore` and `POST /einvoices/{invoice_id}/restore` (`write` scope, optional `EinvoiceRestoreIn` with `expect_entry_id` / `expect_group_id`) that checks preconditions under the e-invoice advisory lock, clears any owner link and entry `invoice_number` stamp, and re-evaluates the invoice's own candidates in one transaction, returning `ambiguous`, `near`, or `unmatched` (never auto-linking). Keep `unlink` and `undismiss` unchanged for other screens.
- Frontend (#461): switch the confirm flow's 復原 to `POST /einvoices/{id}/restore` and remove the two-step call and its partial-failure message.

## Impact

- Backend: `app/schemas/einvoices.py`, `app/services/einvoice_service.py`, `app/routers/einvoices.py`, `tests/integration/test_einvoice_actions.py`, `services/accounting-service/README.md`. No database migration.
- Frontend (#461): e-invoice confirm flow undo action (tracked separately).
- OpenSpec: `accounting-einvoices` (`Atomic e-invoice restore`).
