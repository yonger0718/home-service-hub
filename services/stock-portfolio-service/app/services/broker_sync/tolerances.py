"""Named numeric tolerances for broker sync comparisons."""

from __future__ import annotations

from decimal import Decimal

QUANTITY_EQUAL = Decimal("0.00000001")        # two share quantities are the same position
FOUR_DECIMAL_HALF_STEP = Decimal("0.00005")   # how far a four-decimal ledger row can be from its fill
# The source's amount is in whole cents; price x quantity is not. One trade's two figures differ by half a cent
# at most, and so do the ledger's cash (which sums price x quantity) and the source's, per trade.
AMOUNT_HALF_CENT = Decimal("0.005")
