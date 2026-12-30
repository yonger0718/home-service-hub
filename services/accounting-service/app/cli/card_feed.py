"""Ops command line of the card feed: keygen, connection lifecycle, status, manual sync, and the scheduled job.

    python -m app.cli.card_feed keygen
    python -m app.cli.card_feed link --label NAME [--production-ok]
    python -m app.cli.card_feed complete --connection N
    python -m app.cli.card_feed verify --connection N
    python -m app.cli.card_feed relink --connection N [--select-accounts]
    python -m app.cli.card_feed status
    python -m app.cli.card_feed sync --connection N [--wait]
    python -m app.cli.card_feed run-scheduled

Every database command prints the database it is talking to first. Nothing printed here holds a token, an item id,
a secret or a transaction: counts, states, names/masks and error codes only.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import TextIO

import sqlalchemy as sa
from shared_lib.plaid_link.cipher import KeyFileError, TokenCipher, TokenDecryptError
from shared_lib.plaid_link.client import PlaidApiError, PlaidTransportError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.card_feed import FeedConnection, FeedConnectionAccount, FeedTransaction
from app.services.card_feed import settings
from app.services.card_feed.connections import (
    CardFeedError,
    CompleteResult,
    VerifyResult,
    complete_link,
    create_key_file,
    list_connections,
    preflight,
    start_link,
    start_relink,
    verify,
)
from app.services.card_feed.source import PlaidCardSource
from app.services.card_feed.sync import SyncResult, sync_all, sync_connection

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

    commands.add_parser("status", help="connections, their accounts and what is staged")
    sync = commands.add_parser("sync", help="one run for one connection, now")
    sync.add_argument("--connection", type=int, required=True)
    sync.add_argument("--wait", action="store_true", help="keep looking while the provider is not ready")
    commands.add_parser("run-scheduled", help="what the timer runs: every automatic connection, if enabled")
    return parser


def _database_line(db: Session) -> str:
    url = db.get_bind().engine.url
    return f"database: {url.database} @ {url.host}:{url.port}"


def _yes_no(value: object) -> str:
    return "yes" if value else "no"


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
            f"last_sync={connection.last_sync_at.isoformat() if connection.last_sync_at else '-'} "
            f"last_error={connection.last_error_code or '-'}",
            file=out,
        )
        accounts = (
            db.query(FeedConnectionAccount)
            .filter(FeedConnectionAccount.connection_id == connection.id)
            .order_by(FeedConnectionAccount.id)
        )
        for account in accounts:
            print(
                f"  account {account.id}: {account.name or '-'} (..{account.mask or '?'}) "
                f"{account.type}/{account.subtype or '-'} enabled={_yes_no(account.enabled)} "
                f"ledger_account={account.ledger_account_id or '-'}"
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
        f"connection {connection.id}: status={res.status} accounts={res.accounts_enabled}/{res.accounts_total}",
        file=out,
    )
    for name, mask in res.accounts:
        print(f"  {name} (..{mask})", file=out)
    for name, mask in res.unshared_accounts:
        print(f"  no longer shared: {name} (..{mask})", file=out)
    if res.unshared_enabled_accounts:
        print("  WARNING: enabled account(s) are no longer shared and will stop syncing", file=out)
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


def main(
    argv: Sequence[str] | None = None,
    *,
    db_factory: Callable[[], Session] | None = None,
    source: PlaidCardSource | None = None,
    cipher: TokenCipher | None = None,
    environ: Mapping[str, str] | None = None,
    sleep: Callable[[float], None] | None = None,
    now: datetime | None = None,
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
            summary = sync_all(db, source, cipher)
            for result in summary.results:
                print(_result_line(result), file=out)
            print(f"total={summary.total} ok={summary.ok_count} failed={summary.failed_count}", file=out)
            return EXIT_FAILED if summary.failed_count else EXIT_OK

        connection = _require_connection(db, args.connection, out)
        if connection is None:
            return EXIT_USAGE
        waiting = {"sleep": sleep} if sleep is not None else {}
        result = sync_connection(
            db, source, cipher, connection, wait=args.wait,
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
    except (CardFeedError, settings.CardFeedConfigError, KeyFileError, TokenDecryptError) as exc:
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
