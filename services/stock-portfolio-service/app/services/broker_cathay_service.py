from __future__ import annotations

import csv
import io
import json
import logging
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import portfolio as models
from ..models.cash_transaction import CashTxnSource
from . import cash_account_service, per_date_verify, portfolio_service as svc, symbol_map_service
from .import_service import (
    ImportResult,
    ParseError,
    ParseResult,
    ParsedRow,
    UnresolvedName,
    _transaction_fingerprint,
    file_import_quantity,
)

if TYPE_CHECKING:
    from ..models.cathay_statement import CathayStatementDay

CATHAY_SIDE_MAP: dict[str, tuple[str, str]] = {
    # (TransactionType.value, PositionSide.value)
    "現買": ("BUY", "LONG"),
    "資買": ("BUY", "LONG"),
    "沖買": ("BUY", "LONG"),
    "券買": ("BUY", "SHORT"),
    "現賣": ("SELL", "LONG"),
    "資賣": ("SELL", "LONG"),
    "沖賣": ("SELL", "LONG"),
    "券賣": ("SELL", "SHORT"),
}

logger = logging.getLogger(__name__)

_DATA_PATH = Path(__file__).resolve().parents[1] / "data/name_to_symbol.json"
_ALIASES_PATH = Path(__file__).resolve().parents[1] / "data/name_aliases.json"


def _load_name_to_symbol() -> dict[str, list[str]]:
    symbol_to_name = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    reverse: defaultdict[str, list[str]] = defaultdict(list)
    for symbol, name in symbol_to_name.items():
        reverse[name].append(symbol)
    return dict(reverse)


NAME_TO_SYMBOL: dict[str, list[str]] = _load_name_to_symbol()


def invalid_name_aliases(aliases: dict[str, str], name_to_symbol: dict[str, list[str]]) -> dict[str, str]:
    """Unusable aliases and why: the alias targets a code the map lacks, or it is itself a current name
    (it would silently change how that name resolves)."""
    known_codes = {code for codes in name_to_symbol.values() for code in codes}
    problems = {}
    for name, code in aliases.items():
        if code not in known_codes:
            problems[name] = f"name alias {name!r} points to unknown code {code!r}"
        elif name in name_to_symbol:
            problems[name] = f"name alias {name!r} is already a current name for {name_to_symbol[name]}"
    return problems


def _load_name_aliases(path: Path, name_to_symbol: dict[str, list[str]]) -> dict[str, str]:
    """Old or broker-short names the twstock map does not know, e.g. a pre-merger name.

    An unusable alias is dropped with a warning instead of stopping the service: a twstock refresh can
    delist a code. The unit suite checks the checked-in file strictly, so a refresh that breaks one fails
    the tests before it deploys.
    """
    aliases = json.loads(path.read_text(encoding="utf-8"))
    problems = invalid_name_aliases(aliases, name_to_symbol)
    for problem in problems.values():
        logger.warning("%s; alias ignored", problem)
    return {name: code for name, code in aliases.items() if name not in problems}


NAME_ALIASES: dict[str, str] = _load_name_aliases(_ALIASES_PATH, NAME_TO_SYMBOL)


def resolve_symbol(name: str, overrides: dict[str, str] | None = None) -> str:
    if overrides and name in overrides:
        # User-typed code may include broker suffixes or stray whitespace;
        # sanitize_symbol strips `.TW`/`.TWO`, uppercases, trims — same shape
        # the rest of the portfolio service stores. Reject empty/blank.
        override_symbol = svc.sanitize_symbol(overrides[name])
        if not override_symbol:
            raise ValueError(f"invalid override symbol for 股名='{name}'")
        return override_symbol
    if name in NAME_ALIASES:
        return NAME_ALIASES[name]
    candidates = NAME_TO_SYMBOL.get(name, [])
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) >= 2:
        raise ValueError(f"ambiguous symbol for 股名='{name}': {candidates}")
    raise ValueError(f"cannot resolve symbol for 股名='{name}'")


def _required(row: dict[str, str | None], key: str, row_index: int) -> str:
    value = (row.get(key) or "").strip()
    if not value:
        raise ValueError(f"row {row_index}: column '{key}' is required")
    return value


def _parse_decimal(value: str, key: str, row_index: int) -> Decimal:
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError(
            f"row {row_index}: column '{key}' is not a decimal: {value!r}"
        ) from exc


def _parse_quantity(value: str, row_index: int) -> int:
    normalized = value.replace(",", "")
    try:
        quantity = int(normalized)
    except ValueError as exc:
        raise ValueError(
            f"row {row_index}: column '成交股數' must be an integer (got {value!r})"
        ) from exc
    if quantity <= 0:
        raise ValueError(f"row {row_index}: column '成交股數' must be positive")
    return quantity


def _parse_trade_date(value: str, row_index: int) -> datetime:
    try:
        parsed = datetime.strptime(value, "%Y/%m/%d")
    except ValueError as exc:
        raise ValueError(
            f"row {row_index}: column '日期' is not YYYY/MM/DD: {value!r}"
        ) from exc
    return parsed.replace(tzinfo=timezone.utc)


def parse_cathay_rows(
    raw_bytes: bytes,
    *,
    name_overrides: dict[str, str] | None = None,
) -> ParseResult:
    stream = io.StringIO(raw_bytes.decode("utf-8-sig"))
    stream.readline()
    reader = csv.DictReader(stream)
    rows: list[ParsedRow] = []
    errors: list[ParseError] = []
    unresolved_occurrences: defaultdict[str, int] = defaultdict(int)
    unresolved_dates: defaultdict[str, set[str]] = defaultdict(set)
    for row_index, raw_row in enumerate(reader, start=1):
        try:
            name = _required(raw_row, "股名", row_index)
            trade_date = _parse_trade_date(_required(raw_row, "日期", row_index), row_index)
            try:
                symbol = resolve_symbol(name, name_overrides)
            except ValueError as exc:
                # Both "cannot resolve" (unknown) and "ambiguous symbol"
                # (multiple candidates in NAME_TO_SYMBOL) surface to the
                # override UX — the user picks the right ticker. Other
                # ValueErrors (e.g. invalid override) still propagate.
                msg = str(exc)
                if "cannot resolve" in msg or "ambiguous symbol" in msg:
                    unresolved_occurrences[name] += 1
                    unresolved_dates[name].add(trade_date.date().isoformat())
                    continue
                raise
            side = _required(raw_row, "買賣別", row_index)
            mapping = CATHAY_SIDE_MAP.get(side)
            if mapping is None:
                raise ValueError(f"row {row_index}: unsupported 買賣別 {side!r}")
            broker_day_trade_marker = side if side in ("沖買", "沖賣") else None
            type_, position_side = mapping
            quantity = _parse_quantity(_required(raw_row, "成交股數", row_index), row_index)
            price = _parse_decimal(_required(raw_row, "成交價", row_index), "成交價", row_index)
            if price <= 0:
                raise ValueError(f"row {row_index}: column '成交價' must be positive")
            base_fee = _parse_decimal((raw_row.get("手續費") or "0").strip() or "0", "手續費", row_index)
            interest = _parse_decimal((raw_row.get("利息") or "0").strip() or "0", "利息", row_index)
            borrow_fee = _parse_decimal(
                (raw_row.get("券手續費/標借費") or "0").strip() or "0",
                "券手續費/標借費",
                row_index,
            )
            tax = _parse_decimal((raw_row.get("交易稅") or "0").strip() or "0", "交易稅", row_index)
            if base_fee < 0:
                raise ValueError(f"row {row_index}: column '手續費' must be non-negative")
            if interest < 0:
                raise ValueError(f"row {row_index}: column '利息' must be non-negative")
            if borrow_fee < 0:
                raise ValueError(f"row {row_index}: column '券手續費/標借費' must be non-negative")
            if tax < 0:
                raise ValueError(f"row {row_index}: column '交易稅' must be non-negative")
            # Fold 利息 (margin / short interest) + 券手續費 (short borrow fee)
            # into `fee`. Legacy DB rows imported before this change persisted
            # only `手續費` — re-importing those rows will NOT match the
            # legacy fingerprint nor the business-key (both filter on `fee`),
            # so the rehash path falls through to insert and CREATES A
            # DUPLICATE. Operators must SQL-patch the legacy rows directly
            # (see add-short-position-pool design.md Migration Plan).
            fee = base_fee + interest + borrow_fee
            order_id = (raw_row.get("委託書號") or "").strip() or None
            fingerprint = _transaction_fingerprint(
                symbol,
                type_,
                quantity,
                price,
                trade_date,
                fee,
                tax,
                order_id=order_id,
                position_side=position_side,
            )
            rows.append(
                ParsedRow(
                    row_index=row_index,
                    fingerprint=fingerprint,
                    payload={
                        "symbol": symbol,
                        "type": type_,
                        "position_side": position_side,
                        "quantity": quantity,
                        "price": price,
                        "trade_date": trade_date,
                        "fee": fee,
                        "tax": tax,
                        "name": name,
                        "order_id": order_id,
                        "broker_subtype": side[0],
                        "broker_day_trade_marker": broker_day_trade_marker,
                    },
                )
            )
        except ValueError as exc:
            errors.append(ParseError(row_index=row_index, message=str(exc)))
    unresolved_names = [
        UnresolvedName(
            name=name,
            occurrences=occurrences,
            sample_dates=sorted(unresolved_dates[name], reverse=True)[:3],
        )
        for name, occurrences in unresolved_occurrences.items()
    ]
    return ParseResult(rows=rows, errors=errors, unresolved_names=unresolved_names)


def _row_business_key(row: ParsedRow) -> tuple:
    """Stable hashable key for matching across the calendar date (time stripped).

    Includes `position_side` so same-day LONG/SHORT rows with otherwise
    identical fields (rare but possible — e.g., 現買 alongside 券買 same
    symbol/qty/price/date) cannot be cross-matched and have side/fingerprint
    rewritten onto the wrong DB row.
    """
    p = row.payload
    return (
        p["symbol"],
        p["type"],
        p.get("position_side", models.PositionSide.LONG.value),
        p["quantity"],
        p["price"],
        p["fee"],
        p["tax"],
        p["trade_date"].date(),
    )


def _build_business_key_index(
    db: Session, rows: list[ParsedRow]
) -> dict[tuple, list[tuple[int, str | None]]]:
    """Pre-fetch all DB rows whose business key matches anything in this batch,
    grouped by `_row_business_key`. Used by `_dry_run_rehash` so the preview
    mirrors commit-time `_business_key_match` without hitting the DB once per
    parsed row. Returns `{key: [(id, fingerprint), ...]}` sorted by id."""
    if not rows:
        return {}
    keys_by_date: defaultdict[date, set[tuple]] = defaultdict(set)
    for row in rows:
        keys_by_date[row.payload["trade_date"].date()].add(_row_business_key(row))
    index: dict[tuple, list[tuple[int, str | None]]] = defaultdict(list)
    for trade_date_only, _ in keys_by_date.items():
        candidates = (
            db.query(
                models.Transaction.id,
                models.Transaction.symbol,
                models.Transaction.type,
                models.Transaction.position_side,
                models.Transaction.quantity,
                models.Transaction.price,
                models.Transaction.fee,
                models.Transaction.tax,
                models.Transaction.import_fingerprint,
            )
            .filter(func.date(models.Transaction.trade_date) == trade_date_only)
            .filter(models.Transaction.adjustment_kind.is_(None))  # an adjustment is no trade
            .order_by(models.Transaction.id)
            .all()
        )
        for cand_id, symbol, type_, position_side, quantity, price, fee, tax, fingerprint in candidates:
            side_value = (
                position_side.value
                if position_side is not None
                else models.PositionSide.LONG.value
            )
            key = (
                symbol,
                type_.value,
                side_value,
                quantity,
                price,
                fee,
                tax,
                trade_date_only,
            )
            index[key].append((cand_id, fingerprint))
    return index


def _peek_business_key_match(
    index: dict[tuple, list[tuple[int, str | None]]],
    row: ParsedRow,
    claimed_ids: set[int],
    batch_fingerprints: set[str],
    row_new_fp: str,
) -> int | None:
    """Dry-run twin of `_business_key_match`. Returns the first DB id whose
    fingerprint isn't already on the new scheme (would_skip_duplicate territory)
    nor produced by another parsed row (twin protection)."""
    candidates = index.get(_row_business_key(row), [])
    for cand_id, fingerprint in candidates:
        if cand_id in claimed_ids:
            continue
        if fingerprint == row_new_fp:
            return None
        if fingerprint in batch_fingerprints:
            continue
        return cand_id
    return None


def _business_key_match(
    db: Session,
    row: ParsedRow,
    claimed_ids: set[int],
    batch_fingerprints: set[str],
) -> models.Transaction | None:
    """Fallback rehash key: match an existing row by symbol+type+qty+price+fee+tax on
    the same calendar date, ignoring the stored time-of-day. Pre-cathay rows were
    inserted via manual entry / older importers that set trade_date to the moment of
    entry (e.g. 13:30 TPE), so the legacy fingerprint — which hashes the full
    datetime — would never match a cathay parse (which uses 00:00 UTC). Pop the first
    unclaimed candidate; the caller is responsible for tracking ids it has already
    paired so repeated CSV rows of an identical business key pair 1:1 with DB rows."""
    payload = row.payload
    date_only = payload["trade_date"].date()
    candidates = (
        db.query(models.Transaction)
        .filter(
            models.Transaction.symbol == payload["symbol"],
            models.Transaction.type == models.TransactionType(payload["type"]),
            models.Transaction.position_side == models.PositionSide(
                payload.get("position_side", models.PositionSide.LONG.value)
            ),
            models.Transaction.quantity == payload["quantity"],
            models.Transaction.price == payload["price"],
            models.Transaction.fee == payload["fee"],
            models.Transaction.tax == payload["tax"],
            func.date(models.Transaction.trade_date) == date_only,
            models.Transaction.adjustment_kind.is_(None),  # an adjustment is no trade
        )
        .order_by(models.Transaction.id)
        .all()
    )
    for cand in candidates:
        if cand.id in claimed_ids:
            continue
        if cand.import_fingerprint == row.fingerprint:
            # Already on the new scheme — let the duplicate-check branch handle it
            # so the row is counted as a skip, not a rehash.
            return None
        if cand.import_fingerprint in batch_fingerprints:
            # Candidate's fingerprint is one this batch will produce — meaning it was
            # inserted (or rehashed) earlier in this loop, not a stale legacy row.
            # Skipping prevents same-day "twin" CSV rows (different order_id, identical
            # business key) from cannibalising each other's inserts.
            continue
        return cand
    return None


def _legacy_fingerprint(row: ParsedRow) -> str:
    payload = row.payload
    return _transaction_fingerprint(
        payload["symbol"],
        payload["type"],
        payload["quantity"],
        payload["price"],
        payload["trade_date"],
        payload["fee"],
        payload["tax"],
    )


def _insert_transaction(
    db: Session,
    row: ParsedRow,
    cash_account_id: int | None = None,
) -> models.Transaction:
    # Broker statement is canonical: every row was filled, so the ledger guard the
    # generic path uses (which forbids selling without holdings) would wrongly reject
    # 融券/沖賣 short opens. Trust the statement and skip ledger validation here.
    payload = dict(row.payload)
    payload["type"] = models.TransactionType(payload["type"])
    payload["position_side"] = models.PositionSide(
        payload.get("position_side", models.PositionSide.LONG.value)
    )
    tx = models.Transaction(
        symbol=payload["symbol"],
        market="TW",
        name=payload["name"],
        type=payload["type"],
        position_side=payload["position_side"],
        quantity=file_import_quantity(payload["quantity"]),
        price=payload["price"],
        currency="TWD",
        fx_rate_to_twd=None,
        trade_date=payload["trade_date"],
        fee=payload["fee"],
        tax=payload["tax"],
        broker=models.Broker.TW_CATHAY.value,
        broker_day_trade_marker=payload.get("broker_day_trade_marker"),
        instrument_type=symbol_map_service.lookup_warrant_type(db, payload["symbol"]),
        import_fingerprint=row.fingerprint,
        paid_with_points=payload.get("paid_with_points", False),
    )
    db.add(tx)
    db.flush()
    svc._recompute_day_trade_flags(
        db, tx.symbol, svc._trade_calendar_date(tx.trade_date)
    )
    if cash_account_service.cash_leg_enabled():
        account_id = cash_account_id
        if account_id is None:
            account_id = cash_account_service.resolve_default_cathay_twd_account(db).id
        cash_account_service.sync_transaction_cash_legs(
            db,
            tx,
            account_id,
            CashTxnSource.CSV_IMPORT,
        )
    return tx


def _judge_owned(
    owned_rows: dict[date, list[ParsedRow]], owned: dict[date, CathayStatementDay]
) -> tuple[int, list[ParseError]]:
    """§5.5: rows on a statement-owned date are compared, never written.

    Each date's rows become ``covered`` when they sum to the accepted lines, else
    each becomes an ``error`` naming the date. Returns (covered count, errors).
    """
    from . import broker_cathay_statement_service as stmt

    covered = 0
    errors: list[ParseError] = []
    for trade_date in sorted(owned_rows):
        rows = owned_rows[trade_date]
        if stmt.covered_check(rows, owned[trade_date].canonical_lines):
            for row in rows:
                row.status = "covered"
            covered += len(rows)
            continue
        for row in rows:
            row.status = "error"
            errors.append(ParseError(
                row_index=row.row_index,
                message=(
                    f"row {row.row_index}: {trade_date.isoformat()} is owned by a 國泰 daily statement "
                    "and this date's CSV rows differ from it; nothing of that date is imported"
                ),
            ))
    errors.sort(key=lambda error: error.row_index)
    return covered, errors


def _batch_dates(rows: list[ParsedRow]) -> set[date]:
    return {row.payload["trade_date"].date() for row in rows}


def _dry_run_rehash(db: Session, parsed: ParseResult) -> ImportResult:
    from . import broker_cathay_statement_service as stmt

    # Ownership read once, without the lock; the commit re-reads it under the lock.
    owned = stmt.owned_days(db, _batch_dates(parsed.rows))
    owned_rows, free_rows = stmt.split_owned(parsed.rows, owned)
    covered, owned_errors = _judge_owned(owned_rows, owned)
    existing = {
        fingerprint
        for (fingerprint,) in db.query(models.Transaction.import_fingerprint)
        .filter(models.Transaction.import_fingerprint.is_not(None))
        .all()
    }
    adjustments = {
        fingerprint
        for (fingerprint,) in db.query(models.Transaction.import_fingerprint)
        .filter(models.Transaction.adjustment_kind.is_not(None))
    }
    available_legacy = existing - adjustments
    simulated_fingerprints = set(existing)
    # Build a business-key index once so the dry-run mirrors the commit-path
    # `_business_key_match` fallback for rows whose legacy fingerprint never
    # existed (pre-cathay rows whose stored trade_date had a wall-clock time).
    business_index = _build_business_key_index(db, free_rows)
    batch_fingerprints = {r.fingerprint for r in free_rows}
    claimed_business_ids: set[int] = set()
    would_rehash = 0
    would_insert = 0
    would_skip_duplicate = 0
    for row in free_rows:
        legacy_fp = _legacy_fingerprint(row)
        new_fp = row.fingerprint
        if legacy_fp in available_legacy:
            # Claim the matching DB row's id so the business-key fallback
            # cannot also grab it for a twin parsed row with the same business
            # key. Without this, two CSV rows can both "rehash" the same DB row.
            for cand_id, fp in business_index.get(_row_business_key(row), []):
                if fp == legacy_fp and cand_id not in claimed_business_ids:
                    claimed_business_ids.add(cand_id)
                    break
            would_rehash += 1
            # A rehash re-stamps an already-stored row in place: nothing is inserted.
            row.status = "rehash"
            available_legacy.remove(legacy_fp)
            simulated_fingerprints.discard(legacy_fp)
            simulated_fingerprints.add(new_fp)
            continue
        if new_fp in simulated_fingerprints:
            would_skip_duplicate += 1
            row.status = "duplicate"
            continue
        # Mirror commit-path business-key fallback. Skip candidates whose
        # fingerprint is one this batch already produces (twin-protection) or
        # that the dup-check branch would handle (cand.fp == new_fp).
        match_id = _peek_business_key_match(
            business_index,
            row,
            claimed_business_ids,
            batch_fingerprints,
            new_fp,
        )
        if match_id is not None:
            claimed_business_ids.add(match_id)
            would_rehash += 1
            row.status = "rehash"
            simulated_fingerprints.add(new_fp)
            continue
        would_insert += 1
        row.status = "new"
        simulated_fingerprints.add(new_fp)
    return ImportResult(
        parsed=len(parsed.rows),
        created=0,
        skipped_duplicates=0,
        errors=list(parsed.errors) + owned_errors,
        dry_run=True,
        created_ids=[],
        skipped_unresolved=sum(
            unresolved.occurrences for unresolved in parsed.unresolved_names
        ),
        unresolved_names=parsed.unresolved_names,
        would_rehash=would_rehash,
        would_insert=would_insert,
        would_skip_duplicate=would_skip_duplicate,
        covered=covered,
    )


def _clear_statuses(rows: list[ParsedRow]) -> None:
    # Whole-batch rejection: no row was judged individually, nothing was written.
    for row in rows:
        row.status = None


def _commit_rehash(
    db: Session, parsed: ParseResult, *, batch_rows: list[ParsedRow] | None = None
) -> ImportResult:
    # ``batch_rows``: every row of the upload, including the ones filtered out of
    # ``parsed`` (unverified overrides) — a whole-batch rejection clears them all.
    batch = parsed.rows if batch_rows is None else batch_rows
    if parsed.errors:
        db.rollback()
        _clear_statuses(batch)
        return ImportResult(
            parsed=len(parsed.rows),
            created=0,
            skipped_duplicates=0,
            errors=list(parsed.errors),
            dry_run=False,
            created_ids=[],
            skipped_unresolved=sum(
                unresolved.occurrences for unresolved in parsed.unresolved_names
            ),
            unresolved_names=parsed.unresolved_names,
        )

    from . import broker_cathay_statement_service as stmt

    created_ids: list[int] = []
    errors: list[ParseError] = []
    created = 0
    skipped_duplicates = 0
    rehashed = 0
    covered = 0
    if db.in_transaction():
        db.rollback()
    claimed_ids: set[int] = set()
    try:
        with db.begin():
            # §5.3: the per-date lock shared with the statement commit comes first;
            # ownership is re-read under it, nothing decided before is reused.
            dates = _batch_dates(parsed.rows)
            stmt.lock_trade_dates(db, dates)
            owned = stmt.owned_days(db, dates)
            owned_rows, free_rows = stmt.split_owned(parsed.rows, owned)
            covered, errors = _judge_owned(owned_rows, owned)
            batch_fingerprints = {row.fingerprint for row in free_rows}
            cash_account_id: int | None = None
            if cash_account_service.cash_leg_enabled():
                cash_account_id = cash_account_service.resolve_default_cathay_twd_account(db).id
            for row in free_rows:
                legacy_fp = _legacy_fingerprint(row)
                existing = (
                    db.query(models.Transaction)
                    .filter_by(import_fingerprint=legacy_fp, adjustment_kind=None)
                    .one_or_none()
                )
                if existing is not None:
                    existing.import_fingerprint = row.fingerprint
                    existing.position_side = models.PositionSide(
                        row.payload.get(
                            "position_side", models.PositionSide.LONG.value
                        )
                    )
                    existing.broker_day_trade_marker = row.payload.get("broker_day_trade_marker")
                    if existing.instrument_type is None:
                        existing.instrument_type = symbol_map_service.lookup_warrant_type(db, existing.symbol)
                    db.flush()
                    svc._recompute_day_trade_flags(
                        db, existing.symbol, svc._trade_calendar_date(existing.trade_date)
                    )
                    if cash_account_id is not None:
                        cash_account_service.sync_transaction_cash_legs(
                            db,
                            existing,
                            cash_account_id,
                            CashTxnSource.CSV_IMPORT,
                        )
                    rehashed += 1
                    row.status = "rehash"
                    continue
                duplicate = (
                    db.query(models.Transaction)
                    .filter_by(import_fingerprint=row.fingerprint)
                    .one_or_none()
                )
                if duplicate is not None:
                    skipped_duplicates += 1
                    row.status = "duplicate"
                    continue
                business_match = _business_key_match(db, row, claimed_ids, batch_fingerprints)
                if business_match is not None:
                    business_match.import_fingerprint = row.fingerprint
                    business_match.position_side = models.PositionSide(
                        row.payload.get(
                            "position_side", models.PositionSide.LONG.value
                        )
                    )
                    # Normalize trade_date to the parsed value so the column matches
                    # what future fingerprints will hash; day-trade detection already
                    # strips time so this is harmless to downstream logic.
                    business_match.trade_date = row.payload["trade_date"]
                    business_match.broker_day_trade_marker = row.payload.get("broker_day_trade_marker")
                    if business_match.instrument_type is None:
                        business_match.instrument_type = symbol_map_service.lookup_warrant_type(db, business_match.symbol)
                    claimed_ids.add(business_match.id)
                    db.flush()
                    svc._recompute_day_trade_flags(
                        db, business_match.symbol, svc._trade_calendar_date(business_match.trade_date)
                    )
                    if cash_account_id is not None:
                        cash_account_service.sync_transaction_cash_legs(
                            db,
                            business_match,
                            cash_account_id,
                            CashTxnSource.CSV_IMPORT,
                        )
                    rehashed += 1
                    row.status = "rehash"
                    continue
                tx = _insert_transaction(db, row, cash_account_id)
                created += 1
                created_ids.append(tx.id)
                row.status = "new"
    except (
        cash_account_service.CashAccountNotFound,
        cash_account_service.CashAccountAmbiguous,
    ):
        db.rollback()
        raise
    except ValueError as exc:
        db.rollback()
        # Whole batch rolled back: the owned-date verdicts go with it.
        errors = [ParseError(row_index=0, message=str(exc))]
        created_ids.clear()
        created = 0
        rehashed = 0
        skipped_duplicates = 0
        covered = 0
        _clear_statuses(batch)
    except IntegrityError as exc:
        db.rollback()
        # Whole batch rolled back: the owned-date verdicts go with it.
        errors = [ParseError(row_index=0, message=str(exc))]
        created_ids.clear()
        created = 0
        rehashed = 0
        skipped_duplicates = 0
        covered = 0
        _clear_statuses(batch)
    return ImportResult(
        parsed=len(parsed.rows),
        created=created,
        skipped_duplicates=skipped_duplicates,
        errors=errors,
        dry_run=False,
        created_ids=created_ids,
        rehashed=rehashed,
        skipped_unresolved=sum(
            unresolved.occurrences for unresolved in parsed.unresolved_names
        ),
        unresolved_names=parsed.unresolved_names,
        covered=covered,
    )


def parse_cathay_transactions_csv(
    raw_bytes: bytes,
    *,
    dry_run: bool,
    db: Session,
    name_overrides: dict[str, str] | None = None,
    confirmed_overrides: set[str] | None = None,
    parsed: ParseResult | None = None,
) -> ImportResult:
    """Dry-run or commit a Cathay CSV.

    ``parsed`` — the router's own ``parse_cathay_rows`` result for the same
    bytes and overrides — is reused so the per-row ``status`` stamped here
    lands on the rows the response serialises.
    """
    if parsed is None:
        parsed = parse_cathay_rows(raw_bytes, name_overrides=name_overrides)
    name_to_earliest_date: dict[str, date] = {}
    for row in parsed.rows:
        name = row.payload["name"]
        trade_date = row.payload["trade_date"].date()
        current_earliest = name_to_earliest_date.get(name)
        if current_earliest is None or trade_date < current_earliest:
            name_to_earliest_date[name] = trade_date
    name_to_code = {
        name: code
        for name, code in (name_overrides or {}).items()
        if name in name_to_earliest_date
    }
    validations = (
        per_date_verify.verify_overrides(
            name_to_code=name_to_code,
            name_to_earliest_date=name_to_earliest_date,
            confirmed=confirmed_overrides or set(),
        )
        if name_to_code
        else []
    )
    verified_names = {
        validation.name
        for validation in validations
        if validation.status in {"verified", "user_overridden"}
    }
    unverified_names = set(name_to_code) - verified_names
    filtered_rows = [
        row for row in parsed.rows if row.payload["name"] not in unverified_names
    ]
    for row in parsed.rows:
        if row.payload["name"] in unverified_names:
            row.status = "unresolved"
    skipped_unverified = len(parsed.rows) - len(filtered_rows)
    filtered = ParseResult(
        rows=filtered_rows,
        errors=parsed.errors,
        unresolved_names=parsed.unresolved_names,
    )
    if dry_run:
        result = _dry_run_rehash(db, filtered)
    else:
        result = _commit_rehash(db, filtered, batch_rows=parsed.rows)
    result.override_validations = validations
    result.skipped_unverified = skipped_unverified
    return result
