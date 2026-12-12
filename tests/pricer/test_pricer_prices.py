import pytest

from ground_segment.pricer.prices import crowding, export_price, export_prices

FLAT = {"orbital_compute": {"q_world": 4.5, "q_cap": 90}, "rare_metals": {"q_world": 50, "q_cap": 135}}
NESTED = {"batch_clearing_interval_ticks": 1, "clearing_fee_bps": 50,
          "curves": {"orbital_compute": {"Q_world": 4.5, "Q_cap": 90}}}


def test_compute_price_matches_e1():
    assert export_price(FLAT) == pytest.approx(600.5, abs=0.1)        # plan_math [E1]: Q=4.5
    assert export_price(NESTED) == pytest.approx(600.5, abs=0.1)


def test_commodity_on_index_curve():
    assert export_price(FLAT, "rare_metals", "pgms") == pytest.approx(84_627, abs=1)   # [E1] pgms Q=50
    assert export_price(FLAT, "rare_metals", "refined_rare") < export_price(FLAT, "rare_metals", "pgms")


def test_our_own_supply_moves_price():
    assert export_price(FLAT, extra_q=9.0) < export_price(FLAT)


def test_missing_curve_is_none_not_a_guess():
    assert export_price({}, "beamed_energy") is None
    assert export_price({"beamed_energy": {"price": 470.0}}, "beamed_energy") == 470.0
    assert export_price({"beamed_energy": {"price": 470.0}}, "beamed_energy", extra_q=1) is None


def test_export_prices_digest():
    d = export_prices(FLAT)
    assert set(d) == {"orbital_compute", "rare_metals"}
    assert d["orbital_compute"]["crowding"] == pytest.approx(0.05)
    assert set(d["rare_metals"]["commodities"]) == {"refined_rare", "thorium_isotopes", "pgms"}
    assert crowding(FLAT, "beamed_energy") is None
