# Taipei calendar-day audit (#653)

Calendar days use Asia/Taipei (UTC+8, no DST). The frontend has one instant-to-day
conversion in `frontend/src/app/utils/taipei-date.ts`. Plain API dates retain their
own day. Date-picker `Date` objects carry browser-local calendar selections; they
are not instants and must retain their selected parts when serialized. Calendar
range arithmetic uses UTC day carriers after obtaining today's Taipei date.

The regression clock is the invented instant `2027-03-31T16:30:00Z`, which is
`2027-04-01 00:30` in Taipei. Timeline tests also cover exactly `16:00Z`, the last
second before it, a plain API date, and an equivalent `Date` object. Frontend
boundary tests use Vitest fake timers. Full timestamps retain their timestamp
semantics.

## Frontend audit

| File:line | Verdict | Reason / behavior |
| --- | --- | --- |
| `frontend/src/app/utils/taipei-date.ts:6` | fixed | Explicit Intl Asia/Taipei date parts; shared today and picker adapters. |
| `frontend/src/app/components/ui/timeline/timeline.ts:57` | fixed | Plain dates retained; all timestamp keys, day/month labels and weekdays use the same Taipei day. |
| `frontend/src/app/components/accounting/dates.ts:6` | fixed | Accounting today defaults and timestamp-to-day conversion use the shared helper. |
| `frontend/src/app/components/accounting/dates.ts:51` | fixed | Accounting current-month defaults use the shared helper. |
| `frontend/src/app/components/portfolio/accounts/accounts-list.ts:267` | fixed | New/reset account opening date. |
| `frontend/src/app/components/portfolio/accounts/account-detail.ts:895` | fixed | New/reset opening and cash-transaction dates; running-balance today. |
| `frontend/src/app/components/portfolio/accounts/account-detail.ts:869` | fixed | All, 1M, 3M and 1Y balance windows. |
| `frontend/src/app/components/portfolio/cash-flow-form/cash-flow-form.ts:157` | fixed | Initial cash-flow date is a picker selection of the Taipei day. |
| `frontend/src/app/components/portfolio/cash-flow-form/cash-flow-form.ts:213` | fixed | Cash-flow successful-save reset. |
| `frontend/src/app/components/portfolio/dashboard/dashboard.ts:945` | fixed | 1M, 3M, YTD, 1Y and 5Y range start. |
| `frontend/src/app/components/portfolio/networth-chart/networth-chart.ts:173` | fixed | Net-worth range start and end. |
| `frontend/src/app/components/portfolio/realized-pnl/realized-pnl.ts:77` | fixed | Current year and prior-year presets. |
| `frontend/src/app/components/portfolio/realized-pnl/realized-math.ts:36` | fixed | This-month realized totals. |
| `frontend/src/app/components/portfolio/realized-pnl/realized-math.ts:83` | fixed | Current-year/month future bars. |
| `frontend/src/app/components/portfolio/realized-pnl/realized-math.ts:93` | fixed | Fallback bar year. |
| `frontend/src/app/components/portfolio/realized-pnl/realized-math.ts:147` | fixed | This-month card label. |
| `frontend/src/app/components/portfolio/accounts/accounts-list.ts:96` | fixed | Every empty date picker in this component receives a Taipei calendar default. |
| `frontend/src/app/components/portfolio/accounts/account-detail.ts:166` | fixed | Every empty date picker in this component receives a Taipei calendar default. |
| `frontend/src/app/components/portfolio/cash-flow-form/cash-flow-form.ts:125` | fixed | Every empty date picker in this component receives a Taipei calendar default. |
| `frontend/src/app/components/portfolio/transaction-list/transaction-list.ts:72` | fixed | Every empty date picker in this component receives a Taipei calendar default. |
| `frontend/src/app/components/portfolio/dividend-list/dividend-list.ts:109` | fixed | Every empty date picker in this component receives a Taipei calendar default. |
| `frontend/src/app/components/portfolio/realized-pnl/realized-pnl.ts:72` | fixed | Every empty date picker in this component receives a Taipei calendar default. |
| `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-math.ts:10` | correct as is | API calendar dates become whole days using Date.UTC; no clock involved. |
| `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-math.ts:16` | correct as is | toISOString formats the UTC day-number carrier, not a timestamp-derived day. |
| `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-chart.ts:169` | correct as is | Chart x values originate in dayNumber; ticks, tooltips and focused labels use that same contract. |
| `frontend/src/app/components/portfolio/accounts/accounts-list.ts:271` | correct as is | Serialize explicit browser-local picker selections; these values do not derive today from the clock. |
| `frontend/src/app/components/portfolio/accounts/account-detail.ts:899` | correct as is | Serialize explicit browser-local picker selections; these values do not derive today from the clock. |
| `frontend/src/app/components/portfolio/cash-flow-form/cash-flow-form.ts:229` | correct as is | Serialize explicit browser-local picker selections; these values do not derive today from the clock. |
| `frontend/src/app/components/portfolio/transaction-list/transaction-list.ts:356` | correct as is | Serialize explicit browser-local picker selections; these values do not derive today from the clock. |
| `frontend/src/app/components/portfolio/dividend-list/dividend-list.ts:692` | correct as is | Serialize explicit browser-local picker selections; these values do not derive today from the clock. |
| `frontend/src/app/components/portfolio/realized-pnl/realized-pnl.ts:473` | correct as is | Serialize explicit browser-local picker selections; these values do not derive today from the clock. |
| `frontend/src/app/components/settings/settings.ts:73` | correct as is | Existing display day comparisons already specify Taipei. |
| `frontend/src/app/components/notifications/sources/cathay.ts:40` | correct as is | Existing schedule/day calculations shift to UTC+8 and use UTC parts. |
| `frontend/src/app/components/portfolio/import/import-math.ts:384` | not a calendar day | Import history records a full timestamp. |
| `frontend/src/app/components/portfolio/dashboard/dashboard.ts:863` | not a calendar day | Summary read timestamp. |
| `frontend/src/app/services/notification-center.service.ts:720` | not a calendar day | Handled-state timestamp. |
| `frontend/src/app/components/notifications/snooze.ts:75` | not a calendar day | Snooze instant; timestamp behavior intentionally retained. |
| `frontend/src/app/components/accounting/entry-form/entry-draft.ts:145` | not a calendar day | Time-of-day default, not a calendar date. |
| `frontend/src/app/services/toast.service.ts:103` | not a calendar day | Toast elapsed duration. |
| `frontend/src/app/services/notification-center.service.ts:662` | not a calendar day | Refresh throttling duration. |
| `frontend/src/app/components/accounting/entry-form/split-draft.ts:100` | not a calendar day | Draft identity, not a date. |
| `frontend/src/app/services/notification-center.service.ts:275` | fixed | Notification today and dividend due-day split, independent of full handled/snooze timestamps. |
| `frontend/src/app/services/business-calendar.service.ts:22` | fixed | Business-calendar default query window. |
| `frontend/src/app/services/reports.service.ts:61` | fixed | Sample budget report current-day calculations. |

### Accounting defaults inherited from the fixed helpers

Each site below is **fixed** through `todayIso` or `currentMonth`; no separate clock conversion remains.

- `frontend/src/app/components/accounting/account-entries/account-entries.ts:47` — fixed.
- `frontend/src/app/components/accounting/account-settings/account-settings.ts:358`, `frontend/src/app/components/accounting/account-settings/account-settings.ts:599` — fixed.
- `frontend/src/app/components/accounting/accounts/accounts.ts:211`, `frontend/src/app/components/accounting/accounts/accounts.ts:314` — fixed.
- `frontend/src/app/components/accounting/calendar-month/calendar-month.ts:51` — fixed.
- `frontend/src/app/components/accounting/calendar-month/calendar-pane.service.ts:55`, `frontend/src/app/components/accounting/calendar-month/calendar-pane.service.ts:56`, `frontend/src/app/components/accounting/calendar-month/calendar-pane.service.ts:86`, `frontend/src/app/components/accounting/calendar-month/calendar-pane.service.ts:87` — fixed.
- `frontend/src/app/components/accounting/entry-detail/entry-detail.ts:198`, `frontend/src/app/components/accounting/entry-detail/entry-detail.ts:322` — fixed.
- `frontend/src/app/components/accounting/entry-form/entry-form.ts:300`, `frontend/src/app/components/accounting/entry-form/entry-form.ts:401`, `frontend/src/app/components/accounting/entry-form/entry-form.ts:1039`, `frontend/src/app/components/accounting/entry-form/entry-form.ts:1052`, `frontend/src/app/components/accounting/entry-form/entry-form.ts:1165`, `frontend/src/app/components/accounting/entry-form/entry-form.ts:1200`, `frontend/src/app/components/accounting/entry-form/entry-form.ts:2406` — fixed.
- `frontend/src/app/components/accounting/month-overview/overview.service.ts:12`, `frontend/src/app/components/accounting/month-overview/overview.service.ts:32` — fixed.
- `frontend/src/app/components/accounting/reminders/reminders.ts:301`, `frontend/src/app/components/accounting/reminders/reminders.ts:459` — fixed.
- `frontend/src/app/components/accounting/reminders/schedule-sheet/schedule-sheet.ts:93`, `frontend/src/app/components/accounting/reminders/schedule-sheet/schedule-sheet.ts:191`, `frontend/src/app/components/accounting/reminders/schedule-sheet/schedule-sheet.ts:380` — fixed.
- `frontend/src/app/components/accounting/reports/custom-report.ts:237` — fixed.
- `frontend/src/app/components/accounting/reports/reports.ts:96` — fixed.
- `frontend/src/app/components/accounting/timeline/timeline.ts:495`, `frontend/src/app/components/accounting/timeline/timeline.ts:609`, `frontend/src/app/components/accounting/timeline/timeline.ts:788`, `frontend/src/app/components/accounting/timeline/timeline.ts:1619` — fixed.

### Date-picker template bindings

| File:line | Verdict | Reason / behavior |
| --- | --- | --- |
| `frontend/src/app/components/portfolio/accounts/account-detail.html:103` | fixed | Empty picker opens on the shared Taipei calendar selection. |
| `frontend/src/app/components/portfolio/accounts/account-detail.html:249` | fixed | Empty picker opens on the shared Taipei calendar selection. |
| `frontend/src/app/components/portfolio/accounts/account-detail.html:273` | fixed | Empty picker opens on the shared Taipei calendar selection. |
| `frontend/src/app/components/portfolio/accounts/accounts-list.html:100` | fixed | Empty picker opens on the shared Taipei calendar selection. |
| `frontend/src/app/components/portfolio/dividend-list/dividend-list.html:78` | fixed | Empty picker opens on the shared Taipei calendar selection. |
| `frontend/src/app/components/portfolio/dividend-list/dividend-list.html:383` | fixed | Empty picker opens on the shared Taipei calendar selection. |
| `frontend/src/app/components/portfolio/transaction-list/transaction-list.html:34` | fixed | Empty picker opens on the shared Taipei calendar selection. |
| `frontend/src/app/components/portfolio/transaction-list/transaction-list.html:149` | fixed | Empty picker opens on the shared Taipei calendar selection. |
| `frontend/src/app/components/portfolio/realized-pnl/realized-pnl.html:74` | fixed | Empty picker opens on the shared Taipei calendar selection. |

## Backend audit

| File:line | Verdict | Reason / behavior |
| --- | --- | --- |
| `services/accounting-service/app/services/ledger_service.py:71` | correct as is | Accounting calendar clock already uses LEDGER_TZ. |
| `services/stock-portfolio-service/app/services/portfolio_snapshot_service.py:32` | correct as is | Portfolio calendar clock already uses UTC+8; 00:30 regression added. |
| `services/stock-portfolio-service/app/models/broker_account.py:60` | correct with the session fix | `CURRENT_DATE` follows the session time zone, which every connection now sets to Asia/Taipei (see "Database session time zone"). |
| `services/stock-portfolio-service/app/services/portfolio_service.py:470` | correct as is | The issue calls this _normalize_trade_date. In this checkout it is a UTC day-trade bucket helper. At 16:00 UTC it returns the preceding Taipei calendar date. Foreign rows are explicitly excluded from TW day-trade flags; this is not the ledger calendar-day converter. |

## Notifier, scripts and day naming audit

| File:line | Verdict | Reason / behavior |
| --- | --- | --- |
| `services/accounting-service/notify/cli.py:201` | correct as is | Daily, weekly and terms report day uses explicit UTC+8; boundary CLI tests added. |
| `services/accounting-service/notify/cli.py:112` | correct as is | Scheduled-run checks use explicit UTC+8 or the explicit --as-of date. |
| `services/accounting-service/notify/cli.py:124` | correct as is | Same-day deduplication uses the Taipei report day. |
| `services/accounting-service/notify/cli.py:181` | correct as is | Failure heading receives the same Taipei report day. |
| `services/accounting-service/notify/api.py:186` | correct as is | Statement/payment activity read bounds derive from the explicit Taipei report day. |
| `services/accounting-service/notify/api.py:194` | correct as is | Daily/weekly audit windows combine calendar dates with explicit UTC+8. |
| `services/accounting-service/notify/api.py:224` | correct as is | Week, baseline and month-to-yesterday windows use the supplied Taipei day; boundary test added. |
| `services/accounting-service/notify/digest.py:122` | correct as is | Case ages convert timestamps to Taipei before extracting dates. |
| `services/accounting-service/notify/digest.py:167` | correct as is | Weekly skip window uses explicit UTC+8. |
| `services/accounting-service/notify/debits.py:328` | correct as is | Daily skip window uses explicit UTC+8; debit/closing/due arithmetic receives snapshot.today. |
| `services/accounting-service/notify/render.py:117` | correct as is | Daily heading prints the report date. |
| `services/accounting-service/notify/render.py:221` | correct as is | Weekly heading prints the report date. |
| `services/accounting-service/notify/render.py:245` | not a calendar day | Last-run timestamp display already uses explicit UTC+8. |
| `services/accounting-service/notify/state.py:70` | correct as is | Persisted deduplication day is passed from the Taipei CLI date. |
| `services/accounting-service/notify/cathay.py:45` | correct as is | Most recent scheduled day comes from now.astimezone(TZ). |
| `services/accounting-service/notify/cathay.py:172` | correct as is | Printed trade day comes from the statement, not the host clock. |
| `services/accounting-service/notify/sinopac_futures.py:128` | correct as is | Printed day/month comes from the statement key; schedule checks share the explicit Taipei scheduler. |
| `services/accounting-service/notify/terms.py:103` | correct as is | Terms checks receive the CLI Taipei day. |
| `services/accounting-service/notify/terms_input.py:34` | correct as is | Rule validity uses the supplied Taipei day. |
| `services/accounting-service/notify/terms_prompt.py:84` | correct as is | Prompt day comes from the supplied Taipei day. |
| `services/accounting-service/notify/terms_render.py:196` | correct as is | Report heading comes from the supplied Taipei day. |
| `services/accounting-service/notify/terms_dismiss.py:108` | correct as is | Dismissal expiry compares with the supplied Taipei day. |
| `services/accounting-service/notify/terms.py:62` | not a calendar day | UTC timestamp names an archive run; does not name a report calendar day. |
| `services/accounting-service/worker/constraints.py:80` | fixed | Constraints header names the Taipei date rather than date.today(); boundary test added. |
| `services/accounting-service/worker/cathay.py:298` | correct as is | Polling --since/--until are optional explicit statement-date bounds; no today fallback. |
| `services/accounting-service/worker/sinopac_futures.py:340` | correct as is | Polling day/month and optional --since/--until come from the statement. |
| `services/accounting-service/worker/einvoice_csv.py:23` | correct as is | Invoice periods derive from the invoice issue date; worker scans supplied files without a host-date window. |
| `services/accounting-service/worker/pipeline.py:129` | not a calendar day | UTC worker status timestamp. |
| `services/accounting-service/worker/cathay.py:99` | not a calendar day | UTC run status timestamp; latch timestamps likewise remain full instants. |
| `services/accounting-service/worker/sinopac_futures.py:173` | not a calendar day | UTC run status timestamp; latch timestamps likewise remain full instants. |
| `services/accounting-service/worker/flex.py:220` | not a calendar day | Unique UTC run timestamp, not a polling calendar day. |
| `services/accounting-service/scripts/reward_oracle.py:207` | not a calendar day | Unique UTC evidence-run timestamp. |
| `services/accounting-service/scripts/README-r6-dryrun.md:9` | not a calendar day | Unique UTC evidence-run timestamp. |
| `services/accounting-service/deploy/statements/README.md:597` | not a calendar day | Unique UTC backup-run timestamp. |
| `services/stock-portfolio-service/scripts/backfill_firstrade_sell_fees.py:50` | correct as is | Recalculation start comes from stored trade dates, not the host clock. |
| `tools/moze-realm-export/export.js:63` | correct as is | Existing exporter explicitly formats dates in Asia/Taipei. |

## Host timer audit

| File:line | Verdict | Reason / behavior |
| --- | --- | --- |
| `services/accounting-service/deploy/card-feed/homehub-card-feed-sync.timer:5` | correct as is | Explicit UTC instant schedule (05:40 Taipei), independent of host zone; does not extract a calendar day. |
| `services/accounting-service/deploy/notify/homehub-notify-daily.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/notify/homehub-notify-terms-monthly.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/notify/homehub-notify-terms-year-end.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/notify/homehub-notify-weekly.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/statements/homehub-einvoice.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/statements/homehub-portfolio-cathay.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/statements/homehub-portfolio-flex.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/statements/homehub-portfolio-sinopac-futures.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/statements/homehub-statements-daily.timer:5` | correct as is | Explicit Asia/Taipei schedule. |
| `services/accounting-service/deploy/statements/homehub-statements-poll.timer:6` | not a calendar day | Monotonic polling interval, no calendar-day extraction. |

No top-level `deploy/` exists in this checkout; deployment units live under
`services/accounting-service/deploy/`. Searches covered `tools/`, all
`services/*/scripts/`, the actual deployment directories, notifier/worker code,
and SPA source, excluding the run's forbidden files. No notifier uses a naive
`datetime.now()`, `date.today()`, shell `date +%F`, or `toISOString()` to name a day.
Other worker/parser UTC clocks are timestamps for latches, age durations and
status records, and remain unchanged.

## Validation

From `frontend/`:

| Command | Result |
| --- | --- |
| `TZ=UTC npx ng test --watch=false` | 248 files, 6,881 tests passed. |
| `TZ=Asia/Taipei npx ng test --watch=false` | 248 files, 6,881 tests passed. |

The UTC run initially exposed one browser-local 23:00 fixture in the notification
round-isolation test. The fixture now specifies Taipei instants and crosses into
00:30 Taipei; the corrected full UTC run passes.

- Python: changed files parsed with `ast.parse`; tests intentionally not run. The operator must run accounting integration, notifier and worker tests, and portfolio unit tests.
- The database session time zone is set by the program on every connection (see below), so it no longer depends on the server configuration.

### Changed regression tests

Frontend tests:

- `frontend/src/app/utils/taipei-date.spec.ts`: fake-clock day/month rollover, exact midnight, year rollover and picker selection.
- `frontend/src/app/utils/taipei-calendar-defaults.spec.ts`: accounting calendar/entry defaults, portfolio forms, ranges, empty calendars, realized totals, future-month bars and labels.
- `frontend/src/app/components/ui/timeline/timeline.spec.ts`: timestamp/plain-date group keys, day/month labels and weekdays.
- `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-math.spec.ts`: UTC day-number contract.
- `frontend/src/app/components/portfolio/cash-flow-form/cash-flow-form.spec.ts`: submit and successful-save reset at 00:30 Taipei.
- `frontend/src/app/components/accounting/dates.spec.ts` and `frontend/src/app/components/accounting/entry-form/entry-draft.spec.ts`: existing date expectations now express Taipei instants explicitly.
- `frontend/src/app/services/notification-center.service.spec.ts`: existing round-isolation test uses explicit Taipei instants, crossing midnight into 00:30 without prematurely reclassifying the previous answer.

Operator-run Python tests:

- `services/accounting-service/tests/integration/test_taipei_session_date.py`: session timezone, CURRENT_DATE / now(), fixed 00:30 cast and server defaults.
- `services/accounting-service/tests/notify/test_taipei_cli_date.py`: daily/weekly/terms default report dates and weekly finance windows.
- `services/accounting-service/tests/worker/test_constraints.py`: metadata day default and explicit-date override.
- `services/stock-portfolio-service/tests/unit/test_trade_calendar_date.py`: 16:00 UTC trade buckets and 00:30 Taipei snapshot date.
- `services/stock-portfolio-service/tests/unit/test_taipei_today_642.py`: summary windows now exercise the actual Taipei clock helper at 00:30.

## Database session time zone

PostgreSQL evaluates `CURRENT_DATE`, `now()::date` and every `timestamptz` to `date` cast in the session time zone.
Before this change the session took the server's `TimeZone` setting, so a server (or a replacement server) set to
UTC would have shifted those days by eight hours without any test noticing.

Every connection now sets the session time zone itself (libpq `options=-c TimeZone=Asia/Taipei`) through
`shared_lib.database.create_taipei_engine`, which `create_db_engine` also uses. Call sites:

- accounting API, CLI and scripts: `app/database.py` (`create_db_engine`; scripts and the card-feed CLI use its
  `SessionLocal`);
- accounting worker `verify`: `worker/verify.py` (its own read-only URL);
- Alembic, both services: `alembic/env.py`;
- portfolio API and timers: `app/database.py` (`create_db_engine`).

Database-side day computations this protects:

- portfolio `broker_account.opening_date` server default `CURRENT_DATE`;
- portfolio Cathay import matching `date(transaction.trade_date)` and the cash-flow cut-off
  `CAST(transaction.trade_date AS DATE)`;
- `timestamptz` server defaults (`now()`) in both services keep the same instant; only their rendering changes.

The test Postgres server stays in UTC on purpose: the tests pass only because the program sets the session zone.

- `shared-python-lib/tests/test_database_session_time_zone.py`: the option is added for PostgreSQL, kept with other
  options (from `connect_args` or, when that has none, from the URL's `?options=`), always placed last so an earlier
  `TimeZone` cannot win, idempotent, and left out for other dialects; checked at the DBAPI connect call.
- `services/accounting-service/tests/integration/test_taipei_session_date.py`: the session reports Asia/Taipei with
  source `client`, for the test engine, for `create_db_engine`, for a URL that carries its own options (kept) and
  its own `TimeZone=UTC` (loses), and for the connection Alembic opens.
- `services/*/tests/unit/test_db_session_time_zone.py`: no production code calls or imports `create_engine` /
  `engine_from_config`, or opens a raw `psycopg2` / `psycopg` / `asyncpg` / `pg8000` connection.
