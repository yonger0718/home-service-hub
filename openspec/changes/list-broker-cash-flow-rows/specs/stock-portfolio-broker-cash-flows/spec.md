## ADDED Requirements

### Requirement: Read API lists the stored cash rows

The service SHALL expose `GET /api/portfolio/broker-cash-flows/rows`, answering `{items, total, offset, limit}` from `broker_cash_flows`, ordered by date then id, both descending. It SHALL accept `broker`, `type`, inclusive `date_from` and `date_to`, `offset` (default 0) and `limit` (default 50, at most 200). An item SHALL carry `id`, `broker`, `date`, `type`, `amount` as a signed string of four decimals, `currency`, `note`, `created_at`, and no fingerprint or rate. The route SHALL only read.

#### Scenario: Rows of one broker in a date range
- **GIVEN** FIRSTRADE rows dated 2031-03-03, 2031-03-10 (a dividend and, with a higher id, its withheld tax) and 2031-03-17, and an IB row dated 2031-03-10
- **WHEN** a client calls `GET /api/portfolio/broker-cash-flows/rows?broker=FIRSTRADE&date_from=2031-03-03&date_to=2031-03-10`
- **THEN** `total` SHALL be 3 and `items` SHALL be the tax row, the dividend, then the 2031-03-03 row

#### Scenario: An item's fields
- **GIVEN** a stored fee row of −3.7 USD with a fingerprint and a rate
- **WHEN** the row is listed
- **THEN** its `amount` SHALL be the string `-3.7000` and the item SHALL have neither the fingerprint nor the rate

#### Scenario: An item's symbol
- **GIVEN** one stored row with the symbol `ZZZT` and one without a symbol
- **WHEN** the rows are listed
- **THEN** the first item's `symbol` SHALL be `ZZZT` and the second's SHALL be null

#### Scenario: Total counts the filter, not the page
- **GIVEN** seven stored rows
- **WHEN** a client calls the route with `limit=3&offset=6`
- **THEN** `items` SHALL hold the one oldest row and `total` SHALL be 7

#### Scenario: Values out of range
- **WHEN** a client sends `limit=0`, `limit=201`, `offset=-1`, an unknown `broker` or `type`, a value that is not a date, or `date_from` after `date_to`
- **THEN** the response SHALL be HTTP 422

#### Scenario: Cathay has no rows here
- **WHEN** a client calls the route with `broker=TW_CATHAY`
- **THEN** the response SHALL be HTTP 200 with an empty `items` and `total` 0, because that cash is in the legacy ledger

#### Scenario: A read-only token
- **GIVEN** token auth is on and a label has the `read` scope only
- **WHEN** that label calls the route
- **THEN** the response SHALL be HTTP 200, and a label with the `write` scope only SHALL get HTTP 403

#### Scenario: Nothing is written
- **WHEN** the route is called
- **THEN** the service SHALL run one count query and one page query and `broker_cash_flows` SHALL be unchanged
