"""Ops command line for broker sync connections (linking, verification, status, accounts)."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from typing import Callable, Sequence

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from shared_lib.plaid_link.cipher import KeyFileError, TokenCipher, TokenDecryptError
from shared_lib.plaid_link.client import PlaidApiError, PlaidTransportError
from shared_lib.plaid_link.link import PurposeNotImplemented

from app.models.broker_sync import BrokerConnection, BrokerConnectionAccount
from app.services.broker_sync.connections import (
    BrokerSyncError,
    CompleteResult,
    VerifyResult,
    choose_connection,
    complete_link,
    list_connections,
    preflight,
    set_account_enabled,
    start_link,
    start_relink,
    verify,
)
from app.services.broker_sync.plaid_source import PlaidSource
from app.services.broker_sync.settings import (
    BrokerSyncConfigError,
    build_cipher,
    build_client,
)
from app.services.broker_sync.source import BrokerSource

LOGIN_REMINDER = (
    'At the login page select the brokerage account(s) only. '
    'Leave every "additional information" box unchecked.\n'
    'Log in through this link ONE time only: each extra login in the same link creates another '
    'Item, and every Item counts against the Item allowance.\n'
    'Run `complete` right after the login: the Item exists (and counts) from the moment of the login, '
    'and the one-time token that `complete` exchanges expires about 30 minutes later.'
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.broker_sync",
        description="Manage broker sync connections.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_link = sub.add_parser("link", help="Start a new Hosted Link session")
    p_link.add_argument("--broker", required=True, help="Ledger broker value (e.g. SCHWAB)")
    p_link.add_argument("--purpose", default="brokerage", help="Connection purpose (default: brokerage)")
    p_link.add_argument(
        "--new-production-item",
        action="store_true",
        help="Confirm creation of a new production Plaid Item",
    )

    p_complete = sub.add_parser("complete", help="Complete a Hosted Link session")
    p_complete.add_argument("--connection", type=int, required=True, help="Connection id")

    p_choose = sub.add_parser(
        "choose", help="Pick one Item when a link session returned several; the others become disabled"
    )
    p_choose.add_argument("--connection", type=int, required=True)

    p_verify = sub.add_parser("verify", help="Verify a connection's products and accounts")
    p_verify.add_argument("--connection", type=int, required=True, help="Connection id")

    p_relink = sub.add_parser("relink", help="Create an update-mode Hosted Link URL")
    p_relink.add_argument("--connection", type=int, required=True, help="Connection id")

    sub.add_parser("status", help="Show all connections")

    p_accounts = sub.add_parser("accounts", help="List or toggle accounts on a connection")
    p_accounts.add_argument("--connection", type=int, required=True, help="Connection id")
    toggle = p_accounts.add_mutually_exclusive_group()
    toggle.add_argument("--enable", dest="enable_id", type=int, help="Enable the account with this row number")
    toggle.add_argument("--disable", dest="disable_id", type=int, help="Disable the account with this row number")

    return parser


def _get_connection(db: Session, connection_id: int) -> BrokerConnection:
    conn = (
        db.query(BrokerConnection)
        .filter(BrokerConnection.id == connection_id)
        .first()
    )
    if conn is None:
        raise LookupError(f"connection {connection_id} not found")
    return conn


def _print_verify_result(connection_id: int, res: VerifyResult) -> None:
    if res.status == "retry_later":
        print(
            f"connection {connection_id}: transient error ({res.error_code}); "
            "stored token kept, status remains unverified; run verify later"
        )
        return
    if res.status in ("unverified", "login_required"):
        print(f"connection {connection_id}: {res.status}; stored token kept")
        for problem in res.problems:
            print(f"  problem: {problem}")
        if res.status == "login_required":
            print("  repair: relink, let the person log in again, then verify")
        return
    auto_note = f" ({res.automatic_reason})" if res.automatic_reason else ""
    print(
        f"connection {connection_id}: status={res.status} "
        f"institution_id={res.institution_id or '-'} "
        f"accounts={res.accounts_enabled}/{res.accounts_total} "
        f"automatic={res.automatic}{auto_note}"
    )


def _cmd_link(
    db: Session,
    args: argparse.Namespace,
    source: BrokerSource | None,
    cipher: TokenCipher | None,
) -> int:
    active_cipher = cipher if cipher is not None else build_cipher()
    active_source = source if source is not None else PlaidSource(build_client())
    env = active_source.env

    if env == "production" and not args.new_production_item:
        # Refused before the preflight, so not even a pending row is left behind.
        print(
            "error: a production link creates a new Item; pass --new-production-item to confirm",
            file=sys.stderr,
        )
        return 2
    if env == "production":
        existing = list_connections(db)
        by_env = Counter(c.environment for c in existing)
        print(
            f"existing connections: total={len(existing)} "
            f"sandbox={by_env.get('sandbox', 0)} "
            f"production={by_env.get('production', 0)}"
        )

    conn = preflight(
        db,
        active_cipher,
        broker=args.broker,
        purpose=args.purpose,
        environment=env,
    )
    url = start_link(
        db,
        active_source,
        active_cipher,
        conn,
        new_production_item=args.new_production_item,
    )
    print(f"connection {conn.id} ({conn.broker}, {conn.environment}):")
    print(url)
    print(LOGIN_REMINDER)
    return 0


def _cmd_complete(
    db: Session,
    args: argparse.Namespace,
    source: BrokerSource | None,
    cipher: TokenCipher | None,
) -> int:
    active_cipher = cipher if cipher is not None else build_cipher()
    active_source = source if source is not None else PlaidSource(build_client())
    conn = _get_connection(db, args.connection)
    result = complete_link(db, active_source, active_cipher, conn)
    if result.status == "not_finished":
        print(f"connection {conn.id}: link session not finished yet")
        return 0
    if result.status == "multiple_items":
        _print_candidates(conn.id, result)
        return 1
    assert result.verify is not None
    _print_verify_result(conn.id, result.verify)
    return 0 if result.verify.status == "active" else 1


def _print_candidates(connection_id: int, result: CompleteResult) -> None:
    print(
        f"connection {connection_id}: the link session returned more than one Item. "
        "Every token is stored; none is in use yet."
    )
    for cand in result.candidates:
        if not cand.has_token:
            print(f"  connection={cand.connection_id}: no token stored yet")
            continue
        if cand.error_code:
            print(f"  connection={cand.connection_id}: token stored; details unavailable ({cand.error_code})")
            continue
        accounts = "; ".join(f"mask={mask} {name} ({kind})" for mask, name, kind in cand.accounts) or "-"
        print(
            f"  connection={cand.connection_id} institution={cand.institution_id or '-'} "
            f"accounts: {accounts}"
        )
    if result.failed_exchanges:
        print(
            f"  {len(result.failed_exchanges)} token exchange(s) failed "
            f"({', '.join(result.failed_exchanges)}); run complete again to retry them"
        )
    print("  pick one: choose --connection <id>  (the others become disabled; their tokens are kept)")
    print("  reminder: log in through a link ONE time only; every Item counts against the Item allowance")


def _cmd_choose(
    db: Session,
    args: argparse.Namespace,
    source: BrokerSource | None,
    cipher: TokenCipher | None,
) -> int:
    active_cipher = cipher if cipher is not None else build_cipher()
    active_source = source if source is not None else PlaidSource(build_client())
    conn = _get_connection(db, args.connection)
    # Read the chosen token with the key in use before anything is marked disabled.
    if conn.access_token_enc:
        active_cipher.decrypt(conn.access_token_enc)
    disabled = choose_connection(db, conn)
    print(
        f"connection {conn.id}: chosen; disabled: "
        f"{', '.join(str(i) for i in disabled) or '-'} (tokens kept)"
    )
    res = verify(db, active_source, active_cipher, conn)
    _print_verify_result(conn.id, res)
    return 0 if res.status == "active" else 1


def _cmd_verify(
    db: Session,
    args: argparse.Namespace,
    source: BrokerSource | None,
    cipher: TokenCipher | None,
) -> int:
    active_cipher = cipher if cipher is not None else build_cipher()
    active_source = source if source is not None else PlaidSource(build_client())
    conn = _get_connection(db, args.connection)
    res = verify(db, active_source, active_cipher, conn)
    _print_verify_result(conn.id, res)
    return 0 if res.status == "active" else 1


def _cmd_relink(
    db: Session,
    args: argparse.Namespace,
    source: BrokerSource | None,
    cipher: TokenCipher | None,
) -> int:
    active_cipher = cipher if cipher is not None else build_cipher()
    active_source = source if source is not None else PlaidSource(build_client())
    conn = _get_connection(db, args.connection)
    url = start_relink(db, active_source, active_cipher, conn)
    print(f"connection {conn.id} relink URL:")
    print(url)
    return 0


def _cmd_status(db: Session) -> int:
    conns = list_connections(db)
    if not conns:
        print("no broker connections")
        return 0
    for conn in conns:
        accounts = (
            db.query(BrokerConnectionAccount)
            .filter(BrokerConnectionAccount.connection_id == conn.id)
            .all()
        )
        enabled = sum(1 for a in accounts if a.enabled)
        last_sync = conn.last_sync_at.isoformat() if conn.last_sync_at else "-"
        last_err = conn.last_error_code or "-"
        print(
            f"id={conn.id} broker={conn.broker} environment={conn.environment} "
            f"purpose={conn.purpose} status={conn.status} automatic={conn.automatic} "
            f"history={conn.history_status} last_sync={last_sync} "
            f"last_error={last_err} accounts={enabled}/{len(accounts)}"
        )
    return 0


def _cmd_accounts(db: Session, args: argparse.Namespace) -> int:
    conn = _get_connection(db, args.connection)
    row_id = args.enable_id if args.enable_id is not None else args.disable_id
    if row_id is not None:
        # Accounts are addressed by their row number here; the source's account id is never printed.
        row = (
            db.query(BrokerConnectionAccount)
            .filter(
                BrokerConnectionAccount.connection_id == conn.id,
                BrokerConnectionAccount.id == row_id,
            )
            .first()
        )
        if row is None:
            raise LookupError(f"account {row_id} not found on connection {conn.id}")
        acc = set_account_enabled(db, conn, row.source_account_id, args.enable_id is not None)
        print(
            f"connection {conn.id} account {acc.id} mask={acc.mask or '-'} "
            f"name={acc.name} type={acc.type} enabled={acc.enabled}"
        )
        return 0

    accounts = (
        db.query(BrokerConnectionAccount)
        .filter(BrokerConnectionAccount.connection_id == conn.id)
        .order_by(BrokerConnectionAccount.id.asc())
        .all()
    )
    if not accounts:
        print(f"connection {conn.id}: no accounts")
        return 0
    for acc in accounts:
        print(
            f"account={acc.id} mask={acc.mask or '-'} "
            f"name={acc.name} type={acc.type} subtype={acc.subtype or '-'} "
            f"enabled={acc.enabled}"
        )
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    db_factory: Callable[[], Session] | None = None,
    source: BrokerSource | None = None,
    cipher: TokenCipher | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if db_factory is None:
        from app.database import SessionLocal

        db_factory = SessionLocal

    db = db_factory()
    try:
        if args.command == "link":
            return _cmd_link(db, args, source, cipher)
        if args.command == "complete":
            return _cmd_complete(db, args, source, cipher)
        if args.command == "choose":
            return _cmd_choose(db, args, source, cipher)
        if args.command == "verify":
            return _cmd_verify(db, args, source, cipher)
        if args.command == "relink":
            return _cmd_relink(db, args, source, cipher)
        if args.command == "status":
            return _cmd_status(db)
        if args.command == "accounts":
            return _cmd_accounts(db, args)
        parser.error(f"unknown command: {args.command}")
        return 2
    except PlaidApiError as exc:
        req = exc.request_id or "unknown"
        print(
            f"error: {exc.path} {exc.error_type} {exc.error_code} (request_id {req})",
            file=sys.stderr,
        )
        if exc.path == "/item/public_token/exchange":
            # Nothing is retried here on purpose. If the one-time token has expired (about 30
            # minutes after the login) the Item already exists at Plaid and cannot be picked up
            # by a new link; stop and report this code instead of linking again.
            print(
                "  the token exchange was refused; do not start a new link (it would create another "
                "Item). Report this error code first.",
                file=sys.stderr,
            )
        return 2
    except PlaidTransportError as exc:
        print(f"error: {exc.path} transport {exc.kind}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        # The message of a database error carries the statement's parameters (real values);
        # print the kind of error only.
        db.rollback()
        code = getattr(getattr(exc, "orig", None), "pgcode", None)
        print(f"error: database error ({type(exc).__name__}{', ' + code if code else ''})", file=sys.stderr)
        return 2
    except (
        KeyFileError,
        TokenDecryptError,
        BrokerSyncConfigError,
        BrokerSyncError,
        PurposeNotImplemented,
        ValueError,
        LookupError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
