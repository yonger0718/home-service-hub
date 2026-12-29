"""Ops command line for broker sync connections (linking, verification, status, accounts, posting)."""

from __future__ import annotations

import argparse
import json
import math
import shlex
import sys
import unicodedata
from collections import Counter
from datetime import date, datetime
from enum import Enum
from decimal import Decimal
from typing import Callable, Sequence

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from shared_lib.plaid_link.cipher import KeyFileError, TokenCipher, TokenDecryptError
from shared_lib.plaid_link.client import PlaidApiError, PlaidTransportError
from shared_lib.plaid_link.link import PurposeNotImplemented

from app.models.broker_sync import BrokerConnection, BrokerConnectionAccount, BrokerSyncRun
from app.services.broker_sync.close_fill import (
    DEFAULT_PAUSE,
    HISTORY_MARKETS,
    LARGE_MOVE_PERCENT,
    VERDICT_FAILED,
    VERDICT_NOT_FOUND,
    VERDICT_OUT_OF_RANGE,
    VERDICT_SPLIT_DATE,
    VERDICT_UNVERIFIABLE,
    CloseFetchFailed,
    CloseFillReport,
    HistoryFetch,
    LedgerCloseFillReport,
    NotFillable,
    SymbolHistoryFetch,
    fill_closes,
    fill_ledger_closes,
)
from app.services.broker_sync.warrant_close_fill import (
    DEFAULT_PAUSE as WARRANT_DEFAULT_PAUSE,
    MAX_REQUESTS as WARRANT_MAX_REQUESTS,
    VERDICT_IDENTITY,
    WARRANT_RATIO_HIGH,
    WARRANT_RATIO_LOW,
    ReportFetch,
    WarrantCloseFillReport,
    fill_warrant_closes,
)
from app.services.twse_warrant_report import AnswerFetch, ReportCache, parse_warrant_report
from app.services.broker_sync.connections import (
    BrokerSyncError,
    CompleteResult,
    ConnectionBusy,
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
from app.services.broker_sync.declared_holding import (
    BrokerBusy,
    Declaration,
    DeclaredHoldingReport,
    HoldingNotDeclarable,
    declare_holding,
    review_declared_holding,
)
from app.services.broker_sync.history_confirm import (
    HistoryNotConfirmable,
    ResidueReview,
    acknowledge_residue,
    confirm_history,
    review_history,
)
from app.services.broker_sync.plaid_source import PlaidSource
from app.services.broker_sync.positions import PositionReport, compare_positions
from app.services.broker_sync.posting import (
    NotPostable,
    NotUndoable,
    PostingReport,
    RealizedChange,
    RealizedFigures,
    Snapshot,
    post,
    review_posting,
    review_undo,
    undo,
)
from app.services.broker_sync.residue_confirm import (
    AdjustmentNotRemovable,
    ResidueNotConfirmable,
    confirm_residue,
    removal_value,
    remove_adjustment,
    review_removal,
    review_residues,
)
from app.services.broker_sync.settings import (
    BrokerSyncConfigError,
    build_cipher,
    build_client,
)
from app.services.broker_sync.source import BrokerSource
from app.services.broker_sync.sync import ledger_today, sync_connection

LOGIN_REMINDER = (
    'At the login page select the brokerage account(s) only. '
    'Leave every "additional information" box unchecked.\n'
    'Log in through this link ONE time only: each extra login in the same link creates another '
    'Item, and every Item counts against the Item allowance.\n'
    'Run `complete` right after the login: the Item exists (and counts) from the moment of the login, '
    'and the one-time token that `complete` exchanges expires about 30 minutes later.'
)


SELECT_ACCOUNTS_REMINDER = (
    'At the account selection keep EVERY account that is already shared ticked and add the new one. '
    'An account left unticked stops being shared.\n'
    'Leave every "additional information" box unchecked.'
)
SELECTION_STARTS_EMPTY = (
    "The account selection screen starts with NOTHING ticked. "
    "Every account listed here has to be ticked again:"
)


def _print_accounts_to_tick_again(db: Session, conn: BrokerConnection) -> None:
    """Before the login address: the enabled accounts by name and last digits, to tick again."""
    enabled = (
        db.query(BrokerConnectionAccount)
        .filter(
            BrokerConnectionAccount.connection_id == conn.id,
            BrokerConnectionAccount.enabled.is_(True),
        )
        .order_by(BrokerConnectionAccount.id)
        .all()
    )
    print(SELECTION_STARTS_EMPTY)
    if not enabled:
        print("  (no account of this connection is enabled at the moment)")
    for acc in enabled:
        print(f"  [ ] {acc.name or '-'}  ending {acc.mask or '-'}  ({acc.type or '-'})")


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
    p_choose.add_argument(
        "--abandon-unexchanged",
        action="store_true",
        help="Choose although an Item of this login could not be stored (it still counts)",
    )

    p_verify = sub.add_parser("verify", help="Verify a connection's products and accounts")
    p_verify.add_argument("--connection", type=int, required=True, help="Connection id")

    p_relink = sub.add_parser("relink", help="Create an update-mode Hosted Link URL")
    p_relink.add_argument("--connection", type=int, required=True, help="Connection id")
    p_relink.add_argument(
        "--select-accounts",
        action="store_true",
        help="Show the account selection again (to share one more account of the same login)",
    )

    sub.add_parser("status", help="Show all connections")

    p_accounts = sub.add_parser("accounts", help="List or toggle accounts on a connection")
    p_accounts.add_argument("--connection", type=int, required=True, help="Connection id")
    toggle = p_accounts.add_mutually_exclusive_group()
    toggle.add_argument("--enable", dest="enable_id", type=int, help="Enable the account with this row number")
    toggle.add_argument("--disable", dest="disable_id", type=int, help="Disable the account with this row number")

    p_sync = sub.add_parser("sync", help="Fetch transactions and holdings into staging tables")
    p_sync.add_argument("--connection", type=int, required=True, help="Connection id")
    p_sync.add_argument(
        "--wait",
        action="store_true",
        help="Wait and retry while Plaid answers PRODUCT_NOT_READY",
    )

    p_runs = sub.add_parser("runs", help="Show recent sync runs for a connection")
    p_runs.add_argument("--connection", type=int, required=True, help="Connection id")
    p_runs.add_argument("--limit", type=int, default=10, help="Maximum number of runs to show (default: 10)")

    p_positions = sub.add_parser(
        "positions", help="Compare ledger positions against the latest holdings fetch"
    )
    p_positions.add_argument("--connection", type=int, required=True, help="Connection id")

    p_confirm_history = sub.add_parser(
        "confirm-history", help="Review staged history and positions, or confirm history complete"
    )
    p_confirm_history.add_argument("--connection", type=int, required=True, help="Connection id")
    p_confirm_history.add_argument(
        "--confirm-run",
        dest="confirm_run_id",
        type=int,
        default=None,
        help="Confirm history complete using this 24-month run id",
    )
    p_confirm_history.add_argument(
        "--accept-residue",
        dest="accept_residue",
        metavar="SYMBOL",
        action="append",
        default=None,
        help="Acknowledge the open rounding residue of this one symbol (only one that no single "
        "adjustment row can close); needs --reason",
    )
    p_confirm_history.add_argument(
        "--reason", default=None, help="Why the residue is left open (stored with --accept-residue)"
    )

    p_confirm_residue = sub.add_parser(
        "confirm-residue",
        help="Report the open rounding residues, or write the adjustment row of one symbol",
    )
    p_confirm_residue.add_argument("--connection", type=int, required=True, help="Connection id")
    p_confirm_residue.add_argument(
        "--symbol", action="append", default=None, help="Write the reported row of this one symbol; needs --confirm"
    )
    p_confirm_residue.add_argument(
        "--confirm", default=None, metavar="VALUE", help="The confirmation value the report shows for that symbol"
    )

    p_remove = sub.add_parser(
        "remove-residue-adjustment",
        help="Show one stored adjustment row, or delete it (its rounding residue is open again afterwards)",
    )
    p_remove.add_argument("--connection", type=int, required=True, help="Connection id")
    p_remove.add_argument("--id", dest="row_id", type=int, required=True, help="Ledger row id of the adjustment")
    p_remove.add_argument(
        "--confirm", default=None, metavar="VALUE", help="Delete the row; the confirmation value the report shows"
    )

    p_declare = sub.add_parser(
        "declare-holding",
        help="For a broker without a connection: report the adjustment row that brings a symbol to the holding "
        "the owner states, or write it",
    )
    p_declare.add_argument("--broker", required=True, help="Ledger broker value (e.g. FIRSTRADE)")
    p_declare.add_argument("--symbol", required=True, help="The one symbol the statement is about")
    p_declare.add_argument(
        "--quantity", type=Decimal, default=Decimal("0"), help="The holding the owner states (default and only: 0)"
    )
    p_declare.add_argument(
        "--confirmed-on", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD",
        help="The day the statement is about; not before the symbol's last trade",
    )
    p_declare.add_argument("--reason", required=True, help="Why the holding is known (stored)")
    p_declare.add_argument("--confirmed-by", default="owner", help="Who states it (stored; default: owner)")
    p_declare.add_argument(
        "--confirm", default=None, metavar="VALUE", help="Write it; the confirmation value the report shows"
    )

    p_post = sub.add_parser(
        "post",
        help="Report what the staged buys, sells and deposits would write to the ledger, or write that batch",
    )
    p_post.add_argument("--connection", type=int, required=True, help="Connection id")
    p_post.add_argument(
        "--accept",
        dest="accept",
        metavar="ROW",
        type=int,
        action="append",
        default=None,
        help="Staged row id that is a trade of its own although a ledger row looks like it (repeat per row)",
    )
    p_post.add_argument(
        "--confirm", default=None, metavar="VALUE", help="Write the batch; the confirmation value the report shows"
    )

    p_undo = sub.add_parser(
        "undo-post", help="Show what undoing the connection's newest batch would remove, or undo it"
    )
    p_undo.add_argument("--connection", type=int, required=True, help="Connection id")
    p_undo.add_argument("--batch", dest="batch_id", type=int, default=None, help="Batch id the report shows")
    p_undo.add_argument(
        "--confirm", default=None, metavar="VALUE", help="Undo the batch; the confirmation value the report shows"
    )

    p_fill = sub.add_parser(
        "fill-closes",
        help="Fill the daily closes a posted batch's symbols lack (add-only; a stored close is never changed)",
        description=(
            "Fill the daily closes a posted batch's symbols lack. Add-only: a stored close is never changed. "
            "A day is filled once its session has finished: the day of a shortened US session only after the "
            "regular closing time, and for a market without a calendar never the current day. Run it again later "
            "for those days; a second run writes only what is still missing."
        ),
    )
    p_fill.add_argument("--connection", type=int, required=True, help="Connection id")
    p_fill.add_argument("--batch", dest="batch_id", type=int, required=True, help="Batch id")
    p_fill.add_argument("--dry-run", action="store_true", help="Count the days; write nothing")

    p_history = sub.add_parser(
        "fill-history-closes",
        help="Fill the daily closes of every US/LSE symbol the ledger ever held (add-only; checked per symbol)",
        description=(
            "Fill the daily closes of every US and LSE symbol the ledger ever held, on the days it was held and "
            "has no close. Add-only: a stored close is never changed. The value is the history source's Close "
            "(not adjusted for dividends; never Adj Close), brought back to the share count of the day: "
            "multiplied by the source's split ratios dated after the day and divided by the corporate actions "
            "recorded after it. A symbol is written only when every ledger trade of it could be compared with "
            "the close of its day and is within 0.8-1.25 of it; otherwise it is listed and nothing is written "
            "for it. Prints one row per symbol. No replay is started. Take a backup first and run with --dry-run "
            "first. Do not run it while another writer of price_history is active (the daily close jobs): a close "
            "committed by someone else on a trade day this run writes no row for, after the rows are read back "
            "and before the commit, is not seen."
        ),
    )
    p_history.add_argument("--dry-run", action="store_true", help="Print the table; write nothing")
    p_history.add_argument(
        "--only", action="append", default=None, metavar="MARKET:SYMBOL",
        help="Do this symbol only, for example US:VT; may be given more than once",
    )
    p_history.add_argument(
        "--skip", action="append", default=None, metavar="MARKET:SYMBOL",
        help="Leave this symbol out, for example one the dry run lists with a large move; may be given more than once",
    )
    p_history.add_argument(
        "--pause", type=float, default=DEFAULT_PAUSE, metavar="SECONDS",
        help=f"Seconds between two requests to the history source (default {DEFAULT_PAUSE})",
    )

    p_warrants = sub.add_parser(
        "fill-warrant-closes",
        help="Fill the daily closes of every TW warrant the ledger ever held (add-only; checked per symbol)",
        description=(
            "Fill the daily closes of every Taiwan warrant the ledger ever held, on the days it was held and has "
            "no close, from the exchange's daily closing report of the warrant categories (MI_INDEX, types 0999 "
            "and 0999P; the column read is the closing price). Add-only: a stored close is never changed. A "
            "warrant is matched on each day's report by its code, or by its name when the ledger's symbol is the "
            "name; the close is stored under the ledger's symbol. A symbol is written only when every ledger "
            "trade of it lies within the low and high the report prints for the trade's day; otherwise it is "
            "listed and nothing is written for it. A warrant no report lists stays without a price: nothing is "
            "derived from the trades. Prints one row per symbol. A dry run asks the exchange for the same "
            "reports as a real run; with --cache-dir the answers are kept and the real run reads them instead "
            "of asking again. No replay is started. Take a backup first and run with --dry-run first. Do "
            "not run it while another writer of price_history is active (the daily close jobs)."
        ),
    )
    p_warrants.add_argument("--dry-run", action="store_true", help="Print the table; write nothing")
    p_warrants.add_argument(
        "--only", action="append", default=None, metavar="SYMBOL",
        help="Do this ledger symbol only (a code, or a name used as the symbol); may be given more than once",
    )
    p_warrants.add_argument(
        "--skip", action="append", default=None, metavar="SYMBOL",
        help="Leave this ledger symbol out; may be given more than once",
    )
    p_warrants.add_argument(
        "--pause", type=float, default=WARRANT_DEFAULT_PAUSE, metavar="SECONDS",
        help=f"Seconds between two requests to the exchange (default {WARRANT_DEFAULT_PAUSE})",
    )
    p_warrants.add_argument(
        "--max-requests", type=int, default=WARRANT_MAX_REQUESTS, metavar="N",
        help=(
            "Refuse to start when more reports than this would be asked for, one per day and category "
            f"(default {WARRANT_MAX_REQUESTS})"
        ),
    )
    p_warrants.add_argument(
        "--cache-dir", default=None, metavar="DIR",
        help=(
            "Keep the exchange's answers in DIR (one file per day and category) and read a saved answer instead "
            "of asking again: give the same DIR to the dry run and to the real run, and the real run uses "
            "exactly the answers the dry run judged. A saved answer that cannot be read as the report is refused "
            "and not asked for again by itself. DIR is created with mode 700; one the group or others can reach "
            "is refused. Without this option nothing is saved"
        ),
    )
    p_warrants.add_argument(
        "--refresh", action="store_true",
        help="With --cache-dir: read no saved answer, ask for every report and replace the saved files",
    )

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
    for row_id, mask, name, kind in res.new_accounts:
        print(
            f"  new account {row_id}: mask={mask} {name} ({kind}) stored DISABLED; "
            f"enable it with: accounts --connection {connection_id} --enable {row_id}"
        )
    for row_id, mask, name, kind in res.unshared_accounts:
        print(
            f"  account {row_id}: mask={mask} {name} ({kind}) is no longer shared; "
            "disabled, its history is kept"
        )
    if res.unshared_enabled_accounts:
        bar = "!" * 72
        print(bar)
        print(
            f"WARNING: {len(res.unshared_enabled_accounts)} account(s) that were ENABLED are no longer "
            "shared. Their transactions are NOT fetched any more:"
        )
        for row_id, mask, name, kind in res.unshared_enabled_accounts:
            print(f"  !! account {row_id}: {name}  ending {mask}  ({kind})")
        print(
            "If that was not intended: relink --connection "
            f"{connection_id} --select-accounts, tick them again, verify, then enable them again."
        )
        print(bar)
    auto_note = f" ({res.automatic_reason})" if res.automatic_reason else ""
    print(
        f"connection {connection_id}: status={res.status} "
        f"institution_id={res.institution_id or '-'} "
        f"accounts={res.accounts_enabled}/{res.accounts_total} "
        f"automatic={res.automatic}{auto_note}"
    )


NOT_A_TERMINAL = (
    "error: the login address is shown on a terminal only. The output of this command is going "
    "somewhere else (a file, a pipe, a log), so nothing was created. Run it directly in a terminal."
)


def _stdout_is_terminal() -> bool:
    """Whether what this command prints is seen by a person at a terminal and stored nowhere."""
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _cmd_link(
    db: Session,
    args: argparse.Namespace,
    source: BrokerSource | None,
    cipher: TokenCipher | None,
) -> int:
    if not _stdout_is_terminal():
        print(NOT_A_TERMINAL, file=sys.stderr)
        return 2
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
            f"({', '.join(result.failed_exchanges)}). Run complete again NOW: the tokens of this "
            "login stop working about 30 minutes after it, and no Item can be chosen before "
            "every one is stored."
        )
        print(
            "  only if that can no longer succeed: choose --connection <id> --abandon-unexchanged "
            "(the Item that was not stored still exists and still counts)"
        )
    else:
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
    disabled = choose_connection(db, conn, abandon_unexchanged=args.abandon_unexchanged)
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
    if res.status == "active":
        print(f"  consent_expires={_consent_text(conn)}")
    if res.restored_from_login_required:
        print(
            f"  the login is repaired. Next: sync --connection {conn.id}  (it starts 14 days before "
            "the last successful sync and reports a gap if that is more than 24 months back)"
        )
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
    if not _stdout_is_terminal():
        print(NOT_A_TERMINAL, file=sys.stderr)
        return 2
    url = start_relink(db, active_source, active_cipher, conn, select_accounts=args.select_accounts)
    if args.select_accounts:
        _print_accounts_to_tick_again(db, conn)
    print(f"connection {conn.id} relink URL:")
    print(url)
    if args.select_accounts:
        print(SELECT_ACCOUNTS_REMINDER)
    print(
        f"When the login is done run: verify --connection {conn.id}  "
        "(no new Item is created and the stored token stays the same; do not run complete)"
    )
    return 0


def _consent_text(conn: BrokerConnection) -> str:
    """The consent end date, or why there is none. No date is never shown as "does not expire"."""
    if conn.consent_expires_at is not None:
        return conn.consent_expires_at.date().isoformat()
    if conn.consent_checked_at is not None:
        return "not-provided(the source gave no date; this does not mean it never expires)"
    return "not-checked-yet"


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
            f"last_error={last_err} accounts={enabled}/{len(accounts)} "
            f"consent_expires={_consent_text(conn)}"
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
        history_before = conn.history_status
        acc = set_account_enabled(db, conn, row.source_account_id, args.enable_id is not None)
        print(
            f"connection {conn.id} account {acc.id} mask={acc.mask or '-'} "
            f"name={acc.name} type={acc.type} enabled={acc.enabled}"
        )
        if history_before == "complete" and conn.history_status == "partial":
            print(
                f"connection {conn.id}: history is set back to partial. This account has no complete "
                "24-month fetch behind it; the next sync reads the whole window, and the history "
                "has to be confirmed again after that."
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
            f"enabled={acc.enabled}{'' if acc.unshared_at is None else ' NO LONGER SHARED'}"
        )
    return 0


def _cmd_sync(
    db: Session,
    args: argparse.Namespace,
    source: BrokerSource | None,
    cipher: TokenCipher | None,
    *,
    today: date | None = None,
    sleep: Callable[[float], None] | None = None,
) -> int:
    active_cipher = cipher if cipher is not None else build_cipher()
    active_source = source if source is not None else PlaidSource(build_client())
    conn = _get_connection(db, args.connection)

    def _on_wait(step: int, seconds: int) -> None:
        print(f"connection {conn.id}: not ready, waiting {seconds}s (step {step})...")

    kwargs: dict[str, object] = {
        "today": today or ledger_today(),
        "wait": bool(args.wait),
        "on_wait": _on_wait if args.wait else None,
    }
    if sleep is not None:
        kwargs["sleep"] = sleep

    res = sync_connection(db, active_source, active_cipher, conn, **kwargs)  # type: ignore[arg-type]
    if res.result == "already_running":
        print(f"sync already running for connection {conn.id}")
        return 3

    if res.window_start and res.window_end:
        print(f"connection {conn.id}: window {res.window_start.isoformat()}..{res.window_end.isoformat()}")
    if res.gap_start and res.gap_end:
        print(
            f"connection {conn.id}: GAP {res.gap_start.isoformat()}..{res.gap_end.isoformat()} "
            "cannot be fetched: the last successful sync is more than 24 months back. "
            "History is set to partial; fill the gap from broker statements."
        )
    earliest = res.earliest_date_seen.isoformat() if res.earliest_date_seen else "-"
    err_note = f" error_code={res.error_code}" if res.error_code else ""
    reason_note = f" reason={res.reason}" if res.reason else ""
    holdings_note = f" holdings={res.holdings_count}"
    if res.holdings_result and res.holdings_result != "ok":
        holdings_note += f" (holdings_error={res.holdings_error_code or res.holdings_result})"
    print(
        f"connection {conn.id}: result={res.result}{err_note}{reason_note} "
        f"rows_seen={res.rows_seen} rows_new={res.rows_new} rows_changed={res.rows_changed} "
        f"rows_error={res.rows_error} earliest_date={earliest} "
        f"complete_fetch={res.complete_fetch}{holdings_note}"
    )
    return 0 if res.result == "ok" else 1


def _cmd_runs(db: Session, args: argparse.Namespace) -> int:
    conn = _get_connection(db, args.connection)
    limit = max(1, int(args.limit))
    runs = (
        db.query(BrokerSyncRun)
        .filter(BrokerSyncRun.connection_id == conn.id)
        .order_by(BrokerSyncRun.id.desc())
        .limit(limit)
        .all()
    )
    if not runs:
        print(f"connection {conn.id}: no sync runs")
        return 0
    for run in runs:
        if run.window_start and run.window_end:
            window = f"{run.window_start.isoformat()}..{run.window_end.isoformat()}"
        else:
            window = "-"
        started = run.started_at.isoformat() if run.started_at else "-"
        earliest = run.earliest_date_seen.isoformat() if run.earliest_date_seen else "-"
        print(
            f"run={run.id} kind={run.kind} window={window} started={started} "
            f"result={run.result or '-'} error={run.error_code or '-'} "
            f"seen={run.rows_seen} new={run.rows_new} changed={run.rows_changed} "
            f"errors={run.rows_error} earliest={earliest} complete_fetch={run.complete_fetch}"
            + (f" GAP={run.gap_start.isoformat()}..{run.gap_end.isoformat()}" if run.gap_start and run.gap_end else "")
        )
    return 0


def _fmt_qty(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _fmt_value(value: object) -> str:
    """One ledger value for the report."""
    if value is None:
        return "-"
    if isinstance(value, Decimal):
        return _fmt_qty(value)
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _print_position_report(conn: BrokerConnection, report: PositionReport) -> None:
    run_text = str(report.holdings_run_id) if report.holdings_run_id is not None else "-"
    print(f"connection {conn.id} ({conn.broker}): holdings_run={run_text}")
    if report.problem:
        print(f"problem: {report.problem}")
        return
    for line in report.lines:
        if line.kind == "equal":
            continue
        cost_note = (
            f" source_cost_basis={_fmt_qty(line.source_cost_basis)}"
            if line.source_cost_basis is not None
            else ""
        )
        print(
            f"  {line.symbol} ledger={_fmt_qty(line.ledger_quantity)} "
            f"source={_fmt_qty(line.source_quantity)} "
            f"difference={_fmt_qty(line.difference)} "
            f"bound={_fmt_qty(line.bound)} "
            f"kind={line.kind}{cost_note}"
        )
    for held in report.cash:
        print(f"  {held.symbol} source={_fmt_qty(held.quantity)} kind=cash (not compared)")
    counts = Counter(line.kind for line in report.lines)
    print(
        f"positions: equal={counts.get('equal', 0)} rounding={counts.get('rounding', 0)} "
        f"residue={counts.get('residue', 0)} difference={counts.get('difference', 0)} "
        f"source_only={counts.get('source_only', 0)} uncomparable={report.uncomparable} "
        f"cash={len(report.cash)} type_unknown={report.type_unknown}"
    )
    if report.type_unknown:
        print(
            f"note: {report.type_unknown} source holding(s) have no security type yet and are not compared; "
            "run sync first"
        )


def _cmd_positions(db: Session, args: argparse.Namespace) -> int:
    conn = _get_connection(db, args.connection)
    report = compare_positions(db, conn)
    _print_position_report(conn, report)
    return 1 if report.problem else 0


def _residue_text(residue: ResidueReview) -> str:
    if residue.plannable:
        return "plannable (needs an adjustment row)"
    if residue.acknowledged_at is None:
        return "not plannable, needs acknowledgement"
    return f"not plannable, acknowledged {residue.acknowledged_at.date().isoformat()}: {residue.acknowledged_reason}"


def _confirm_history_usage_error(args: argparse.Namespace) -> str | None:
    if args.accept_residue is None:
        return "--reason goes with --accept-residue" if args.reason is not None else None
    if len(args.accept_residue) > 1:
        return "--accept-residue takes one symbol per call"
    if args.confirm_run_id is not None:
        return "--accept-residue and --confirm-run cannot be combined; run them one after the other"
    if args.reason is None:
        return "--accept-residue needs --reason"
    return None


def _cmd_confirm_history(db: Session, args: argparse.Namespace) -> int:
    usage_error = _confirm_history_usage_error(args)
    if usage_error is not None:
        print(f"error: {usage_error}", file=sys.stderr)
        return 2
    conn = _get_connection(db, args.connection)
    if args.accept_residue is not None:
        try:
            residue = acknowledge_residue(db, conn, symbol=args.accept_residue[0], reason=args.reason)
        except ConnectionBusy as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        except HistoryNotConfirmable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(
            f"connection {conn.id}: residue of {residue.line.symbol} acknowledged at "
            f"ledger={_fmt_qty(residue.line.ledger_quantity)}; history is not confirmed by this"
        )
        return 0
    if args.confirm_run_id is not None:
        try:
            res = confirm_history(db, conn, confirm_run_id=args.confirm_run_id)
        except ConnectionBusy as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        except HistoryNotConfirmable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if res.confirmed:
            print(f"connection {conn.id}: history confirmed complete (run {args.confirm_run_id})")
        else:
            print(f"connection {conn.id}: history already complete")
        return 0

    review = review_history(db, conn)
    earliest = review.earliest_trade_date.isoformat() if review.earliest_trade_date else "-"
    total = str(review.total_transactions) if review.total_transactions is not None else "-"
    basis = str(review.basis_run_id) if review.basis_run_id is not None else "-"
    print(
        f"connection {conn.id} ({conn.broker}): history_status={review.history_status} "
        f"basis_run={basis} earliest_trade_date={earliest} total_transactions={total}"
    )
    print("recent runs:")
    if not review.recent_runs:
        print("  (none)")
    for run_id, w_start, w_end, seen, r_earliest, result, complete in review.recent_runs:
        window = f"{w_start.isoformat()}..{w_end.isoformat()}" if w_start and w_end else "-"
        r_earliest_str = r_earliest.isoformat() if r_earliest else "-"
        print(
            f"  run={run_id} window={window} seen={seen} earliest={r_earliest_str} "
            f"result={result or '-'} complete_fetch={complete}"
        )
    if review.uncovered_accounts:
        print("accounts without complete 24-month fetch:")
        for row_id, mask, name in review.uncovered_accounts:
            print(f"  account={row_id} mask={mask} name={name}")
    if review.staged_by_state:
        staged_summary = " ".join(f"{k}={v}" for k, v in sorted(review.staged_by_state.items()))
    else:
        staged_summary = "(none)"
    print(f"staged transactions: {staged_summary}")
    _print_position_report(conn, review.positions)
    if review.residues:
        print("open residues:")
        for residue in review.residues:
            print(f"  {residue.line.symbol} {_residue_text(residue)}")
    if review.blockers:
        print("blockers:")
        for blocker in review.blockers:
            print(f"  - {blocker}")
        print("cannot be confirmed yet")
    elif review.history_status == "complete":
        print(f"connection {conn.id}: history is already complete")
    else:
        print(
            f"to confirm: confirm-history --connection {conn.id} "
            f"--confirm-run {review.basis_run_id}"
        )
    return 0


def _confirm_residue_usage_error(args: argparse.Namespace) -> str | None:
    if args.symbol is None:
        return "--confirm goes with --symbol" if args.confirm is not None else None
    if len(args.symbol) > 1:
        return "--symbol takes one symbol per call"
    if args.confirm is None:
        return "--symbol needs --confirm with the value from the report"
    return None


def _cmd_confirm_residue(db: Session, args: argparse.Namespace) -> int:
    usage_error = _confirm_residue_usage_error(args)
    if usage_error is not None:
        print(f"error: {usage_error}", file=sys.stderr)
        return 2
    conn = _get_connection(db, args.connection)
    if args.symbol is not None:
        try:
            row = confirm_residue(db, conn, symbol=args.symbol[0], confirm=args.confirm)
        except ConnectionBusy as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        except ResidueNotConfirmable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(
            f"connection {conn.id}: {row.symbol} {row.type.value} {_fmt_qty(row.quantity)} "
            f"written as ledger row {row.id}"
        )
        return 0

    report = review_residues(db, conn)
    run_id = report.positions.holdings_run_id
    print(f"connection {conn.id} ({conn.broker}): holdings_run={run_id if run_id is not None else '-'}")
    if report.positions.problem:
        print(f"problem: {report.positions.problem}")
        return 1
    if report.positions.uncomparable:
        print(
            f"note: {report.positions.uncomparable} source holding(s) could not be read; "
            "one of them may be a symbol listed here"
        )
    if report.positions.type_unknown:
        print(
            f"note: {report.positions.type_unknown} source holding(s) have no security type yet; "
            "run sync first, nothing can be written before"
        )
    if report.write_problem:
        print(f"write not available: {report.write_problem}")
    if not report.residues:
        print("no open rounding residue")
        return 0
    for residue in report.residues:
        line, plan = residue.line, residue.plan
        print(
            f"  {line.symbol} ledger={_fmt_qty(line.ledger_quantity)} "
            f"source={_fmt_qty(line.source_quantity)} bound={_fmt_qty(line.bound)}"
        )
        if plan is None:
            print(f"    cannot be closed by one adjustment row: {residue.problem}")
            print(
                f"    to leave it open: confirm-history --connection {conn.id} "
                f'--accept-residue {line.symbol} --reason "..."'
            )
            continue
        print(
            f"    planned: {plan.type.value} {_fmt_qty(plan.quantity)} at price 0 on "
            f"{plan.trade_date.date().isoformat()} (against ledger row {plan.anchor.id}) "
            f"confirm={residue.confirmation}"
        )
        if report.write_problem is None:
            print(
                f"    to write it: confirm-residue --connection {conn.id} "
                f"--symbol {line.symbol} --confirm {residue.confirmation}"
            )
    return 0


def _cmd_remove_residue_adjustment(db: Session, args: argparse.Namespace) -> int:
    conn = _get_connection(db, args.connection)
    try:
        if args.confirm is not None:
            reopened = remove_adjustment(db, conn, row_id=args.row_id, confirm=args.confirm)
            print(f"connection {conn.id}: ledger row {args.row_id} deleted; its rounding residue is open again")
            if reopened:
                print(
                    f"connection {conn.id}: history was complete and is partial again; close or acknowledge the "
                    "residue, then run confirm-history"
                )
            return 0
        row = review_removal(db, conn, row_id=args.row_id)
    except ConnectionBusy as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except AdjustmentNotRemovable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    value = removal_value(row)
    print(
        f"ledger row {row.id}: {row.symbol} {row.type.value} {_fmt_qty(row.quantity)} at price 0 on "
        f"{row.trade_date.date().isoformat()} confirm={value}"
    )
    print(
        f"  to delete it: remove-residue-adjustment --connection {conn.id} --id {row.id} --confirm {value}"
    )
    return 0


def _print_realized(
    before: RealizedFigures, after: RealizedFigures, changes: Sequence[RealizedChange], broker: str, indent: str = ""
) -> None:
    """Realized P&L before and after, and each event that differs. Real figures: for the terminal only."""
    print(
        f"{indent}realized P&L, every broker: {_fmt_qty(before.total)} -> {_fmt_qty(after.total)} "
        f"(events {before.events} -> {after.events}); "
        f"{broker}: {_fmt_qty(before.broker_total)} -> {_fmt_qty(after.broker_total)} "
        f"(events {before.broker_events} -> {after.broker_events})"
    )
    for change in changes:
        print(
            f"{indent}  {change.trade_date.isoformat()} {change.symbol} {change.broker or '-'} "
            f"quantity={_fmt_qty(change.quantity)}: "
            f"{_fmt_qty(change.before) if change.before is not None else '-'} -> "
            f"{_fmt_qty(change.after) if change.after is not None else '-'}"
        )


def _print_declared_holding(report: DeclaredHoldingReport) -> None:
    stated = report.declaration
    parts = [f"{stated.broker} {stated.symbol}" + (f" ({report.market})" if report.market else "") + ":"]
    if report.ledger_quantity is not None:
        parts.append(f"ledger={_fmt_qty(report.ledger_quantity)}")
    parts.append(f"declared={_fmt_qty(stated.quantity)} on {stated.confirmed_on.isoformat()}")
    if report.bound is not None:
        parts.append(f"bound={_fmt_qty(report.bound)}")
    if report.last_trade_on is not None:
        parts.append(f"rows={report.ledger_rows} last_trade={report.last_trade_on.isoformat()}")
    print(" ".join(parts))


def _cmd_declare_holding(db: Session, args: argparse.Namespace, today: date | None) -> int:
    declaration = Declaration(
        broker=args.broker, symbol=args.symbol, quantity=args.quantity, confirmed_on=args.confirmed_on,
        reason=args.reason, confirmed_by=args.confirmed_by,
    )
    if args.confirm is not None:
        try:
            report = declare_holding(db, declaration, confirm=args.confirm, today=today)
        except BrokerBusy as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        except HoldingNotDeclarable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        stated, plan = report.declaration, report.plan
        print(
            f"{stated.broker} {stated.symbol}: {plan.type.value} {_fmt_qty(plan.quantity)} "
            f"written as ledger row {report.adjustment_id}; statement recorded as {report.record_id}"
        )
        return 0

    report = review_declared_holding(db, declaration, today=today)
    _print_declared_holding(report)
    if report.nothing_to_adjust:
        print("  the ledger holds the declared quantity already; nothing to adjust")
        return 0
    if report.problem:
        print(f"  cannot be written: {report.problem}")
        return 1
    plan = report.plan
    print(
        f"  planned: {plan.type.value} {_fmt_qty(plan.quantity)} at price 0 on "
        f"{plan.trade_date.date().isoformat()} (against ledger row {plan.anchor.id}) "
        f"confirm={report.confirmation}"
    )
    print(f"  after: ledger={_fmt_qty(report.after_quantity)}")
    _print_realized(
        report.realized_before, report.realized_after, report.realized_changes, report.declaration.broker, "  "
    )
    print(f"  to write it: the same command with --confirm {report.confirmation}")
    return 0


_ACCOUNTING_TEXT = {
    "matched": "a transfer in of the same amount",
    "amount_differs": "a transfer in of another amount",
    "not_found": "no transfer in near that day",
    "not_configured": "not looked up",
    "unavailable": "could not be looked up",
}


def _print_snapshots(before: Snapshot, after: Snapshot, changes: Sequence[RealizedChange], broker: str) -> None:
    """Positions, cash and realized P&L, before and after. Real figures: for the terminal only."""
    was = {line.symbol: line for line in before.positions.lines}
    print("positions (ledger before -> after, against the source):")
    for line in after.positions.lines:
        earlier = was.pop(line.symbol, None)
        print(
            f"  {line.symbol} ledger={_fmt_qty(earlier.ledger_quantity) if earlier else '0'} -> "
            f"{_fmt_qty(line.ledger_quantity)} source={_fmt_qty(line.source_quantity)} kind={line.kind}"
        )
    for symbol, earlier in sorted(was.items()):
        print(f"  {symbol} ledger={_fmt_qty(earlier.ledger_quantity)} -> 0 source=0 kind=equal")
    if not after.positions.lines and not was:
        print("  (none held on either side)")
    cash = after.cash
    if cash.compared:
        print(
            f"cash {cash.currency}: ledger={_fmt_qty(before.cash.ledger)} -> {_fmt_qty(cash.ledger)} "
            f"source={_fmt_qty(cash.source)} source_rounding={_fmt_qty(cash.rounding)} "
            f"not_in_ledger={_fmt_qty(cash.unposted)} difference={_fmt_qty(cash.difference)} "
            f"allowed={_fmt_qty(cash.allowed)} {'agrees' if cash.agrees else 'DIFFERS'}"
        )
    else:
        print(
            f"cash {cash.currency}: ledger={_fmt_qty(before.cash.ledger)} -> {_fmt_qty(cash.ledger)} "
            f"source={_fmt_qty(cash.source)} (not compared: the source counts the rows that wait again)"
        )
    _print_realized(before.realized, after.realized, changes, broker)


def _print_posting_report(conn: BrokerConnection, report: PostingReport) -> None:
    runs = (report.transactions_run_id, report.holdings_run_id)
    print(
        f"connection {conn.id} ({conn.broker}): transactions_run={runs[0] if runs[0] is not None else '-'} "
        f"holdings_run={runs[1] if runs[1] is not None else '-'}"
    )
    print(f"to post: {len(report.rows)} row(s)")
    for row in report.rows:
        # Every column the ledger row gets, by its name, then what the source said about the row.
        written = " ".join(f"{name}={_fmt_value(value)}" for name, value in row.values.items())
        basis = f" basis={row.trade_day_basis}" if row.trade_day_basis else ""
        print(
            f"  row {row.staged_id} {row.kind} -> {row.target}: {written} | "
            f"source: posting_date={row.posting_date.isoformat()}{basis} amount={_fmt_qty(row.source_amount)}"
        )
    print(f"to review: {len(report.review)} row(s)")
    for row in report.review:
        print(f"  row {row.staged_id} {row.kind}: {row.reason}")
        if row.lookalike_only:
            print(f"    if it is a trade of its own: post --connection {conn.id} --accept {row.staged_id}")
    if report.left_alone:
        print(f"note: {report.left_alone} waiting row(s) belong to accounts that are not enabled; left alone")
    if report.posted_source_changed:
        print(f"note: the source changed {report.posted_source_changed} row(s) after they were posted")
    if report.posted_gone:
        print(f"note: a later complete fetch no longer returned {report.posted_gone} posted row(s)")
    if report.before is not None and report.after is not None:
        _print_snapshots(report.before, report.after, report.realized_changes, report.broker)
    for line in report.accounting:
        text = _ACCOUNTING_TEXT.get(line.outcome, line.outcome)
        extra = ""
        if line.entry_date is not None:
            extra += f", entry of {line.entry_date.isoformat()}"
        if line.difference is not None:
            extra += f", accounting minus deposit {_fmt_qty(line.difference)}"
        if line.detail:
            extra += f" ({line.detail})"
        account = f"account {line.account_id}" if line.account_id is not None else "no account"
        print(f"accounting, read only: row {line.staged_id}: {text} ({account}{extra})")


REPLAY_ROUTE = "/api/portfolio/history/backfill-networth"


def _print_close_fill(report: CloseFillReport, today: date) -> None:
    """Counts only, and which snapshots the batch made stale. The replay is the owner's to start.

    Everything printed comes from the report: no row of the session is read here, so the result is printed
    whole even when the database went away after the fill."""
    rerun = f"fill-closes --connection {report.connection_id} --batch {report.batch_id}"
    filled = "would be filled" if report.dry_run else "filled"
    print(
        f"closes: {report.symbols} symbol(s) of the batch, {report.days_filled} day(s) {filled}, "
        f"{report.days_missing} day(s) still without a close"
    )
    if report.not_covered:
        print(f"note: {report.not_covered} symbol(s) are of a market the history source does not serve; left alone")
    if report.unanswered:
        print(f"note: the history source returned no close at all for {report.unanswered} symbol(s)")
    if report.uncounted:
        print(
            f"note: missing days cannot be counted for {report.uncounted} symbol(s) of a market without a "
            "calendar; rerun later"
        )
    if report.dry_run:
        print("dry run: nothing was written")
        print(f"  to write them: {rerun}")
    elif report.days_missing or report.uncounted:
        print(f"  to try those days again: {rerun}")
    if report.replay_from is not None:
        body = json.dumps({"from": report.replay_from.isoformat(), "to": today.isoformat(), "phase": "snapshots"})
        print(
            f"snapshots from {report.replay_from.isoformat()} on are stale and need a replay; none was started. "
            "To run it:"
        )
        print(f"  POST {REPLAY_ROUTE} {body}")


def _fill_after_post(
    db: Session,
    conn: BrokerConnection,
    connection_id: int,
    batch_id: int,
    close_fetch: HistoryFetch | None,
    now: datetime | None,
    today: date | None,
) -> None:
    """After the batch is committed and its locks are gone. Whatever happens here, the batch stays posted.

    ``connection_id`` was read before the write: after a commit or a rollback ``conn`` is expired, and reading
    an attribute of it asks the database again, which may be the very thing that failed. Nothing below reads
    one."""
    try:
        report = fill_closes(db, conn, batch_id=batch_id, fetch=close_fetch, now=now)
    except Exception as exc:  # noqa: BLE001 - a failed fill must never look like a failed post
        try:
            db.rollback()
        except Exception:  # noqa: BLE001 - the database is gone; the session is closed by the caller
            pass
        # Only the service's own messages are printed: any other may carry a symbol or a statement's values.
        reason = str(exc) if isinstance(exc, (CloseFetchFailed, NotFillable)) else type(exc).__name__
        print(f"warning: the batch is posted, but its closes were not filled: {reason}")
        print(f"  to fill them: fill-closes --connection {connection_id} --batch {batch_id}")
        return
    _print_close_fill(report, today or ledger_today())


def _cmd_post(
    db: Session,
    args: argparse.Namespace,
    accounting_fetch,
    close_fetch: HistoryFetch | None = None,
    now: datetime | None = None,
    today: date | None = None,
) -> int:
    conn = _get_connection(db, args.connection)
    connection_id = conn.id  # read once: the write expires the row
    accept = args.accept or ()
    if args.confirm is not None:
        try:
            report = post(db, conn, confirm=args.confirm, accept=accept)
        except ConnectionBusy as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        except NotPostable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        batch = f"batch {report.batch_id}" if report.batch_id is not None else "no batch"
        print(
            f"connection {connection_id}: {batch}, {len(report.rows)} row(s) written to the ledger, "
            f"{len(report.review)} row(s) sent to review"
        )
        _print_snapshots(report.before, report.after, report.realized_changes, report.broker)
        if report.batch_id is not None:
            _fill_after_post(db, conn, connection_id, report.batch_id, close_fetch, now, today)
        return 0

    report = review_posting(db, conn, accept=accept, accounting_fetch=accounting_fetch)
    _print_posting_report(conn, report)
    for blocker in report.blockers:
        print(f"blocked: {blocker}")
    if report.blockers:
        return 1
    if report.confirmation is None:
        print("nothing to post")
        return 0
    accepted = "".join(f" --accept {row_id}" for row_id in accept)
    print(f"confirm={report.confirmation}")
    print(f"  to write it: post --connection {conn.id}{accepted} --confirm {report.confirmation}")
    return 0


def _cmd_undo_post(db: Session, args: argparse.Namespace) -> int:
    if (args.confirm is None) != (args.batch_id is None) and args.confirm is not None:
        print("error: --confirm needs --batch", file=sys.stderr)
        return 2
    conn = _get_connection(db, args.connection)
    try:
        if args.confirm is not None:
            report = undo(db, conn, batch_id=args.batch_id, confirm=args.confirm)
        else:
            report = review_undo(db, conn, batch_id=args.batch_id)
    except ConnectionBusy as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except NotUndoable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    made = report.created_at.date().isoformat() if report.created_at is not None else "-"
    print(
        f"connection {conn.id} ({conn.broker}): batch {report.batch_id} of {made}: "
        f"{report.transactions} trade(s) and {report.cash_flows} cash flow(s) "
        f"{'removed from the ledger; their source rows wait again' if report.undone else 'would be removed'}"
    )
    _print_snapshots(report.before, report.after, report.realized_changes, conn.broker)
    if not report.undone:
        print(f"confirm={report.confirmation}")
        print(
            f"  to undo it: undo-post --connection {conn.id} --batch {report.batch_id} "
            f"--confirm {report.confirmation}"
        )
    return 0


def _cmd_fill_closes(
    db: Session,
    args: argparse.Namespace,
    close_fetch: HistoryFetch | None,
    now: datetime | None,
    today: date | None,
) -> int:
    conn = _get_connection(db, args.connection)
    try:
        report = fill_closes(db, conn, batch_id=args.batch_id, dry_run=args.dry_run, fetch=close_fetch, now=now)
    except (NotFillable, CloseFetchFailed) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _print_close_fill(report, today or ledger_today())
    return 0


def _print_ledger_close_fill(report: LedgerCloseFillReport, today: date, options: str) -> None:
    """One row per symbol, then what needs a look. Printed to the terminal only: the log line has the counts.

    Everything printed comes from the report; no row of the session is read here."""
    header = ["symbol", "market", "held", "to write", "found", "no close", "trades", "compared", "not compared",
              "bad", "ratio", "splits", "max 1-day", "verdict"]
    if not report.dry_run:
        header.append("written")
    table = [header]
    for line in report.symbols:
        cells = [
            line.symbol,
            line.market,
            f"{line.held_from.isoformat()}..{line.held_to.isoformat()}" if line.held_from else "-",
            str(line.days_needed),
            str(line.days_found),
            str(line.days_without_close) if line.counted or not line.days_without_close
            else f"<={line.days_without_close}",
            str(line.trades),
            str(line.compared),
            str(line.not_compared) if line.asked else "-",
            str(line.out_of_range),
            f"{line.ratio_min}..{line.ratio_max}" if line.ratio_min is not None else "-",
            str(line.splits_restored) if line.asked else "-",
            f"{line.max_change}%" if line.max_change is not None else "-",
            f"{line.verdict} ({line.failure})" if line.verdict == VERDICT_FAILED else line.verdict,
        ]
        if not report.dry_run:
            cells.append(str(line.written))
        table.append(cells)
    widths = [max(len(row[index]) for row in table) for index in range(len(header))]
    print(f"closes of the whole ledger: {len(report.symbols)} US/LSE symbol(s) held at a close")
    for row in table:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    print("columns:")
    print("  to write      held days without a stored close")
    print("  found         of them: days the history source has a close for")
    print("  no close      of them: days it has none for (<=N: no calendar says which days that market traded)")
    print("  trades        ledger trades of the symbol, all brokers, long and short; adjustment rows are no trades")
    print("  compared      of them: set against the close of their day; bad: of those, outside 0.8-1.25")
    print("  not compared  of them: no price, no close that day, or another currency; these stop the rows of a symbol")
    print("                that has rows to write. \"-\" here and under splits: the source was not asked for this")
    print("                symbol, so its trades were set against the stored closes only. A symbol with nothing to")
    print("                write is not asked, unless its stored closes move more than 30%: then it is asked and")
    print("                shows counts")
    print("  ratio         lowest..highest close / trade price")
    print("  splits        dates on which a split of the source was taken back")
    print("  max 1-day     largest move between two consecutive closes of one holding, on the closes as they are")
    print("                stored after this run (a dry run: as they would be); rows not written do not count")

    def listed(verdict: str, detail) -> list[str]:
        return [
            f"{line.symbol} {line.market}{detail(line)}" for line in report.symbols if line.verdict == verdict
        ]

    def not_compared(line) -> str:
        if not line.not_compared:
            return " (no trade to compare)"
        return (
            f" ({line.not_compared} trade(s) not compared, first {line.not_compared_first.isoformat()}: "
            f"{line.not_compared_reason})"
        )

    for verdict, what, detail in (
        (VERDICT_OUT_OF_RANGE, "a trade is outside 0.8-1.25 of the close of its day",
         lambda line: f" ({line.note})" if line.note else ""),
        (VERDICT_UNVERIFIABLE, "a trade could not be compared with a close", not_compared),
        (VERDICT_SPLIT_DATE, "the source and the ledger date the same split differently; correct the recorded "
                             "action or leave the symbol out", lambda line: f" ({line.note})"),
        (VERDICT_NOT_FOUND, "the history source does not know the symbol", lambda line: ""),
        (VERDICT_FAILED, "an error, or an answer of the source that could not be used; run again",
         lambda line: f" ({line.failure})"),
    ):
        names = listed(verdict, detail)
        if names:
            print(f"{verdict}, nothing written ({what}): {', '.join(names)}")
    adjusted = [(line.symbol, line.market, line.adjustments) for line in report.symbols if line.adjustments]
    if adjusted:
        names = ", ".join(f"{symbol} {market} ({count})" for symbol, market, count in adjusted)
        print(
            f"note: {sum(count for *_key, count in adjusted)} adjustment row(s) not compared "
            f"(adjustment_kind is set: bookkeeping, no trade): {names}"
        )
    if report.large_moves:
        print(f"largest single-day change over {LARGE_MOVE_PERCENT}% (check how the split was taken back):")
        for move in report.large_moves:
            notes = []
            if move.split is not None:
                notes.append(f"share basis changes by {move.split.normalize():f} between the two days")
            if move.others:
                notes.append(f"{move.others} more move(s) over {LARGE_MOVE_PERCENT}%")
            print(
                f"  {move.symbol} {move.market} {move.percent}% ({move.day_from.isoformat()} -> "
                f"{move.day_to.isoformat()})" + (f"; {'; '.join(notes)}" if notes else "")
            )
    else:
        print(f"largest single-day change over {LARGE_MOVE_PERCENT}%: none")
    if report.not_in_ledger:
        names = ", ".join(f"{symbol} {market}" for symbol, market in report.not_in_ledger)
        print(f"note: named but not in the ledger: {names}")
    if report.skipped:
        names = ", ".join(f"{symbol} {market}" for symbol, market in report.skipped)
        print(f"note: left out by name: {names}")
    if report.never_held:
        print(f"note: {report.never_held} symbol(s) with trades were never held at a close; nothing to fill")

    rerun = f"fill-history-closes{options}"
    if report.dry_run:
        print(f"dry run: nothing was written; {report.days_written} day(s) would be written")
        print(f"  to write them: {rerun}")
    else:
        print(f"{report.days_written} day(s) written")
    if report.replay_from is not None:
        body = json.dumps({"from": report.replay_from.isoformat(), "to": today.isoformat(), "phase": "snapshots"})
        stale = "would be stale" if report.dry_run else "are stale"
        print(
            f"snapshots from {report.replay_from.isoformat()} on {stale} and need a replay; none was started. "
            "To run it:"
        )
        print(f"  POST {REPLAY_ROUTE} {body}")
        if not report.dry_run:
            print(
                "note: that day is the earliest this run wrote. If an earlier run wrote rows too (also one that "
                "stopped half way), replay from the earliest day of all the runs."
            )


def _cmd_fill_history_closes(
    db: Session,
    args: argparse.Namespace,
    fetch: SymbolHistoryFetch | None,
    now: datetime | None,
    today: date | None,
    sleep: Callable[[float], None] | None,
) -> int:
    named: dict[str, list[tuple[str, str]] | None] = {"only": None, "skip": None}
    options = ""
    for option in named:
        for value in getattr(args, option) or []:
            market, _colon, symbol = value.partition(":")
            market, symbol = market.strip().upper(), symbol.strip().upper()
            if not symbol or market not in HISTORY_MARKETS:
                print(
                    f"error: --{option} takes MARKET:SYMBOL with a market of {', '.join(HISTORY_MARKETS)}",
                    file=sys.stderr,
                )
                return 2
            named[option] = (named[option] or []) + [(symbol, market)]
            options += f" --{option} {market}:{symbol}"
    if not (math.isfinite(args.pause) and args.pause >= 0):
        print("error: --pause takes a finite number of seconds, zero or more", file=sys.stderr)
        return 2
    kwargs = {"sleep": sleep} if sleep is not None else {}
    report = fill_ledger_closes(
        db, dry_run=args.dry_run, only=named["only"], skip=named["skip"], fetch=fetch, now=now,
        pause=args.pause, **kwargs,
    )
    _print_ledger_close_fill(report, today or ledger_today(), options)
    return 0


def _display_width(text: str) -> int:
    """Terminal columns of a string: a wide or full-width character takes two."""
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(width - _display_width(text), 0)


def _print_warrant_close_fill(
    report: WarrantCloseFillReport, today: date, options: str, cache: ReportCache | None = None
) -> None:
    """One row per warrant, then what needs a look. Printed to the terminal only: the log line has the counts."""
    header = ["symbol", "held", "to write", "found", "no close", "not listed", "trades", "compared",
              "not compared", "bad", "ratio", "max 1-day", "verdict"]
    if not report.dry_run:
        header.append("written")
    table = [header]
    for line in report.symbols:
        with_reason = line.failure and line.verdict in (VERDICT_FAILED, VERDICT_NOT_FOUND)
        cells = [
            line.symbol,
            f"{line.held_from.isoformat()}..{line.held_to.isoformat()}" if line.held_from else "-",
            str(line.days_needed),
            str(line.days_found) if line.asked else "-",
            str(line.days_without_close) if line.asked else "-",
            str(line.days_not_listed) if line.asked else "-",
            str(line.trades),
            str(line.compared),
            str(line.not_compared),
            str(line.out_of_range),
            f"{line.ratio_min}..{line.ratio_max}" if line.ratio_min is not None else "-",
            f"{line.max_change}%" if line.max_change is not None else "-",
            f"{line.verdict} ({line.failure})" if with_reason else line.verdict,
        ]
        if not report.dry_run:
            cells.append(str(line.written))
        table.append(cells)
    widths = [max(_display_width(row[index]) for row in table) for index in range(len(header))]
    print(
        f"closes of the ledger's warrants: {len(report.symbols)} TW warrant(s) held at a close; "
        f"{report.reports_asked} report(s) asked, {report.reports_failed} not usable, "
        f"{report.days_closed} day(s) the market did not trade"
    )
    if cache is not None:
        print(f"answers: {cache.from_cache} from the cache, {cache.fetched} fetched ({cache.directory})")
    for row in table:
        print("  ".join(_pad(cell, width) for cell, width in zip(row, widths)).rstrip())
    print("columns:")
    print("  to write      held weekdays without a stored close, less the days the market did not trade")
    print("  found         of them: days the exchange's report has a close for")
    print("  no close      of them: days the report lists the warrant without a trade; nothing is written for those")
    print("  not listed    of them: days the report does not list the warrant")
    print("                \"-\" in these three: no report was asked for this symbol")
    print("  trades        ledger trades of the symbol, long and short; adjustment rows are no trades")
    print("  compared      of them: set against the report of their day; bad: of those, outside that day's low..high")
    print(
        f"                (a stored row without low and high: close / trade price outside "
        f"{WARRANT_RATIO_LOW.normalize():f}-{WARRANT_RATIO_HIGH.normalize():f})"
    )
    print("  not compared  of them: no price, not listed or no trade that day, the market closed that day, or another")
    print("                currency; these stop the rows of a symbol that has rows to write")
    print("  ratio         lowest..highest close / trade price (shown for a look; the test is low..high)")
    print("  max 1-day     largest move between two consecutive closes of one holding, on the closes as they are")
    print("                stored after this run (a dry run: as they would be)")

    def listed(verdict: str, detail) -> list[str]:
        return [f"{line.symbol}{detail(line)}" for line in report.symbols if line.verdict == verdict]

    def not_compared(line) -> str:
        if not line.not_compared:
            return " (no trade to compare)"
        return (
            f" ({line.not_compared} trade(s) not compared, first {line.not_compared_first.isoformat()}: "
            f"{line.not_compared_reason})"
        )

    def bad_days(line) -> str:
        days = ", ".join(day.isoformat() for day in line.out_of_range_days[:5])
        more = len(line.out_of_range_days) - 5
        return f" ({line.out_of_range} trade(s): {days}{f' and {more} more' if more > 0 else ''})"

    for verdict, what, detail in (
        (VERDICT_OUT_OF_RANGE, "a trade is outside the low..high of its day", bad_days),
        (VERDICT_UNVERIFIABLE, "a trade could not be set against a report", not_compared),
        (VERDICT_IDENTITY, "the reports list the symbol under more than one code or name",
         lambda line: f" ({line.note})" if line.note else ""),
        (VERDICT_NOT_FOUND, "no report lists the warrant; it stays without a price",
         lambda line: f" ({line.failure})" if line.failure else ""),
        (VERDICT_FAILED, "an error, or a report that could not be used; run again",
         lambda line: f" ({line.failure})"),
    ):
        names = listed(verdict, detail)
        if names:
            print(f"{verdict}, nothing written ({what}): {', '.join(names)}")
    matched = [(line.symbol, line.listed_as) for line in report.symbols if line.listed_as is not None]
    if matched:
        print("matched in the exchange's reports (ledger symbol -> code, name):")
        for symbol, (code, name) in matched:
            print(f"  {symbol} -> {code} {name}")
    adjusted = [(line.symbol, line.adjustments) for line in report.symbols if line.adjustments]
    if adjusted:
        names = ", ".join(f"{symbol} ({count})" for symbol, count in adjusted)
        print(
            f"note: {sum(count for _symbol, count in adjusted)} adjustment row(s) not compared "
            f"(adjustment_kind is set: bookkeeping, no trade): {names}"
        )
    if report.large_moves:
        print(f"largest single-day change over {LARGE_MOVE_PERCENT}% (usual for a warrant; listed for a look):")
        for move in report.large_moves:
            more = f"; {move.others} more move(s) over {LARGE_MOVE_PERCENT}%" if move.others else ""
            print(
                f"  {move.symbol} {move.percent}% ({move.day_from.isoformat()} -> {move.day_to.isoformat()}){more}"
            )
    else:
        print(f"largest single-day change over {LARGE_MOVE_PERCENT}%: none")
    if report.not_in_ledger:
        print(f"note: named but not in the ledger: {', '.join(report.not_in_ledger)}")
    if report.skipped:
        print(f"note: left out by name: {', '.join(report.skipped)}")
    if report.never_held:
        print(f"note: {report.never_held} warrant(s) with trades were never held at a close; nothing to fill")

    rerun = f"fill-warrant-closes{options}"
    if report.dry_run:
        print(f"dry run: nothing was written; {report.days_written} day(s) would be written")
        print(f"  to write them: {rerun}")
    else:
        print(f"{report.days_written} day(s) written")
    if report.replay_from is not None:
        body = json.dumps({"from": report.replay_from.isoformat(), "to": today.isoformat(), "phase": "snapshots"})
        stale = "would be stale" if report.dry_run else "are stale"
        print(
            f"snapshots from {report.replay_from.isoformat()} on {stale} and need a replay; none was started. "
            "To run it:"
        )
        print(f"  POST {REPLAY_ROUTE} {body}")
        if not report.dry_run:
            print(
                "note: that day is the earliest this run wrote. If an earlier run wrote rows too (also one that "
                "stopped half way), replay from the earliest day of all the runs."
            )


def _cmd_fill_warrant_closes(
    db: Session,
    args: argparse.Namespace,
    fetch: ReportFetch | None,
    answer_fetch: AnswerFetch | None,
    now: datetime | None,
    today: date | None,
    sleep: Callable[[float], None] | None,
) -> int:
    named: dict[str, list[str] | None] = {"only": None, "skip": None}
    options = ""
    for option in named:
        for value in getattr(args, option) or []:
            symbol = value.strip().upper()
            if not symbol:
                print(f"error: --{option} takes a ledger symbol", file=sys.stderr)
                return 2
            named[option] = (named[option] or []) + [symbol]
            options += f" --{option} {symbol}"
    if not (math.isfinite(args.pause) and args.pause >= 0):
        print("error: --pause takes a finite number of seconds, zero or more", file=sys.stderr)
        return 2
    if args.max_requests < 1:
        print("error: --max-requests takes a whole number, one or more", file=sys.stderr)
        return 2
    cache = None
    if args.cache_dir is not None:
        if not args.cache_dir.strip():
            print("error: --cache-dir takes a directory", file=sys.stderr)
            return 2
        cache = ReportCache(args.cache_dir, answer_fetch, refresh=args.refresh)  # CacheDirUnusable: a ValueError
        fetch = cache
        options += f" --cache-dir {shlex.quote(str(cache.directory))}"
    elif args.refresh:
        print("error: --refresh goes with --cache-dir", file=sys.stderr)
        return 2
    elif fetch is None and answer_fetch is not None:
        def fetch(day: date, kind: str):  # the given answers, read as strictly as the exchange's
            return parse_warrant_report(answer_fetch(day, kind), day, kind)

    def progress(done: int, total: int) -> None:
        if done % 20 == 0 or done == total:
            print(f"asked {done} of {total} report(s)", file=sys.stderr, flush=True)

    kwargs = {"sleep": sleep} if sleep is not None else {}
    report = fill_warrant_closes(
        db, dry_run=args.dry_run, only=named["only"], skip=named["skip"], fetch=fetch, now=now,
        pause=args.pause, max_requests=args.max_requests, progress=progress, **kwargs,
    )
    _print_warrant_close_fill(report, today or ledger_today(), options, cache)
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    db_factory: Callable[[], Session] | None = None,
    source: BrokerSource | None = None,
    cipher: TokenCipher | None = None,
    today: date | None = None,
    sleep: Callable[[float], None] | None = None,
    accounting_fetch=None,
    close_fetch: HistoryFetch | None = None,
    now: datetime | None = None,
    ledger_close_fetch: SymbolHistoryFetch | None = None,
    warrant_report_fetch: ReportFetch | None = None,
    warrant_answer_fetch: AnswerFetch | None = None,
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
        if args.command == "sync":
            return _cmd_sync(db, args, source, cipher, today=today, sleep=sleep)
        if args.command == "runs":
            return _cmd_runs(db, args)
        if args.command == "positions":
            return _cmd_positions(db, args)
        if args.command == "confirm-history":
            return _cmd_confirm_history(db, args)
        if args.command == "confirm-residue":
            return _cmd_confirm_residue(db, args)
        if args.command == "remove-residue-adjustment":
            return _cmd_remove_residue_adjustment(db, args)
        if args.command == "declare-holding":
            return _cmd_declare_holding(db, args, today)
        if args.command == "post":
            return _cmd_post(db, args, accounting_fetch, close_fetch, now, today)
        if args.command == "undo-post":
            return _cmd_undo_post(db, args)
        if args.command == "fill-closes":
            return _cmd_fill_closes(db, args, close_fetch, now, today)
        if args.command == "fill-history-closes":
            return _cmd_fill_history_closes(db, args, ledger_close_fetch, now, today, sleep)
        if args.command == "fill-warrant-closes":
            return _cmd_fill_warrant_closes(
                db, args, warrant_report_fetch, warrant_answer_fetch, now, today, sleep
            )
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
        try:
            db.rollback()
        except SQLAlchemyError:
            pass  # the database is still away: the exit code and the line below are what matter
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
