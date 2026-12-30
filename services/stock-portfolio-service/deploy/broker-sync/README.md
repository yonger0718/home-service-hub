# Broker sync operator runbook (Schwab via Plaid)

Run all CLI commands from `services/stock-portfolio-service` using that service's virtual environment. Both the running service and the CLI read the **repository-root `.env`** (`services/stock-portfolio-service/app/database.py` loads `../../../.env`, and `ecosystem.config.js` sets `env_file: '../../.env'` for `stock-portfolio-service`).

## 1. What this is

- **One Plaid connection per broker:** each connection row tracks one Plaid Item for a ledger broker (for example `SCHWAB`, `purpose=brokerage`).
- **Scheduled sync job:** `broker_sync` (`run_broker_sync` in `app/services/scheduler.py`) runs inside the service's in-process scheduler every day at **18:30 `Asia/Taipei`**. It fetches transactions and holdings into staging tables only; it never writes directly to the ledger (posting is a separate `post` step).
- **Switches (both must be on for scheduled syncs; configured in the repository-root `.env` that `pm2` loads for the service):**
  1. `SCHEDULER_ENABLED` (default `true`; `false`, `0`, or `no` disables the whole scheduler).
  2. `BROKER_SYNC_ENABLED` (default off; read by `app/services/broker_sync/settings.py` and `scheduler.py` — enabled only when set to `1`, `true`, `yes`, or `on`, case-insensitive).
- **Other settings read at runtime:** `BROKER_TOKEN_KEY_FILE` (required, no default; key file for encrypting/decrypting stored tokens, mode 600, kept out of database backups), `PLAID_ENV` (`sandbox` or `production`, default `sandbox`), `PLAID_CLIENT_ID`, `PLAID_SECRET` (production) or `PLAID_SANDBOX_SECRET` (sandbox), and optionally `BROKER_FILE_UPLOAD_ALLOWED` (comma-separated broker names whose file uploads stay open; empty means none).
- **Per-connection `automatic` state:** `status` prints `automatic=True` or `automatic=False`. The scheduled `broker_sync` job syncs only `active` connections whose `automatic` flag is `True`.

## 2. Daily reading

Check connection state and recent sync runs:

```bash
python -m app.cli.broker_sync status
python -m app.cli.broker_sync runs --connection <id>
python -m app.cli.broker_sync runs --connection <id> --limit 20
```

Fields printed by `status`:

- `id`: connection id passed to `--connection <id>`.
- `broker`: ledger broker value (for example `SCHWAB`).
- `environment`: `sandbox` or `production`.
- `purpose`: connection purpose (default `brokerage`).
- `status`: connection state (`pending`, `choice_pending`, `unverified`, `active`, `login_required`, or `disabled`).
- `automatic`: whether the daily `broker_sync` job includes this connection (`True` or `False`).
- `history`: history confirmation state (`partial` or `complete`).
- `last_sync`: ISO timestamp of the last sync, or `-`.
- `last_error`: last Plaid/sync error code, or `-`.
- `accounts`: `enabled/total` accounts on the connection.
- `consent_expires`: `YYYY-MM-DD`, `not-provided(the source gave no date; this does not mean it never expires)`, or `not-checked-yet`.

Fields printed by `runs --connection <id>`:

- `run`: sync run id.
- `kind`: fetch kind.
- `window`: fetched date range (`YYYY-MM-DD..YYYY-MM-DD`), or `-`.
- `started`: ISO timestamp when the run began, or `-`.
- `result`: run outcome (for example `ok`), or `-`.
- `error`: error code, or `-`.
- `seen` / `new` / `changed` / `errors`: staged row counts (`rows_seen`, `rows_new`, `rows_changed`, `rows_error`).
- `earliest`: earliest transaction date seen in the run, or `-`.
- `complete_fetch`: whether the fetch completed without truncation or error (`True` or `False`).
- `GAP=YYYY-MM-DD..YYYY-MM-DD` (shown only when present): date range that could not be fetched because the last successful sync was more than 24 months back; history is set back to `partial` and the gap must be filled from broker statements.

For a manual fetch outside the daily schedule:

```bash
python -m app.cli.broker_sync sync --connection <id>
python -m app.cli.broker_sync sync --connection <id> --wait
```

`--wait` retries while Plaid answers `PRODUCT_NOT_READY`.

## 3. Identify a connection before acting on it

Before revoking or disabling anything, confirm which local connection matches the one at Plaid:

```bash
python -m app.cli.broker_sync status
python -m app.cli.broker_sync accounts --connection <id>
```

What these show:

- `status` gives `id`, `broker`, `environment`, `purpose`, `status`, `automatic`, `last_sync`, and `accounts` count.
- `accounts --connection <id>` gives each account's row number (`account=<account-row>`), last digits (`mask=0000`), `name`, `type`, `subtype`, `enabled` state, and `NO LONGER SHARED` if the account was unshared at the broker.
- **Institution id and created date:** `status` and `accounts` do not print `institution_id` or the connection's created date, and there is no read-only CLI command for them (`runs --connection <id>` is read-only and shows the `started` timestamps of past sync runs). Do **not** run `verify` for read-only identification: `verify` calls Plaid and writes connection state (including potentially changing `automatic`, `status`, and account rows). If you need the exact created date or stored `institution_id` locally without calling Plaid, inspect only the non-secret metadata columns of the connection row in the database (never select or print the stored encrypted fields `access_token_enc`, `item_id_enc`, or `link_token_enc`).

Before any revoke or disable, match these details — broker/institution, connected date, and account names with last digits (for example `mask=0000`) — against the connection listed at `https://my.plaid.com` so the right connection is stopped.

## 4. Stopping the connection and its billing

This is the decided way to stop a connection and end Plaid subscription billing:

1. **Owner revokes at Plaid (`https://my.plaid.com`):** the owner signs in to `https://my.plaid.com`, matches the connection (institution, connected date, account last digits), and revokes access (end-user revoke). This ends the Plaid Item and stops its subscription billing.
2. **Never call `/item/remove`:** this service never calls `/item/remove`; it is not on the endpoint allow-list and there is no command for this. Do not add one.
3. **Stop the local scheduled job:**
   - Set `BROKER_SYNC_ENABLED=false` (or `0`, or remove/leave it unset) in the **repository-root `.env`** (the `.env` `pm2` loads for `stock-portfolio-service` via `env_file: '../../.env'` in `ecosystem.config.js` and the service/CLI loads via `../../../.env` in `services/stock-portfolio-service/app/database.py`). `settings.py` and `scheduler.py` only enable the job for `1`, `true`, `yes`, or `on`.
   - Restart the service under `pm2` (check the process name with `pm2 list`, then run `pm2 restart <process-name>`).
   - After the next 18:30 `Asia/Taipei` window, check that no new sync ran:

     ```bash
     python -m app.cli.broker_sync status
     python -m app.cli.broker_sync runs --connection <id>
     ```

4. **Optional per-connection steps:**
   - **Turn `automatic` off on one connection:** no CLI command turns `automatic` off for one connection on purpose (`status` only displays `automatic`; `verify` calls Plaid and can write `automatic` as a side effect of verifying an Item, not as a switch to disable one connection). Setting `BROKER_SYNC_ENABLED=false` in the repository-root `.env` stops scheduled syncs for the whole service.
   - **Disable accounts on the connection** (optional, using the `account=` row number from `accounts --connection <id>`):

     ```bash
     python -m app.cli.broker_sync accounts --connection <id> --disable <account-row>
     ```

5. **Stored credentials and connection row:** the stored encrypted fields (`access_token_enc`, `item_id_enc`, and `link_token_enc` — never read or print them) are encrypted with `BROKER_TOKEN_KEY_FILE`, and the stored access token is useless after the revoke at Plaid. There is no command for deleting a connection row — leave the row in place so sync and audit history stay intact unless the owner explicitly decides otherwise.

## 5. Re-login (`relink`) and consent expiry

When Plaid requires the owner to sign in again, `status` shows `status=login_required` (if `verify --connection <id>` is run, it calls Plaid — which writes connection state and may change `automatic` — and reports `login_required` and `repair: relink, let the person log in again, then verify`).

1. Generate an update-mode Hosted Link URL directly in an interactive terminal (the command refuses to run if stdout is redirected to a file, pipe, or log):

   ```bash
   python -m app.cli.broker_sync relink --connection <id>
   ```

2. The owner completes login through that URL.
3. Verify the repaired connection (do **not** run `complete`, and do **not** run `link` — `relink` repairs the existing Item in place and keeps the stored token). `verify` calls Plaid, updates stored connection and account state, and may change `automatic` (for example, setting `automatic=True` on a verified production connection when no other connection for that broker is automatic, or `automatic=False` if the institution check fails):

   ```bash
   python -m app.cli.broker_sync verify --connection <id>
   ```

4. When `verify` restores a connection from `login_required`, run a sync next (it starts 14 days before the last successful sync and reports a `GAP` if that is more than 24 months back):

   ```bash
   python -m app.cli.broker_sync sync --connection <id>
   ```

To change which accounts of the same login are shared, pass `--select-accounts`:

```bash
python -m app.cli.broker_sync relink --connection <id> --select-accounts
```

The command prints every currently enabled account first because the account selection screen starts empty. Tick every already-shared account again (any account left unticked becomes unshared and disabled on `verify`) and leave every "additional information" box unchecked. Then run `verify --connection <id>` (this calls Plaid, updates account state, and may change `automatic`); any newly shared account is stored disabled until enabled with `accounts --connection <id> --enable <account-row>`.

**Consent expiry and reminders:**

- `status` displays the stored `consent_expires` locally, while `verify` calls Plaid (updating connection state and potentially `automatic`) and prints the refreshed `consent_expires`: either a `YYYY-MM-DD` date returned by Plaid, `not-provided(the source gave no date; this does not mean it never expires)`, or `not-checked-yet`.
- During the daily `broker_sync` run, the scheduler checks consent expiry and records sent reminders (`consent_reminders` in the `broker_sync.finished` summary) when Plaid supplies a `consent_expires` date. If `consent_expires` is `not-provided`, Plaid gave no advance date and the connection can still move to `login_required` without warning.

## 6. What never to do

- **Never paste secrets, tokens, or link URLs anywhere** (chat, issues, PRs, commits, or logs): this includes `PLAID_CLIENT_ID`, `PLAID_SECRET`, `PLAID_SANDBOX_SECRET`, access tokens, Hosted Link URLs, and stored encrypted database fields (`access_token_enc`, `item_id_enc`, `link_token_enc` — never read or print them).
- **Never print or copy the key file** (`BROKER_TOKEN_KEY_FILE`), never commit it, and keep it out of database backups.
- **Never run against the wrong database or Plaid environment:** `app.cli.broker_sync` does not print which database it is connected to before running (`SessionLocal` loads the repository-root `.env` via `app/database.py`, the same `.env` `pm2` loads via `ecosystem.config.js`). Always run from the intended service directory with its virtual environment and check `status` first (confirming `environment=production` or `sandbox` and the expected connections) before running any write or Plaid-calling command.
- **Never run `link` (or `link --new-production-item`) to fix an expired login:** that creates a new billable Plaid Item. Use `relink` followed by `verify`.
- **Never add or call `/item/remove`.**
