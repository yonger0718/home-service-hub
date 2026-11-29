"""net_flow_service.accumulate (D3 Task 1). Fictional round amounts."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.services.net_flow_service import NetFlow, accumulate

D = Decimal


def test_events_are_cumulative_through_each_date():
    dates = [date(2026, 1, 4), date(2026, 1, 5), date(2026, 1, 9), date(2026, 1, 10)]
    events = [(date(2026, 1, 5), D(1000)), (date(2026, 1, 10), D(-300))]
    out = accumulate(dates, events, [], {})
    assert [out[d] for d in dates] == [NetFlow(D(0), True), NetFlow(D(1000), True), NetFlow(D(1000), True), NetFlow(D(700), True)]


def test_before_the_first_futures_source_is_zero_and_known():
    out = accumulate(
        [date(2026, 2, 1), date(2026, 2, 2), date(2026, 2, 3)], [], [date(2026, 2, 2)], {date(2026, 2, 2): D(50000)}
    )
    assert out[date(2026, 2, 1)] == NetFlow(D(0), True)
    assert out[date(2026, 2, 2)] == NetFlow(D(50000), True)
    assert out[date(2026, 2, 3)] == NetFlow(D(50000), True)


def test_unlinked_futures_source_is_unknown():
    out = accumulate(
        [date(2026, 2, 2), date(2026, 2, 3)],
        [(date(2026, 2, 1), D(700))],
        [date(2026, 2, 2), date(2026, 2, 3)],
        {date(2026, 2, 2): D(50000)},
    )
    assert out[date(2026, 2, 3)] == NetFlow(D(700), False)
    assert out[date(2026, 2, 2)] == NetFlow(D(50700), True)


def test_cash_withdraw_and_futures_deposit_net_to_zero():
    out = accumulate(
        [date(2026, 3, 1), date(2026, 3, 2)],
        [(date(2026, 3, 2), D(-20000))],
        [date(2026, 3, 1), date(2026, 3, 2)],
        {date(2026, 3, 1): D(50000), date(2026, 3, 2): D(70000)},
    )
    assert out[date(2026, 3, 2)].amount - out[date(2026, 3, 1)].amount == 0


def test_unsorted_inputs_and_repeated_dates():
    events = [(date(2026, 1, 10), D(-300)), (date(2026, 1, 5), D(1000)), (date(2026, 1, 5), D(200))]
    sources = [date(2026, 1, 9), date(2026, 1, 3)]
    net = {date(2026, 1, 3): D(10), date(2026, 1, 9): D(40)}
    dates = [date(2026, 1, 10), date(2026, 1, 4), date(2026, 1, 10), date(2026, 1, 5)]
    a = accumulate(dates, events, sources, net)
    b = accumulate(sorted(dates), sorted(events), sorted(sources), net)
    assert a == b
    assert a[date(2026, 1, 10)] == NetFlow(D(940), True)
    assert a[date(2026, 1, 4)] == NetFlow(D(10), True)


def test_days_carried_from_an_unlinked_source_stay_unknown():
    sources = [date(2026, 2, 2), date(2026, 2, 3)]
    net = {date(2026, 2, 2): D(50000)}
    out = accumulate([date(2026, 2, 4), date(2026, 2, 10)], [], sources, net)
    assert out[date(2026, 2, 4)].known is False and out[date(2026, 2, 10)].known is False
    out = accumulate(
        [date(2026, 2, 10), date(2026, 2, 11)], [], sources + [date(2026, 2, 11)], {**net, date(2026, 2, 11): D(60000)}
    )
    assert out[date(2026, 2, 10)].known is False
    assert out[date(2026, 2, 11)] == NetFlow(D(60000), True)
