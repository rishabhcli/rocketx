"""research/10 §8 acceptance: payback formulas reproduce plan_math [E2]/[E3]."""
import json

import pytest

from ground_segment.pricer import payback as pb


def test_pass_fractions():
    assert pb.pass_fraction(1) == pytest.approx(0.6556, abs=1e-4)
    assert pb.pass_fraction(2) == 1.0


def test_junction_derate():
    assert pb.junction(300) == 1.0 and pb.junction(360) == pytest.approx(0.5)
    assert pb.junction(200) == 0.0 and pb.junction(400) == 0.0


@pytest.mark.parametrize("duty,one,two", [(1.0, 1791, 2702), (0.66, 1190, 1803), (0.449, 813, 1235)])
def test_cluster_revenue_matches_e2(duty, one, two):
    assert pb.cluster_revenue(1, 1, duty) == pytest.approx(one, abs=1)
    assert pb.cluster_revenue(1, 2, duty) == pytest.approx(two, abs=1)


def test_rival_supply_matches_e2():
    assert pb.cluster_revenue(1, 2, 1.0, q_rival=22.5) == pytest.approx(2335, abs=1)


@pytest.mark.parametrize("n,dish,pad", [(1, 274.3, 987.6), (2, 144.4, 519.9), (3, 101.3, 364.5)])
def test_dish_payback_matches_e3(n, dish, pad):
    gain = pb.dish_gain(n, 1.0)
    assert pb.payback(250_000, gain) == pytest.approx(dish, abs=0.1)
    assert pb.payback(900_000, gain) == pytest.approx(pad, abs=0.1)


def test_null_payback_when_no_revenue():
    assert pb.payback(900_000, 0.0) is None
    assert pb.payback(900_000, -5.0) is None


def test_build_rows_keys_and_sources():
    rows = pb.build_rows(tick=120, inputs=pb.Inputs(cluster_capex_usd=1_200_000, q_world_compute=9.0,
                                                    q_cap_compute=90.0, macro_tick=118))
    keys = [r["option_key"] for r in rows]
    assert keys == [pb.LEO_KEY, pb.GEO_KEY] + \
        [f"second_pad_dish_n{n}" for n in range(1, 7)] + ["starter_reflight"]
    for r in rows:
        assert r["tick"] == 120 and r["lane"] in ("a_launch", "b_compute")
        src = json.loads(r["inputs_json"])
        for v in src.values():
            assert v["source"] in ("catalog", "macro@118", "assumed") or v["source"].startswith("receipt:")
    pad = next(r for r in rows if r["option_key"] == "second_pad_dish_n2")
    assert pad["capex_usd"] == 900_000 and pad["payback_ticks"] > 0
    assert json.loads(rows[0]["inputs_json"])["capex_usd"]["source"] == "catalog"
    bare = pb.build_rows(tick=1, inputs=pb.Inputs())
    assert json.loads(bare[0]["inputs_json"])["capex_usd"]["source"] == "assumed"   # no catalog yet


def test_dish_rows_use_real_duty_not_100_percent():
    rows = pb.build_rows(1, pb.Inputs(q_world_compute=0.0, q_cap_compute=90.0, macro_tick=1))
    n2 = next(r for r in rows if r["option_key"] == "second_pad_dish_n2")
    assert json.loads(n2["inputs_json"])["duty"] == {"value": pb.LEO_DUTY, "source": "assumed"}   # first SSO kit
    assert n2["payback_ticks"] == pytest.approx(12 + 900_000 / ((1 - pb.pass_fraction(1)) * pb.cluster_revenue(2, 2, pb.LEO_DUTY)), abs=0.1)
    leo = pb.build_rows(1, pb.Inputs(cluster_duties=[pb.LEO_DUTY, pb.LEO_DUTY]))
    assert json.loads(leo[3]["inputs_json"])["duty"]["source"] == "asset_care"


def test_clusters_needed_for_the_dish_rule():
    assert pb.clusters_for_dish(1.0) == 2          # plan_math [E3] at duty 1.0, no rivals
    assert pb.clusters_for_dish(0.61) == 3 and pb.clusters_for_dish(0.43) == 4   # old Earth-bus duties
    # Live 2026-12-12: compute saturated (262 PFLOP/tick vs demand capacity 95.2) with the real kit duties
    assert pb.clusters_for_dish(pb.GEO_DUTY, q_rival=262.0, q_cap=95.2) == 5
    assert pb.clusters_for_dish(pb.LEO_DUTY, q_rival=262.0, q_cap=95.2) == 6
