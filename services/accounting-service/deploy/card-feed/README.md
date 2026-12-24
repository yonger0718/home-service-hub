# Card feed sync timer

Not installed and not enabled by anything in this repository. Two switches, both off by default:

1. The units are only copied to `~/.config/systemd/user/` and `systemctl --user enable --now homehub-card-feed-sync.timer`
   is only run by the owner, after a production connection exists, its history is confirmed and it is set automatic.
2. `CARD_FEED_SYNC_ENABLED` (in the accounting service's `.env`) must be `1`; without it `run-scheduled` prints one
   line and fetches nothing, before any key file or credential is read.

Settings read by the job: `CARD_FEED_SYNC_ENABLED` (default off), `CARD_FEED_TOKEN_KEY_FILE` (no default; a file of
the API user, mode 600, kept out of database backups), `PLAID_ENV` (default `sandbox`), `PLAID_CLIENT_ID`,
`PLAID_SECRET` / `PLAID_SANDBOX_SECRET`.

The units are user units of the user that runs the accounting API. `WorkingDirectory` and `ExecStart` are the
production directory and virtual environment of the API's own unit (`%h/workspace/home-hub/services/accounting-service`),
so the job runs the code and reads the `.env` the API runs. Manual commands, from that directory:

    python -m app.cli.card_feed status
    python -m app.cli.card_feed sync --connection N [--wait]

The job writes to `feed_*` tables only; it never reads or writes the ledger.
