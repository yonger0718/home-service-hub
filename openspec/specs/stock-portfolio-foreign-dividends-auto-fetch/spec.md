# stock-portfolio-foreign-dividends-auto-fetch Specification

## Purpose
Record the cash dividends of US and LSE holdings without manual entry: a daily job reads each symbol's dividend series from yfinance and writes one gross dividend row per ex-date on which shares were held. The rows are estimates of what was declared, not broker receipts: no withholding tax, fee or payment date is known here.
## Requirements
### Requirement: foreign_dividend_refresh cron upserts yfinance dividends

The service SHALL register an APScheduler cron job `foreign_dividend_refresh` that runs at 17:45 Asia/Taipei daily, gated by `SCHEDULER_ENABLED=true`. The job SHALL iterate every foreign symbol that was ever held (see "Sold positions are fetched too"), call `yfinance.Ticker(symbol).dividends` per symbol, and upsert the returned rows into the existing `dividends` table keyed on `(symbol, market, ex_dividend_date)`. `dividends.currency` SHALL come from `yfinance.Ticker.fast_info.currency`.

#### Scenario: Cron upserts one dividend row per yfinance entry
- **GIVEN** a foreign holding `(symbol='AAPL', market='US')` of 10 shares bought before both dates below
- **GIVEN** `yfinance.Ticker('AAPL').dividends` returns two entries `(2026-05-15, 0.24)` and `(2026-02-14, 0.24)`
- **WHEN** the `foreign_dividend_refresh` cron runs
- **THEN** the `dividends` table SHALL contain two rows for `(symbol='AAPL', market='US')` with `ex_dividend_date` matching each entry, `cash_dividend_per_share=0.24`, `quantity_at_record_date=10`, `amount=2.40`, `currency='USD'` and `source='yfinance'`

#### Scenario: Re-run does not create duplicates
- **GIVEN** the cron has already run once for the same holding
- **WHEN** the cron runs again with the same yfinance response
- **THEN** no new `dividends` rows SHALL be created — the existing rows are upserted in place

#### Scenario: yfinance failure on one ticker does not abort the job
- **GIVEN** the cron is processing three foreign symbols
- **WHEN** the second `yfinance.Ticker(...).dividends` call raises an exception
- **THEN** the cron SHALL log the failure, skip that ticker, and continue processing the third ticker

### Requirement: Sold positions are fetched too

The cron SHALL call yfinance for every `(symbol, market)` with `market in ('US', 'LSE')` that has at least one transaction, whether or not shares are held when the cron runs, and SHALL write a row only for an ex-date on which shares were held (see "Entitlement is the holding before the ex-date"). Taiwan symbols are never fetched by this job.

#### Scenario: Fully sold holding still gets the dividends it earned
- **GIVEN** `(symbol='UUUU', market='US')` was bought on 2026-01-01 and fully sold on 2026-03-01
- **GIVEN** `yfinance.Ticker('UUUU').dividends` returns ex-dates 2026-02-14 and 2026-05-15
- **WHEN** the cron runs after the sale
- **THEN** a `dividends` row SHALL exist for 2026-02-14 and none for 2026-05-15

### Requirement: Entitlement is the holding before the ex-date

The quantity a dividend is computed on SHALL be the sum of buys minus sells with a trade date strictly before the ex-dividend date. A trade on the ex-date does not change that dividend.

#### Scenario: Bought on the ex-date
- **GIVEN** the only purchase of a symbol is dated on an ex-date of its dividend series
- **WHEN** the cron runs
- **THEN** no `dividends` row SHALL be written for that ex-date

#### Scenario: Sold on the ex-date
- **GIVEN** 10 shares bought before an ex-date and all sold on the ex-date
- **WHEN** the cron runs
- **THEN** the row for that ex-date SHALL be computed on 10 shares

### Requirement: Amounts follow the share count of the ex-date

yfinance quotes past dividends per share of today's share count. The cron SHALL read the ticker's split history and store each dividend on the share count of its own ex-date: the per-share figure is multiplied by every split ratio dated after the ex-date, and each earlier trade is carried through every split dated after the trade and on or before the ex-date. The holding SHALL come from the stored trades; the `corporate_actions` table is not applied.

#### Scenario: Sold before a later split
- **GIVEN** 5 shares bought on 2026-01-12 and sold on 2026-03-20, a 4-for-1 split on 2026-06-01, and a quoted dividend of 0.05 with ex-date 2026-02-13
- **WHEN** the cron runs
- **THEN** the row SHALL carry `quantity_at_record_date=5`, `cash_dividend_per_share=0.20` and `amount=1.00`

#### Scenario: Held across a split
- **GIVEN** 10 shares bought before a 2-for-1 split and a quoted dividend of 0.12 with an ex-date after the split
- **WHEN** the cron runs
- **THEN** the row SHALL carry `quantity_at_record_date=20` and `amount=2.40`

### Requirement: FX rate of the ex-date or the latest one within seven days before it

`dividends.fx_rate_to_twd` SHALL be the `fx_rates` rate of the dividend's currency dated on the ex-date, or, when that date has none, the latest rate dated at most 7 days earlier. For the pence token `GBp` the `GBP` rate per pound is stored unchanged. When no rate exists in that window the row is not written.

#### Scenario: Ex-date on a day without a stored rate
- **GIVEN** an ex-date 2026-05-15 with no `fx_rates` row for USD on that date and one dated 2026-05-12
- **WHEN** the cron processes the row
- **THEN** the row SHALL be written with the 2026-05-12 rate

#### Scenario: No rate within the window rejects the dividend row
- **GIVEN** `yfinance.Ticker('AAPL').dividends` returns `(2026-05-15, 0.24)`
- **GIVEN** the latest `fx_rates` row for USD on or before 2026-05-15 is dated 2026-05-07
- **WHEN** the cron processes the row
- **THEN** the cron SHALL skip the row with a structured log entry `quotes.foreign_dividends.skip` carrying `symbol`, `ex_dividend_date`, and a `missing_fx` reason, and SHALL NOT write the row

### Requirement: The cron changes only rows it wrote

The cron SHALL update a `dividends` row only when it is the single row of its `(symbol, market, ex_dividend_date)` and its `source` is `yfinance`. A row with any other source (entered by hand or imported) SHALL be left untouched and no second row SHALL be written for that ex-date. The cron SHALL never delete a row.

#### Scenario: A hand-entered row is kept
- **GIVEN** a `dividends` row with `source='manual'` for an ex-date of the yfinance series
- **WHEN** the cron runs
- **THEN** that row SHALL be unchanged, it SHALL remain the only row of that ex-date, and the run's `kept` count SHALL include it

### Requirement: Rows the cron would no longer write are reported

On every run the cron SHALL check each stored `yfinance` row of the symbol, whether or not the feed still lists its ex-date. A row whose ex-date has no holding before it (reason `no_holding`), or whose ex-date is absent from a non-empty feed (reason `not_in_feed`), SHALL be left in place, counted in `stale`, and named in a `quotes.foreign_dividends.stale` log entry carrying `symbol`, `market`, `ex_dividend_date` and `reason`.

#### Scenario: A row without a holding is reported, not removed
- **GIVEN** a `dividends` row with `source='yfinance'` for an ex-date before which nothing was held
- **WHEN** the cron runs
- **THEN** the row SHALL still exist unchanged, the run's `stale` count SHALL include it, and the log entry SHALL carry `reason=no_holding`

#### Scenario: A row the feed dropped is reported
- **GIVEN** a `dividends` row with `source='yfinance'` for an ex-date the yfinance series no longer lists
- **WHEN** the cron runs
- **THEN** the row SHALL still exist unchanged and the log entry SHALL carry `reason=not_in_feed`

### Requirement: A hand edit takes a fetched row over

`yfinance` as a `source` is reserved for the cron. `POST /dividends`, and `PUT /dividends/{id}` of a US / LSE row, SHALL store `manual` in place of `yfinance` (any letter case), so a foreign row created or edited through the API is no longer rewritten by the cron. Taiwan rows are never read by the cron. Other source values SHALL be stored as sent.

#### Scenario: An edited amount survives the next run
- **GIVEN** a row the cron wrote, then edited through `PUT /dividends/{id}` with a different amount
- **WHEN** the cron runs again
- **THEN** the row SHALL keep the edited amount, its `source` SHALL be `manual`, and the run's `kept` count SHALL include it

### Requirement: Holdings and amounts are kept at the stored scale

The holding SHALL be rounded to four decimals before it is tested, so a split ratio that is not exact in decimal leaves no residue on a sold position. A dividend whose amount rounds to zero at four decimals SHALL be skipped with a `quotes.foreign_dividends.skip` entry (reason `zero_amount`) and SHALL NOT fail the ticker.

#### Scenario: Reverse split, then sold
- **GIVEN** 11 shares bought, a 1-for-11 reverse split, the resulting share sold, and a later dividend in the feed
- **WHEN** the cron runs
- **THEN** no row SHALL be written for the later dividend, the run SHALL report no error, and the earlier earned dividend SHALL be stored

### Requirement: The run reports its counts

Each run SHALL end with one structured log entry `quotes.foreign_dividends.done` carrying `requested`, `inserted`, `updated`, `kept`, `stale`, `skipped` and `errors` (the number of failed tickers).

#### Scenario: Counts in the log
- **WHEN** a run inserts two rows for one symbol and a second symbol's ticker fails
- **THEN** the `quotes.foreign_dividends.done` entry SHALL carry `requested=2`, `inserted=2`, `skipped=1` and `errors=1`
