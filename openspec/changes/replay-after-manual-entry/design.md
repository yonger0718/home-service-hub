## Context

Before this change, `app/routers/imports.py` calls `_maybe_schedule_chain` after CSV/statement imports to enqueue `post_import_orchestrator.schedule_chain_sync` in FastAPI `BackgroundTasks`. Inside `post_import_orchestrator.py`, `schedule_chain_sync` acquires `_RECALC_LOCK` (`threading.Lock`) and runs `asyncio.run(run_chain(...))`.

When a chain is already running, every additional `schedule_chain_sync` call blocks a worker thread on `_RECALC_LOCK` and then executes a separate full chain once the lock is released. For infrequent bulk CSV imports that was acceptable; for a user entering or editing several manual rows in succession it queues N full sequential replays instead of one coalesced replay covering the earliest affected day.

## Decisions

1. **Single pending slot in `post_import_orchestrator` (running-chain case).**
   - Add a lightweight `_PENDING_LOCK` (`threading.Lock`) guarding two module-level fields: `_CHAIN_RUNNING: bool` and `_PENDING_CHAIN: Optional[_PendingChain]` (holding `session_factory`, `recalc_from`, `recalc_to`, and `touched_symbols: set[str]`).
   - Lock ordering: `_PENDING_LOCK` is never held while acquiring `_RECALC_LOCK`. Deadlock is therefore impossible.
   - When `request_chain` is called from an HTTP write handler and `_CHAIN_RUNNING` is `True`, it merges `(recalc_from, recalc_to, touched_symbols)` into `_PENDING_CHAIN` under `_PENDING_LOCK` (`min(recalc_from)`, `max(recalc_to)`, union of `touched_symbols`), adds no duplicate background task, and returns `ScheduleOutcome(status="pending", recalc_from=pending.recalc_from)`.
   - When `schedule_chain_sync` itself is entered while `_CHAIN_RUNNING` is already `True` (for example, two tasks enqueued milliseconds apart before the first began, or concurrent direct calls), it merges into `_PENDING_CHAIN` and returns immediately without starting a second chain or blocking a thread on `_RECALC_LOCK`.
   - Inside `schedule_chain_sync`, after `run_chain` finishes, it checks `_PENDING_CHAIN` under `_PENDING_LOCK` while still holding `_RECALC_LOCK`. If pending work exists, it pops `_PENDING_CHAIN` and loops to run `run_chain` once more with the merged range and symbols. When `_PENDING_CHAIN` is empty, it clears `_CHAIN_RUNNING = False` atomically under `_PENDING_LOCK` and releases `_RECALC_LOCK`.
   - If an unexpected exception escapes `run_chain`, `_CHAIN_RUNNING` is reset to `False` so the orchestrator never wedges. `reset_state_for_tests()` clears `_CHAIN_RUNNING` and `_PENDING_CHAIN` alongside `_LATEST_RESULTS`.
   - `run_chain_quotes_only` and `schedule_quotes_refresh_sync` are left untouched (out of scope, issue #615). Because `_CHAIN_RUNNING` tracks full chains only, a manual write arriving while a quotes-only refresh holds `_RECALC_LOCK` still enqueues `schedule_chain_sync`, which waits for `_RECALC_LOCK` and runs normally.

2. **Shared scheduling entrypoint reused by imports and manual writes.**
   - Move the scheduling logic into `post_import_orchestrator.request_chain` (accepting `require_symbols: bool = False`).
   - `imports._maybe_schedule_chain` delegates to `request_chain(..., require_symbols=True)` and returns `outcome.status in ("true", "pending")`, keeping existing import response bodies and test monkeypatches (`schedule_chain_sync`) intact.
   - Manual write routes call `post_import_orchestrator.schedule_write_recalc` (`require_symbols=False`, because hand-entered broker cash rows may have no symbol; `_step_dividends` already skips cleanly when `touched_symbols` is empty).

3. **Response headers without schema changes.**
   - `schedule_write_recalc` sets `X-Recalc-Scheduled` to `"true"`, `"pending"`, or `"false"`, and sets `X-Recalc-From` to `YYYY-MM-DD` (clamped to `today_tw()`, matching imports) only when `status` is `"true"` or `"pending"`.
   - Every write route commits its DB change first; any exception raised during scheduling is caught, logged, and answered with `X-Recalc-Scheduled: false` (and no `X-Recalc-From`) while the route still returns its normal success response.

4. **Affected date range, touched symbols, and no-op detection.**
   - **Transaction create**: `recalc_from = trade_date`, `touched_symbols = {symbol}`.
   - **Transaction update**: compare the 13 snapshot-relevant fields before and after (`symbol`, `market`, `type`, `position_side`, `quantity`, `price`, `currency`, `fx_rate_to_twd`, `trade_date`, `fee`, `tax`, `broker`, `paid_with_points`). The only excluded `TransactionCreate` field is `name`, which snapshots never read. If unchanged, schedule nothing; otherwise `recalc_from = min(old_date, new_date)` and `touched_symbols = {old_symbol, new_symbol}`.
   - **Transaction delete**: `recalc_from = old_date`, `touched_symbols = {old_symbol}`.
   - **Dividend create / delete**: conservatively schedule with `recalc_from = receipt_date` (when confirmed) else `ex_dividend_date`, and `touched_symbols = set()`.
   - **Dividend update**: compare the 9 snapshot-relevant fields (`symbol`, `market`, `amount`, `currency`, `fx_rate_to_twd`, `ex_dividend_date`, `fee`, `tax`, `stock_dividend_shares`). Edits changing only `source`, `received_date`, `cash_dividend_per_share`, or `quantity_at_record_date` (or identical payloads) schedule nothing; otherwise `recalc_from = min(old_date, new_date)` and `touched_symbols = set()`.
   - **Dividend confirm-receipt**: if already confirmed (idempotent replay), schedule nothing; otherwise `recalc_from = receipt_date`, `touched_symbols = set()`.
   - **Dividend deductions patch**: skip if `receipt_status != "confirmed"` (pending TW dividends are excluded from snapshots and have no cash leg) or if `(amount, fee, tax)` did not change; otherwise `recalc_from = receipt_date`, `touched_symbols = set()`.
   - **Broker cash flow create (`POST /api/portfolio/broker-cash-flows`)**: skip if `write_cash_flows` skipped a duplicate `import_fingerprint` (`created == 0`); otherwise `recalc_from = payload.date` and `touched_symbols = set()`.
   - **Why dividend and cash-row writes pass `touched_symbols = set()`**: `_step_dividends` runs `dividend_reconciliation_service.reconcile` against exchange data for every touched Taiwan symbol from `recalc_from` to today. Running it after a dividend write works against the write itself—a deleted pending Taiwan dividend is immediately re-inserted (`persist_entitlement`), and a hand-entered Taiwan dividend (which lacks `cash_dividend_per_share` / `quantity_at_record_date`) is marked `receipt_status = "unresolved"`, causing `confirm-receipt` to return 409. Only trade writes change a position's dividend entitlement, so only the three transaction routes pass `touched_symbols`; dividend and broker cash-row writes pass `touched_symbols = set()` so `_step_dividends` is skipped and the chain only replays snapshots.
   - Legacy account cash-transaction routes (`app/routers/accounts.py`) write `cash_transaction` (not `broker_cash_flows`) and already refresh `total_cash_twd` synchronously via `refresh_snapshot_cash_range`, so they are not modified.

## Risks / Trade-offs

- **Empty `active_dates` short-circuit**: `_step_networth_backfill` intentionally short-circuits when `compute_active_dates` returns an empty set (existing spec requirement). Deleting the portfolio's only transaction or entering a cash row with zero stock holdings still schedules the chain, but `_step_networth_backfill` will treat the range as inactive unless the active-date rule itself is changed in a separate task.
- **Foreign broker cash dividend matching an earlier estimate**: entering a manual `dividend_cash` row for a foreign broker schedules from `payload.date` rather than scanning 60 days back for an earlier ex-date estimate; that keeps scheduling cheap and predictable while matching the entry's date.
