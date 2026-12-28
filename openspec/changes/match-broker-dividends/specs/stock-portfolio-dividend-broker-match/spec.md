## ADDED Requirements

### Requirement: Foreign dividends are counted through one match computed on read

The service SHALL decide which foreign dividend money counts with one function, `dividend_match_service.match`, that reads only stored rows (foreign `dividends` rows that are not pending or unresolved, foreign trades, `broker_cash_flows` rows of type `dividend_cash` and `fee`) and stores nothing. No table SHALL link an estimate to a broker row. The same rows SHALL give the same lines whatever order they are read in.

#### Scenario: Shuffled rows
- **WHEN** the same estimates, trades and cash rows are given in fifty different orders
- **THEN** every call SHALL return the same lines in the same order

### Requirement: Ids decide nothing

Rows SHALL be told apart by what they say (day, symbol, broker, type, amount, currency, description), never by their ids. Lines SHALL be ordered by the values they show; ids SHALL order only lines that show the same values. Giving the same rows any other ids SHALL change no value on any line: each line SHALL carry the ids of the same rows as before.

#### Scenario: Ids dealt out anew
- **WHEN** the same rows are given with ids dealt out at random, in a random order
- **THEN** every line SHALL show the same values in the same place and name the same rows

#### Scenario: Two dividends of one day with exchanged ids
- **GIVEN** two dividend rows of 10.00 of one symbol and day with different descriptions, and a tax row of 3.00 that repeats the first description
- **WHEN** the ids of the two dividend rows are exchanged
- **THEN** the lines SHALL still show a net of 7.00 and then a net of 10.00, the 7.00 on the row with the first description

### Requirement: Money is counted from one side only

A `dividend_cash` row with a symbol SHALL always count, by itself or in a pair. A share SHALL count only as its estimate, and only when no broker row may be its payment. For histories in which every payment is dated from its ex-date to 60 days after and is within the tolerance of its share, the counted total SHALL never exceed the net of the broker rows plus the estimates of the shares no row was paid on, and SHALL equal it when no line is `ambiguous` and every row is a share's payment.

#### Scenario: Generated histories
- **GIVEN** 1,500 invented histories built from a known pairing, with several ex-dates inside one window, several brokers, taxes, late purchases and rows that are nobody's payment
- **WHEN** the lines of each are computed
- **THEN** the counted total SHALL never exceed what the pairing says was received, and SHALL equal it for each history with no `ambiguous` line and no row that is nobody's payment

#### Scenario: Rows imported up to any day
- **WHEN** only the broker rows dated up to some day are given
- **THEN** the counted total SHALL not exceed the net of those rows plus the estimates of the shares not paid by one of them

### Requirement: An estimate is cut into one share per holding broker

Each foreign `dividends` row SHALL be cut into one share per broker whose trades of that symbol and market dated before the ex-date add up to more than zero, in proportion to those quantities. The last broker in name order SHALL take what rounding leaves, so the shares add up to the row. A row no broker held SHALL be one share of no broker.

#### Scenario: Two brokers
- **GIVEN** an estimate of 30.00 for a symbol of which one broker held 2 shares and another 1 before the ex-date
- **WHEN** the lines are computed
- **THEN** there SHALL be a share of 20.00 for the first broker and one of 10.00 for the second

#### Scenario: Bought on the ex-date
- **WHEN** a broker's only purchase is dated on the ex-date
- **THEN** that broker SHALL have no share

### Requirement: A broker row belongs to the latest ex-date before it

A `dividend_cash` row with a symbol SHALL be set against the shares of its broker and symbol whose ex-date is the latest on or before the row's day, when that ex-date is at most 60 days before it. A row with no such ex-date SHALL stand against no share. Symbols SHALL be compared trimmed and in upper case.

#### Scenario: Monthly payer
- **GIVEN** estimates with ex-dates in January and February and a broker row dated three days after the February ex-date
- **WHEN** the lines are computed
- **THEN** the row SHALL stand against the February share and the January share SHALL have no row

#### Scenario: Sixty-one days
- **WHEN** a broker row is dated 61 days after the only ex-date of its symbol
- **THEN** it SHALL stand against no share

### Requirement: One row within the tolerance is the match

A row is within the tolerance of a share when its currency is the share's (pence compared in pounds) and its amount differs from the share's amount before tax by at most 0.02 or by at most 2 % of it. Under one ex-date with one share, exactly one such row SHALL make one `matched` line of the two; any other row under that ex-date SHALL be `received_no_estimate`. Tax SHALL play no part in the comparison.

#### Scenario: A cent apart
- **GIVEN** a share of 10.00 and one broker row of 10.01 on which 3.00 was withheld
- **WHEN** the lines are computed
- **THEN** there SHALL be one `matched` line with `estimate` 10.00, `gross` 10.01, `tax` 3.00 and `net` 7.01

#### Scenario: A special dividend beside the regular one
- **GIVEN** a share of 10.00 and broker rows of 10.00 and 2.50 under its ex-date
- **WHEN** the lines are computed
- **THEN** the 10.00 row SHALL be `matched` and the 2.50 row `received_no_estimate`

### Requirement: Nothing is chosen when the rows do not single one out

When rows stand against a share and none is within the tolerance, or several are, or two shares of one broker and symbol have the same ex-date, the share SHALL be `ambiguous` and not counted, and those rows SHALL be `ambiguous` and counted. `reason` SHALL be `amount_mismatch`, `currency_mismatch` or `several_candidates`. The estimate SHALL NOT be counted in their place.

#### Scenario: Outside the tolerance
- **GIVEN** a share of 100.00 and one broker row of 102.01
- **WHEN** the lines are computed
- **THEN** the share SHALL be `ambiguous` with reason `amount_mismatch` and not counted, and the row SHALL be `ambiguous` with the same reason, counted, and carry the estimate's `dividend_id`

#### Scenario: Two candidates
- **GIVEN** a share of 10.00 and broker rows of 10.00 and 10.01 under its ex-date
- **WHEN** the lines are computed
- **THEN** the share and both rows SHALL be `ambiguous` with reason `several_candidates`, the rows counted and the share not

### Requirement: A share with no row of its own waits only when no row may be its payment

A share with no row under its own ex-date SHALL be `ambiguous` and not counted, with reason `payment_may_be_among_later_rows`, when a `dividend_cash` row of its symbol and broker, dated from its ex-date to 60 days after, stands under a later ex-date and either is paired with no share or is the one match of another share while within the tolerance of this share too. No row SHALL be chosen for it and the rows SHALL keep their state. Otherwise the share SHALL wait as `estimated` or `overdue`.

#### Scenario: Two ex-dates paid after the second
- **GIVEN** one holder, estimates of 10.00 with ex-dates on 2 and 5 January, and broker rows of 10.00 on 7 and 8 January, all at a rate of 30
- **WHEN** the lines are computed
- **THEN** both rows SHALL be `ambiguous` and counted, the share of 5 January `ambiguous` with `several_candidates`, the share of 2 January `ambiguous` with `payment_may_be_among_later_rows`, and the counted total SHALL be 600 TWD

#### Scenario: Only the first payment has arrived
- **GIVEN** the same two estimates and only the row of 7 January
- **WHEN** the lines are computed
- **THEN** the row SHALL be the `matched` line of 5 January, the share of 2 January SHALL be `ambiguous` and not counted, and the counted total SHALL be that one row

#### Scenario: A later match of another size
- **GIVEN** estimates of 10.21 and 10.00 a month apart and one row of 10.00 after the second ex-date
- **WHEN** the lines are computed
- **THEN** the row SHALL be the `matched` line of the second and the first share SHALL wait, counted

#### Scenario: A payment that arrives before the next ex-date
- **WHEN** the first of two payments is dated before the second ex-date
- **THEN** each row SHALL be the `matched` line of its own ex-date once both are there

#### Scenario: Another broker's rows
- **WHEN** two brokers hold the symbol and only one of them has rows under a later ex-date
- **THEN** the row-less share of the other broker SHALL wait, counted

#### Scenario: Three ex-dates and only the first payment
- **GIVEN** estimates of 10.00, 20.00 and 30.00 on three ex-dates inside 60 days and one row of 10.00 after the third
- **WHEN** the lines are computed
- **THEN** all three shares SHALL be `ambiguous` and not counted, and the counted total SHALL be that one row, until the other payments arrive

### Requirement: A share of no broker does not count beside a broker's row of its symbol

A share of no broker (nobody is known to have held the symbol before the ex-date) SHALL be `ambiguous` with reason `holder_unknown` and not counted when a `dividend_cash` row of its symbol at any broker, dated from its ex-date to 60 days after, is paired with no share or is within the tolerance of this share too. The row SHALL keep its state and count.

#### Scenario: No purchase before the ex-date
- **GIVEN** an estimate of 10.00 at a rate of 30, no trade before its ex-date, and a broker row of 10.00 less 3.00 tax three days later at a rate of 30
- **WHEN** the lines are computed
- **THEN** the share SHALL be `ambiguous` with `holder_unknown`, the row `received_no_estimate`, and the counted total 210 TWD

#### Scenario: First purchase on the ex-date
- **WHEN** the only purchase is dated on the ex-date
- **THEN** the result SHALL be the same

#### Scenario: A row outside the window
- **WHEN** the broker row is dated the day before the ex-date or 61 days after it
- **THEN** the share SHALL be `estimated` and counted

### Requirement: A row of one broker never stands for a share of another

A share of one broker SHALL be paired with, and held back by, rows of that broker only. The ledger places the holding the estimate was made for at that broker; a dividend row of the same symbol at another broker is money that broker paid on a holding of its own, so both SHALL count. A holding the ledger places at the wrong broker therefore shows as an `overdue` share beside a `received_no_estimate` row until its trades are corrected.

#### Scenario: Estimate at one broker, row at another
- **GIVEN** a share of Firstrade with no row and a dividend row of the same symbol at IB, where the ledger has no IB holding
- **WHEN** the lines are computed
- **THEN** the share SHALL be `estimated` and counted and the row `received_no_estimate` and counted

### Requirement: A row without a symbol is never paired

A `dividend_cash` row whose symbol is empty SHALL be `no_symbol`: it SHALL stand against no share, whatever its amount and day, and SHALL NOT be counted. The estimate it may belong to SHALL stay as it would be without the row.

#### Scenario: Same amount and day as an estimate
- **GIVEN** a share of 10.00 and a broker row of 10.00 the day after the ex-date, without a symbol
- **WHEN** the lines are computed
- **THEN** the share SHALL be `estimated` and counted, and the row SHALL be `no_symbol` and not counted

### Requirement: Withheld tax lowers the dividend row it was withheld on

A `fee` row with a symbol whose description contains the word TAX is a tax row. It SHALL belong to the dividend row of its broker, symbol, day and currency; when there are several, to the one whose description follows `TAX WITHHELD ON: ` in the tax row, if exactly one has it. Otherwise it SHALL be given to none, whatever their ids, and be `tax_without_dividend`: `several_dividend_rows` when dividend rows stand beside it, and `no_dividend_row`, never counted, when none does.

#### Scenario: Two dividends of one day
- **GIVEN** two dividend rows of one symbol and day with different descriptions and a tax row that repeats each description
- **WHEN** the lines are computed
- **THEN** each dividend row's `tax` SHALL be the tax row that names it

#### Scenario: Two like dividends of one day
- **GIVEN** two dividend rows of 10.00 of one symbol and day with the same description and one tax row of 3.00
- **WHEN** the lines are computed
- **THEN** each dividend row SHALL count 10.00, the tax row SHALL count -3.00 by itself, and the counted total SHALL be 17.00

#### Scenario: Tax of a dividend row without a symbol
- **WHEN** a tax row has no dividend row with a symbol beside it
- **THEN** it SHALL be listed with `no_dividend_row` and not counted

#### Scenario: Another fee of the security
- **WHEN** a fee row with a symbol does not say TAX in its description
- **THEN** it SHALL lower no dividend row and be on no line

### Requirement: A tax given to no row is taken off whenever a row beside it counts

A `several_dividend_rows` line SHALL be counted when at least one dividend row beside it is counted, and not when none is. Whether a row is counted, and at which rate, SHALL be decided once, on its line, and read from there, never from the row's rate column. The tax SHALL count at its own rate; without one, at the highest rate of the counted rows beside it, with `rate_source` `dividend_row`. A tax withheld on one row SHALL count at that row's line's rate.

#### Scenario: A row beside it counts at the estimate's rate
- **GIVEN** an estimate of 10.00 at a rate of 30 and, one day later, two dividend rows with the same description, 10.00 with no rate and 5.00 at 30, and a tax row of 3.00 at 30
- **WHEN** the lines are computed
- **THEN** the row of 10.00 SHALL be `matched` at the estimate's rate, the tax SHALL be counted, and the counted total SHALL be 360 TWD

#### Scenario: Only one row beside it counts
- **GIVEN** the same rows with the rate on the row of 10.00 and none on the row of 5.00
- **WHEN** the lines are computed
- **THEN** the row of 5.00 SHALL be listed and not counted, the tax SHALL be counted, and the counted total SHALL be 210 TWD

#### Scenario: A tax larger than the row that is not counted
- **GIVEN** dividend rows of 100.00 at a rate of 31 and 5.00 with no rate, with the same description, and a tax row of 30.00
- **WHEN** the lines are computed
- **THEN** the counted total SHALL be 70.00 at 31, not 100.00

#### Scenario: The tax row has no rate
- **GIVEN** the rows of the first scenario with rates of 30 and 32 on the dividend rows and none on the tax row
- **WHEN** the lines are computed
- **THEN** the tax SHALL count at 32 and say `dividend_row`, and the counted total SHALL be 364 TWD

#### Scenario: No row has a rate
- **WHEN** neither the dividend rows nor the tax row have a rate and there is no estimate
- **THEN** every row SHALL be listed, none SHALL be counted, and no reader SHALL raise

### Requirement: What a line counts

A `matched` line and a counted broker row SHALL count the broker's `net` on the broker row's day at the broker row's rate. A share that waits SHALL count the estimate before tax on its ex-date at the estimate's rate, as `estimated`, or as `overdue` when its broker is Firstrade or IB and today is past the stored payment date or, without one, past 60 days after the ex-date. Each share and each `dividend_cash` row SHALL be on exactly one line.

#### Scenario: Paid row
- **GIVEN** an estimate of 10.00 at a rate of 30 and its broker row of 10.01 less 3.00 tax at a rate of 31, four days later
- **WHEN** the lines are computed
- **THEN** the line SHALL count 7.01, worth 217.31 TWD, on the broker row's day

#### Scenario: Late row
- **WHEN** a Firstrade share has no broker row and today is 61 days after its ex-date
- **THEN** it SHALL be `overdue` and still count the estimate

#### Scenario: Broker that books no dividends
- **WHEN** a Schwab share has no broker row, however old it is
- **THEN** it SHALL be `estimated`

### Requirement: A line without a rate is listed and counted by no reader

Every line SHALL carry `rate_source`: `broker` (a broker row's own rate), `estimate` (the estimate's), `dividend_row` (a tax taking the rate of the rows beside it) or `none`. A `matched` line whose broker row has no rate SHALL count at the estimate's rate and say `estimate`. Any other foreign line without a rate SHALL say `none` and SHALL NOT be counted; the share of such a pair SHALL NOT count in its place. Every reader SHALL take this from the match: none SHALL raise or use another rate.

#### Scenario: Pair without a broker rate
- **GIVEN** an estimate of 10.00 at a rate of 30 and its broker row of 10.00 less 3.00 tax with no rate
- **WHEN** the summary, its XIRR inflows, the daily snapshot and a replay are read
- **THEN** each SHALL count 210.00 TWD on the broker row's day, and the line SHALL say `rate_source` `estimate`

#### Scenario: No rate at all
- **WHEN** a pair has no rate on either side, or a broker row with no estimate has none, or an estimate with no broker row has none
- **THEN** the line SHALL be listed with `counted` false and `rate_source` `none`, and the summary, its XIRR inflows, the daily snapshot and a replay SHALL count 0 for it without an error

### Requirement: The summary and its XIRR count the lines

`GET /summary` SHALL take foreign dividends from the counted lines dated on or before today, as a replay of today does: `total_dividends`, each holding's `total_dividends` and native total, and the dividend inflows of every XIRR (the line's day and its TWD amount). Lines of a symbol that is no longer held SHALL count in `total_dividends` and in the portfolio XIRR. The per-market totals SHALL stay those of the holdings. TW dividends SHALL be counted as before.

#### Scenario: An ex-date not reached yet
- **GIVEN** a foreign estimate whose ex-date is three days after today
- **WHEN** the summary is read today and again on the ex-date
- **THEN** today it SHALL count nothing for it, in the total and in the XIRR inflows, and on the ex-date it SHALL count the estimate

#### Scenario: Paid row
- **GIVEN** a held symbol with an estimate worth 300.00 TWD and its broker row worth 217.31 TWD after tax
- **WHEN** the summary is read
- **THEN** the holding's and the portfolio's `total_dividends` SHALL be 217.31, and the XIRR SHALL have that inflow on the broker row's day and none on the ex-date

#### Scenario: Sold position
- **WHEN** the symbol of that dividend has been sold
- **THEN** `total_dividends` SHALL still hold the 217.31 and no holding SHALL carry it

### Requirement: The dividends list carries the lines

Each item of `GET /dividends` SHALL carry `match_lines`: the lines of that row's shares, empty for a TW row. The answer SHALL carry `broker_only_lines`: every line that has no share on it, whatever the filters and the page. A line SHALL have `state`, `reason`, `counted`, `rate_source`, `broker`, `symbol`, `market`, `currency`, `day`, `amount`, `dividend_id`, `ex_date`, `estimate`, `cash_flow_id`, `paid_date`, `gross`, `tax`, `net` and `tax_row_ids`.

#### Scenario: Paid and waiting rows
- **GIVEN** one foreign row with a paired broker row, one without, and one TW row
- **WHEN** the list is read
- **THEN** the first SHALL carry one `matched` line, the second one `estimated` line, the third none, and `broker_only_lines` SHALL be empty

#### Scenario: Rows on no item
- **GIVEN** a broker row with no estimate, one outside the tolerance of an estimate and one without a symbol
- **WHEN** a page of the list that holds no item is read
- **THEN** `broker_only_lines` SHALL list all three with their states

### Requirement: Stored dividend totals can be set again by hand

`scripts/refresh_snapshot_dividends.py <day>` SHALL set `total_dividends` of every stored snapshot row from that day on to the figure a replay of that day writes, and SHALL write only with `--apply`. It SHALL NOT add or remove a row or change another column, SHALL leave a row whose stock columns are all 0 at 0, and SHALL change nothing when run a second time. It is the tool that removes a difference a stored row had before an import moved it.

#### Scenario: Second run
- **WHEN** the stored totals were set and the function behind the script is called again for the same day
- **THEN** it SHALL report no changed row
