"""Write a connection's staged buys, sells and cash deposits to the ledger as one confirmed batch, or undo it.

Nothing is written without a report first. The report names every ledger row the batch would write and every
staged row it would send to review, and prints a confirmation value that covers all of it and the ledger it was
planned on. Writing takes that value; with any other ledger, fetch or row the value no longer fits.

The report and the write run the same code: the batch is written inside the session's transaction, the ledger is
measured, and then the transaction is rolled back (report) or checked and committed (write). So the "after"
figures of a report are what the write produces, and a write that fails any check leaves nothing behind.

Only buys, sells and cash deposits are posted. Every other kind, and every row that raises a doubt, goes to
review. The accounting service is never written to.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from hashlib import sha256

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    BrokerPostingBatch,
    BrokerSourceTransaction,
    BrokerSyncRun,
)
from app.models.corporate_action import CorporateAction
from app.models.portfolio import (
    BrokerCashFlow,
    BrokerCashFlowType,
    PositionSide,
    Transaction,
    TransactionType,
)
from app.services import cash_flow_service
from app.services.import_service import _fx_rate_on_or_before
from app.services.portfolio_service import (
    _load_adjusted_transactions,
    _normalize_symbol_for_market,
    _recompute_day_trade_flags,
    _resolve_sort_trade_date,
    _symbol_market_key,
    _trade_calendar_date,
    _validate_symbol_ledger,
    sanitize_symbol,
)
from app.services.realized_pnl_service import iter_realized_events

from .accounting_check import AccountingLine, Deposit, check_deposits
from .connections import BrokerSyncError, ConnectionBusy
from .locks import LedgerBusy, connection_sync_lock, lock_ledger_for_write
from .positions import PositionReport, compare_positions
from .sync import runs_proving_absence
from .tolerances import AMOUNT_HALF_CENT, QUANTITY_EQUAL
from .trade_dates import trade_day

logger = logging.getLogger(__name__)

POSTABLE_KINDS = ("buy", "sell", "deposit")
POSTABLE_SECURITY_TYPES = frozenset({"equity", "etf"})
# Ledger market and currency of the rows a broker's connection posts. A broker without an entry posts nothing.
BROKER_LEDGER: dict[str, tuple[str, str]] = {"SCHWAB": ("US", "USD")}
# A ledger row of any broker with the same symbol, side and quantity this close to a staged trade may be the
# same trade entered another way; the same holds for a cash flow of the same type and amount.
LOOKALIKE_DAYS = 3
OWNER_CONFIRMED = "owner_confirmed"

_TRADE_TYPES = {"buy": TransactionType.BUY, "sell": TransactionType.SELL}
_CANDIDATE_STATES = ("staged", "review")
_CONFIRMATION_LENGTH = 12
_ALL_TIME = date.max
_ZERO = Decimal("0")
_QUANTITY_STEP = Decimal("0.00000001")   # transactions.quantity is Numeric(24, 8)
_PRICE_STEP = Decimal("0.0001")          # transactions.price and broker_cash_flows.amount are Numeric(18, 4)
_FEE_STEP = Decimal("0.01")              # transactions.fee is Numeric(12, 2)
_DEPOSIT_NOTE = "broker sync"
# Set by an undo on a row the source changed while it was posted: staging still holds the values that were
# posted, not the source's. The next sync that sees the difference takes the new values and lets the row wait.
STALE_AFTER_UNDO = "the source changed this row while it was posted; sync before it is posted again"


class NotPostable(BrokerSyncError):
    """Raised when a batch cannot be written; nothing was written."""


class NotUndoable(BrokerSyncError):
    """Raised when a batch cannot be undone; nothing was changed."""


@dataclass(frozen=True)
class PlannedRow:
    staged_id: int
    kind: str                       # buy | sell | deposit
    target: str                     # transactions | broker_cash_flows
    values: Mapping[str, object]    # every column the ledger row gets
    posting_date: date
    trade_day_basis: str | None     # how a trade's day was read; None for a cash flow
    source_amount: Decimal          # the source's amount, as it signs it


@dataclass(frozen=True)
class ReviewRow:
    staged_id: int
    kind: str
    reason: str
    lookalike_only: bool            # the one doubt is a look-alike in the ledger: the owner may accept the row
    in_ledger: bool = False         # taken to be in this broker's ledger already, as the row it looks like


@dataclass(frozen=True)
class CashFigures:
    currency: str
    ledger: Decimal         # the broker's cash as the ledger computes it
    source: Decimal         # plain cash the source lists among the holdings; 0 when it lists none
    unposted: Decimal       # what source rows that are not in the ledger changed the source's cash by
    bound: Decimal          # half a cent per trade of the broker in the ledger

    @property
    def difference(self) -> Decimal:
        return self.source - (self.ledger + self.unposted)

    @property
    def agrees(self) -> bool:
        return abs(self.difference) <= self.bound


@dataclass(frozen=True)
class RealizedFigures:
    total: Decimal          # every broker; realized P&L pools a symbol's cost across brokers
    events: int
    broker_total: Decimal
    broker_events: int


@dataclass(frozen=True)
class RealizedChange:
    """One realized-P&L event that the batch adds, removes or gives another figure."""

    trade_date: date
    symbol: str
    broker: str | None
    quantity: Decimal
    before: Decimal | None
    after: Decimal | None


@dataclass(frozen=True)
class Snapshot:
    positions: PositionReport
    cash: CashFigures
    realized: RealizedFigures


@dataclass(frozen=True)
class PostingReport:
    connection_id: int
    broker: str
    transactions_run_id: int | None
    holdings_run_id: int | None
    rows: tuple[PlannedRow, ...]
    review: tuple[ReviewRow, ...]
    left_alone: int                 # waiting rows of accounts that are not enabled; nothing is done with them
    posted_source_changed: int      # posted rows the source has changed since
    posted_gone: int                # posted rows a later complete fetch no longer returned
    blockers: tuple[str, ...]
    before: Snapshot | None
    after: Snapshot | None
    realized_changes: tuple[RealizedChange, ...]
    accounting: tuple[AccountingLine, ...]
    confirmation: str | None        # None while there is nothing to confirm
    batch_id: int | None = None     # the batch a write stored


@dataclass(frozen=True)
class UndoReport:
    connection_id: int
    batch_id: int
    created_at: datetime | None
    rows: int
    transactions: int
    cash_flows: int
    before: Snapshot
    after: Snapshot
    realized_changes: tuple[RealizedChange, ...]
    confirmation: str
    undone: bool = False


@dataclass(frozen=True)
class _Fetches:
    transactions: BrokerSyncRun
    holdings_run_id: int
    enabled_accounts: frozenset[str]


# ---------------------------------------------------------------------------------------------- small helpers


def _text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, datetime):
        return _resolve_sort_trade_date(value).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _fits(value: Decimal, step: Decimal) -> bool:
    return value == value.quantize(step)


def _four_decimals(value: object) -> Decimal:
    return Decimal(value).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)


def _symbol(value: str | None) -> str:
    return sanitize_symbol(value or "").upper()


def _requested(run: BrokerSyncRun) -> frozenset[str] | None:
    try:
        parsed = json.loads(run.requested_accounts or "null")
    except ValueError:
        return None
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        return None
    return frozenset(parsed)


def transaction_fingerprint(broker: str, source_transaction_id: str) -> str:
    return sha256(f"plaid|{broker}|{source_transaction_id}".encode("utf-8")).hexdigest()


def cash_flow_fingerprint(broker: str, source_transaction_id: str) -> str:
    return sha256(f"plaid|cash|{broker}|{source_transaction_id}".encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------------------------- the gate


def _ledger_write_problems(connection: BrokerConnection) -> list[str]:
    """Why this connection may not change the ledger at all."""
    problems = []
    if connection.environment != "production":
        problems.append(
            f"only a production connection may write to the ledger (environment={connection.environment})"
        )
    if connection.status != "active":
        problems.append(f"connection is not active (status={connection.status})")
    return problems


def _write_problems(connection: BrokerConnection) -> list[str]:
    """Why this connection may not post."""
    problems = _ledger_write_problems(connection)
    if not connection.automatic:
        problems.append("connection is not the broker's automatic source")
    if connection.history_status != "complete":
        problems.append(f"history is not confirmed complete (history_status={connection.history_status})")
    if connection.broker not in BROKER_LEDGER:
        problems.append(f"posting is not set up for {connection.broker}")
    return problems


def _fetches(db: Session, connection: BrokerConnection) -> tuple[_Fetches | None, list[str]]:
    enabled = frozenset(
        account.source_account_id
        for account in db.query(BrokerConnectionAccount).filter(
            BrokerConnectionAccount.connection_id == connection.id,
            BrokerConnectionAccount.enabled.is_(True),
        )
    )
    if not enabled:
        return None, ["no account is enabled"]

    def latest(kind: str) -> BrokerSyncRun | None:
        return (
            db.query(BrokerSyncRun)
            .filter(BrokerSyncRun.connection_id == connection.id, BrokerSyncRun.kind == kind)
            .order_by(BrokerSyncRun.id.desc())
            .first()
        )

    problems = []
    runs = {}
    for kind in ("transactions", "holdings"):
        run = latest(kind)
        if run is None or run.result != "ok" or not run.complete_fetch:
            problems.append(f"the latest {kind} fetch is not a complete one; run sync first")
        elif _requested(run) != enabled:
            problems.append(f"the latest {kind} fetch does not cover the enabled accounts; run sync first")
        else:
            runs[kind] = run
    if problems:
        return None, problems
    return _Fetches(runs["transactions"], runs["holdings"].id, enabled), []


# ---------------------------------------------------------------------------------------------- one staged row


@dataclass(frozen=True)
class _Ledger:
    """What the staged rows are compared with: ledger rows of every broker.

    A ledger row that broker sync wrote is one of two things to a waiting row of this connection:

    - *accounted*: written for another source row of this connection that the source still returns as far as the
      fetches can tell. Two source ids are two trades, so it is not a look-alike at all;
    - *synced*: written for a source row that a later complete fetch no longer returned, or for a row of another
      connection. A waiting row that looks like it may be the same trade under a new id; the owner cannot accept
      that away.
    """

    trades: tuple[Transaction, ...]
    flows: tuple[BrokerCashFlow, ...]
    accounted_trades: frozenset[int]
    accounted_flows: frozenset[int]
    synced_trades: frozenset[int]
    synced_flows: frozenset[int]
    trade_fingerprints: frozenset[str]
    flow_fingerprints: frozenset[str]
    posted_gone: int


@dataclass(frozen=True)
class _RowPlan:
    planned: PlannedRow | None = None
    doubts: tuple[str, ...] = ()
    acceptable: bool = False        # a look-alike was found that the owner may accept
    in_ledger: bool = False
    missing_rate: date | None = None


def _trade_lookalikes(
    ledger: _Ledger, symbol: str, type_: TransactionType, quantity: Decimal, day: date
) -> list[Transaction]:
    wanted = _four_decimals(quantity)
    return [
        row
        for row in ledger.trades
        if row.id not in ledger.accounted_trades
        and not row.adjustment_kind
        and row.type == type_
        and _symbol(row.symbol) == symbol
        and abs((_trade_calendar_date(row.trade_date) - day).days) <= LOOKALIKE_DAYS
        and _four_decimals(row.quantity) == wanted
    ]


def _flow_lookalikes(
    ledger: _Ledger, type_: str, currency: str, amount: Decimal, day: date
) -> list[BrokerCashFlow]:
    return [
        row
        for row in ledger.flows
        if row.id not in ledger.accounted_flows
        and row.type == type_
        and (row.currency or "").upper() == currency
        and abs((row.date - day).days) <= LOOKALIKE_DAYS
        and _four_decimals(row.amount) == _four_decimals(amount)
    ]


def _lookalike_doubt(
    found: list, synced: frozenset[int], broker: str, accepted: bool, what: str
) -> tuple[str | None, bool, bool]:
    """The doubt look-alikes raise (None: none), whether the owner may accept it, whether the row counts as in
    this broker's ledger already."""
    if not found:
        return None, False, False
    in_ledger = any(row.broker == broker for row in found)
    from_sync = sum(1 for row in found if row.id in synced)
    if from_sync:
        return (
            f"{from_sync} ledger row(s) that broker sync wrote look like this {what}; "
            "it may be the same one under a new id",
            False,
            in_ledger,
        )
    if accepted:
        return None, True, False
    return f"{len(found)} ledger row(s) look like this {what}", True, in_ledger


def _plan_trade(
    db: Session, connection: BrokerConnection, row: BrokerSourceTransaction, ledger: _Ledger, accepted: bool
) -> _RowPlan:
    """The ledger row for a staged buy or sell, or what is in doubt."""
    market, currency = BROKER_LEDGER[connection.broker]
    type_ = _TRADE_TYPES[row.kind]
    doubts: list[str] = []

    symbol = _symbol(row.symbol)
    ticker = (row.symbol or "").strip().upper()
    if not symbol:
        doubts.append("the row names no symbol")
    elif symbol != ticker:
        # The ledger's readers group rows by the ticker up to its first dot. A ticker they would not read back
        # as written is not posted, and is never written cut short.
        doubts.append("a ticker with a dot is not posted in this version")
    if row.security_type is None:
        doubts.append("the security's type is not known")
    elif row.security_type not in POSTABLE_SECURITY_TYPES:
        doubts.append(f"security type {row.security_type} is not posted in this version")
    if (row.currency or "").upper() != currency:
        doubts.append(f"currency {row.currency} is not the {currency} this broker's rows are kept in")

    quantity, price, amount = row.quantity, row.price, row.amount
    fees = row.fees if row.fees is not None else _ZERO
    numbers_ok = True
    if quantity is None or price is None or amount is None:
        doubts.append("quantity, price or amount is missing")
        numbers_ok = False
    else:
        quantity, price, amount, fees = Decimal(quantity), Decimal(price), Decimal(amount), Decimal(fees)
        sign = 1 if type_ is TransactionType.BUY else -1
        if quantity * sign <= 0 or amount * sign <= 0:
            doubts.append(f"quantity or amount does not have the sign of a {row.kind}")
            numbers_ok = False
        if price < 0 or fees < 0:
            doubts.append("price or fees is negative")
            numbers_ok = False
        if not (_fits(quantity, _QUANTITY_STEP) and _fits(price, _PRICE_STEP) and _fits(fees, _FEE_STEP)):
            doubts.append("quantity, price or fees has more decimals than the ledger keeps")
            numbers_ok = False
        if numbers_ok:
            # What the ledger takes the trade's cash to be, against what the source says it was.
            cash = abs(quantity) * price + sign * fees
            if abs(abs(amount) - cash) > AMOUNT_HALF_CENT:
                doubts.append("price x quantity and fees do not give the amount")

    day = trade_day(connection.broker, row.posting_date, row.transaction_datetime)
    if day.problem:
        doubts.append(day.problem)

    fingerprint = transaction_fingerprint(connection.broker, row.source_transaction_id)
    acceptable = in_ledger = False
    if fingerprint in ledger.trade_fingerprints:
        doubts.append("the ledger already holds a row written for this source id")
        in_ledger = True
    elif symbol and numbers_ok and day.day is not None:
        found = _trade_lookalikes(ledger, symbol, type_, abs(quantity), day.day)
        doubt, acceptable, in_ledger = _lookalike_doubt(
            found, ledger.synced_trades, connection.broker, accepted, "trade (same symbol, side and quantity nearby)"
        )
        if doubt:
            doubts.append(doubt)
    if doubts:
        return _RowPlan(doubts=tuple(doubts), acceptable=acceptable, in_ledger=in_ledger)

    rate = _fx_rate_on_or_before(db, currency, day.day)
    if rate is None:
        return _RowPlan(acceptable=acceptable, missing_rate=day.day)
    values = dict(
        symbol=_normalize_symbol_for_market(ticker, market),
        market=market,
        name=row.security_name,
        type=type_,
        position_side=PositionSide.LONG,
        quantity=abs(quantity).quantize(_QUANTITY_STEP),
        price=price.quantize(_PRICE_STEP),
        currency=currency,
        fx_rate_to_twd=rate,
        trade_date=datetime(day.day.year, day.day.month, day.day.day, tzinfo=timezone.utc),
        fee=fees.quantize(_FEE_STEP),
        tax=_ZERO.quantize(_FEE_STEP),
        broker=connection.broker,
        import_fingerprint=fingerprint,
    )
    planned = PlannedRow(
        staged_id=row.id, kind=row.kind, target="transactions", values=values,
        posting_date=row.posting_date, trade_day_basis=day.basis, source_amount=amount,
    )
    return _RowPlan(planned=planned, acceptable=acceptable)


def _plan_deposit(
    db: Session, connection: BrokerConnection, row: BrokerSourceTransaction, ledger: _Ledger, accepted: bool
) -> _RowPlan:
    """The ledger cash flow for a staged deposit, or what is in doubt."""
    _market, currency = BROKER_LEDGER[connection.broker]
    type_ = BrokerCashFlowType.DEPOSIT.value
    doubts: list[str] = []
    if (row.currency or "").upper() != currency:
        doubts.append(f"currency {row.currency} is not the {currency} this broker's rows are kept in")
    amount = None if row.amount is None else Decimal(row.amount)
    numbers_ok = True
    if amount is None or amount >= 0:
        doubts.append("the amount does not have the sign of money received")
        numbers_ok = False
    elif not _fits(amount, _PRICE_STEP):
        doubts.append("the amount has more decimals than the ledger keeps")
        numbers_ok = False
    if row.quantity is not None and Decimal(row.quantity) != 0:
        doubts.append("a deposit carries no quantity")
    if row.posting_date is None:
        doubts.append("the row has no posting date")
        numbers_ok = False

    fingerprint = cash_flow_fingerprint(connection.broker, row.source_transaction_id)
    acceptable = in_ledger = False
    if fingerprint in ledger.flow_fingerprints:
        doubts.append("the ledger already holds a row written for this source id")
        in_ledger = True
    elif numbers_ok:
        found = _flow_lookalikes(ledger, type_, currency, -amount, row.posting_date)
        doubt, acceptable, in_ledger = _lookalike_doubt(
            found, ledger.synced_flows, connection.broker, accepted, "deposit (same amount nearby)"
        )
        if doubt:
            doubts.append(doubt)
    if doubts:
        return _RowPlan(doubts=tuple(doubts), acceptable=acceptable, in_ledger=in_ledger)

    rate = _fx_rate_on_or_before(db, currency, row.posting_date)
    if rate is None:
        return _RowPlan(acceptable=acceptable, missing_rate=row.posting_date)
    values = dict(
        broker=connection.broker,
        date=row.posting_date,
        type=type_,
        amount=(-amount).quantize(_PRICE_STEP),
        currency=currency,
        fx_rate_to_twd=rate,
        note=_DEPOSIT_NOTE,
        import_fingerprint=fingerprint,
    )
    planned = PlannedRow(
        staged_id=row.id, kind=row.kind, target="broker_cash_flows", values=values,
        posting_date=row.posting_date, trade_day_basis=None, source_amount=amount,
    )
    return _RowPlan(planned=planned, acceptable=acceptable)


# ---------------------------------------------------------------------------------------------- measuring


def _realized_events(db: Session) -> list:
    return list(iter_realized_events(_load_adjusted_transactions(db)))


def _realized_figures(events: Iterable, broker: str) -> RealizedFigures:
    events = list(events)
    own = [event for event in events if event.broker == broker]
    return RealizedFigures(
        total=sum((event.realized_pnl for event in events), _ZERO),
        events=len(events),
        broker_total=sum((event.realized_pnl for event in own), _ZERO),
        broker_events=len(own),
    )


def _realized_changes(before: Iterable, after: Iterable) -> tuple[RealizedChange, ...]:
    def keyed(events: Iterable) -> Counter:
        return Counter(
            (event.trade_date, event.symbol, event.broker, Decimal(event.quantity), Decimal(event.realized_pnl))
            for event in events
        )

    gone, new = keyed(before) - keyed(after), keyed(after) - keyed(before)
    changes: list[RealizedChange] = []
    # An event of the same day, symbol, broker and quantity on both sides is one event with another figure.
    for key in sorted(gone.elements(), key=lambda item: (item[0], item[1], str(item[2]), item[3], item[4])):
        day, symbol, broker, quantity, figure = key
        match = next((other for other in new if new[other] and other[:4] == key[:4]), None)
        if match is not None:
            new[match] -= 1
        changes.append(RealizedChange(day, symbol, broker, quantity, figure, match[4] if match else None))
    for key in sorted(new.elements(), key=lambda item: (item[0], item[1], str(item[2]), item[3], item[4])):
        day, symbol, broker, quantity, figure = key
        changes.append(RealizedChange(day, symbol, broker, quantity, None, figure))
    return tuple(sorted(changes, key=lambda change: (change.trade_date, change.symbol, str(change.broker))))


def _ledger_cash(db: Session, broker: str, currency: str) -> Decimal:
    for balance in cash_flow_service.list_balances(db, as_of_date=_ALL_TIME):
        if balance["broker"] == broker and str(balance["currency"]).upper() == currency:
            return Decimal(balance["balance"])
    return _ZERO


def _snapshot(db: Session, connection: BrokerConnection, events: list, unposted: Decimal) -> Snapshot:
    _market, currency = BROKER_LEDGER[connection.broker]
    positions = compare_positions(db, connection)
    trades = (
        db.query(Transaction)
        .filter(Transaction.broker == connection.broker, Transaction.adjustment_kind.is_(None))
        .count()
    )
    cash = CashFigures(
        currency=currency,
        ledger=_ledger_cash(db, connection.broker, currency),
        source=sum((held.quantity for held in positions.cash if held.currency == currency), _ZERO),
        unposted=unposted,
        bound=AMOUNT_HALF_CENT * trades,
    )
    return Snapshot(positions=positions, cash=cash, realized=_realized_figures(events, connection.broker))


def _broker_ledger_problem(db: Session, broker: str, key: tuple[str, str]) -> bool:
    """Whether this broker's own rows of one (symbol, market) sell more than they hold, split-adjusted."""
    entries = [
        {
            "sort_trade_date": _resolve_sort_trade_date(row.trade_date),
            "sort_id": row.id,
            "type": row.type,
            "position_side": row.position_side or PositionSide.LONG,
            "quantity": row.quantity,
        }
        for row in _load_adjusted_transactions(db)
        if row.broker == broker and _symbol_market_key(row) == key
    ]
    try:
        _validate_symbol_ledger(key[0], entries, long_tolerance=QUANTITY_EQUAL)
    except ValueError:
        return True  # the guard's message carries the symbol and quantities
    return False


# ---------------------------------------------------------------------------------------------- the plan


@dataclass(frozen=True)
class _Plan:
    fetches: _Fetches | None
    rows: tuple[PlannedRow, ...]
    review: tuple[ReviewRow, ...]
    staged: Mapping[int, BrokerSourceTransaction]
    left_alone: int
    posted_source_changed: int
    posted_gone: int
    blockers: tuple[str, ...]
    unposted_cash: Decimal                  # of rows in review after this plan that are not in the ledger
    open_symbols: frozenset[str]            # symbols such a row moves shares of
    ledger_digest: str


def _ledger_for(db: Session, connection: BrokerConnection) -> _Ledger:
    posted = db.query(BrokerSourceTransaction).filter(BrokerSourceTransaction.state == "posted").all()
    accounted_trades, accounted_flows, synced_trades, synced_flows = set(), set(), set(), set()
    gone = 0
    for row in posted:
        still_there = row.connection_id == connection.id and not runs_proving_absence(db, row)
        if row.connection_id == connection.id and not still_there:
            gone += 1
        if row.ledger_transaction_id:
            (accounted_trades if still_there else synced_trades).add(row.ledger_transaction_id)
        if row.ledger_cash_flow_id:
            (accounted_flows if still_there else synced_flows).add(row.ledger_cash_flow_id)
    trades = tuple(db.query(Transaction).order_by(Transaction.id).all())
    flows = tuple(db.query(BrokerCashFlow).order_by(BrokerCashFlow.id).all())
    return _Ledger(
        trades=trades,
        flows=flows,
        accounted_trades=frozenset(accounted_trades),
        accounted_flows=frozenset(accounted_flows),
        synced_trades=frozenset(synced_trades),
        synced_flows=frozenset(synced_flows),
        trade_fingerprints=frozenset(row.import_fingerprint for row in trades if row.import_fingerprint),
        flow_fingerprints=frozenset(row.import_fingerprint for row in flows if row.import_fingerprint),
        posted_gone=gone,
    )


def _digest(db: Session, ledger: _Ledger, broker: str, symbols: frozenset[str], currency: str) -> str:
    """One value for everything in the ledger a plan was made from: it changes when any of it does.

    Every trade of the broker; trades and corporate actions of the plan's symbols, of every broker (look-alikes
    are looked for among all of them, and realized P&L pools them); every cash flow in the broker's currency.
    """
    parts = [
        "|".join((
            "trade", str(row.id), str(row.broker), _symbol(row.symbol), str(row.market), row.type.value,
            _text(Decimal(row.quantity)), _text(Decimal(row.price)), _text(row.trade_date),
            _text(Decimal(row.fee or 0)), _text(Decimal(row.tax or 0)), row.adjustment_kind or "",
        ))
        for row in ledger.trades
        if row.broker == broker or _symbol(row.symbol) in symbols
    ]
    parts += [
        "|".join((
            "action", str(action.id), _symbol(action.symbol), str(action.market),
            action.effective_date.isoformat(), action.action_type, _text(Decimal(action.ratio)),
        ))
        for action in db.query(CorporateAction).order_by(CorporateAction.id)
        if _symbol(action.symbol) in symbols
    ]
    parts += [
        "|".join((
            "flow", str(row.id), str(row.broker), row.date.isoformat(), str(row.type), _text(Decimal(row.amount)),
        ))
        for row in ledger.flows
        if (row.currency or "").upper() == currency
    ]
    return sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _build_plan(db: Session, connection: BrokerConnection, accepted: frozenset[int]) -> _Plan:
    blockers = _write_problems(connection)
    fetches, fetch_problems = _fetches(db, connection)
    blockers += fetch_problems

    staged_rows = (
        db.query(BrokerSourceTransaction)
        .filter(BrokerSourceTransaction.connection_id == connection.id)
        .order_by(BrokerSourceTransaction.id)
        .all()
    )
    unreadable = sum(1 for row in staged_rows if row.state == "error")
    if unreadable:
        blockers.append(f"{unreadable} source row(s) could not be read (state error); they may be trades")
    posted_rows = [row for row in staged_rows if row.state == "posted"]
    posted_source_changed = sum(1 for row in posted_rows if row.reason)

    if fetches is None or connection.broker not in BROKER_LEDGER:
        return _Plan(
            fetches=fetches, rows=(), review=(), staged={}, left_alone=0,
            posted_source_changed=posted_source_changed, posted_gone=0, blockers=tuple(blockers),
            unposted_cash=_ZERO, open_symbols=frozenset(), ledger_digest="",
        )

    _market, currency = BROKER_LEDGER[connection.broker]
    ledger = _ledger_for(db, connection)
    trade_ids = {row.id for row in ledger.trades}
    flow_ids = {row.id for row in ledger.flows}
    orphaned = sum(
        1
        for row in posted_rows
        if (row.ledger_transaction_id and row.ledger_transaction_id not in trade_ids)
        or (row.ledger_cash_flow_id and row.ledger_cash_flow_id not in flow_ids)
        or not (row.ledger_transaction_id or row.ledger_cash_flow_id)
    )
    if orphaned:
        blockers.append(f"{orphaned} posted row(s) point to a ledger row that no longer exists")

    candidates = [row for row in staged_rows if row.state in _CANDIDATE_STATES]
    waiting = [row for row in candidates if row.source_account_id in fetches.enabled_accounts]
    unknown = sorted(accepted - {row.id for row in waiting})
    if unknown:
        blockers.append(f"no waiting row has the id(s) {', '.join(map(str, unknown))}")

    planned: list[PlannedRow] = []
    review: list[ReviewRow] = []
    no_rate: set[date] = set()
    for row in waiting:
        if runs_proving_absence(db, row):
            result = _RowPlan(doubts=("a later complete fetch no longer returned the row",))
        elif row.state == "review" and row.reason == STALE_AFTER_UNDO:
            result = _RowPlan(doubts=(STALE_AFTER_UNDO,))
        elif row.kind not in POSTABLE_KINDS:
            result = _RowPlan(doubts=(f"kind {row.kind} is not posted in this version",))
        else:
            plan_one = _plan_deposit if row.kind == "deposit" else _plan_trade
            result = plan_one(db, connection, row, ledger, row.id in accepted)
        if row.id in accepted and not result.acceptable:
            blockers.append(f"row {row.id} has no look-alike in the ledger that can be accepted")
        if result.missing_rate is not None:
            no_rate.add(result.missing_rate)
        elif result.planned is not None:
            planned.append(result.planned)
        else:
            review.append(ReviewRow(
                staged_id=row.id,
                kind=row.kind,
                reason="; ".join(result.doubts),
                lookalike_only=result.acceptable and len(result.doubts) == 1,
                in_ledger=result.in_ledger,
            ))
    if no_rate:
        blockers.append(
            f"no {currency} exchange rate is stored for {len(no_rate)} day(s) "
            f"({', '.join(day.isoformat() for day in sorted(no_rate))}); refresh the rates first"
        )

    by_id = {row.id: row for row in waiting}
    open_rows = [by_id[item.staged_id] for item in review if not item.in_ledger]
    unposted_cash = sum((-Decimal(row.amount) for row in open_rows if row.amount is not None), _ZERO)
    open_symbols = frozenset(
        _symbol(row.symbol) for row in open_rows if row.quantity is not None and Decimal(row.quantity) != 0
    )
    symbols = frozenset(
        _symbol(str(item.values["symbol"])) for item in planned if item.target == "transactions"
    )
    return _Plan(
        fetches=fetches,
        rows=tuple(planned),
        review=tuple(review),
        staged=by_id,
        left_alone=len(candidates) - len(waiting),
        posted_source_changed=posted_source_changed,
        posted_gone=ledger.posted_gone,
        blockers=tuple(blockers),
        unposted_cash=unposted_cash,
        open_symbols=open_symbols,
        ledger_digest=_digest(db, ledger, connection.broker, symbols, currency),
    )


def confirmation_value(connection: BrokerConnection, plan: _Plan, accepted: frozenset[int]) -> str | None:
    """What the owner repeats to have exactly this batch written, on exactly the ledger it was planned on."""
    if plan.fetches is None or not (plan.rows or plan.review):
        return None
    text = json.dumps(
        [
            "post",
            connection.id,
            connection.broker,
            plan.fetches.transactions.id,
            plan.fetches.holdings_run_id,
            [
                [row.staged_id, row.target, {name: _text(value) for name, value in sorted(row.values.items())}]
                for row in plan.rows
            ],
            [[row.staged_id, row.reason, row.in_ledger] for row in plan.review],
            sorted(accepted),
            plan.ledger_digest,
        ],
        sort_keys=True,
    )
    return sha256(text.encode("utf-8")).hexdigest()[:_CONFIRMATION_LENGTH]


# ---------------------------------------------------------------------------------------------- writing


def _apply(db: Session, connection: BrokerConnection, plan: _Plan, confirmation: str) -> BrokerPostingBatch | None:
    """Flush the plan: ledger rows, the batch, and the staged rows' new states. The caller commits or rolls back."""
    batch = None
    if plan.rows:
        batch = BrokerPostingBatch(
            connection_id=connection.id,
            transactions_run_id=plan.fetches.transactions.id,
            holdings_run_id=plan.fetches.holdings_run_id,
            confirmation=confirmation,
            rows_posted=len(plan.rows),
        )
        db.add(batch)
        db.flush()
    days: set[tuple[str, date]] = set()
    for item in plan.rows:
        staged = plan.staged[item.staged_id]
        if item.target == "transactions":
            ledger_row = Transaction(**item.values)
            db.add(ledger_row)
            db.flush()
            staged.ledger_transaction_id = ledger_row.id
            staged.trade_date = _trade_calendar_date(ledger_row.trade_date)
            staged.trade_date_source = OWNER_CONFIRMED
            days.add((ledger_row.symbol, staged.trade_date))
        else:
            ledger_row = BrokerCashFlow(**item.values)
            db.add(ledger_row)
            db.flush()
            staged.ledger_cash_flow_id = ledger_row.id
        staged.state = "posted"
        staged.reason = None
        staged.posting_batch_id = batch.id
    for item in plan.review:
        staged = plan.staged[item.staged_id]
        staged.state = "review"
        staged.reason = item.reason
    db.flush()
    for symbol, day in sorted(days):
        _recompute_day_trade_flags(db, symbol, day)
    db.flush()
    return batch


def _after_problems(db: Session, connection: BrokerConnection, plan: _Plan, after: Snapshot) -> list[str]:
    """Why the ledger the batch leaves behind is not accepted."""
    problems = []
    if after.positions.problem:
        problems.append(after.positions.problem)
    elif after.positions.holdings_run_id != plan.fetches.holdings_run_id:
        problems.append("the positions were not compared with the holdings fetch the batch was planned from")
    if after.positions.type_unknown:
        problems.append(
            f"{after.positions.type_unknown} source holding(s) have no security type yet; run sync first"
        )
    if after.positions.uncomparable:
        problems.append(f"{after.positions.uncomparable} source holding(s) could not be read")
    unequal = sum(
        1 for line in after.positions.lines if line.kind != "equal" and line.symbol not in plan.open_symbols
    )
    if unequal:
        problems.append(f"{unequal} position(s) would not equal the source's after the batch")
    if not after.cash.agrees:
        problems.append(f"the broker's {after.cash.currency} cash would not equal the source's after the batch")
    market, _currency = BROKER_LEDGER[connection.broker]
    oversold = sum(
        1
        for symbol in sorted({str(item.values["symbol"]) for item in plan.rows if item.target == "transactions"})
        if _broker_ledger_problem(db, connection.broker, (symbol, market))
    )
    if oversold:
        problems.append(f"{oversold} symbol(s) would sell more than this broker's rows hold")
    return problems


def _deposits(plan: _Plan) -> list[Deposit]:
    return [
        Deposit(
            staged_id=item.staged_id,
            day=item.values["date"],
            amount=Decimal(item.values["amount"]),
            currency=str(item.values["currency"]),
        )
        for item in plan.rows
        if item.target == "broker_cash_flows"
    ]


def _run(
    db: Session,
    connection: BrokerConnection,
    accepted: frozenset[int],
    *,
    confirm: str | None,
    environ: Mapping[str, str] | None,
    accounting_fetch,
) -> PostingReport:
    """Plan, write and measure. ``confirm`` None: a report, rolled back by the caller. Otherwise the checked write,
    left for the caller to commit; every refusal is raised."""
    plan = _build_plan(db, connection, accepted)
    confirmation = confirmation_value(connection, plan, accepted)
    report = PostingReport(
        connection_id=connection.id,
        broker=connection.broker,
        transactions_run_id=plan.fetches.transactions.id if plan.fetches else None,
        holdings_run_id=plan.fetches.holdings_run_id if plan.fetches else None,
        rows=plan.rows,
        review=plan.review,
        left_alone=plan.left_alone,
        posted_source_changed=plan.posted_source_changed,
        posted_gone=plan.posted_gone,
        blockers=plan.blockers,
        before=None,
        after=None,
        realized_changes=(),
        accounting=(),
        confirmation=None,
    )
    if plan.blockers:
        if confirm is not None:
            raise NotPostable("; ".join(plan.blockers))
        return report
    if confirm is not None:
        if confirmation is None:
            raise NotPostable("there is nothing to post")
        if confirm.strip().lower() != confirmation:
            raise NotPostable("the confirmation value does not match the batch planned now; read the report again")

    events_before = _realized_events(db)
    # Rows that are in review already count as unposted on both sides of the comparison.
    before = _snapshot(db, connection, events_before, plan.unposted_cash)
    try:
        batch = _apply(db, connection, plan, confirmation or "") if confirmation is not None else None
    except IntegrityError:
        if confirm is not None:
            raise
        db.rollback()  # the database's message carries the row's values
        return replace(
            report,
            before=before,
            blockers=("the database refuses a row of the batch (it may be in the ledger already)",),
        )
    db.expire_all()
    events_after = _realized_events(db)
    after = _snapshot(db, connection, events_after, plan.unposted_cash)
    blockers = tuple(_after_problems(db, connection, plan, after))
    if blockers and confirm is not None:
        raise NotPostable("; ".join(blockers))

    return replace(
        report,
        blockers=blockers,
        before=before,
        after=after,
        realized_changes=_realized_changes(events_before, events_after),
        accounting=(
            check_deposits(connection.broker, _deposits(plan), environ=environ, fetch=accounting_fetch)
            if confirm is None
            else ()
        ),
        confirmation=None if blockers else confirmation,
        batch_id=batch.id if batch is not None and confirm is not None else None,
    )


def review_posting(
    db: Session,
    connection: BrokerConnection,
    *,
    accept: Iterable[int] = (),
    environ: Mapping[str, str] | None = None,
    accounting_fetch=None,
) -> PostingReport:
    """Read-only: what ``post`` would write and what the ledger would then hold. Nothing stays written.

    The call owns the session's transaction: whatever was pending in it is rolled back, before and after.
    """
    db.rollback()
    try:
        db.refresh(connection)
        return _run(
            db, connection, frozenset(accept), confirm=None, environ=environ, accounting_fetch=accounting_fetch
        )
    finally:
        db.rollback()


def post(
    db: Session,
    connection: BrokerConnection,
    *,
    confirm: str,
    accept: Iterable[int] = (),
) -> PostingReport:
    """Write the batch the report showed: every row of it, or nothing.

    The call owns the session's transaction: whatever was pending in it is rolled back first.
    """
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; post when it has finished"
            )
        db.rollback()  # also expires every row read before the lock was taken
        try:
            db.refresh(connection)
            lock_ledger_for_write(db, cash_flows=True)
            report = _run(
                db, connection, frozenset(accept), confirm=confirm or "", environ=None, accounting_fetch=None
            )
            db.commit()
        except LedgerBusy as exc:
            db.rollback()
            raise NotPostable(f"{exc}; nothing was written") from None
        except IntegrityError:
            db.rollback()
            # The database's message carries the row's values.
            raise NotPostable(
                "the database refused a row (it may be in the ledger already); nothing was written"
            ) from None
        except BaseException:
            db.rollback()
            raise
        logger.info(
            "connection %s: batch %s posted, %s ledger row(s), %s row(s) to review",
            connection.id, report.batch_id, len(report.rows), len(report.review),
        )
        return report


# ---------------------------------------------------------------------------------------------- undoing


def _newest_batch(db: Session, connection: BrokerConnection) -> BrokerPostingBatch:
    batch = (
        db.query(BrokerPostingBatch)
        .filter(BrokerPostingBatch.connection_id == connection.id, BrokerPostingBatch.undone_at.is_(None))
        .order_by(BrokerPostingBatch.id.desc())
        .first()
    )
    if batch is None:
        raise NotUndoable("this connection has no batch to undo")
    return batch


def _matches(ledger_row: object, staged: BrokerSourceTransaction, broker: str) -> bool:
    """Whether a ledger row still is what the batch wrote for ``staged``: nothing edited it since."""
    if isinstance(ledger_row, Transaction):
        fees = Decimal(staged.fees) if staged.fees is not None else _ZERO
        return (
            ledger_row.broker == broker
            and ledger_row.adjustment_kind is None
            and ledger_row.import_fingerprint == transaction_fingerprint(broker, staged.source_transaction_id)
            and ledger_row.type == _TRADE_TYPES.get(staged.kind)
            and _symbol(ledger_row.symbol) == _symbol(staged.symbol)
            and Decimal(ledger_row.quantity) == abs(Decimal(staged.quantity))
            and Decimal(ledger_row.price) == Decimal(staged.price)
            and Decimal(ledger_row.fee or 0) == fees
            and Decimal(ledger_row.tax or 0) == 0
            and _trade_calendar_date(ledger_row.trade_date) == staged.trade_date
        )
    return (
        ledger_row.broker == broker
        and ledger_row.import_fingerprint == cash_flow_fingerprint(broker, staged.source_transaction_id)
        and ledger_row.type == BrokerCashFlowType.DEPOSIT.value
        and Decimal(ledger_row.amount) == -Decimal(staged.amount)
        and ledger_row.date == staged.posting_date
    )


def _undo(db: Session, connection: BrokerConnection, *, batch_id: int | None, confirm: str | None) -> UndoReport:
    problems = _ledger_write_problems(connection)
    if connection.broker not in BROKER_LEDGER:
        problems.append(f"posting is not set up for {connection.broker}")
    if problems:
        raise NotUndoable("; ".join(problems))
    batch = _newest_batch(db, connection)
    if batch_id is not None and batch.id != batch_id:
        raise NotUndoable(
            f"the connection's newest batch is {batch.id}, not {batch_id}; only the newest one can be undone"
        )
    staged_rows = (
        db.query(BrokerSourceTransaction)
        .filter(
            BrokerSourceTransaction.connection_id == connection.id,
            BrokerSourceTransaction.posting_batch_id == batch.id,
        )
        .order_by(BrokerSourceTransaction.id)
        .all()
    )
    if len(staged_rows) != batch.rows_posted or any(row.state != "posted" for row in staged_rows):
        raise NotUndoable("the batch's rows are not all in state posted any more; nothing was changed")

    ledger_rows: list[object] = []
    for staged in staged_rows:
        if staged.ledger_transaction_id:
            ledger_row = db.get(Transaction, staged.ledger_transaction_id)
        else:
            ledger_row = db.get(BrokerCashFlow, staged.ledger_cash_flow_id) if staged.ledger_cash_flow_id else None
        if ledger_row is None or not _matches(ledger_row, staged, connection.broker):
            raise NotUndoable(
                "a ledger row of the batch is missing or was changed since; nothing was changed"
            )
        ledger_rows.append(ledger_row)
    trades = [row for row in ledger_rows if isinstance(row, Transaction)]
    keys = sorted({_symbol_market_key(row) for row in trades})
    adjusted = (
        db.query(Transaction)
        .filter(Transaction.broker == connection.broker, Transaction.adjustment_kind.isnot(None))
        .all()
    )
    if any(_symbol_market_key(row) in keys for row in adjusted):
        raise NotUndoable(
            "a rounding adjustment rests on a symbol of the batch; remove the adjustment first"
        )

    confirmation = sha256(
        json.dumps([
            "undo", connection.id, batch.id, batch.confirmation,
            sorted(row.id for row in trades),
            sorted(row.id for row in ledger_rows if isinstance(row, BrokerCashFlow)),
        ]).encode("utf-8")
    ).hexdigest()[:_CONFIRMATION_LENGTH]
    if confirm is not None and confirm.strip().lower() != confirmation:
        raise NotUndoable("the confirmation value does not match that batch; read the report again")

    # What the batch left in review stays there, before and after: it is counted on both sides.
    unposted = sum(
        (
            -Decimal(row.amount)
            for row in db.query(BrokerSourceTransaction).filter(
                BrokerSourceTransaction.connection_id == connection.id,
                BrokerSourceTransaction.state == "review",
            )
            if row.amount is not None
        ),
        _ZERO,
    )
    events_before = _realized_events(db)
    before = _snapshot(db, connection, events_before, unposted)

    days = sorted({(row.symbol, _trade_calendar_date(row.trade_date)) for row in trades})
    for staged, ledger_row in zip(staged_rows, ledger_rows):
        db.delete(ledger_row)
        # A row the source changed since is not offered again with the values that were posted.
        staged.state, staged.reason = ("review", STALE_AFTER_UNDO) if staged.reason else ("staged", None)
        staged.ledger_transaction_id = None
        staged.ledger_cash_flow_id = None
        staged.trade_date = None
        staged.trade_date_source = None
        staged.posting_batch_id = None
    batch.undone_at = datetime.now(timezone.utc)
    db.flush()
    for symbol, day in days:
        _recompute_day_trade_flags(db, symbol, day)
    db.flush()
    db.expire_all()
    if any(_broker_ledger_problem(db, connection.broker, key) for key in keys):
        raise NotUndoable(
            "other ledger rows of this broker sell what the batch bought; nothing was changed"
        )
    events_after = _realized_events(db)
    unposted_after = unposted + sum((-Decimal(row.amount) for row in staged_rows), _ZERO)
    after = _snapshot(db, connection, events_after, unposted_after)
    return UndoReport(
        connection_id=connection.id,
        batch_id=batch.id,
        created_at=batch.created_at,
        rows=len(staged_rows),
        transactions=len(trades),
        cash_flows=len(ledger_rows) - len(trades),
        before=before,
        after=after,
        realized_changes=_realized_changes(events_before, events_after),
        confirmation=confirmation,
        undone=confirm is not None,
    )


def review_undo(db: Session, connection: BrokerConnection, *, batch_id: int | None = None) -> UndoReport:
    """Read-only: what undoing the connection's newest batch would remove. Nothing stays changed."""
    db.rollback()
    try:
        db.refresh(connection)
        return _undo(db, connection, batch_id=batch_id, confirm=None)
    finally:
        db.rollback()


def undo(db: Session, connection: BrokerConnection, *, batch_id: int, confirm: str) -> UndoReport:
    """Delete every ledger row of the connection's newest batch and let its staged rows wait again.

    The ledger rows have to be what the batch wrote: one that was edited or deleted since stops the undo, and so
    does any other row of the broker that would then sell more than is held. A row the source changed while it
    was posted goes to review instead of waiting: staging still holds what was posted.
    """
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; undo when it has finished"
            )
        db.rollback()
        try:
            db.refresh(connection)
            lock_ledger_for_write(db, cash_flows=True)
            report = _undo(db, connection, batch_id=batch_id, confirm=confirm or "")
            db.commit()
        except LedgerBusy as exc:
            db.rollback()
            raise NotUndoable(f"{exc}; nothing was changed") from None
        except BaseException:
            db.rollback()
            raise
        logger.info(
            "connection %s: batch %s undone, %s ledger row(s) removed", connection.id, report.batch_id, report.rows
        )
        return report
