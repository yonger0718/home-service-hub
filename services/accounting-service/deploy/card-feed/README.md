# Card feed connection CLI and sync timer

Not installed and not enabled by anything in this repository. Two switches, both off by default:

1. The systemd user units are only copied to `~/.config/systemd/user/` and
   `systemctl --user enable --now homehub-card-feed-sync.timer` is only run by the owner, after a production
   connection exists, its history is confirmed, and it is set automatic.
2. `CARD_FEED_SYNC_ENABLED` (in the accounting service's `.env`) must be `1`; without it `run-scheduled` prints one
   line and fetches nothing (and sends no consent reminders), before any key file or credential is read.

Settings read by the CLI and job: `CARD_FEED_SYNC_ENABLED` (default off), `CARD_FEED_TOKEN_KEY_FILE` (no default;
a mode-600 file owned by the API user, kept out of database backups), `PLAID_ENV` (default `sandbox`),
`PLAID_CLIENT_ID`, `PLAID_SECRET` / `PLAID_SANDBOX_SECRET`.

The units are user units of the user that runs the accounting API. `WorkingDirectory` and `ExecStart` are the
production directory and virtual environment of the API's own unit (`%h/workspace/home-hub/services/accounting-service`),
so the job runs the code and reads the `.env` the API runs.

## Connection setup order

Run from `services/accounting-service` in an interactive terminal:

1. Generate the token key file (once; refuses to overwrite an existing file; prints only the path and `created`):

       python -m app.cli.card_feed keygen

2. Start a Hosted Link session (`products=["transactions"]`, `transactions.days_requested=730`, no optional or
   additional products; prints the URL only to a terminal; production requires `--production-ok`):

       python -m app.cli.card_feed link --label "Example Card"
       python -m app.cli.card_feed link --label "Example Card" --production-ok

   At the login page select only the card account(s), leave optional information boxes unchecked, and log in once.

3. Complete the session (exchanges the public token, stores encrypted `access_token` and `item_id` FIRST, then
   verifies — store-then-verify):

       python -m app.cli.card_feed complete --connection 1

4. Re-verify an existing connection (checks products are exactly `transactions`, records `consent_expires_at` or
   NULL when the provider gives none, upserts accounts disabled by default, prints account names and masks only):

       python -m app.cli.card_feed verify --connection 1

5. Inspect, map, and enable card accounts (only `credit` accounts mapped to a ledger credit card account may be
   enabled; each ledger account may map to at most one provider account; enabling an account after a cursor is
   stored resets the cursor so the next sync reads from the beginning):

       python -m app.cli.card_feed accounts --connection 1
       python -m app.cli.card_feed accounts --connection 1 --map acct-0000-01=1 --enable acct-0000-01
       python -m app.cli.card_feed accounts --connection 1 --disable acct-0000-01

6. Run the initial sync (staging only; waits while `NOT_READY` when `--wait` is given):

       python -m app.cli.card_feed sync --connection 1 --wait

7. Confirm history complete once the provider has reported `HISTORICAL_UPDATE_COMPLETE` (refused before ready):

       python -m app.cli.card_feed confirm-history --connection 1

8. Switch scheduled syncing on or off (active production connections only):

       python -m app.cli.card_feed set-automatic --connection 1 --on
       python -m app.cli.card_feed set-automatic --connection 1 --off

## Ongoing operations and maintenance

- Check connection status, consent expiry (date or `未知`), automatic state, history status, enabled accounts
  (name and mask), and staged row counts:

      python -m app.cli.card_feed status

- Repair login or update shared accounts without creating a new Item (terminal only; run `verify`, never `complete`,
  afterwards):

      python -m app.cli.card_feed relink --connection 1 [--select-accounts]

- Prune old raw `/transactions/sync` response bodies (default 90 days; touches `feed_sync_raw` only):

      python -m app.cli.card_feed prune-raw [--days 90]

- Scheduled timer entry point (gated by `CARD_FEED_SYNC_ENABLED`; checks consent reminders at 30 / 7 / 1 days
  before expiry — once per threshold per expiry date, resetting if the date changes, never when expiry is `未知` —
  then syncs active automatic connections):

      python -m app.cli.card_feed run-scheduled

## Stopping a connection and its billing

A connection is stopped by revoking access at https://my.plaid.com. The service never calls `/item/remove`
(there is no CLI command for it, and none is to be added).

1. Identify the connection first so the right Item is revoked:

       python -m app.cli.card_feed status
       python -m app.cli.card_feed accounts --connection 1

   `status` lists every connection (id, owner label, environment, `status`, `automatic`, `last_sync`, and account
   names/last digits such as `..0000`); `accounts --connection 1` lists that connection's accounts with their names
   and last digits (`..0000`). Neither command prints a provider institution field or created/linked date, so match
   the institution/label, your connected date, and the card's last digits (`..0000`) with the connection listed at
   https://my.plaid.com.

2. The owner revokes access at https://my.plaid.com. This ends the Item and its subscription billing. Never call
   `/item/remove`.

3. Stop the local side — turn automatic sync off, stop and disable the sync timer (if no other automatic connection
   needs it, and optionally turn `CARD_FEED_SYNC_ENABLED` off in the accounting service's `.env`), then verify with
   `status` that `automatic=no` and `last_sync` shows no new sync:

       python -m app.cli.card_feed set-automatic --connection 1 --off
       systemctl --user disable --now homehub-card-feed-sync.timer
       python -m app.cli.card_feed status

4. Stored credentials stay encrypted and unused. There is no CLI command to delete the connection row; leave it in
   place unless the owner decides otherwise.

## Safety rules

- Endpoint allow-list (`settings.ALLOWED_PATHS`): `/link/token/create`, `/link/token/get`,
  `/item/public_token/exchange`, `/item/get`, `/accounts/get`, `/transactions/sync`. Any other path is refused
  before a request is sent.
- Link and token-exchange responses are never written to `feed_sync_raw` or logged; only `/transactions/sync` pages
  are stored raw. Tokens, item ids, credentials, and request bodies are never printed or logged.
- Every database command prints the resolved database name first (the accounting `.env` loads with `override=True`).
- The CLI and scheduled job write to `feed_*` tables only and never write to the ledger.
