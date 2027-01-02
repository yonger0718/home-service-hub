"""Ops command line of the card feed: keygen, connection lifecycle, accounts, status, sync, and maintenance.

    python -m app.cli.card_feed keygen
    python -m app.cli.card_feed link --label NAME [--production-ok]
    python -m app.cli.card_feed complete --connection N
    python -m app.cli.card_feed verify --connection N
    python -m app.cli.card_feed relink --connection N [--select-accounts]
    python -m app.cli.card_feed accounts --connection N [--map SRC=LEDGER] [--handover-date YYYY-MM-DD] [--enable SRC | --disable SRC]
    python -m app.cli.card_feed confirm-history --connection N
    python -m app.cli.card_feed set-automatic --connection N --on|--off
    python -m app.cli.card_feed prune-raw [--days 90]
    python -m app.cli.card_feed status
    python -m app.cli.card_feed sync --connection N [--wait]
    python -m app.cli.card_feed match --connection N [--dry-run]
    python -m app.cli.card_feed review-link --row N --entry M
    python -m app.cli.card_feed review-ignore --row N --reason TEXT
    python -m app.cli.card_feed review-reopen --row N
    python -m app.cli.card_feed run-scheduled

Every database command prints the database it is talking to first. Nothing printed here holds a token, an item id,
a secret or a transaction: counts, states, names/masks and error codes only.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timezone
from typing import TextIO

import sqlalchemy as sa
from shared_lib.plaid_link.cipher import KeyFileError, TokenCipher, TokenDecryptError
from shared_lib.plaid_link.client import PlaidApiError, PlaidTransportError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.card_feed import FeedConnection, FeedConnectionAccount, FeedTransaction
from app.services.card_feed import settings
from app.services.card_feed.actions import (
    ignore as review_ignore,
    link as review_link,
    reopen as review_reopen,
)
from app.services.card_feed.connections import (
    DEFAULT_PRUNE_DAYS,
    AccountConfigError,
    CardFeedError,
    CompleteResult,
    VerifyResult,
    complete_link,
    confirm_history,
    create_key_file,
    list_connection_accounts,
    list_connections,
    map_account,
    preflight,
    prune_raw,
    set_account_enabled,
    set_automatic,
    start_link,
    start_relink,
    verify,
)
from app.services.card_feed.matcher import MatchSummary, match_connection
from app.services.card_feed.source import PlaidCardSource
from app.services.card_feed.sync import SyncResult, sync_all, sync_connection
from app.services.errors import ConflictError, NotFoundError, ValidationError

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2

NOT_A_TERMINAL = (
    "error: the login address is shown on a terminal only. The output of this command is going "
    "somewhere else (a file, a pipe, a log), so nothing was created. Run it directly in a terminal."
)

LOGIN_REMINDER = (
    "At the login page select the card account(s) only and leave optional information boxes unchecked.\n"
    "Log in through this link ONE time only: each extra login creates another Item.\n"
    "Run `complete --connection {connection_id}` right after logging in."
)


def _is_terminal(stream: TextIO) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli.card_feed", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("keygen", help="create the token key file at CARD_FEED_TOKEN_KEY_FILE (mode 600)")

    p_link = commands.add_parser("link", help="create a pending connection and a Hosted Link URL")
    p_link.add_argument("--label", required=True, help="owner label for the card issuer (1-32 chars)")
    p_link.add_argument(
        "--production-ok",
        action="store_true",
        help="confirm creation of a new production Plaid Item",
    )

    p_complete = commands.add_parser("complete", help="exchange the link session token, store encrypted, and verify")
    p_complete.add_argument("--connection", type=int, required=True)

    p_verify = commands.add_parser("verify", help="verify Item products, consent expiry, and accounts")
    p_verify.add_argument("--connection", type=int, required=True)

    p_relink = commands.add_parser("relink", help="create an update-mode Hosted Link URL (no new Item)")
    p_relink.add_argument("--connection", type=int, required=True)
    p_relink.add_argument(
        "--select-accounts",
        action="store_true",
        help="show account selection again on the existing Item",
    )

    p_accounts = commands.add_parser("accounts", help="list, map, enable or disable accounts on a connection")
    p_accounts.add_argument("--connection", type=int, required=True)
    p_accounts.add_argument(
        "--map",
        dest="map_spec",
        metavar="SOURCE_ID=LEDGER_ACCOUNT_ID",
        help="map a provider account id to a ledger credit card account id",
    )
    p_accounts.add_argument(
        "--handover-date",
        dest="handover_date",
        metavar="YYYY-MM-DD",
        help="cutoff date when re-mapping a card to a new connection (default: old connection's last sync - 7 days)",
    )
    toggle = p_accounts.add_mutually_exclusive_group()
    toggle.add_argument("--enable", dest="enable_source_id", metavar="SOURCE_ID", help="enable a credit account")
    toggle.add_argument("--disable", dest="disable_source_id", metavar="SOURCE_ID", help="disable an account")

    p_confirm = commands.add_parser("confirm-history", help="confirm initial transaction history complete")
    p_confirm.add_argument("--connection", type=int, required=True)

    p_auto = commands.add_parser("set-automatic", help="enable or disable scheduled syncing for a connection")
    p_auto.add_argument("--connection", type=int, required=True)
    auto_group = p_auto.add_mutually_exclusive_group(required=True)
    auto_group.add_argument("--on", action="store_true", help="enable scheduled sync for this connection")
    auto_group.add_argument("--off", action="store_true", help="disable scheduled sync for this connection")

    p_prune = commands.add_parser("prune-raw", help="delete feed_sync_raw rows older than N days")
    p_prune.add_argument("--days", type=int, default=DEFAULT_PRUNE_DAYS, help="retention age in days (default: 90)")

    commands.add_parser("status", help="connections, their accounts and what is staged")
    sync = commands.add_parser("sync", help="one run for one connection, now")
    sync.add_argument("--connection", type=int, required=True)
    sync.add_argument("--wait", action="store_true", help="keep looking while the provider is not ready")
    p_match = commands.add_parser("match", help="match staged feed rows against the ledger")
    p_match.add_argument("--connection", type=int, required=True)
    p_match.add_argument(
        "--dry-run",
        action="store_true",
        help="compute resulting state/reason counts and roll back without writing",
    )
    p_rlink = commands.add_parser("review-link", help="link a review/staged feed row to an existing ledger entry")
    p_rlink.add_argument("--row", type=int, required=True, help="feed_transaction id")
    p_rlink.add_argument("--entry", type=int, required=True, help="existing ledger_entry id")
    p_rignore = commands.add_parser("review-ignore", help="ignore a review feed row with a reason")
    p_rignore.add_argument("--row", type=int, required=True, help="feed_transaction id")
    p_rignore.add_argument("--reason", required=True, help="ignore reason (1-500 chars after trim)")
    p_rreopen = commands.add_parser("review-reopen", help="reopen a matched or ignored feed row back to review")
    p_rreopen.add_argument("--row", type=int, required=True, help="feed_transaction id")
    commands.add_parser("run-scheduled", help="what the timer runs: every automatic connection, if enabled")
    return parser


def _database_line(db: Session) -> str:
    url = db.get_bind().engine.url
    return f"database: {url.database} @ {url.host}:{url.port}"


def _yes_no(value: object) -> str:
    return "yes" if value else "no"


def _consent_text(connection: FeedConnection) -> str:
    """Consent expiry date (ISO) or 未知 when NULL."""
    if connection.consent_expires_at is None:
        return "未知"
    expires = connection.consent_expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires.astimezone(timezone.utc).date().isoformat()


def _cmd_status(db: Session, environ: Mapping[str, str] | None, out: TextIO) -> int:
    print(f"scheduled sync: {'enabled' if settings.is_sync_enabled(environ) else 'disabled'}", file=out)
    connections = db.query(FeedConnection).order_by(FeedConnection.id).all()
    if not connections:
        print("no connections", file=out)
        return EXIT_OK
    for connection in connections:
        print(
            f"connection {connection.id}: {connection.label} [{connection.environment}] status={connection.status} "
            f"automatic={_yes_no(connection.automatic)} history={connection.history_status} "
            f"provider_history={connection.update_status or '-'} cursor={_yes_no(connection.sync_cursor)} "
            f"consent_expires={_consent_text(connection)} "
            f"last_sync={connection.last_sync_at.isoformat() if connection.last_sync_at else '-'} "
            f"last_error={connection.last_error_code or '-'}",
            file=out,
        )
        accounts = (
            db.query(FeedConnectionAccount)
            .filter(FeedConnectionAccount.connection_id == connection.id)
            .order_by(FeedConnectionAccount.id)
            .all()
        )
        enabled_summary = ", ".join(
            f"{account.name or '-'} (..{account.mask or '?'})" for account in accounts if account.enabled
        ) or "-"
        print(f"  enabled_accounts: {enabled_summary}", file=out)
        for account in accounts:
            handover = f" handover_date={account.handover_date.isoformat()}" if account.handover_date else ""
            print(
                f"  account {account.id}: {account.name or '-'} (..{account.mask or '?'}) "
                f"{account.type}/{account.subtype or '-'} enabled={_yes_no(account.enabled)} "
                f"ledger_account={account.ledger_account_id or '-'}"
                f"{handover}"
                f"{' no longer shared' if account.unshared_at else ''}",
                file=out,
            )
        # What the owner needs before calling the history complete: how far back it goes and how much there is.
        total, earliest, removed = db.execute(
            sa.select(
                sa.func.count(FeedTransaction.id),
                sa.func.min(FeedTransaction.provider_date),
                sa.func.count(FeedTransaction.removed_at),
            ).where(FeedTransaction.connection_id == connection.id)
        ).one()
        states = db.execute(
            sa.select(FeedTransaction.state, sa.func.count())
            .where(FeedTransaction.connection_id == connection.id)
            .group_by(FeedTransaction.state)
            .order_by(FeedTransaction.state)
        ).all()
        by_state = " ".join(f"{state}={count}" for state, count in states) or "-"
        print(f"  rows: {total} earliest={earliest or '-'} removed={removed} states: {by_state}", file=out)
    return EXIT_OK


def _match_result_line(summary: MatchSummary) -> str:
    if summary.status == "already_running":
        return f"connection {summary.connection_id}: already_running"
    line = (
        f"connection {summary.connection_id}: {summary.status} "
        f"matched={summary.matched} staged={summary.staged} "
        f"staged_payments={summary.staged_payments} out_of_scope={summary.out_of_scope} "
        f"review={summary.review} links_dropped={summary.links_dropped} "
        f"resent_from_previous={summary.resent_from_previous}"
    )
    if summary.review_by_reason:
        reasons = " ".join(f"{reason}={count}" for reason, count in summary.review_by_reason)
        line += f" review_reasons: {reasons}"
    return line


def _result_line(result: SyncResult) -> str:
    line = (
        f"connection {result.connection_id}: {result.result} pages={result.pages} added={result.rows_added} "
        f"modified={result.rows_modified} removed={result.rows_removed} skipped={result.rows_skipped} "
        f"unreadable={result.rows_unreadable}"
    )
    if result.update_status:
        line += f" provider_history={result.update_status}"
    if result.error_code or result.reason:
        line += f" ({result.error_code or result.reason})"
    return line


def _print_verify_result(connection: FeedConnection, res: VerifyResult, out: TextIO) -> None:
    if res.status == "retry_later":
        print(
            f"connection {connection.id}: transient error ({res.error_code}); "
            f"stored token kept, status remains {connection.status}; run verify later",
            file=out,
        )
        return
    if res.status in ("unverified", "login_required"):
        print(f"connection {connection.id}: {res.status}; stored token kept", file=out)
        for problem in res.problems:
            print(f"  problem: {problem}", file=out)
        if res.status == "login_required":
            print(f"  repair: relink --connection {connection.id}, log in again, then verify", file=out)
        return
    print(
        f"connection {connection.id}: status={res.status} consent_expires={_consent_text(connection)} "
        f"accounts={res.accounts_enabled}/{res.accounts_total}",
        file=out,
    )
    for name, mask in res.accounts:
        print(f"  {name} (..{mask})", file=out)
    for name, mask in res.unshared_accounts:
        print(f"  no longer shared: {name} (..{mask})", file=out)
    if res.unshared_enabled_accounts:
        print("  WARNING: enabled account(s) are no longer shared and will stop syncing", file=out)
    for name, mask in res.disabled_non_credit_accounts:
        print(f"  disabled (no longer a credit account): {name} (..{mask})", file=out)
    if res.disabled_non_credit_accounts:
        print("  WARNING: enabled account(s) are no longer credit accounts and were disabled", file=out)
    if res.restored_from_login_required:
        print(f"  login repaired; next: sync --connection {connection.id}", file=out)


def _print_candidates(connection_id: int, result: CompleteResult, out: TextIO) -> None:
    print(
        f"connection {connection_id}: the link session returned more than one Item. "
        "Every token is stored; none is in use yet.",
        file=out,
    )
    for cand in result.candidates:
        if not cand.has_token:
            print(f"  connection={cand.connection_id}: no token stored yet", file=out)
            continue
        if cand.error_code:
            print(f"  connection={cand.connection_id}: token stored; details unavailable ({cand.error_code})", file=out)
            continue
        accounts = "; ".join(f"{name} (..{mask})" for name, mask in cand.accounts) or "-"
        print(f"  connection={cand.connection_id} accounts: {accounts}", file=out)
    if result.failed_exchanges:
        print(f"  {len(result.failed_exchanges)} exchange(s) failed ({', '.join(result.failed_exchanges)})", file=out)


def _require_connection(db: Session, connection_id: int, out: TextIO) -> FeedConnection | None:
    connection = db.get(FeedConnection, connection_id)
    if connection is None:
        print(f"connection {connection_id} not found", file=out)
        return None
    return connection


def _parse_map_spec(spec: str) -> tuple[str, int]:
    if "=" not in spec:
        raise AccountConfigError("--map must be in SOURCE_ID=LEDGER_ACCOUNT_ID form")
    source_id, raw_ledger_id = spec.rsplit("=", 1)
    source_id = source_id.strip()
    if not source_id:
        raise AccountConfigError("--map requires a non-empty SOURCE_ID")
    try:
        ledger_id = int(raw_ledger_id.strip())
    except ValueError:
        raise AccountConfigError("--map requires an integer LEDGER_ACCOUNT_ID") from None
    if ledger_id < 1:
        raise AccountConfigError("--map requires a positive LEDGER_ACCOUNT_ID")
    return source_id, ledger_id


def _parse_handover_date(raw: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        raise AccountConfigError("--handover-date must be in YYYY-MM-DD form") from None


def _format_account_line(account: FeedConnectionAccount) -> str:
    handover = f" handover_date={account.handover_date.isoformat()}" if account.handover_date else ""
    return (
        f"{account.source_account_id}  {account.name or '-'} (..{account.mask or '?'}) "
        f"{account.type or '-'}/{account.subtype or '-'} enabled={_yes_no(account.enabled)} "
        f"ledger_account={account.ledger_account_id or '-'}"
        f"{handover}"
        f"{' no longer shared' if account.unshared_at else ''}"
    )


def _cmd_accounts(db: Session, args: argparse.Namespace, out: TextIO) -> int:
    connection = _require_connection(db, args.connection, out)
    if connection is None:
        return EXIT_USAGE

    if args.handover_date is not None and args.map_spec is None:
        raise AccountConfigError("--handover-date requires --map")

    changed: list[FeedConnectionAccount] = []
    if args.map_spec is not None:
        source_id, ledger_id = _parse_map_spec(args.map_spec)
        explicit_handover = _parse_handover_date(args.handover_date) if args.handover_date is not None else None
        mapped = map_account(db, connection, source_id, ledger_id, handover_date=explicit_handover)
        if mapped.handover_date is not None and explicit_handover is None:
            print(
                f"connection {connection.id}: using default handover_date={mapped.handover_date.isoformat()}",
                file=out,
            )
        changed.append(mapped)
    if args.enable_source_id is not None:
        changed.append(set_account_enabled(db, connection, args.enable_source_id, True))
    elif args.disable_source_id is not None:
        changed.append(set_account_enabled(db, connection, args.disable_source_id, False))

    if changed:
        seen: set[int] = set()
        for account in changed:
            if account.id not in seen:
                seen.add(account.id)
                print(f"connection {connection.id}: {_format_account_line(account)}", file=out)
        return EXIT_OK

    accounts = list_connection_accounts(db, connection.id)
    if not accounts:
        print(f"connection {connection.id}: no accounts", file=out)
        return EXIT_OK
    for account in accounts:
        print(f"  {_format_account_line(account)}", file=out)
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    db_factory: Callable[[], Session] | None = None,
    source: PlaidCardSource | None = None,
    cipher: TokenCipher | None = None,
    environ: Mapping[str, str] | None = None,
    sleep: Callable[[float], None] | None = None,
    now: datetime | None = None,
    today: date | None = None,
    out: TextIO | None = None,
) -> int:
    args = _build_parser().parse_args(argv)
    out = out or sys.stdout

    if args.command == "keygen":
        try:
            path = create_key_file(environ)
            print(f"{path} created", file=out)
            return EXIT_OK
        except (settings.CardFeedConfigError, KeyFileError) as exc:
            print(f"error: {exc}", file=out)
            return EXIT_USAGE
        except Exception as exc:  # noqa: BLE001
            print(f"error: {type(exc).__name__}", file=out)
            return EXIT_FAILED

    if db_factory is None:
        from app.database import SessionLocal

        db_factory = SessionLocal

    db = db_factory()
    try:
        print(_database_line(db), file=out)
        if args.command == "status":
            return _cmd_status(db, environ, out)

        if args.command == "accounts":
            return _cmd_accounts(db, args, out)

        if args.command == "confirm-history":
            connection = _require_connection(db, args.connection, out)
            if connection is None:
                return EXIT_USAGE
            confirmed = confirm_history(db, connection)
            total, earliest = db.execute(
                sa.select(sa.func.count(FeedTransaction.id), sa.func.min(FeedTransaction.provider_date))
                .where(FeedTransaction.connection_id == confirmed.id)
            ).one()
            print(
                f"connection {confirmed.id}: history={confirmed.history_status} "
                f"confirmed_at={confirmed.history_confirmed_at.isoformat()} "
                f"rows={total} earliest={earliest or '-'}",
                file=out,
            )
            return EXIT_OK

        if args.command == "set-automatic":
            connection = _require_connection(db, args.connection, out)
            if connection is None:
                return EXIT_USAGE
            updated = set_automatic(db, connection, bool(args.on))
            print(f"connection {updated.id}: automatic={_yes_no(updated.automatic)}", file=out)
            return EXIT_OK

        if args.command == "prune-raw":
            deleted = prune_raw(db, days=args.days, now=now)
            print(f"pruned {deleted} raw row(s) older than {args.days} day(s)", file=out)
            return EXIT_OK

        if args.command == "match":
            connection = _require_connection(db, args.connection, out)
            if connection is None:
                return EXIT_USAGE
            summary = match_connection(db, connection, dry_run=args.dry_run, today=today)
            print(_match_result_line(summary), file=out)
            return EXIT_OK if summary.status in ("ok", "dry_run") else EXIT_FAILED

        if args.command == "review-link":
            item = review_link(db, args.row, args.entry, actor="cli")
            suffix = " amount_differs=yes" if item["amount_differs"] else ""
            print(
                f"row {item['id']}: state={item['state']} ledger_entry={item['ledger_entry_id']} "
                f"decided_by={item['decided_by']}{suffix}",
                file=out,
            )
            return EXIT_OK

        if args.command == "review-ignore":
            item = review_ignore(db, args.row, args.reason, actor="cli")
            print(
                f"row {item['id']}: state={item['state']} decided_by={item['decided_by']}",
                file=out,
            )
            return EXIT_OK

        if args.command == "review-reopen":
            item = review_reopen(db, args.row, actor="cli", today=today)
            print(
                f"row {item['id']}: state={item['state']} review_reason={item['reason'] or '-'} "
                f"hint_entry={item['hint_entry_id'] or '-'}",
                file=out,
            )
            return EXIT_OK

        if args.command == "run-scheduled" and not settings.is_sync_enabled(environ):
            # Before any key file or credential is read: an installed timer does nothing until the setting is on.
            print("scheduled sync is disabled (CARD_FEED_SYNC_ENABLED); nothing fetched", file=out)
            return EXIT_OK

        if args.command in ("link", "relink") and not _is_terminal(out):
            print(NOT_A_TERMINAL, file=out)
            return EXIT_USAGE

        source = source or PlaidCardSource(settings.build_client(environ=environ))
        cipher = cipher or settings.build_cipher(environ)

        if args.command == "link":
            if source.env == "production" and not args.production_ok:
                print(
                    "error: a production link creates a new Item; pass --production-ok to confirm",
                    file=out,
                )
                return EXIT_USAGE
            if source.env == "production":
                existing = list_connections(db)
                by_env = Counter(c.environment for c in existing)
                print(
                    f"existing connections: total={len(existing)} "
                    f"sandbox={by_env.get('sandbox', 0)} production={by_env.get('production', 0)}",
                    file=out,
                )
            conn = preflight(db, cipher, label=args.label, environment=source.env)
            url = start_link(db, source, cipher, conn, production_ok=args.production_ok)
            print(f"connection {conn.id} ({conn.label}, {conn.environment}):", file=out)
            print(url, file=out)
            print(LOGIN_REMINDER.format(connection_id=conn.id), file=out)
            return EXIT_OK

        if args.command == "complete":
            connection = _require_connection(db, args.connection, out)
            if connection is None:
                return EXIT_USAGE
            result = complete_link(db, source, cipher, connection, now=now)
            if result.status == "not_finished":
                print(f"connection {connection.id}: link session not finished yet", file=out)
                return EXIT_OK
            if result.status == "multiple_items":
                _print_candidates(connection.id, result, out)
                return EXIT_FAILED
            assert result.verify is not None
            _print_verify_result(connection, result.verify, out)
            return EXIT_OK if result.verify.status == "active" else EXIT_FAILED

        if args.command == "verify":
            connection = _require_connection(db, args.connection, out)
            if connection is None:
                return EXIT_USAGE
            res = verify(db, source, cipher, connection)
            _print_verify_result(connection, res, out)
            return EXIT_OK if res.status == "active" else EXIT_FAILED

        if args.command == "relink":
            connection = _require_connection(db, args.connection, out)
            if connection is None:
                return EXIT_USAGE
            url = start_relink(db, source, cipher, connection, select_accounts=args.select_accounts)
            print(f"connection {connection.id} relink URL:", file=out)
            print(url, file=out)
            print(
                f"When the login is done run: verify --connection {connection.id} "
                "(no new Item is created and the stored token stays the same; do not run complete)",
                file=out,
            )
            return EXIT_OK

        if args.command == "run-scheduled":
            summary = sync_all(db, source, cipher, today=today)
            for result in summary.results:
                print(_result_line(result), file=out)
            print(f"total={summary.total} ok={summary.ok_count} failed={summary.failed_count}", file=out)
            return EXIT_FAILED if summary.failed_count else EXIT_OK

        connection = _require_connection(db, args.connection, out)
        if connection is None:
            return EXIT_USAGE
        waiting = {"sleep": sleep} if sleep is not None else {}
        result = sync_connection(
            db, source, cipher, connection, wait=args.wait, today=today,
            on_wait=lambda step, seconds: print(f"provider not ready; next look in {seconds}s", file=out),
            **waiting,
        )
        print(_result_line(result), file=out)
        return EXIT_OK if result.result == "ok" else EXIT_FAILED
    except PlaidApiError as exc:
        req = exc.request_id or "unknown"
        print(f"error: {exc.path} {exc.error_type} {exc.error_code} (request_id {req})", file=out)
        if exc.path == "/item/public_token/exchange":
            print(
                "  the token exchange was refused; do not start a new link (it would create another "
                "Item). Report this error code first.",
                file=out,
            )
        return EXIT_USAGE
    except PlaidTransportError as exc:
        print(f"error: {exc.path} transport {exc.kind}", file=out)
        return EXIT_USAGE
    except (
        CardFeedError,
        NotFoundError,
        ConflictError,
        ValidationError,
        settings.CardFeedConfigError,
        KeyFileError,
        TokenDecryptError,
    ) as exc:
        print(f"error: {exc}", file=out)
        return EXIT_USAGE
    except SQLAlchemyError as exc:
        db.rollback()
        # The class only: a database error's text can carry the statement and the row it was writing.
        print(f"database error: {type(exc).__name__}", file=out)
        return EXIT_FAILED
    except Exception as exc:  # noqa: BLE001 - the last line of defence for what this command may print
        # The class only, and no traceback: the text of an error nobody foresaw can hold anything it touched.
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        print(f"error: {type(exc).__name__}", file=out)
        return EXIT_FAILED
    finally:
        db.close()


if __name__ == "__main__":  # pragma: no cover
    from app.logging_setup import configure_logging

    configure_logging()
    sys.exit(main())
