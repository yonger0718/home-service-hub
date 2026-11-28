# Futures page alignment, PR B: run counts, 已處理 undo, previous trading day

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Owner request 2026-11-28, the part that needs a deploy: (3) #446 「沒有新的對帳單」 on a quiet morning, (8) a 復原 on 已處理 for 國泰 and 永豐期貨 (#426), and a `prev_trading_day` field on the futures summary for the later stale-warning design.

**Architecture:** The two statement workers (accounting-service) report only the files they had to look at. The portfolio API gains two undo endpoints that restore the ack fields an ack replaced, refusing when the row changed since, and one summary field read from `price_history`. The SPA adds 復原 to the four 已處理 call sites. No migration.

**Tech Stack:** FastAPI + SQLAlchemy (stock-portfolio-service), Python worker (accounting-service), Angular 21 + vitest (frontend).

**Spec:** owner rulings 2026-11-28 (chat), recorded here; #446 and #426 issue bodies; futures statement design `docs/superpowers/specs/2026-11-25-sinopac-futures-statement-design.md` §6.3 / §8.

## Global Constraints

- No migration. No change to the ack endpoints' existing behaviour except the response body named below.
- Undo is refused when the row changed after the ack: the SPA shows 「這筆已經變動，沒有復原」.
- An undo can only make a row pending again; it can never hide an incident (server-checked).
- `prev_trading_day`: the latest `price_history.date` with `market = 'TW'` and `source` in (`TWSE`, `TPEx`) (exchange closes only, never a yfinance row) strictly before `as_of` (Asia/Taipei today by default); `null` when there is none. The SPA does not use it in this PR.
- Copy is exact: 「今天 06:46 · 沒有新的對帳單」 (time from the run), toast 「已處理：<name>」 with action 復原, undo success 「已復原：<name>」, refusal 「這筆已經變動，沒有復原」.
- Tests use fictional data only. Never run alembic or uvicorn from a worktree.
- Deploy (portfolio API, both workers, SPA) only after an explicit owner go.

## Review Focus

1. Two acks in a row on one futures row (conflict, then findings) share `ack_at`: undoing the second must restore exactly what it replaced and keep the first.
2. An undo that arrives after a new statement or new findings changed the row: refused, nothing written.
3. A forged undo body that would set the ack to the current sha (hiding the incident): refused.
4. A latched or failed run still reports its counts the same way; a `--retry` / `--file-id` run counts the files it posts.
5. A day with no `price_history` row before `as_of` (fresh install, or only US rows): `null`, no error.

---

### Task 1: Workers report only files not already settled (#446)

**Files:** `services/accounting-service/worker/cathay.py`, `worker/sinopac_futures.py`, their tests, `deploy/statements/README.md`.

- `files_seen` becomes the number of listed files that are **new to this run**: not settled in the state file (`self.known(item)` false) and, for 國泰, not a held file already posted before with the same Drive id and md5. Counted before the loop, so a run that stops early still reports the same number. `posted` counts only those new files. `--file-id` and `--retry` keep their filters first and count what they post. Validate mode (futures loads no state) counts every listed file, as today.
- 國泰 held files (the only non-terminal outcome; 永豐期貨 has none): the worker still re-posts them every run (unchanged, so a fixed symbol map imports them), but it now records a non-terminal state entry `{"outcome": "held", "md5", "trade_date", "at"}` under the same `<drive_file_id>:<sha>` key, so the next run knows the file is not new. `known()` is unchanged (held is not in TERMINAL). A later terminal outcome overwrites the entry; the `--retry` path that today pops a terminal entry on a held answer writes the held entry instead.
- Tests: a run with 3 listed files of which 2 are known reports `files_seen: 1`; a run with all known reports `files_seen: 0, posted: 0`; a held file: first run `files_seen: 1, posted: 1`, second run (same md5) re-posts it but reports `files_seen: 0, posted: 0`; a held file whose md5 changed counts as new; a latched stop after the first new file still reports the full new count.
- README: `files_seen` = files the run had to look at (not yet settled).
- The SPA rule is unchanged: `files_seen === 0 && posted === 0` → 「沒有新的對帳單」. A spec test pins the 06:46 line for both cards.

### Task 2: Undo endpoints (portfolio API)

**Files:** `app/services/broker_cathay_statement_service.py`, `app/services/sinopac_futures_statement_service.py`, `app/routers/imports.py`, integration tests, README.

- `POST /cathay-statement/days/{trade_date}/ack` keeps 200 and adds `undo: {ack_at, prev: {ack_sha256, ack_status, ack_at}}` (the values it replaced).
- `POST /sinopac-futures-statement/days/{key}/ack?status=` changes 204 → 200 with `{undo: {status, ack_at, prev: {...}}}`; `prev` holds `ack_sha256`, `ack_status`, `ack_at` for a conflict ack and `ack_findings_sha`, `ack_at` for a findings ack.
- New `POST …/ack/undo` (cathay: `/cathay-statement/days/{trade_date}/ack/undo`; futures: `/sinopac-futures-statement/days/{key}/ack/undo?status=`) with body = that `undo` object (extra=forbid, shas `^[0-9a-f]{64}$` or null).
  - Under the row lock (cathay `with_for_update`, futures `futures_lock`): the row's ack still equals what this ack wrote (`ack_at` equal, and the acked sha / status still equal the row's current sha / status / findings_sha) — otherwise 409 `{"detail": "changed"}`.
  - Restored values must leave the row pending (cathay: the `_pending_filter` conditions evaluated on the row in Python, one shared helper; futures: `_conflict_pending` / `_findings_pending` true) — otherwise 422, nothing written.
  - Then write `prev` back; 200 `{}`.
- Tests: ack → undo → pending again with the exact prior values; undo after a new import changed `last_sha256` / `findings_sha` → 409; undo twice → second 409; forged `prev` equal to current → 422; conflict then findings ack on one futures row, undo findings → conflict ack kept, `ack_at` back to the conflict ack's time.

### Task 3: `prev_trading_day` on the futures summary

**Files:** `app/services/futures_summary_service.py`, `app/schemas/futures_summary.py`, `tests/integration/test_futures_networth.py` (or a new summary test), frontend `models/portfolio.model.ts` (type only).

- `summary()` adds `prev_trading_day: str | None` at the top level, in every branch (including `value: None`).
- Tests: rows on 10/22 and 10/23, `as_of` 10/24 → `2026-10-23`; `as_of` 10/23 → `2026-10-22` (today's close does not count); only a `market='US'` row or a `source='yfinance'` row → `null`; no rows → `null`.

### Task 4: SPA 復原 on 已處理

**Files:** `services/portfolio.service.ts` (`ackCathayDay` / `ackFuturesItem` return the undo object; `undoCathayAck` / `undoFuturesAck`), `components/notifications/notifications.ts`, `portfolio/import/cathay-status-card`, `futures-status-card`, specs.

- After a successful ack: `toast.done('已處理：<name>', { undo })`; 復原 posts the undo, then refreshes the source (`center.invalidate()` / the card's reload, as the ack does today) and toasts 「已復原：<name>」. A 409 → error toast 「這筆已經變動，沒有復原」 and a refresh; any other failure → 「復原失敗」 with the usual retry text of that screen.
- The existing 「<name>：已經不需要處理」 (404 on ack) path is unchanged.
- Tests per call site: ack → toast with 復原 → undo request body equals the ack's `undo` → success toast + refresh; 409 → the changed toast.

### Task 5: Screenshots and docs

- Fictional-data shots (390 / 1100 / 1440, light / dark): both cards on a quiet morning, the ack toast with 復原, the changed toast.
- READMEs: the two new routes, the ack response bodies, `prev_trading_day`.

### Task 6: Discord notifier copy matches the app (owner ruling 2026-11-28: fold into PR B)

**Files:** `services/accounting-service/notify/cathay.py`, `notify/sinopac_futures.py`, `tests/notify/test_cathay*.py`, `tests/notify/test_sinopac_futures.py`.

- 國泰 conflict: 「收到內容不同的同日對帳單」; an unknown held reason: 「保留：需要確認」 (never the raw code).
- 永豐期貨 conflict: 「收到內容不同的同日對帳單」 / 「收到內容不同的同月對帳單」.
- 永豐期貨 findings use the app's words and rule (`frontend/.../sinopac-futures.ts` `futuresReasonText` after PR A): 前日餘額接不上（MM/DD）, 缺 N 份日對帳單, 月初餘額接不上, B/G/H/K 「…與日對帳單加總不符」, M 「月底餘額與最後一份日對帳單不符」, unknown 「對帳單有待確認的差異」 once; at most two, then ` 等 N 項` (N all reasons, a cut code counts as one). The notifier's kind check (a `prev` only on a day, the month codes only on a month) stays: a code on the wrong kind counts as unknown.
- The notifier never renders `since`, so there is no 「自 MM/DD 起」 to change.
- Tests: a table mirroring the SPA's `futuresReasonText` cases, the 國泰 held fallback, both conflict texts.

## Deploy (after owner go)

Portfolio API first (new routes; the old SPA ignores the new body and still works with 200 instead of 204), then the SPA, then the accounting-service release for the two workers and the notifier (next 06:40 / 06:45 run shows the new count; next notify run the new copy). Rollback: previous portfolio release dir, previous SPA, previous worker / notifier release.
