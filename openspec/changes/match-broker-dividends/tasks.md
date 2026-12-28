## 1. The match

- [x] 1.1 `dividend_match_service.match`: shares per broker, rows to the latest ex-date within 60 days, tolerance 2 % or 0.02, tax rows, states and reasons
- [x] 1.2 `load` reads columns; `lines(db, as_of)`; `twd(line)`

## 2. Readers

- [x] 2.1 Summary: totals, holdings, native totals and XIRR inflows from the counted lines; sold foreign positions count
- [x] 2.2 Replay (`networth_backfill_service.dividend_flows`) and, through the summary, the daily snapshot
- [x] 2.3 Firstrade import shifts `total_dividends` of the stored snapshot rows; `import_check.snapshot_dividends_from`
- [x] 2.4 `scripts/refresh_snapshot_dividends.py` for rows changed outside an import
- [x] 2.5 `GET /dividends`: `match_lines` on an item, `broker_only_lines` on the answer

## 3. Verification

- [x] 3.1 Unit tests of the match, including shuffled input and renumbered ids
- [x] 3.2 Integration tests of each reader
- [x] 3.3 Before and after on a copy of the production database, kept on the host
- [ ] 3.4 Deploy (owner's go), then the Firstrade import that fills the symbols

## 4. Review round 1

- [x] 4.1 A share with no row of its own is held back when a row elsewhere may be its payment (`_may_be_its_payment`); a share of no broker likewise
- [x] 4.2 A tax row that cannot be given to one dividend row counts by itself; rows and lines are ordered by what they say, ids last
- [x] 4.3 `rate_source` on every line; a line without a rate is counted by no reader
- [x] 4.4 The import reads the counted dividends around every write, trades included
- [x] 4.5 `dividends_counted_to`: one rounding for the replay, the daily snapshot and the shift; the summary stops at its day
- [x] 4.6 Generated histories with a known pairing: the bound, the equality, ids dealt out at random, every reader on every day
- [x] 4.7 Postgres: stored totals after two imports at the same moment; a failure after the shift
- [x] 4.8 Before and after on a fresh copy of the production database, compared with the first run

## 5. Re-check

- [x] 5.1 The rate of a line and whether it counts are decided once (`row_line`); a tax that stands by itself reads the lines beside it, counts as soon as one of them counts, and without a rate takes theirs (`_loose_tax_rate`)
- [x] 5.2 Generated histories with rows that lost their rate and with like rows beside a payment
- [x] 5.3 The shift looks for the old cents before it passes over a day whose figure does not change
- [x] 5.4 The dividends list orders rows alike in the sort column by what they show, ids last
