"""Named numeric tolerances for broker sync comparisons."""

from __future__ import annotations

from decimal import Decimal

QUANTITY_EQUAL = Decimal("0.00000001")        # two share quantities are the same position
FOUR_DECIMAL_HALF_STEP = Decimal("0.00005")   # how far a four-decimal ledger row can be from its fill
