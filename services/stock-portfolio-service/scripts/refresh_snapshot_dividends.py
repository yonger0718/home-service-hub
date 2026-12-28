"""Set the dividend total of the stored snapshot rows to what the ledger now counts.

One-shot, owner-run, for the day dividend rows were changed outside an import (a symbol given to an old broker
row by hand). A Firstrade import moves the stored totals itself. From the day given on, every snapshot row's
``total_dividends`` becomes the figure a replay of that day writes; no row is added or removed and no other column
is read or written. Dry run by default: it prints how many rows would change and the first and last of them.

    python -m scripts.refresh_snapshot_dividends 2031-03-01            # dry run
    python -m scripts.refresh_snapshot_dividends 2031-03-01 --apply
"""

import argparse
from datetime import date

from app.database import SessionLocal
from app.services import portfolio_snapshot_service
from app.services.broker_sync.locks import lock_ledger_for_write


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Set total_dividends of the stored snapshot rows again.")
    parser.add_argument("start", type=date.fromisoformat, help="first snapshot day to set (YYYY-MM-DD)")
    parser.add_argument("--apply", action="store_true", default=False, help="write instead of running a dry run")
    parser.add_argument("--list", action="store_true", default=False, help="print every changed row, not a summary")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    session = SessionLocal()
    try:
        if args.apply:
            lock_ledger_for_write(session, cash_flows=True)
        changed = portfolio_snapshot_service.refresh_dividends_of_existing_rows(session, args.start)
        if not changed:
            session.rollback()
            print("nothing to change")
            return 0
        shown = changed if args.list else [changed[0], changed[-1]] if len(changed) > 1 else changed
        for day, old, new in shown:
            print(f"{day.isoformat()} total_dividends {old} -> {new} ({new - old:+})")
        if args.apply:
            session.commit()
            print(f"updated {len(changed)} snapshot rows from {changed[0][0].isoformat()}")
        else:
            session.rollback()
            print(f"DRY RUN: would update {len(changed)} snapshot rows from {changed[0][0].isoformat()}")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
