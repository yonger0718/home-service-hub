"""期貨累計損益 point rule (spec 2026-11-28 Part 1, rules 1–5 and builder's calls 1–3). Fictional round amounts."""
from datetime import date, datetime, timezone
from decimal import Decimal

from app.models.sinopac_futures_statement import (
    DAY_AMOUNTS,
    MONTH_AMOUNTS,
    FuturesStatementDay,
    FuturesStatementMonth,
)
from app.services import futures_cumulative_service as svc

D = date
NOW = datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc)


def _d(day, prev, bal, dep="0", eq=None):
    return FuturesStatementDay(
        statement_date=day,
        prev_balance=Decimal(prev),
        deposits_net=Decimal(dep),
        balance=Decimal(bal),
        total_equity=Decimal(bal if eq is None else eq),
    )


def _m(month_end, a, b, m, eq=None):
    return FuturesStatementMonth(
        month=month_end.replace(day=1),
        month_end=month_end,
        a=Decimal(a),
        b=Decimal(b),
        m=Decimal(m),
        total_equity=Decimal(m if eq is None else eq),
    )


def _pts(s):
    return [(p.date, p.net_in, p.pnl) for p in s.points]


def _e(*rows):
    return [(d, Decimal(net), Decimal(pnl)) for d, net, pnl in rows]


# L = 2024-08 with a usable monthly row: 100000 in, closing balance 100000.
AUG = [_m(D(2024, 8, 30), "0", "100000", "100000"), _d(D(2024, 8, 5), "0", "100000", dep="100000")]
AUG_PTS = [(D(2024, 8, 5), "100000", "0"), (D(2024, 8, 30), "100000", "0")]
# L+1 = 2024-09 dailies, chained from AUG's m: +20000 in, ending balance 120300.
SEP_DAILIES = [
    _d(D(2024, 9, 5), "100000", "120000", dep="20000"),
    _d(D(2024, 9, 27), "120000", "120300"),
]
SEP_PTS = [(D(2024, 9, 5), "120000", "0"), (D(2024, 9, 27), "120000", "300")]


def test_empty():
    s = svc.build([], [])
    assert s.start is None
    assert s.points == ()
    assert s.ends_early is None
    assert s.latest is None


def test_chain_intact_month_end_and_mid_month_points():
    days = [
        _d(D(2024, 8, 5), "0", "100000", dep="100000"),
        _d(D(2024, 8, 20), "100000", "100500"),
        _d(D(2024, 9, 3), "100500", "80500", dep="-20000"),
        _d(D(2024, 9, 16), "80500", "86000", dep="5000"),
    ]
    months = [
        _m(D(2024, 9, 30), "100500", "-15000", "86000"),
        _m(D(2024, 8, 30), "0", "100000", "100500", eq="101000"),
    ]
    s = svc.build(list(reversed(days)), months)  # any order
    assert _pts(s) == _e(
        (D(2024, 8, 5), "100000", "0"),
        (D(2024, 8, 20), "100000", "500"),
        (D(2024, 8, 30), "100000", "1000"),
        (D(2024, 9, 3), "80000", "500"),
        (D(2024, 9, 16), "85000", "1000"),
        (D(2024, 9, 30), "85000", "1000"),
    )
    assert s.start == D(2024, 8, 1)
    assert s.ends_early is None
    assert s.latest.date == D(2024, 9, 30)


def test_break_mid_month_skips_rest_of_month_only():
    days = [
        _d(D(2024, 8, 5), "0", "100000", dep="100000"),
        _d(D(2024, 8, 12), "99000", "99500"),  # prev != 100000: break
        _d(D(2024, 8, 19), "99500", "100000"),  # chains from the broken one: still skipped
        _d(D(2024, 9, 10), "100000", "100300"),
    ]
    months = [
        _m(D(2024, 8, 30), "0", "100000", "100000"),
        _m(D(2024, 9, 30), "100000", "0", "100300"),
    ]
    s = svc.build(days, months)
    assert _pts(s) == _e(
        (D(2024, 8, 5), "100000", "0"),
        (D(2024, 8, 30), "100000", "0"),
        (D(2024, 9, 10), "100000", "300"),
        (D(2024, 9, 30), "100000", "300"),
    )
    assert s.ends_early is None


def test_first_daily_not_linked_skips_whole_month_keeps_month_end():
    days = AUG[1:] + [
        _d(D(2024, 9, 5), "99000", "100200"),
        _d(D(2024, 9, 12), "100200", "100400"),
    ]
    months = [AUG[0], _m(D(2024, 9, 30), "100000", "0", "100400")]
    s = svc.build(days, months)
    assert _pts(s) == _e(*AUG_PTS, (D(2024, 9, 30), "100000", "400"))
    assert s.ends_early is None


def test_monthly_arrives_later_keeps_skipped_points_skipped():
    days = AUG[1:] + [
        _d(D(2024, 9, 5), "100000", "100200"),
        _d(D(2024, 9, 12), "99000", "99300"),  # break
        _d(D(2024, 9, 19), "99300", "100400"),
    ]
    before = svc.build(days, [AUG[0]])
    after = svc.build(days, [AUG[0], _m(D(2024, 9, 30), "100000", "0", "100400")])
    assert _pts(before) == _e(*AUG_PTS, (D(2024, 9, 5), "100000", "200"))
    assert _pts(after) == _pts(before) + _e((D(2024, 9, 30), "100000", "400"))
    for s in (before, after):
        dates = {p.date for p in s.points}
        assert D(2024, 9, 12) not in dates and D(2024, 9, 19) not in dates
        assert s.ends_early is None


def test_newest_daily_skipped_latest_is_last_connectable():
    days = AUG[1:] + [
        _d(D(2024, 9, 5), "100000", "100200"),
        _d(D(2024, 9, 12), "99000", "99300"),  # newest source, not connectable
    ]
    s = svc.build(days, [AUG[0]])
    assert s.latest.date == D(2024, 9, 5)
    assert s.latest.pnl == Decimal("200")
    assert s.ends_early is None


def test_same_date_daily_and_monthly_one_point_monthly_figures():
    days = [
        _d(D(2024, 8, 5), "0", "100000", dep="100000"),
        _d(D(2024, 8, 30), "100000", "100500", dep="500", eq="100600"),
    ]
    s = svc.build(days, [_m(D(2024, 8, 30), "0", "100000", "100500", eq="100700")])
    assert _pts(s) == _e(
        (D(2024, 8, 5), "100000", "0"),
        (D(2024, 8, 30), "100000", "700"),
    )


def test_missing_monthly_ends_early_keeps_gap_month_chained_dailies():
    days = AUG[1:] + [
        _d(D(2024, 9, 5), "100000", "100200"),
        _d(D(2024, 9, 20), "100200", "100300"),
        _d(D(2024, 10, 10), "100300", "100500"),
    ]
    months = [AUG[0], _m(D(2024, 10, 31), "100300", "0", "100600")]
    s = svc.build(days, months)
    assert s.ends_early == D(2024, 9, 1)
    assert _pts(s) == _e(
        *AUG_PTS,
        (D(2024, 9, 5), "100000", "200"),
        (D(2024, 9, 20), "100000", "300"),
    )
    assert not [p for p in s.points if p.date.month == 10]


def test_monthly_a_mismatch_ends_early():
    days = AUG[1:] + [_d(D(2024, 9, 5), "100000", "100200"), _d(D(2024, 10, 10), "99500", "99800")]
    months = [
        AUG[0],
        _m(D(2024, 9, 30), "99000", "0", "99500"),  # a != Aug m
        _m(D(2024, 10, 31), "99500", "0", "100000"),  # links to Sep, still not drawn
    ]
    s = svc.build(days, months)
    assert s.ends_early == D(2024, 9, 1)
    assert _pts(s) == _e(*AUG_PTS, (D(2024, 9, 5), "100000", "200"))


def test_bridge_links_l2_points():
    days = AUG[1:] + SEP_DAILIES + [
        _d(D(2024, 10, 2), "120300", "110300", dep="-10000"),
        _d(D(2024, 10, 15), "110300", "110800", eq="111000"),
    ]
    s = svc.build(days, [AUG[0]])
    assert _pts(s) == _e(
        *AUG_PTS,
        *SEP_PTS,
        (D(2024, 10, 2), "110000", "300"),
        (D(2024, 10, 15), "110000", "1000"),
    )
    assert s.ends_early is None


def test_bridge_refused_l1_broke_mid_month():
    sep = [
        _d(D(2024, 9, 5), "100000", "120000", dep="20000"),
        _d(D(2024, 9, 12), "119000", "119500"),  # break
        _d(D(2024, 9, 27), "119500", "120300"),
    ]
    # Oct's first daily links to Sep's last stored daily (not connectable), or to Sep's last connectable
    # daily (not the last stored one): the bridge is refused either way.
    for oct_prev in ("120300", "120000"):
        days = AUG[1:] + sep + [_d(D(2024, 10, 2), oct_prev, "120500")]
        s = svc.build(days, [AUG[0]])
        assert _pts(s) == _e(*AUG_PTS, (D(2024, 9, 5), "120000", "0")), oct_prev
        assert s.latest.date == D(2024, 9, 5)
        assert s.ends_early is None


def test_bridge_refused_prev_balance_mismatch():
    days = AUG[1:] + SEP_DAILIES + [
        _d(D(2024, 10, 2), "120000", "120500"),  # != 120300
        _d(D(2024, 10, 15), "120500", "120800"),
    ]
    s = svc.build(days, [AUG[0]])
    assert _pts(s) == _e(*AUG_PTS, *SEP_PTS)
    assert s.latest.date == D(2024, 9, 27)
    assert s.ends_early is None


def test_two_months_late_ends_early_l1():
    days = AUG[1:] + SEP_DAILIES + [
        _d(D(2024, 10, 2), "120300", "120500"),
        _d(D(2024, 11, 4), "120500", "120700"),
    ]
    s = svc.build(days, [AUG[0]])
    assert s.ends_early == D(2024, 9, 1)
    assert _pts(s) == _e(*AUG_PTS, *SEP_PTS)


def test_monthly_after_missing_one_no_bridge():
    days = AUG[1:] + SEP_DAILIES + [_d(D(2024, 10, 2), "120300", "120500")]
    months = [AUG[0], _m(D(2024, 10, 31), "120300", "0", "120500")]
    s = svc.build(days, months)
    assert s.ends_early == D(2024, 9, 1)
    assert _pts(s) == _e(*AUG_PTS, *SEP_PTS)


def test_l1_monthly_arrives_l2_relinks_to_its_m():
    days = AUG[1:] + SEP_DAILIES + [_d(D(2024, 10, 2), "120300", "110300", dep="-10000")]
    # Sep monthly b (25000) differs from Sep's daily sum (20000): Oct follows the monthly b.
    months = [AUG[0], _m(D(2024, 9, 30), "100000", "25000", "120300")]
    s = svc.build(days, months)
    assert _pts(s) == _e(
        *AUG_PTS,
        *SEP_PTS,
        (D(2024, 9, 30), "125000", "-4700"),
        (D(2024, 10, 2), "115000", "-4700"),
    )
    assert s.ends_early is None


def test_l1_monthly_mismatch_after_bridge_ends_early():
    days = AUG[1:] + SEP_DAILIES + [_d(D(2024, 10, 2), "120300", "110300", dep="-10000")]
    months = [AUG[0], _m(D(2024, 9, 30), "99000", "20000", "120300")]
    s = svc.build(days, months)
    assert s.ends_early == D(2024, 9, 1)
    assert _pts(s) == _e(*AUG_PTS, *SEP_PTS)


def test_first_month_anchor_zero():
    s = svc.build(AUG[1:], AUG[:1])
    assert s.start == D(2024, 8, 1)
    assert _pts(s) == _e(*AUG_PTS)


def test_first_month_anchor_non_zero():
    days = [
        _d(D(2024, 8, 5), "100000", "150000", dep="50000", eq="150200"),
        _d(D(2024, 9, 4), "150000", "150100"),
    ]
    months = [
        _m(D(2024, 8, 30), "100000", "50000", "150000", eq="150500"),
        _m(D(2024, 9, 30), "150000", "0", "150100"),
    ]
    s = svc.build(days, months)
    assert s.start == D(2024, 8, 1)
    assert _pts(s) == _e(
        (D(2024, 8, 5), "150000", "200"),
        (D(2024, 8, 30), "150000", "500"),
        (D(2024, 9, 4), "150000", "100"),
        (D(2024, 9, 30), "150000", "100"),
    )


def test_first_month_without_monthly_anchors_on_first_prev_balance():
    days = [
        _d(D(2024, 8, 20), "60000", "60400"),
        _d(D(2024, 8, 5), "50000", "60000", dep="10000"),
        _d(D(2024, 9, 3), "60400", "60600"),
    ]
    s = svc.build(days, [])
    assert s.start == D(2024, 8, 1)
    # The first month is L+1 of a virtual L whose m is the anchor: September bridges.
    assert _pts(s) == _e(
        (D(2024, 8, 5), "60000", "0"),
        (D(2024, 8, 20), "60000", "400"),
        (D(2024, 9, 3), "60000", "600"),
    )
    assert s.ends_early is None
    # A monthly row after the first month (with the first month's monthly missing) is call 1.
    s = svc.build(days, [_m(D(2024, 9, 30), "60400", "0", "60600")])
    assert s.ends_early == D(2024, 8, 1)
    assert _pts(s) == _e((D(2024, 8, 5), "60000", "0"), (D(2024, 8, 20), "60000", "400"))


def test_calendar_month_with_no_rows_is_a_missing_monthly():
    months = [AUG[0], _m(D(2024, 10, 31), "100000", "0", "100200")]
    s = svc.build([], months)
    assert s.ends_early == D(2024, 9, 1)
    assert _pts(s) == _e((D(2024, 8, 30), "100000", "0"))


def test_link_ignores_decimal_scale():
    days = [
        _d(D(2024, 8, 5), "0.0000", "100000.00", dep="100000"),
        _d(D(2024, 9, 5), "100000.0000", "100200"),
        _d(D(2024, 10, 2), "100200.00", "100300"),  # bridge on a scale-only difference
    ]
    months = [_m(D(2024, 8, 30), "0", "100000", "100000")]
    s = svc.build(days, months)
    assert _pts(s) == _e(
        *AUG_PTS,
        (D(2024, 9, 5), "100000", "200"),
        (D(2024, 10, 2), "100000", "300"),
    )


def test_daily_on_month_end_without_monthly_is_a_point():
    days = AUG[1:] + [_d(D(2024, 9, 30), "100000", "100200")]
    s = svc.build(days, [AUG[0]])
    assert _pts(s) == _e(*AUG_PTS, (D(2024, 9, 30), "100000", "200"))
    assert s.latest.date == D(2024, 9, 30)


def test_bridge_refused_when_l1_has_no_dailies():
    days = AUG[1:] + [_d(D(2024, 10, 2), "100000", "100200")]  # Sep has no rows at all
    s = svc.build(days, [AUG[0]])
    assert _pts(s) == _e(*AUG_PTS)
    assert s.latest.date == D(2024, 8, 30)
    assert s.ends_early is None


def _row_day(day, prev, bal, dep="0"):
    row = _d(day, prev, bal, dep)
    for k in DAY_AMOUNTS:
        if getattr(row, k) is None:
            setattr(row, k, Decimal("0"))
    row.accepted_sha256, row.accepted_at = "a" * 64, NOW
    return row


def _row_month(month_end, a, b, m):
    row = _m(month_end, a, b, m)
    for k in MONTH_AMOUNTS:
        if getattr(row, k) is None:
            setattr(row, k, Decimal("0"))
    row.accepted_sha256, row.accepted_at = "b" * 64, NOW
    return row


def test_series_loads_sources_on_or_before_as_of(db_session):
    db_session.add_all([
        _row_month(D(2024, 8, 30), "0", "100000", "100000"),
        _row_day(D(2024, 8, 5), "0", "100000", dep="100000"),
        _row_day(D(2024, 9, 5), "100000", "100200"),
        _row_month(D(2024, 9, 30), "100000", "0", "100400"),
    ])
    db_session.commit()
    assert [p.date for p in svc.series(db_session).points] == [
        D(2024, 8, 5), D(2024, 8, 30), D(2024, 9, 5), D(2024, 9, 30),
    ]
    assert [p.date for p in svc.series(db_session, as_of=D(2024, 9, 29)).points] == [
        D(2024, 8, 5), D(2024, 8, 30), D(2024, 9, 5),
    ]
    assert svc.series(db_session, as_of=D(2024, 8, 4)).points == ()


def _seed_two_months(db_session):
    db_session.add_all([
        _row_month(D(2024, 8, 30), "0", "100000", "100000"),
        _row_day(D(2024, 8, 5), "0", "100000", dep="100000"),
        _row_day(D(2024, 9, 5), "100000", "100200"),
        _row_month(D(2024, 9, 30), "100000", "0", "100400"),
    ])
    db_session.commit()


def test_series_as_of_equal_to_daily_date_includes_it(db_session):
    _seed_two_months(db_session)
    assert [p.date for p in svc.series(db_session, as_of=D(2024, 9, 5)).points] == [
        D(2024, 8, 5), D(2024, 8, 30), D(2024, 9, 5),
    ]
    assert [p.date for p in svc.series(db_session, as_of=D(2024, 9, 4)).points] == [
        D(2024, 8, 5), D(2024, 8, 30),
    ]


def test_series_as_of_equal_to_month_end_includes_it(db_session):
    _seed_two_months(db_session)
    assert svc.series(db_session, as_of=D(2024, 9, 30)).latest.date == D(2024, 9, 30)
    assert svc.series(db_session, as_of=D(2024, 8, 30)).latest.date == D(2024, 8, 30)
    assert svc.series(db_session, as_of=D(2024, 8, 29)).latest.date == D(2024, 8, 5)


NOV = _m(D(2024, 11, 29), "0", "100000", "100000")
DEC_DAILIES = [
    _d(D(2024, 12, 5), "100000", "100200", dep="0"),
    _d(D(2024, 12, 20), "100200", "100300"),
]


def test_bridge_across_year_boundary():
    jan = _d(D(2025, 1, 3), "100300", "100400")
    s = svc.build(DEC_DAILIES + [jan], [NOV])
    assert s.ends_early is None
    assert [p.date for p in s.points] == [D(2024, 11, 29), D(2024, 12, 5), D(2024, 12, 20), D(2025, 1, 3)]
    assert s.latest.pnl == Decimal("400")


def test_year_boundary_bridge_refused_with_february_daily():
    jan = _d(D(2025, 1, 3), "100300", "100400")
    feb = _d(D(2025, 2, 3), "100400", "100500")
    s = svc.build(DEC_DAILIES + [jan, feb], [NOV])
    assert s.ends_early == D(2024, 12, 1)
    assert [p.date for p in s.points] == [D(2024, 11, 29), D(2024, 12, 5), D(2024, 12, 20)]


def test_unlinked_monthly_hides_daily_on_its_month_end():
    # September's monthly a != August's m: the daily dated on month_end gives way to a monthly that is unusable.
    days = AUG[1:] + [_d(D(2024, 9, 30), "100000", "100200")]
    s = svc.build(days, [AUG[0], _m(D(2024, 9, 30), "99999", "0", "100200")])
    assert _pts(s) == _e(*AUG_PTS)
    assert s.ends_early == D(2024, 9, 1)


def test_current_month_without_monthly_draws_chained_dailies():
    # The everyday live shape: L has its monthly row, L+1 has only dailies so far, nothing after.
    days = AUG[1:] + [
        _d(D(2024, 9, 3), "100000", "100200"),
        _d(D(2024, 9, 10), "100200", "100500"),
        _d(D(2024, 9, 17), "100500", "100800"),
    ]
    s = svc.build(days, [AUG[0]])
    assert _pts(s) == _e(
        *AUG_PTS,
        (D(2024, 9, 3), "100000", "200"),
        (D(2024, 9, 10), "100000", "500"),
        (D(2024, 9, 17), "100000", "800"),
    )
    assert s.latest.date == D(2024, 9, 17)
    assert s.ends_early is None


def test_link_refuses_a_near_miss():
    # A scale-only difference links (see test_link_ignores_decimal_scale); a real 0.0001 difference does not.
    near = "1000.0001"
    # Against the monthly m: Sep's first daily is skipped with the rest of the month, the month-end stays.
    aug = [_m(D(2024, 8, 30), "0", "1000", "1000.0000"), _d(D(2024, 8, 5), "0", "1000", dep="1000")]
    days = aug[1:] + [
        _d(D(2024, 9, 5), near, "1100"),
        _d(D(2024, 9, 12), "1100", "1200"),  # chains from the refused one: still skipped
    ]
    months = [aug[0], _m(D(2024, 9, 30), "1000", "0", "1200")]
    s = svc.build(days, months)
    assert _pts(s) == _e(
        (D(2024, 8, 5), "1000", "0"),
        (D(2024, 8, 30), "1000", "0"),
        (D(2024, 9, 30), "1000", "200"),
    )
    # Against the previous daily's balance: the first daily draws, the near-miss and the later one do not.
    days = aug[1:] + [
        _d(D(2024, 9, 5), "1000", "1100.0000"),
        _d(D(2024, 9, 12), "1100.0001", "1200"),
        _d(D(2024, 9, 19), "1200", "1300"),
    ]
    s = svc.build(days, [aug[0]])
    assert _pts(s) == _e(
        (D(2024, 8, 5), "1000", "0"),
        (D(2024, 8, 30), "1000", "0"),
        (D(2024, 9, 5), "1000", "100"),
    )
    assert s.ends_early is None
