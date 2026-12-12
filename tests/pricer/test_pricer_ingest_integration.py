"""S1 ingest -> S4 pricer, economy feed and desk inputs, end to end on one SQLite file.

Packets follow the Protocol ICD 5.3 telemetry_pulse example shape and go through the real
ground_segment.ingest.store.ingest_packet (S1), so a change in either side breaks this test.
"""
import json

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.desk import inputs
from ground_segment.ingest import store as ingest
from ground_segment.pricer import economy, process


@pytest.fixture
def engine(tmp_path):
    eng = db.make_engine(f"sqlite:///{tmp_path / 'i.db'}")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def pulse(seq, tick, cash, compute=0.0, fuel=18.25, health=0.99):
    return {"seq": seq, "tick": tick, "kind": "telemetry_pulse", "data": {
        "tick": tick, "cash": cash, "credit_debt": 0.0, "beamed_power_revenue_usd": 0.0,
        "orbital_compute_revenue_usd": compute, "home_spaceport_id": "earth_kourou",
        "home_weather": {"spaceport_id": "earth_kourou", "wind_shear_ms": 11.4, "cloud_cover": 0.28,
                         "lightning_risk": 0.04, "clearance": "clear", "next_clear_eta_ticks": 0},
        "in_transit_count": 0, "command_queue_len": 0,
        "assemblies": [{"assembly_id": "asm-001", "label": "RocketX-Compute-01", "node_id": "leo_return",
                        "in_transit": False, "link_tier": "high_gain_pass", "health": health,
                        "battery_kwh": 420.5, "fuel_t": fuel, "power_ratio": 1.0, "bus_temp_k": 294.3,
                        "has_fault": False}]}}


def _feed(engine, n=40):
    with engine.begin() as c:
        for i in range(n):
            ingest.ingest_packet(c, 0, pulse(1000 + i, 800 + i, 3_421_850.5 - 500 * i, compute=813.0 * i,
                                             fuel=18.25 - 0.1 * i), "ws")


def test_economy_works_from_ingest_alone(engine):
    """No world cache yet: money, revenue, burn and resources still come through from the stream."""
    _feed(engine)
    with engine.begin() as c:
        e = economy.economy(c)
        nev = economy.status_nev(c)
    m = e["money"]
    assert e["tick"] == 839 and m["nev_usd"] is None and m["nev_source"] == "telemetry"
    assert m["cash_usd"] == pytest.approx(3_421_850.5 - 500 * 39)
    assert m["net_burn_per_tick_usd"] == pytest.approx(500.0)
    assert e["revenue"]["per_tick_by_lane"]["b_compute"] == pytest.approx(813.0)
    assert e["resources"]["totals"]["fuel_t"] == pytest.approx(18.25 - 3.9)
    assert e["resources"]["fleet"][0]["label"] == "RocketX-Compute-01"
    assert nev["cash_usd"] == m["cash_usd"] and nev["series"] == []   # NEV chart waits for real NEV (whoami)
    assert e["series"]["cash"][-1][0] == 839                           # cash chart works from telemetry


def test_pricer_samples_once_whoami_arrives(engine):
    _feed(engine)
    with engine.begin() as c:     # S5's world cache writes whoami (shape per the portal example)
        c.execute(text("INSERT INTO world_snapshots (snapshot_id, tick, source, payload_json, fetched_ms) "
                       "VALUES ('w1', 800, 'whoami', :p, 1)"),
                  {"p": json.dumps({"company_id": "co_01", "tick": 800, "cash_usd": 3_421_850.5,
                                    "net_economic_value": 3_421_850.5})})
    out = process.step(engine, process.State())
    assert out["samples"] == 40 and out["payback_rows"] == 6
    with engine.begin() as c:
        e = economy.economy(c)
        assert c.execute(text("SELECT verdict FROM nev_experiments WHERE experiment_id = 'NX-1'")).scalar() == "confirmed"
    assert e["money"]["nev_source"] == "nev_samples" and e["revenue"]["avg_30_ticks_by_lane"]["b_compute"] == 813.0


def test_desk_inputs_from_ingest(engine):
    _feed(engine)
    with engine.begin() as c:
        di = inputs.load(c, our_company="co_01")
    assert di.context.tick == 839 and di.book.liquid_cash == pytest.approx(3_421_850.5 - 500 * 39)
    assert di.context.link_ok == {"leo_return": True}


def test_full_chain_ingest_world_pricer_to_web(engine):
    """S1 ingest + S5 world cache rows -> S4 pricer -> S5 /status and /economy, on one DB."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from ground_segment.web import app as web
    _feed(engine)
    with engine.begin() as c:
        c.execute(text("INSERT INTO world_snapshots (snapshot_id, tick, source, payload_json, fetched_ms) "
                       "VALUES ('w1', 800, 'whoami', :p, 1)"),
                  {"p": json.dumps({"tick": 800, "cash_usd": 3_421_850.5, "net_economic_value": 3_421_850.5})})
        c.execute(text("INSERT INTO world_snapshots (snapshot_id, tick, source, payload_json, fetched_ms) "
                       "VALUES ('t1', 830, 'telemetry_compact', :p, 1)"),
                  {"p": json.dumps({"inventories": {"leo_return": {"lox": 12.0}}})})
    process.step(engine, process.State())
    app = FastAPI()
    app.include_router(web.router)
    app.dependency_overrides[web.get_engine] = lambda: engine
    client = TestClient(app)
    eco = client.get("/economy").json()
    assert eco["money"]["nev_source"] == "nev_samples" and eco["tick"] == 839
    assert eco["resources"]["inventories"] == {"leo_return": {"lox": 12.0}}      # compact snapshot counts
    st = client.get("/status").json()
    assert st["nev"]["nev_usd"] > 0 and st["revenue"]["per_tick_by_lane"]["b_compute"] == pytest.approx(813.0)
    with engine.begin() as c:
        assert inputs.load(c).book.custody == {("leo_return", "lox"): 12.0}
