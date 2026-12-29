## Why

The snapshot replay valued a held symbol at 0 whenever `price_history` had no close for it on the day while its market had a close for some other symbol (#604). One stray row on a market holiday, a partial fetch, or a symbol whose own row failed was enough: the day's row lost the whole holding while its cost stayed, and every later replay over that day wrote the low value again. The replay runs after every import and broker sync, so the low rows came back without anyone asking for them.

The daily snapshot has a sibling gap: a holding the live summary cannot value (a TW holding without a quote, a foreign holding with no stored close or no FX rate) is left out of the market value while its cost is counted, and nothing says so.

The owner's ruling (2026-12-29): the replay uses the last known close and says which symbols on which days; a close carried for more than 7 days is additionally marked stale; the daily snapshot lists what it could not value. Days on which a held symbol has never had a close stay as they are and are listed; filling them is separate work.

Until those days are filled, their stored rows stay too low, and two figures on the dashboard are built on single rows: a window XIRR opens on the snapshot row at the window start, and 區間損益 is the difference between the first and the last row of the selected range. A low opening row makes both come out too high. The owner's second ruling of the day: when a symbol held on that day has no price, the figure is not shown; 「—」 and a note that the data is incomplete take its place.

## What Changes

- **Replay**: a held symbol with no close on the day is valued at its latest close on or before the day, whether its market was closed that day or only its own row is missing. The close is looked up by date, so a close stored for a day before the purchase counts.
- **Replay result**: `carried_prices` lists, as runs of consecutive valued days, each symbol valued at an earlier close because its market had closes that day and it had none (`reason: "no_close"`), and every run of either reason whose close got more than 7 days old (`price_stale: true`). A foreign market's ordinary holiday (`market_closed`, at most 7 days) is only counted, in `market_closed_carries`. `unpriced` lists the holdings with no close on or before the day (they still count 0), `missing_fx` those whose currency has no rate on or before the day (they still count 0).
- **Data-gap day**: the rule that a trading day with market value 0 and cost above 0 writes no row now applies only when no held symbol can be valued at all. A day on which every held symbol merely lacks its own row gets a row at the last closes.
- **Where the lists go**: the answer of `POST /api/portfolio/history/backfill-networth`, the `networth_backfill` step detail of the post-import chain (`GET /api/portfolio/imports/recalc/status`), and the log: one line per carried run (a warning when stale), one warning per `unpriced` run and per `missing_fx` run. These lines, and the daily snapshot's, are structlog lines, because the service's log format renders a structlog line's fields and drops the `extra` of a stdlib one.
- **One notion of "unpriced"**: `unpriced_holdings.unpriced_on` answers, for any set of days, which held symbols had no close on or before the day or no FX rate on or before it: what the replay lists as `unpriced` and `missing_fx`. It needs two grouped queries and one walk over the transactions whatever the number of days. The replay and this lookup walk the transactions with the same rule of what is held.
- **Window XIRR withheld**: `GET /api/portfolio/summary` leaves `portfolio_xirr_<window>` null when the opening snapshot row it would use is of a day with an unpriced holding, and names the window in the new `portfolio_xirr_incomplete` with that day and the holdings. A window with no opening row stays null and unlisted, as before. The lifetime figure and the per-holding windows are unchanged.
- **History points flagged**: every point of `GET /api/portfolio/history` (all three intervals) and the answer of `POST /api/portfolio/history/snapshot` carry `valuation_incomplete` and `unpriced`, computed when read and never stored. The stored values are returned as they are.
- **Dashboard**: the XIRR card shows 「—」 and 資料不完整 for a listed window; 區間損益 shows 「—」 under the label 區間損益（資料不完整） when the first or the last raw point of the range is flagged, and also when the summary lists the window of the selected range, because the chart of 3M / YTD / 1Y holds one row a week and its first point can be days after the opening day. The end counts like the start: a low last row makes the difference wrong just as a low first row does. Each note is a button that opens its reason inside the card (no tooltip: nothing covers the card's title). An answer without the new fields (an API from before this change) is treated as complete.
- **Bounded lists**: each of the replay's three run lists holds at most 1000 runs, the earliest; `valuation_notes_total` and `valuation_notes_truncated` say how many there were and which lists are cut, and the log is bounded the same way.
- **Daily snapshot**: `write_today_snapshot_with_gaps` answers with the row and two lists read off the summary: `not_valued` (`no_quote`, `no_stored_close`, `no_fx_rate`) and `stale_prices` (a foreign holding counted at a stored close more than 7 days old). Both are logged as warnings, returned by `POST /api/portfolio/history/snapshot` and carried by the scheduler job's result and log line. The row's numbers stay the summary's.
- **Daily snapshot, follow-up**: a TW holding without a live quote is no longer left out when `price_history` holds a close of it on or before the day: the snapshot asks the summary to count it at the latest such close (the dashboard's summary does not), and a third list, `carried_prices`, says so in the shape of the replay's list, `reason: "no_quote"`; a close older than 7 days is in `stale_prices` too. A row whose `not_valued` is not empty stores no `portfolio_xirr`: the rate would be worked out from a value that leaves a holding out. A carried or an old close does not withhold it.

## Non-goals

- Valuing a symbol that has never had a close (expired warrants, holdings older than the stored price history): unchanged, listed, separate work.
- Changing the live summary's totals or the chart: the flagged points are drawn as stored.
- Flagging a row that is low for another reason (written before this change while a close was merely missing that day): a replay over those days sets them right.
- Repairing stored rows: a replay over the affected days does that; when it runs is the owner's decision.
- Storing the lists: no migration, no new column.

## Impact

- **API**: `app/services/networth_backfill_service.py`, `app/services/unpriced_holdings.py` (new), `app/services/portfolio_service.py`, `app/services/portfolio_snapshot_service.py`, `app/services/post_import_orchestrator.py`, `app/services/scheduler.py`, `app/routers/history.py`, `app/schemas/portfolio.py`, tests. Four answers gain fields; none loses one.
- **Frontend**: `frontend/src/app/models/portfolio.model.ts`, `frontend/src/app/components/portfolio/dashboard/` (`dashboard-math.ts`, `dashboard.ts`, `dashboard.html`, `dashboard.scss`, specs).
- **Deploy order**: API before SPA. The new SPA on the old API shows what it showed before (no field means complete).
- **Data / Migration**: none.
