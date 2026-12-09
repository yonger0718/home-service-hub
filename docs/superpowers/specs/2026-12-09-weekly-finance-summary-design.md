# Weekly digest: a finance summary above the to-do list — design

Extends `docs/superpowers/specs/2026-10-27-accounting-notifications-design.md` §6.1 (the weekly digest).

## Why

The Saturday digest (`python -m notify weekly`) lists only work to do: open reconciliation cases, late statements, skipped auto-pays, broker statement status and settings gaps. It says nothing about the money itself. On a clean week the whole message is one line, "✅ 本週沒有待處理".

The owner reads this message every week and also wants it to answer "how am I doing": how much went out, whether that is normal, whether budgets are on pace, what is about to be debited, and where net worth stands.

The ledger already serves all of this through read endpoints the notifier's token can call. The digest simply does not ask.

## Goal

The weekly message opens with a short finance summary, and the existing to-do sections follow it unchanged.

Principles the owner agreed to on 2026-12-09:

1. Status first, to-dos second.
2. Every number carries a comparison (against the 4-week average, the budget pace, or the last report).
3. Only exceptions are listed. Categories and budgets that behave normally are not printed one by one.
4. One forward-looking line: what leaves the accounts in the next 7 days.
5. The summary says how far it can be trusted (open cases, missing rates, accounts without a value).

Non-goals:

- No change to the daily reminder, the terms check, the SPA or any server endpoint.
- No text written by a language model. Every line is computed and deterministic.
- No investment detail (holdings, realized P&L). Net worth is one line.
- No charts or attachments.

Anti-goals:

- A wall of numbers. The summary is at most about 12 lines on an ordinary week.
- Numbers that disagree with the SPA's reports page. The summary reads the same endpoints, so the same inclusion rules apply.
- A summary failure that hides the to-do list. The to-do sections must be sent even when the summary cannot be built.

## Approaches

- **A (chosen): the notifier composes the summary from existing read endpoints.** A new pure builder beside `digest.py`, a few more reads in the weekly fetch, a new block in `render_weekly`. No server change, no migration, the same token. Cost: the "what is unusual" rule lives in the notifier, so the SPA cannot show the same flags.
- **B: a new server endpoint (`GET /reports/weekly-digest`) that returns the finished summary.** One source for a future SPA card. Not chosen: there is no second reader today, and it roughly doubles the work (schema, service, scope tests, deploy of the service as well as the notifier). A can be moved behind an endpoint later without changing the message.
- **C: give the figures to Hermes and let it write a commentary.** Reads nicely, but costs a model run each week, is not repeatable, and can misstate a figure. Not chosen; it could be added on top of A later, with A's figures as its only input.

The owner asked to go straight to design on 2026-12-09, so A is the writer's pick, not a choice the owner made between the three.

## Design

### What the message looks like

Invented figures. The run is on Saturday 2026-12-12.

```
📋 帳務週報 2026-12-12
**本週** 12/05–12/11
支出 8,200 · 近 4 週平均 7,100（↑15%）· 收入 0
異常：娛樂 3,100（平常約 900）
**本月至今**
支出 21,400 · 收入 60,000 · 結餘 +38,600
預算：餐飲 62%（月進度 39%）⚠ · 其餘 3 項在進度內
**未來 7 天**
卡費 12,300（2 筆）· 排程 1 筆 15,000 · 扣款帳戶餘額足夠
**淨值** 1,234,000（較上次週報 +9,800）
ⓘ 含 4 筆未對帳
```

The existing blocks (對不上的交易 … 設定缺漏) follow. When there is nothing to do, the line "✅ 本週沒有待處理 · 最近一次每日檢查 …" still follows the summary.

All amounts are in the main currency, formatted with the existing `fmt_amount`.

### Windows

`today` is the run's as-of day (`--as-of` or the Taipei date).

- **This week** `W` = `today − 7 … today − 1` (7 full days; on the Saturday run that is Saturday to Friday).
- **Baseline** `B` = `today − 35 … today − 8` (the 28 days before `W`). The "4-week average" is the `B` total divided by 4.
- **Month to date** = the calendar month of `today − 1`, so a run on the 1st still reports the month that just ended.

`W` and `B` are read with `GET /reports/breakdown` (`group_by` = the top-level category dimension), not with `/reports/trend`: trend's week buckets start on Monday and would not line up with a Saturday run.

### Lines

1. **本週.** Expense total of `W`, the 4-week average and the change in percent, income total of `W`. The percent is omitted when the average is 0.
2. **異常.** A top-level category is unusual when its `W` expense is at least 1.5 times its 4-week average **and** the excess is at least `weekly_anomaly_min` (default 500). A category with no baseline is unusual when its `W` expense alone is at least `weekly_anomaly_min`. At most 3 are listed, largest excess first. The line is omitted when none qualifies.
3. **本月至今.** Expense, income and net from `GET /entries/summary?month=`.
4. **預算.** From `GET /reports/budgets/status?month=`. A budget is listed when it is `over`, or when `ratio` exceeds `time_progress` by more than `weekly_budget_lead` (default 0.10). The rest are counted ("其餘 N 項在進度內"). The line is omitted when there are no budgets.
5. **未來 7 天.** Card debits whose debit day falls in `today … today + 6` and that are not yet paid: count and total, taken from the same `DebitItem`s the daily reminder builds (`build_daily` over the weekly snapshot, which already contains everything the daily one reads). Scheduled instances from `snap.pending` due in the same 7 days: count and total. Then one of: "扣款帳戶餘額足夠", or "⚠ {帳戶} 不足 {差額}" for each source whose balance minus the debits charged to it in these 7 days is below `min_buffer`. A source with no known balance (`balance: null`) is named as "餘額未知", not judged.
6. **淨值.** The sum of `balance_main` over accounts with `include_in_total` (already in the snapshot). The change is against the figure saved in the state file at the last weekly **send**; the first run and a `--dry-run` without a saved figure print no change.
7. **ⓘ trust line.** Printed only when something applies: the number of open cases ("含 N 筆未對帳"), currencies reported in `missing_rates` ("缺匯率 XXX"), and accounts left out of net worth because `balance_main` is null ("淨值不含 N 個帳戶").

### Code shape

- `notify/api.py`: three reads on `ReadClient` (`breakdown`, `month_summary`, `budget_status`) and a `fetch_finance(client, today)` that returns a small frozen `FinanceSnapshot`. It is separate from `_fetch` so its failure is separate.
- `notify/finance.py` (new): `FinanceReport` and its line types, and the pure `build_finance(fin, snap, cfg, *, last_net_worth, open_cases)`. No I/O. The 7-day debits come from a new `debits.upcoming(snap, cfg)`, which reuses the daily reminder's per-card items without its lead-day window.
- `notify/digest.py`: `WeeklyReport` gains `finance: FinanceReport | None` and `finance_error: bool`.
- `notify/render.py`: `render_weekly` puts the finance block right after the header. With `finance_error` it prints one line, "財務摘要這次無法產生", and continues.
- `notify/cli.py`: the weekly branch calls `fetch_finance` inside its own `try` (`ApiError` only), in the manner of the 國泰 and 永豐期貨 steps. After a successful send it stores the net worth figure.
- `notify/state.py`: one optional field, `last_weekly_net_worth`. A state file without it loads as `None`.
- `notify/config.py` and the example TOML: `weekly_finance` (bool, default `true`), `weekly_anomaly_min` (default 500), `weekly_budget_lead` (default 0.10).

### Failure

- Any `ApiError` from the finance reads, or a response the builder cannot use (a missing key, a value that is not a number): the summary is replaced by the one-line notice, the to-do sections are sent, the exit code stays 0. The state's net worth figure is left as it was.
- `weekly_finance = false`: no finance reads at all; the message is exactly today's.

### Tests

- `tests/notify/test_finance.py`: the builder alone — the windows on a Saturday and on the 1st of a month, the anomaly rule at both thresholds and with no baseline, the cap of 3, budgets on pace / ahead / over / none, the 7-day sum with a shortfall and with an unknown balance, net worth with and without a saved figure, each part of the trust line.
- `tests/notify/test_render.py` and the golden file: the block's place and text; the error notice; the clean-week line after the summary.
- `tests/notify/test_notify_api.py`: the three reads and their parameters.
- `tests/notify/test_cli.py`: a failing finance read still sends the to-do digest; `weekly_finance = false` makes no finance request; the net worth figure is saved only on `--send`.
- `tests/notify/test_state.py`: the new field round-trips; an old file loads.

All examples in tests and docs use invented figures and names.

## Calls made by the writer

The owner agreed to the direction and the sketch. These details were not discussed and are the writer's:

- The week is the last 7 full days, not Monday to Sunday.
- The thresholds: 1.5 times and 500 for categories, 10 points for budgets, at most 3 categories.
- Net worth change is measured against the last sent report (state file), not recomputed for a past date. A past valuation of an investment account is not reliable to ask for.
- Scheduled instances are included in the 7-day line.
- The summary is on by default.

## Left to the builder

- The exact name of the top-level category dimension and of the totals fields in `BreakdownOut`.
- The shape of a pending instance's amount (single or per currency) and its conversion; if it cannot be converted with data already read, print the count only.
- Whether `build_daily` can be reused as is for the 7-day items or needs a small extraction, since its `in_window` is tied to `lead_business_days`.
