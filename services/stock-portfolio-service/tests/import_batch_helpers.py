"""Invented Firstrade files and ledger rows for the import batch tests."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from app.database import Base
from app.models.fx_rate import FXRate
from app.models.portfolio import BrokerCashFlow, PositionSide, Transaction, TransactionType
from app.services import broker_firstrade_service, import_service

HEADER = '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
NOW = datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc)  # Wednesday, 11:00 in New York
UNSUPPORTED = '"2026/3/3","其他","0","INVENTED CATEGORY","","現金","0.00","-3.00"'


def buy(day="2026/3/2", symbol="ZZZT", quantity="4", price="11.00"):
    return f'"{day}","買進","{quantity}","Zeta Test Corp","{symbol}","現金","{price}","-1.00"'


def sell(day="2026/3/4", symbol="ZZZT", quantity="4", price="12.00"):
    amount = Decimal(quantity) * Decimal(price)
    return f'"{day}","賣出","-{quantity}","Zeta Test Corp","{symbol}","現金","{price}","{amount:.2f}"'


def deposit(day="2026/3/3", amount="70.00", note="INVENTED DEPOSIT"):
    return f'"{day}","存款","0","{note}","","現金","0.00","{amount}"'


def csv(*lines) -> bytes:
    return (HEADER + "\n".join(lines) + "\n").encode()


def add_rates(db, first=date(2026, 1, 1), days=80) -> None:
    for n in range(days):
        db.merge(FXRate(
            currency="USD", date=first + timedelta(days=n), rate_to_twd=Decimal("30.00000000"), source="test"
        ))
    db.commit()


def add_trade(db, day=date(2026, 3, 2), *, symbol="ZZZT", quantity="4", price="11.00", type_="BUY", **over) -> Transaction:
    row = Transaction(**{
        "symbol": symbol, "market": "US", "name": "Zeta Test Corp", "type": TransactionType(type_),
        "position_side": PositionSide.LONG, "quantity": Decimal(quantity), "price": Decimal(price),
        "currency": "USD", "fx_rate_to_twd": Decimal("30"), "fee": Decimal("0"), "tax": Decimal("0"),
        "trade_date": datetime(day.year, day.month, day.day, tzinfo=timezone.utc), "broker": "FIRSTRADE", **over,
    })
    db.add(row)
    db.commit()
    return row


def import_directly(db, *lines) -> None:
    """The rows reach the ledger another way than through a batch."""
    parsed = broker_firstrade_service.parse(csv(*lines))
    result = import_service.commit_transactions(db, parsed, dry_run=False)
    assert result.created == len(lines), result.errors


def ledger_counts(db) -> tuple[int, int]:
    return db.query(Transaction).count(), db.query(BrokerCashFlow).count()


def other_tables(db) -> dict:
    """The content of every table but the batch ones."""
    return {
        table.name: sorted(map(repr, db.execute(table.select()).all()))
        for table in Base.metadata.sorted_tables
        if not table.name.startswith("broker_import_batch")
    }
