# 永豐期貨對帳單 auto-import — design

Status: rev 1.7 (2026-11-26). Rev 1.1 folds the builder check (a day-to-day `prev` finding, the scope of the frozen
note, no 永豐 money already in the portfolio); rev 1.2 folds the AGENT-589 review (text columns read in order, the
per-broker valuation dispatch, the cash-refresh interplay and no commit inside the futures refresh, the monthly
`carry` finding, the lock tag, the missing-snapshot-row limit); rev 1.3 folds the AGENT-591 re-check (one futures
lock for every futures write and every snapshot writer, futures source dates in the replay, the remaining grammar
guards, a valid zero total in the chart, the findings / ack wire contract, the successor recheck). No further Multica
round on the spec (owner rule: one review plus one re-check); the plan review covers what follows. Rev 1.4 (plan
review AGENT-592): the §5.1 example is made internally consistent (it is the shared test fixture), and
`--validate-history` replays the whole archive in one rolled-back portfolio transaction (§7). Rev 1.5 (owner-requested
re-check AGENT-594): the history fill is a futures-only backfill, not the networth replay (§6.5, §10), and the month
P&L carries completeness (§9). Rev 1.6 (owner design review of PR #438 screenshots, 2026-11-25): the 永豐期貨 card's
layout, margin date, margin warning style and empty state (§9), the composition clamp (§6.5), and two known display
limits (§9). Rev 1.7 (Task 8 census of the 115 archived statements, 2026-11-26): the confirmed daily line
sequences, the 存提, 留倉 labelled and combination-margin lines, the monthly section grammar, page framing,
centre-aligned monthly quantities, the month-end block geometry and the 留倉 labelled-line checks (§2, §5.1, §5.3). Owner
rulings 2026-11-25: on a day without a statement the account's equity is the
latest statement's value, and the monthly statement's month-end value corrects it (no re-pricing from exchange
settlement prices); storage is one row per statement day with the fills and positions kept as JSON, not normalised
tables; net worth uses 權益總值 (it includes the market value of open options). All amounts, product names and order
numbers below are fictional.

## 1. Goal

The 永豐期貨 account reaches HomeHub every morning without the owner exporting anything: its equity counts in the
portfolio net worth and in accounting account 147 (永豐期貨), and its balance, margins, realised and unrealised
profit and loss, fees and futures tax are on record per day and per month.

Non-goals:

- Re-pricing open positions on days without a statement (owner ruling; a later change can add exchange settlement
  prices on top of this one).
- Futures or options as portfolio transactions or holdings. A futures fill is not a stock trade, and nothing in this
  change writes `transactions`, cash legs or `price_history`.
- Reports per product or per contract month (the JSON keeps what they would need).
- The accounting ledger: deposits and withdrawals stay as the owner's transfers into account 147; matching them to
  the statement's 存提 lines is not part of this change.
- 永豐證券 stock statements; foreign futures (none exist in the archive, and a statement showing any is rejected).

## 2. Facts (88 daily statements 2024-08-27 → 2026-11-23, 27 monthly statements 2024-08 → 2026-10)

- Mail: sender `service@bhu.sinotrade.com.tw`, subjects `期貨日對帳單` / `期貨月對帳單` without a date, one PDF plus
  `smime.p7s`, the daily one around 17:55 on the statement day. The Gmail→Drive Apps Script (v6.2, routes
  `sinopac-futures-daily` and `sinopac-futures-monthly`, owner-maintained) saves them under
  `財務對帳單/投資/永豐期貨/日對帳單/` as `YYYY-MM-DD_永豐期貨_日對帳單_<msgid10>_01_YYYY年M月D日期貨日對帳單.pdf` and
  `…/月對帳單/` as `YYYY-MM_永豐期貨_月對帳單_<msgid10>_01_YYYY年MM月期貨月對帳單.pdf`. The trigger runs at 06:10
  Asia/Taipei, so day D is in Drive by D+1 06:30.
- PDF: RC4 128-bit, user password = the ID number (`$ID`, the rule of `投資/國泰證券/日對帳單`); every file unlocks and
  has a text layer (no OCR). Daily: two pages, page 2 is notices only. Monthly: two to four pages.
- A daily statement is mailed on days with account activity: 80 have fills, 8 print `無交易`. Daily coverage is not
  complete: five activity dates in the monthly statements have no daily statement in Drive (four trade dates, one of
  them also a deposit date, and one deposit-only date). Positions are often held across days without a statement
  (the longest stretch: 58 weekdays).
- Monthly against daily (27 months): B (存提淨額), G, H and K equal the sums of the month's daily statements, and M equals
  the last daily statement's 本日餘額, in every month whose activity dates all have a daily statement; every
  difference falls in one of the four months with a missing daily statement (or, for the continuity check of A, in the
  month after one). Per trade date, the monthly 交易稅 / 手續費 equal the daily `總計` (73 of 73 dates present in both).
  In the 12 months whose last daily statement shows no open position, the monthly 權益總值 equals that daily value.
  Month to month: A equals the previous monthly statement's M in 26 of 26.
- Day to day: a daily 前日餘額 equals the previous daily statement's 本日餘額 in 82 of 87 pairs; the 5 exceptions are
  exactly the first daily statements after the 5 activity dates without one.
- The portfolio has no 永豐 broker account, cash transaction or transaction (brokers on record: 國泰, IB, Firstrade,
  CS), so nothing already counts this money.
- Every daily statement has four sections, each opened by a marker line `交易幣別：新台幣(NTT) ＊國內市場<name>＊`:
  `存提`, `交易紀錄`, `留倉彙總`, `權益帳`. Header lines: the title `國內期貨日對帳單`, a greeting with the name the
  broker already masks, and `期貨帳號：… 證券帳號：…` (masked by the broker).
- Numbers are right-aligned: a value's right edge equals its column label's right edge within 3 pt (every numeric
  word on every fill and position line: 1502 and 748 of them), and an empty value is simply absent from the value row.
  Numeric columns must therefore be read by x position, not by token order. Text values are not aligned to their
  labels: the exchange `Taiwan F` extracts as two words 1.7 pt apart whose right edge matches no label, and product
  names on position lines miss their label in 42 cases; the gaps between other adjacent text words are 4.4 pt or more.
- Products in the archive: 微型臺指期貨, 台指選擇權, weekly options (`W1週台選` … `W5週台選`, `F1週台選` … `F3週台選`),
  stock futures (two names). Exchange column always `Taiwan F`; currency always 新台幣. An option line carries a 履約價格
  and a 權別 of `Call` / `Put`; a futures line has neither.
- The statement date: every dated line of `存提` and `交易紀錄` carries the same date (`無存提` / `無交易` lines too), and it
  equals the file-name date in 88 of 88.
- Census (rev 1.7, every archived file, counts only; the parser built from it accepts 88 of 88 daily and 27 of 27
  monthly statements). Page framing: every page ends with a footer `第p頁/共N頁`;
  page 1 opens with the title, an addressee line ending `啟` and an account line (both masked by the broker, never
  read); daily page 2 and every monthly continuation page open with the title again. A monthly continuation page
  that continues a section or the month-end block also repeats the addressee and account lines (13 pages), and a
  continued 沖銷明細 / 留倉明細 repeats its header row (7 pages).
- Daily header rows, exactly: 存提 `異動日期 異動序號 類別 異動類別 匯出入銀行 作業說明 手續費用 匯出入金額`; 交易紀錄
  `成交日期 委託書號 交易所 商品代號 交割月份 履約價格 權別 交易 口數 成交價格 期交稅 手續費 權利金/平倉損益`; 留倉彙總
  `成交日期 商品代號 交割月份 履約價格 權別 買賣 進場價格 行情價位 部位 原始保證金 權利金市值 未沖銷浮動損益`; 權益帳 rows
  `本日餘額 本日權益數 權益總值 原始保證金 維持保證金 有價證券抵繳總額 超額保證金 追繳保證金` and `前日餘額 存提淨額 期交稅手續費
  本日期貨平倉損益淨額 未沖銷期貨浮動損益 權利金收支與轉現價款 加收保證金 可動用(出金)保證金`. Their adjacent right edges are 22.6
  pt or more apart; the two 權益帳 rows share their right edges, so a value row belongs to the label row just above it.
- Daily sequences (88 of 88): 存提 is `<date> 無存提` or deposit lines `<date> <異動序號> 當日入金 入 金 <bank>` /
  `<date> <異動序號> 當日出金 網路出金 <bank> <note>` with the amount under 匯出入金額 (手續費用 never printed; the 異動序號 is
  an identifier centred under its label, not a right-aligned value). 交易紀錄 is `<date> 無交易` or product groups of
  fills, each closing fill (平買 / 平賣) followed by its `平倉-> <date> <order> 口數 成交價格 [權利金/平倉損益]` links
  (Σ link 口數 = fill 口數 in 100 of 100; no link follows an opening fill), each group ended by `商品小計`, then one
  `總計`. The link's 權利金/平倉損益 is a reference value that does not sum to the fill's (not posted). 留倉彙總 is `無留倉`
  or groups of positions each ended by `<商品> 小計 [<strike> <right>] <side>`, then the labelled lines in this order:
  `未沖銷選擇權浮動損益`, `未沖銷選擇權市場價值淨額`, `調整前原始保證金 <部位> <amount>[A]` (the amount extracts glued to `[A]`),
  in one statement a combination block (leg lines `<legs code> <ratio> 買|賣 <部位> [<組合類別> ]`, `組合合計[B]`,
  `省組合保證金`, `調整後原始保證金(A - C)`), `有價證券抵繳總額 [D]`, `原始保證金(A - C - D) <部位> [amount]`. The labelled
  amounts sit under 原始保證金 and the counts under 部位. 權益帳 is `匯率：`, the 本日餘額 label row, its value row, the 前日餘額
  label row, its value row, then notices to the footer.
- 留倉 labelled lines (54 of 54 statements with positions): 調整前原始保證金 = Σ positions' 原始保證金; its 部位 and the
  A−C−D line's 部位 = Σ positions' 部位; 未沖銷選擇權浮動損益 = Σ option positions' 未沖銷浮動損益; 未沖銷選擇權市場價值淨額 =
  Σ signed 權利金市值; the A−C−D amount = [A] − 省組合保證金 (0 without a combination block; [D] never prints an amount),
  and in the one combination block 調整後原始保證金(A - C) = [A] − 省組合保證金. The `[A]` glued word's right edge is the
  原始保證金 label's plus 12.2 pt (the `[A]` suffix) on every glued line. The A−C−D amount equals the 權益帳 原始保證金
  in 50 of 54 only (not a check). Free words on deposit lines: daily 入金 one (bank) in 25 of 25, 出金 two (bank, note)
  in 11 of 11; monthly one (account) in 36 of 36.
- Monthly (27 of 27): markers `新台幣(NTT) ＊國內市場存提＊`, `…＊國內市場交易明細＊`, `…＊國內市場沖銷明細＊`, `…＊國內市場留倉明細＊`,
  `…＊月底帳戶餘額明細＊` in this order (no `交易幣別：` prefix). Header rows: 存提 `日期 出入金類別 出入金內容 出入金銀行帳號
  出金金額 入金金額`; 交易明細 `交易日 買入 賣出 委託書號 單別 商品代號 交割月份 履約價格 權別 倉別 成交價格 交易稅 手續費 權利金收付`;
  沖銷明細 the same up to 成交價格, then `價差損益-支出金額 價差損益-存入金額 參考損益`; 留倉明細 the same up to 權別, then `買賣別
  成交價格 價差損益(支出) 價差損益(存入)`. Lines: 存提 `無存提` or `<date> 當日入金 新倉入金 <account>` (amount under 入金金額) /
  `<date> 當日出金 網路出金 <account>` (under 出金金額), then `存提淨額(B)` (unsigned, under the column of its sign);
  交易明細 `無交易` or `<date> <qty> <order> 網 <product> <month> [<strike> <right>] 新買|新賣|平買|平賣|到期 …` (單別 `網`
  on all 277; `複` is the other 單別 value, seen in the next two sections), then
  `<qty> <qty> 權利金收入與支出(G)`, `手續費總計(H)`, `期 - 期交稅總計(H)`, `權 - 期交稅總計(H)`; 沖銷明細 `無沖銷` or a closing
  line `<date> <qty> <order> <product> <month> [<strike> <right>] 平倉價|結算價 …` followed by its closed lines `<date> <qty>
  <order> [複] <被平倉>|<被履約> 原價格 …`, then `期貨平倉損益淨額(K)` and `選擇權參考損益合計`; 留倉明細 `無留倉` or groups of
  `<date> <qty> <order> [複] <product> <month> …` lines (no side word: the side is the quantity column) each ended by
  `小計 <product> <month>`, then `<qty> 合計 未沖銷期貨浮動損益(N)` and `未沖銷選擇權浮動損益-參考(P)`. The 買入 / 賣出 quantities
  are centred under their labels (669 of 669 lines and 46 of 46 totals), not right-aligned; every other value is
  right-aligned within 3 pt. 存提 and 交易明細 dates lie inside the month (313 of 313); 沖銷明細 / 留倉明細 lines also carry
  opening dates of earlier months.
- Month-end block (27 of 27): eleven lines in this order, each `<date> <left label> [value] [<right label> [value]]`:
  A.前月餘額; B.存提淨額 / U.原始保證金; G.權利金收支與轉現價款 / V.維持保證金; H.手續費，期交稅合計 / 有價證券抵繳總額;
  K.本月期貨平倉損益淨額 / W.超額／追繳保證金; M.本月餘額 / 加收保證金; N.未沖銷期貨浮動損益 / 可動用(出金)保證金; Q.本月權益數 /
  P.未沖銷選擇權浮動損益; 未沖銷買方權利金市值; 未沖銷賣方權利金市值; 權益總值. No header row: the left values share one right
  edge and the right values another, 195 pt to its right. The date is the same on all eleven lines, the month's last
  trading day (the calendar month end in 15 of 27), always in the file-name month. The block may straddle a page
  break (3 statements).
- Identities that hold on every archived statement (the self-checks of §4.2):
  - daily, 88 of 88: 本日餘額 = 前日餘額 + 存提淨額 − 期交稅手續費 + 本日期貨平倉損益淨額 + 權利金收支與轉現價款;
    本日權益數 = 本日餘額 + 未沖銷期貨浮動損益; 權益總值 = 本日權益數 + Σ 留倉 權利金市值 (a sold option counts negative),
    which also equals the `未沖銷選擇權市場價值淨額` line when that line is printed; 本日期貨平倉損益淨額 = Σ of the
    futures fills' `權利金/平倉損益`; 權利金收支與轉現價款 = Σ of the option fills' `權利金/平倉損益`; 未沖銷期貨浮動損益 = Σ of
    the futures positions' `未沖銷浮動損益`; 存提淨額 = Σ 入金 − Σ 出金;
  - daily with fills, 80 of 80: the `總計` columns 期交稅, 手續費 and 權利金/平倉損益 equal the sums over the fill lines,
    and 期交稅手續費 = 總計.期交稅 + 總計.手續費;
  - monthly, 27 of 27: M = A + B + G − H + K; Q = M + N; 權益總值 = Q + 未沖銷買方權利金市值 − 未沖銷賣方權利金市值 (no
    month-end option position exists in the archive, so the sign of the last term is taken from the daily rule).

## 3. Approaches

Valuation on days without a statement (owner ruling 2026-11-25):

- **Carry forward plus month-end correction (chosen).** The latest statement's 權益總值 holds until the next daily
  or monthly statement. No new data source; the number is exact on every statement day and every month end, and
  frozen in between while positions are open (the UI says so).
- Re-price open positions daily from exchange settlement prices. Exact every day, but needs a new price feed,
  contract multipliers and option pricing for every product; deferred.
- Daily statements only. Simplest, but five activity days have no daily statement, so the balance would stay wrong
  until the next one; rejected.

Storage (owner ruling 2026-11-25):

- **One row per statement day (chosen),** every 權益帳 field as a column, fills / positions / deposits as JSON as
  printed; one row per monthly statement. Everything the goal needs is a column; per-contract reports can read the
  JSON later.
- Normalised `futures_fill` / `futures_position` tables. More schema and migration surface for queries nobody runs
  yet; rejected for now.

## 4. Architecture

Same split as the 國泰 import: the worker reads the document, the portfolio decides what it means.

- **Worker** (accounting-service `worker/`, user `homehub-worker`): new job `python -m worker sinopac-futures`. It
  lists both Drive folders, decrypts with the password candidates of folder keys `投資/永豐期貨/日對帳單` and
  `投資/永豐期貨/月對帳單`, extracts words with positions, parses the layout into the payloads of §5, runs the
  self-checks of §5.3 and posts them, daily statements in date order before the monthly ones.
- **Portfolio** (stock-portfolio-service): `POST /api/portfolio/imports/sinopac-futures-statement` (JSON body,
  `dry_run` query flag), service `sinopac_futures_statement_service`; tables of §6.1; the equity series of §6.3, which
  feeds `portfolio_snapshot` and the ledger-feed valuation.
- **Accounting:** account 147 gets `valuation_source = portfolio:sinopac_futures`, the read-through the 國泰 account
  117 already uses; its balance shows the futures equity, its ledger stays the owner's transfers.
- Timer `homehub-portfolio-sinopac-futures.timer` daily 06:45 Asia/Taipei (after the 06:10 Apps Script trigger, up to
  15 minutes late, and the 06:40 國泰 job; before the 07:00 notifier), plus the owner-run flags of §7.

## 5. Statement payloads (worker → portfolio)

Amounts are decimal strings, signed as printed, without group separators or trailing fractional zeros (`20,000.00`
→ `"20000"`, `6.50` → `"6.5"`); an empty column is `"0"`. No name, account number, bank or branch is posted.

### 5.1 Daily

```json
{"kind": "daily",
 "source": {"drive_file_id": "…", "sha256": "…", "file_name": "…"},
 "statement_date": "2026-03-09",
 "equity": {"prev_balance": "100000", "deposits_net": "50000", "fees_and_tax": "34",
            "futures_realized": "1500", "premium_net": "-300", "balance": "151166",
            "futures_unrealized": "-200", "equity": "150966", "total_equity": "151266",
            "initial_margin": "20000", "maintenance_margin": "15000", "securities_collateral": "0",
            "excess_margin": "131266", "margin_call": "0", "additional_margin": "0", "withdrawable": "130966"},
 "deposits": [{"seq": "1", "direction": "in", "amount": "50000"}],
 "fills": [{"order_no": "sA1B2-01", "product": "範例期貨", "month": "2026/03", "strike": null, "right": null,
            "action": "平賣", "qty": 1, "price": "21000", "tax": "4", "fee": "20", "pnl": "1500",
            "closes": [{"date": "2026-03-02", "order_no": "sA0Z9-01", "qty": 1, "price": "20850"}]},
           {"order_no": "sA1B3-01", "product": "範例選", "month": "2026/03", "strike": "21000", "right": "Call",
            "action": "新買", "qty": 1, "price": "6", "tax": "0", "fee": "10", "pnl": "-300", "closes": []}],
 "fills_total": {"tax": "4", "fee": "30", "pnl": "1200"},
 "positions": [{"opened": "2026-03-05", "product": "範例期貨", "month": "2026/04", "strike": null,
                "right": null, "side": "買", "entry_price": "21020", "mark_price": "21000", "qty": 1,
                "initial_margin": "20000", "premium_value": "0", "unrealized": "-200"},
               {"opened": "2026-03-09", "product": "範例選", "month": "2026/03", "strike": "21000",
                "right": "Call", "side": "買", "entry_price": "6", "mark_price": "6", "qty": 1,
                "initial_margin": "0", "premium_value": "300", "unrealized": "0"}],
 "position_lines": {"option_value_net": "300"},
 "warnings": []}
```

`action` ∈ {新買, 新賣, 平買, 平賣}; `right` ∈ {Call, Put} or null; `direction` ∈ {in, out}; `fills_total` is null on a
`無交易` day; `position_lines` keeps, for the record, the 留倉 labelled lines that print an amount: `option_unrealized`
(未沖銷選擇權浮動損益), `option_value_net` (未沖銷選擇權市場價值淨額), `combo_margin_saving` (省組合保證金) and
`margin_after_combo` (調整後原始保證金(A - C)) (rev 1.7). The 調整前原始保證金 [A] and 原始保證金(A - C - D) lines are checked
(§5.3), not kept: [A] restates the positions' margins and quantities; the A−C−D line is column-checked, its 部位 and
its amount ([A] − C) checked, but its amount differs from the 權益帳 原始保證金 (`equity.initial_margin`) in 4 of 54
archived statements and is not posted. `seq` is the printed 異動序號.

### 5.2 Monthly

```json
{"kind": "monthly",
 "source": {"drive_file_id": "…", "sha256": "…", "file_name": "…"},
 "month": "2026-03", "month_end": "2026-03-31",
 "lines": {"A": "90000", "B": "10000", "G": "-300", "H": "120", "K": "1500", "M": "101080",
           "N": "-200", "Q": "100880", "P": "0", "U": "20000", "V": "15000", "W": "80880",
           "securities_collateral": "0", "additional_margin": "0", "withdrawable": "80580",
           "long_premium_value": "300", "short_premium_value": "0", "total_equity": "101180"},
 "activity_dates": ["2026-03-02", "2026-03-09"],
 "open_positions": 1,
 "warnings": []}
```

`activity_dates` are the dates of the 存提 and 交易明細 lines; `open_positions` counts the 留倉明細 lines. `month` is the
month of the month-end block's date (the last trading day); `month_end` is that month's last calendar day.

### 5.3 Parser grammar and self-checks (anything else fails the statement)

- Text source: the worker's `pdf.extract_lines` (pdfplumber 0.11.10, pinned in `requirements-worker.txt`), which
  keeps each word's x position; `pdf.unlock` picks the password candidate. Not the pypdfium2 text range the 國泰
  parser uses: the columns here can only be told apart by position.
- Numeric words (amounts, prices, quantities, strikes) belong to the column whose label's right edge is within 3 pt of
  their own; the monthly 買入 / 賣出 quantity columns match by centre within 3 pt instead (rev 1.7, §2). A numeric
  word with no such label, with two, a second word in one column, or a value in a column its line kind does not
  print, fails the statement. The daily 存提 異動序號 is the one digit word read as text (by its place in the line).
- Text words are read in order, not by position. On a fill line the non-numeric words must be exactly: the date
  (`NNN/NN/NN`, ROC), the order number (`[A-Za-z0-9]{5}-[0-9]{2}`), `Taiwan`, `F` (the literal pair, nothing else),
  one product word, the contract month (`YYYY/MM`), for an option `Call` or `Put`, then the action (新買 / 新賣 / 平買
  / 平賣). On a position line: the date, one product word, the contract month, for an option `Call` or `Put`, then the
  side (買 / 賣). An option line has both a strike (numeric) and a right; a futures line has neither. Any other
  sequence fails. The census confirms these sequences on all 279 fills and 144 positions (rev 1.7); every other line
  kind's text sequence is the one §2 lists for it.
- Every numeric word matches exactly one label (labels in one header row are more than 6 pt apart, so two matches
  cannot happen silently: two are a failure). Every header row and every label of the 權益帳 rows must be present
  exactly once with its label set exactly as in §2; the 權益帳 has exactly one value row under each label row (an
  empty column is a missing word in that row, never a missing row).
- Page framing (both kinds): every page's last line is its footer `第p頁/共N頁`; page 1 is the title, the addressee
  line ending `啟`, the account line, then the first section marker. Monthly continuation pages open with the title,
  optionally the addressee and account lines, and then, inside a section, optionally that section's header row once;
  these lines are dropped before the section grammar runs.
- Daily: exactly two pages; title `國內期貨日對帳單`; the four section markers in the order of §2, each exactly once, each
  with `交易幣別：新台幣(NTT)`; any other currency or a `國外` / `海外` marker fails. Every line of page 1 between the
  markers is one of the line kinds of §2, in the sequences of §2: 存提 `無存提` alone or deposit lines (direction 入 /
  出 from the two exact word groups, then exactly one unread bank word for 入金 and two (bank, note) for 出金, the
  amount under 匯出入金額); 交易紀錄 `無交易`
  alone or `((opening fill | closing fill link+)+ 商品小計)+ 總計`, the links of a closing fill adding up to its 口數;
  留倉彙總 `無留倉` alone or `(position+ <商品> 小計)+` then the labelled lines in the order of §2 (the combination block
  optional); 權益帳 `匯率：`, label row, value row, label row, value row, then notices. Exchange `Taiwan F` only. The
  notices after the 權益帳 and all of page 2 are not read, but a section marker, a header or label row (also a
  partial one: two or more words that are all labels), a dated line, an all-numeric line or a `總計` / `小計` word
  there fails the statement. The `[A]` amount, glued to its suffix, must end 12.2 pt (±3) right of 原始保證金's edge.
- Daily date: every dated line of 存提 and 交易紀錄 carries one date, the `statement_date`. A file-name date that
  differs adds `filename_date_differs` to `warnings` only.
- Daily self-checks: every identity of §2 (balance, equity, total equity, realised, premium, unrealised, deposits;
  with fills also the `總計` sums and 期交稅手續費 = 總計.期交稅 + 總計.手續費); with positions also 未沖銷選擇權市場價值淨額 =
  Σ signed 權利金市值, 未沖銷選擇權浮動損益 = Σ option 未沖銷浮動損益, and 調整前原始保證金 = Σ position 原始保證金 with its 部位
  and the A−C−D 部位 = Σ position 部位, A−C−D = [A] − 省組合保證金, and with a combination block 調整後原始保證金(A - C) =
  [A] − 省組合保證金 (rev 1.7). Identity names in the failure code: `deposits`, `realized`, `premium`, `unrealized`,
  `option_unrealized`, `option_value`, `position_margin`, `margin_after_combo`, `margin_net`, `total_tax`,
  `total_fee`, `total_pnl`, `fees`, `balance`, `equity`, `total_equity`. The portfolio repeats the balance, equity and
  total-equity identities on the payload and answers HTTP 422 when one fails.
- Monthly: title `國內期貨月對帳單`; the five section markers of §2 in order, each once, each with `新台幣(NTT)`; the
  section lines in the sequences of §2: 存提 `無存提` or `deposit+ 存提淨額(B)` (exactly one unread account word; an 入金
  amount under 入金金額, an 出金 one under 出金金額); 交易明細 `無交易` or `fill+ (G) (H) 期 (H) 權 (H)` with 單別
  網 / 複 and action 新買 / 新賣 / 平買 / 平賣 / 到期;
  沖銷明細 `無沖銷` or `(closing closed+)+ (K) 選擇權參考損益合計`; 留倉明細 `無留倉` or `(position+ 小計)+ 合計 (P)`. The
  month-end block is its eleven lines in the order of §2 with one date: a value after the left label belongs to it, a
  value after the right label to that one, and all left values (and all right values) share one right edge within
  3 pt; then notices, read only for the guards of the daily notices. Self-checks M = A + B + G − H + K, Q = M + N,
  權益總值 = Q + 未沖銷買方權利金市值 − 未沖銷賣方權利金市值 (identity names `month_balance`, `month_equity`,
  `month_total_equity`); every activity date inside the month; a continuation page whose first line is not the title
  fails with `title`. An unknown line in any
  monthly section, a missing or repeated section, or a numeric word without exactly one label fails the statement.
  A file-name month that differs from the block's adds `filename_date_differs`.
- Failure codes (the worker latches on any; the code never carries statement content): `title`, `header`,
  `section`, `currency`, `line` (no known line kind, a missing or doubled 權益帳 value row, a bad footer or notice
  guard), `column`, `sequence`, `date`, `page2` (daily page count or page-2 guard), `identity:<name>`.

## 6. Portfolio rules

### 6.1 Tables

- `futures_statement_day`, primary key `statement_date`:
  - acceptance, written once: `accepted_sha256`, `accepted_at`, `drive_file_id`; one Numeric(18,4) column per
    `equity` field of §5.1; `deposits`, `fills`, `fills_total`, `positions`, `position_lines` (JSONB, as posted);
    `open_positions` (count);
  - latest attempt: `last_sha256`, `last_status` ∈ {`imported`, `duplicate`, `conflict`}, `last_detail`, `last_at`,
    `since`;
  - acknowledgement: `ack_sha256`, `ack_status`, `ack_at`.
  - `findings` (JSONB, §6.4), `findings_sha`, `findings_since`, `ack_findings_sha`.
- `futures_statement_month`, primary key `month` (first day of the month): the same acceptance / attempt / ack columns,
  `month_end`, one Numeric column per `lines` key, `activity_dates`, `open_positions`, and `findings` (JSONB, §6.4).
- `futures_statement_run`: the 國泰 run table's shape (`kind` latest / ok, `run_at`, `result`, `code`, `files_seen`,
  `posted`).

### 6.2 A statement

Serialisation: one futures lock, `pg_advisory_xact_lock(0x46555455 << 32)` ("FUTU", not the 國泰 tag `0x43415448`;
one key, not one per date). Every futures write takes it exclusively — a statement import, the findings it recomputes,
an ack — and every snapshot writer takes it in shared mode (`pg_advisory_xact_lock_shared`) before it reads the series:
`write_today_snapshot`, `refresh_snapshot_cash_range`, the backfill replay. Under the lock each path re-reads what it
uses (the statement rows, findings, the snapshot rows); nothing read before the lock is reused. The statements arrive
a few a day, so one key costs nothing and covers cross-date effects (snapshot ranges, successor findings).

Under the lock:

1. Not accepted → write the row, `imported`; recompute the snapshot rows of §6.5 in the same transaction.
2. Accepted, same sha → `duplicate`, nothing written.
3. Accepted, different sha → `conflict`; the accepted columns stay as they were. A corrected statement is an owner
   decision (there is none in the archive).

A daily statement for a date inside a month that already has a monthly row re-runs that month's findings (§6.4).
Dry runs take no lock and write nothing.

### 6.3 The equity series

`futures_equity(D)` = the `total_equity` of the latest accepted source dated on or before D, where a daily row is dated
by its `statement_date` and a monthly row by its `month_end`; on the same date the monthly row wins. Before the first
statement there is no value: 0 in totals, and the ledger-feed valuation answers `total`, `cash` and
`market_value` `"0"`, `priced_through` null, `complete` false. A source's value applies from its own date up to,
not including, the next source's date. With it come `source_date` and `positions_open` (the source's
`open_positions` > 0): a value with open positions and `source_date` < D is frozen, and every view that shows it says
「留倉中，數字停在 <source_date>」.

### 6.4 Findings

Findings are recomputed, under the lock of §6.2, for: an accepted daily row D — D itself, the next accepted daily
row after D (its `prev`), and D's month; an accepted monthly row M — M itself and the next month (its `carry`). So an
out-of-order import (February before January) still gets February's `carry` when January arrives.

A daily row is checked when it is accepted: `prev:<date>` when its `prev_balance` differs from the `balance` of the
latest accepted daily row before it (`<date>` = that row's date) — activity on a day without a statement, reported
with the next statement. The first statement has no predecessor. A daily statement accepted later for a date in
between re-checks the row after it.

A monthly row is checked after it is accepted, and again whenever a daily row of that month is accepted:

- `gap`: every `activity_dates` entry with no accepted daily row;
- `carry`: A differs from the previous accepted monthly row's M (that row is the month before; none → no check);
- `diff`: only when there is no gap — the lines B, G, H, K differ from the sums over the month's daily rows
  (`deposits_net`, `premium_net`, `fees_and_tax`, `futures_realized`), or M differs from the last daily row's
  `balance`; each differing letter is listed.

Findings (`findings` JSONB on both tables) never change a row. Shape: a list sorted by code, each
`{"code": "prev" | "gap" | "carry" | "diff", "dates": [...], "letters": [...]}` (`prev`: the predecessor's date;
`gap`: every activity date without a daily row; `diff`: the differing letters). Its identity is the sha256 of its
canonical JSON (`findings_sha`), so a gap with the same count but different dates is a new incident. `findings_since`
is set when `findings_sha` changes. A day or month with findings is pending (§8) until the owner acknowledges that
`findings_sha`.

### 6.5 Net worth

- `portfolio_snapshot` gets `futures_equity_twd` Numeric(20,4) NOT NULL default 0, and `total_assets_twd` becomes
  market value + cash + futures equity everywhere it is computed: `history._serialize_snapshot`,
  `PortfolioSummary.total_assets_twd`, the SPA dashboard composition (a fourth segment 期貨權益), its
  `carryHoldings` / `todayChange` helpers and `dashboard.ts` `totalAssetsValue`. There an absent or non-numeric
  `total_assets_twd` falls back to market value + cash + futures equity, and a present `0` is a valid total (today
  any 0 falls back, so market 100, cash 0, futures −100 would chart 100).
- The composition bar clamps each part at zero, as it already does for a negative cash balance: a negative futures
  equity draws no 期貨權益 segment, while the hero total and the legend keep the signed amount (e.g. 期貨權益 −100).
  This is deliberate: a bar of shares cannot show a negative share, and the signed figure stays visible next to it.
- Writers: `write_today_snapshot` and the backfill replay (`replay_snapshots_range`, every `PortfolioSnapshot(...)`
  site) set it from §6.3. In `refresh_snapshot_cash_range` and the replay's cash-only gating, a row with zero cash is
  deleted only when its `futures_equity_twd` is also 0, and a row it inserts takes `futures_equity_twd` from §6.3 (not
  the default 0).
- An import (§6.2 case 1) calls a new `refresh_snapshot_futures_range(db, start, end)`, which updates
  `futures_equity_twd` on the existing snapshot rows from the statement date (a monthly one: its month end) up to the
  next source date (or today). It never commits and never deletes or inserts rows: the import's transaction commits
  once, after the statement row and the refresh, so the advisory lock of §6.2 is held until then.
  (`refresh_snapshot_cash_range` commits by itself and must not be called from the import.)
- Replay: futures source dates (every accepted daily `statement_date` and monthly `month_end`) join the eligibility
  gates of `replay_snapshots_range` alongside `cash_activity_dates`, so a rebuild writes a row on them even with no
  stock or cash activity; the phantom-delete filter keeps any row whose `futures_equity_twd` is non-zero. That keeps a
  future full rebuild correct; the rollout does not use the replay (it rewrites whole rows: market, cost, cash,
  dividends, realised P&L, and it clears `portfolio_xirr`).
- History fill: `backfill_futures_snapshots(db, start, end, *, dry_run)` under the exclusive futures lock. On every
  existing row in range it sets only `futures_equity_twd` from §6.3; on a futures source date with no row it inserts
  one that copies every other column from the latest existing row before it (the replay's forward-fill rule; none
  before it → market, cost, cash, dividend and realised columns 0, `portfolio_xirr` NULL) and sets the futures
  equity. Nothing else is written or deleted. It returns counts (rows updated, rows inserted, rows whose futures value
  changes, the sum of the change); with `dry_run` it computes the same answer and rolls back. Command:
  `python -m app.services.sinopac_futures_backfill --from 2024-08-27 [--to D] [--dry-run]`. Later imports update
  existing rows only, and the daily snapshot job writes a row every day.
- Ledger feed: `ledger_feed_service` today accepts only `BROKER = "cathay"` and echoes it. Valuation dispatches by
  broker (`cathay` → today's code, `sinopac_futures` → the series) and echoes the requested broker; `settlements` and
  `dividends` keep answering 404 `unknown_broker` for anything but `cathay`.
- `GET /api/portfolio/ledger-feed/valuation?broker=sinopac_futures&as_of=D`: `total` = `futures_equity(D)`,
  `cash` = the source's `balance`, `market_value` = `total` − `cash`, `priced_through` = `source_date`,
  `complete` = a value exists, `missing` = `[]`. Account 147 then shows it as 市值 like 117. The response shape does
  not change, so the accounting side needs no code; the frozen note of §6.3 is not shown on account 147, on the
  dashboard total or on the 淨值走勢 chart — only on the futures card and the import card (§9). Known limit, kept
  to stay inside the existing valuation contract.

## 7. Worker contract

- Config: `sinopac_futures_daily_folder` (default `投資/永豐期貨/日對帳單`), `sinopac_futures_monthly_folder` (default
  `投資/永豐期貨/月對帳單`), `sinopac_futures_timeout_s` (60); env names `STATEMENT_SINOPAC_FUTURES_*`.
- Flags as the 國泰 job: `--dry-run --file --since --until --retry --ack --unlatch --validate-history`; `--ack` takes a
  date or a month. Response, state file (keyed by Drive file id + sha256; every outcome is terminal for its sha),
  latch file `sinopac-futures-disabled.json` (decrypt failure with every candidate, any §5.3 failure, HTTP 422), lock,
  run report and exit codes follow the 國泰 job (`worker/cathay.py`); only a plain commit run reports a run.
- No cutover: nothing else writes futures data, so every archived statement imports. `--validate-history` parses
  both folders, then posts every payload in one request to `POST …/sinopac-futures-statement/validate`: the portfolio
  imports them in order (dailies by date, then monthlies) inside one transaction under the futures lock and rolls it
  back, answering per-file outcomes (repeats → `duplicate`, a second sha → `conflict`) and the findings every row would
  carry at the end. Nothing persists; the worker writes the answer as its report.

## 8. Notifications

- `GET …/sinopac-futures-statement/pending` → `{"items": [{"key", "kind", "status", "reason", "since", "last_at"}],
  "total", "truncated"}` (cap 50, sorted by key then status): `key` a date (`kind` `day`) or a month `YYYY-MM`
  (`kind` `month`); `status` ∈ {`conflict`, `findings`}. One item per incident: a row whose latest attempt is an
  unacknowledged `conflict` gives a `conflict` item (`since` = the first conflicting attempt); a row whose
  `findings_sha` is set and not acknowledged gives a `findings` item (`since` = `findings_since`), so a row can give
  both. `reason` for findings: the codes joined by `,` — `prev:<MM/DD>`, `gap:<n>`, `carry`, `diff:<letters>` — cut to
  40 characters. An accepted-sha re-post stays `duplicate` and writes nothing.
- `POST …/days/<key>/ack?status=conflict|findings` acknowledges that one incident: `conflict` stores
  (`last_sha256`, `conflict`) as the 國泰 ack does; `findings` stores the current `findings_sha`. 404 when that
  incident is not pending. `POST …/runs` and `GET …/runs/latest` as for 國泰.
- 復原 (#426, 2026-11-28): the ack answers 200 `{undo_token}` (was 204). `POST …/days/<key>/ack/undo?status=` with
  `{undo_token}` clears that status's ack and puts `ack_at` back, only while the row equals the snapshot the token was
  signed with (`last_*`, `findings_sha`, `findings_since`, every ack column); any other case is 409 `changed`. The token
  is HMAC-signed with a per-process random key and bound to kind / key / status; an API restart makes open tokens stale.
- Notifier: a new module (not `notify/cathay.py`, whose validator accepts only held / mismatch / conflict) with a
  section 「永豐期貨對帳單」 built the same way (own client, the statuses and kinds above, strict validation, one 「讀不到」 item on
  any failure, run deadline `sinopac_futures_run_time` 06:45 + grace 15): `11/03 收到不同版本的日對帳單`,
  `11/05 前日餘額接不上 10/28（中間有一天沒有日對帳單）`, `2026-04 月初餘額接不上 3 月月底`,
  `2026-03 月對帳單有 1 天沒有日對帳單`, `2026-03 月對帳單對不上：B K`; weekly block 「永豐期貨對帳單待處理」.
- SPA notification center: source `sinopac_futures` (「永豐期貨對帳單」) registered the way `cathay` is, one task per
  item (id `sinopac_futures:<key>:<status>`), primary command 「已處理」 (ack with that status; renamed from 「知道了」 to match 國泰, #442), 查看 → `/portfolio/import#sinopac-futures`.

## 9. Frontend

- `/portfolio/import`: a status card `#sinopac-futures` next to the 國泰 card — latest run, pending items, ack.
- `/portfolio` dashboard: the 期貨權益 composition segment (§6.5) and one card 「永豐期貨」: 權益總值, 可動用(出金)保證金,
  原始 / 維持保證金, 超額 / 追繳保證金, 本月損益 (權益總值 change since the last month end minus the month's 存提淨額;
  shown as 「—（沒有上月底基準）」 when no source exists on or before the last month end, and marked 「可能不完整」 when the
  month's deposits come from daily statements and any of them, or the month, has a finding) and
  本月期貨平倉損益, the source date, and the frozen note of §6.3. Read from a new
  `GET /api/portfolio/futures/summary`.
  The summary also carries `prev_trading_day` (2026-11-28): the latest `price_history` date with `market = 'TW'` and
  source TWSE / TPEx strictly before `as_of`, null when none. For the later stale rule: equity `source_date` on or
  after it is current, older warns, null is always current. The SPA does not read it yet.
- Card layout: the card's own width decides the columns (a container query, not the viewport): from about 600px of
  content width two columns that fill the card, one shared three-row grid so the rows line up — left 權益總值 (large;
  the first row takes its height), 本月損益, 本月期貨平倉損益; right 可動用(出金)保證金, 原始 / 維持保證金, 超額 / 追繳保證金.
  Below the grid one date row aligned to the same columns: left 資料日 with the frozen note 「留倉中，數字停在 MM/DD」,
  right 「保證金資料日 MM/DD」 (shown only when the margins come from an older daily statement than 資料日). Narrower cards
  use one column with no max width, in the same order, with 保證金資料日 directly under the margin rows, never above
  本月損益. On phones the warning tag and amount may wrap to a second line (accepted).
- Margin warning: when 超額保證金 < 0 or 追繳保證金 > 0 the margin row uses a warning style in amber / orange, never red
  (on this card red means up and green means down, so red would read as a gain), plus a ⚠ icon and the word 追繳 so
  colour is not the only signal; contrast is checked in light and dark. With 追繳 $0 and 超額 ≥ 0 both stay in the
  plain text colour (no accent purple).
- Before any futures statement exists the card is one compact line, 「永豐期貨 · 尚無期貨對帳單」: not hidden, and not a
  full block that pushes the chart down.
- Known display limits: when the total is exactly 0 the 淨值走勢 y-axis repeats 「0.000M」 on every tick (the chart's
  existing tick format; left as is). On phones the 「已處理」 toast already sits above the bottom navigation and the
  safe-area inset, but while it shows it can still cover the lowest ~26px of the last item on /portfolio/import
  (avoiding that would add blank space to the bottom of every phone page); it goes away on its own.
- No 風險指標: the statement does not print one and the broker's formula is not on it; the card shows the printed
  margins instead.

## 10. Rollout and history

1. The owner adds `投資/永豐期貨/日對帳單=$ID` and `投資/永豐期貨/月對帳單=$ID` to the worker's password file.
2. Portfolio (migration, endpoints, series, snapshot columns), then `--validate-history` (report to the owner), then
   the first commit run imports the archive, then the futures-only history fill of §6.5 from 2024-08-27 (dry run
   first, its counts to the owner, then for real) writes the futures equity into the history, including rows on
   futures-only dates; the 淨值走勢 history changes from that date by the futures equity and by nothing else.
3. Timer, notifier release. The SPA (§9) is published right after the portfolio release, before the archive import
   and the history fill, because the current SPA drops futures from cash-only chart points.
4. Set `valuation_source = portfolio:sinopac_futures` on account 147 (admin PATCH, with the owner's go).

The archive comes in with 9 pending findings (5 `prev` days, 4 months with a gap; no `carry`); the owner acknowledges
each once.

## 11. Tests (fictional fixtures only; never a real statement)

Worker: a fixture per daily shape built from positioned words (fills with a close link, `無交易`, deposit and
withdrawal, futures and option positions, the combination-margin lines, a value row with blank columns), and a monthly
fixture; each grammar failure (unknown line, unknown section, foreign currency, a value with no label, two dates);
each identity broken alone with the others intact (rejected, nothing posted, latched); response validation; state file;
`--validate-history`. Portfolio: migration; the three cases of §6.2 for daily and monthly; 422 on a broken identity;
the series (carry, monthly wins on a tie, frozen flag, before the first statement); monthly findings (gap, diff, a late
daily statement clearing a gap, `prev` on a gap and its re-check when the missing day arrives, ack keyed to
findings); snapshot refresh on import and in the replay (a zero-cash day with futures equity keeps its row; a row the cash
refresh inserts carries the futures equity; the futures refresh commits nothing — a failure after it rolls back the
statement row too); `carry` (February imported before January gets its `carry` when January arrives); findings identity (same gap count,
different dates → shown again); a row with both a conflict and findings → two items, each acked alone; concurrency
(two imports of different dates, a daily and a monthly, an import against `write_today_snapshot` and against the
replay: the series each writer reads is the committed one); the chart's valid zero total; ledger feed: valuation for `sinopac_futures`, settlements / dividends still 404 for it; ledger-feed
valuation for `sinopac_futures`; pending envelope and cap. Notifier and SPA: the 國泰 test set for the new source.

## 12. Review focus

1. A layout change must stop the job, not import a wrong number (§5.3 position mapping and identities).
2. A repeated or corrected statement never changes an accepted row (§6.2).
3. Net worth counts the futures equity exactly once, in every total of §6.5, and the replay agrees with the live
   writer.
4. On the futures card and the import card, a frozen value shows as frozen, never as current (§6.3).
5. Activity without a daily statement reaches the owner within a day of the next statement (daily or monthly), and a
   monthly difference within a day of the monthly statement (§6.4, §8).
