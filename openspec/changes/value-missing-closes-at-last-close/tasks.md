## 1. Replay values a missing close at the last known close

- [x] Look the last close up by date (range rows plus the latest row before the range) and use it whenever the day has no row for the held symbol
- [x] Collect `carried_prices`, `market_closed_carries`, `unpriced`, `missing_fx` on the replay result as runs of consecutive valued days; mark a close older than 7 days as `price_stale`
- [x] Carry the lists through `run_backfill`, the backfill endpoint's answer and the post-import `networth_backfill` step detail; log one line per carried run
- [x] Tests: missing row while the market has one, stale after 7 days, foreign holiday counted only, never priced, first close after the purchase, all held symbols missing their row, all unpriced, FX missing, dry run, endpoint and step detail

## 2. Daily snapshot lists what it could not value

- [x] `snapshot_valuation_gaps` and `write_today_snapshot_with_gaps`; warnings `portfolio_snapshot.holdings_not_valued` and `portfolio_snapshot.stale_prices`
- [x] The new log lines name their holdings in the service's rendered output (structlog lines; tested against the app's formatter)
- [x] `POST /api/portfolio/history/snapshot` and the scheduler job carry `not_valued` and `stale_prices`
- [x] Tests: each reason, stale foreign close, nothing to list, row unchanged, endpoint, scheduler job

## 4. Daily snapshot carries a TW close and stores no XIRR on a gap

- [x] `get_portfolio_summary(tw_close_carry=...)`: a TW holding without a live quote is valued at its latest stored close on or before the day; asked by the daily snapshot only
- [x] `carried_prices` on the snapshot result, the trigger's answer, the scheduler job's result and its `gaps` line; warning `portfolio_snapshot.carried_prices`; a carried close older than 7 days is in `stale_prices` too
- [x] `portfolio_xirr` is NULL on a row whose `not_valued` is not empty
- [x] Tests: carried and listed, the same row as a quote at that close, the replay's value less the estimated selling costs, stale after 7 days, latest close on or before the day, a quote wins, no stored close, FX missing, everything priced, the dashboard summary unchanged, job and route agree
- [x] Review follow-ups: the stored-XIRR rule and `valuation_incomplete` are two tests, said so in the code and the spec; a quoted holding with no stored close gets a rate while its history point is marked; a later close of 0 is not carried over an older close above zero

## 3. Figures built on an incomplete row are withheld

- [x] `unpriced_holdings.unpriced_on`: the held symbols with no close or no FX rate on or before each of a set of days, in two grouped queries and one walk; the replay walks with the same `apply_long_transaction` / `is_held`
- [x] Summary: a window whose opening row is of such a day gets no XIRR and is listed in `portfolio_xirr_incomplete`
- [x] History points and the snapshot trigger's answer carry `valuation_incomplete` and `unpriced`
- [x] Dashboard: 「—」 with 資料不完整 on the XIRR card and on 區間損益; an answer without the fields counts as complete
- [x] Review round: the history lookup runs in a SAVEPOINT and keeps the futures lock; the currency of a day is that of the latest close; the run lists are capped at 1000 with totals; the two notes are in-card buttons, not tooltips; 區間損益 also follows the listed opening day; a flagged point is never skipped
- [x] Tests: the lookup (never priced, first close after the purchase, sold before the day, FX missing, complete, same listing as the replay, query count), the summary, the history points per interval, the two displays and the old answer shape
