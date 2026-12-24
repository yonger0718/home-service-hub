# stock-portfolio-broker-firstrade-import Specification

## Purpose
TBD - created by archiving change add-foreign-broker-csv-import. Update Purpose after archive.
## Requirements
### Requirement: Firstrade CSV importer parses equity and cash rows

The service SHALL accept Firstrade-format CSV uploads at `POST /api/portfolio/imports/csv` and parse the Chinese-headed columns `日期, 交易類別, 數量, 說明, 代號, 賬戶類別, 價格, 金額` into equity transactions and cash flows. Rows with `交易類別 in {買進, 賣出}` SHALL be written as `transactions` rows with `broker='FIRSTRADE'`, `market='US'`, `currency='USD'`. Rows with `交易類別='存款'` SHALL be written as `broker_cash_flows` rows with `type='deposit'`. Rows with `交易類別='利息收入'` SHALL be written as `broker_cash_flows` rows with `type='interest'`. The `賬戶類別` field SHALL be dropped from the parsed output.

#### Scenario: Buy row imports as transaction with FIRSTRADE broker
- **WHEN** the uploaded CSV contains `"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"`
- **THEN** the importer SHALL create one `transactions` row with `broker='FIRSTRADE'`, `market='US'`, `currency='USD'`, `symbol='UUUU'`, `quantity=10`, `price=14.20`, `type='BUY'`, `trade_date=2026-07-23`, and `fee=0`

#### Scenario: Sell row imports as SELL transaction
- **WHEN** the uploaded CSV contains `"2026/7/21","賣出","-23","...","UUUU","融資","16.95","389.83"`
- **THEN** the importer SHALL create one `transactions` row with `broker='FIRSTRADE'`, `type='SELL'`, `quantity=23`, `price=16.95`

#### Scenario: Deposit row imports as cash flow
- **WHEN** the uploaded CSV contains `"2026/7/23","存款","0","Wire Funds Received ...","","融資","0.00","1,800.00"`
- **THEN** the importer SHALL create one `broker_cash_flows` row with `broker='FIRSTRADE'`, `type='deposit'`, `amount=1800.00`, `currency='USD'`, `date=2026-07-23`

#### Scenario: Interest income imports as cash flow
- **WHEN** the uploaded CSV contains `"2026/5/22","利息收入","0","INTEREST ON CREDIT BALANCE AT 0.100% 04/21 THRU 05/20","","融資","0.00","0.03"`
- **THEN** the importer SHALL create one `broker_cash_flows` row with `broker='FIRSTRADE'`, `type='interest'`, `amount=0.03`, `currency='USD'`

#### Scenario: Margin marker is dropped
- **WHEN** any FT row carries `賬戶類別='融資'`
- **THEN** the parsed output SHALL NOT include any `margin` or `account_class` field on the resulting transaction or cash-flow row

### Requirement: Firstrade importer resolves FX rate from fx_rates table

For every transaction parsed from Firstrade CSV, the importer SHALL look up `fx_rates.rate_to_twd` for `currency='USD'` at `trade_date` and store the result in `transactions.fx_rate_to_twd`. If no `fx_rates` row exists for that date the importer SHALL reject the row with an explicit error containing the row index and the missing-FX reason.

#### Scenario: FX rate populated from fx_rates table
- **GIVEN** an `fx_rates` row `(currency='USD', date=2026-07-23, rate_to_twd=31.42)`
- **WHEN** a Firstrade BUY row dated `2026-07-23` is imported
- **THEN** the resulting `transactions` row SHALL have `fx_rate_to_twd=31.42`

#### Scenario: Missing FX rate rejects row with index
- **GIVEN** no `fx_rates` row exists for `(currency='USD', date=2026-07-23)`
- **WHEN** a Firstrade BUY row dated `2026-07-23` is imported
- **THEN** the importer SHALL return a row-indexed error `{"row_index": N, "reason": "missing FX rate for 2026-07-23 USD"}` and SHALL NOT write that row
- **AND** other valid rows in the same upload SHALL still be written

