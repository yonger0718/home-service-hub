from decimal import Decimal as D

import pytest

from app.services.reward_math import ESTIMATE_LIMIT, EstimateOutOfRange, Slot, allot, apply_rounding, estimate


def est(**kw):
    base = dict(method="percent", rate=None, fixed_amount=None, unit_spend=None,
                txn_rounding="keep", amount=D("0"))
    base.update(kw)
    return estimate(**base)


def test_estimate_percent():
    assert est(rate=D("1.2"), amount=D("512")) == D("6.1440")
    assert est(rate=D("1.2"), amount=D("512"), txn_rounding="round") == D("6")


def test_estimate_per_unit_floor():
    assert est(method="per_unit", unit_spend=D("20"), amount=D("1999"), txn_rounding="floor") == D("99")


def test_estimate_per_unit_multiplier_and_spend_rounding():
    base = dict(method="per_unit", unit_spend=D("1"), unit_reward=D("3"), txn_rounding="keep")
    assert est(**base, amount=D("213.58"), spend_rounding="round") == D("642.0000")
    assert est(**base, amount=D("213.58"), spend_rounding="floor") == D("639.0000")
    assert est(**base, amount=D("213.58"), spend_rounding="ceil") == D("642.0000")
    assert est(**base, amount=D("213.49"), spend_rounding="round") == D("639.0000")
    assert est(**base, amount=D("213.58"), spend_rounding="keep") == D("640.7400")


@pytest.mark.parametrize("amount,unit_spend,txn_rounding", [
    (D("100"), D("30"), "keep"),
    (D("100"), D("30"), "floor"),
    (D("100"), D("30"), "ceil"),
    (D("100"), D("30"), "round"),
    (D("1999"), D("20"), "floor"),
    (D("213.58"), D("1"), "keep"),
    (D("10"), D("3"), "keep"),
])
def test_estimate_per_unit_defaults_match_legacy(amount, unit_spend, txn_rounding):
    legacy = apply_rounding(abs(amount) / unit_spend, txn_rounding)
    assert est(method="per_unit", unit_spend=unit_spend, amount=amount, txn_rounding=txn_rounding) == legacy
    assert est(
        method="per_unit", unit_spend=unit_spend, unit_reward=None, spend_rounding="keep",
        amount=amount, txn_rounding=txn_rounding,
    ) == legacy


def test_estimate_per_unit_default_units_keep_full_precision():
    """The unit count is not cut to four places before the per-transaction rounding: 49.999 / 20 = 2.49995 rounds
    to 2 (four places first would give 2.5 → 3), and 60.0002 / 20 = 3.00001 rounds up to 4 (not 3)."""
    base = dict(method="per_unit", unit_spend=D("20"))
    assert est(**base, amount=D("-49.999"), txn_rounding="round") == D("2.0000")
    assert est(**base, amount=D("-60.0002"), txn_rounding="ceil") == D("4.0000")
    assert est(**base, amount=D("-60.0002"), txn_rounding="ceil", unit_reward=D("1"), spend_rounding="keep") == D("4.0000")


def test_estimate_per_unit_refund_sign():
    base = dict(method="per_unit", unit_spend=D("1"), unit_reward=D("3"), txn_rounding="keep")
    assert est(**base, amount=D("213.58"), spend_rounding="round", refund_of=D("-213.58")) == D("-642.0000")
    assert est(**base, amount=D("213.58"), spend_rounding="floor", refund_of=D("-213.58")) == D("-639.0000")


def test_estimate_unknown_spend_rounding_raises():
    with pytest.raises(ValueError, match="unknown rounding mode"):
        est(method="per_unit", unit_spend=D("1"), unit_reward=D("3"), spend_rounding="bogus", amount=D("100"))


def test_estimate_out_of_range_raises_for_all_methods_and_refunds():
    with pytest.raises(EstimateOutOfRange):
        est(method="per_unit", unit_spend=D("1"), unit_reward=D("100000000"), amount=D("-100000000"))
    # Operands near 1e16 would trigger decimal.InvalidOperation in quantize if not guarded first.
    with pytest.raises(EstimateOutOfRange):
        est(method="per_unit", unit_spend=D("1"), unit_reward=D("9999999999999999"), amount=D("-9999999999999999"))
    with pytest.raises(EstimateOutOfRange):
        est(method="per_unit", unit_spend=D("0.0001"), spend_rounding="round", amount=D("-1e25"))
    with pytest.raises(EstimateOutOfRange):
        est(method="percent", rate=D("100000000"), amount=D("-10000000000"))
    # Rounding up into ESTIMATE_LIMIT is also rejected.
    with pytest.raises(EstimateOutOfRange):
        est(method="per_unit", unit_spend=D("1"), amount=D("-9999999999999999.6"), txn_rounding="round")
    # Refund path raises the same way.
    with pytest.raises(EstimateOutOfRange):
        est(method="per_unit", unit_spend=D("1"), unit_reward=D("100000000"),
            amount=D("100000000"), refund_of=D("-100000000"))
    # Just under ESTIMATE_LIMIT still returns.
    just_under = D("9999999999999999.9999")
    assert just_under < ESTIMATE_LIMIT
    assert est(method="per_unit", unit_spend=D("1"), unit_reward=D("1"), amount=-just_under) == just_under


def test_estimate_fixed():
    assert est(method="fixed", fixed_amount=D("50"), amount=D("10")) == D("50")


def test_estimate_refund_negative_and_prorated_fixed():
    assert est(method="fixed", fixed_amount=D("50"), amount=D("300"), refund_of=D("1200")) == D("-12.5000")
    assert est(rate=D("2"), amount=D("300"), refund_of=D("1200")) == D("-6.0000")


def S(k, e, f=None):
    return Slot(key=k, estimate=D(e), frozen=None if f is None else D(f))


def run(slots, cap=None, ext="0", tr="keep"):
    return allot(slots, cap=None if cap is None else D(cap), external_used=D(ext), total_rounding=tr)


def test_allot_uncapped_passes_estimates():
    assert run([S(1, "5"), S(2, "-2")]) == {1: D("5"), 2: D("-2")}


def test_allot_cap_in_order():
    assert run([S(1, "60"), S(2, "60"), S(3, "60")], cap="100") == {1: D("60"), 2: D("40"), 3: D("0")}


def test_allot_frozen_counts_first():
    assert run([S(1, "0", "80"), S(2, "60")], cap="100") == {2: D("20")}


def test_allot_external_used():
    assert run([S(1, "30")], cap="100", ext="90") == {1: D("10")}


def test_allot_negative_in_full_raises_remaining():
    assert run([S(1, "100"), S(2, "-20"), S(3, "50")], cap="100") == {1: D("100"), 2: D("-20"), 3: D("20")}


def test_allot_total_rounding_delta_on_last_estimated():
    assert run([S(1, "1.4"), S(2, "1.4"), S(3, "1.4")], tr="round") == {1: D("1.4"), 2: D("1.4"), 3: D("1.2")}


def test_allot_total_rounding_never_exceeds_cap():
    out = run([S(1, "6.6"), S(2, "3.3")], cap="10", tr="ceil")
    assert out == {1: D("6.6"), 2: D("3.4")}
    assert sum(out.values()) <= D("10")


def test_allot_no_estimated_no_adjustment():
    assert run([S(1, "0", "5.5")], tr="round") == {}


def test_allot_negative_delta_stops_at_zero():
    assert run([S(1, "0.3"), S(2, "0.3")], tr="floor") == {1: D("0.3"), 2: D("0")}


def test_allot_rounding_clamped_to_cap():
    assert run([S(1, "0", "9.6"), S(2, "0.4")], cap="10", tr="ceil") == {2: D("0.4")}
    slots = [S(1, "0", "9.7"), S(2, "0.2")]
    assert run(slots, cap="10", tr="round") == {2: D("0.3")}
    assert run(slots, cap="9.8", tr="round") == {2: D("0.1")}
