## 1. Backend
- [x] Add the read-only deletion preview and exact-set token guard before preparation and locks.
- [x] Require owner scope for confirming queries and update the router docstring.
- [x] Recheck the preview under existing group/member locks and child locks before writes.
- [x] Write integration tests for admin/legacy deletion, no-confirmation snapshots, wrong/stale tokens, write-only 403, and member_locked precedence.
- [x] Adapt existing intentional-deletion and race scenarios to explicit confirmation.
- [ ] Operator: run backend integration tests against the reachable test database (not run in this session).

## 2. SPA
- [x] Add optional confirm_token transport and preserve independent drop_children.
- [x] Show a deletion list on 409, retry the identical body only on confirmation, and preserve cancellation.
- [x] Audit period-member and undo paths; preserve complete membership on ordinary updates.
- [x] Add removal, cancellation, stale-preview and malformed-preview specs.
- [x] Run the requested accounting/service frontend specs (132 files, 3,606 tests passed).
- [x] Record browser visual checks: not run; no Playwright/browser tooling is available in the worktree or shared frontend dependencies.

## 3. Specification and delivery
- [x] Write proposal and short accounting-ledger/frontend-accounting-ledger deltas; defer omitted-field alignment.
- [x] Attempt strict OpenSpec validation: skipped after npm registry DNS failed with ENOTFOUND; local scenario/length checks passed.
- [x] Review changed-file scope and commit locally on the current branch in separate backend, frontend and specification commits.

## Validation notes

- Frontend: `npx ng test --watch=false --include='src/app/components/accounting/**/*.spec.ts' --include='src/app/services/**/*.spec.ts'` passed from `frontend/`.
- Backend: changed Python files parsed with `ast.parse`; no Python test suite was executed. The operator must run the new confirmation integration tests and affected split, dissolve, child, edit-lock, coverage and reward suites.
- OpenSpec: `npx -y @fission-ai/openspec@latest validate guard-split-member-delete --strict` could not resolve registry.npmjs.org (ENOTFOUND). Every delta requirement has a scenario and is under 500 characters, including its scenario.
- Visual: confirmation dialog is covered in component specs, including initial focus and Escape cancellation; 1440/820/390 light/dark browser screenshots are unverified.
