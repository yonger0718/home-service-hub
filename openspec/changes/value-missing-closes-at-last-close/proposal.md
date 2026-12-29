## Why

The snapshot replay valued a held symbol at 0 whenever `price_history` had no close for it on the day while its market had a close for some other symbol (#604). One stray row on a market holiday, a partial fetch, or a symbol whose own row failed was enough: the day's row lost the whole holding while its cost stayed, and every later replay over that day wrote the low value again. The replay runs after every import and broker sync, so the low rows came back without anyone asking for them.

The daily snapshot has a sibling gap: a holding the live summary cannot value (a TW holding without a quote, a foreign holding with no stored close or no FX rate) is left out of the market value while its cost is counted, and nothing says so.

The owner's ruling (2026-12-29): the replay uses the last known close and says which symbols on which days; a close carried for more than 7 days is additionally marked stale; the daily snapshot lists what it could not value. Days on which a held symbol has never had a close stay as they are and are listed; filling them is separate work.

## What Changes

- **Replay**: a held symbol with no close on the day is valued at its latest close on or before the day, whether its market was closed that day or only its own row is missing. The close is looked up by date, so a close stored for a day before the purchase counts.
- **Replay result**: `carried_prices` lists, as runs of consecutive valued days, each symbol valued at an earlier close because its market had closes that day and it had none (`reason: "no_close"`), and every run of either reason whose close got more than 7 days old (`price_stale: true`). A foreign market's ordinary holiday (`market_closed`, at most 7 days) is only counted, in `market_closed_carries`. `unpriced` lists the holdings with no close on or before the day (they still count 0), `missing_fx` those whose currency has no rate on or before the day (they still count 0).
- **Data-gap day**: the rule that a trading day with market value 0 and cost above 0 writes no row now applies only when no held symbol can be valued at all. A day on which every held symbol merely lacks its own row gets a row at the last closes.
- **Where the lists go**: the answer of `POST /api/portfolio/history/backfill-networth`, the `networth_backfill` step detail of the post-import chain (`GET /api/portfolio/imports/recalc/status`), and one log line per carried run (a warning when stale).
- **Daily snapshot**: `write_today_snapshot_with_gaps` answers with the row and two lists read off the summary: `not_valued` (`no_quote`, `no_stored_close`, `no_fx_rate`) and `stale_prices` (a foreign holding counted at a stored close more than 7 days old). Both are logged as warnings, returned by `POST /api/portfolio/history/snapshot` and carried by the scheduler job's result and log line. The row's numbers are unchanged: they stay the summary's.

## Non-goals

- Valuing a symbol that has never had a close (expired warrants, holdings older than the stored price history): unchanged, listed, separate work.
- Changing the live summary or the dashboard's totals.
- Repairing stored rows: a replay over the affected days does that; when it runs is the owner's decision.
- Storing the lists: no migration, no new column.

## Impact

- **API**: `app/services/networth_backfill_service.py`, `app/services/portfolio_snapshot_service.py`, `app/services/post_import_orchestrator.py`, `app/services/scheduler.py`, `app/routers/history.py`, tests. Two answers gain fields; none loses one.
- **Data / Migration**: none.
