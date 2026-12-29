## ADDED Requirements

### Requirement: Daily snapshot lists the holdings it could not value

When a daily snapshot is written from the live summary, the service SHALL report every holding the summary left out of the market value, with the reason, and every foreign holding it valued at a stored close more than 7 days older than the snapshot date. The row's totals SHALL stay the summary's.

#### Scenario: A TW holding without a quote is listed
- **WHEN** the summary has a TW holding with no live quote
- **THEN** `not_valued` holds `{symbol, market, reason: "no_quote"}` for it

#### Scenario: A foreign holding with no stored close is listed
- **WHEN** the summary has a foreign holding with no close in `price_history`
- **THEN** `not_valued` holds `{symbol, market, reason: "no_stored_close"}` for it

#### Scenario: A foreign holding without an FX rate is listed
- **WHEN** the summary has a foreign holding with a stored close and no rate for its currency
- **THEN** `not_valued` holds `{symbol, market, reason: "no_fx_rate"}` for it

#### Scenario: An old foreign close is listed as a stale price
- **WHEN** the summary values a foreign holding at a stored close dated more than 7 days before the snapshot date
- **THEN** `stale_prices` holds `{symbol, market, price_date, age_days}` for it and the holding stays in the market value

#### Scenario: The lists are logged
- **WHEN** `not_valued` or `stale_prices` is not empty
- **THEN** a warning `portfolio_snapshot.holdings_not_valued` or `portfolio_snapshot.stale_prices` is logged, and the line as the service renders it holds the snapshot date and the list
- **AND** nothing is logged when both are empty

#### Scenario: The row is unchanged
- **WHEN** a holding is listed in `not_valued`
- **THEN** the written row's `total_market_value`, `total_cost` and the other totals equal the summary's, as without the list

### Requirement: History points say when their day had an unpriced holding

Every point returned by `GET /api/portfolio/history`, at each interval, and the answer of `POST /api/portfolio/history/snapshot` SHALL carry `valuation_incomplete` and `unpriced`: whether a symbol held on the point's day had no close on or before that day or no FX rate on or before it, and which symbols. The two fields SHALL be computed when the history is read and SHALL NOT be stored; the stored totals SHALL be returned unchanged.

#### Scenario: A day with an unpriced holding
- **WHEN** a point's day has a held symbol with no `price_history` close on or before that day
- **THEN** the point has `valuation_incomplete: true` and `unpriced` lists `{symbol, market, reason: "no_close_yet"}`

#### Scenario: A foreign holding without an FX rate
- **WHEN** a point's day has a held foreign symbol with a close and no rate for its currency on or before that day
- **THEN** the point has `valuation_incomplete: true` and `unpriced` lists it with `reason: "no_fx_rate"`

#### Scenario: A complete day
- **WHEN** every symbol held on the point's day has a price
- **THEN** the point has `valuation_incomplete: false` and `unpriced: []`

#### Scenario: Downsampled points
- **WHEN** the history is read with `interval=week` or `interval=month`
- **THEN** each returned point carries the two fields of the row it keeps

#### Scenario: The lookup never breaks the history answer
- **WHEN** the lookup of unpriced holdings fails
- **THEN** the points are returned without the two fields and the failure is logged
- **AND** the transaction of the request is not rolled back: the shared futures lock taken at its start is still held when the net flows are read

#### Scenario: The currency of a day is that of the latest close
- **WHEN** a held symbol's closes changed currency and changed back, and only the currency in between has an FX rate
- **THEN** on a day whose latest close is in the first currency again the point lists the symbol with `reason: "no_fx_rate"`, as a replay of that day lists it under `missing_fx`

## MODIFIED Requirements

### Requirement: Manual snapshot trigger

The service SHALL expose `POST /api/portfolio/history/snapshot` to force a snapshot outside the cron schedule.

#### Scenario: Manual trigger writes today's row
- **WHEN** the endpoint is called
- **THEN** the service SHALL invoke `write_today_snapshot_with_gaps` and SHALL return the persisted row as JSON

#### Scenario: Manual trigger answers with what the row could not value
- **WHEN** the endpoint returns
- **THEN** the body also contains `not_valued` and `stale_prices`, empty lists when every holding was valued at a recent price
