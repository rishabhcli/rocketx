"""The desk's pricing must agree with the economy's source of truth (research/calc/plan_math.py,
research/13 section 9.1). If the economy changes a formula, this fails until both agree."""
import importlib.util
import math
import pathlib

import pytest

from ground_segment.desk import constants as C
from ground_segment.desk import pricer

_spec = importlib.util.spec_from_file_location(
    "plan_math", pathlib.Path(__file__).resolve().parents[1] / "research" / "calc" / "plan_math.py")
pm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pm)


@pytest.mark.parametrize("curve", sorted(C.EXPORT_CURVES))
@pytest.mark.parametrize("q", [0.0, 10.0, 90.0, 400.0])
def test_export_curve_matches(curve, q):
    cap = C.EXPORT_CURVES[curve]["q_cap_start"]
    base = C.EXPORT_CURVES[curve]["p_base"]
    assert pricer.export_price(curve, q, cap) == pytest.approx(pm.export_price(base, q, cap))


@pytest.mark.parametrize("cost,p,carry", [(100_000, 0.9, 0), (250_000, 0.75, 300), (50_000, 0.99, 1200), (1, 0.05, 0)])
def test_rfp_floor_matches(cost, p, carry):
    a, b = pricer.rfp_ask_floor(cost, p, carry), pm.rfp_ask_floor(cost, p, carry_ticks=carry)
    assert (math.isinf(a) and math.isinf(b)) or a == pytest.approx(b)


def test_insurance_and_credit_hurdles_match():
    assert C.INSURANCE_PREMIUM / C.INSURANCE_PAYOUT == pytest.approx(0.08 / 0.45)
    assert not pricer.should_insure(0.17) and pricer.should_insure(0.18)
    # [E4]: a draw pays only if return/tick / principal > 0.00015 + 0.02 / payback
    hurdle = 0.00015 + 0.02 / 600
    assert pricer.credit_clears_hurdle(hurdle * 1.01 * 1e6, 1e6, 600)
    assert not pricer.credit_clears_hurdle(hurdle * 0.99 * 1e6, 1e6, 600)


def test_orbital_value_matches_e7():
    # V_orbit = P_ask_earth + C_flight / payload_t
    assert pricer.orbital_value(1_070, 1_000_000, 13.5) == pytest.approx(1_070 + 1_000_000 / 13.5)
