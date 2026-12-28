"""The symbol of a Firstrade cash row: stored with a new dividend and its tax, and filled into a row the ledger
already has without one. Invented rows only."""

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

import pytest

from app.database import Base
from app.models.fx_rate import FXRate
from app.models.portfolio import BrokerCashFlow
from app.services import firstrade_import_check
from app.services.cash_flow_service import cash_flow_fingerprint
from tests.firstrade_files import buy, csv, deposit, dividend, dividend_note, import_file, post

NOW = datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc)  # Wednesday, 11:00 in New York: the 10th and 11th are held
DAY = date(2026, 3, 3)
TAX_NOTE = "TAX WITHHELD ON: " + dividend_note()
NOTHING = {"fill": 0, "differ": 0, "not_identified": 0}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(firstrade_import_check, "_now", lambda: NOW)


@pytest.fixture(autouse=True)
def rates(db_session):
    for n in range(80):
        db_session.merge(
            FXRate(currency="USD", date=date(2026, 1, 1) + timedelta(days=n), rate_to_twd=Decimal("30"), source="test")
        )
    db_session.commit()


OWN = object()  # the fingerprint the row's own fields give, as the present import stores it


def _stored(db, type_="dividend_cash", amount="10.00", note=None, *, day=DAY, symbol=None, fingerprint=OWN):
    """A cash row as an import before the column wrote it: with its fingerprint, without a symbol."""
    note = dividend_note() if note is None else note
    row = BrokerCashFlow(
        broker="FIRSTRADE", date=day, type=type_, amount=Decimal(amount), currency="USD",
        fx_rate_to_twd=Decimal("30"), note=note, symbol=symbol,
        import_fingerprint=cash_flow_fingerprint(
            broker="FIRSTRADE", date_=day, type_=type_, amount=Decimal(amount), currency="USD", note=note,
        ) if fingerprint is OWN else fingerprint,
    )
    db.add(row)
    db.commit()
    return row.id


def _stored_pair(db, **over):
    return _stored(db, **over), _stored(db, "fee", "-3.00", TAX_NOTE, **over)


def _tables(db):
    db.rollback()  # what is committed, not what a session still holds
    return {t.name: sorted(map(repr, db.execute(t.select()).all())) for t in Base.metadata.sorted_tables}


def _flows(db, *, symbol=True):
    """Every cash row, with or without its symbol, to show that nothing else of a row changed."""
    db.rollback()
    columns = [c for c in BrokerCashFlow.__table__.columns if symbol or c.name != "symbol"]
    return sorted(map(repr, db.execute(BrokerCashFlow.__table__.select().with_only_columns(*columns)).all()))


def _symbols(db):
    db.rollback()
    return {row_id: symbol for row_id, symbol in db.query(BrokerCashFlow.id, BrokerCashFlow.symbol)}


def _check(client, *lines):
    response = post(client, csv(*lines), dry_run=True)
    assert response.status_code == 200, response.text
    return response.json()["import_check"]


def _refused(response, detail="preview_changed"):
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == detail


# --- new rows -------------------------------------------------------------------------------------------------


def test_a_new_dividend_and_its_tax_are_written_with_the_symbol_of_the_file(client, db_session):
    assert _check(client, dividend(symbol=" zzzt "), deposit())["symbol_fill"] == NOTHING

    body = import_file(client, csv(dividend(symbol=" zzzt "), deposit())).json()

    assert body["created"] == 3 and body["import_check"]["symbol_fill"] == {**NOTHING, "filled": 0}
    stored = {(row.type, row.symbol) for row in db_session.query(BrokerCashFlow)}
    assert stored == {("dividend_cash", "ZZZT"), ("fee", "ZZZT"), ("deposit", None)}


@pytest.mark.parametrize("symbol", ["", "   ", "ZZ$T", "ZZZT/YYYT", "Z" * 33], ids=repr)
def test_a_dividend_without_a_plain_symbol_is_written_without_one(client, db_session, symbol):
    body = import_file(client, csv(dividend(symbol=symbol))).json()

    assert body["created"] == 2 and body["errors"] == []
    assert set(_symbols(db_session).values()) == {None}


def test_a_symbol_on_another_kind_of_row_is_not_stored(client, db_session):
    line = deposit().replace('"",', '"ZZZT",', 1)
    assert '"ZZZT"' in line

    import_file(client, csv(line))

    assert set(_symbols(db_session).values()) == {None}


# --- rows the ledger has --------------------------------------------------------------------------------------


def test_a_dry_run_counts_the_symbols_it_would_fill_and_writes_nothing(client, db_session):
    _stored_pair(db_session)
    before = _tables(db_session)

    check = _check(client, dividend())

    assert check["counts"] == {"new": 0, "duplicate": 2, "held": 0, "flagged": 0, "unsupported": 0, "error": 0}
    assert check["symbol_fill"] == {"fill": 2, "differ": 0, "not_identified": 0}
    assert _tables(db_session) == before


def test_an_import_fills_the_empty_symbols_and_changes_nothing_else(client, db_session):
    dividend_id, tax_id = _stored_pair(db_session)
    other_id = _stored(db_session, "deposit", "70.00", "INVENTED DEPOSIT")
    before, rest = _tables(db_session), _flows(db_session, symbol=False)

    body = import_file(client, csv(dividend(), deposit())).json()

    assert (body["created"], body["skipped_duplicates"], body["recalc_scheduled"]) == (0, 3, False)
    assert body["import_check"]["symbol_fill"] == {"fill": 2, "differ": 0, "not_identified": 0, "filled": 2}
    assert _symbols(db_session) == {dividend_id: "ZZZT", tax_id: "ZZZT", other_id: None}
    assert _flows(db_session, symbol=False) == rest
    after = _tables(db_session)
    assert {name for name in after if after[name] != before[name]} == {"broker_cash_flows"}
    # The file again: nothing is left to fill.
    assert _check(client, dividend(), deposit())["symbol_fill"] == NOTHING
    assert import_file(client, csv(dividend(), deposit())).json()["import_check"]["symbol_fill"]["filled"] == 0
    assert _tables(db_session) == after


def test_new_rows_and_fills_are_written_together(client, db_session):
    dividend_id = _stored(db_session)

    body = import_file(client, csv(buy(), dividend())).json()

    assert body["created"] == 2  # the trade, and the tax the ledger did not have
    assert body["import_check"]["symbol_fill"]["filled"] == 1
    assert _symbols(db_session)[dividend_id] == "ZZZT"
    assert {row.symbol for row in db_session.query(BrokerCashFlow).filter(BrokerCashFlow.type == "fee")} == {"ZZZT"}


def test_a_row_that_has_a_symbol_keeps_it_whatever_the_file_states(client, db_session):
    dividend_id, tax_id = _stored_pair(db_session, symbol="YYYT")
    before = _tables(db_session)

    check = _check(client, dividend())
    assert check["symbol_fill"] == {"fill": 0, "differ": 2, "not_identified": 0}
    body = import_file(client, csv(dividend())).json()

    assert body["import_check"]["symbol_fill"]["filled"] == 0
    assert _tables(db_session) == before


def test_a_row_with_the_symbol_of_the_file_is_neither_filled_nor_counted(client, db_session):
    _stored_pair(db_session, symbol="ZZZT")

    assert _check(client, dividend())["symbol_fill"] == NOTHING


@pytest.mark.parametrize("fingerprint", [None, "0000" + "a" * 60], ids=["no fingerprint", "another fingerprint"])
def test_a_row_that_does_not_carry_the_fingerprint_of_the_line_is_not_filled(client, db_session, fingerprint):
    """Its day, type, amount, currency and description are the file row's and no other stored row has them. That
    does not make it the line's row: an import fills a row only under the line's own fingerprint."""
    dividend_id = _stored(db_session, fingerprint=fingerprint)
    tax_id = _stored(db_session, "fee", "-3.00", TAX_NOTE)
    rest = _flows(db_session, symbol=False)

    check = _check(client, dividend())
    assert check["counts"]["duplicate"] == 2
    assert check["symbol_fill"] == {"fill": 1, "differ": 0, "not_identified": 1}
    body = import_file(client, csv(dividend())).json()

    assert body["import_check"]["symbol_fill"]["filled"] == 1
    assert _symbols(db_session) == {dividend_id: None, tax_id: "ZZZT"}
    assert _flows(db_session, symbol=False) == rest


def test_a_duplicate_known_by_day_and_amount_only_is_not_named_and_not_filled(client, db_session):
    """A dividend entered by hand under its own words is the file's row by its day and amount, no more."""
    _stored(db_session, note="entered by hand", fingerprint=None)
    before = _tables(db_session)

    check = _check(client, dividend(tax=None))
    assert check["counts"]["duplicate"] == 1
    assert check["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": 1}
    import_file(client, csv(dividend(tax=None)))

    assert _tables(db_session) == before


def test_the_second_of_two_like_lines_names_the_row_stored_under_its_place(client, db_session):
    """The second of two like dividends is stored under its place; its fields alone give the first one's
    fingerprint. With the first gone from the ledger the file's first line is new, and the stored row stays the
    second's."""
    lines = (dividend(tax=None), dividend(tax=None))
    import_file(client, csv(*lines))
    first, second = sorted(_symbols(db_session))
    db_session.query(BrokerCashFlow).filter(BrokerCashFlow.id == first).delete()
    db_session.query(BrokerCashFlow).update({BrokerCashFlow.symbol: None})
    db_session.commit()

    check = _check(client, *lines)

    assert (check["counts"]["new"], check["counts"]["duplicate"]) == (1, 1)
    assert check["symbol_fill"] == {"fill": 1, "differ": 0, "not_identified": 0}
    import_file(client, csv(*lines))
    assert set(_symbols(db_session).values()) == {"ZZZT"} and len(_symbols(db_session)) == 2


PLAIN = dividend_note(None)  # the description of a dividend that states no tax
LIKE = (dividend(tax=None, symbol="AAAT"), dividend(tax=None, symbol="BBBT"))  # alike but for the symbol


def _nothing_named(client, db, *lines, rows=2):
    before = _tables(db)
    check = _check(client, *lines)
    assert check["counts"]["duplicate"] == rows
    assert check["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": rows}
    body = import_file(client, csv(*lines)).json()
    assert body["import_check"]["symbol_fill"]["filled"] == 0
    assert _tables(db) == before


def test_like_lines_with_distinct_symbols_fill_no_row_stored_under_their_fingerprints(client, db_session):
    """Which of two equal lines comes first in an export is not known, so neither says which row is which."""
    import_file(client, csv(dividend(tax=None), dividend(tax=None)))
    db_session.query(BrokerCashFlow).update({BrokerCashFlow.symbol: None})
    db_session.commit()

    _nothing_named(client, db_session, *LIKE)


def test_like_lines_one_of_them_new_or_without_a_symbol_fill_nothing(client, db_session):
    _stored(db_session, note=PLAIN)
    before = _tables(db_session)

    for other in ("YYYT", ""):
        check = _check(client, dividend(tax=None), dividend(tax=None, symbol=other))
        assert (check["counts"]["new"], check["counts"]["duplicate"]) == (1, 1)
        assert check["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": 1}
    assert _tables(db_session) == before


def test_a_row_stored_under_the_fingerprint_with_another_description_is_not_named(client, db_session):
    """A row described `X #2` is stored under the fingerprint the second of two lines `X` gets."""
    first = _stored(db_session, note=PLAIN)
    literal = _stored(db_session, note=PLAIN + " #2")
    lines = (dividend(tax=None), dividend(tax=None))

    check = _check(client, *lines)
    assert check["counts"]["duplicate"] == 2
    assert check["symbol_fill"] == {"fill": 1, "differ": 0, "not_identified": 1}
    import_file(client, csv(*lines))

    assert _symbols(db_session) == {first: "ZZZT", literal: None}


def test_a_held_row_is_not_filled(client, db_session):
    dividend_id = _stored(db_session, day=date(2026, 3, 10))

    check = _check(client, dividend("2026/3/10"))

    assert check["counts"]["held"] == 2 and check["symbol_fill"] == NOTHING
    import_file(client, csv(dividend("2026/3/10")))
    assert _symbols(db_session)[dividend_id] is None


def test_two_like_dividends_each_fill_their_own_row(client, db_session):
    first = _stored(db_session, note=dividend_note(None))
    lines = (dividend(tax=None), dividend(tax=None))
    body = import_file(client, csv(*lines)).json()  # the first is the stored row, the second is new
    assert (body["created"], body["import_check"]["symbol_fill"]["filled"]) == (1, 1)
    assert set(_symbols(db_session).values()) == {"ZZZT"} and first in _symbols(db_session)
    db_session.query(BrokerCashFlow).update({BrokerCashFlow.symbol: None})
    db_session.commit()

    assert _check(client, *lines)["symbol_fill"]["fill"] == 2
    import_file(client, csv(*lines))

    assert set(_symbols(db_session).values()) == {"ZZZT"} and len(_symbols(db_session)) == 2


# --- several lines of the file for one stored row -------------------------------------------------------------------


def _fine(amount, symbol="AAAT", note=None):
    """A tax-free dividend of the 3rd whose amount has more decimals than the ledger keeps. Two such lines that
    differ only past the fourth decimal are not counted as alike by the parser, so both get the same fingerprint:
    the one of the row the ledger stores as 10.0000."""
    return dividend(amount=amount, tax=None, symbol=symbol, note=PLAIN if note is None else note)


@pytest.mark.parametrize(
    "lines, not_identified",
    [
        ((_fine("10.00001"), _fine("10.00002")), 2),
        ((_fine("10.00001"), _fine("10.00002", "BBBT")), 2),
        ((_fine("10.00001"), _fine("10.00002", "")), 1),  # only a line that states a symbol is counted
        ((_fine("10.00001"), _fine("10.00002"), _fine("10.00003")), 3),
        ((_fine("10.00"), _fine("9.99996")), 2),
    ],
    ids=["one symbol", "two symbols", "one without a symbol", "three lines", "one of them exact"],
)
def test_a_row_several_lines_of_the_file_point_at_is_filled_by_none_of_them(client, db_session, lines, not_identified):
    """The ledger holds one row where the file has several lines: which of them the row is cannot be said."""
    dividend_id = _stored(db_session, note=PLAIN)
    before = _tables(db_session)

    check = _check(client, *lines)
    assert check["counts"]["duplicate"] == len(lines)
    assert check["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": not_identified}
    body = import_file(client, csv(*lines)).json()

    assert body["import_check"]["symbol_fill"]["filled"] == 0
    assert _tables(db_session) == before and _symbols(db_session) == {dividend_id: None}


def test_an_import_with_such_lines_still_writes_its_new_rows(client, db_session):
    """The dry run promises no fill for the row, and the import that follows is not refused."""
    dividend_id = _stored(db_session, note=PLAIN)
    lines = (buy(), _fine("10.00001"), _fine("10.00002"))

    check = _check(client, *lines)
    assert (check["counts"]["new"], check["symbol_fill"]["fill"]) == (1, 0)
    response = post(client, csv(*lines), dry_run=False, confirmation=check["confirmation"])

    assert response.status_code == 200, response.text
    assert (response.json()["created"], response.json()["import_check"]["symbol_fill"]["filled"]) == (1, 0)
    assert _symbols(db_session) == {dividend_id: None}
    assert _check(client, *lines)["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": 2}  # and again


def test_a_row_one_line_points_at_is_filled_beside_a_row_two_lines_point_at(client, db_session):
    """Three lines for two stored rows. The second line is the second of two exactly alike and has a fingerprint
    of its own; the first and the third share one."""
    lines = (_fine("10.00"), _fine("10.00"), _fine("10.00001"))
    import_file(client, csv(*lines[:2]))
    db_session.query(BrokerCashFlow).update({BrokerCashFlow.symbol: None})
    db_session.commit()
    shared, own = sorted(_symbols(db_session))

    check = _check(client, *lines)
    assert check["counts"]["duplicate"] == 3
    assert check["symbol_fill"] == {"fill": 1, "differ": 0, "not_identified": 2}
    body = import_file(client, csv(*lines)).json()

    assert body["import_check"]["symbol_fill"]["filled"] == 1
    assert _symbols(db_session) == {shared: None, own: "AAAT"}


def test_a_description_that_ends_like_a_place_does_not_share_the_row_of_that_place(client, db_session):
    """The second of two lines `X` and a line really described `X #2` with another fine amount get one fingerprint.
    The stored second row is named by neither; the first row has one line and is filled."""
    lines = (_fine("10.00001"), _fine("10.00001"), _fine("10.00002", note=PLAIN + " #2"))
    import_file(client, csv(_fine("10.00"), _fine("10.00")))  # the same two fingerprints, stored at four decimals
    db_session.query(BrokerCashFlow).update({BrokerCashFlow.symbol: None})
    db_session.commit()
    first, second = sorted(_symbols(db_session))

    check = _check(client, *lines)
    assert check["counts"]["duplicate"] == 3
    assert check["symbol_fill"] == {"fill": 1, "differ": 0, "not_identified": 2}
    import_file(client, csv(*lines))

    assert _symbols(db_session) == {first: "AAAT", second: None}


def test_no_stored_row_is_named_by_two_fills(db_session):
    """What the import relies on, said of the check itself: one fill a row at most."""
    _stored(db_session, note=PLAIN)
    raw = csv(_fine("10.00001"), _fine("10.00002"), dividend("2026/3/4"))
    _stored(db_session, day=date(2026, 3, 4))

    fills = firstrade_import_check.check(db_session, raw, held_from=date(2026, 3, 10)).symbol_fills

    assert [fill.stored.day for fill in fills] == [date(2026, 3, 4)]
    assert len({fill.stored.row_id for fill in fills}) == len(fills)


# --- the value ------------------------------------------------------------------------------------------------


def test_the_value_names_the_symbols_to_fill(client, db_session):
    dividend_id, tax_id = _stored_pair(db_session)
    both = _check(client, dividend())

    db_session.query(BrokerCashFlow).filter(BrokerCashFlow.id == tax_id).update({BrokerCashFlow.symbol: "ZZZT"})
    db_session.commit()
    one = _check(client, dividend())

    assert both["counts"] == one["counts"]  # the outcomes are the same: two duplicates
    assert (both["symbol_fill"]["fill"], one["symbol_fill"]["fill"]) == (2, 1)
    assert both["confirmation"] != one["confirmation"]
    assert _check(client, dividend(symbol="YYYT"))["confirmation"] != one["confirmation"]


def test_a_file_with_nothing_to_fill_keeps_the_value_it_had_before_symbols_were_stored(client, db_session):
    raw = csv(buy(), deposit())
    check = post(client, raw, dry_run=True).json()["import_check"]
    rows = [[1, "new", "transaction"], [2, "new", "cash_flow"]]
    named = firstrade_import_check.check(db_session, raw, held_from=date(2026, 3, 10))

    assert check["symbol_fill"] == NOTHING
    assert [list(row[:3]) for row in _named(named)] == rows
    canonical = json.dumps([sha256(raw).hexdigest(), "2026-03-10", _named(named)], separators=(",", ":"))
    assert check["confirmation"] == sha256(canonical.encode("utf-8")).hexdigest()


def _named(checked):
    return [
        (row.row_index, row.status, row.payload["_kind"], row.fingerprint, None) for row in checked.parsed.rows
    ]


def test_a_symbol_that_arrives_after_the_dry_run_refuses_the_import_and_writes_nothing(client, db_session):
    dividend_id = _stored(db_session)
    value = _check(client, buy(), dividend())["confirmation"]
    db_session.query(BrokerCashFlow).filter(BrokerCashFlow.id == dividend_id).update({BrokerCashFlow.symbol: "YYYT"})
    db_session.commit()
    before = _tables(db_session)

    _refused(post(client, csv(buy(), dividend()), dry_run=False, confirmation=value))

    assert _tables(db_session) == before


def _change(db, row_id, **values):
    db.query(BrokerCashFlow).filter(BrokerCashFlow.id == row_id).update(values, synchronize_session=False)
    db.commit()


def _refused_with_nothing_written(client, db, value, *lines):
    before, trades = _tables(db), len(_tables(db)["transactions"])
    _refused(post(client, csv(*lines), dry_run=False, confirmation=value))
    after = _tables(db)
    assert after == before and len(after["transactions"]) == trades == 0  # the new row of the file is not there


def test_a_stored_fingerprint_that_changed_after_the_dry_run_refuses_the_import(client, db_session):
    """The row no longer carries the line's fingerprint, so nothing names it; the fills are not those the dry run
    showed."""
    dividend_id = _stored(db_session)
    check = _check(client, buy(), dividend())
    assert check["symbol_fill"]["fill"] == 1

    _change(db_session, dividend_id, import_fingerprint="0000" + "c" * 60)
    value = check["confirmation"]

    _refused_with_nothing_written(client, db_session, value, buy(), dividend())
    assert _symbols(db_session)[dividend_id] is None


@pytest.mark.parametrize(
    "changed", [{"note": "another description"}, {"amount": Decimal("11.00")}, {"date": date(2026, 3, 4)}],
    ids=["description", "amount", "day"],
)
def test_a_stored_field_that_changed_after_the_dry_run_refuses_the_import(client, db_session, changed):
    """The row keeps the fingerprint it was stored under and is no longer what the dry run showed."""
    dividend_id = _stored(db_session, note=PLAIN)
    value = _check(client, buy(), dividend(tax=None))["confirmation"]

    _change(db_session, dividend_id, **changed)

    _refused_with_nothing_written(client, db_session, value, buy(), dividend(tax=None))
    assert _symbols(db_session)[dividend_id] is None


def test_a_row_whose_fields_are_not_the_lines_is_not_named_though_it_has_the_fingerprint(client, db_session):
    dividend_id = _stored(db_session, note=PLAIN)
    _change(db_session, dividend_id, note="another description")

    check = _check(client, dividend(tax=None))

    assert check["counts"]["duplicate"] == 1
    assert check["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": 1}


def test_a_line_whose_fingerprint_a_changed_row_carries_takes_no_other_row_by_its_fields(client, db_session):
    """The row stored under the line's fingerprint was moved to another day. Another row has the line's fields:
    it is not taken in its place."""
    moved = _stored(db_session, note=PLAIN)
    older = _stored(db_session, note=PLAIN, fingerprint="0000" + "a" * 60)
    _change(db_session, moved, date=date(2026, 3, 4))

    check = _check(client, dividend(tax=None))

    assert check["counts"]["duplicate"] == 1
    assert check["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": 1}
    import_file(client, csv(dividend(tax=None)))
    assert _symbols(db_session) == {moved: None, older: None}


# --- a row moved onto the fields of another line ------------------------------------------------------------------

MARCH_3 = dividend("2026/3/3", tax=None, symbol="AAAT", note="DIV")
MARCH_4 = dividend("2026/3/4", tax=None, symbol="BBBT", note="DIV")


def _moved_to_march_4(db):
    """A row stored for the line of the 3rd, then moved by hand to the 4th: it now has the fields of the line of the
    4th, and still carries the fingerprint of its own line."""
    row_id = _stored(db, note="DIV")
    _change(db, row_id, date=date(2026, 3, 4))
    return row_id


@pytest.mark.parametrize("lines", [(MARCH_3, MARCH_4), (MARCH_4, MARCH_3)], ids=["as dated", "the other way round"])
def test_a_row_another_line_owns_is_not_given_to_the_line_whose_fields_it_has(client, db_session, lines):
    moved = _moved_to_march_4(db_session)
    before = _tables(db_session)

    check = _check(client, *lines)
    assert check["counts"]["duplicate"] == 2
    assert check["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": 2}
    body = import_file(client, csv(*lines)).json()

    assert body["import_check"]["symbol_fill"]["filled"] == 0
    assert _tables(db_session) == before and _symbols(db_session) == {moved: None}


# --- the stored row exactly as it was read ------------------------------------------------------------------------

BLANK = dividend(tax=None, note="")  # a dividend line without a description
NULL = None  # a stored description that is nothing at all, not an empty text


@pytest.mark.parametrize(
    "line, stored, changed",
    [
        (dividend(tax=None), {"note": PLAIN}, {"currency": "usd"}),
        (BLANK, {"note": ""}, {"note": None}),
        (BLANK, {"note": NULL}, {"note": ""}),
        (dividend(tax=None), {"note": PLAIN}, {"symbol": ""}),
        (dividend(tax=None), {"note": PLAIN, "symbol": " "}, {"symbol": None}),
    ],
    ids=["currency in lower case", "description to nothing", "description to empty", "symbol empty", "symbol none"],
)
def test_a_change_that_reads_the_same_after_folding_still_refuses_the_import(client, db_session, line, stored, changed):
    """The row is matched the same before and after; it is not, to the letter, the row the dry run read."""
    dividend_id = _stored(db_session, **{**stored, "note": stored["note"] or ""})
    if stored["note"] is NULL:
        _change(db_session, dividend_id, note=None)
    check = _check(client, buy(), line)
    assert check["symbol_fill"]["fill"] == 1

    _change(db_session, dividend_id, **changed)

    assert _check(client, buy(), line)["symbol_fill"]["fill"] == 1  # still the line's row, and still to fill
    assert _check(client, buy(), line)["confirmation"] != check["confirmation"]
    _refused_with_nothing_written(client, db_session, check["confirmation"], buy(), line)

    # The refusal is for the changed row only: a new dry run names the row as it is now, and its import fills it.
    body = import_file(client, csv(buy(), line)).json()
    assert (body["created"], body["import_check"]["symbol_fill"]["filled"]) == (1, 1)
    assert _symbols(db_session)[dividend_id] == "ZZZT"


def test_the_value_names_the_stored_row_itself(client, db_session):
    """The same fingerprint and the same fields under another id are another row."""
    dividend_id = _stored(db_session)
    values = {_check(client, dividend())["confirmation"]}
    for other in (dividend_id + 10, dividend_id + 20):
        _change(db_session, dividend_id, id=other)
        dividend_id = other
        check = _check(client, dividend())
        assert check["symbol_fill"]["fill"] == 1
        values.add(check["confirmation"])

    assert len(values) == 3


@pytest.mark.parametrize(
    "changed",
    [
        {"symbol": "YYYT"}, {"note": "another description"}, {"amount": Decimal("11.00")},
        {"date": date(2026, 3, 4)}, {"type": "interest"}, {"currency": "EUR"}, {"currency": "usd"},
        {"note": None}, {"import_fingerprint": "0000" + "c" * 60}, {"import_fingerprint": None},
    ],
    ids=lambda changed: f"{next(iter(changed))} {next(iter(changed.values()))}"[:24],
)
def test_the_statement_itself_fills_only_the_row_the_check_read(client, db_session, monkeypatch, changed):
    """Between the check under the lock and the statement nothing can change the row; this stands for the
    statement finding it changed all the same. Whatever of the row is not as read refuses the whole import."""
    dividend_id = _stored(db_session)
    before = _tables(db_session)
    fill_symbols = firstrade_import_check._fill_symbols

    def changed_first(db, fills):
        db.query(BrokerCashFlow).filter(BrokerCashFlow.id == dividend_id).update(changed, synchronize_session=False)
        fill_symbols(db, fills)

    monkeypatch.setattr(firstrade_import_check, "_fill_symbols", changed_first)

    _refused(import_file(client, csv(buy(), dividend())))

    assert _tables(db_session) == before


def test_a_crash_after_the_fill_leaves_nothing_behind(client, db_session, monkeypatch):
    _stored(db_session)
    before = _tables(db_session)

    def crash(*_args):
        raise RuntimeError("after the fill")

    monkeypatch.setattr(firstrade_import_check.portfolio_snapshot_service, "refresh_cash_of_existing_rows", crash)

    with pytest.raises(RuntimeError):
        import_file(client, csv(buy(), dividend()))

    assert _tables(db_session) == before
