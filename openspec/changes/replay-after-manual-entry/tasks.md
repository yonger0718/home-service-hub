## 1. Orchestrator coalescing and shared scheduling helper

- [x] 1.1 Add thread-safe single-pending-slot coalescing (`_PENDING_LOCK`, `_CHAIN_RUNNING`, `_PENDING_CHAIN`) to `schedule_chain_sync` in `app/services/post_import_orchestrator.py` and reset it in `reset_state_for_tests()`
- [x] 1.2 Add `ScheduleOutcome`, `request_chain`, and `schedule_write_recalc` in `app/services/post_import_orchestrator.py` (never raises; stamps `X-Recalc-Scheduled` and `X-Recalc-From`)
- [x] 1.3 Delegate `_maybe_schedule_chain` in `app/routers/imports.py` to `post_import_orchestrator.request_chain(..., require_symbols=True)` without changing import or `trigger_recalc` behavior

## 2. Manual write routes

- [x] 2.1 Wire `POST / PUT / DELETE /api/portfolio/transactions` in `app/routers/portfolio.py` with earliest affected date, old+new symbols, and no-op detection (`name`-only / identical update)
- [x] 2.2 Wire `POST / PUT / DELETE /api/portfolio/dividends`, `POST /dividends/{id}/confirm-receipt`, and `PATCH /dividends/{id}/deductions` in `app/routers/portfolio.py` without touching `GET /dividends`
- [x] 2.3 Wire `POST /api/portfolio/broker-cash-flows` in `app/routers/cash_flows.py` (including duplicate-fingerprint skip and optional symbol)

## 3. Documentation and tests

- [x] 3.1 Document manual-write recalculation scheduling and `X-Recalc-Scheduled` / `X-Recalc-From` headers in `services/stock-portfolio-service/README.md`
- [x] 3.2 Add unit and router tests covering create, update (earlier/later date, symbol change, no-op), delete, dividend writes, broker cash flow writes, running-chain pending coalescing, and scheduling failure resilience
- [x] 3.3 Validate OpenSpec change with `openspec validate replay-after-manual-entry --strict`
