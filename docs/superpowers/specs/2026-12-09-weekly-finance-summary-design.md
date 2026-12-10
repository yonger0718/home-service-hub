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
- Numbers that disagree with the SPA's reports page. Every spending and income figure is read from `GET /reports/breakdown`, so the report rules apply to all of them alike (entries of a project flagged `exclude_from_reports` are left out), and budgets follow the same rules. The ledger page's month card (`GET /entries/summary`) does not apply that rule and counts today's entries, so it can show a different month figure; the summary does not read it.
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
**本月至今**（至 12/11，不含排除專案）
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
- **Month to date** = the first day of the calendar month of `today − 1` through `today − 1`. It ends on the same day as `W`, and a run on the 1st reports the whole month that just ended.

All three windows are read with `GET /reports/breakdown` (`group_by=category`, the top-level category; `metric=expense`), not with `/reports/trend`: trend's week buckets start on Monday and would not line up with a Saturday run. The response's `totals` carry expense, income and net as positive magnitudes whatever the metric.

### Lines

1. **本週.** Expense total of `W`, the 4-week average and the change in percent, income total of `W`. The percent is omitted when the average is 0.
2. **異常.** A top-level category is unusual when its `W` expense is at least 1.5 times its 4-week average **and** the excess is at least `weekly_anomaly_min` (default 500). A category with no baseline is unusual when its `W` expense alone is at least `weekly_anomaly_min`. At most 3 are listed, largest excess first. The line is omitted when none qualifies. Categories are paired by the row `key`; the row without a category (`key` null, served with an empty label) is printed as 未分類.
3. **本月至今.** Expense, income and net from the `totals` of the month-to-date breakdown. The header always carries the note "（至 MM/DD，不含排除專案）" with the window's last day: the figures can differ from the ledger page's month card, which counts today and the excluded projects, and the owner asked on 2026-12-09 for the summary to say so.
4. **預算.** From `GET /reports/budgets/status?month=`. A budget is listed when it is `over`. A budget of scope `total` or `category` is also listed when `ratio` exceeds `time_progress` by more than `weekly_budget_lead` (default 0.10). A `project` budget is measured against the project's whole life, not the month, so it is listed only when `over`. The rest are counted ("其餘 N 項在進度內"). Percentages are rounded half up to an integer. The line is omitted when there are no budgets. `time_progress` is the server's own today, so a preview with a past `--as-of` shows today's pace.
5. **未來 7 天.** Three parts.
   - **卡費**: card bills whose debit day falls in `today … today + 6`: count and total. They are the daily reminder's per-card items (`debits.py`), read without its lead-day window. A card paid by auto-pay counts with its full statement total, because the job debits the full total whatever was paid by hand (notifications spec §5.1). A card paid by hand counts with what is still outstanding (total minus payments). A bill in another currency is counted and its amount is printed beside the total, not added to it.
   - **排程**: pending scheduled instances due in the same 7 days that take money out: a line with a negative amount, no `to_account_id` (a transfer between own accounts is not spending) and a kind other than `receivable` (money lent is not spending). Installment, repayment and loan interest lines count. Every such instance is counted; only main-currency lines are added to the total, so an instance in another currency adds to the count alone.
   - **Balance sentence**, about auto-pay source accounts only: "扣款帳戶餘額足夠", or "⚠ {帳戶} 不足 {差額}" for each source whose balance, minus the full totals of its auto-pay bills of these 7 days, minus every pending scheduled outflow on that account through `today + 6`, is below `min_buffer` — the daily reminder's projection over a 7-day horizon. A source with no known balance (`balance: null`) is named "餘額未知", not judged. Hand-paid bills are not part of it, so 不足 is not 卡費 plus 排程 minus a balance. A week with no auto-pay bill prints no balance sentence, also when it has hand-paid bills.
6. **淨值.** The sum of `balance_main`, as served and signed, over accounts with `include_in_total` (already in the snapshot). A valuation account whose value is `stale` but present is included like any other. The change is against the figure saved in the state file at the last weekly **send**; the first run and a `--dry-run` without a saved figure print no change.
7. **ⓘ trust line.** Printed only when something applies: the number of open cases ("含 N 筆未對帳"), currencies reported in `missing_rates` ("缺匯率 XXX"), and accounts left out of net worth because `balance_main` is null ("淨值不含 N 個帳戶").

### Code shape

- `notify/api.py`: two reads on `ReadClient` (`breakdown`, `budget_status`) and a `fetch_finance(client, today)` that returns a small frozen `FinanceSnapshot` (three breakdowns and the budget status). It is separate from `_fetch` so its failure is separate.
- `notify/finance.py` (new): `FinanceReport` and its line types, and the pure `build_finance(fin, snap, cfg, *, last_net_worth, open_cases)`. No I/O. The 7-day debits come from a new `debits.upcoming(snap, cfg)`, which reuses the daily reminder's per-card items without its lead-day window.
- `notify/digest.py`: `WeeklyReport` gains `finance: FinanceReport | None` and `finance_error: bool`.
- `notify/render.py`: `render_weekly` puts the finance block right after the header. With `finance_error` it prints one line, "財務摘要這次無法產生", and continues.
- `notify/cli.py`: the weekly branch fetches and builds the summary inside its own `try`, in the manner of the 國泰 and 永豐期貨 steps. After a successful send it stores the net worth figure.
- `notify/state.py`: one optional field, `last_weekly_net_worth`. A state file without the key, or with it `null`, loads as `None` and keeps everything else it holds.
- `notify/config.py` and the example TOML: `weekly_finance` (bool, default `true`), `weekly_anomaly_min` (default 500), `weekly_budget_lead` (default 0.10).

### Failure

- Any `ApiError` from the finance reads, a response the builder cannot use (a missing key, a value that is not a number), or a debit day past the calendar's last known day (`CalendarExhausted`, which fails a whole daily run): the summary is replaced by the one-line notice, the to-do sections are sent, the exit code stays 0. The state's net worth figure is left as it was.
- `weekly_finance = false`: no finance reads at all; the message is exactly today's.

### Tests

- `tests/notify/test_finance.py`: the builder alone — the windows on a Saturday and on the 1st of a month, the anomaly rule at both thresholds and with no baseline, the cap of 3, budgets on pace / ahead / over / none, the 7-day sum with a shortfall and with an unknown balance, net worth with and without a saved figure, each part of the trust line.
- `tests/notify/test_render.py` and the golden file: the block's place and text; the error notice; the clean-week line after the summary.
- `tests/notify/test_notify_api.py`: the two reads and their parameters.
- `tests/notify/test_cli.py`: a failing finance read still sends the to-do digest; `weekly_finance = false` makes no finance request; the net worth figure is saved only on `--send`.
- `tests/notify/test_state.py`: the new field round-trips; a file without the key and a file with `null` both load.

All examples in tests and docs use invented figures and names.

## Calls made by the writer

The owner agreed to the direction and the sketch. These details were not discussed and are the writer's:

- The week is the last 7 full days, not Monday to Sunday.
- The thresholds: 1.5 times and 500 for categories, 10 points for budgets, at most 3 categories.
- Net worth change is measured against the last sent report (state file), not recomputed for a past date. A past valuation of an investment account is not reliable to ask for.
- Scheduled instances are included in the 7-day line.
- The summary is on by default.

## Left to the builder

Nothing of substance. The plan review of 2026-12-09 (AGENT-688) settled the points first listed here: the breakdown's field names and signs, the definition of a scheduled outflow, and how the daily reminder's items are reused.
