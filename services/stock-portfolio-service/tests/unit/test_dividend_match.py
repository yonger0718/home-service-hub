"""Pairing broker dividend rows with estimated dividends: the one rule every reader uses. Invented rows only."""

import random
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.services import dividend_match_service as dm
from app.services.dividend_match_service import CashRow, Estimate, Trade

D = Decimal
EX = date(2031, 3, 3)
AS_OF = date(2031, 3, 20)


def estimate(id_=1, symbol="ZZZT", ex=EX, amount="10.00", *, market="US", currency="USD", fx="30", **more):
    amount = D(amount)
    values = dict(
        id=id_, symbol=symbol, market=market, ex_date=ex, amount=amount, gross=amount, currency=currency,
        fx_rate_to_twd=D(fx) if fx is not None else None, count_day=ex,
    )
    return Estimate(**{**values, **more})


def trade(broker="FIRSTRADE", symbol="ZZZT", day=date(2030, 1, 7), quantity="10", market="US"):
    return Trade(broker=broker, symbol=symbol, market=market, day=day, quantity=D(quantity))


def paid(id_, day, amount, *, broker="FIRSTRADE", symbol="ZZZT", currency="USD", fx="31", note="ZZZT INVENTED CASH DIV"):
    return CashRow(
        id=id_, broker=broker, day=day, type="dividend_cash", amount=D(amount), currency=currency,
        fx_rate_to_twd=D(fx) if fx is not None else None, note=note, symbol=symbol,
    )


def tax(id_, day, amount, *, broker="FIRSTRADE", symbol="ZZZT", currency="USD", note=None, of="ZZZT INVENTED CASH DIV"):
    return CashRow(
        id=id_, broker=broker, day=day, type="fee", amount=-D(amount), currency=currency, fx_rate_to_twd=D("31"),
        note=note if note is not None else f"TAX WITHHELD ON: {of}", symbol=symbol,
    )


def match(estimates=(), trades=(), rows=(), as_of=AS_OF):
    return dm.match(estimates, trades, rows, as_of=as_of)


def only(lines):
    assert len(lines) == 1, lines
    return lines[0]


def test_one_row_within_the_tolerance_replaces_the_estimate_with_the_brokers_net():
    line = only(match([estimate()], [trade()], [paid(7, EX + timedelta(days=4), "10.01"), tax(8, EX + timedelta(days=4), "3.00")]))

    assert (line.state, line.reason, line.counted) == (dm.MATCHED, None, True)
    assert (line.dividend_id, line.cash_flow_id, line.tax_row_ids) == (1, 7, (8,))
    assert (line.estimate, line.gross, line.tax, line.net, line.amount) == (D("10.00"), D("10.01"), D("3.00"), D("7.01"), D("7.01"))
    # It counts on the broker's day at the broker's rate, not on the ex-date.
    assert (line.day, line.paid_date, line.ex_date, line.fx_rate_to_twd) == (EX + timedelta(days=4), EX + timedelta(days=4), EX, D("31"))
    assert dm.twd(line) == D("217.31")


def test_a_share_no_row_stands_against_counts_as_the_estimate_before_tax():
    line = only(match([estimate()], [trade()]))

    assert (line.state, line.counted, line.amount, line.day, line.fx_rate_to_twd) == (dm.ESTIMATED, True, D("10.00"), EX, D("30"))
    assert (line.cash_flow_id, line.gross, line.tax, line.net) == (None, None, None, None)


@pytest.mark.parametrize(
    "broker, as_of, payment_date, state",
    [
        ("FIRSTRADE", EX + timedelta(days=60), None, dm.ESTIMATED),  # the last day a row could still pair
        ("FIRSTRADE", EX + timedelta(days=61), None, dm.OVERDUE),
        ("IB", EX + timedelta(days=61), None, dm.OVERDUE),
        ("FIRSTRADE", EX + timedelta(days=9), EX + timedelta(days=9), dm.ESTIMATED),  # on the stated pay day
        ("FIRSTRADE", EX + timedelta(days=10), EX + timedelta(days=9), dm.OVERDUE),
        ("SCHWAB", EX + timedelta(days=400), None, dm.ESTIMATED),  # its imports book no dividend rows
        (None, EX + timedelta(days=400), None, dm.ESTIMATED),
    ],
)
def test_an_estimate_is_overdue_once_its_broker_row_is_late(broker, as_of, payment_date, state):
    line = only(match([estimate(payment_date=payment_date)], [trade(broker=broker)], as_of=as_of))

    # Late or not, the estimate is what counts: only the state differs.
    assert (line.state, line.counted, line.amount) == (state, True, D("10.00"))


def test_a_broker_row_with_no_estimate_counts_as_received():
    line = only(match([], [trade()], [paid(7, EX, "4.20"), tax(8, EX, "1.26")]))

    assert (line.state, line.counted, line.dividend_id, line.estimate) == (dm.RECEIVED, True, None, None)
    assert (line.amount, line.market, line.day) == (D("2.94"), "US", EX)


def test_when_the_estimate_arrives_later_the_received_row_becomes_the_match_with_the_same_amount():
    rows = [paid(7, EX + timedelta(days=2), "4.20"), tax(8, EX + timedelta(days=2), "1.26")]

    before = only(match([], [trade()], rows))
    after = only(match([estimate(amount="4.21")], [trade()], rows))

    assert (before.state, after.state) == (dm.RECEIVED, dm.MATCHED)
    assert (before.amount, before.day, dm.twd(before)) == (after.amount, after.day, dm.twd(after))


@pytest.mark.parametrize(
    "days, state",
    [(0, dm.MATCHED), (60, dm.MATCHED), (61, dm.RECEIVED), (-1, dm.RECEIVED)],
)
def test_a_row_belongs_to_an_ex_date_on_or_before_its_day_and_at_most_sixty_days_back(days, state):
    lines = match([estimate()], [trade()], [paid(7, EX + timedelta(days=days), "10.00")], as_of=EX + timedelta(days=30))

    by_row = {line.cash_flow_id: line for line in lines}
    assert by_row[7].state == state
    if state == dm.RECEIVED:  # the share stands by itself, and both count
        assert [(line.state, line.counted) for line in lines if line.cash_flow_id is None] == [(dm.ESTIMATED, True)]


def test_a_row_goes_to_the_latest_ex_date_before_it():
    january, february = date(2031, 1, 2), date(2031, 2, 3)
    lines = match(
        [estimate(1, ex=january, amount="5.00"), estimate(2, ex=february, amount="5.00")],
        [trade()],
        [paid(7, date(2031, 2, 6), "5.00")],
        as_of=date(2031, 2, 10),
    )

    assert [(line.dividend_id, line.state, line.cash_flow_id) for line in lines] == [
        (1, dm.ESTIMATED, None),
        (2, dm.MATCHED, 7),
    ]


@pytest.mark.parametrize(
    "share, gross, passes",
    [
        ("0.50", "0.52", True),  # two cents on a small amount
        ("0.50", "0.53", False),
        ("100.00", "102.00", True),  # two per cent of the share
        ("100.00", "98.00", True),
        ("100.00", "102.01", False),
        ("100.00", "97.99", False),
    ],
)
def test_the_tolerance_is_two_cents_or_two_per_cent_of_the_share(share, gross, passes):
    lines = match([estimate(amount=share)], [trade()], [paid(7, EX + timedelta(days=1), gross)])

    if passes:
        assert only(lines).state == dm.MATCHED
        return
    share_line, row_line = sorted(lines, key=lambda line: line.cash_flow_id or 0)
    # Nothing is chosen: the broker's money counts, the estimate does not, and both say why.
    assert (share_line.state, share_line.reason, share_line.counted) == (dm.AMBIGUOUS, dm.AMOUNT_MISMATCH, False)
    assert (row_line.state, row_line.reason, row_line.counted) == (dm.AMBIGUOUS, dm.AMOUNT_MISMATCH, True)
    assert (row_line.dividend_id, row_line.estimate, row_line.amount) == (1, None, D(gross))


def test_two_rows_within_the_tolerance_are_not_chosen_between():
    rows = [paid(7, EX + timedelta(days=1), "10.00"), paid(9, EX + timedelta(days=2), "10.01"), tax(10, EX + timedelta(days=2), "3.00")]

    lines = match([estimate()], [trade()], rows)

    assert [(line.state, line.reason, line.counted, line.cash_flow_id, line.amount) for line in lines] == [
        (dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, False, None, D("10.00")),
        (dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, True, 7, D("10.00")),
        (dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, True, 9, D("7.01")),
    ]


def test_one_row_within_the_tolerance_is_the_match_and_another_under_the_same_ex_date_is_received():
    rows = [paid(7, EX + timedelta(days=1), "2.50", note="ZZZT INVENTED SPECIAL DIV"), paid(9, EX + timedelta(days=2), "10.00")]

    lines = match([estimate()], [trade()], rows)

    assert [(line.state, line.cash_flow_id, line.dividend_id, line.counted) for line in lines] == [
        (dm.RECEIVED, 7, None, True),
        (dm.MATCHED, 9, 1, True),
    ]


def test_two_estimates_of_one_symbol_and_day_take_no_row():
    lines = match([estimate(1), estimate(2)], [trade()], [paid(7, EX + timedelta(days=1), "10.00")])

    assert [(line.state, line.reason, line.counted, line.dividend_id, line.cash_flow_id) for line in lines] == [
        (dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, False, 1, None),
        (dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, False, 2, None),
        (dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, True, None, 7),
    ]


@pytest.mark.parametrize("symbol", [None, "", "   "])
def test_a_row_without_a_symbol_is_paired_with_nothing_and_counted_nowhere(symbol):
    # Its amount and day fit the estimate exactly: that is not enough to pair it.
    lines = match([estimate()], [trade()], [paid(7, EX + timedelta(days=1), "10.00", symbol=symbol)])

    assert [(line.state, line.counted, line.dividend_id, line.cash_flow_id, line.symbol) for line in lines] == [
        (dm.ESTIMATED, True, 1, None, "ZZZT"),
        (dm.NO_SYMBOL, False, None, 7, None),
    ]


def test_a_row_only_looks_at_estimates_of_its_own_symbol_and_broker():
    lines = match(
        [estimate(1, "ZZZT"), estimate(2, "YYYT")],
        [trade(), trade(symbol="YYYT"), trade(broker="IB", symbol="AAAT")],
        [paid(7, EX + timedelta(days=1), "10.00", symbol="yyyt "), paid(9, EX + timedelta(days=1), "10.00", broker="IB", symbol="ZZZT")],
    )

    assert sorted((line.symbol, line.broker, line.state, line.dividend_id, line.cash_flow_id) for line in lines) == [
        ("YYYT", "FIRSTRADE", dm.MATCHED, 2, 7),
        ("ZZZT", "FIRSTRADE", dm.ESTIMATED, 1, None),
        ("ZZZT", "IB", dm.RECEIVED, None, 9),
    ]


def test_an_estimate_is_cut_by_the_quantity_each_broker_held_before_the_ex_date():
    trades = [
        trade("FIRSTRADE", quantity="3"),
        trade("SCHWAB", quantity="5"),
        trade("SCHWAB", quantity="-2", day=EX - timedelta(days=1)),
        trade("IB", quantity="9", day=EX),  # bought on the ex-date: no entitlement
        trade("FOREIGN_MANUAL", quantity="4"),
        trade("FOREIGN_MANUAL", quantity="-4", day=EX - timedelta(days=30)),  # sold out before it
    ]
    rows = [paid(7, EX + timedelta(days=3), "5.00"), tax(8, EX + timedelta(days=3), "1.50")]

    lines = match([estimate(amount="10.0001")], trades, rows)

    assert [(line.broker, line.state, line.estimate, line.amount, line.day) for line in lines] == [
        # Brokers in name order; the last one takes what rounding leaves.
        ("SCHWAB", dm.ESTIMATED, D("5.0000"), D("5.0000"), EX),
        ("FIRSTRADE", dm.MATCHED, D("5.0001"), D("3.50"), EX + timedelta(days=3)),
    ]
    assert sum(line.estimate for line in lines) == D("10.0001")


def test_two_brokers_share_an_estimate_two_to_one():
    lines = match([estimate(amount="30.00")], [trade("FIRSTRADE", quantity="2"), trade("SCHWAB", quantity="1")])

    assert [(line.broker, line.estimate) for line in lines] == [("FIRSTRADE", D("20.0000")), ("SCHWAB", D("10.0000"))]


def test_an_estimate_nobody_held_is_one_share_of_no_broker():
    line = only(match([estimate()], [trade(day=EX + timedelta(days=5))], as_of=EX + timedelta(days=400)))

    assert (line.broker, line.state, line.amount) == (None, dm.ESTIMATED, D("10.00"))


def test_tax_rows_lower_the_dividend_row_they_were_withheld_on():
    day = EX + timedelta(days=1)
    rows = [
        paid(7, day, "10.00", note="ZZZT FIRST INVENTED DIV"),
        paid(9, day, "4.00", note="ZZZT SECOND INVENTED DIV"),
        tax(10, day, "1.20", of="ZZZT SECOND INVENTED DIV"),
        tax(11, day, "3.00", of="ZZZT FIRST INVENTED DIV"),
        tax(12, day, "0.10", of="ZZZT FIRST INVENTED DIV"),
    ]

    lines = match([], [trade()], rows)

    assert [(line.cash_flow_id, line.gross, line.tax, line.net, line.tax_row_ids) for line in lines] == [
        (7, D("10.00"), D("3.10"), D("6.90"), (11, 12)),
        (9, D("4.00"), D("1.20"), D("2.80"), (10,)),
    ]


@pytest.mark.parametrize(
    "note, is_tax",
    [
        ("ZZZT(0000INVENTED) CASH DIVIDEND USD 0.10 PER SHARE - US TAX", True),
        ("TAX WITHHELD ON: ZZZT INVENTED CASH DIV", True),
        ("ZZZT INVENTED ADR FEE", False),
        ("ZZZT INVENTED TAXABLE ACCOUNT FEE", False),
        (None, False),
    ],
)
def test_only_a_fee_whose_description_says_tax_is_tax(note, is_tax):
    day = EX + timedelta(days=1)
    line = only(match([], [trade()], [paid(7, day, "10.00"), tax(8, day, "1.50", note=note or "")]))

    assert (line.tax, line.net, line.tax_row_ids) == ((D("1.50"), D("8.50"), (8,)) if is_tax else (D("0"), D("10.00"), ()))


def test_a_tax_row_no_single_dividend_row_answers_for_is_listed_and_counted_nowhere():
    day = EX + timedelta(days=1)
    rows = [
        paid(7, day, "10.00"),
        paid(9, day, "10.00"),  # the same description twice: the tax rows cannot be told apart
        tax(10, day, "3.00"),
        tax(11, day + timedelta(days=1), "3.00"),  # another day than any dividend row
        tax(12, day, "1.00", symbol="YYYT"),  # no dividend row of that symbol
        tax(13, day, "2.00", symbol=None),  # no symbol: not looked at
    ]

    lines = match([], [trade()], rows)

    assert [(line.cash_flow_id, line.state, line.counted, line.tax) for line in lines if line.state == dm.TAX_ONLY] == [
        (12, dm.TAX_ONLY, False, D("1.00")),  # lines are in day, symbol, broker order
        (10, dm.TAX_ONLY, False, D("3.00")),
        (11, dm.TAX_ONLY, False, D("3.00")),
    ]
    assert [(line.cash_flow_id, line.tax) for line in lines if line.state != dm.TAX_ONLY] == [(7, D("0")), (9, D("0"))]


def test_a_pence_estimate_pairs_with_a_row_in_pounds_and_stays_in_pence():
    lines = match(
        [estimate(market="LSE", currency="GBp", amount="1250.00", fx="40")],
        [trade("IB", market="LSE")],
        [paid(7, EX + timedelta(days=2), "12.48", broker="IB", currency="GBP", fx="41")],
    )

    line = only(lines)
    assert (line.state, line.currency, line.amount, line.gross, line.estimate) == (dm.MATCHED, "GBp", D("1248.00"), D("12.48"), D("1250.00"))
    assert dm.twd(line) == D("511.68")


def test_a_row_in_another_currency_than_the_estimate_is_not_compared():
    lines = match([estimate()], [trade()], [paid(7, EX + timedelta(days=2), "10.00", currency="GBP")])

    assert [(line.state, line.reason, line.counted) for line in lines] == [
        (dm.AMBIGUOUS, dm.CURRENCY_MISMATCH, False),
        (dm.AMBIGUOUS, dm.CURRENCY_MISMATCH, True),
    ]


def test_a_confirmed_estimate_counts_on_its_receipt_day_but_pairs_by_its_ex_date():
    confirmed = estimate(count_day=EX + timedelta(days=12))

    assert only(match([confirmed], [trade()])).day == EX + timedelta(days=12)
    assert only(match([confirmed], [trade()], [paid(7, EX + timedelta(days=3), "10.00")])).day == EX + timedelta(days=3)


def test_the_gross_of_an_estimate_is_what_a_row_is_compared_with():
    # A hand-entered row stores what was received and the tax beside it.
    net_row = estimate(amount="7.00", gross=D("10.00"))

    assert only(match([net_row], [trade()], [paid(7, EX + timedelta(days=1), "10.00")])).state == dm.MATCHED
    assert only(match([net_row], [trade()])).amount == D("7.00")


def test_twd_of_a_line():
    assert dm.twd(only(match([estimate(currency="TWD", fx=None)], [trade()]))) == D("10.00")
    assert dm.twd(only(match([estimate(currency="GBp", fx="40", market="LSE")], [trade(market="LSE")]))) == D("4.00")
    with pytest.raises(ValueError, match="missing fx_rate_to_twd"):
        dm.twd(only(match([estimate(fx=None)], [trade()])))
    # A matched row without a rate of its own takes the estimate's.
    assert dm.twd(only(match([estimate()], [trade()], [paid(7, EX, "10.00", fx=None)]))) == D("300.00")


def _scene():
    """Every kind of line at once, over three symbols and three brokers."""
    estimates = [
        estimate(1, "ZZZT", date(2031, 1, 6), "10.00"),
        estimate(2, "ZZZT", date(2031, 2, 5), "10.00"),
        estimate(3, "ZZZT", date(2031, 3, 5), "10.40"),
        estimate(4, "YYYT", date(2031, 1, 20), "6.00"),
        estimate(5, "YYYT", date(2031, 2, 20), "6.00"),
        estimate(6, "AAAT", date(2031, 2, 11), "8.00"),
        estimate(8, "AAAT", date(2031, 2, 11), "8.00"),
        estimate(9, "BBBT", date(2031, 2, 14), "30.00"),
    ]
    trades = [
        trade("FIRSTRADE", "ZZZT"), trade("FIRSTRADE", "YYYT"), trade("FIRSTRADE", "AAAT"),
        trade("FIRSTRADE", "BBBT", quantity="2"), trade("SCHWAB", "BBBT", quantity="1"), trade("IB", "CCCT"),
    ]
    rows = [
        paid(11, date(2031, 1, 9), "10.01"), tax(12, date(2031, 1, 9), "3.00"),
        paid(14, date(2031, 2, 8), "10.00"), paid(15, date(2031, 2, 8), "9.99"),
        paid(17, date(2031, 3, 9), "12.00"), tax(18, date(2031, 3, 9), "3.60"),
        paid(20, date(2031, 1, 24), "6.00", symbol="YYYT", note="YYYT INVENTED CASH DIV"),
        tax(21, date(2031, 1, 24), "1.80", symbol="YYYT", of="YYYT INVENTED CASH DIV"),
        paid(23, date(2031, 2, 14), "8.00", symbol="AAAT", note="AAAT INVENTED CASH DIV"),
        paid(25, date(2031, 2, 18), "20.00", symbol="BBBT", note="BBBT INVENTED CASH DIV"),
        paid(27, date(2031, 2, 19), "5.00", symbol=None), paid(28, date(2031, 2, 19), "2.00", broker="IB", symbol="CCCT"),
        tax(30, date(2031, 2, 27), "0.60", broker="IB", symbol="CCCT", note="CCCT INVENTED DIVIDEND - US TAX"),
    ]
    return estimates, trades, rows


def test_every_share_and_every_broker_dividend_row_is_on_exactly_one_line():
    estimates, trades, rows = _scene()

    lines = dm.match(estimates, trades, rows, as_of=date(2031, 6, 1))

    assert sorted(line.state for line in lines) == sorted(
        [dm.MATCHED] * 3 + [dm.AMBIGUOUS] * 8 + [dm.OVERDUE] + [dm.ESTIMATED] + [dm.RECEIVED] + [dm.NO_SYMBOL] + [dm.TAX_ONLY]
    )
    paid_ids = sorted(line.cash_flow_id for line in lines if line.gross is not None)
    assert paid_ids == sorted(row.id for row in rows if row.type == "dividend_cash")
    for item in estimates:  # the shares of an estimate add up to it
        assert sum(line.estimate for line in lines if line.dividend_id == item.id and line.estimate is not None) == item.amount
    # Money is counted from one side only: a share that is not counted has a broker row counted in its place.
    for line in lines:
        if line.estimate is not None and not line.counted:
            assert any(other.counted and other.gross is not None and other.symbol == line.symbol for other in lines)


def test_the_lines_do_not_depend_on_the_order_the_rows_arrive_in():
    estimates, trades, rows = _scene()
    expected = dm.match(estimates, trades, rows, as_of=date(2031, 6, 1))
    rng = random.Random(20310601)

    for _ in range(50):
        shuffled = [list(group) for group in (estimates, trades, rows)]
        for group in shuffled:
            rng.shuffle(group)
        assert dm.match(*shuffled, as_of=date(2031, 6, 1)) == expected


def test_the_lines_do_not_depend_on_gaps_between_ids():
    estimates, trades, rows = _scene()
    expected = dm.match(estimates, trades, rows, as_of=date(2031, 6, 1))
    # The same rows numbered otherwise, in the same order: every id times seven, plus a thousand.
    renumber = lambda id_: id_ * 7 + 1000  # noqa: E731

    moved = dm.match(
        [replace(item, id=renumber(item.id)) for item in estimates],
        trades,
        [replace(row, id=renumber(row.id)) for row in rows],
        as_of=date(2031, 6, 1),
    )

    def back(line):
        return replace(
            line,
            dividend_id=line.dividend_id and (line.dividend_id - 1000) // 7,
            cash_flow_id=line.cash_flow_id and (line.cash_flow_id - 1000) // 7,
            tax_row_ids=tuple((id_ - 1000) // 7 for id_ in line.tax_row_ids),
        )

    assert [back(line) for line in moved] == expected


def test_what_is_counted_is_the_estimates_left_alone_plus_the_net_of_every_named_broker_row():
    estimates, trades, rows = _scene()

    lines = dm.match(estimates, trades, rows, as_of=date(2031, 6, 1))

    counted = sum(line.amount for line in lines if line.counted)
    left_alone = sum(line.amount for line in lines if line.state in (dm.ESTIMATED, dm.OVERDUE))
    named = sum(row.amount for row in rows if row.type == "dividend_cash" and row.symbol)
    withheld = sum(line.tax for line in lines if line.gross is not None and line.counted)
    assert counted == left_alone + named - withheld
