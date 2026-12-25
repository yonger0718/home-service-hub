# Tasks

## 1. Backend (PR 1)

- [ ] 1.1 Migration: `broker_import_batch`, `broker_import_batch_item`; downgrade refused once a batch exists
- [ ] 1.2 Token scope `confirm` in the shared token auth module, with a route dependency
- [ ] 1.3 Dry run writes nothing (exchange rates included); row errors carry a `code`
- [ ] 1.4 Preview: outcomes, held rows, coverage, gap warning, digest
- [ ] 1.5 Endpoints: create, list, read, summary, reject, confirm
- [ ] 1.6 Confirmation: bound to hash and digest, all or nothing, follow-up hints, no chain
- [ ] 1.7 Undo and the command line module
- [ ] 1.8 Retention job
- [ ] 1.9 Tests with invented data; migration checked on a PostgreSQL copy

## 2. Host job and reminder (PR 2)

- [ ] 2.1 Folder job: preview only, content recognition, skip with a hint, state file, lock, latch
- [ ] 2.2 Mail dates: script permissions listed to the owner first; dates only
- [ ] 2.3 Reminder after three market days without a covering file; several mails in one reminder
- [ ] 2.4 Notifier lines with counts only

## 3. Frontend (PR 3)

- [ ] 3.1 Status card on the import page; notification source
- [ ] 3.2 Confirmation screen bound to hash and digest; held count; flagged rows; follow-up hints
- [ ] 3.3 Rendered check

## 4. Close

- [ ] 4.1 First production use confirmed by the owner
- [ ] 4.2 Archive
