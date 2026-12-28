"""Money is counted from one side only: ``dividend_match_service.match`` against histories whose answer is known.

Each history is made from the answer outwards (``tests.dividend_histories``): the test knows which row was paid on
which share and gives ``match`` the rows alone. Invented rows only.
"""

import random
from collections import Counter
from dataclasses import replace
from datetime import timedelta

from app.services import dividend_match_service as dm
from tests.dividend_histories import History, counted_twd, generate, received_twd

HISTORIES = 1500
SEED = 20310607


def _histories(count=HISTORIES, **options):
    rng = random.Random(SEED)
    return [generate(rng, **options) for _ in range(count)]


def _match(history: History):
    return dm.match(history.estimates, history.trades, history.rows, as_of=history.as_of)


def _ambiguous(lines) -> bool:
    return any(line.state == dm.AMBIGUOUS for line in lines)


def test_what_is_counted_never_exceeds_what_was_received_and_equals_it_when_nothing_is_ambiguous():
    exact = held_back = 0
    for history in _histories():
        lines = _match(history)
        counted, received = counted_twd(lines), received_twd(history, lines)

        # Never more than the rows that were paid and the estimates of the shares that were not.
        assert counted <= received, history
        if not _ambiguous(lines) and not history.strays:
            # Every row is some share's payment and the rule could tell which: the figure is the answer's.
            assert counted == received, history
            exact += 1
        elif counted < received:
            held_back += 1

    # The generator reaches both: histories the rule settles to the cent, and ones where it holds money back.
    assert exact > HISTORIES // 8 and held_back > HISTORIES // 8, (exact, held_back)


def test_the_bound_holds_whatever_day_the_rows_were_imported_up_to():
    # The first import may carry only the first payment of two ex-dates: at every such cut, the rows that are
    # there and the estimates of the shares not paid yet are the most that may count.
    cuts = 0
    for history in _histories(400):
        days = sorted({row.day for row in history.rows})
        for day in days[:-1]:
            part = history.until(day)
            lines = dm.match(part.estimates, part.trades, part.rows, as_of=day + timedelta(days=1))
            assert counted_twd(lines) <= received_twd(part, lines), (day, history)
            cuts += 1
    assert cuts > 400


def test_every_share_and_every_named_dividend_row_is_on_exactly_one_line():
    for history in _histories(400):
        lines = _match(history)

        on_lines = Counter(line.cash_flow_id for line in lines if line.gross is not None)
        assert on_lines == Counter(row.id for row in history.rows if row.type == "dividend_cash")
        shares = Counter((line.dividend_id, line.broker) for line in lines if line.estimate is not None)
        assert shares == Counter(history.shares)
        for estimate in history.estimates:
            parts = [line.estimate for line in lines if line.dividend_id == estimate.id and line.estimate is not None]
            assert sum(parts) == estimate.amount
        # A dividend row carrying a symbol always counts; a share counts only as an estimate.
        for line in lines:
            if line.gross is not None:
                assert line.counted == (line.state != dm.NO_SYMBOL)
            elif line.estimate is not None:
                assert line.counted == (line.state in (dm.ESTIMATED, dm.OVERDUE))


def _without_ids(line):
    return replace(line, dividend_id=None, cash_flow_id=None, tax_row_ids=())


def test_the_lines_depend_neither_on_the_ids_of_the_rows_nor_on_the_order_they_are_given_in():
    rng = random.Random(SEED + 1)
    for history in _histories(600):
        expected = _match(history)

        # The same rows with their ids dealt out anew at random, handed over in a random order.
        new_ids = rng.sample(range(1, 100_000), len(history.estimates) + len(history.rows))
        estimate_ids = dict(zip([estimate.id for estimate in history.estimates], new_ids))
        row_ids = dict(zip([row.id for row in history.rows], new_ids[len(history.estimates):]))
        estimates = [replace(estimate, id=estimate_ids[estimate.id]) for estimate in history.estimates]
        rows = [replace(row, id=row_ids[row.id]) for row in history.rows]
        trades = list(history.trades)
        for group in (estimates, rows, trades):
            rng.shuffle(group)
        moved = dm.match(estimates, trades, rows, as_of=history.as_of)

        estimate_back = {new: old for old, new in estimate_ids.items()}
        row_back = {new: old for old, new in row_ids.items()}
        back = [
            replace(
                line,
                dividend_id=line.dividend_id and estimate_back[line.dividend_id],
                cash_flow_id=line.cash_flow_id and row_back[line.cash_flow_id],
                tax_row_ids=tuple(sorted(row_back[id_] for id_ in line.tax_row_ids)),
            )
            for line in moved
        ]
        # Every value on every line is where it was. Ids order only lines that say the same thing, so with its
        # ids each line is still there, though two such lines may have changed places.
        assert [_without_ids(line) for line in moved] == [_without_ids(line) for line in expected], history
        assert Counter(map(repr, back)) == Counter(map(repr, expected)), history
        assert counted_twd(moved) == counted_twd(expected)
