"""The one rule that tells cash from a position."""

import pytest

from app.services.broker_sync.securities import cash_currency


@pytest.mark.parametrize(
    "security_type, symbol, expected",
    [
        ("cash", "CUR:USD", "USD"),
        ("cash", "CUR:GBP", "GBP"),
        ("cash", "VVVT", None),          # a money market fund: type cash, an ordinary ticker
        ("cash", None, None),
        ("cash", "", None),
        ("cash", "CUR:", None),
        ("cash", "CUR:US", None),
        ("cash", "CUR:USDX", None),
        ("cash", "CUR:usd", None),
        ("cash", "cur:USD", None),
        ("cash", " CUR:USD", None),
        ("cash", "CUR:USD\n", None),     # a pattern ending in $ would let this through
        ("cash", "XCUR:USD", None),
        ("cash", "CUR:U1D", None),
        ("etf", "CUR:USD", None),
        ("equity", "CUR:USD", None),
        ("mutual fund", "CUR:USD", None),
        ("Cash", "CUR:USD", None),
        ("cash ", "CUR:USD", None),
        ("", "CUR:USD", None),
        (None, "CUR:USD", None),         # not known is not cash
        (None, None, None),
    ],
)
def test_cash_needs_the_type_and_the_currency_ticker(security_type, symbol, expected):
    assert cash_currency(security_type, symbol) == expected
