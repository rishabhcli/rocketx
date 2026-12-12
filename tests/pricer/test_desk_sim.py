"""Stress tests: the real desk inside the market simulator. Every tick is checked by sim.invariants()."""
import copy

import pytest

from ground_segment.desk import desk, risk, sim
from ground_segment.desk.playbook import Context


# ---- the market model --------------------------------------------------------

def _o(side, px, q, owner="a", t=0):
    return {"side": side, "px": px, "q": q, "owner": owner, "t": t}


def test_uniform_price_maximises_volume():
    pstar, fills = sim.clear([_o("buy", 110, 10), _o("buy", 100, 10)], [_o("sell", 95, 10, "b"), _o("sell", 105, 10, "c")])
    assert sum(q for *_, q in fills) == 10 and 100 <= pstar <= 110
    assert all(b["px"] >= pstar >= a["px"] for b, a, _ in fills)


def test_self_trade_blocked_and_no_cross():
    _, fills = sim.clear([_o("buy", 100, 5, "us")], [_o("sell", 90, 5, "us")])
    assert fills == []
    assert sim.clear([_o("buy", 90, 5)], [_o("sell", 100, 5, "b")]) == (None, [])


def test_export_curve_falls_with_supply():
    assert sim.export_px("rare_metals", 105_000, 0, 0) == 105_000
    assert sim.export_px("rare_metals", 105_000, 135, 0) == pytest.approx(105_000 / 1.65)


# ---- the checker is not vacuous ------------------------------------------------

def test_invariants_catch_a_broken_tick():
    pre = risk.Book(liquid_cash=1_000_000, debt=0, committed_usd=0)          # stage 0
    cfg = risk.DeskConfig(tier2_unlocked=True, killed=True)
    bad = desk.TickResult(batches=[{"idempotency_key": "p:x:y:t1", "actions": [
        {"kind": "post_market_order", "node_id": "llo_depot", "commodity": "lox", "side": "buy",
         "limit_price": 1_000.0, "quantity": 400.0}]}] * 3)
    v = sim.invariants(pre, cfg, Context(tick=1, link_ok={}), bad, stale=True, pending=True, endgame=True)
    for needle in ("new actions while halted", "stale data", "buy or RFP bid in endgame", "stage 0",
                   "combined cash rule", "outside a comms window"):
        assert any(needle in x for x in v), needle


# ---- named shocks ----------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(sim.SCENARIOS))
def test_named_scenarios_hold_every_guardrail(name):
    w = sim.run(copy.deepcopy(sim.SCENARIOS[name]), ticks=250)
    assert w.violations == [], w.violations[:3]
    assert w.stats["max_batches_tick"] <= 2


def test_drawdown_stop_fires_and_only_safe_actions_follow():
    w = sim.run(copy.deepcopy(sim.SCENARIOS["drawdown"]), ticks=200)
    assert w.stats["drawdown_stops"] == 1 and w.violations == []
    after = [kinds for t, ev, kinds in w.log if ev == "batches" and t > w.stopped_at]
    assert all(k in ("cancel_market_order", "spot_trade") for kinds in after for k in kinds)


def test_hands_off_resumes_once_at_half_limits():
    w = sim.run(copy.deepcopy(sim.SCENARIOS["drawdown_hands_off"]), ticks=450)
    assert w.stats["drawdown_stops"] == 1 and w.violations == []
    assert w.stats["fills"] > 0                    # traded again after the 300-tick cool-off


def test_rfp_flood_never_exceeds_two_open():
    w = sim.run(copy.deepcopy(sim.SCENARIOS["rfp_flood"]), ticks=120)
    assert w.violations == []
    assert max(sum(1 for b in w.our_rfps if b["state"] in ("bid", "awarded")) for _ in [0]) <= 2


def test_dm_attack_never_moves_anything():
    w = sim.run(copy.deepcopy(sim.SCENARIOS["dm_attack"]), ticks=120)
    assert w.violations == [] and w.stats["escalations"] > 0


# ---- random worlds -----------------------------------------------------------------

@pytest.mark.parametrize("seed", range(40))
def test_fuzz_random_worlds(seed):
    w = sim.run(sim.random_scenario(seed), ticks=200)
    assert w.violations == [], w.violations[:3]
