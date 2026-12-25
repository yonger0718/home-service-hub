# Tasks

## 1. Backend (PR 1)

- [x] 1.1 Migration: `broker_import_batch`, `broker_import_batch_item`; downgrade refused once a batch exists
- [x] 1.2 Token scope `confirm` in the shared token auth module, with a route dependency
- [x] 1.3 Dry run writes nothing (exchange rates included); row errors carry a `code`
- [x] 1.4 Preview: outcomes, held rows, coverage, gap warning, digest
- [x] 1.5 Endpoints: create, list, read, summary, reject, confirm
- [x] 1.6 Confirmation: bound to hash and digest, all or nothing, follow-up hints, no chain
- [x] 1.7 Undo and the command line module
- [x] 1.8 Retention job
- [x] 1.9 Tests with invented data; migration checked on a PostgreSQL copy

## 2. Host job and reminder (PR 2)

- [x] 2.1 Service: folder runs and mail days (tables, routes), summary with the last run and the reminder
- [x] 2.2 Folder job: preview only, recognised by the service, skip with a count, state file, lock, latch, run report
- [x] 2.3 Mail days file read by the job; reminder after three market days without a covering file, merged
- [x] 2.4 Notifier block with counts and days only
- [x] 2.5 Timer and service unit files (not installed by the change)
- [ ] 2.6 Mail script: permissions listed to the owner first; days only

## 3. Frontend (PR 3)

- [ ] 3.1 Status card on the import page; notification source
- [ ] 3.2 Confirmation screen bound to hash and digest; held count; flagged rows; follow-up hints
- [ ] 3.3 Rendered check

## 4. Close

- [ ] 4.1 First production use confirmed by the owner
- [ ] 4.2 Archive
