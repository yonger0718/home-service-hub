"""Manual write recalc scheduling and pending-slot coalescing tests (invented data only)."""

from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from app.models import portfolio as portfolio_models
from app.models.broker_account import BrokerAccount, BrokerEnum
from app.models.fx_rate import FXRate
from app.models.price_history import PriceHistory
from app.routers import portfolio as portfolio_router
from app.services import dividend_history_service as history
from app.services import portfolio_snapshot_service
from app.services import post_import_orchestrator as orch

TW = timezone(timedelta(hours=8))
TODAY = date(2025, 3, 25)
_TWT49U_FIXTURE = (Path(__file__).parents[1] / "fixtures/twt49u-2026-09.json").read_bytes()


@pytest.fixture(autouse=True)
def _enable_recalc_and_freeze_today(monkeypatch):
    orch.reset_state_for_tests()
    monkeypatch.setenv("POST_IMPORT_RECALC_ENABLED", "true")
    monkeypatch.setattr(orch, "today_tw", lambda: TODAY)
    yield
    orch.reset_state_for_tests()


@contextmanager
def _factory_cm(session):
    yield session


def _session_factory(session):
    def factory():
        return _factory_cm(session)

    return factory


def _capture_scheduled_chains(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_schedule(session_factory, *, recalc_from, recalc_to, touched_symbols):
        calls.append(
            {
                "recalc_from": recalc_from,
                "recalc_to": recalc_to,
                "touched_symbols": set(touched_symbols),
            }
        )
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
            recalc_from=recalc_from.isoformat(),
            recalc_to=recalc_to.isoformat(),
            touched_symbols=sorted(touched_symbols),
        )

    monkeypatch.setattr(orch, "schedule_chain_sync", fake_schedule)
    return calls


def _tx_payload(
    *,
    symbol: str = "2330",
    trade_date: str = "2025-03-10T09:30:00+08:00",
    quantity: str = "100",
    price: str = "500.00",
    name: str = "Sample Corp",
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "market": "TW",
        "name": name,
        "type": "BUY",
        "position_side": "LONG",
        "quantity": quantity,
        "price": price,
        "currency": "TWD",
        "trade_date": trade_date,
        "fee": "0",
        "tax": "0",
    }


def _seed_cathay_twd_account(db_session) -> BrokerAccount:
    account = BrokerAccount(
        broker=BrokerEnum.CATHAY,
        nickname="0000-cathay-twd",
        currency="TWD",
        opening_balance=Decimal("100000"),
        opening_date=date(2025, 1, 1),
        is_active=True,
    )
    db_session.add(account)
    db_session.commit()
    db_session.refresh(account)
    return account


# ---------- Transaction write routes ----------


def test_create_transaction_schedules_recalc_from_trade_date(client, monkeypatch):
    calls = _capture_scheduled_chains(monkeypatch)

    resp = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(symbol="0050", trade_date="2025-03-05T09:30:00+08:00"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["symbol"] == "0050"
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-05"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 5),
            "recalc_to": TODAY,
            "touched_symbols": {"0050"},
        }
    ]


def test_update_transaction_date_moved_earlier_schedules_from_new_earlier_date(
    client, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)
    created = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(symbol="2330", trade_date="2025-03-10T09:30:00+08:00"),
    ).json()
    calls.clear()

    resp = client.put(
        f"/api/portfolio/transactions/{created['id']}",
        json=_tx_payload(symbol="2330", trade_date="2025-03-04T09:30:00+08:00"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-04"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 4),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        }
    ]


def test_update_transaction_date_moved_later_schedules_from_old_earlier_date(
    client, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)
    created = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(symbol="2330", trade_date="2025-03-04T09:30:00+08:00"),
    ).json()
    calls.clear()

    resp = client.put(
        f"/api/portfolio/transactions/{created['id']}",
        json=_tx_payload(symbol="2330", trade_date="2025-03-12T09:30:00+08:00"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-04"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 4),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        }
    ]


def test_update_transaction_symbol_changed_touches_old_and_new_symbols(
    client, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)
    created = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(symbol="2330", trade_date="2025-03-07T09:30:00+08:00"),
    ).json()
    calls.clear()

    resp = client.put(
        f"/api/portfolio/transactions/{created['id']}",
        json=_tx_payload(symbol="0050", trade_date="2025-03-07T09:30:00+08:00"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-07"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 7),
            "recalc_to": TODAY,
            "touched_symbols": {"0050", "2330"},
        }
    ]


def test_update_transaction_noop_name_only_schedules_nothing(client, monkeypatch):
    calls = _capture_scheduled_chains(monkeypatch)
    created = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(
            symbol="2330",
            trade_date="2025-03-07T09:30:00+08:00",
            name="Before Name",
        ),
    ).json()
    calls.clear()

    resp = client.put(
        f"/api/portfolio/transactions/{created['id']}",
        json=_tx_payload(
            symbol="2330",
            trade_date="2025-03-07T09:30:00+08:00",
            name="After Name",
        ),
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "After Name"
    assert resp.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in resp.headers
    assert calls == []


def test_delete_transaction_schedules_recalc_from_deleted_date(client, monkeypatch):
    calls = _capture_scheduled_chains(monkeypatch)
    created = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(symbol="2317", trade_date="2025-03-06T09:30:00+08:00"),
    ).json()
    calls.clear()

    resp = client.delete(f"/api/portfolio/transactions/{created['id']}")

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"message": "Transaction deleted"}
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-06"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 6),
            "recalc_to": TODAY,
            "touched_symbols": {"2317"},
        }
    ]


# ---------- Dividend write routes ----------


def test_create_update_delete_foreign_dividend_schedules_recalc_and_skips_noop(
    client, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)
    base_payload = {
        "symbol": "VOO",
        "market": "US",
        "amount": "45.00",
        "currency": "USD",
        "fx_rate_to_twd": "31.50",
        "ex_dividend_date": "2025-03-11T09:30:00+08:00",
        "source": "manual",
    }

    create_resp = client.post("/api/portfolio/dividends", json=base_payload)
    assert create_resp.status_code == 200, create_resp.text
    div_id = create_resp.json()["id"]
    assert create_resp.headers["X-Recalc-Scheduled"] == "true"
    assert create_resp.headers["X-Recalc-From"] == "2025-03-11"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 11),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]

    # Updating only source (non-snapshot field) schedules nothing.
    calls.clear()
    noop_resp = client.put(
        f"/api/portfolio/dividends/{div_id}",
        json={**base_payload, "source": "edited-note"},
    )
    assert noop_resp.status_code == 200, noop_resp.text
    assert noop_resp.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in noop_resp.headers
    assert calls == []

    # Moving ex-date earlier covers the earlier date and touches no symbols.
    edit_resp = client.put(
        f"/api/portfolio/dividends/{div_id}",
        json={
            **base_payload,
            "symbol": "VT",
            "ex_dividend_date": "2025-03-04T09:30:00+08:00",
        },
    )
    assert edit_resp.status_code == 200, edit_resp.text
    assert edit_resp.headers["X-Recalc-Scheduled"] == "true"
    assert edit_resp.headers["X-Recalc-From"] == "2025-03-04"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 4),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]

    calls.clear()
    delete_resp = client.delete(f"/api/portfolio/dividends/{div_id}")
    assert delete_resp.status_code == 200, delete_resp.text
    assert delete_resp.json() == {"message": "Dividend deleted"}
    assert delete_resp.headers["X-Recalc-Scheduled"] == "true"
    assert delete_resp.headers["X-Recalc-From"] == "2025-03-04"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 4),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]


def test_confirm_receipt_and_deductions_schedule_recalc_and_skip_noops(
    client, db_session, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: TODAY)
    account = _seed_cathay_twd_account(db_session)

    created = client.post(
        "/api/portfolio/dividends",
        json={
            "symbol": "2330",
            "market": "TW",
            "amount": "990",
            "fee": "10",
            "tax": "0",
            "currency": "TWD",
            "ex_dividend_date": "2025-03-04T09:30:00+08:00",
        },
    )
    assert created.status_code == 200, created.text
    div = created.json()
    calls.clear()

    # Pending TW dividend deduction edit is not read by snapshots -> schedules nothing.
    pending_ded = client.patch(
        f"/api/portfolio/dividends/{div['id']}/deductions",
        json={"fee": "15", "tax": "0", "revision": div["revision"]},
    )
    assert pending_ded.status_code == 200, pending_ded.text
    assert pending_ded.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in pending_ded.headers
    assert calls == []
    div = pending_ded.json()

    # Confirming receipt schedules from receipt_date.
    confirm_resp = client.post(
        f"/api/portfolio/dividends/{div['id']}/confirm-receipt",
        json={
            "receipt_date": "2025-03-18",
            "account_id": account.id,
            "revision": div["revision"],
        },
    )
    assert confirm_resp.status_code == 200, confirm_resp.text
    assert confirm_resp.headers["X-Recalc-Scheduled"] == "true"
    assert confirm_resp.headers["X-Recalc-From"] == "2025-03-18"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 18),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]
    div = confirm_resp.json()

    # Idempotent re-confirm schedules nothing.
    calls.clear()
    reconfirm = client.post(
        f"/api/portfolio/dividends/{div['id']}/confirm-receipt",
        json={
            "receipt_date": "2025-03-18",
            "account_id": account.id,
            "revision": div["revision"],
        },
    )
    assert reconfirm.status_code == 200, reconfirm.text
    assert reconfirm.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in reconfirm.headers
    assert calls == []

    # Confirmed deduction edit schedules from receipt_date.
    confirmed_ded = client.patch(
        f"/api/portfolio/dividends/{div['id']}/deductions",
        json={"fee": "10", "tax": "0", "revision": div["revision"]},
    )
    assert confirmed_ded.status_code == 200, confirmed_ded.text
    assert confirmed_ded.headers["X-Recalc-Scheduled"] == "true"
    assert confirmed_ded.headers["X-Recalc-From"] == "2025-03-18"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 18),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]
    div = confirmed_ded.json()

    # Same fee/tax on confirmed row -> no-op, schedules nothing.
    calls.clear()
    noop_ded = client.patch(
        f"/api/portfolio/dividends/{div['id']}/deductions",
        json={"fee": "10", "tax": "0", "revision": div["revision"]},
    )
    assert noop_ded.status_code == 200, noop_ded.text
    assert noop_ded.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in noop_ded.headers
    assert calls == []


def _seed_tw_9802_position(db_session) -> BrokerAccount:
    account = BrokerAccount(
        broker=BrokerEnum.CATHAY,
        nickname="0000-tw-9802-acct",
        currency="TWD",
        opening_balance=Decimal("0"),
        opening_date=date(2026, 1, 1),
        is_active=True,
    )
    db_session.add(account)
    db_session.add(
        portfolio_models.Transaction(
            symbol="9802",
            market="TW",
            type=portfolio_models.TransactionType.BUY,
            position_side=portfolio_models.PositionSide.LONG,
            quantity=Decimal("1000"),
            price=Decimal("100"),
            currency="TWD",
            trade_date=datetime(2026, 9, 1, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
        )
    )
    db_session.commit()
    db_session.refresh(account)
    return account


def _run_step_dividends_with_fixture(
    db_session,
    touched_symbols: set[str],
    recalc_from: date,
    recalc_to: date,
) -> orch.StepResult:
    with (
        patch.object(history, "_http_get", return_value=_TWT49U_FIXTURE),
        patch.object(history, "_http_post_form", return_value={"tables": [{"data": []}]}),
        patch.object(history, "_fetch_detail_raw", return_value=(None, None)),
    ):
        return orch._step_dividends(
            _session_factory(db_session),
            touched_symbols,
            recalc_from,
            recalc_to,
        )


def test_delete_pending_tw_dividend_is_not_undone_by_scheduled_dividend_step(
    client, db_session, monkeypatch
):
    reconcile_today = date(2026, 9, 12)
    monkeypatch.setattr(orch, "today_tw", lambda: reconcile_today)
    _seed_tw_9802_position(db_session)
    _run_step_dividends_with_fixture(
        db_session, {"9802"}, date(2026, 9, 1), reconcile_today
    )
    pending = db_session.query(portfolio_models.Dividend).one()
    assert pending.receipt_status == "pending"

    calls = _capture_scheduled_chains(monkeypatch)
    resp = client.delete(f"/api/portfolio/dividends/{pending.id}")

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2026-09-10"
    assert calls == [
        {
            "recalc_from": date(2026, 9, 10),
            "recalc_to": reconcile_today,
            "touched_symbols": set(),
        }
    ]

    step = _run_step_dividends_with_fixture(
        db_session,
        calls[0]["touched_symbols"],
        calls[0]["recalc_from"],
        calls[0]["recalc_to"],
    )
    assert step.status == "skipped"
    assert db_session.query(portfolio_models.Dividend).count() == 0


def test_create_tw_dividend_stays_pending_after_scheduled_dividend_step_and_confirms(
    client, db_session, monkeypatch
):
    reconcile_today = date(2026, 9, 12)
    monkeypatch.setattr(orch, "today_tw", lambda: reconcile_today)
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: reconcile_today)
    account = _seed_tw_9802_position(db_session)

    calls = _capture_scheduled_chains(monkeypatch)
    create_resp = client.post(
        "/api/portfolio/dividends",
        json={
            "symbol": "9802",
            "market": "TW",
            "amount": "3090",
            "currency": "TWD",
            "ex_dividend_date": "2026-09-10T00:00:00+08:00",
        },
    )

    assert create_resp.status_code == 200, create_resp.text
    div = create_resp.json()
    assert div["receipt_status"] == "pending"
    assert calls == [
        {
            "recalc_from": date(2026, 9, 10),
            "recalc_to": reconcile_today,
            "touched_symbols": set(),
        }
    ]

    step = _run_step_dividends_with_fixture(
        db_session,
        calls[0]["touched_symbols"],
        calls[0]["recalc_from"],
        calls[0]["recalc_to"],
    )
    assert step.status == "skipped"
    db_session.expire_all()
    saved = db_session.get(portfolio_models.Dividend, div["id"])
    assert saved is not None
    assert saved.receipt_status == "pending"

    confirm_resp = client.post(
        f"/api/portfolio/dividends/{saved.id}/confirm-receipt",
        json={
            "receipt_date": "2026-09-11",
            "account_id": account.id,
            "revision": saved.revision,
        },
    )
    assert confirm_resp.status_code == 200, confirm_resp.text
    assert confirm_resp.json()["receipt_status"] == "confirmed"


# ---------- Broker cash flow write route ----------


def test_create_broker_cash_flow_without_symbol_schedules_recalc(client, monkeypatch):
    calls = _capture_scheduled_chains(monkeypatch)

    resp = client.post(
        "/api/portfolio/broker-cash-flows",
        json={
            "broker": "FIRSTRADE",
            "date": "2025-03-08",
            "type": "deposit",
            "amount": "500.00",
            "currency": "USD",
            "fx_rate_to_twd": "31.50",
            "note": "0000-invented-wire",
        },
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["broker"] == "FIRSTRADE"
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-08"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 8),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]


def test_create_broker_cash_flow_with_symbol_and_duplicate_skip(client, monkeypatch):
    calls = _capture_scheduled_chains(monkeypatch)
    payload = {
        "broker": "FIRSTRADE",
        "date": "2025-03-09",
        "type": "dividend_cash",
        "amount": "25.00",
        "currency": "USD",
        "fx_rate_to_twd": "31.50",
        "symbol": "voo",
        "import_fingerprint": "0000manual-cash-dup-fp",
    }

    first = client.post("/api/portfolio/broker-cash-flows", json=payload)
    assert first.status_code == 201, first.text
    assert first.headers["X-Recalc-Scheduled"] == "true"
    assert first.headers["X-Recalc-From"] == "2025-03-09"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 9),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]

    calls.clear()
    duplicate = client.post("/api/portfolio/broker-cash-flows", json=payload)
    assert duplicate.status_code == 201, duplicate.text
    assert duplicate.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in duplicate.headers
    assert calls == []


def _foreign_holding(db_session, *, symbol: str = "ZZZT", broker: str = "FIRSTRADE"):
    """Ten shares bought in January, priced on every weekday of March, with a rate for every day."""
    db_session.add(
        portfolio_models.Transaction(
            symbol=symbol,
            market="US",
            name="Zeta Test Corp",
            type=portfolio_models.TransactionType.BUY,
            position_side=portfolio_models.PositionSide.LONG,
            quantity=Decimal("10"),
            price=Decimal("11.00"),
            currency="USD",
            fx_rate_to_twd=Decimal("30"),
            fee=Decimal("0"),
            tax=Decimal("0"),
            trade_date=datetime(2026, 1, 7, tzinfo=timezone.utc),
            broker=broker,
        )
    )
    for n in range(90):
        day = date(2026, 1, 1) + timedelta(days=n)
        db_session.merge(
            FXRate(currency="USD", date=day, rate_to_twd=Decimal("30"), source="test")
        )
        if day >= date(2026, 2, 25) and day.weekday() < 5:
            db_session.merge(
                PriceHistory(
                    symbol=symbol,
                    market="US",
                    date=day,
                    close=Decimal("12.00"),
                    currency="USD",
                    source="test",
                )
            )
    db_session.commit()


def _foreign_estimate(
    db_session,
    *,
    symbol: str = "ZZZT",
    amount: str = "10.00",
    ex: date = date(2026, 3, 2),
    fx: str | None = "30",
):
    ex_dt = datetime(ex.year, ex.month, ex.day, tzinfo=timezone.utc)
    row = portfolio_models.Dividend(
        symbol=symbol,
        market="US",
        amount=Decimal(amount),
        currency="USD",
        fx_rate_to_twd=Decimal(fx) if fx is not None else None,
        ex_dividend_date=ex_dt,
        received_date=ex_dt,
        fee=Decimal("0"),
        tax=Decimal("0"),
        source="yfinance",
        quantity_at_record_date=Decimal("10"),
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def test_first_dividend_flow_change_compares_multisets():
    ex = date(2026, 3, 2)
    paid = date(2026, 3, 13)
    same = [(ex, Decimal("300.00"))]
    assert portfolio_snapshot_service.first_dividend_flow_change(same, same) is None
    assert (
        portfolio_snapshot_service.first_dividend_flow_change(
            [(ex, Decimal("300.00"))],
            [(paid, Decimal("210.00"))],
        )
        == ex
    )
    assert (
        portfolio_snapshot_service.first_dividend_flow_change(
            [(paid, Decimal("70.00"))],
            [(paid, Decimal("70.00")), (paid, Decimal("70.00"))],
        )
        == paid
    )


def test_foreign_broker_dividend_cash_matching_earlier_estimate_schedules_from_ex_date(
    client, db_session, monkeypatch
):
    frozen_today = date(2026, 3, 20)
    monkeypatch.setattr(orch, "today_tw", lambda: frozen_today)
    _foreign_holding(db_session)
    _foreign_estimate(db_session, ex=date(2026, 3, 2))
    calls = _capture_scheduled_chains(monkeypatch)

    resp = client.post(
        "/api/portfolio/broker-cash-flows",
        json={
            "broker": "FIRSTRADE",
            "date": "2026-03-13",
            "type": "dividend_cash",
            "amount": "10.00",
            "currency": "USD",
            "fx_rate_to_twd": "31.00",
            "symbol": "ZZZT",
            "note": "0000-zzzt-invented-cash-div",
        },
    )

    assert resp.status_code == 201, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2026-03-02"
    assert calls == [
        {
            "recalc_from": date(2026, 3, 2),
            "recalc_to": frozen_today,
            "touched_symbols": set(),
        }
    ]


def test_deleting_matched_foreign_estimate_schedules_from_ex_date(
    client, db_session, monkeypatch
):
    frozen_today = date(2026, 3, 20)
    monkeypatch.setattr(orch, "today_tw", lambda: frozen_today)
    _foreign_holding(db_session)
    estimate = _foreign_estimate(db_session, ex=date(2026, 3, 2))
    calls = _capture_scheduled_chains(monkeypatch)

    cash_resp = client.post(
        "/api/portfolio/broker-cash-flows",
        json={
            "broker": "FIRSTRADE",
            "date": "2026-03-13",
            "type": "dividend_cash",
            "amount": "10.00",
            "currency": "USD",
            "fx_rate_to_twd": "31.00",
            "symbol": "ZZZT",
            "note": "0000-zzzt-invented-cash-div",
        },
    )
    assert cash_resp.status_code == 201, cash_resp.text
    calls.clear()

    del_resp = client.delete(f"/api/portfolio/dividends/{estimate.id}")

    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.headers["X-Recalc-Scheduled"] == "true"
    assert del_resp.headers["X-Recalc-From"] == "2026-03-02"
    assert calls == [
        {
            "recalc_from": date(2026, 3, 2),
            "recalc_to": frozen_today,
            "touched_symbols": set(),
        }
    ]


def test_noop_field_update_still_schedules_when_dividend_flows_change(
    client, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)
    created = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(
            symbol="2330",
            trade_date="2025-03-10T09:30:00+08:00",
            name="Before Name",
        ),
    ).json()
    calls.clear()

    readings = iter(
        [
            [(date(2025, 3, 2), Decimal("300.00"))],
            [(date(2025, 3, 12), Decimal("210.00"))],
        ]
    )
    monkeypatch.setattr(
        portfolio_snapshot_service,
        "dividend_flows",
        lambda _db: next(readings),
    )

    resp = client.put(
        f"/api/portfolio/transactions/{created['id']}",
        json=_tx_payload(
            symbol="2330",
            trade_date="2025-03-10T09:30:00+08:00",
            name="After Name",
        ),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-02"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 2),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]


def test_dividend_flows_read_error_falls_back_to_route_date_without_failing_write(
    client, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)

    def boom(_db):
        raise RuntimeError("flow read failed")

    monkeypatch.setattr(portfolio_snapshot_service, "dividend_flows", boom)

    resp = client.post(
        "/api/portfolio/broker-cash-flows",
        json={
            "broker": "FIRSTRADE",
            "date": "2025-03-08",
            "type": "deposit",
            "amount": "250.00",
            "currency": "USD",
            "fx_rate_to_twd": "31.50",
            "note": "0000-flow-fallback-wire",
        },
    )

    assert resp.status_code == 201, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-08"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 8),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]


def test_dividend_flows_sql_error_before_write_keeps_transaction_and_falls_back(
    client, db_session, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)
    in_nested: list[bool] = []
    caught_errors: list[DBAPIError] = []
    statements: list[str] = []

    def failing_flows(db):
        in_nested.append(db.in_nested_transaction())
        try:
            db.execute(text("SELECT no_such_column FROM dividends"))
        except DBAPIError as exc:
            caught_errors.append(exc)
            raise

    monkeypatch.setattr(portfolio_snapshot_service, "dividend_flows", failing_flows)
    engine = db_session.get_bind()

    def record_sql(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record_sql)
    try:
        resp = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="2330", trade_date="2025-03-08T09:30:00+08:00"),
        )
    finally:
        event.remove(engine, "before_cursor_execute", record_sql)

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-08"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 8),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        }
    ]
    assert len(caught_errors) == 1
    assert in_nested == [True]
    assert any(s.strip().upper().startswith("SAVEPOINT ") for s in statements)
    assert any(s.strip().upper().startswith("ROLLBACK TO SAVEPOINT ") for s in statements)
    saved = db_session.get(portfolio_models.Transaction, resp.json()["id"])
    assert saved is not None
    assert saved.symbol == "2330"


def test_dividend_flows_sql_error_after_commit_preserves_session_for_list_balances(
    client, db_session, monkeypatch
):
    calls = _capture_scheduled_chains(monkeypatch)
    real_flows = portfolio_snapshot_service.dividend_flows
    in_nested: list[bool] = []
    caught_errors: list[DBAPIError] = []
    statements: list[str] = []
    call_count = 0

    def fail_second_read(db):
        nonlocal call_count
        call_count += 1
        in_nested.append(db.in_nested_transaction())
        if call_count == 1:
            return real_flows(db)
        try:
            db.execute(text("SELECT no_such_column FROM broker_cash_flows"))
        except DBAPIError as exc:
            caught_errors.append(exc)
            raise

    monkeypatch.setattr(portfolio_snapshot_service, "dividend_flows", fail_second_read)
    engine = db_session.get_bind()

    def record_sql(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record_sql)
    try:
        resp = client.post(
            "/api/portfolio/broker-cash-flows",
            json={
                "broker": "FIRSTRADE",
                "date": "2025-03-08",
                "type": "deposit",
                "amount": "250.00",
                "currency": "USD",
                "fx_rate_to_twd": "31.50",
                "note": "0000-post-commit-flow-err",
            },
        )
    finally:
        event.remove(engine, "before_cursor_execute", record_sql)

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["broker"] == "FIRSTRADE"
    assert body["currency"] == "USD"
    assert Decimal(str(body["balance"])) == Decimal("250.00")
    assert resp.headers["X-Recalc-Scheduled"] == "true"
    assert resp.headers["X-Recalc-From"] == "2025-03-08"
    assert calls == [
        {
            "recalc_from": date(2025, 3, 8),
            "recalc_to": TODAY,
            "touched_symbols": set(),
        }
    ]
    assert len(caught_errors) == 1
    assert in_nested == [True, True]
    assert any(s.strip().upper().startswith("SAVEPOINT ") for s in statements)
    assert any(s.strip().upper().startswith("ROLLBACK TO SAVEPOINT ") for s in statements)
    assert db_session.query(portfolio_models.BrokerCashFlow).count() == 1


# ---------- Running chain pending slot and coalescing ----------


def test_write_during_running_chain_reports_pending_and_runs_once_after(
    client, db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []
    concurrency_lock = threading.Lock()
    active = 0
    max_concurrent = 0

    async def fake_run_chain(session_factory, *, recalc_from, recalc_to, touched_symbols):
        nonlocal active, max_concurrent
        with concurrency_lock:
            active += 1
            max_concurrent = max(max_concurrent, active)
            run_index = len(runs)
            runs.append((recalc_from, recalc_to, set(touched_symbols)))
        try:
            if run_index == 0:
                first_started.set()
                assert release_first.wait(timeout=5)
            return orch.ChainResult(
                state="completed",
                started_at=datetime.now(timezone.utc).isoformat(),
                finished_at=datetime.now(timezone.utc).isoformat(),
                recalc_from=recalc_from.isoformat(),
                recalc_to=recalc_to.isoformat(),
                touched_symbols=sorted(touched_symbols),
            )
        finally:
            with concurrency_lock:
                active -= 1

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 15),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        resp = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="0050", trade_date="2025-03-06T09:30:00+08:00"),
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers["X-Recalc-Scheduled"] == "pending"
        assert resp.headers["X-Recalc-From"] == "2025-03-06"
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert max_concurrent == 1
    assert runs == [
        (date(2025, 3, 15), TODAY, {"2330"}),
        (date(2025, 3, 6), TODAY, {"0050"}),
    ]


def test_several_writes_during_running_chain_coalesce_into_single_followup(
    client, db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []
    concurrency_lock = threading.Lock()
    active = 0
    max_concurrent = 0

    async def fake_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        nonlocal active, max_concurrent
        with concurrency_lock:
            active += 1
            max_concurrent = max(max_concurrent, active)
            run_index = len(runs)
            runs.append((recalc_from, recalc_to, set(touched_symbols)))
        try:
            if run_index == 0:
                first_started.set()
                assert release_first.wait(timeout=5)
            return orch.ChainResult(
                state="completed",
                started_at=datetime.now(timezone.utc).isoformat(),
                finished_at=datetime.now(timezone.utc).isoformat(),
                recalc_from=recalc_from.isoformat(),
                recalc_to=recalc_to.isoformat(),
                touched_symbols=sorted(touched_symbols),
            )
        finally:
            with concurrency_lock:
                active -= 1

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 18),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        r1 = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="0050", trade_date="2025-03-12T09:30:00+08:00"),
        )
        r2 = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="2317", trade_date="2025-03-03T09:30:00+08:00"),
        )
        r3 = client.post(
            "/api/portfolio/broker-cash-flows",
            json={
                "broker": "FIRSTRADE",
                "date": "2025-03-09",
                "type": "deposit",
                "amount": "200.00",
                "currency": "USD",
                "fx_rate_to_twd": "31.50",
            },
        )
        assert r1.status_code == 200
        assert r1.headers["X-Recalc-Scheduled"] == "pending"
        assert r1.headers["X-Recalc-From"] == "2025-03-12"
        assert r2.status_code == 200
        assert r2.headers["X-Recalc-Scheduled"] == "pending"
        assert r2.headers["X-Recalc-From"] == "2025-03-03"
        assert r3.status_code == 201
        assert r3.headers["X-Recalc-Scheduled"] == "pending"
        assert r3.headers["X-Recalc-From"] == "2025-03-03"
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert max_concurrent == 1
    assert runs == [
        (date(2025, 3, 18), TODAY, {"2330"}),
        (date(2025, 3, 3), TODAY, {"0050", "2317"}),
    ]


def test_direct_concurrent_schedule_chain_sync_coalesces_without_blocking(
    db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []

    async def fake_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        run_index = len(runs)
        runs.append((recalc_from, recalc_to, set(touched_symbols)))
        if run_index == 0:
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 15),
            "recalc_to": date(2025, 3, 20),
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        # Both calls share the same end day and return immediately (coalesced into one pending entry).
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 3, 10),
                recalc_to=date(2025, 3, 25),
                touched_symbols={"0050"},
            )
            is None
        )
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 3, 2),
                recalc_to=date(2025, 3, 25),
                touched_symbols={"2317"},
            )
            is None
        )
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert runs == [
        (date(2025, 3, 15), date(2025, 3, 20), {"2330"}),
        (date(2025, 3, 2), date(2025, 3, 25), {"0050", "2317"}),
    ]


def test_pending_different_recalc_to_runs_earliest_end_first(
    db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []

    async def fake_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        run_index = len(runs)
        runs.append((recalc_from, recalc_to, set(touched_symbols)))
        if run_index == 0:
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 15),
            "recalc_to": date(2025, 3, 20),
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 3, 10),
                recalc_to=date(2025, 3, 28),
                touched_symbols={"0050"},
            )
            is None
        )
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 3, 2),
                recalc_to=date(2025, 3, 22),
                touched_symbols={"2317"},
            )
            is None
        )
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert runs == [
        (date(2025, 3, 15), date(2025, 3, 20), {"2330"}),
        (date(2025, 3, 2), date(2025, 3, 22), {"2317"}),
        (date(2025, 3, 10), date(2025, 3, 28), {"0050"}),
    ]


def test_pending_explicit_end_recalc_and_trade_write_run_separate_chains(
    client, db_session, monkeypatch
):
    frozen_today = date(2026, 3, 25)
    monkeypatch.setattr(orch, "today_tw", lambda: frozen_today)
    db_session.add(
        portfolio_models.Transaction(
            symbol="2330",
            market="TW",
            type=portfolio_models.TransactionType.BUY,
            position_side=portfolio_models.PositionSide.LONG,
            quantity=Decimal("100"),
            price=Decimal("500"),
            currency="TWD",
            trade_date=datetime(2026, 1, 2, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
        )
    )
    db_session.add(
        portfolio_models.Transaction(
            symbol="2317",
            market="TW",
            type=portfolio_models.TransactionType.BUY,
            position_side=portfolio_models.PositionSide.LONG,
            quantity=Decimal("100"),
            price=Decimal("100"),
            currency="TWD",
            trade_date=datetime(2026, 1, 2, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
        )
    )
    db_session.commit()

    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []

    async def fake_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        run_index = len(runs)
        runs.append((recalc_from, recalc_to, set(touched_symbols)))
        if run_index == 0:
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2026, 3, 20),
            "recalc_to": frozen_today,
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        recalc_resp = client.post(
            "/api/portfolio/imports/recalc",
            json={"start_date": "2026-01-05", "end_date": "2026-01-31"},
        )
        assert recalc_resp.status_code == 200, recalc_resp.text
        assert recalc_resp.json()["pending"] is True

        tx_resp = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="0050", trade_date="2026-03-10T09:30:00+08:00"),
        )
        assert tx_resp.status_code == 200, tx_resp.text
        assert tx_resp.headers["X-Recalc-Scheduled"] == "pending"
        assert tx_resp.headers["X-Recalc-From"] == "2026-03-10"
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert runs == [
        (date(2026, 3, 20), frozen_today, {"2330"}),
        (date(2026, 1, 5), date(2026, 1, 31), {"2317", "2330"}),
        (date(2026, 3, 10), frozen_today, {"0050"}),
    ]
    for start, end, _syms in runs[1:]:
        assert end < date(2026, 2, 1) or start > date(2026, 3, 9)


def test_pending_two_explicit_ranges_with_different_ends_run_earliest_end_first(
    db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []

    async def fake_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        run_index = len(runs)
        runs.append((recalc_from, recalc_to, set(touched_symbols)))
        if run_index == 0:
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 15),
            "recalc_to": date(2025, 3, 20),
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 6, 1),
                recalc_to=date(2025, 6, 30),
                touched_symbols={"0050"},
            )
            is None
        )
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 1, 1),
                recalc_to=date(2025, 1, 31),
                touched_symbols={"2317"},
            )
            is None
        )
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert runs == [
        (date(2025, 3, 15), date(2025, 3, 20), {"2330"}),
        (date(2025, 1, 1), date(2025, 1, 31), {"2317"}),
        (date(2025, 6, 1), date(2025, 6, 30), {"0050"}),
    ]


def test_pending_two_requests_with_same_explicit_end_merge_from_earlier_start(
    db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str], dict[str, date] | None]] = []

    async def fake_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        run_index = len(runs)
        runs.append(
            (
                recalc_from,
                recalc_to,
                set(touched_symbols),
                dict(symbol_from) if symbol_from is not None else None,
            )
        )
        if run_index == 0:
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 15),
            "recalc_to": date(2025, 3, 20),
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 1, 15),
                recalc_to=date(2025, 1, 31),
                touched_symbols={"0050"},
            )
            is None
        )
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 1, 5),
                recalc_to=date(2025, 1, 31),
                touched_symbols={"2317"},
            )
            is None
        )
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert runs == [
        (date(2025, 3, 15), date(2025, 3, 20), {"2330"}, None),
        (
            date(2025, 1, 5),
            date(2025, 1, 31),
            {"0050", "2317"},
            {"0050": date(2025, 1, 15), "2317": date(2025, 1, 5)},
        ),
    ]


def test_pending_dividend_and_trade_writes_coalesce_to_trade_symbol_and_earlier_date(
    client, db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []
    symbol_starts: list[dict[str, date] | None] = []
    concurrency_lock = threading.Lock()
    active = 0
    max_concurrent = 0

    async def fake_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        nonlocal active, max_concurrent
        with concurrency_lock:
            active += 1
            max_concurrent = max(max_concurrent, active)
            run_index = len(runs)
            runs.append((recalc_from, recalc_to, set(touched_symbols)))
            symbol_starts.append(dict(symbol_from) if symbol_from is not None else None)
        try:
            if run_index == 0:
                first_started.set()
                assert release_first.wait(timeout=5)
            return orch.ChainResult(
                state="completed",
                started_at=datetime.now(timezone.utc).isoformat(),
                finished_at=datetime.now(timezone.utc).isoformat(),
                recalc_from=recalc_from.isoformat(),
                recalc_to=recalc_to.isoformat(),
                touched_symbols=sorted(touched_symbols),
            )
        finally:
            with concurrency_lock:
                active -= 1

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 18),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        div_resp = client.post(
            "/api/portfolio/dividends",
            json={
                "symbol": "VOO",
                "market": "US",
                "amount": "45.00",
                "currency": "USD",
                "fx_rate_to_twd": "31.50",
                "ex_dividend_date": "2025-03-04T09:30:00+08:00",
                "source": "manual",
            },
        )
        trade_resp = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="0050", trade_date="2025-03-12T09:30:00+08:00"),
        )
        assert div_resp.status_code == 200, div_resp.text
        assert div_resp.headers["X-Recalc-Scheduled"] == "pending"
        assert div_resp.headers["X-Recalc-From"] == "2025-03-04"
        assert trade_resp.status_code == 200, trade_resp.text
        assert trade_resp.headers["X-Recalc-Scheduled"] == "pending"
        assert trade_resp.headers["X-Recalc-From"] == "2025-03-04"
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert max_concurrent == 1
    assert runs == [
        (date(2025, 3, 18), TODAY, {"2330"}),
        (date(2025, 3, 4), TODAY, {"0050"}),
    ]
    assert symbol_starts == [None, {"0050": date(2025, 3, 12)}]


def test_pending_tw_dividend_delete_and_later_trade_do_not_reinsert_deleted_dividend(
    client, db_session, monkeypatch
):
    reconcile_today = date(2026, 9, 12)
    monkeypatch.setattr(orch, "today_tw", lambda: reconcile_today)
    monkeypatch.setattr(portfolio_router, "SessionLocal", _session_factory(db_session))
    _seed_tw_9802_position(db_session)
    _run_step_dividends_with_fixture(
        db_session, {"9802"}, date(2026, 9, 1), reconcile_today
    )
    pending = db_session.query(portfolio_models.Dividend).one()
    assert pending.receipt_status == "pending"

    first_started = threading.Event()
    release_first = threading.Event()
    dividend_calls: list[tuple[set[str], date, date]] = []
    networth_calls: list[tuple[date, date]] = []
    real_step_dividends = orch._step_dividends

    def spy_step_dividends(session_factory, touched_symbols, recalc_from, recalc_to):
        dividend_calls.append((set(touched_symbols), recalc_from, recalc_to))
        return real_step_dividends(
            session_factory, touched_symbols, recalc_from, recalc_to
        )

    def fake_networth(_factory, recalc_from, recalc_to):
        networth_calls.append((recalc_from, recalc_to))
        if len(networth_calls) == 1:
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.StepResult("networth_backfill", "ok")

    monkeypatch.setattr(history, "_http_get", lambda *_a, **_kw: _TWT49U_FIXTURE)
    monkeypatch.setattr(
        history,
        "_http_post_form",
        lambda *_a, **_kw: {"tables": [{"data": []}]},
    )
    monkeypatch.setattr(history, "_fetch_detail_raw", lambda *_a, **_kw: (None, None))
    monkeypatch.setattr(
        orch,
        "_step_symbol_map_backfill",
        lambda _factory: orch.StepResult("symbol_map_backfill", "ok"),
    )
    monkeypatch.setattr(orch, "_step_dividends", spy_step_dividends)
    monkeypatch.setattr(orch, "_step_networth_backfill", fake_networth)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": reconcile_today,
            "recalc_to": reconcile_today,
            "touched_symbols": set(),
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        del_resp = client.delete(f"/api/portfolio/dividends/{pending.id}")
        assert del_resp.status_code == 200, del_resp.text
        assert del_resp.headers["X-Recalc-Scheduled"] == "pending"
        assert del_resp.headers["X-Recalc-From"] == "2026-09-10"

        tx_resp = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="9802", trade_date="2026-09-11T09:30:00+08:00"),
        )
        assert tx_resp.status_code == 200, tx_resp.text
        assert tx_resp.headers["X-Recalc-Scheduled"] == "pending"
        assert tx_resp.headers["X-Recalc-From"] == "2026-09-10"
        assert len(networth_calls) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    db_session.expire_all()
    assert db_session.query(portfolio_models.Dividend).count() == 0
    assert dividend_calls == [
        (set(), reconcile_today, reconcile_today),
        ({"9802"}, date(2026, 9, 11), reconcile_today),
    ]
    assert networth_calls == [
        (reconcile_today, reconcile_today),
        (date(2026, 9, 10), reconcile_today),
    ]


def test_pending_trades_of_different_symbols_and_days_reconcile_each_from_own_day(
    client, db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    dividend_calls: list[tuple[set[str], date]] = []
    networth_calls: list[tuple[date, date]] = []

    def fake_dividends(_factory, touched_symbols, recalc_from, recalc_to):
        dividend_calls.append((set(touched_symbols), recalc_from))
        if touched_symbols == {"2317"}:
            return orch.StepResult(
                name="dividend_auto_record",
                status="ok",
                detail={
                    "events_processed": 1,
                    "sources_succeeded": 1,
                    "deferred_events": [{"symbol": "2317"}],
                    "source_errors": [],
                },
            )
        if touched_symbols == {"0050"}:
            return orch.StepResult(
                name="dividend_auto_record",
                status="partial",
                detail={
                    "events_processed": 2,
                    "sources_succeeded": 1,
                    "deferred_events": [{"symbol": "0050"}],
                    "source_errors": [{"symbol": "0050", "reason": "timeout"}],
                },
                error="historical sources incomplete",
            )
        return orch.StepResult("dividend_auto_record", "ok")

    def fake_networth(_factory, recalc_from, recalc_to):
        networth_calls.append((recalc_from, recalc_to))
        if len(networth_calls) == 1:
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.StepResult("networth_backfill", "ok")

    monkeypatch.setattr(portfolio_router, "SessionLocal", _session_factory(db_session))
    monkeypatch.setattr(
        orch,
        "_step_symbol_map_backfill",
        lambda _factory: orch.StepResult("symbol_map_backfill", "ok"),
    )
    monkeypatch.setattr(orch, "_step_dividends", fake_dividends)
    monkeypatch.setattr(orch, "_step_networth_backfill", fake_networth)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 20),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        r1 = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="0050", trade_date="2025-03-12T09:30:00+08:00"),
        )
        r2 = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="2317", trade_date="2025-03-05T09:30:00+08:00"),
        )
        assert r1.status_code == 200, r1.text
        assert r2.status_code == 200, r2.text
        assert r1.headers["X-Recalc-Scheduled"] == "pending"
        assert r2.headers["X-Recalc-Scheduled"] == "pending"
        assert len(networth_calls) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert networth_calls == [
        (date(2025, 3, 20), TODAY),
        (date(2025, 3, 5), TODAY),
    ]
    assert dividend_calls == [
        ({"2330"}, date(2025, 3, 20)),
        ({"2317"}, date(2025, 3, 5)),
        ({"0050"}, date(2025, 3, 12)),
    ]
    status = orch.latest_status()
    assert status["touched_symbols"] == ["0050", "2317"]
    div_step = next(s for s in status["steps"] if s["name"] == "dividend_auto_record")
    assert div_step["status"] == "partial"
    assert div_step["error"] == "historical sources incomplete"
    assert div_step["detail"]["events_processed"] == 3
    assert div_step["detail"]["sources_succeeded"] == 2
    assert div_step["detail"]["deferred_events"] == [
        {"symbol": "2317"},
        {"symbol": "0050"},
    ]
    assert div_step["detail"]["source_errors"] == [
        {"symbol": "0050", "reason": "timeout"}
    ]


def test_pending_same_symbol_in_two_requests_uses_earlier_day(
    client, db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    dividend_calls: list[tuple[set[str], date]] = []
    networth_calls: list[tuple[date, date]] = []

    def fake_dividends(_factory, touched_symbols, recalc_from, recalc_to):
        dividend_calls.append((set(touched_symbols), recalc_from))
        return orch.StepResult("dividend_auto_record", "ok")

    def fake_networth(_factory, recalc_from, recalc_to):
        networth_calls.append((recalc_from, recalc_to))
        if len(networth_calls) == 1:
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.StepResult("networth_backfill", "ok")

    monkeypatch.setattr(portfolio_router, "SessionLocal", _session_factory(db_session))
    monkeypatch.setattr(
        orch,
        "_step_symbol_map_backfill",
        lambda _factory: orch.StepResult("symbol_map_backfill", "ok"),
    )
    monkeypatch.setattr(orch, "_step_dividends", fake_dividends)
    monkeypatch.setattr(orch, "_step_networth_backfill", fake_networth)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 20),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        r1 = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="0050", trade_date="2025-03-14T09:30:00+08:00"),
        )
        r2 = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="0050", trade_date="2025-03-06T09:30:00+08:00"),
        )
        r3 = client.post(
            "/api/portfolio/transactions",
            json=_tx_payload(symbol="0050", trade_date="2025-03-10T09:30:00+08:00"),
        )
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r3.status_code == 200
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert networth_calls == [
        (date(2025, 3, 20), TODAY),
        (date(2025, 3, 6), TODAY),
    ]
    assert dividend_calls == [
        ({"2330"}, date(2025, 3, 20)),
        ({"0050"}, date(2025, 3, 6)),
    ]


def test_dividend_step_called_once_with_four_args_when_all_symbol_starts_equal(
    db_session, monkeypatch
):
    dividend_calls: list[tuple[Any, set[str], date, date]] = []

    def fake_dividends(factory, symbols, start, end):
        dividend_calls.append((factory, set(symbols), start, end))
        return orch.StepResult("dividend_auto_record", "ok")

    monkeypatch.setattr(
        orch,
        "_step_symbol_map_backfill",
        lambda _factory: orch.StepResult("symbol_map_backfill", "ok"),
    )
    monkeypatch.setattr(orch, "_step_dividends", fake_dividends)
    monkeypatch.setattr(
        orch,
        "_step_networth_backfill",
        lambda _factory, _start, _end: orch.StepResult("networth_backfill", "ok"),
    )

    factory = _session_factory(db_session)
    asyncio.run(
        orch.run_chain(
            factory,
            recalc_from=date(2025, 3, 10),
            recalc_to=TODAY,
            touched_symbols={"0050", "2330"},
            symbol_from={"0050": date(2025, 3, 10), "2330": date(2025, 3, 10)},
        )
    )

    assert dividend_calls == [(factory, {"0050", "2330"}, date(2025, 3, 10), TODAY)]


def test_pending_request_still_runs_when_active_chain_raises(
    db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []

    async def fake_run_chain(session_factory, *, recalc_from, recalc_to, touched_symbols):
        run_index = len(runs)
        runs.append((recalc_from, recalc_to, set(touched_symbols)))
        if run_index == 0:
            first_started.set()
            assert release_first.wait(timeout=5)
            raise RuntimeError("unexpected failure outside chain steps")
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
            recalc_from=recalc_from.isoformat(),
            recalc_to=recalc_to.isoformat(),
            touched_symbols=sorted(touched_symbols),
        )

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 15),
            "recalc_to": date(2025, 3, 20),
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 3, 4),
                recalc_to=date(2025, 3, 25),
                touched_symbols={"0050"},
            )
            is None
        )
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert runs == [
        (date(2025, 3, 15), date(2025, 3, 20), {"2330"}),
        (date(2025, 3, 4), date(2025, 3, 25), {"0050"}),
    ]
    assert orch._CHAIN_RUNNING is False
    assert orch._PENDING == {}


def test_all_chains_raising_with_two_different_ends_attempts_both_and_clears_state(
    db_session, monkeypatch
):
    first_started = threading.Event()
    release_first = threading.Event()
    runs: list[tuple[date, date, set[str]]] = []

    async def failing_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        run_index = len(runs)
        runs.append((recalc_from, recalc_to, set(touched_symbols)))
        if run_index == 0:
            first_started.set()
            assert release_first.wait(timeout=5)
        raise RuntimeError(f"boom #{run_index}")

    monkeypatch.setattr(orch, "run_chain", failing_run_chain)

    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 15),
            "recalc_to": date(2025, 3, 20),
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 3, 10),
                recalc_to=date(2025, 3, 28),
                touched_symbols={"0050"},
            )
            is None
        )
        assert (
            orch.schedule_chain_sync(
                _session_factory(db_session),
                recalc_from=date(2025, 3, 2),
                recalc_to=date(2025, 3, 22),
                touched_symbols={"2317"},
            )
            is None
        )
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert runs == [
        (date(2025, 3, 15), date(2025, 3, 20), {"2330"}),
        (date(2025, 3, 2), date(2025, 3, 22), {"2317"}),
        (date(2025, 3, 10), date(2025, 3, 28), {"0050"}),
    ]
    assert orch._CHAIN_RUNNING is False
    assert orch._PENDING == {}


def test_manual_recalc_reports_pending_false_when_idle_and_true_when_running(
    client, db_session, monkeypatch
):
    db_session.add(
        portfolio_models.Transaction(
            symbol="2330",
            market="TW",
            type=portfolio_models.TransactionType.BUY,
            position_side=portfolio_models.PositionSide.LONG,
            quantity=Decimal("100"),
            price=Decimal("500"),
            currency="TWD",
            trade_date=datetime(2025, 3, 1, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
        )
    )
    db_session.commit()

    first_started = threading.Event()
    release_first = threading.Event()
    pause_next = False
    runs: list[tuple[date, date, set[str]]] = []

    async def fake_run_chain(
        session_factory, *, recalc_from, recalc_to, touched_symbols, symbol_from=None
    ):
        nonlocal pause_next
        runs.append((recalc_from, recalc_to, set(touched_symbols)))
        if pause_next:
            pause_next = False
            first_started.set()
            assert release_first.wait(timeout=5)
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    idle_resp = client.post(
        "/api/portfolio/imports/recalc",
        json={"start_date": "2025-03-01", "end_date": "2025-03-10"},
    )
    assert idle_resp.status_code == 200, idle_resp.text
    assert idle_resp.json() == {
        "recalc_scheduled": True,
        "pending": False,
        "start_date": "2025-03-01",
        "end_date": "2025-03-10",
        "touched_symbols": ["2330"],
    }

    runs.clear()
    pause_next = True
    worker = threading.Thread(
        target=orch.schedule_chain_sync,
        args=(_session_factory(db_session),),
        kwargs={
            "recalc_from": date(2025, 3, 20),
            "recalc_to": TODAY,
            "touched_symbols": {"2330"},
        },
    )
    worker.start()
    assert first_started.wait(timeout=5)

    try:
        busy_resp = client.post(
            "/api/portfolio/imports/recalc",
            json={"start_date": "2025-03-01", "end_date": "2025-03-15"},
        )
        assert busy_resp.status_code == 200, busy_resp.text
        assert busy_resp.json() == {
            "recalc_scheduled": True,
            "pending": True,
            "start_date": "2025-03-01",
            "end_date": "2025-03-15",
            "touched_symbols": ["2330"],
        }
        assert len(runs) == 1
    finally:
        release_first.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert runs == [
        (date(2025, 3, 20), TODAY, {"2330"}),
        (date(2025, 3, 1), date(2025, 3, 15), {"2330"}),
    ]


def test_schedule_chain_sync_preparation_error_clears_running_flag_for_next_chain(
    db_session, monkeypatch
):
    runs: list[tuple[date, date, set[str]]] = []

    async def fake_run_chain(session_factory, *, recalc_from, recalc_to, touched_symbols):
        runs.append((recalc_from, recalc_to, set(touched_symbols)))
        return orch.ChainResult(
            state="completed",
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
            recalc_from=recalc_from.isoformat(),
            recalc_to=recalc_to.isoformat(),
            touched_symbols=sorted(touched_symbols),
        )

    monkeypatch.setattr(orch, "run_chain", fake_run_chain)

    with pytest.raises(TypeError):
        orch.schedule_chain_sync(
            _session_factory(db_session),
            recalc_from=date(2025, 3, 10),
            recalc_to=TODAY,
            touched_symbols=123,  # type: ignore[arg-type] — non-iterable triggers preparation error
        )

    assert orch._CHAIN_RUNNING is False
    assert orch._PENDING == {}
    assert runs == []

    result = orch.schedule_chain_sync(
        _session_factory(db_session),
        recalc_from=date(2025, 3, 10),
        recalc_to=TODAY,
        touched_symbols={"2330"},
    )

    assert result is not None
    assert result.state == "completed"
    assert runs == [(date(2025, 3, 10), TODAY, {"2330"})]
    assert orch._CHAIN_RUNNING is False
    assert orch._PENDING == {}


# ---------- Scheduling failure and feature-flag behavior ----------


def test_write_succeeds_and_reports_false_when_add_task_raises(
    client, db_session, monkeypatch
):
    def boom(*args, **kwargs):
        raise RuntimeError("background queue unavailable")

    monkeypatch.setattr(BackgroundTasks, "add_task", boom)

    resp = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(symbol="2330", trade_date="2025-03-08T09:30:00+08:00"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in resp.headers
    saved = db_session.get(portfolio_models.Transaction, resp.json()["id"])
    assert saved is not None
    assert saved.symbol == "2330"


def test_write_succeeds_and_reports_false_when_request_chain_raises(
    client, db_session, monkeypatch
):
    def boom(*args, **kwargs):
        raise RuntimeError("orchestrator error")

    monkeypatch.setattr(orch, "request_chain", boom)

    resp = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(symbol="0050", trade_date="2025-03-08T09:30:00+08:00"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in resp.headers
    saved = db_session.get(portfolio_models.Transaction, resp.json()["id"])
    assert saved is not None
    assert saved.symbol == "0050"


def test_write_reports_false_when_recalc_flag_disabled(client, monkeypatch):
    monkeypatch.setenv("POST_IMPORT_RECALC_ENABLED", "false")
    calls = _capture_scheduled_chains(monkeypatch)

    resp = client.post(
        "/api/portfolio/transactions",
        json=_tx_payload(symbol="2330", trade_date="2025-03-08T09:30:00+08:00"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Recalc-Scheduled"] == "false"
    assert "X-Recalc-From" not in resp.headers
    assert calls == []
