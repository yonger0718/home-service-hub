## 1. Replay values a missing close at the last known close

- [x] Look the last close up by date (range rows plus the latest row before the range) and use it whenever the day has no row for the held symbol
- [x] Collect `carried_prices`, `market_closed_carries`, `unpriced`, `missing_fx` on the replay result as runs of consecutive valued days; mark a close older than 7 days as `price_stale`
- [x] Carry the lists through `run_backfill`, the backfill endpoint's answer and the post-import `networth_backfill` step detail; log one line per carried run
- [x] Tests: missing row while the market has one, stale after 7 days, foreign holiday counted only, never priced, first close after the purchase, all held symbols missing their row, all unpriced, FX missing, dry run, endpoint and step detail

## 2. Daily snapshot lists what it could not value

- [x] `snapshot_valuation_gaps` and `write_today_snapshot_with_gaps`; warnings `portfolio_snapshot.holdings_not_valued` and `portfolio_snapshot.stale_prices`
- [x] `POST /api/portfolio/history/snapshot` and the scheduler job carry `not_valued` and `stale_prices`
- [x] Tests: each reason, stale foreign close, nothing to list, row unchanged, endpoint, scheduler job
