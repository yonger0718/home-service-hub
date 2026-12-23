"""What kind of thing a source security is. One rule, used by the position comparison and by the row kinds."""

from __future__ import annotations

import re

CASH_TYPE = "cash"
# The source's own form for a currency held as cash. Its type "cash" also covers money market funds, and those
# carry an ordinary ticker; a fund is a position and is never taken for cash.
_CASH_TICKER = re.compile(r"CUR:([A-Z]{3})")


def cash_currency(security_type: str | None, symbol: str | None) -> str | None:
    """The currency a security stands for when it is plain cash; None for everything else.

    Cash needs both: the source's type ``cash`` and a ticker of the form ``CUR:XXX``, each exactly as the source
    sends it. A missing type is not cash: callers that must not guess look at ``security_type is None`` first.
    """
    if security_type != CASH_TYPE or not isinstance(symbol, str):
        return None
    match = _CASH_TICKER.fullmatch(symbol)
    return match.group(1) if match else None
