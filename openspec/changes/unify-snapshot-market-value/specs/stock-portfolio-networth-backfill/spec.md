## MODIFIED Requirements

### Requirement: Snapshot replay from historical prices
The system SHALL provide a snapshot-replay function for `[from, to]` recomputing `portfolio_snapshot` rows from `transactions`, `dividends`, and `price_history`. Realized PnL SHALL use `iter_realized_events` and long roll-ups SHALL honor `position_side`. Market value SHALL match the summary's net value (Taiwan after estimated sale costs, foreign gross), carrying missing closes from the latest earlier close.

#### Scenario: Holdings-as-of-date calculated from LONG transactions only
- **WHEN** replay processes date `D`
- **THEN** long-side holdings per symbol equal the signed sum of `transactions.quantity` for that symbol where `trade_date <= D` AND `position_side = 'LONG'`, plus the sum of `dividends.stock_dividend_shares` for that symbol where `ex_dividend_date <= D`
- **AND** transactions with `position_side = 'SHORT'` contribute zero to long-side qty and zero to long-side cost

#### Scenario: Market value from same-date price_history
- **WHEN** replay computes market value for symbol `S` on date `D` and a `price_history` row exists for `S` on `D`
- **THEN** the value is `holding_market_value(market, long_holdings[S], close, fx).net` (Taiwan holdings net of per-holding estimated selling costs; foreign holdings gross)

#### Scenario: Missing close valued at the last known close
- **WHEN** no `price_history` row exists for symbol `S` on date `D` and `S` has a close on an earlier date
- **THEN** the value is `holding_market_value(market, long_holdings[S], close, fx).net` using the close of the latest date on or before `D` that has a row for `S`, whether or not other symbols of the same market have a row on `D`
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

#### Scenario: Idempotent upsert on date PK
- **WHEN** replay is invoked twice over the same range
- **THEN** the second run overwrites the same `portfolio_snapshot.date` rows via `Session.merge`, with no duplicate or orphan rows and identical values including `portfolio_xirr`

#### Scenario: XIRR left null on backfilled rows
- **WHEN** replay writes a row whose market value is 0 (including stockless and cash-only rows), a carried gap row (written when no held symbol can be valued on a data-gap day or on a skip-day futures row without a held forward fill), a trading-day row where any held symbol has no close on or before `D` or no FX rate on or before `D`, a forward-fill row after an incomplete source day or with an intervening trade flow, or a single-date history
- **THEN** `portfolio_xirr` is `NULL`

## ADDED Requirements

### Requirement: Snapshot replay values holdings like the dashboard summary
The snapshot replay SHALL value each held symbol with the same summary-net definition as `get_portfolio_summary`: Taiwan holdings net of per-holding estimated selling costs (honoring `PORTFOLIO_SELL_*` overrides and minimum fee) and foreign holdings gross, closing `portfolio_xirr` with that `total_market_value`. Replay keeps its existing unrounded-cost `total_unrealized_pnl` calculation (`total_market_value - total_cost`).

#### Scenario: Taiwan holding deducts per-holding estimated selling costs
- **WHEN** replay values invented Taiwan holding `ZZA` of `1000` shares at close `100` TWD on date `D` (bought earlier at `90` TWD) with default selling-cost rates
- **THEN** `total_market_value` equals `99861` (`100000` gross minus `39` fee and `100` tax), `total_unrealized_pnl` equals `9861`, and `portfolio_xirr` closes with `(D, 99861)`

#### Scenario: Foreign holding stays gross with no selling-cost deduction
- **WHEN** replay values invented US holding `ZZB` of `10` shares at close `100` USD and FX rate `30` on date `D` (bought earlier at `90` USD, FX `30`)
- **THEN** `total_market_value` equals `30000` with zero selling-cost deduction, `total_unrealized_pnl` equals `3000`, and `portfolio_xirr` closes with `(D, 30000)`

#### Scenario: Carry rows copy stored values without re-deducting
- **WHEN** replay writes a weekend/holiday forward-fill row or a gap carry row from a prior trading-day or stored snapshot
- **THEN** the carried row copies the stored `total_market_value` verbatim rather than applying selling-cost deduction a second time
