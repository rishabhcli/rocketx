"""S4 code against REAL Space Race payloads captured by `python -m ground_segment.pricer.capture`.

Each test skips until its fixture exists in tests/pricer/fixtures/live/. Once captured, these turn the
[CONFIRM] field-name guesses in desk/snapshots.py, pricer/prices.py, pricer/kit.py and pricer/nev.py
into checked facts: a failure here names the field to fix.
"""
import copy
import json
import pathlib

import httpx
import pytest

from ground_segment.desk import desk, executor, inputs, risk, sim, snapshots
from ground_segment.desk.playbook import Context
from ground_segment.pricer import capture, kit, prices

LIVE = pathlib.Path(__file__).parent / "fixtures" / "live"


def live(name):
    f = LIVE / f"{name}.json"
    if not f.exists():
        f = LIVE / f"{name}.0.json"          # multi-round captures save name.<round>.json
    if not f.exists():
        pytest.skip(f"no live fixture {f.name}: run python -m ground_segment.pricer.capture with the match URL")
    return json.loads(f.read_text())


# ---- the capture tool itself (offline) ----------------------------------------

def test_capture_writes_fixtures_and_never_secrets(tmp_path):
    def handler(req):
        if req.url.path == "/v1/market/macro":
            return httpx.Response(200, json={"orbital_compute": {"q_world": 4.5, "q_cap": 90}})
        if req.url.path == "/v1/leaderboard":
            return httpx.Response(200, json={"leaderboard": [{"rank": 1, "token": "sr-abcdef1234"}]})
        return httpx.Response(404, json={"error": "not_found"})
    assert "Authorization" not in str(capture.ENDPOINTS)
    with pytest.raises(RuntimeError, match="sr-"):
        capture.capture("http://sim.test", out=tmp_path, client=httpx.Client(transport=httpx.MockTransport(handler)))
    def clean(req):
        return handler(req) if req.url.path != "/v1/leaderboard" else httpx.Response(200, json={"leaderboard": []})
    s = capture.capture("http://sim.test", out=tmp_path, client=httpx.Client(transport=httpx.MockTransport(clean)))
    assert s["macro#0"] == 200 and (tmp_path / "macro.json").exists() and not (tmp_path / "catalog.json").exists()


# ---- real payloads ---------------------------------------------------------------

def test_live_macro_parses_into_four_curves():
    m = live("macro")
    curves = snapshots.macro(m)
    assert set(curves) == {"beamed_energy", "orbital_compute", "zero_g_manufacturing", "rare_metals"}, \
        f"macro keys seen: {sorted(m)[:20]}"
    assert all(c.q_cap > 0 for c in curves.values())
    assert prices.export_price(m) is not None and len(prices.export_prices(m)) == 4


def test_live_catalog_has_every_kit_module_with_mass_and_cost():
    cat = live("catalog")
    specs = kit.parse_modules(cat)
    missing = set(kit.KIT_KINDS) - set(specs)
    assert not missing, f"kit modules not found; catalog top-level keys: {sorted(cat)[:20]}"
    bad = {k: s.raw for k, s in specs.items() if s.dry_mass_t is None or s.cost_usd is None}
    assert not bad, f"mass/cost field names differ, e.g. {next(iter(bad.items()))}"
    p = kit.plan(specs, kit.size_counts(specs), cash_usd=4_000_000)
    assert p.mass_t and p.cost_usd and not p.vacuum_only


def test_live_catalog_spot_prices_present():
    cat = live("catalog")
    assert "spot_prices_by_hub" in cat or "economy" in cat, sorted(cat)[:20]


def test_live_orderbook_parses():
    ob = live("orderbook")
    orders, trades = snapshots.orderbook(ob)
    assert all(o.side in ("buy", "sell") and o.limit_price > 0 for o in orders)
    assert isinstance(trades, list)
    grouped = inputs._orderbooks(ob)
    assert all(len(k) == 2 for k in grouped)


def test_live_rfps_and_leaderboard_parse():
    rf = snapshots.rfps(live("rfps"))
    assert all(r.ceiling > 0 and r.bid_deadline_tick >= 0 for r in rf)
    lb = snapshots.leaderboard(live("leaderboard"))
    assert isinstance(lb, list)


def test_live_schema_matches_desk_action_fields():
    sch = json.dumps(live("schema"))
    for kind, (required, optional) in executor.ACTION_FIELDS.items():
        assert kind in sch, f"{kind} not in /v1/schema"
        for f in required | optional:
            assert f'"{f}"' in sch, f"{kind}.{f} not found in /v1/schema"


def test_desk_runs_on_live_market_data():
    """Replay the captured market through the real desk with a stage-2 book; every guardrail must hold."""
    ob, mc = live("orderbook"), live("macro")
    rf = live("rfps")
    snap = desk.Snapshots(orderbooks=inputs._orderbooks(ob), macro=mc, rfps=rf)
    nodes = {k[0] for k in snap.orderbooks}
    ctx = Context(tick=1, link_ok={n: True for n in nodes}, macro=snapshots.macro(mc))
    cfg = risk.DeskConfig(tier2_unlocked=True)
    book = risk.Book(liquid_cash=4_000_000, revenue_assets=2)
    pre = copy.deepcopy(book)
    res = desk.tick(snap, ctx, cfg, book)
    assert sim.invariants(pre, cfg, ctx, res, stale=False, pending=False, endgame=False) == []


def test_simulator_calibrates_from_live_data():
    cat, mc = live("catalog"), live("macro")
    sc = sim.calibrated_scenario(cat, mc)
    w = sim.run(sc, ticks=100)
    assert w.violations == []
