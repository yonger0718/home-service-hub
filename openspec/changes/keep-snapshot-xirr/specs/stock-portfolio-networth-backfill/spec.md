## MODIFIED Requirements

### Requirement: Snapshot replay from historical prices
The system SHALL provide a snapshot-replay function for inclusive `[from, to]` that recomputes `portfolio_snapshot` rows from stored `transactions`, `dividends`, and `price_history`. It SHALL delegate realized PnL to `realized_pnl_service.iter_realized_events` and honor `Transaction.position_side` in long-side qty/cost roll-up. A held symbol without a same-date close SHALL use its latest earlier close, and the result SHALL report those symbols and dates.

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

#### Scenario: Idempotent upsert on date PK
- **WHEN** replay is invoked twice over the same range
- **THEN** the second run overwrites the same `portfolio_snapshot.date` rows via `Session.merge`, with no duplicate or orphan rows and identical values including `portfolio_xirr`

#### Scenario: XIRR left null on backfilled rows
- **WHEN** replay writes a row whose market value is 0 (including stockless and cash-only rows), a carried gap row (written when no held symbol can be valued on a data-gap day or on a skip-day futures row without a held forward fill), a trading-day row where any held symbol has no close on or before `D` or no FX rate on or before `D`, a forward-fill row after an incomplete source day or with an intervening trade flow, or a single-date history
- **THEN** `portfolio_xirr` is `NULL`

## ADDED Requirements

### Requirement: Replayed rows store portfolio_xirr
Each trading-day or forward-filled row SHALL store `portfolio_xirr` computed over the counted trade and dividend flows dated on or before the row's day, closed with the row's own market value at the stored precision of `PortfolioSnapshot.total_market_value` (`Numeric(20, 4)`, `ROUND_HALF_UP`) on that day.

#### Scenario: Fully valued trading-day row stores portfolio_xirr
- **WHEN** replay writes a trading-day snapshot row for date `D` whose market value is positive and where every held symbol on `D` has a close on or before `D` (including a carried last-known close) and an FX rate on or before `D`
- **THEN** `portfolio_xirr` equals `_calculate_xirr` over all counted long trade flows and dividend flows dated on or before `D`, closed with `(D, total_market_value)` at the stored precision (`Numeric(20, 4)`, `ROUND_HALF_UP`)

#### Scenario: Forward-filled row stores portfolio_xirr when complete and no trade intervened
- **WHEN** replay writes a forward-filled weekend or holiday row for date `D` from a complete trading day (or a prior positive snapshot before the range whose source day — the latest day on or before it that the replay would value — is complete) with positive market value and no long trade flow dated after that source day and on or before `D`
- **THEN** `portfolio_xirr` equals `_calculate_xirr` over all counted long trade flows and dividend flows dated on or before `D` (including any dividend dated on `D`), closed with `(D, total_market_value)` at the stored precision (`Numeric(20, 4)`, `ROUND_HALF_UP`)
- **AND** if the source day does not exist or had an unpriced holding, or a long trade flow occurred after the source day and on or before `D`, `portfolio_xirr` is `NULL`

#### Scenario: Replaying a day that already had an XIRR keeps a computed XIRR
- **WHEN** a `portfolio_snapshot` row for date `D` already stores a non-null `portfolio_xirr` and replay runs over a range including `D` with every held symbol valued and positive market value
- **THEN** the rewritten row for `D` stores the computed `portfolio_xirr` rather than clearing it to `NULL`

### Requirement: Replayed rows leave portfolio_xirr NULL when the value is not complete
A replayed row SHALL store `NULL` for `portfolio_xirr` when its market value is 0, when a held symbol is left out of the valuation, or on a forward-fill day after an incomplete day or with a trade flow between the source day and the row's day. Stockless and carried gap rows SHALL also store `NULL`.

#### Scenario: A forward-fill after a trade flow leaves portfolio_xirr NULL
- **WHEN** replay writes a forward-filled row for date `D` whose source day is complete but a long trade flow is dated after the source day and on or before `D`
- **THEN** `portfolio_xirr` is `NULL`

#### Scenario: Stockless and carried gap rows leave portfolio_xirr NULL
- **WHEN** replay writes a stockless row or a carried gap row
- **THEN** `portfolio_xirr` is `NULL`

### Requirement: Split replay seeds from the prior row's source day
When a forward-fill is seeded from a prior positive snapshot before the range, the source day SHALL be the latest day on or before that prior row that the replay would value (a weekday, not inactive, with `price_history` and a stored positive snapshot). The seed looks back at most 60 distinct `price_history` dates and treats the source as incomplete when none of them qualifies.

#### Scenario: Split replay starting after a forward-filled row uses the prior row's valuation day
- **WHEN** a prior positive snapshot before `[from, to]` is itself a forward-filled row (for example Saturday after a Friday close, even if a stray weekend `price_history` row exists on Saturday), a long trade flow is dated after the Friday valuation day and on or before Saturday, and a separate replay starts on a later forward-fill day `D` (for example Sunday)
- **THEN** the source day is the Friday valuation day rather than Saturday, so the intervening trade flow leaves `D`'s `portfolio_xirr` as `NULL`, matching a continuous replay across the weekend
- **AND** when no trade occurred after the Friday valuation day and Friday was complete, the split replay computes the same `portfolio_xirr` for `D` as a continuous replay (including when the Friday valuation had fractional precision beyond `Numeric(20, 4)`)
