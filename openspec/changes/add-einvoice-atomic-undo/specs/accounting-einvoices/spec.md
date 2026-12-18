## ADDED Requirements

### Requirement: Atomic e-invoice restore

`POST /einvoices/{id}/restore` (write scope; at most one of `expect_entry_id`, `expect_group_id`, `expect_dismissed`) SHALL undo an owner link or an owner/runbook dismissal in one transaction, returning the invoice to `ambiguous`, `near` or `unmatched` from its current candidates without auto-linking. It SHALL refuse without writing on `void` (`einvoice_void`), a non-owner link, an unmet expectation or a non-restorable state (`einvoice_changed`), or a muted seller (`seller_muted`).

#### Scenario: Link then restore
- **GIVEN** an invoice with two matching rule candidates that the owner linked to entry X
- **WHEN** `POST /einvoices/{id}/restore` is called with `expect_entry_id: X`
- **THEN** the link row and entry X's `invoice_number` stamp SHALL be cleared and the invoice SHALL return to `ambiguous` with the same candidates in one transaction

#### Scenario: 都不是 then restore
- **GIVEN** a `near` invoice the owner dismissed (`dismiss_reason: "owner"`)
- **WHEN** `POST /einvoices/{id}/restore` is called with `expect_dismissed: true`
- **THEN** `dismiss_reason` SHALL be cleared and the invoice SHALL return to `near`

#### Scenario: Undoing 都不是 does not remove a link made since
- **GIVEN** an invoice the owner dismissed and has since linked to entry Y
- **WHEN** `POST /einvoices/{id}/restore` is called with `expect_dismissed: true`
- **THEN** the call SHALL be refused with 409 `einvoice_changed` and the link and stamp on entry Y SHALL remain untouched

#### Scenario: A link made since is not removed
- **GIVEN** an invoice that was linked by the owner to entry X and has since been linked to entry Y
- **WHEN** `POST /einvoices/{id}/restore` is called with `expect_entry_id: X`
- **THEN** the call SHALL be refused with 409 `einvoice_changed` and the link and stamp on entry Y SHALL remain untouched

#### Scenario: An expectation compares the current state only
- **GIVEN** an invoice the owner linked to entry X, then linked to entry Y, then linked to entry X again
- **WHEN** `POST /einvoices/{id}/restore` is called with `expect_entry_id: X` by the first link's 復原
- **THEN** the restore SHALL proceed, because the current link sits on X (answers are not versioned)

#### Scenario: Seller muted
- **GIVEN** an owner-linked or owner-dismissed invoice whose seller tax id is muted
- **WHEN** `POST /einvoices/{id}/restore` is called
- **THEN** the call SHALL be refused with 409 `seller_muted` and the invoice, link and stamp SHALL remain untouched
