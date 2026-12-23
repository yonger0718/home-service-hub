"""Compare a connection's ledger positions against its latest complete holdings fetch."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    BrokerSourceHolding,
    BrokerSourceTransaction,
    BrokerSyncRun,
)
from app.models.portfolio import PositionSide, Transaction, TransactionType
from app.services.portfolio_service import (
    _apply_corp_action_factors,
    _load_corp_actions_by_symbol,
    sanitize_symbol,
)

from .securities import cash_currency
from .tolerances import FOUR_DECIMAL_HALF_STEP, QUANTITY_EQUAL

_ZERO = Decimal("0")


@dataclass(frozen=True)
class PositionLine:
    symbol: str
    ledger_quantity: Decimal            # LONG rows of that broker: buys minus sells, split-adjusted to today
    source_quantity: Decimal            # 0 when the source does not hold it
    difference: Decimal                 # ledger - source
    bound: Decimal                      # rounding bound
    kind: str                           # "equal" | "rounding" | "residue" | "difference" | "source_only"
    source_cost_basis: Decimal | None   # reported only, never copied anywhere
    ledger_rows: int


@dataclass(frozen=True)
class CashHolding:
    """Cash the source lists among the holdings. The ledger keeps cash elsewhere, so it is shown and not compared."""

    symbol: str                         # the source's own ticker, CUR:XXX
    currency: str
    quantity: Decimal


@dataclass(frozen=True)
class PositionReport:
    holdings_run_id: int | None
    problem: str | None                 # why no comparison could be made; lines is empty then
    lines: tuple[PositionLine, ...]     # sorted by symbol; symbols equal to zero on both sides are left out
    uncomparable: int                   # source holdings with no symbol or in state "error"
    cash: tuple[CashHolding, ...] = ()  # not compared: no line, no difference, not uncomparable
    # Source holdings stored without a security type (the next sync fills it). Nothing is concluded from them:
    # they are not cash and not a position, and a symbol one of them names gets no line.
    type_unknown: int = 0

    def open_residues(self) -> tuple[PositionLine, ...]:
        return tuple(line for line in self.lines if line.kind == "residue")

    def differences(self) -> tuple[PositionLine, ...]:
        return tuple(line for line in self.lines if line.kind in ("difference", "source_only"))


def _parse_requested_accounts(raw: str | None) -> set[str] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        return None
    return set(parsed)


def _nothing_held(ledger: Decimal, source: Decimal) -> bool:
    return abs(ledger) <= QUANTITY_EQUAL and abs(source) <= QUANTITY_EQUAL


def is_equal_position(ledger: Decimal, source: Decimal) -> bool:
    """Whether ``compare_positions`` finds nothing to report: an ``equal`` line, or no line because neither holds any."""
    return _nothing_held(ledger, source) or abs(ledger - source) <= QUANTITY_EQUAL


def _classify(
    ledger: Decimal,
    source: Decimal,
    bound: Decimal,
    ledger_rows: int,
) -> str:
    diff = ledger - source
    if is_equal_position(ledger, source):
        return "equal"
    if abs(source) <= QUANTITY_EQUAL and abs(ledger) > QUANTITY_EQUAL and abs(ledger) <= bound:
        return "residue"
    if abs(source) > QUANTITY_EQUAL and abs(diff) <= bound:
        return "rounding"
    if ledger_rows == 0:
        return "source_only"
    return "difference"


def compare_positions(
    db: Session, connection: BrokerConnection, *, exact_ids: frozenset[int] = frozenset()
) -> PositionReport:
    """Compare ledger LONG positions of connection.broker with the latest complete holdings fetch.

    Read only; performs no commit or flush of changes. ``exact_ids`` are ledger rows that carry the source's
    own quantity although no staged row is linked to them yet; like posted rows they add nothing to the bound.
    """
    holdings_run = (
        db.query(BrokerSyncRun)
        .filter(
            BrokerSyncRun.connection_id == connection.id,
            BrokerSyncRun.kind == "holdings",
            BrokerSyncRun.result == "ok",
            BrokerSyncRun.complete_fetch.is_(True),
        )
        .order_by(BrokerSyncRun.id.desc())
        .first()
    )
    if holdings_run is None:
        return PositionReport(
            holdings_run_id=None,
            problem="no complete holdings fetch",
            lines=(),
            uncomparable=0,
        )

    enabled_account_ids = {
        row.source_account_id
        for row in db.query(BrokerConnectionAccount)
        .filter(
            BrokerConnectionAccount.connection_id == connection.id,
            BrokerConnectionAccount.enabled.is_(True),
        )
        .all()
    }
    requested = _parse_requested_accounts(holdings_run.requested_accounts)
    if requested is None or requested != enabled_account_ids:
        return PositionReport(
            holdings_run_id=holdings_run.id,
            problem="the latest holdings fetch does not cover the enabled accounts",
            lines=(),
            uncomparable=0,
        )

    source_qty: dict[str, Decimal] = {}
    source_cost_basis: dict[str, Decimal | None] = {}
    uncomparable = 0
    cash: list[CashHolding] = []
    type_unknown = 0
    symbols_of_unknown_type: set[str] = set()

    holding_rows = (
        db.query(BrokerSourceHolding)
        .filter(BrokerSourceHolding.run_id == holdings_run.id)
        .all()
    )
    for row in holding_rows:
        if row.source_account_id not in enabled_account_ids:
            continue
        norm_sym = sanitize_symbol(row.symbol or "").upper()
        if row.state != "staged" or row.quantity is None:
            uncomparable += 1
            continue
        if row.security_type is None:
            # Not known is not "a position" and not "cash": no guess from the ticker alone.
            type_unknown += 1
            if norm_sym:
                symbols_of_unknown_type.add(norm_sym)
            continue
        currency = cash_currency(row.security_type, row.symbol)
        if currency is not None:
            cash.append(CashHolding(symbol=row.symbol, currency=currency, quantity=Decimal(row.quantity)))
            continue
        if not norm_sym:
            uncomparable += 1
            continue
        source_qty[norm_sym] = source_qty.get(norm_sym, _ZERO) + Decimal(row.quantity)
        if norm_sym not in source_cost_basis:
            source_cost_basis[norm_sym] = (
                Decimal(row.cost_basis) if row.cost_basis is not None else None
            )
        else:
            existing_cb = source_cost_basis[norm_sym]
            if existing_cb is None or row.cost_basis is None:
                source_cost_basis[norm_sym] = None
            else:
                source_cost_basis[norm_sym] = existing_cb + Decimal(row.cost_basis)

    posted_tx_ids = {
        tx_id
        for (tx_id,) in db.query(BrokerSourceTransaction.ledger_transaction_id)
        .filter(
            BrokerSourceTransaction.state == "posted",
            BrokerSourceTransaction.ledger_transaction_id.isnot(None),
        )
        .all()
    } | exact_ids

    ledger_txns = (
        db.query(Transaction)
        .filter(
            Transaction.broker == connection.broker,
            Transaction.position_side == PositionSide.LONG,
        )
        .order_by(Transaction.trade_date, Transaction.type.asc(), Transaction.id)
        .all()
    )
    actions_by_symbol = _load_corp_actions_by_symbol(db)
    adjusted_txns = _apply_corp_action_factors(ledger_txns, actions_by_symbol)

    ledger_qty: dict[str, Decimal] = {}
    ledger_bound: dict[str, Decimal] = {}
    ledger_rows_count: dict[str, int] = {}

    for adj in adjusted_txns:
        sym = sanitize_symbol(adj.symbol).upper()
        if not sym:
            continue
        qty = Decimal(adj.quantity)
        if adj.type == TransactionType.BUY:
            ledger_qty[sym] = ledger_qty.get(sym, _ZERO) + qty
        elif adj.type == TransactionType.SELL:
            ledger_qty[sym] = ledger_qty.get(sym, _ZERO) - qty
        ledger_rows_count[sym] = ledger_rows_count.get(sym, 0) + 1

        base = getattr(adj, "_base", adj)
        factor = getattr(adj, "_factor", Decimal(1))
        if base.id not in posted_tx_ids and not getattr(base, "adjustment_kind", None):
            ledger_bound[sym] = ledger_bound.get(sym, _ZERO) + FOUR_DECIMAL_HALF_STEP * factor

    # A symbol held under an unknown type has no source quantity to compare with; "the source holds none" would
    # be a guess, so it gets no line at all.
    all_symbols = sorted((set(source_qty.keys()) | set(ledger_qty.keys())) - symbols_of_unknown_type)
    lines: list[PositionLine] = []
    for sym in all_symbols:
        l_qty = ledger_qty.get(sym, _ZERO)
        s_qty = source_qty.get(sym, _ZERO)
        if _nothing_held(l_qty, s_qty):
            continue
        b_val = ledger_bound.get(sym, _ZERO)
        rows_n = ledger_rows_count.get(sym, 0)
        kind = _classify(l_qty, s_qty, b_val, rows_n)
        lines.append(
            PositionLine(
                symbol=sym,
                ledger_quantity=l_qty,
                source_quantity=s_qty,
                difference=l_qty - s_qty,
                bound=b_val,
                kind=kind,
                source_cost_basis=source_cost_basis.get(sym),
                ledger_rows=rows_n,
            )
        )

    return PositionReport(
        holdings_run_id=holdings_run.id,
        problem=None,
        lines=tuple(lines),
        uncomparable=uncomparable,
        cash=tuple(sorted(cash, key=lambda held: (held.symbol, held.quantity))),
        type_unknown=type_unknown,
    )
