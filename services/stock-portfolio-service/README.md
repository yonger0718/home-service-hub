# Stock Portfolio Service

FastAPI service for a Taiwan-equities portfolio with broker CSV imports, on-demand TWSE/TPEx pricing, ex-dividend tracking, day-trade detection, corporate-action adjustments, and a daily net-worth time series.

## Endpoints

All routes are prefixed `/api/portfolio` (Angular dev proxies `/api/portfolio` here).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/transactions`, `/dividends`, `/summary`, `/holdings`, `/realized-pnl` | core portfolio reads |
| `POST` | `/imports/transactions`, `/imports/dividends` | CSV upload (multipart, `dry_run=true` previews) |
| `POST` | `/imports/batches` | keep a Firstrade CSV as a waiting batch with its preview (multipart `file`) |
| `GET`  | `/imports/batches?state=`, `/imports/batches/summary`, `/imports/batches/{id}` | batches; counts of the waiting ones with the last folder run and the mail reminder; one batch with its rows |
| `POST` | `/imports/batches/folder-runs` | the folder job reports a run: `result`, `error_kind`, counts of files; the newest 200 are kept |
| `PUT`  | `/imports/batches/mail-days` | days of the broker's trade mails (body `{days: ["YYYY-MM-DD", …]}` and nothing else) |
| `POST` | `/imports/batches/{id}/reject`, `/imports/batches/{id}/confirm` | close a batch; write its new rows (body `{file_sha256, preview_digest}`, scope `confirm`) |
| `POST` | `/imports/recalc`, `/imports/refresh-quotes`, `/imports/verify-symbol` | post-import reconciliation |
| `GET`  | `/imports/recalc/status` | recalc progress |
| `POST` | `/imports/cathay-statement/days/{date}/ack`, `/imports/sinopac-futures-statement/days/{key}/ack?status=` | 已處理: 200 with an `undo_token` |
| `POST` | `…/ack/undo` (same paths; body `{undo_token}`) | 復原: clears that ack while the row is unchanged, else 409 `changed` |
| `GET`  | `/futures/summary?as_of=` | 永豐期貨 card data, incl. `prev_trading_day` (latest TW close before `as_of`) |
| `GET`  | `/ex-dividends/upcoming` | TWT48U upcoming cash dividend feed |
| `GET`  | `/dividend-events?year=YYYY` | merged TWSE TWT48U + TWT49U + TPEx OTC dividend rows |
| `GET`  | `/price-history?symbol=&from=&to=` | per-symbol daily OHLC |
| `POST` | `/price-history/backfill?date=YYYY-MM-DD&market=TWSE\|TPEX\|BOTH` | one-day market backfill |
| `GET`  | `/history?from=&to=&interval=day\|week\|month` | networth time series |
| `POST` | `/history/snapshot`, `/history/backfill-networth` | snapshot management |
| `GET`  | `/corporate-actions?symbol=&from=&to=` | face-value-change rows |
| `POST` | `/corporate-actions/backfill?year=YYYY` | scrape TWSE TWTB8U and persist for one year |
| `GET`  | `/symbol-map`, `POST` `/symbol-map/refresh`, `POST` `/symbol-map/backfill` | name→ticker map |

## API auth (#117)

Bearer tokens with per-label scopes, from `shared_lib.token_auth` (installed in `app/main.py`; the configuration is
read per request and checked at startup, where a malformed one stops the service).

| Variable | Meaning |
|---|---|
| `PORTFOLIO_API_TOKENS` | `label:token` items, comma-separated. Unset or empty: no auth, every request passes. |
| `PORTFOLIO_TOKEN_SCOPES` | Required with tokens: `label=read,write; label=read`. `read` covers `GET`/`HEAD`, `write` every other method. `confirm` is asked for by the route that confirms an import batch, on top of `write`. Every label needs an entry and every entry a token. |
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
| `import_batch_retention` | `03:30 daily` | remove the files of import batches closed more than `IMPORT_BATCH_FILE_RETENTION_DAYS` days ago (default 30) |

Env toggle: `SCHEDULER_ENABLED=false` skips boot entirely (used in tests + CI).

## Firstrade import batches

A posted file waits with its preview until the owner confirms exactly that file and that preview. The confirmation
writes every new row in one transaction or none, and starts nothing: it names the closes that are missing and the day
to recalculate from. Rows of the two most recent US market days are held for a later file.

The folder job (`python -m worker firstrade-batches` in the accounting service) posts files and reports its runs; it
cannot confirm. `mail_reminder` in the summary counts the trade mail days that no waiting or confirmed batch covers, that
are later than the broker's latest trade in the ledger, and after which three US market days have ended. A day older than
60 days is dropped.

```bash
python -m app.cli.import_batches preview <file.csv>
python -m app.cli.import_batches list | show <id> | reject <id>
python -m app.cli.import_batches confirm <id> --file-sha256 <value> --preview-digest <value>
python -m app.cli.import_batches undo <id> [--confirm <value>]    # only here; no route undoes a batch
```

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
