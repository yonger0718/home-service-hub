# Merge / release: recorded answers

Each `*.contract.json` here is one real answer of the accounting service's merge / release routes
(`POST /splits/merge`, `POST /splits/{group_id}/release`, `GET /splits/{group_id}/release-preview`), with invented
data. Two test suites read this folder:

- the service writes and guards the files: `services/accounting-service/tests/integration/test_merge_release_contract.py`
  builds each scenario against a database, takes the route's answer and fails when it differs from the file;
- the app reads them: `frontend/src/app/components/accounting/merge-release-contract.spec.ts` hands every body to the
  strict parsers and sentence builders of `merge-release.ts` and fails when one is refused or reads differently.

So a body the service really sends and the app would refuse (the owner would see 「讀不到…」 and no confirm button)
fails a test on one side or the other.

A file holds `scenario`, `about`, the `request` that was sent, the `status` and the `body` as it came over the wire.
For a coded 409 it also holds `code` and `detail`: the message's JSON parsed, for the reader; `body` stays the truth.
`index.contract.json` names every scenario; the app's spec checks that it reads exactly those.

After an intended change of a body:

1. in `services/accounting-service`: `MERGE_RELEASE_CONTRACT_WRITE=1 pytest tests/integration/test_merge_release_contract.py`
2. in `frontend`: `npx ng test --no-watch --include src/app/components/accounting/merge-release-contract.spec.ts`
3. commit the changed files with the change. A new scenario also needs its import in
   `frontend/src/app/components/accounting/testing/merge-release-contract.ts`.

The files do not change from run to run: every service test starts from empty tables with the sequences restarted,
each scenario creates its rows in a fixed order, and every date is a constant, so the ids and the confirmation codes
(a hash of ids) are stable. The error body's `trace_id`, random per request, is written as null.
