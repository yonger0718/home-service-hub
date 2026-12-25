"""Owner's command line for Firstrade import batches: list, show, preview, confirm, reject, undo.

It prints ids, states, counts, days and digests. No symbol, amount, quantity or file name is printed.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.import_batch import IMPORT_BATCH_STATES, BrokerImportBatch
from app.services import import_batch_service as service


def _counts(batch: BrokerImportBatch) -> str:
    return " ".join(f"{outcome}={getattr(batch, f'rows_{outcome}')}" for outcome in service.OUTCOMES)


def _print_line(batch: BrokerImportBatch) -> None:
    coverage = f"{batch.coverage_start}..{batch.coverage_end}" if batch.coverage_start else "-"
    print(f"batch {batch.id} {batch.state}: {_counts(batch)} coverage={coverage} held_from={batch.held_from}")


def _print_batch(batch: BrokerImportBatch, *, rows: bool = False) -> None:
    _print_line(batch)
    for warning in batch.warnings:
        print(f"warning: {warning['code']} previous_end={warning['previous_end']} first_day={warning['first_day']}")
    if rows:
        for row in batch.preview_rows:
            notes = [row["code"]] if row["code"] else []
            notes += ["fx_pending"] if row["fx_pending"] else []
            print(f"  row {row['row']}: {row['outcome']} {row['kind'] or '-'} {row['day'] or '-'} {' '.join(notes)}".rstrip())
    if batch.state == "waiting":
        print(f"file_sha256={batch.file_sha256}")
        print(f"preview_digest={batch.preview_digest}")
        print(
            f"  to write the {batch.rows_new} new row(s): confirm {batch.id} --file-sha256 {batch.file_sha256} "
            f"--preview-digest {batch.preview_digest}"
        )


def _cmd_list(db: Session, args: argparse.Namespace) -> int:
    batches = service.list_batches(db, state=args.state)
    for batch in batches:
        _print_line(batch)
    if not batches:
        print("no batches")
    return 0


def _cmd_preview(db: Session, args: argparse.Namespace, now: datetime | None) -> int:
    try:
        with open(args.file, "rb") as handle:
            raw = handle.read(service.MAX_FILE_BYTES + 1)
    except OSError as exc:
        print(f"error: the file cannot be read ({type(exc).__name__})", file=sys.stderr)
        return 2
    batch, created = service.post_file(db, raw, Path(args.file).name, now=now)
    print("new batch" if created else "this file has a batch already")
    _print_batch(batch, rows=True)
    return 0


def _cmd_confirm(db: Session, args: argparse.Namespace, now: datetime | None) -> int:
    done = service.confirm(
        db, args.batch, file_sha256=args.file_sha256, preview_digest=args.preview_digest, now=now
    )
    print(f"batch {done.batch.id} {done.batch.state}: {done.rows_written} row(s) written to the ledger")
    follow_up = done.follow_up
    print(f"recalculate from: {follow_up.recalc_from or '-'} (not started)")
    if follow_up.closes_missing is None:
        print("closes missing: unknown, the market calendar does not cover these days")
    elif follow_up.closes_missing:
        days = [day for _symbol, day in follow_up.closes_missing]
        symbols = {symbol for symbol, _day in follow_up.closes_missing}
        print(
            f"closes missing: {len(days)} for {len(symbols)} symbol(s), {min(days)}..{max(days)} (not fetched)"
        )
    else:
        print("closes missing: 0")
    return 0


def _cmd_undo(db: Session, args: argparse.Namespace, now: datetime | None) -> int:
    if args.confirm is None:
        review = service.review_undo(db, args.batch)
    else:
        review = service.undo(db, args.batch, confirm=args.confirm, now=now)
    print(
        f"batch {args.batch}: {review.rows} row(s) ({review.transactions} trade(s), {review.cash_flows} cash flow(s)) "
        f"{'removed from the ledger' if review.undone else 'would be removed'}"
    )
    if not review.undone:
        print(f"confirm={review.confirmation}")
        print(f"  to undo it: undo {args.batch} --confirm {review.confirmation}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli.import_batches", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="the batches, newest first")
    listing.add_argument("--state", choices=IMPORT_BATCH_STATES)
    commands.add_parser("show", help="one batch and the outcome of every row").add_argument("batch", type=int)
    commands.add_parser("preview", help="keep a file as a waiting batch").add_argument("file")
    confirm = commands.add_parser("confirm", help="write the new rows of a waiting batch")
    confirm.add_argument("batch", type=int)
    confirm.add_argument("--file-sha256", required=True)
    confirm.add_argument("--preview-digest", required=True)
    commands.add_parser("reject", help="close a waiting batch without writing").add_argument("batch", type=int)
    undo = commands.add_parser("undo", help="remove the rows a confirmed batch wrote")
    undo.add_argument("batch", type=int)
    undo.add_argument("--confirm", metavar="VALUE", help="the value the report printed; without it nothing changes")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    db_factory: Callable[[], Session] | None = None,
    now: datetime | None = None,
) -> int:
    args = _build_parser().parse_args(argv)
    if db_factory is None:
        from app.database import SessionLocal

        db_factory = SessionLocal

    db = db_factory()
    try:
        if args.command == "list":
            return _cmd_list(db, args)
        if args.command == "show":
            _print_batch(service.get_batch(db, args.batch), rows=True)
            return 0
        if args.command == "preview":
            return _cmd_preview(db, args, now)
        if args.command == "confirm":
            return _cmd_confirm(db, args, now)
        if args.command == "reject":
            _print_line(service.reject(db, args.batch, now=now))
            return 0
        return _cmd_undo(db, args, now)
    except service.BatchRefused as exc:
        print(f"error: {exc.code}: {exc}", file=sys.stderr)
        if exc.batch is not None:
            _print_batch(exc.batch, rows=True)
        return 1
    except SQLAlchemyError as exc:
        # The message of a database error carries the statement's parameters; print its kind only.
        print(f"error: database error ({type(exc).__name__})", file=sys.stderr)
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
