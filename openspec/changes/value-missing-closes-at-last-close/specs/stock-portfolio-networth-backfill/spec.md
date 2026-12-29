## MODIFIED Requirements

### Requirement: Snapshot replay from historical prices
The system SHALL provide a snapshot-replay function that, given an inclusive date range `[from, to]`, recomputes `portfolio_snapshot` rows from `transactions`, `dividends`, and `price_history` already present in the database. The replay SHALL delegate realized-PnL computation to `realized_pnl_service.iter_realized_events` (the canonical engine) and SHALL honor `Transaction.position_side` in the long-side qty/cost roll-up. A held symbol with no `price_history` close on the date SHALL be valued at its latest close on or before the date, and the replay's result SHALL say which symbols on which dates were valued that way.

#### Scenario: Holdings-as-of-date calculated from LONG transactions only
- **WHEN** replay processes date `D`
- **THEN** long-side holdings per symbol equal the signed sum of `transactions.quantity` for that symbol where `trade_date <= D` AND `position_side = 'LONG'`, plus the sum of `dividends.stock_dividend_shares` for that symbol where `ex_dividend_date <= D`
- **AND** transactions with `position_side = 'SHORT'` contribute zero to long-side qty and zero to long-side cost

#### Scenario: Market value from same-date price_history
- **WHEN** replay computes market value for symbol `S` on date `D` and a `price_history` row exists for `S` on `D`
- **THEN** the value is `long_holdings[S] * price_history.close where symbol=S and date=D`

#### Scenario: Missing close valued at the last known close
- **WHEN** no `price_history` row exists for symbol `S` on date `D` and `S` has a close on an earlier date
- **THEN** the value is `long_holdings[S]` times the close of the latest date on or before `D` that has a row for `S`, whether or not other symbols of the same market have a row on `D`
- **AND** the close is found by date: a row stored for a date on which `S` was not held yet counts

#### Scenario: Carried closes are listed in the result
- **WHEN** replay values `S` at an earlier close on dates on which another symbol of the same market has a row
- **THEN** the result's `carried_prices` holds one entry per run of consecutive valued dates with the same close: `symbol`, `market`, `close_date`, first and last date of the run, `days`, `reason = "no_close"`, `max_age_days` and `price_stale`
- **AND** one log line `networth_backfill.replay.carried_price` is emitted per entry, and the line as the service renders it holds the entry's fields

#### Scenario: A close carried for more than 7 days is marked stale
- **WHEN** the close a symbol is valued at is more than 7 calendar days older than a date of the run
- **THEN** the entry has `price_stale = true`, the holding is still valued at that close, and the entry's log line is a warning
- **AND** a close exactly 7 days old is not stale

#### Scenario: An ordinary foreign holiday is counted, not listed
- **WHEN** a symbol's market has no row at all on `D` (reason `market_closed`) and the carried close never gets more than 7 days old during the run
- **THEN** the run is not in `carried_prices` and its dates are added to `market_closed_carries`
- **AND** a `market_closed` run whose close gets more than 7 days old is listed with `price_stale = true`

#### Scenario: Missing price treated as zero contribution
- **WHEN** no `price_history` row exists for symbol `S` on date `D` or on any earlier date
- **THEN** symbol `S` contributes zero to that date's market value, a WARN is logged once per symbol-date pair, the result's `unpriced` lists `S` with the first and last date of the run and its number of days, and one warning `networth_backfill.replay.unpriced` per run renders the same fields

#### Scenario: A holding without an FX rate contributes zero and is listed
- **WHEN** a held symbol's price is in a foreign currency that has no rate on or before `D`
- **THEN** the symbol contributes zero to that date's market value and the result's `missing_fx` lists it with its currency and the dates

#### Scenario: Each list is capped and says how many runs there were
- **WHEN** a replay finds more than 1000 runs for `carried_prices`, `unpriced` or `missing_fx`
- **THEN** that list of the result holds the 1000 earliest runs (by first date, then symbol and market), and the result keeps the number of runs it left out
- **AND** one log line is written per kept run only, plus one warning `networth_backfill.replay.notes_truncated` with `limit`, `totals` per list and `truncated`, the names of the lists that are cut
- **AND** `market_closed_carries` is a count and is never cut

#### Scenario: A dry run fills the lists
- **WHEN** replay runs with `dry_run`
- **THEN** `carried_prices`, `market_closed_carries`, `unpriced` and `missing_fx` are filled as in a real run and no row is written

#### Scenario: Cumulative dividends summed
- **WHEN** replay computes `total_dividends` for date `D`
- **THEN** the value equals the sum of `dividends.amount` where `ex_dividend_date <= D`

#### Scenario: Realized PnL sourced from realized_pnl_service
- **WHEN** replay computes `total_realized_pnl` for date `D`
- **THEN** the value equals `sum(event.net_pnl for event in realized_pnl_service.iter_realized_events(all_transactions) if event.trade_date.date() <= D)`
- **AND** the value MUST equal the same-range aggregate returned by `GET /api/portfolio/realized-pnl?to=D` for any `D` in `[from, to]`

#### Scenario: SHORT open does not inflate long cost
- **WHEN** a transaction with `position_side='SHORT'` and `type='SELL'` (券賣 / 沖賣 open) is processed
- **THEN** long-side `qty[symbol]` and `cost[symbol]` are unchanged
- **AND** realized-PnL impact is captured via the `iter_realized_events` SHORT pool

#### Scenario: SHORT close does not add long qty
- **WHEN** a transaction with `position_side='SHORT'` and `type='BUY'` (券買 / 沖買 close) is processed
- **THEN** long-side `qty[symbol]` and `cost[symbol]` are unchanged
- **AND** realized-PnL impact is captured via the `iter_realized_events` SHORT pool

#### Scenario: Day-trade pair realized matches Taiwan tax rule
- **WHEN** a same-day BUY+SELL or short open+close pair is processed and both legs carry `is_day_trade=true`
- **THEN** `cumulative_realized` advances by `iter_realized_events` events which apply the 0.15% day-trade tax rule
- **AND** the inline replay loop SHALL NOT compute realized PnL itself

#### Scenario: Oversell handled via iter_realized_events
- **WHEN** a SELL transaction with `quantity > current long holdings` is processed
- **THEN** realized PnL for the closed portion comes from `iter_realized_events` (which flags the no-inventory excess per `stock-portfolio-realized-pnl` rules)
- **AND** the replay loop does NOT silently drop the excess fee/tax

#### Scenario: XIRR left null on backfilled rows
- **WHEN** replay writes a snapshot row
- **THEN** `portfolio_xirr` is `NULL`

#### Scenario: Idempotent upsert on date PK
- **WHEN** replay is invoked twice over the same range
- **THEN** the second run overwrites the same `portfolio_snapshot.date` rows via `Session.merge`, with no duplicate or orphan rows

### Requirement: Phase 2 treats `mv=0 cost>0` trading-day computations as a data gap

When the per-date market-value computation on a real trading day produces `mv = 0` while `total_cost > 0` — meaning no held symbol could be valued despite the date being in `trading_dates`: each one has no close on or before the date, or no FX rate — the function SHALL NOT write a computed snapshot row for that date and SHALL NOT update `last_trading_mv` / `last_trading_cost`. The date SHALL be added to `stale_candidates` so the end-of-replay bulk DELETE removes any pre-existing bad row, and subsequent forward-fills SHALL continue to use the prior good snapshot value. A date on which the held symbols only lack their own row of the day is not a data gap: they are valued at their last known closes and the row is written.

Two exceptions, kept as they were, keep the futures history across a data gap. On a futures source date (a date with a futures statement), and on a date whose futures series value is not zero and that already has a row, the date is not a stale candidate: a carried row is written instead, holding the market value and cost of the last trading day (else of the latest surviving row before the date, else 0), the running dividends and realised P&L, the date's cash and its futures value, with XIRR null. A carried row is never `mv = 0` with `cost > 0` computed from prices, and it does not update `last_trading_mv` / `last_trading_cost` either.

#### Scenario: Trading day with all held-symbol prices missing produces no row
- **WHEN** the user holds 5 symbols on a date that `price_history` contains rows for (so the date passes the `trading_dates` membership check) and none of the 5 has a close on or before that date
- **THEN** no `portfolio_snapshot` row is written for that date, `last_trading_mv` retains its previous value, and the date is included in the stale-candidate DELETE batch

#### Scenario: Trading day on which the held symbols only lack their own row gets a row
- **WHEN** the user holds a symbol on a date that `price_history` contains rows for, none of them for that symbol, and the symbol has a close on an earlier date
- **THEN** a `portfolio_snapshot` row is written for that date with the holding valued at that earlier close, and a pre-existing `mv = 0, cost > 0` row on the date is overwritten, not deleted

#### Scenario: A futures source date on a data-gap day keeps a carried row
- **WHEN** a data-gap date is a futures source date, or its futures series value is not zero and a row for it already exists
- **THEN** a carried row is written for that date with the last trading day's market value and cost and the date's futures value, and the date is not in the stale-candidate DELETE batch

#### Scenario: Subsequent forward-fill carries the prior good value, not zero
- **WHEN** a data-gap day is immediately followed by a held-through weekend
- **THEN** the Saturday / Sunday forward-fill rows carry the MV+cost from the last GOOD trading-day snapshot, not from the gap day

### Requirement: Backfill HTTP endpoint
The system SHALL expose `POST /api/portfolio/history/backfill-networth` accepting a JSON body and returning aggregated counts and the replay's valuation notes.

#### Scenario: Phase=prices triggers only price backfill
- **WHEN** the endpoint receives `{from, to, phase: "prices"}`
- **THEN** only the price-range driver runs; `portfolio_snapshot` rows are not modified

#### Scenario: Phase=snapshots triggers only replay
- **WHEN** the endpoint receives `{from, to, phase: "snapshots"}`
- **THEN** only the replay function runs; no external HTTP requests are issued

#### Scenario: Phase=both runs prices then snapshots
- **WHEN** the endpoint receives `{from, to, phase: "both"}`
- **THEN** the driver runs to completion first, then the replay runs over the same range

#### Scenario: Response includes aggregated counts
- **WHEN** the endpoint returns
- **THEN** the body contains `dates_processed`, `dates_skipped`, `snapshots_written`, and a `errors` list with `{date, reason}` per failed date

#### Scenario: Response includes the valuation notes
- **WHEN** the endpoint returns
- **THEN** the body contains `carried_prices`, `market_closed_carries`, `unpriced` and `missing_fx` as the replay reported them, dates as ISO strings, and empty lists and 0 when only the prices phase ran

#### Scenario: Response size is bounded
- **WHEN** the endpoint returns
- **THEN** each of `carried_prices`, `unpriced` and `missing_fx` holds at most 1000 runs, the earliest
- **AND** the body contains `valuation_notes_total`, an object with the number of runs the replay found under the keys `carried_prices`, `unpriced` and `missing_fx`, and `valuation_notes_truncated`, the list of those keys whose list is shorter than its total (empty when nothing is cut)
