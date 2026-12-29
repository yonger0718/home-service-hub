"""Unit tests for ``fx_rate_to_twd``, ``amount_twd`` and ``broker_currency`` on ``GET /api/portfolio/dividends``
match lines and broker-only lines. Invented rows only."""

from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.models import portfolio as models
from app.routers import portfolio as portfolio_router
from app.services import dividend_match_service, portfolio_service

D = Decimal
BASE = "/api/portfolio"
EX = date(2026, 4, 10)
PAID = date(2026, 4, 14)
TODAY = date(2026, 4, 25)


class _FrozenDate(date):
    @classmethod
    def today(cls) -> date:
        return TODAY


@pytest.fixture(autouse=True)
def _freeze_today(monkeypatch):
    monkeypatch.setattr(portfolio_router, "date_type", _FrozenDate)
    monkeypatch.setattr(portfolio_service, "date_type", _FrozenDate)
    with patch("app.services.portfolio_service.get_stock_quotes", return_value={}):
        yield


def _utc(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _buy(db, *, symbol="ZZA", market="US", broker="FIRSTRADE", currency="USD", fx="30"):
    db.add(models.Transaction(
        symbol=symbol,
        market=market,
        name=f"Invented {symbol}",
        type=models.TransactionType.BUY,
        position_side=models.PositionSide.LONG,
        quantity=D("10"),
        price=D("20.00"),
        currency=currency,
        fx_rate_to_twd=D(fx),
        fee=D("0"),
        tax=D("0"),
        trade_date=_utc(date(2026, 1, 15)),
        broker=broker,
    ))
    db.commit()


def _estimate(db, *, symbol="ZZA", market="US", amount="100.00", currency="USD", ex=EX, fx="30"):
    row = models.Dividend(
        symbol=symbol,
        market=market,
        amount=D(amount),
        currency=currency,
        fx_rate_to_twd=D(fx) if fx is not None else None,
        ex_dividend_date=_utc(ex),
        received_date=_utc(ex),
        fee=D("0"),
        tax=D("0"),
        source="yfinance",
        quantity_at_record_date=D("10"),
    )
    db.add(row)
    db.commit()
    return row


def _cash_div(db, amount, *, symbol="ZZA", broker="FIRSTRADE", currency="USD", day=PAID, fx="32", note=None, tax=None):
    note_text = note if note is not None else f"{symbol} INVENTED CASH DIV"
    rate = D(fx) if fx is not None else None
    rows = [models.BrokerCashFlow(
        broker=broker,
        date=day,
        type="dividend_cash",
        amount=D(amount),
        currency=currency,
        fx_rate_to_twd=rate,
        note=note_text,
        symbol=symbol,
    )]
    if tax is not None:
        rows.append(models.BrokerCashFlow(
            broker=broker,
            date=day,
            type="fee",
            amount=-D(tax),
            currency=currency,
            fx_rate_to_twd=rate,
            note=f"TAX WITHHELD ON: {note_text}",
            symbol=symbol,
        ))
    db.add_all(rows)
    db.commit()
    return rows[0]


def _get_dividends(client):
    response = client.get(f"{BASE}/dividends", params={"limit": 100})
    assert response.status_code == 200, response.text
    return response.json()


def test_usd_pair_with_brokers_rate_carries_fx_amount_twd_and_broker_currency(client, db_session):
    _buy(db_session, symbol="ZZA")
    _estimate(db_session, symbol="ZZA", amount="100.00", fx="30")
    _cash_div(db_session, "100.00", symbol="ZZA", fx="32", tax="30.00")

    body = _get_dividends(client)

    line = body["items"][0]["match_lines"][0]
    assert line["state"] == "matched"
    assert line["counted"] is True
    assert line["rate_source"] == "broker"
    assert line["currency"] == "USD"
    assert line["broker_currency"] == "USD"
    assert D(line["fx_rate_to_twd"]) == D("32")
    assert D(line["net"]) == D("70.00")
    assert D(line["amount"]) == D("70.00")
    assert line["amount_twd"] == "2240.00"


def test_pair_counting_at_estimates_rate_carries_estimates_fx_and_amount_twd(client, db_session):
    _buy(db_session, symbol="ZZB")
    _estimate(db_session, symbol="ZZB", amount="10.00", fx="30.50")
    _cash_div(db_session, "10.00", symbol="ZZB", fx=None, tax="3.00")

    body = _get_dividends(client)

    line = body["items"][0]["match_lines"][0]
    assert line["state"] == "matched"
    assert line["counted"] is True
    assert line["rate_source"] == "estimate"
    assert line["currency"] == "USD"
    assert line["broker_currency"] == "USD"
    assert D(line["fx_rate_to_twd"]) == D("30.50")
    assert D(line["amount"]) == D("7.00")
    assert line["amount_twd"] == "213.50"


def test_gbp_pence_estimate_matched_by_gbp_row_keeps_currency_and_sets_broker_currency_and_twd(client, db_session):
    _buy(db_session, symbol="ZZC", market="LSE", broker="IB", currency="GBp", fx="0.40")
    _estimate(db_session, symbol="ZZC", market="LSE", amount="1250.00", currency="GBp", fx="40")
    _cash_div(db_session, "12.48", symbol="ZZC", broker="IB", currency="GBP", fx="41", tax=None)

    body = _get_dividends(client)

    line = body["items"][0]["match_lines"][0]
    assert line["state"] == "matched"
    assert line["counted"] is True
    assert line["currency"] == "GBp"
    assert line["broker_currency"] == "GBP"
    assert D(line["net"]) == D("12.48")
    assert D(line["amount"]) == D("1248.00")
    assert D(line["fx_rate_to_twd"]) == D("41")
    # 12.48 GBP * 41 TWD/GBP = 511.68 TWD
    assert line["amount_twd"] == "511.68"


def test_line_without_a_rate_returns_null_amount_twd_and_fx_rate_and_is_not_counted(client, db_session):
    _buy(db_session, symbol="ZZD")
    _estimate(db_session, symbol="ZZD", amount="10.00", fx=None)
    _cash_div(db_session, "5.00", symbol="ZZE", fx=None)

    body = _get_dividends(client)

    share_line = body["items"][0]["match_lines"][0]
    assert share_line["state"] == "estimated"
    assert share_line["counted"] is False
    assert share_line["rate_source"] == "none"
    assert share_line["fx_rate_to_twd"] is None
    assert share_line["amount_twd"] is None
    assert share_line["broker_currency"] is None

    broker_line = body["broker_only_lines"][0]
    assert broker_line["state"] == "received_no_estimate"
    assert broker_line["counted"] is False
    assert broker_line["rate_source"] == "none"
    assert broker_line["fx_rate_to_twd"] is None
    assert broker_line["amount_twd"] is None
    assert broker_line["broker_currency"] == "USD"


def test_counted_loose_tax_line_has_negative_amount_and_amount_twd_and_broker_currency(client, db_session):
    _buy(db_session, symbol="ZZF")
    _cash_div(db_session, "10.00", symbol="ZZF", fx="31", note="ZZF INVENTED CASH DIV")
    _cash_div(db_session, "10.00", symbol="ZZF", fx="31", note="ZZF INVENTED CASH DIV")
    db_session.add(models.BrokerCashFlow(
        broker="FIRSTRADE",
        date=PAID,
        type="fee",
        amount=D("-3.00"),
        currency="USD",
        fx_rate_to_twd=D("31"),
        note="TAX WITHHELD ON: ZZF INVENTED CASH DIV",
        symbol="ZZF",
    ))
    db_session.commit()

    body = _get_dividends(client)

    tax_lines = [line for line in body["broker_only_lines"] if line["state"] == "tax_without_dividend"]
    assert len(tax_lines) == 1
    tax_line = tax_lines[0]
    assert tax_line["reason"] == "several_dividend_rows"
    assert tax_line["counted"] is True
    assert tax_line["currency"] == "USD"
    assert tax_line["broker_currency"] == "USD"
    assert D(tax_line["fx_rate_to_twd"]) == D("31")
    assert D(tax_line["amount"]) == D("-3.00")
    assert tax_line["amount_twd"] == "-93.00"
    assert tax_line["gross"] is None
    assert tax_line["net"] is None
    assert D(tax_line["tax"]) == D("3.00")


def test_sum_of_amount_twd_over_counted_lines_equals_existing_totals(client, db_session):
    # Mix of USD matched (broker rate), USD matched (estimate rate), GBp/GBP matched,
    # waiting estimate, counted loose tax, uncounted no-rate row and uncounted no-symbol row.
    _buy(db_session, symbol="ZZA", broker="FIRSTRADE")
    _buy(db_session, symbol="ZZB", broker="FIRSTRADE")
    _buy(db_session, symbol="ZZC", market="LSE", broker="IB", currency="GBp", fx="0.40")
    _buy(db_session, symbol="ZZD", broker="SCHWAB")
    _buy(db_session, symbol="ZZF", broker="FIRSTRADE")

    _estimate(db_session, symbol="ZZA", amount="100.00", fx="30")
    _cash_div(db_session, "100.00", symbol="ZZA", fx="32", tax="30.00")  # +2240.00

    _estimate(db_session, symbol="ZZB", amount="10.00", fx="30.50")
    _cash_div(db_session, "10.00", symbol="ZZB", fx=None, tax="3.00")  # +213.50 (estimate rate)

    _estimate(db_session, symbol="ZZC", market="LSE", amount="1250.00", currency="GBp", fx="40")
    _cash_div(db_session, "12.48", symbol="ZZC", broker="IB", currency="GBP", fx="41", tax=None)  # +511.68

    _estimate(db_session, symbol="ZZD", amount="12.00", fx="30")  # +360.00 (estimated)

    # Counted loose tax beside two like rows: +310 +310 -93 = +527.00
    _cash_div(db_session, "10.00", symbol="ZZF", fx="31", note="ZZF INVENTED CASH DIV")
    _cash_div(db_session, "10.00", symbol="ZZF", fx="31", note="ZZF INVENTED CASH DIV")
    db_session.add(models.BrokerCashFlow(
        broker="FIRSTRADE",
        date=PAID,
        type="fee",
        amount=D("-3.00"),
        currency="USD",
        fx_rate_to_twd=D("31"),
        note="TAX WITHHELD ON: ZZF INVENTED CASH DIV",
        symbol="ZZF",
    ))
    # Uncounted rows (no rate; no symbol): must contribute 0
    _cash_div(db_session, "5.00", symbol="ZZG", fx=None)
    _cash_div(db_session, "4.00", symbol=None, fx="31")
    db_session.commit()

    body = _get_dividends(client)
    all_lines = [line for item in body["items"] for line in item["match_lines"]] + body["broker_only_lines"]
    counted_api_sum = sum((D(line["amount_twd"]) for line in all_lines if line["counted"]), D("0"))

    service_sum = sum(
        (dividend_match_service.twd(line) for line in dividend_match_service.counted_until(db_session, TODAY)),
        D("0"),
    )
    summary_total = portfolio_service.get_portfolio_summary(db_session).total_dividends

    assert counted_api_sum == D("3852.18")
    assert counted_api_sum == service_sum
    assert counted_api_sum == summary_total
