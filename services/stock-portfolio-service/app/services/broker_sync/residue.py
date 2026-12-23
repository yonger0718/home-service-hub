"""Plan the one ledger row that closes a rounding residue. Pure: nothing here reads or writes the database.

Where the row goes matters because the ledger's readers differ: the holdings let a running position go
below zero, while the realized-P&L pool sells only what it has. A buy read after an oversold sell would
repair the first and leave the residue in the second.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from hashlib import sha256
from typing import Sequence

from app.models.corporate_action import CorporateAction
from app.models.portfolio import PositionSide, Transaction, TransactionType
from app.services.portfolio_service import (
    _factor_for_trade,
    _resolve_sort_trade_date,
    _symbol_market_key,
)

ROUNDING_RESIDUE = "rounding_residue"

_ZERO = Decimal("0")
_QUANTITY_STEP = Decimal("0.00000001")  # transactions.quantity is Numeric(24, 8)


class ResidueNotPlannable(ValueError):
    """No single adjustment row can bring both ledger readers to zero."""


@dataclass(frozen=True)
class ResiduePlan:
    anchor: Transaction      # the sell the row is placed against
    type: TransactionType    # SELL read right after the anchor, BUY read before it
    quantity: Decimal        # in the share units of the anchor's own day
    trade_date: datetime     # the anchor's timestamp
    fingerprint: str
    position_change: Decimal  # what the row adds to the position, in today's share units


def _is_buy(row: Transaction) -> bool:
    return row.type == TransactionType.BUY


def _ledger_order(row: Transaction) -> tuple:
    """The order ``_load_adjusted_transactions`` and ``get_portfolio_summary`` read: time, buys first, id."""
    return (_resolve_sort_trade_date(row.trade_date), 0 if _is_buy(row) else 1, row.id)


def _check_one_long_position(rows: Sequence[Transaction]) -> None:
    if any(row.id is None for row in rows):
        raise ValueError("residue planning needs stored rows")
    if any((row.position_side or PositionSide.LONG) != PositionSide.LONG for row in rows):
        raise ValueError("residue planning covers long rows only")
    if len({(row.broker, _symbol_market_key(row)) for row in rows}) > 1:
        raise ValueError("residue planning needs the rows of one broker, market and symbol")
    if not rows[0].broker:
        raise ValueError("residue planning needs a broker")


def adjustment_fingerprint(anchor: Transaction) -> str:
    symbol, market = _symbol_market_key(anchor)
    canonical = "|".join((ROUNDING_RESIDUE, anchor.broker, market, symbol, str(anchor.id)))
    return sha256(canonical.encode("utf-8")).hexdigest()


def number_text(value: Decimal) -> str:
    """One text per value, whatever number of decimals the database returned."""
    return format(Decimal(value).normalize(), "f")


def ledger_digest(rows: Sequence[Transaction], actions: Sequence[CorporateAction]) -> str:
    """What the planner reads, as one value: it changes when a row or a corporate action of the symbol does.

    ``rows`` and ``actions`` are the ones ``plan_residue_adjustment`` takes, in any order. Each carries the
    (symbol, market) key by which the readers pair trades with corporate actions: a split moved to another market
    applies to other rows although its date, type and ratio stay.
    """
    parts = [
        "|".join((
            "row", *_symbol_market_key(row), str(row.id), row.type.value, number_text(row.quantity),
            _resolve_sort_trade_date(row.trade_date).isoformat(), row.adjustment_kind or "",
        ))
        for row in sorted(rows, key=lambda row: row.id)
    ]
    parts += sorted(
        "|".join((
            "action", *_symbol_market_key(action), action.effective_date.isoformat(), action.action_type,
            number_text(action.ratio),
        ))
        for action in actions
    )
    return sha256("\n".join(parts).encode("utf-8")).hexdigest()


def plan_residue_adjustment(
    rows: Sequence[Transaction], actions: Sequence[CorporateAction]
) -> ResiduePlan | None:
    """The adjustment that brings these rows' split-adjusted position to zero; None when it is there already.

    ``rows`` are all stored LONG rows of one broker, market and symbol, in any order; ``actions`` are that
    symbol's corporate actions. Whether the residue is small enough to be rounding is not judged here
    (``positions.compare_positions`` does that).

    A residue finer than the quantity column (possible after an odd split ratio) is rounded so that what
    is left is negative and under one storage step: neither reader reports such a position as held. When the
    anchor lies before a split, that step is multiplied by the split; the caller compares ``position_change``
    with the position and rejects a plan that leaves too much.
    """
    if not rows:
        return None
    _check_one_long_position(rows)

    ordered = sorted(rows, key=_ledger_order)
    changes = [
        (1 if _is_buy(row) else -1)
        * Decimal(row.quantity)
        * _factor_for_trade(list(actions), row.trade_date)
        for row in ordered
    ]
    position = sum(changes, _ZERO)
    if position == 0:
        return None

    if position > 0:
        # Adjustments never anchor another one: a second attempt then meets the first one's fingerprint.
        index = next(
            (i for i in reversed(range(len(ordered))) if not _is_buy(ordered[i]) and not ordered[i].adjustment_kind),
            None,
        )
        if index is None:
            raise ResidueNotPlannable("the position was never sold")
        type_, insert_at, sign, rounding = TransactionType.SELL, index + 1, -1, ROUND_UP
    else:
        running = _ZERO
        index = 0
        for index, change in enumerate(changes):
            running += change
            if running < 0:
                break
        type_, insert_at, sign, rounding = TransactionType.BUY, index, 1, ROUND_DOWN

    anchor = ordered[index]
    factor = _factor_for_trade(list(actions), anchor.trade_date)
    quantity = (abs(position) / factor).quantize(_QUANTITY_STEP, rounding=rounding)
    if quantity == 0:
        return None  # less than one storage step: nothing that could be written
    if anchor.adjustment_kind:
        raise ResidueNotPlannable("only an adjustment row takes the position below zero")

    # The readers place a buy before every sell of the anchor's timestamp, so at the latest here; a sell
    # follows all of them, and the anchor is the last one that is a trade.
    position_change = sign * quantity * factor
    changes.insert(insert_at, position_change)
    pool = _ZERO
    for change in changes:
        pool = max(pool + change, _ZERO)
    if pool != 0:
        # The realized-P&L pool stops at zero at every dip, however small, and would keep that shortfall for ever.
        raise ResidueNotPlannable("the running position still goes below zero after one adjustment")

    return ResiduePlan(
        anchor=anchor,
        type=type_,
        quantity=quantity,
        trade_date=anchor.trade_date,
        fingerprint=adjustment_fingerprint(anchor),
        position_change=position_change,
    )


def adjustment_values(plan: ResiduePlan) -> dict[str, object]:
    """Every column of the ledger row for ``plan``; the owner's confirmation value covers exactly these."""
    anchor = plan.anchor
    return dict(
        symbol=anchor.symbol,
        market=anchor.market,
        name=anchor.name,
        type=plan.type,
        position_side=anchor.position_side,
        quantity=plan.quantity,
        price=_ZERO,
        currency=anchor.currency,
        fx_rate_to_twd=anchor.fx_rate_to_twd,
        trade_date=plan.trade_date,
        fee=_ZERO,
        tax=_ZERO,
        broker=anchor.broker,
        import_fingerprint=plan.fingerprint,
        adjustment_kind=ROUNDING_RESIDUE,
    )


def build_adjustment_row(plan: ResiduePlan) -> Transaction:
    """The unsaved ledger row for ``plan``. The caller decides whether it may be written."""
    return Transaction(**adjustment_values(plan))
