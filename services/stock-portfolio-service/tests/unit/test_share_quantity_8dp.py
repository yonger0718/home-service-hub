"""Unit tests for eight-decimal share quantity schema validation and model persistence."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.models import portfolio as models
from app.schemas import portfolio as schemas


def test_transaction_create_accepts_8dp_quantity_and_rejects_9dp() -> None:
    base = dict(
        symbol="ACME",
        market="US",
        type=schemas.TransactionType.BUY,
        price=Decimal("10.1234"),
        currency="USD",
        fx_rate_to_twd=Decimal("31.50000000"),
    )

    tx = schemas.TransactionCreate(quantity=Decimal("1.23456789"), **base)
    assert tx.quantity == Decimal("1.23456789")

    with pytest.raises(ValidationError):
        schemas.TransactionCreate(quantity=Decimal("1.234567891"), **base)


def test_transaction_model_round_trips_8dp_quantity_in_sqlite(db_session) -> None:
    tx = models.Transaction(
        symbol="ACME",
        market="US",
        type=models.TransactionType.BUY,
        position_side=models.PositionSide.LONG,
        quantity=Decimal("1.23456789"),
        price=Decimal("42.5000"),
        currency="USD",
        fx_rate_to_twd=Decimal("31.42000000"),
        trade_date=datetime(2025, 7, 14, tzinfo=timezone.utc),
        fee=Decimal("0"),
        tax=Decimal("0"),
        broker=models.Broker.FOREIGN_MANUAL.value,
    )
    db_session.add(tx)
    db_session.commit()
    db_session.expire_all()

    loaded = db_session.query(models.Transaction).filter_by(id=tx.id).one()
    assert loaded.quantity == Decimal("1.23456789")
