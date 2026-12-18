## ADDED Requirements

### Requirement: Atomic e-invoice undo and recovery retry

In the e-invoice confirm flow and 有發票沒有帳, 復原 of a link SHALL send one `POST /einvoices/{id}/restore` with the linked target (`expect_entry_id` or `expect_group_id`), and 復原 of 都不是 SHALL send one restore with `expect_dismissed: true`. A failed restore SHALL toast `復原沒成功：…` and leave the invoice answered. In 有發票沒有帳, a failed undo SHALL keep its invoices hidden until the re-read succeeds, and a failed re-read SHALL keep them hidden and show a 重試 control.

#### Scenario: Undoing a link sends one restore call
- **GIVEN** the owner just linked an invoice to entry X in the confirm flow or 有發票沒有帳
- **WHEN** the owner presses 復原 on the toast
- **THEN** the client SHALL send one `POST /einvoices/{id}/restore` with `expect_entry_id: X` and SHALL NOT call `unlink` or `undismiss`

#### Scenario: Failed restore leaves the invoice answered
- **GIVEN** the owner just linked or dismissed an invoice in the confirm flow
- **WHEN** the owner presses 復原 and `POST /einvoices/{id}/restore` fails with 409
- **THEN** the toast SHALL read `復原沒成功：…` and the invoice SHALL stay answered

#### Scenario: Failed undo followed by a failed re-read shows retry
- **GIVEN** the owner hid invoices in 有發票沒有帳 and presses 復原
- **WHEN** the undo fails and the follow-up inbox re-read also fails
- **THEN** those invoices SHALL remain hidden and the page SHALL show a visible error with a 重試 button that un-hides them only after a retry read succeeds
