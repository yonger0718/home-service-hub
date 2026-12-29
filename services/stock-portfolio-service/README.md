# Stock Portfolio Service

FastAPI service for a Taiwan-equities portfolio with broker CSV imports, on-demand TWSE/TPEx pricing, ex-dividend tracking, day-trade detection, corporate-action adjustments, and a daily net-worth time series.

## Endpoints

All routes are prefixed `/api/portfolio` (Angular dev proxies `/api/portfolio` here).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/transactions`, `/dividends`, `/summary`, `/holdings`, `/realized-pnl` | core portfolio reads |
| `POST` | `/imports/transactions`, `/imports/dividends` | CSV upload (multipart, `dry_run=true` previews) |
| `POST` | `/imports/recalc`, `/imports/refresh-quotes`, `/imports/verify-symbol` | post-import reconciliation |
| `GET`  | `/imports/recalc/status` | recalc progress |
| `POST` | `/imports/cathay-statement/days/{date}/ack`, `/imports/sinopac-futures-statement/days/{key}/ack?status=` | 已處理: 200 with an `undo_token` |
| `POST` | `…/ack/undo` (same paths; body `{undo_token}`) | 復原: clears that ack while the row is unchanged, else 409 `changed` |
| `GET`  | `/futures/summary?as_of=` | 永豐期貨 card data, incl. `prev_trading_day` (latest TW close before `as_of`) |
| `GET`  | `/ex-dividends/upcoming` | TWT48U upcoming cash dividend feed |
| `GET`  | `/dividend-events?year=YYYY` | merged TWSE TWT48U + TWT49U + TPEx OTC dividend rows |
| `GET`  | `/price-history?symbol=&from=&to=` | per-symbol daily OHLC |
| `POST` | `/price-history/backfill?date=YYYY-MM-DD&market=TWSE\|TPEX\|BOTH` | one-day market backfill |
| `GET`  | `/history?from=&to=&interval=day\|week\|month` | networth time series; each point carries `valuation_incomplete` and `unpriced`, see "Holdings without a price" |
| `POST` | `/history/snapshot`, `/history/backfill-networth` | snapshot management; both answers say what could not be valued, see "Holdings without a price" |
| `GET`  | `/corporate-actions?symbol=&from=&to=` | face-value-change rows |
| `POST` | `/corporate-actions/backfill?year=YYYY` | scrape TWSE TWTB8U and persist for one year |
| `GET`  | `/symbol-map`, `POST` `/symbol-map/refresh`, `POST` `/symbol-map/backfill` | name→ticker map |
| `GET`  | `/dividends?limit=&offset=&symbol=&date_from=&date_to=&source=&sort=` | dividend rows as `{items, total, broker_only_lines}`; a foreign item carries `match_lines`, see "Foreign dividends: estimate and broker row" |
| `GET`  | `/broker-cash-flows/rows?broker=&date_from=&date_to=&type=&offset=&limit=` | stored broker cash rows, newest first, as `{items, total, offset, limit}` (read only; dates inclusive; `limit` ≤ 200; an item has `symbol`, null when the row has none; no fingerprint; `TW_CATHAY` is empty, its cash is under `/accounts/{id}/cash-transactions`) |

## Holdings without a price

The snapshot replay (`POST /history/backfill-networth`, and the chain after every import and broker sync) values a
held symbol with no close on the day at its latest close on or before the day. Its answer, and the
`networth_backfill` step detail of `GET /imports/recalc/status`, list what that touched:

- `carried_prices`: runs of days on which a symbol was valued at an earlier close while its market had closes
  (`reason: "no_close"`), and every run whose close got more than 7 days old (`price_stale: true`).
  `market_closed_carries` counts the ordinary case, a foreign market's holiday, without listing it.
- `unpriced`: held symbols with no close on or before the day. They count 0 while their cost is counted.
- `missing_fx`: held symbols whose currency has no rate on or before the day. They count 0 too.

Each of the three lists holds at most 1000 runs, the earliest (by first day). `valuation_notes_total` gives the
number of runs the replay found per list (`carried_prices`, `unpriced`, `missing_fx`) and
`valuation_notes_truncated` names the lists that are cut, `[]` when none is. The log follows the same bound: a
line per kept run and one warning `networth_backfill.replay.notes_truncated` for the rest.

The daily snapshot (`POST /history/snapshot`, the 15:30 job) writes the live summary's totals and says what the
summary left out or counted at an earlier price:

- `carried_prices`: TW holdings that had no live quote and are counted at their latest stored close on or before
  the day, in the shape of the replay's list for the one day, `reason: "no_quote"`. Only the snapshot does this;
  the dashboard's summary still shows such a holding without a price.
- `not_valued`: holdings left out of the market value while their cost is counted: `no_quote` (a TW holding with
  no quote and no stored close), `no_stored_close`, `no_fx_rate`.
- `stale_prices`: holdings counted at a stored close more than 7 days old, a carried TW close included.

Each list is logged as a warning (`portfolio_snapshot.carried_prices`, `.holdings_not_valued`, `.stale_prices`:
date and holdings, no amounts). A row whose `not_valued` is not empty stores no `portfolio_xirr`; a carried or an
old close does not withhold it.

A row of a day with an unpriced holding is too low, so figures built on it are withheld: `GET /summary` leaves a
window's `portfolio_xirr_<window>` null and names it in `portfolio_xirr_incomplete` when its opening row is such a
row, and every history point carries `valuation_incomplete` and `unpriced` (computed when read, not stored) so the
dashboard can show 「—」 for 區間損益. On the dashboard each of the two is 「—」 with a 資料不完整 button that opens the
reason inside its card (an expandable note, not a tooltip); 區間損益 is also withheld when the summary lists the
window of the selected range. Nothing is repaired by this: the values are returned as stored.

## Foreign dividends: estimate and broker row

A foreign dividend is stored twice: the estimate in `dividends` (per symbol and ex-date, before tax) and what the
broker paid in `broker_cash_flows` (the dividend row and the tax withheld on it, both carrying the symbol). Nothing
links them. `dividend_match_service.match` pairs them every time it is read, from the stored rows alone; the same
rows always give the same lines. The summary (`total_dividends`, holdings, XIRR inflows), the daily snapshot, the
replayed history and `GET /dividends` all take their figures from it.

Money is counted from one side only: a broker dividend row that carries a symbol always counts, and a share counts
as its estimate only when no broker row could be its payment.

- An estimate is cut into one share per broker that held the symbol before the ex-date; an estimate nobody is known
  to have held is one share of no broker.
- A broker dividend row stands under the latest ex-date on or before its day, at most 60 days back, of its own
  broker and symbol. A row without a symbol is paired with nothing.
- One row whose amount before tax is within 2 % or 0.02 of the share is the match.
- A share with no row under its own ex-date is not counted when a row that stands elsewhere may be its payment: a
  row of its broker (of any broker, for a share of no broker) dated from its ex-date to 60 days after, that is
  paired with nothing or is another share's match but within the tolerance of this share too. Nothing is chosen
  between rows. A share of one broker is never held back by a row of another broker.
- Ids name the rows on a line and decide nothing: rows are told apart by what they say, lines are ordered by the
  values they show.

| `state` | Meaning | Counted |
|---|---|---|
| `matched` | one share, one broker row | the broker's amount after tax, on the broker's day at its rate |
| `estimated` | a share no broker row could be the payment of | the estimate, before tax, on the ex-date |
| `overdue` | the same, at Firstrade or IB, past the payment date (or 60 days after the ex-date) | the estimate |
| `received_no_estimate` | a broker row with no estimate | the broker's amount after tax |
| `ambiguous` | nothing could be chosen; see `reason` below | the broker rows; the share is not |
| `no_symbol` | a broker dividend row without a symbol | no |
| `tax_without_dividend` | a withheld-tax row that is given to no dividend row | by itself as soon as one of the dividend rows beside it counts (`several_dividend_rows`); not when none stands beside it (`no_dividend_row`) |

| `reason` of an `ambiguous` line | Meaning |
|---|---|
| `amount_mismatch`, `currency_mismatch` | the rows under the share's ex-date are outside the tolerance, or in another currency |
| `several_candidates` | more rows (or shares) under one ex-date than can be paired |
| `payment_may_be_among_later_rows` | the share has no row of its own, and a row under a later ex-date may be its payment |
| `holder_unknown` | a share of no broker, and a broker's row of its symbol may be its payment |

A line has `state`, `reason`, `counted`, `rate_source`, `broker`, `symbol`, `market`, `currency`, `day`, `amount`
(what it stands for, in `currency`; added to a total only when `counted`), `dividend_id`, `ex_date`, `estimate` (the
share), `cash_flow_id`, `paid_date`, `gross`, `tax`, `net`, `tax_row_ids`. `rate_source` is `broker` (the broker
row's own rate), `estimate` (the estimate's: a share, or a pair whose broker row has no rate), `dividend_row` (a
tax standing by itself without a rate: the highest rate of the counted dividend rows beside it) or `none`; a line
with `none` is listed and never counted, by any reader. The rate of a line and whether it counts are decided once,
when the line is made; a tax withheld on one row counts at that row's line's rate. In `GET /dividends`,
`match_lines` of an item are the lines of its shares (empty for a TW row); `broker_only_lines` of the answer are
the lines with no share on them, all of them whatever the filters and the page. Rows of the list alike in the sort
column follow by what they show (ex-date, symbol, market, currency, amount, source), their ids last.

Totals: the summary adds the counted lines dated up to today and shows cents. `total_dividends` of a snapshot row
is the same sum up to the row's day, unrounded, rounded once to the four decimals of the column; the daily snapshot
and the replay add up the same flows and round them the same way, so they store the same figure.

Stored snapshot rows: a Firstrade import that writes anything (a trade too: it changes who held a symbol before an
ex-date) or fills a symbol reads what is counted before and after, moves `total_dividends` of the stored rows by
the change, and names the first changed day in `import_check.snapshot_dividends_from`. A row that held the figure a
replay writes holds it afterwards, and so does a row dated from the first changed day on that held it in cents (as
the daily snapshot stored it before this rule); a row that was off keeps being off by as much. A row is told by its
number alone, and rows dated before the first changed day are not read. After dividend rows were changed
any other way, or to set such a row right, use `python -m scripts.refresh_snapshot_dividends <YYYY-MM-DD>` (dry
run; `--apply` writes, `--list` prints every changed row). Only `total_dividends` is written.

## API auth (#117)

Bearer tokens with per-label scopes, from `shared_lib.token_auth` (installed in `app/main.py`; the configuration is
read per request and checked at startup, where a malformed one stops the service).

| Variable | Meaning |
|---|---|
| `PORTFOLIO_API_TOKENS` | `label:token` items, comma-separated. Unset or empty: no auth, every request passes. |
| `PORTFOLIO_TOKEN_SCOPES` | Required with tokens: `label=read,write; label=read`. `read` covers `GET`/`HEAD`, `write` every other method. Every label needs an entry and every entry a token. |
| `PORTFOLIO_DOCS_PUBLIC` | `true` keeps `/docs`, `/redoc` and `/openapi.json` open without a token. |

`GET`/`HEAD` `/health` and `/health/ready` are always open. Missing or unknown token: 401 `{"detail": "unauthorized"}`;
a known token without the method's scope: 403 `{"detail": "scope"}`. Tokens never appear in logs or errors; the
startup line names labels and scopes only.

Clients and their settings: the SPA (`PORTFOLIO_SPA_TOKEN`, baked in at build time by `frontend/set-env.js`), the
accounting API ledger feed (`PORTFOLIO_READ_TOKEN`), the statement worker's `flex` and `cathay` jobs
(`STATEMENT_PORTFOLIO_TOKEN_FILE`), the notifier (`portfolio_token_file` in its TOML), and scripts or agents
(`Authorization: Bearer <token>`). Turn auth on only after every client sends its token; clearing
`PORTFOLIO_API_TOKENS` and restarting turns it off again.

## Scheduler

In-process APScheduler (`BackgroundScheduler`, `Asia/Taipei`) boots on FastAPI startup when `SCHEDULER_ENABLED` is truthy. Phase 2 foreign-market jobs use `yfinance` for Yahoo Finance quote/FX snapshots; no Yahoo API key is required, but outbound network access to Yahoo Finance must be available.

| Job ID | Cron | Action |
|---|---|---|
| `tw_daily_prices` | `17:00 mon-fri` | `market_data_service.backfill_date(today, market="BOTH")` |
| `quote_refresh` | `*/15 9-13 mon-fri` (gated by `is_tw_market_session`) | refresh quotes for active holdings |
| `portfolio_snapshot` | `15:30 mon-fri` | write today's networth snapshot row |
| `fx_rate_refresh` | `17:00 daily` | fetch USD/TWD and GBP/TWD into `fx_rates` via yfinance |
| `foreign_price_refresh` | `17:30 daily` | refresh yfinance OHLC for open non-TW holdings |

Env toggle: `SCHEDULER_ENABLED=false` skips boot entirely (used in tests + CI).

## Structured logging

`structlog` emits one JSON object per record by default:

```
{"event": "scheduler.started", "level": "info", "logger": "app.services.scheduler", ...}
```

Switch the renderer for local dev:

```bash
LOG_FORMAT=console uvicorn app.main:app --port 8001
```

`LOG_FORMAT=json` (default) ships structured records to Loki via the OTel Collector; `LOG_FORMAT=console` prints human-readable lines. Stdlib `logging.getLogger(__name__)` callers are bridged automatically — no migration required.

## Day-trade detection

`is_day_trade` is auto-derived on `create_transaction` / `update_transaction` / `delete_transaction`. A buy + sell of the same symbol on the same TW calendar date flips both legs to `is_day_trade=true`, gated by `is_day_trade_eligible` (warrants + 牛熊證 rejected via per-row `instrument_type` snapshot or live `symbol_map` fallback).

## Corporate-action adjustments

`get_portfolio_summary` retroactively divides historical `quantity` × multiplies historical `price` by accumulated face-value-change factors so cost-basis math survives splits/reverse-splits without touching transaction rows. Backfill via `POST /corporate-actions/backfill?year=YYYY` (TWSE TWTB8U scraper).

## Networth backfill CLI

After deploying realized-PnL replay fixes, rebuild stale snapshot rows explicitly:

```bash
python -m app.services.networth_backfill_service --rebuild-all --dry-run
python -m app.services.networth_backfill_service --rebuild-all
```

Dry-run prints per-date realized-PnL diffs and does not write rows.

## Name-map refresh

Regenerate the bundled broker name map (used by CSV import to resolve Chinese names → tickers):

```bash
python scripts/refresh_name_to_symbol.py
```

Rewrites `app/data/name_to_symbol.json` by enumerating `twstock.codes` (TWSE listed + TPEx OTC + ETFs + ETNs + active warrants). Only prerequisite is an up-to-date `twstock` dependency.

## Post-import recalc optimization

Post-import networth recalculation derives the weekdays where the portfolio actually had exposure and limits both historical price fetches and snapshot replay to those active dates. A fully closed historical position no longer causes the service to walk every later weekday in the requested range. In recalc status, `dates_inactive` counts weekdays skipped because no symbol was held; it is separate from `dates_skipped`, which means a fetched date where both markets were empty (e.g. a holiday).

Snapshot replay keeps Phase 1 price fetches weekday-only, but forward-fills weekends and full-market holidays inside held intervals with the previous trading day's market value and cost so historical charts stay dense through long closures. When replay skips a date instead of writing a row, it also self-heals legacy stale snapshots matching `total_market_value = 0` and `total_cost > 0`; recalc status exposes the cleanup count as `stale_rows_deleted`.

## Broker cash accounts rollout

`broker_account` + `cash_transaction` ledger is gated behind `CASH_LEG_ENABLED` (default `false`). Cathay CSV imports and `create_transaction` / `update_transaction` / `delete_transaction` only emit cash legs when the flag is on. Rollout sequence:

1. **Deploy with flag off.** Migrations run idempotently; existing flows untouched. Use `GET /api/portfolio/accounts` to confirm the empty endpoint responds.
2. **Seed the Cathay account.** `POST /api/portfolio/accounts` with `{broker: "TW_CATHAY", currency: "TWD", opening_balance: "<seed>"}` then dry-run the backfill: `python -m app.services.cash_backfill_service --dry-run`. The dry run prints the per-source counts (`csv_import` from existing Cathay transactions/dividends, `auto_derive` from manual rows) without writing.
3. **Commit the backfill.** Re-run without `--dry-run`. Idempotency is enforced via `import_fingerprint` on both transactions and dividends, so reruns are safe.
4. **Flip the flag.** Set `CASH_LEG_ENABLED=true` in the service env and restart. New manual transactions and CSV imports now write linked cash rows.
5. **Onboard the rest.** Repeat step 2 for SinoPac / Firstrade / IB / Schwab accounts (one row per broker × currency). Phase 4 broker importers already emit `broker_cash_flows`; this rollout layer folds them into the unified `cash_transaction` ledger.

Frontend `/portfolio/accounts` page renders the resulting balances (native + TWD-converted), a typed cash transaction list with filters, a manual deposit/withdraw form, and a balance-over-time chart. The 合併同筆交易 toggle on the detail page collapses settle/fee/tax legs into a single row per trade (per-account `localStorage` persisted). Manual rows can be deleted with the trash icon — `auto_derive` and `csv_import` rows are locked.

## Ledger feed (R7 Phase 1)

Read-only routes the accounting service pulls (國泰 only; an unknown `broker` answers 404 `{"detail": "unknown_broker"}`):

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/portfolio/ledger-feed/settlements?broker=&settle_from=&settle_to=&from=&to=` | one row per trade day: `trade_date`, `settlement_date`, `date_source` (`statement` \| `legs`), `net_amount`, `legs_net`, `bookable` / `reason` (`margin_day`, `legs_disagree`), `items`, `fingerprint`; plus `bounds` and `complete`. `settle_*` bound the settlement axis, `from` / `to` the trade axis. |
| `GET` | `/api/portfolio/ledger-feed/valuation?broker=&as_of=` | `market_value`, `cash`, `total`, `priced_through`, `complete`, `missing` |
| `GET` | `/api/portfolio/ledger-feed/dividends?broker=&from=&to=` | confirmed receipts on the 國泰 TWD account with `receipt_date` in range: `id`, `symbol`, `receipt_date`, `amount` (net of 匯費 / 補充保費), `currency`, `fingerprint` (`dividend:<id>`); plus `complete` |

The daily statement import persists the statement's facts on `cathay_statement_day` (migration `e9settle`): `settlement_date`,
`net_amount` (應收付) and `cash_net` (淨收付). The feed prefers them (`date_source: "statement"`) and falls back to the cash legs.
`CASH_LEG_ENABLED=true` is a precondition: the feed reads `cash_transaction` legs, so with the flag off it carries none.
