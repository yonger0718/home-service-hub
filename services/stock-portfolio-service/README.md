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
old close does not withhold it. The row is judged from the live summary, the `valuation_incomplete` flag of its
history point from the stored closes: a TW holding with a quote and no stored close yet is in the row's value and
rate, and the point is marked until its close is stored.

A row of a day with an unpriced holding is too low, so figures built on it are withheld: `GET /summary` leaves a
window's `portfolio_xirr_<window>` null and names it in `portfolio_xirr_incomplete` when its opening row is such a
row, and every history point carries `valuation_incomplete` and `unpriced` (computed when read, not stored) so the
dashboard can show 「—」 for 區間損益. On the dashboard each of the two is 「—」 with a 資料不完整 button that opens the
reason inside its card (an expandable note, not a tooltip); 區間損益 is also withheld when the summary lists the
window of the selected range. Nothing is repaired by this: the values are returned as stored.

A portfolio window (`portfolio_xirr_1m`, `_3m`, `_1y`, `_ytd`) opens with the latest snapshot row on or before its
first day, at most 7 days back. The row is an end-of-day figure: its market value is put in on the row's own day and
the flows of the window are the trades and dividends dated after that day, up to today. A trade on the row's day is
in the row and is not added again; a trade between an older row and the first day is a flow (#608). A holding's own
window opens with the quantity held before the first day at that day's close, so there the first day's trades are
flows.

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
(what it stands for, in `currency`; added to a total only when `counted`), `fx_rate_to_twd` (the exchange rate the
line carries; null for a TWD line or a line without a rate), `amount_twd` (the TWD amount from
`dividend_match_service.twd(line)`, quantised to cents with `ROUND_HALF_UP`, or null when `rate_source` is `none`),
`broker_currency` (the currency token of the broker row whose `gross` / `tax` / `net` the line shows, or null on a
share line without a broker row; on a `GBp` estimate matched by a `GBP` row, `currency` stays `GBp` and
`broker_currency` is `GBP`), `dividend_id`, `ex_date`, `estimate` (the share), `cash_flow_id`, `paid_date`, `gross`,
`tax`, `net`, `tax_row_ids`. `rate_source` is `broker` (the broker row's own rate), `estimate` (the estimate's: a
share, or a pair whose broker row has no rate), `dividend_row` (a tax standing by itself without a rate: the highest
rate of the counted dividend rows beside it) or `none`; a line with `none` is listed and never counted, by any
reader. The rate of a line and whether it counts are decided once, when the line is made; a tax withheld on one row
counts at that row's line's rate. In `GET /dividends`, `match_lines` of an item are the lines of its shares (empty
for a TW row); `broker_only_lines` of the answer are the lines with no share on them, all of them whatever the
filters and the page. Rows of the list alike in the sort column follow by what they show (ex-date, symbol, market,
currency, amount, source), their ids last.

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

## Remark beside the lifetime XIRR

`PORTFOLIO_LIFETIME_XIRR_NOTE` is an optional sentence of the owner's about the lifetime figure, for example that
some opening positions were booked at cost on a later day than they were bought. `GET /summary` answers it as
`portfolio_xirr_note` (a string, or null when the setting is unset, empty or blank) and the dashboard shows it
behind a 註記 button on the XIRR card while the range of the lifetime figure (5Y) is selected. The service reads
nothing into the text and changes no figure because of it.

- One line: every run of white space, line breaks included, becomes one space; the ends are trimmed.
- At most 200 characters. A longer value is cut to 200, the last of them an ellipsis.
- Plain text. The page prints it as text; markup in it is shown, not run.
- The sentence is written on the host (the service's `.env`, in double quotes) and is not kept in this repository.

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

## Historical closes for foreign holdings (`fill-history-closes`)

The daily refresh stores the latest close of what is held today. A day in the past on which the ledger held a US or LSE symbol and `price_history` has no row has no value in a snapshot replay. This command fills those days for every US/LSE symbol the ledger ever held. Taiwan symbols are not its business; Taiwan warrants have a command of their own (`fill-warrant-closes`, below).

```bash
python -m app.cli.broker_sync fill-history-closes --dry-run     # prints the table, writes nothing
python -m app.cli.broker_sync fill-history-closes               # writes, prints the same table with a `written` column
python -m app.cli.broker_sync fill-history-closes --only US:VT --skip LSE:VWRA --pause 3
```

Order of work: back the database up, run the dry run and read its table, run the fill, then start the snapshot replay yourself (`POST /api/portfolio/history/backfill-networth`; the command prints the earliest day it wrote and never starts a replay). The exit code is non-zero only when the command itself fails, not when symbols are listed.

**Which days.** Days on which the ledger held the symbol at the close (every broker together, counted as the replay counts: split-adjusted rows, shorts left out), that have no `price_history` row, up to the last US market day before the current day in New York (LSE: before the current day in UTC and in London, whichever is earlier). US days come from the market calendar in `us_market_calendar.py`. LSE, and a US holding in a year that calendar does not cover, take the days the source has a bar for; the "no close" count is then an upper bound and is printed as `<=N`.

**Which value.** The history source is yfinance, asked per symbol with `Ticker.history(period=..., interval="1d", auto_adjust=False, actions=True)`. The column read is **`Close`**: the close restated for later splits and **not adjusted for dividends**. `Adj Close` is never read. The `Stock Splits` column of the same answer gives the splits.

**Splits.** The stored value has to be on the share basis the replay counts that day in. For a day `d`:

```
stored close(d) = Close(d) × S(d) ÷ F(d)
S(d) = product of the source's split ratios dated after d            (takes the restatement back)
F(d) = product of the corporate_actions ratios with effective_date > d   (the factor the replay applies to a trade of day d)
```

A split the ledger knows nothing about (the broker booked it as shares, or the holding was sold before it) is in `S` only: the stored close is the price quoted on the day. A split recorded in `corporate_actions` is in both and cancels, so it is not undone twice: the replay reads the earlier trades at the new share count, and the earlier closes stay at the new share count too. Example with invented numbers: the source lists a 3-for-1 split on 10 September and shows 30.50 for 9 September; a holding of 4 shares bought at 90 with no recorded action gets 91.50 stored for 9 September; with the split recorded (ratio 3) the replay counts 12 shares at 30 and 30.50 is stored.

**Checks before a symbol is written.** A symbol is written whole or not at all.

- **Every** ledger trade of the symbol (all brokers, long and short rows, at the price the replay reads) is compared with the close of its day: the stored close when there is one, else the source's close on the ledger's basis **before it is rounded** to the four places it is stored at. Close ÷ trade price has to be within 0.8–1.25, both ends included. One trade outside it and nothing is written for the symbol (`out of range`, with the count and the lowest and highest ratio).
- Every trade means every trade. A trade that cannot be compared stops the symbol's rows too (`unverifiable`, with the count, the day of the first such trade and why): `no price` (the price is not above zero), `no close that day` (no stored close and no bar of the source for the trade's day, for example a trade dated on a day the market was closed), `another currency` (than the close; `GBp` against `GBP` is compared: pence and pounds).
- The one kind of ledger row that is not a trade: `adjustment_kind IS NOT NULL`. The table allows one kind, `rounding_residue`, the bookkeeping row at price 0 that closes a remainder of share dust; every importer already reads it as "an adjustment is no trade". Such rows count for the held days as in the replay, are left out of `trades`, and the output says how many there are and for which symbols. A row without a kind is a trade whatever its price: at price 0 it stops the symbol.
- `split date differs`: `corporate_actions` has an action for the symbol and the source lists a split of the same ratio (the same at the eight places the table keeps a ratio at) one to five calendar days away from it, not on the same day. The two are one event with two dates, the days between them would be stored a whole ratio off, and the trade check cannot see that (the trade's price is on the same wrong basis). Nothing is written; both dates are listed. Correct the recorded action, or leave the symbol out with `--skip`. An action with no such split near it, and a split with no action, are what the `S ÷ F` rule is for.
- After the insert, inside the same transaction, the rows the table really holds for the trade days and for the days just written are read back. `ON CONFLICT DO NOTHING` keeps a row someone else stored in the meantime; if such a row changes the result of the checks, the symbol is rolled back and listed, and nothing of this run stays for it. Which rows are this run's is what the insert reports, not a comparison of values: a row of someone else's with the same rounded close is theirs. Do not run the command while another writer of `price_history` is active (the daily close jobs): a close that another transaction commits on a trade day this run writes no row for, after the read-back and before the commit, is not seen.
- A symbol the source does not know is listed as `not found`. No price is derived from the trades.
- `failed (reason)`: the request failed twice (the reason is the class of the error), the answer could not be read one way only (a split date or a bar date that is there twice, a split ratio that is no finite number above zero, a NaN included: a ratio is never multiplied twice and never skipped), or an error stopped this symbol at any other step. With the service's own source the fetch function refuses such an answer itself, so the reason printed is its error class, `AmbiguousHistory`, not the specific one; `duplicate split date`, `duplicate bar date` and `bad split ratio` are printed when the same check stops an answer further in. The symbol is rolled back, the next one is done. Run the command again for those.
- A symbol with nothing to write is refused nothing: it is `nothing to write`, whatever could not be compared. It is not asked for either, unless its stored closes show a move above 30 % (then the source's splits are fetched for the note on that move).

A value of the source that is not a finite number (NaN, an infinity) is a missing value: a bar without a finite close above zero is a day without a close. A bar stamped with a time zone is read on the exchange's own day (US: New York, LSE: London).

**The table.** One row per symbol: `symbol`, `market`, `held` (range), `to write`, `found`, `no close`, `trades`, `compared`, `not compared`, `bad` (compared and out of range), `ratio` (lowest..highest), `splits` (dates on which a split of the source was taken back), `max 1-day`, `verdict`, and in a real run `written`. `-` under `not compared` and `splits` means the source was not asked for that symbol: its trades were set against the stored closes only. A symbol with nothing to write is not asked, unless its stored closes show a move above 30 %; then it is asked and shows counts. Verdicts: `write`, `nothing to write`, `out of range`, `unverifiable`, `split date differs`, `not found`, `failed (reason)`.

`max 1-day` is the largest move between two consecutive closes of one holding, in percent of the earlier close, **on the closes as they are stored after the run**: the rows that were there and the rows this run writes (a dry run: would write). Rows of a symbol that is refused are not written and do not count; neither does a row that lost to one stored in the meantime (the stored one counts). Pence and pounds are brought to one unit first; closes of two separate holdings are not compared. Every symbol with a move above 30 % (tested before rounding) is listed with the two dates, and with the share-basis change that falls between them when there is one: a split undone wrongly, and a holding kept through a split that `corporate_actions` does not record, both show up there. Such a symbol is still written when its trades pass the checks; leave it out with `--skip MARKET:SYMBOL` until it is understood. The table goes to the terminal only; the log line `broker_sync.ledger_closes_filled` carries counts, no symbol and no price.

Add-only and safe to run again: a row that exists is never changed (whatever its source), each symbol is committed by itself, and a second run writes only what is still missing. A run that stops half way keeps the symbols it finished; the replay then has to start from the earliest day of **all** the runs, and a run only prints its own. Rows are written with `source = 'yfinance'`, like the daily refresh. The volume is brought to the day's share count as well (`÷ S × F`).

## Historical closes for Taiwan warrants (`fill-warrant-closes`)

The daily price job stores every listed security except the warrants (`MI_INDEX` with `type=ALLBUT0999`), so a warrant the ledger held has no close for its held days and a snapshot replay leaves it out of those days' value. This command fills those days from the exchange's own daily report of the warrant categories.

```bash
python -m app.cli.broker_sync fill-warrant-closes --dry-run     # asks the reports, prints the table, writes nothing
python -m app.cli.broker_sync fill-warrant-closes               # writes, prints the same table with a `written` column
python -m app.cli.broker_sync fill-warrant-closes --only 039901 --skip 039902 --pause 5 --max-requests 200
python -m app.cli.broker_sync fill-warrant-closes --dry-run --cache-dir ~/warrant-answers   # keeps the answers
python -m app.cli.broker_sync fill-warrant-closes --cache-dir ~/warrant-answers             # reads them, asks nothing twice
```

Order of work as for `fill-history-closes`: back the database up, run the dry run and read its table, run the fill, start the snapshot replay yourself. A dry run asks the exchange for the same reports as the real run (what would be written is only known from them). Progress goes to stderr (`asked 20 of 350 report(s)`). Do not run it while another writer of `price_history` is active.

**How long.** An answer is the whole market of one category for one day: the call report of a trading day is about 4 MB and some 26,000 rows, and the exchange took up to about 20 seconds to send one when this was written (the request gives up after 120). With the pause that is up to some 25 seconds a report, so 350 reports are two hours or more, not minutes. The number of reports is the number of held days times the categories asked; `--max-requests` (default 800) stops a run that would ask for more before the first request, and `--only`/`--skip` cut it down.

**Keeping the answers (`--cache-dir DIR`).** Without the option nothing is kept and the real run asks for everything the dry run already asked. With it, each answer is saved in `DIR` as it came, one file per day and category (`MI_INDEX_YYYYMMDD_0999.json`, `…_0999P.json`), after the strict reader accepted it; a run that finds the file reads it instead of asking. Give the same `DIR` to the dry run and to the real run: the real run then judges exactly the answers whose table you read, and the exchange is asked once instead of twice. The table and the verdicts are the same either way; one more line says where the answers came from (`answers: 350 from the cache, 0 fetched (DIR)`), and the command the dry run prints for the real run carries the option.

- A saved answer goes through the same strict reader on every run. One that does not pass (cut short, edited, for another day) is refused: its day shows as `failed (… saved answer: <reason>)`, and it is **not** asked for again by itself. Remove the file, or run with `--refresh`.
- `--refresh` reads no saved answer: every report is asked for and the saved file replaced. Use it when the exchange has corrected a day.
- An answer without rows (a day the market did not trade) is saved like any other. A report that failed is not saved; the next run asks for it again. So when the line of the real run shows anything fetched, that run judged answers the dry run did not see: read its table too.
- The files are whole-market public data and say nothing of what the ledger holds. The directory does show which days were asked for, so it is kept to its owner: created with mode 700 when missing; refused (exit 2, nothing asked) when it is a link, belongs to another user, or the group or others can reach it; files are written with mode 600 under a temporary name and renamed into place. There is no default directory. Keep it out of the repository; delete it when the fill is done (a year of both categories is over a gigabyte).
- The saved answers are as old as the day they were asked. That is the point between a dry run and its real run; do not keep a directory for months and expect a later correction of the exchange to show.

**Which symbols.** TW symbols of the ledger that are warrants: a code of a warrant listed on the Taiwan Stock Exchange (six characters, `03`–`08`, a digit or a letter last), a warrant's name used as the symbol (it contains `購` or `售`), or a symbol with a ledger row whose `instrument_type` says warrant. A symbol named with `--only` is taken whatever it looks like. Not asked for, and listed as `not found (reason)`: a code of the Taipei Exchange (`70`–`73`; `other exchange`) and a bull or bear contract (`牛`/`熊` in the name; `bull/bear contract`): their reports are other ones.

**Which days.** Days on which the ledger held the warrant at the close (counted as the replay counts), weekdays, without a `price_history` row, up to the day before the current day in Taipei. A day the report comes back without a single row is a day the market did not trade and is owed nothing.

**Which report, which value.** `https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&date=YYYYMMDD&type=0999` is the day's closing report of the call warrants, `type=0999P` of the put warrants (bull and bear contracts are in neither). One request per day and category, shared by every warrant held that day, `--pause` seconds apart (default 3); a request that fails is made once more. A name with `購` asks the call report, with `售` the put report; a code of digits is a call; a code ending in a letter asks both (the letters do not say which over the years). The column read is **`收盤價`**, the day's closing price as printed; with it `開盤價`, `最高價`, `最低價`, `成交股數`, `成交金額`. Nothing is derived from the bid and ask columns. Of a report only the rows of the held warrants are kept.

**How a warrant is matched.** On each day's report: by `證券代號` when the ledger's symbol is a code, by `證券名稱` when it is a name (compared after NFKC folding, without white space). The row is stored under the ledger's symbol and the ledger is not changed. Codes and names are given out again after a warrant expires, so one ledger symbol has to be one (code, name) pair on every day it is found, and may not be in both categories on one day: otherwise `identity differs`, nothing written.

**Checks before a symbol is written.** A symbol is written whole or not at all.

- **Every** ledger trade of the symbol (long and short rows) is set against the report of its day. A trade made on the exchange lies within that day's `最低價`..`最高價`, both ends included: that is the test, and it is exact, so no margin is added. One trade outside it and nothing is written for the symbol (`out of range`, with the days of those trades): the row is another warrant's, or the trade is dated on another day. The foreign command's 0.8–1.25 of the close would refuse ordinary warrant days (a warrant moves with a multiple of its underlying) and would pass a wrong row that happens to be near; low..high does neither. A row of a report always carries both ends (the reader refuses a report in which a row has a close and not both, see below), so a trade of a day taken from a report is never judged by a ratio. Only where the day's row is one stored before by someone else with **neither** a low nor a high, close ÷ trade price has to be within 0.5–2 (`WARRANT_RATIO_LOW`, `WARRANT_RATIO_HIGH`); a stored row with one end only is set against nothing (`unverifiable`, `half a low..high that day`).
- A trade that cannot be set against anything stops the symbol's rows too (`unverifiable`, with the count, the day of the first such trade and why): `no price`, `not listed that day`, `no close that day` (listed, no trade), `market closed that day`, `another currency`, `half a low..high that day`. Adjustment rows (`adjustment_kind IS NOT NULL`) are no trades, as in `fill-history-closes`.
- A day the report lists the warrant without a trade has no close: it is counted under `no close` and gets no row. The replay carries the last close forward for such a day and says so. A held day the report does not list the warrant on is counted under `not listed` and gets no row either.
- A warrant no report lists on any asked day is `not found`. It stays without a price: no close is derived from the trades, and the history keeps marking those days incomplete.
- A report that cannot be had or read after the second try makes every symbol that needs that day `failed (N day(s) without a usable report, first DAY: reason)`; nothing is written for them, the others are done. The reader is strict (`twse_warrant_report.py`): `stat` has to be `OK`, `date` and `type` the ones asked for, exactly one table with the report's columns, its title the day in the ROC calendar and the category, every row as long as the header, no code or name twice, every price cell a number or dashes, a row with a close has its low and its high with the close (and the open) between them, a row without a close has no price at all, and a report with rows has to have at least 100. An empty report is not believed for a day the other category's report has rows for, or for which `price_history` holds an exchange's whole daily report.
- After the insert, inside the same transaction, the rows the table holds for the trade days and for the days just written are read back, as in `fill-history-closes`: a close someone else stored during the run is kept, is what the trade of its day is then checked against, and a symbol that no longer passes is rolled back.
- More reports than `--max-requests` (default 800) and nothing is asked: the error names the symbols that need the most days. A warrant the ledger never sold is held on every day since and asks for every one of them; leave it out with `--skip`.

**The table.** One row per symbol: `symbol`, `held` (range), `to write`, `found`, `no close`, `not listed`, `trades`, `compared`, `not compared`, `bad`, `ratio` (lowest..highest close ÷ trade price, for a look), `max 1-day`, `verdict`, and in a real run `written`. `-` under `found`, `no close` and `not listed` means no report was asked for that symbol. Verdicts: `write`, `nothing to write`, `out of range`, `unverifiable`, `identity differs`, `not found`, `not found (reason)`, `failed (reason)`. Below the table: the code and name each symbol was matched to, and every symbol with a move above 30 % between two consecutive closes of one holding (usual for a warrant; listed for a look, not refused). The table goes to the terminal only; the log line `broker_sync.warrant_closes_filled` carries counts, no symbol and no price.

Add-only and safe to run again: a row that exists is never changed, each symbol is committed by itself, and a second run asks only for what is still missing. Rows are written with `source = 'TWSE-warrant'`, not `TWSE`: that source tells the price backfill that the whole-market report of a date is stored.

## Name-map refresh

Regenerate the bundled broker name map (used by CSV import to resolve Chinese names → tickers):

```bash
python scripts/refresh_name_to_symbol.py
```

Rewrites `app/data/name_to_symbol.json` by enumerating `twstock.codes` (TWSE listed + TPEx OTC + ETFs + ETNs + active warrants). Only prerequisite is an up-to-date `twstock` dependency.

## Post-import recalc optimization

Post-import networth recalculation derives the weekdays where the portfolio actually had exposure and limits both historical price fetches and snapshot replay to those active dates. A fully closed historical position no longer causes the service to walk every later weekday in the requested range. In recalc status, `dates_inactive` counts weekdays skipped because no symbol was held; it is separate from `dates_skipped`, which means a fetched date where both markets were empty (e.g. a holiday).

Snapshot replay keeps Phase 1 price fetches weekday-only, but forward-fills weekends and full-market holidays inside held intervals with the previous trading day's market value and cost so historical charts stay dense through long closures. When replay skips a date instead of writing a row, it also self-heals legacy stale snapshots matching `total_market_value = 0` and `total_cost > 0`; recalc status exposes the cleanup count as `stale_rows_deleted`.

Manual write routes (`POST`/`PUT`/`DELETE /transactions`, `POST`/`PUT`/`DELETE /dividends`, `POST /dividends/{id}/confirm-receipt`, `PATCH /dividends/{id}/deductions`, and `POST /broker-cash-flows`) schedule the same post-import chain from the earliest affected day (the earlier of old and new date on updates; no-op edits that change nothing snapshots read schedule nothing), sharing the same lock and `GET /imports/recalc/status` endpoint. Requests arriving while a chain is running are merged only when they end on the same day (earliest start date for snapshot replay, and each symbol reconciled from the earliest day of the requests that named it); requests with different end days run one after another, earliest end first. `POST /imports/recalc` returns `"pending": true` when a chain is already running (so the request waits) and `"pending": false` when idle. Every write commits first and still succeeds if scheduling fails; its body schema is unchanged and it reports scheduling via two response headers:

- `X-Recalc-Scheduled`: `true` (chain scheduled), `pending` (merged into the pending follow-up slot while a chain runs), or `false` (disabled, no-op write, or scheduling error).
- `X-Recalc-From`: `YYYY-MM-DD`, the earliest day the scheduled or pending chain replays from (omitted when `X-Recalc-Scheduled` is `false`).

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
