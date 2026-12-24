"""Ops command line of the card feed: what is connected, one manual sync, and the entry the timer runs.

    python -m app.cli.card_feed status
    python -m app.cli.card_feed sync --connection N [--wait]
    python -m app.cli.card_feed run-scheduled

Every command prints the database it is talking to first. Nothing printed here holds a token, an item id, a
secret or a transaction: counts, states and error codes only.
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import TextIO

import sqlalchemy as sa
from shared_lib.plaid_link.cipher import KeyFileError, TokenCipher, TokenDecryptError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.card_feed import FeedConnection, FeedConnectionAccount, FeedTransaction
from app.services.card_feed import settings
from app.services.card_feed.source import PlaidCardSource
from app.services.card_feed.sync import CardFeedError, SyncResult, sync_all, sync_connection

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli.card_feed", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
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


def main(
    argv: Sequence[str] | None = None,
    *,
    db_factory: Callable[[], Session] | None = None,
    source: PlaidCardSource | None = None,
    cipher: TokenCipher | None = None,
    environ: Mapping[str, str] | None = None,
    sleep: Callable[[float], None] | None = None,
    out: TextIO | None = None,
) -> int:
    args = _build_parser().parse_args(argv)
    out = out or sys.stdout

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

        source = source or PlaidCardSource(settings.build_client(environ=environ))
        cipher = cipher or settings.build_cipher(environ)

        if args.command == "run-scheduled":
            summary = sync_all(db, source, cipher)
            for result in summary.results:
                print(_result_line(result), file=out)
            print(f"total={summary.total} ok={summary.ok_count} failed={summary.failed_count}", file=out)
            return EXIT_FAILED if summary.failed_count else EXIT_OK

        connection = db.get(FeedConnection, args.connection)
        if connection is None:
            print(f"connection {args.connection} not found", file=out)
            return EXIT_USAGE
        waiting = {"sleep": sleep} if sleep is not None else {}
        result = sync_connection(
            db, source, cipher, connection, wait=args.wait,
            on_wait=lambda step, seconds: print(f"provider not ready; next look in {seconds}s", file=out),
            **waiting,
        )
        print(_result_line(result), file=out)
        return EXIT_OK if result.result == "ok" else EXIT_FAILED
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
