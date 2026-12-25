"""A dry run of ``POST /imports/csv`` writes nothing and asks nobody; row errors carry a code. Invented rows only."""

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

import pytest

from app.database import Base
from app.models.fx_rate import FXRate
from app.services import import_service
from app.services.quotes.fx_rate_service import RefreshResult

HEADER = '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
BUY = '"2026/2/3","買進","4","Zeta Test Corp","ZZZT","現金","11.00","-44.00"'
DEPOSIT = '"2026/2/4","存款","0","INVENTED DEPOSIT","","現金","0.00","70.00"'


@pytest.fixture(autouse=True)
def rate_calls(monkeypatch):
    calls = []

    def fetch(db, period):
        calls.append(period)
        return RefreshResult(ok_count=0, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fetch)
    return calls


def _post(client, *lines, dry_run=True):
    raw = (HEADER + "\n".join(lines) + "\n").encode()
    response = client.post(
        "/api/portfolio/imports/csv", params={"dry_run": str(dry_run).lower()},
        files={"file": ("x.csv", BytesIO(raw), "text/csv")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _tables(db):
    return {t.name: sorted(map(repr, db.execute(t.select()).all())) for t in Base.metadata.sorted_tables}


def _rate(db, day):
    db.add(FXRate(currency="USD", date=day, rate_to_twd=Decimal("30"), source="test"))
    db.commit()


def test_a_missing_rate_in_a_dry_run_is_pending_and_nothing_is_written_or_fetched(client, db_session, rate_calls):
    _rate(db_session, date(2026, 2, 3) - timedelta(days=8))  # one day too old to be used
    before = _tables(db_session)

    body = _post(client, BUY, DEPOSIT)

    assert [(row["status"], row["fx_pending"]) for row in body["rows"]] == [("new", True), ("new", True)]
    assert body["errors"] == []
    assert rate_calls == []
    assert _tables(db_session) == before


def test_a_row_with_a_stored_rate_is_not_pending(client, db_session):
    _rate(db_session, date(2026, 2, 1))
    assert [(r["status"], r["fx_pending"]) for r in _post(client, BUY)["rows"]] == [("new", False)]


def test_an_import_still_fetches_and_reports_the_missing_rate_with_its_code(client, rate_calls):
    body = _post(client, BUY, dry_run=False)

    assert len(rate_calls) == 1
    assert [(e["row_index"], e["code"]) for e in body["errors"]] == [(1, "fx_missing")]
    assert body["errors"][0]["message"] == body["errors"][0]["reason"] == "missing FX rate for 2026-02-03 USD"


def test_a_reshaped_fill_carries_its_code(client, db_session):
    _rate(db_session, date(2026, 2, 3))
    half = '"2026/2/3","買進","2","Zeta Test Corp","ZZZT","現金","11.00","-22.00"'
    assert _post(client, half, half, dry_run=False)["created"] == 2

    errors = _post(client, BUY)["errors"]
    assert [e["code"] for e in errors] == ["reshaped_fill"]
    assert "compare by hand" in errors[0]["message"]


def test_unsupported_and_unreadable_rows_carry_their_codes(client):
    unsupported = '"2026/2/3","其他","0","INVENTED CATEGORY","","現金","0.00","-3.00"'
    unreadable = '"2026/2/3","買進","four","Zeta Test Corp","ZZZT","現金","11.00","-44.00"'

    errors = _post(client, unsupported, unreadable)["errors"]
    assert [(e["row_index"], e["code"]) for e in errors] == [(1, "unsupported_row"), (2, "parse_error")]
    assert "INVENTED CATEGORY" in errors[0]["message"]


def test_a_dry_run_counts_a_cash_row_repeated_in_the_file_as_the_import_does(client, db_session):
    _rate(db_session, date(2026, 2, 4))
    dry = _post(client, DEPOSIT, DEPOSIT)
    written = _post(client, DEPOSIT, DEPOSIT, dry_run=False)
    assert [r["status"] for r in dry["rows"]] == [r["status"] for r in written["rows"]] == ["new", "duplicate"]
