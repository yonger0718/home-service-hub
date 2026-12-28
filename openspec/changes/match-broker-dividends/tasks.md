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
