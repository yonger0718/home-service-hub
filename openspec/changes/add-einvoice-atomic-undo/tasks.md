## 1. Backend (#454)

- [x] 1.1 Add `EinvoiceRestoreIn` schema (`expect_entry_id`, `expect_group_id`, at most one)
- [x] 1.2 Add `einvoice_service.restore` under `lock(db)` with pre-write checks, atomic link/stamp removal, and single-invoice candidate re-evaluation (no auto-link)
- [x] 1.3 Add `POST /einvoices/{invoice_id}/restore` (`write` scope, `_writes()` transaction)
- [x] 1.4 Add integration tests covering owner link restore (`ambiguous`, `near`, single rule candidate, no candidate, settings disabled), 都不是 restore, refusals (`einvoice_void`, `einvoice_changed`, `seller_muted`), halfway failure rollback, and scope enforcement
- [x] 1.5 Document `POST /einvoices/{id}/restore` in `services/accounting-service/README.md`

## 2. Frontend (#461)

- [ ] 2.1 Switch the confirm flow's 復原 to `POST /einvoices/{id}/restore`
- [ ] 2.2 Remove the two-step `unlink` + `undismiss` call and its partial-failure message
