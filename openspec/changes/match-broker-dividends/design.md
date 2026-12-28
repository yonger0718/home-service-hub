## Context

`dividends` has one row per foreign symbol and ex-date, across every broker, written nightly from the quote source and rewritten while its source is that job. `broker_cash_flows` has what each broker paid, per broker, with a symbol and without any reference to the estimate. The estimate's amount is the per-share dividend times the shares held before the ex-date; the broker's is the same before tax, give or take a cent of rounding.

## Decisions

### Computed on read, from plain values

`match(estimates, trades, cash_rows, as_of)` takes value objects and returns value objects. The loader reads columns, not ORM objects, so a symbol written by a bulk update in the same transaction is seen. Every reader calls `lines(db, as_of=today)`; nothing caches a pairing, so there is no state to migrate, repair or get out of step with the nightly rewrite of the estimates.

`as_of` only separates `estimated` from `overdue`. It changes no amount, so a replayed day does not depend on the day it is replayed.

### The pairing key is broker and symbol, the ex-date is found by the row's day

A broker row belongs to the latest ex-date on or before its day, at most 60 days back. Looking for "the nearest amount" would let one row slide between two monthly payments of the same size; looking by day does not. The amount then only confirms: 2 % or two cents, gross against gross, because the broker's tax is a separate row and the estimate knows no tax.

### Nothing is chosen between candidates

Two rows inside the tolerance under one ex-date, or one row outside it, give `ambiguous`. The broker rows count (that money arrived) and the share does not (it would be the same money a second time). First-come pairing would make the result depend on which row has the lower id.

### A share with no row of its own counts only when no row may be its payment

Rows stand under the latest ex-date before them, so when two ex-dates lie inside one window the later date can hold the earlier date's payment. Counting the earlier share as its estimate beside those rows counts that money twice. The rule is in one function, `_may_be_its_payment`: a share with no row under its own ex-date is held back (`ambiguous`, not counted) when a dividend row of its symbol and broker, dated inside the share's own window, stands under a later ex-date and is either paired with nothing there, or is that date's one match but within the tolerance of this share too. Nothing is chosen between rows; the rows count.

The second half is needed, not a refinement: with three ex-dates of one size and the first payment dated between the second and the third, the first payment becomes the second date's match, the other two rows stay under the third date, and a rule that looked at unpaired rows only would count the first estimate beside three rows once those two are more than 60 days after the first ex-date. The generated histories fail without it.

What it costs: while only the first of two such payments has arrived, the earlier share is not counted although one of the two shares is still unpaid, so the total is short by one estimate until the second row arrives. The bound is "never more than was received"; it is not "never less".

The alternative that was not built: give the earliest surplus row, by day and then amount, to the earlier ex-date. It would pair more, and it guesses. Changing to it means changing that one function and the lines that build the earlier share's line.

### A share of no broker

An estimate nobody is known to have held before the ex-date (no trade yet, the first purchase on the ex-date, or trades that name no broker) is one share of no broker. A broker's dividend row of that symbol inside its window is then very likely its payment and has no share to stand against, so it counts as received. The share is held back by the same function, looking at every broker's rows, with reason `holder_unknown`.

### A row at another broker than the share

A share of broker P is never paired with or held back by a row of broker Q. The estimate is made from the quantity the ledger holds, and the ledger places it at P; a dividend Q pays is for a holding at Q that the ledger does not have, which is other money. If the ledger places a holding at the wrong broker, P's share turns `overdue` and Q's row shows as `received_no_estimate`: visible, and put right by correcting the trades, not by the match guessing across brokers.

### Shares per broker

An estimate is cut by the quantity each broker held before the ex-date, from the stored trades. Splits are not applied (the trade table has none for foreign symbols); a split between two brokers' purchases makes the cut approximate, and the tolerance then reports a mismatch instead of hiding it.

### A row without a symbol counts nowhere

It cannot be set against an estimate, so counting it would count the estimate's money twice. It is listed with `no_symbol`, and a tax row with no dividend row carrying a symbol beside it is listed with `no_dividend_row` and not counted either: the money it was withheld on is not counted from the broker's side.

### A tax row that cannot be given to one dividend row counts by itself

Two dividend rows of one broker, symbol, day and currency with the same description cannot be told apart, and giving the tax to "the first" would make the lines depend on ids. The tax row is therefore its own line (`several_dividend_rows`) and lowers no row; where every such dividend row counts, the total is the same whichever one the tax was withheld on.

It is counted as soon as one dividend row beside it is counted. A dividend row is not counted only when it has no rate (next section); the tax may have been withheld on a row that does count, and leaving it out would put a gross in the total whose tax was never taken off (100 counted, 5 without a rate, 30 withheld: 75 was received, and without the tax the total says 100). Taking it off when it was in fact withheld on the row that is not counted makes the total lower than what was received, which is the side the rule errs on everywhere. With no counted row beside it, it is not counted.

### Ids name rows and decide nothing

Rows are sorted by what they say before any rule runs, and lines by every value they show; an id is the last key in both. Two lines can then differ in place only when they show the same values. The tests deal ids out at random, not in an order-keeping way.

### One policy for a missing rate, inside the match

Every line carries `rate_source`. A broker row counts at its own rate. A pair whose broker row has none counts at the estimate's rate and says `estimate`: the money is certain, only the day's rate is missing, and the reader can see it. Any other foreign line without a rate is `none` and not counted. The rate of a line and whether it counts are decided once, when the line is made (`_rate`, called from `row_line`, `share_line` and `_loose_tax_rate`); whatever depends on a dividend row being counted reads that line and never the row's rate column. A tax withheld on one row is part of that row's line and counts at the line's rate; the tax row's own rate is not read. A tax that stands by itself counts at its own rate, and without one at the highest rate of the counted rows beside it (`dividend_row`): the rate they share when they share one, and otherwise the one that takes off most. `counted` is the only thing a reader looks at, so the summary, the XIRR flows, the daily snapshot and the replay cannot differ, and none of them raises or falls back to 1. Production has no such row today (counted, read-only).

### Stored snapshot rows: a shift in the import, a replacement by hand

The import reads the counted dividends before its first write and after its last, whatever it writes: a trade before an ex-date changes the shares, so no kind of row is singled out, and a file that changes nothing counted moves nothing. The script replaces the stored figure by the one a replay writes: it can be run again safely and is for rows changed outside an import.

### One precision for the stored total

`total_dividends` is rounded once, to the four decimals of the column, from the unrounded sum of the flows up to the day. The daily snapshot and the shift take it from `dividends_counted_to` and `_snapshot_amount`; the replay keeps its running total of the same flows and rounds it with the same `_snapshot_amount` when it writes a row. The summary keeps showing cents. Until this change the daily snapshot stored the summary's cents. The shift therefore treats a stored row in three ways: a row that holds the figure of before (at four decimals, or in cents as the old daily snapshot wrote it) is set to the figure of after, so it is exactly what a replay writes; any other row moves by the difference of the two figures and keeps what else it held. A difference a row had before is thus kept by an import, on purpose, and removed by the script.

The cents are looked for on every row dated from the first changed day on, before a day whose own figure does not change is passed over: such a row would otherwise stay in cents while a replay of its day writes four decimals. Rows dated before the first changed day are not read; the script sets them. Which kind a row is, is told from its number alone: a total that is off for a reason of its own and happens to equal the figure of before, or its cents, is set to the figure a replay writes for the day. That is never a wrong figure, but it is not the "kept difference" either, and nothing stored says which it was.

### The summary stops at its day

The summary adds the lines dated up to today, as a replay of today does. A foreign estimate whose ex-date is announced and not reached is in neither. TW rows are counted as before this change, by their own loop, which has no such limit; the two can differ only for a TW row dated in the future.

## Risks

- A broker file that is imported late leaves `overdue` estimates counted before tax until it arrives. That is what the state is for.
- Two ex-dates of one symbol inside 60 days whose payments both arrive after the second stay `ambiguous` for good: the rows count, so the total is right, but the page shows no pair.
- A payment dated more than 60 days after its ex-date is outside what the rule can see: the share stays `overdue` and counted beside the row. So is a payment outside the tolerance of its share that stands under a later ex-date as that share's one match. A row outside the tolerance under the share's own ex-date is seen: the share is `ambiguous` (`amount_mismatch`) and not counted, and the row counts.
- Three ex-dates of different amounts inside 60 days, of which only the first is paid, after the third: the row fits no share it could be set against, so all three shares are `ambiguous` and only the row counts until the other payments arrive. The total is then lower than what will be received, never higher. This follows from counting from one side only and from choosing nothing between rows.
- Rows without a rate. A matched pair whose broker row has no rate counts at the estimate's rate (`rate_source: estimate`): the true rate of that day is not stored, so "never more than what was received" holds for such a pair only as far as the estimate's rate stands in for the missing one (estimate at 32, true rate 30: the pair counts 20 TWD more per 10 USD). Any other dividend row without a rate is not counted, which lowers the total. A loose tax without a rate is taken off at the highest rate of the counted rows beside it, so it can lower the total by the rate difference even when every row beside it counts (rows at 30 and 32, a tax of 3: 364 where 370 is possible).
- Only the Firstrade import moves stored snapshot rows. Rows written another way (IB file, by hand) change what the summary counts at once and the stored rows only through the script or a replay, as before this change.
- The summary now reads the foreign trades and the dividend and fee cash rows on every call: three small queries.
