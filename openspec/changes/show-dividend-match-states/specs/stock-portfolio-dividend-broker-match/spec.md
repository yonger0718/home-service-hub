## ADDED Requirements

### Requirement: Match lines in the dividends list carry TWD valuation, FX rate and broker currency

Each `DividendMatchLine` in `GET /api/portfolio/dividends` (`match_lines` and `broker_only_lines`) SHALL include `fx_rate_to_twd`, `amount_twd`, and `broker_currency`. `amount_twd` SHALL reuse `dividend_match_service.twd(line)`, quantised to cents (`0.01`, `ROUND_HALF_UP`), or `null` when `rate_source` is `none`. `broker_currency` SHALL hold the broker row's currency token (`null` on share-only lines). Line membership, order, `amount`, `counted`, `rate_source`, and totals SHALL stay unchanged.

#### Scenario: Matched USD pair with broker rate
- **GIVEN** a `ZZA` USD estimate of 100.00 at rate 30 matched by a Firstrade USD row of 100.00 gross less 30.00 tax at rate 32
- **WHEN** `GET /api/portfolio/dividends` is called
- **THEN** the `matched` line SHALL have `currency` `"USD"`, `broker_currency` `"USD"`, `rate_source` `"broker"`, `fx_rate_to_twd` `"32"`, and `amount_twd` `"2240.00"`

#### Scenario: Matched pair counting at estimate rate
- **GIVEN** a `ZZB` USD estimate of 10.00 at rate 30.50 matched by a broker row of 10.00 gross less 3.00 tax with no stored rate
- **WHEN** `GET /api/portfolio/dividends` is called
- **THEN** the `matched` line SHALL have `rate_source` `"estimate"`, `fx_rate_to_twd` `"30.50"`, `broker_currency` `"USD"`, and `amount_twd` `"213.50"`

#### Scenario: Matched GBp estimate paired with GBP broker row
- **GIVEN** a `ZZC` LSE `GBp` estimate of 1250.00 at rate 40 matched by an IB `GBP` row of 12.48 with zero tax at rate 41
- **WHEN** `GET /api/portfolio/dividends` is called
- **THEN** the `matched` line SHALL keep `currency` `"GBp"`, set `broker_currency` `"GBP"`, set `fx_rate_to_twd` `"41"`, and set `amount_twd` `"511.68"`

#### Scenario: Line without a rate
- **GIVEN** a foreign estimate or broker row whose `rate_source` is `"none"`
- **WHEN** `GET /api/portfolio/dividends` is called
- **THEN** the line SHALL have `counted` `false`, `fx_rate_to_twd` `null`, and `amount_twd` `null`

#### Scenario: Counted loose tax line
- **GIVEN** two identical `ZZF` USD dividend rows of 10.00 at rate 31 and a loose withheld-tax row of -3.00 USD at rate 31
- **WHEN** `GET /api/portfolio/dividends` is called
- **THEN** the `tax_without_dividend` line in `broker_only_lines` SHALL have `counted` `true`, `broker_currency` `"USD"`, `fx_rate_to_twd` `"31"`, `amount` `"-3.00"`, and `amount_twd` `"-93.00"`

#### Scenario: Sum of counted amount_twd matches totals
- **GIVEN** a ledger containing USD matched lines, an estimate-rate pair, a `GBp`/`GBP` matched pair, a waiting estimate, a counted loose tax line, and uncounted lines
- **WHEN** `GET /api/portfolio/dividends` and `GET /api/portfolio/summary` are called for the same day
- **THEN** the sum of `amount_twd` over all counted lines across `match_lines` and `broker_only_lines` SHALL equal `total_dividends` and the sum of `dividend_match_service.twd(line)` over counted lines
