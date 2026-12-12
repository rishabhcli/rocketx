"""The ranked build priorities: GEO for the next kit, second dish as soon as R16 allows (pre-ordered)."""
import json

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.pricer import economy, priorities


@pytest.fixture
def engine(tmp_path):
    eng = db.make_engine(f"sqlite:///{tmp_path / 'p.db'}")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def _ins(c, table, **row):
    c.execute(text(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(':' + k for k in row)})"), row)


def _cluster(c, i, node):
    _ins(c, "missions", mission_id=f"AC-asm-{i}", workflow="asset_care", subject_ref=f"asm-{i}", state="OPERATING",
         state_since_tick=100, params_json="{}", created_ms=i, updated_ms=i)
    _ins(c, "assembly_telemetry", assembly_id=f"asm-{i}", tick=200, stream_epoch=0, node_id=node,
         link_tier="high_gain_pass", shape="full", payload_json="{}")


def _live_macro(c):   # the real saturation captured 2026-12-12
    _ins(c, "market_snapshots", snapshot_id="m1", tick=199, source="macro", fetched_ms=1, payload_json=json.dumps(
        {"sectors": {"orbital_compute": {"tick_world_supply": 262.0, "demand_capacity": 95.2,
                                         "base_price_usd": 620.0, "clearing_price_usd": 222.3}}}))


def _geo_program(c):
    _ins(c, "catalog_cache", section="nodes", content_sha256="x", payload_json=json.dumps({"leo_return": {}, "geo_ring": {}}),
         fetched_ms=1)
    _ins(c, "programs", program_hash="h1", mode="flight", phase="ascent", name="asc", source_text="x", params_json="{}",
         envelope_json=json.dumps({"destinations": ["leo_return", "geo_ring"], "payload_t": 13.5}), status="released",
         created_ms=1)


def test_geo_first_when_reachable(engine):
    with engine.begin() as c:
        _geo_program(c)
        r = priorities.recommend(c)
    assert r[0]["action"].startswith("Send the next compute kit to GEO (geo_ring)") and r[0]["priority"] == "high"
    assert "+4" in r[0]["why"] or "+3" in r[0]["why"]           # GEO ~ +40% vs LEO


def test_without_geo_program_ask_s2_first(engine):
    with engine.begin() as c:
        r = priorities.recommend(c)
    assert r[0]["action"].startswith("Qualify a GEO-capable flight program")


def test_dish_waits_then_preorders_before_the_tipping_cluster(engine):
    with engine.begin() as c:
        _geo_program(c)
        _live_macro(c)
        for i in (1, 2, 3):
            _cluster(c, i, "geo_ring")
        r = priorities.recommend(c)
        assert r[1]["action"] == "Second pad + dish after cluster 4"
        # A fourth GEO kit is in flight: order the pad now so its 12-tick build finishes in time.
        _ins(c, "missions", mission_id="LM-D-9-0", workflow="launch_mission", subject_ref="v", state="FUELED",
             state_since_tick=190, params_json=json.dumps({"payload_kind": "compute_kit", "destination_node": "geo_ring"}),
             created_ms=9, updated_ms=9)
        r = priorities.recommend(c)
    assert r[1]["action"].startswith("Request the second pad with ground dish now") and r[1]["priority"] == "high"
    assert r[1]["refs"] == ["metric:payback:second_pad_dish_n4"]


def test_leo_fleet_needs_more_clusters(engine):
    with engine.begin() as c:
        _live_macro(c)
        for i in range(3):
            _cluster(c, i, "leo_return")
        r = priorities.recommend(c)
    assert r[1]["action"] == "Second pad + dish after cluster 6"
    assert r[2]["priority"] == "rule"


def test_priorities_in_economy_feed(engine):
    with engine.begin() as c:
        _geo_program(c)
        e = economy.economy(c)
    assert e["priorities"][0]["rank"] == 1 and "GEO" in e["priorities"][0]["action"]
