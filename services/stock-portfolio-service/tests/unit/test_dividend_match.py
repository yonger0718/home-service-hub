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


def tax(
    id_, day, amount, *, broker="FIRSTRADE", symbol="ZZZT", currency="USD", fx="31", note=None,
    of="ZZZT INVENTED CASH DIV",
):
    return CashRow(
        id=id_, broker=broker, day=day, type="fee", amount=-D(amount), currency=currency,
        fx_rate_to_twd=D(fx) if fx is not None else None,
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
    assert (line.day, line.paid_date, line.ex_date, line.fx_rate_to_twd, line.broker_currency) == (
        EX + timedelta(days=4), EX + timedelta(days=4), EX, D("31"), "USD",
    )
    assert dm.twd(line) == D("217.31")


def test_a_share_no_row_stands_against_counts_as_the_estimate_before_tax():
    line = only(match([estimate()], [trade()]))

    assert (line.state, line.counted, line.amount, line.day, line.fx_rate_to_twd) == (dm.ESTIMATED, True, D("10.00"), EX, D("30"))
    assert (line.cash_flow_id, line.gross, line.tax, line.net, line.broker_currency) == (None, None, None, None, None)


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
        [estimate(1, ex=january, amount="9.00"), estimate(2, ex=february, amount="5.00")],
        [trade()],
        [paid(7, date(2031, 2, 6), "5.00")],
        as_of=date(2031, 2, 10),
    )

    # The row is February's and is too far from January's amount to be its payment: January is still waited for.
    assert [(line.dividend_id, line.state, line.cash_flow_id) for line in lines] == [
        (1, dm.ESTIMATED, None),
        (2, dm.MATCHED, 7),
    ]


# ---------- a share with no row of its own, and rows that stand elsewhere ----------


def _counted_twd(lines):
    return sum(dm.twd(line) for line in lines if line.counted)


def test_two_ex_dates_inside_the_window_are_not_counted_twice():
    # One holder, two ex-dates three days apart, both paid after the second: 600 was received.
    first, second = date(2031, 1, 2), date(2031, 1, 5)
    lines = match(
        [estimate(1, ex=first), estimate(2, ex=second)],
        [trade()],
        [paid(7, date(2031, 1, 7), "10.00", fx="30"), paid(8, date(2031, 1, 8), "10.00", fx="30")],
        as_of=date(2031, 1, 20),
    )

    assert [(line.dividend_id, line.cash_flow_id, line.state, line.reason, line.counted) for line in lines] == [
        (1, None, dm.AMBIGUOUS, dm.PAYMENT_AMONG_LATER_ROWS, False),
        (2, None, dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, False),
        (2, 7, dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, True),
        (2, 8, dm.AMBIGUOUS, dm.SEVERAL_CANDIDATES, True),
    ]
    assert _counted_twd(lines) == D("600.00")


def test_three_ex_dates_paid_after_the_third_count_the_three_rows_and_no_estimate():
    days = [date(2031, 1, 2), date(2031, 1, 5), date(2031, 1, 9)]
    lines = match(
        [estimate(n + 1, ex=day) for n, day in enumerate(days)],
        [trade()],
        [paid(7 + n, date(2031, 1, 12 + n), "10.00", fx="30") for n in range(3)],
        as_of=date(2031, 1, 20),
    )

    assert [(line.dividend_id, line.reason) for line in lines if line.estimate is not None] == [
        (1, dm.PAYMENT_AMONG_LATER_ROWS), (2, dm.PAYMENT_AMONG_LATER_ROWS), (3, dm.SEVERAL_CANDIDATES),
    ]
    assert _counted_twd(lines) == D("900.00")


def test_a_row_that_is_the_one_match_of_a_later_ex_date_but_fits_the_earlier_share_too_leaves_it_uncounted():
    # The first import after two ex-dates carries one payment. It stands under the later date and is its one
    # match, but it may as well be the earlier date's: the earlier share is not counted beside it.
    first, second = date(2031, 1, 2), date(2031, 1, 5)
    estimates = [estimate(1, ex=first), estimate(2, ex=second, amount="10.10")]
    one = [paid(7, date(2031, 1, 7), "10.00", fx="30")]
    both = one + [paid(8, date(2031, 1, 9), "10.10", fx="30")]

    early = match(estimates, [trade()], one, as_of=date(2031, 1, 8))
    late = match(estimates, [trade()], both, as_of=date(2031, 1, 20))

    assert [(line.dividend_id, line.cash_flow_id, line.state, line.reason) for line in early] == [
        (1, None, dm.AMBIGUOUS, dm.PAYMENT_AMONG_LATER_ROWS),
        (2, 7, dm.MATCHED, None),
    ]
    assert _counted_twd(early) == D("300.00")  # the one row, and no estimate beside it
    assert [line.state for line in late] == [dm.AMBIGUOUS] * 4
    assert _counted_twd(late) == D("603.00")  # the two rows


@pytest.mark.parametrize(
    "earlier_amount, row_day, state",
    [
        ("10.00", date(2031, 2, 6), dm.AMBIGUOUS),  # within the tolerance of the earlier share as well
        ("10.21", date(2031, 2, 6), dm.OVERDUE),  # outside it: the row is the later date's alone
        ("10.00", date(2031, 3, 3), dm.AMBIGUOUS),  # the last day of the earlier share's window
        ("10.00", date(2031, 3, 4), dm.OVERDUE),  # a day past it
    ],
)
def test_a_matched_row_holds_back_an_earlier_share_only_inside_its_window_and_tolerance(earlier_amount, row_day, state):
    lines = match(
        [estimate(1, ex=date(2031, 1, 2), amount=earlier_amount), estimate(2, ex=date(2031, 2, 3))],
        [trade()],
        [paid(7, row_day, "10.00")],
        as_of=date(2031, 3, 10),
    )

    assert [(line.dividend_id, line.state, line.counted) for line in lines] == [
        (1, state, state == dm.OVERDUE), (2, dm.MATCHED, True),
    ]


@pytest.mark.parametrize(
    "rows, later",
    [
        ([("3.00",)], dm.AMOUNT_MISMATCH),  # one row that fits neither share
        ([("10.00",), ("3.00",)], None),  # the later date's match, and a row left over beside it
    ],
)
def test_any_row_left_unpaired_under_a_later_ex_date_holds_back_the_earlier_share(rows, later):
    lines = match(
        [estimate(1, ex=date(2031, 1, 2)), estimate(2, ex=date(2031, 1, 5))],
        [trade()],
        [paid(7 + n, date(2031, 1, 7), amount) for n, (amount,) in enumerate(rows)],
        as_of=date(2031, 1, 20),
    )

    shares = {line.dividend_id: line for line in lines if line.cash_flow_id is None or line.state == dm.MATCHED}
    assert (shares[1].state, shares[1].reason, shares[1].counted) == (dm.AMBIGUOUS, dm.PAYMENT_AMONG_LATER_ROWS, False)
    assert shares[2].reason == later
    assert all(line.counted for line in lines if line.gross is not None)


def test_three_ex_dates_of_different_amounts_with_only_the_first_paid_count_the_one_row_and_no_share():
    # What counting from one side only and choosing nothing gives until the other payments arrive: the row is
    # set against no share, every share is held back, and the total is the row, lower than what will be received.
    estimates = [
        estimate(1, ex=date(2031, 1, 2), amount="10.00"), estimate(2, ex=date(2031, 1, 12), amount="20.00"),
        estimate(3, ex=date(2031, 1, 22), amount="30.00"),
    ]

    lines = match(estimates, [trade()], [paid(7, date(2031, 1, 25), "10.00")], as_of=date(2031, 2, 1))

    assert [(line.dividend_id, line.cash_flow_id, line.state, line.reason, line.counted) for line in lines] == [
        (1, None, dm.AMBIGUOUS, dm.PAYMENT_AMONG_LATER_ROWS, False),
        (2, None, dm.AMBIGUOUS, dm.PAYMENT_AMONG_LATER_ROWS, False),
        (3, None, dm.AMBIGUOUS, dm.AMOUNT_MISMATCH, False),
        (3, 7, dm.AMBIGUOUS, dm.AMOUNT_MISMATCH, True),
    ]
    assert _counted_twd(lines) == D("310.00")


def test_a_payment_that_arrives_before_the_next_ex_date_pairs_both_dates():
    first, second = date(2031, 1, 2), date(2031, 1, 12)
    estimates = [estimate(1, ex=first), estimate(2, ex=second)]
    rows = [paid(7, date(2031, 1, 6), "10.00"), paid(8, date(2031, 1, 15), "10.00")]

    waited = match(estimates, [trade()], rows[:1], as_of=date(2031, 1, 13))
    paid_both = match(estimates, [trade()], rows, as_of=date(2031, 1, 20))

    assert [(line.dividend_id, line.state) for line in waited] == [(1, dm.MATCHED), (2, dm.ESTIMATED)]
    assert [(line.dividend_id, line.state) for line in paid_both] == [(1, dm.MATCHED), (2, dm.MATCHED)]


def test_a_share_is_held_back_only_by_rows_of_its_own_broker():
    # Two brokers hold the symbol. IB's two rows cannot be told apart; Firstrade's share has no row at Firstrade.
    lines = match(
        [estimate(1, ex=date(2031, 1, 2), amount="20.00"), estimate(2, ex=date(2031, 1, 5), amount="20.00")],
        [trade("FIRSTRADE"), trade("IB")],
        [paid(7, date(2031, 1, 7), "10.00", broker="IB"), paid(8, date(2031, 1, 8), "10.00", broker="IB")],
        as_of=date(2031, 1, 20),
    )

    at = {(line.broker, line.dividend_id): line for line in lines if line.cash_flow_id is None}
    assert [at[("FIRSTRADE", id_)].state for id_ in (1, 2)] == [dm.ESTIMATED, dm.ESTIMATED]
    assert [at[("IB", id_)].reason for id_ in (1, 2)] == [dm.PAYMENT_AMONG_LATER_ROWS, dm.SEVERAL_CANDIDATES]
    # Firstrade's two estimates, IB's two rows: four payments, none twice.
    assert sum(line.amount for line in lines if line.counted) == D("40.00")


@pytest.mark.parametrize(
    "trades",
    [
        [],  # no trade at all
        [trade(day=EX)],  # the first buy on the ex-day
        [trade(broker=None)],  # held, at a broker the trades do not name
    ],
)
def test_a_share_of_no_broker_is_not_counted_beside_a_brokers_row_of_its_symbol(trades):
    day = EX + timedelta(days=3)
    lines = match([estimate()], trades, [paid(7, day, "10.00", fx="30"), tax(8, day, "3.00")])

    assert [(line.dividend_id, line.cash_flow_id, line.state, line.reason, line.counted) for line in lines] == [
        (1, None, dm.AMBIGUOUS, dm.HOLDER_UNKNOWN, False),
        (None, 7, dm.RECEIVED, None, True),
    ]
    assert _counted_twd(lines) == D("210.00")  # 10 less 3 at 30, once


@pytest.mark.parametrize("days, state", [(-1, dm.ESTIMATED), (0, dm.AMBIGUOUS), (60, dm.AMBIGUOUS), (61, dm.ESTIMATED)])
def test_a_share_of_no_broker_is_held_back_only_by_a_row_inside_its_window(days, state):
    lines = match([estimate()], [], [paid(7, EX + timedelta(days=days), "3.00")], as_of=EX + timedelta(days=70))

    assert [line.state for line in lines if line.estimate is not None] == [state]


def test_a_share_at_one_broker_and_a_row_at_another_are_two_payments():
    # The ledger says Firstrade held the symbol before the ex-date; IB, which it does not know to hold it, paid
    # a dividend. The estimate is Firstrade's money and the row is IB's: neither stands for the other.
    lines = match([estimate()], [trade("FIRSTRADE")], [paid(7, EX + timedelta(days=3), "10.00", broker="IB")])

    assert [(line.broker, line.state, line.counted) for line in lines] == [
        ("FIRSTRADE", dm.ESTIMATED, True),
        ("IB", dm.RECEIVED, True),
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

    # Lines of one day, symbol and broker are in the order of what they count, not of their ids.
    assert [(line.cash_flow_id, line.gross, line.tax, line.net, line.tax_row_ids) for line in lines] == [
        (9, D("4.00"), D("1.20"), D("2.80"), (10,)),
        (7, D("10.00"), D("3.10"), D("6.90"), (11, 12)),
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


def test_a_tax_row_with_no_dividend_row_beside_it_is_listed_and_counted_nowhere():
    day = EX + timedelta(days=1)
    rows = [
        paid(7, day, "10.00"),
        tax(11, day + timedelta(days=1), "3.00"),  # another day than any dividend row
        tax(12, day, "1.00", symbol="YYYT"),  # no dividend row of that symbol
        tax(13, day, "2.00", symbol=None),  # no symbol: not looked at
        paid(14, day, "6.00", symbol=None), tax(15, day, "1.80", symbol="AAAT"),  # its dividend row has no symbol
    ]

    lines = match([], [trade()], rows)

    assert [(line.cash_flow_id, line.reason, line.counted, line.tax) for line in lines if line.state == dm.TAX_ONLY] == [
        (15, dm.NO_DIVIDEND_ROW, False, D("1.80")),  # lines are in day, symbol, broker order
        (12, dm.NO_DIVIDEND_ROW, False, D("1.00")),
        (11, dm.NO_DIVIDEND_ROW, False, D("3.00")),
    ]
    assert sum(line.amount for line in lines if line.counted) == D("10.00")


def test_a_tax_row_beside_several_like_dividend_rows_is_given_to_none_and_counts_by_itself():
    day = EX + timedelta(days=1)
    # The same description twice: nothing says which of the two the tax was withheld on, and their ids must not.
    rows = [paid(7, day, "10.00"), paid(9, day, "10.00"), tax(10, day, "3.00")]

    lines = match([], [trade()], rows)

    assert [(line.cash_flow_id, line.state, line.reason, line.counted, line.amount, line.broker_currency) for line in lines] == [
        (7, dm.RECEIVED, None, True, D("10.00"), "USD"),
        (9, dm.RECEIVED, None, True, D("10.00"), "USD"),
        (10, dm.TAX_ONLY, dm.SEVERAL_DIVIDEND_ROWS, True, D("-3.00"), "USD"),
    ]
    # Whichever row it was withheld on, 17 was received.
    assert sum(line.amount for line in lines if line.counted) == D("17.00")


def _swapped(rows, a, b):
    """The same rows with the ids of two of them exchanged."""
    other = {a: b, b: a}
    return [replace(row, id=other.get(row.id, row.id)) for row in rows]


def test_exchanging_the_ids_of_two_rows_of_one_day_changes_no_value_on_any_line():
    day = EX + timedelta(days=1)
    # Two dividends of 10 on one day and a tax that names the first; one estimate neither can be given to.
    rows = [
        paid(7, day, "10.00", note="ZZZT FIRST INVENTED DIV"),
        paid(9, day, "10.00", note="ZZZT SECOND INVENTED DIV"),
        tax(10, day, "3.00", of="ZZZT FIRST INVENTED DIV"),
    ]

    def values(lines):
        return [replace(line, cash_flow_id=None, tax_row_ids=()) for line in lines]

    as_given = match([estimate()], [trade()], rows)
    exchanged = match([estimate()], [trade()], _swapped(rows, 7, 9))

    assert [(line.cash_flow_id, line.net) for line in as_given if line.gross is not None] == [(7, D("7.00")), (9, D("10.00"))]
    # The tax follows the description, so the row it lowers now carries the other id; nothing else moved.
    assert [(line.cash_flow_id, line.net) for line in exchanged if line.gross is not None] == [(9, D("7.00")), (7, D("10.00"))]
    assert values(exchanged) == values(as_given)


def test_a_pence_estimate_pairs_with_a_row_in_pounds_and_stays_in_pence():
    lines = match(
        [estimate(market="LSE", currency="GBp", amount="1250.00", fx="40")],
        [trade("IB", market="LSE")],
        [paid(7, EX + timedelta(days=2), "12.48", broker="IB", currency="GBP", fx="41")],
    )

    line = only(lines)
    assert (line.state, line.currency, line.broker_currency, line.amount, line.gross, line.estimate) == (
        dm.MATCHED, "GBp", "GBP", D("1248.00"), D("12.48"), D("1250.00"),
    )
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


# ---------- a line without a rate ----------


def test_every_line_says_whose_rate_it_carries():
    day = EX + timedelta(days=2)

    share = only(match([estimate()], [trade()]))
    pair = only(match([estimate()], [trade()], [paid(7, day, "10.00")]))
    received = only(match([], [trade()], [paid(7, day, "10.00")]))

    assert [(line.rate_source, line.fx_rate_to_twd) for line in (share, pair, received)] == [
        (dm.RATE_ESTIMATE, D("30")), (dm.RATE_BROKER, D("31")), (dm.RATE_BROKER, D("31")),
    ]


def test_a_pair_whose_broker_row_has_no_rate_counts_at_the_estimates_rate_and_says_so():
    line = only(match([estimate()], [trade()], [paid(7, EX + timedelta(days=2), "10.00", fx=None), tax(8, EX + timedelta(days=2), "3.00")]))

    assert (line.state, line.counted, line.rate_source, line.fx_rate_to_twd) == (dm.MATCHED, True, dm.RATE_ESTIMATE, D("30"))
    assert dm.twd(line) == D("210.00")


@pytest.mark.parametrize(
    "estimates, rows, states",
    [
        ([dict(fx=None)], [], [dm.ESTIMATED]),  # a share whose estimate has no rate
        ([], [dict(fx=None)], [dm.RECEIVED]),  # a broker row with no estimate to lend one
        ([dict(fx=None)], [dict(fx=None)], [dm.MATCHED]),  # a pair with no rate on either side
        ([dict(amount="50.00")], [dict(fx=None)], [dm.AMBIGUOUS, dm.AMBIGUOUS]),  # not a pair: nothing is lent
    ],
)
def test_a_line_without_a_rate_is_listed_and_not_counted(estimates, rows, states):
    lines = match(
        [estimate(**values) for values in estimates],
        [trade()],
        [paid(7, EX + timedelta(days=2), "10.00", **values) for values in rows],
    )

    assert [line.state for line in lines] == states
    without = [line for line in lines if line.fx_rate_to_twd is None]
    assert without and all((line.rate_source, line.counted) == (dm.RATE_NONE, False) for line in without)
    assert not any(line.counted for line in lines)  # the share of a pair that cannot be counted is not counted instead


def test_a_twd_amount_needs_no_rate():
    line = only(match([estimate(currency="TWD", fx=None)], [trade()]))

    assert (line.counted, line.rate_source, dm.twd(line)) == (True, dm.RATE_ESTIMATE, D("10.00"))


def _twd(lines):
    return sum((dm.twd(line) for line in lines if line.counted), D("0"))


def _counts(lines):
    return [(line.cash_flow_id, line.state, line.counted, line.rate_source, line.fx_rate_to_twd) for line in lines]


def test_a_tax_that_stands_by_itself_is_taken_off_when_a_row_beside_it_counts_at_the_estimates_rate():
    # Two rows of one description, so the tax is given to neither. The first has no rate of its own and counts,
    # as the one match of the share, at the estimate's: the tax is still taken off.
    day = EX + timedelta(days=1)
    rows = [paid(7, day, "10.00", fx=None), paid(9, day, "5.00", fx="30"), tax(10, day, "3.00", fx="30")]

    lines = match([estimate()], [trade()], rows)

    assert _counts(lines) == [
        (7, dm.MATCHED, True, dm.RATE_ESTIMATE, D("30")),
        (9, dm.RECEIVED, True, dm.RATE_BROKER, D("30")),
        (10, dm.TAX_ONLY, True, dm.RATE_BROKER, D("30")),
    ]
    assert _twd(lines) == D("360.00")  # 12 received, not the 15 before tax


def test_a_tax_that_stands_by_itself_is_taken_off_as_soon_as_one_row_beside_it_counts():
    # The same rows with the rates the other way round: the row of 5 has none and is not a pair, so it is listed
    # and not counted. The tax may have been withheld on the row that counts, so it is taken off.
    day = EX + timedelta(days=1)
    rows = [paid(7, day, "10.00", fx="30"), paid(9, day, "5.00", fx=None), tax(10, day, "3.00", fx="30")]

    lines = match([estimate()], [trade()], rows)

    assert _counts(lines) == [
        (7, dm.MATCHED, True, dm.RATE_BROKER, D("30")),
        (9, dm.RECEIVED, False, dm.RATE_NONE, None),
        (10, dm.TAX_ONLY, True, dm.RATE_BROKER, D("30")),
    ]
    assert _twd(lines) == D("210.00")


def test_a_gross_is_never_counted_without_the_tax_that_may_have_been_withheld_on_it():
    # 100 counts, 5 has no rate, and 30 was withheld on one of the two: 75 was received. Leaving the tax out
    # because one row beside it is not counted would count 100.
    day = EX + timedelta(days=1)
    rows = [paid(7, day, "100.00"), paid(9, day, "5.00", fx=None), tax(10, day, "30.00")]

    lines = match([], [trade()], rows)

    assert [(line.cash_flow_id, line.counted) for line in lines] == [(9, False), (7, True), (10, True)]
    assert _twd(lines) == D("2170.00") <= D("75.00") * D("31")


@pytest.mark.parametrize(
    "rates, tax_rate, total",
    [
        (("30", "30"), D("30"), "360.00"),  # the rate the rows beside it share
        ((None, "30"), D("30"), "360.00"),  # the first is a pair counting at the estimate's rate, 30 too
        (("30", "32"), D("32"), "364.00"),  # 300 + 160 - 96: the highest, so no less is taken off than was withheld
        ((None, "32"), D("32"), "364.00"),
        (("30", None), D("30"), "210.00"),  # only the row that counts lends its rate
    ],
)
def test_a_tax_that_stands_by_itself_without_a_rate_takes_the_rate_of_the_counted_rows_beside_it(rates, tax_rate, total):
    day = EX + timedelta(days=1)
    rows = [paid(7, day, "10.00", fx=rates[0]), paid(9, day, "5.00", fx=rates[1]), tax(10, day, "3.00", fx=None)]

    lines = match([estimate()], [trade()], rows)

    loose = lines[-1]
    assert (loose.cash_flow_id, loose.state, loose.reason) == (10, dm.TAX_ONLY, dm.SEVERAL_DIVIDEND_ROWS)
    assert (loose.counted, loose.rate_source, loose.fx_rate_to_twd) == (True, dm.RATE_DIVIDEND_ROW, tax_rate)
    assert _twd(lines) == D(total)


def test_a_tax_that_stands_by_itself_keeps_its_own_rate_when_it_has_one():
    day = EX + timedelta(days=1)
    lines = match([estimate()], [trade()], [paid(7, day, "10.00", fx=None), paid(9, day, "5.00", fx="32"), tax(10, day, "3.00", fx="31")])

    assert (lines[-1].rate_source, lines[-1].fx_rate_to_twd) == (dm.RATE_BROKER, D("31"))
    assert _twd(lines) == D("367.00")  # 300 + 160 - 93


def test_rows_and_their_tax_without_any_rate_count_only_what_the_estimate_lends_a_rate_to():
    day = EX + timedelta(days=1)
    rows = [paid(7, day, "10.00", fx=None), paid(9, day, "5.00", fx=None), tax(10, day, "3.00", fx=None)]

    # No estimate: nothing has a rate. Every row is listed, none counts, and nothing raises.
    lines = match([], [trade()], rows)
    assert _counts(lines) == [
        (9, dm.RECEIVED, False, dm.RATE_NONE, None),
        (7, dm.RECEIVED, False, dm.RATE_NONE, None),
        (10, dm.TAX_ONLY, False, dm.RATE_NONE, None),
    ]
    assert _twd(lines) == D("0")

    # With the estimate the row of 10 is its match and counts at its rate; the tax beside it is taken off at
    # that rate too; the row of 5 stays out. 7 at 30, where 12 was received.
    lines = match([estimate()], [trade()], rows)
    assert _counts(lines) == [
        (7, dm.MATCHED, True, dm.RATE_ESTIMATE, D("30")),
        (9, dm.RECEIVED, False, dm.RATE_NONE, None),
        (10, dm.TAX_ONLY, True, dm.RATE_DIVIDEND_ROW, D("30")),
    ]
    assert _twd(lines) == D("210.00")


def test_a_tax_withheld_on_one_row_counts_at_that_rows_rate_whatever_its_own():
    # The tax is part of the dividend row's line: one rate for the gross and for what was withheld on it.
    day = EX + timedelta(days=2)
    for own in ("29", None):
        line = only(match([estimate()], [trade()], [paid(7, day, "10.00", fx=None), tax(8, day, "3.00", fx=own)]))
        assert (line.counted, line.rate_source, dm.twd(line)) == (True, dm.RATE_ESTIMATE, D("210.00"))
    line = only(match([], [trade()], [paid(7, day, "10.00", fx=None), tax(8, day, "3.00", fx="29")]))
    assert (line.counted, line.rate_source, line.tax_row_ids) == (False, dm.RATE_NONE, (8,))  # neither counts


def test_a_tax_that_stands_by_itself_in_twd_needs_no_rate():
    day = EX + timedelta(days=1)
    rows = [
        paid(7, day, "100", currency="TWD", fx=None), paid(9, day, "100", currency="TWD", fx=None),
        tax(10, day, "30", currency="TWD", fx=None),
    ]

    lines = match([], [trade()], rows)

    assert (lines[-1].counted, lines[-1].rate_source, lines[-1].fx_rate_to_twd) == (True, dm.RATE_BROKER, None)
    assert _twd(lines) == D("170")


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
    assert all(line.rate_source != dm.RATE_NONE for line in lines)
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


def _without_ids(line):
    return replace(line, dividend_id=None, cash_flow_id=None, tax_row_ids=())


def test_the_lines_do_not_depend_on_which_row_carries_which_id():
    estimates, trades, rows = _scene()
    expected = dm.match(estimates, trades, rows, as_of=date(2031, 6, 1))
    rng = random.Random(20310602)

    for _ in range(50):
        # The same rows with their ids dealt out anew, in any order: not a renumbering that keeps the order.
        new_ids = rng.sample(range(1, 500), len(estimates) + len(rows))
        estimate_ids = dict(zip([item.id for item in estimates], new_ids))
        row_ids = dict(zip([row.id for row in rows], new_ids[len(estimates):]))
        moved = dm.match(
            [replace(item, id=estimate_ids[item.id]) for item in estimates],
            trades,
            [replace(row, id=row_ids[row.id]) for row in rows],
            as_of=date(2031, 6, 1),
        )
        estimate_back = {new: old for old, new in estimate_ids.items()}
        row_back = {new: old for old, new in row_ids.items()}

        def back(line):
            return replace(
                line,
                dividend_id=line.dividend_id and estimate_back[line.dividend_id],
                cash_flow_id=line.cash_flow_id and row_back[line.cash_flow_id],
                tax_row_ids=tuple(sorted(row_back[id_] for id_ in line.tax_row_ids)),
            )

        # Every line comes back with its own rows; ids order only the lines that say the same thing (the two
        # like estimates of the scene), so without the ids the lines are in the same places.
        assert sorted(map(repr, (back(line) for line in moved))) == sorted(map(repr, expected))
        assert [_without_ids(line) for line in moved] == [_without_ids(line) for line in expected]


def test_what_is_counted_is_the_estimates_left_alone_plus_the_net_of_every_named_broker_row():
    estimates, trades, rows = _scene()

    lines = dm.match(estimates, trades, rows, as_of=date(2031, 6, 1))

    counted = sum(line.amount for line in lines if line.counted)
    left_alone = sum(line.amount for line in lines if line.state in (dm.ESTIMATED, dm.OVERDUE))
    named = sum(row.amount for row in rows if row.type == "dividend_cash" and row.symbol)
    withheld = sum(line.tax for line in lines if line.gross is not None and line.counted)
    assert counted == left_alone + named - withheld
