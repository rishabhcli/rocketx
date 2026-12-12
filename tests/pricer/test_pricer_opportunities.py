"""The market and qualification evidence used to rank the registered first kit."""
import json
from pathlib import Path

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.pricer import opportunities


def seed(conn, table, **row):
    keys = ", ".join(row)
    binds = ", ".join(":" + key for key in row)
    conn.execute(text(f"INSERT INTO {table} ({keys}) VALUES ({binds})"), row)


@pytest.fixture
def conn(tmp_path):
    engine = db.make_engine(f"sqlite:///{tmp_path / 'economy.db'}")
    db.bootstrap(engine)
    with engine.begin() as connection:
        yield connection
    engine.dispose()


@pytest.fixture
def quoted(conn):
    catalog = json.loads((Path(__file__).parent / "fixtures/live/catalog.json").read_text())
    for name in ("modules", "earth_spaceports", "economy", "spot_prices_by_hub"):
        seed(conn, "catalog_cache", section=name, content_sha256="test",
             payload_json=json.dumps(catalog[name]), fetched_ms=1)
    seed(conn, "catalog_cache", section="nodes", content_sha256="test", fetched_ms=1,
         payload_json='[{"id":"sso_polar","collision_risk_pct":0}]')
    seed(conn, "catalog_cache", section="tick", content_sha256="test", fetched_ms=1, payload_json="100")
    seed(conn, "twin_calibrations", calibration_id="c", hitl_qual_ref="test", twin_run_id="t",
         diff_json="{}", constants_json="{}", verdict="locked", created_ms=1)
    seed(conn, "assembly_telemetry", assembly_id="starter", tick=100, stream_epoch=0, node_id="earth_esrange",
         link_tier="high_gain_pass", shape="full", health=1, in_transit=0, has_fault=0, fuel_t=0,
         blueprint_id=opportunities.STARTER_BLUEPRINT, payload_json="{}")
    seed(conn, "telemetry", stream_epoch=0, tick=100, seq=100, cash_usd=2_000_000,
         credit_debt_usd=200_000, payload_json="{}")
    seed(conn, "world_snapshots", snapshot_id="w", tick=99, source="whoami", fetched_ms=1,
         payload_json='{"home_spaceport_id":"earth_esrange"}')
    seed(conn, "market_snapshots", snapshot_id="m", tick=99, source="macro", fetched_ms=1,
         payload_json='{"orbital_compute":{"q_world":262,"q_cap":95.2}}')
    for t in (70, 80, 90):
        seed(conn, "market_snapshots", snapshot_id=f"m{t}", tick=t, source="macro", fetched_ms=1,
             payload_json='{"orbital_compute":{"q_world":100,"q_cap":95.2}}')
    for mode, node, blueprint, status, mass in (
        ("flight", "sso_polar", opportunities.STARTER_BLUEPRINT, "released", 10.1),
        ("site", "sso_polar", opportunities.KIT_BLUEPRINT, "released", 10.1),
        ("flight", "geo_ring", opportunities.STARTER_BLUEPRINT, "qualifying", 13.5),
    ):
        env = {"destination_node": node, "blueprint_id": blueprint, "spaceport_id": "earth_esrange",
               "payload_mass_t_max": mass, "launch_azimuth_deg": 0}
        seed(conn, "programs", program_hash=f"{mode}-{node}", mode=mode, phase="ascent" if mode == "flight" else "site",
             name=mode, source_text="test", params_json="{}", envelope_json=json.dumps(env), status=status, created_ms=1)
    [held] = opportunities.compute_options(conn)
    assert held["destination_node"] == "sso_polar" and not held["eligible"]
    assert held["costs"]["fuel_usd"] > 0 and held["costs"]["insured_kit_usd"] == pytest.approx(199_962)
    seed(conn, "receipts", stream_epoch=0, seq=91, tick=91, ok=1, summary="fuel", payload_json="{}")
    def quote():
        return opportunities.record_quote(conn, "receipt:0:91", "sso_polar", 100000, 0, 10000)
    assert quote() is None  # unrelated or uncorrelated receipt
    seed(conn, "batches", batch_id="m:test:fuel:1", step="fuel", attempt=1, status="confirmed",
         created_ms=1, updated_ms=1, actions_json=json.dumps([{"kind":"spot_trade","node_id":"earth",
                                                               "commodity":"lox","delta_tonnes":415}]))
    seed(conn, "batch_actions", batch_id="m:test:fuel:1", action_index=0, kind="spot_trade", subject_id="lox",
         receipt_epoch=0, receipt_seq=91, receipt_ok=1)
    assert quote()
    return conn


def improve_market(conn):
    conn.execute(text("""UPDATE market_snapshots SET payload_json='{"orbital_compute":{"q_world": 100,"q_cap": 95.2}}'"""))


def test_nominal_payback_can_hide_a_loss(quoted):
    [option] = opportunities.compute_options(quoted)
    assert option["payback_ticks"] < 600
    assert not option["eligible"]
    assert option["downside_net_usd"] < 0


@pytest.mark.parametrize("sql", [
    "UPDATE batches SET status='partial'",
    "UPDATE catalog_cache SET payload_json='70' WHERE section='tick'",
    """UPDATE catalog_cache SET payload_json='[{"id":"sso_polar","collision_risk_pct": 100}]' WHERE section='nodes'""",
    "UPDATE assembly_telemetry SET blueprint_id=NULL",
    "UPDATE assembly_telemetry SET tick=80",
    "UPDATE assembly_telemetry SET fuel_t=10",
    "UPDATE programs SET envelope_json=replace(envelope_json, 'launch_azimuth_deg','other')",
])
def test_unsafe_or_incomplete_evidence_blocks_spend(quoted, sql):
    improve_market(quoted)
    quoted.execute(text(sql))
    assert not opportunities.compute_options(quoted)[0]["eligible"]


def test_sso_quote_preserves_cushion_and_cannot_be_used_after_staleness(quoted):
    conn = quoted
    improve_market(conn)
    [ready] = opportunities.compute_options(conn)
    assert ready["eligible"] and ready["cost_usd"] == pytest.approx(309_962)
    seed(conn, "missions", mission_id="CX-D-1-0", workflow="capex", subject_ref="pad", state="ORDERED",
         state_since_tick=100, params_json='{"max_spend_usd":1000000}', created_ms=1, updated_ms=1)
    [reserved] = opportunities.compute_options(conn)
    assert reserved["free_cash_usd"] == 200_000 and not reserved["eligible"]
    conn.execute(text("INSERT INTO stream_cursor (id, stream_epoch, last_seq, last_tick, updated_ms) VALUES (1, 0, 130, 130, 1)"))
    [stale] = opportunities.compute_options(conn)
    assert not stale["eligible"] and stale["cost_usd"] is None


def _kit_mission(conn, mid, state, **params):
    seed(conn, "missions", mission_id=mid, workflow="launch_mission", subject_ref=mid, state=state,
         state_since_tick=90, params_json=json.dumps({"payload_kind": "compute_kit", **params}),
         created_ms=1, updated_ms=1)


def _repeat_holds(conn):
    return [r for r in opportunities.compute_options(conn)[0]["hold_reasons"] if "before repeating" in r]


def test_a_kit_mission_that_failed_before_launch_is_not_a_repeat(quoted):
    # live LM-D-51-0: FAILED at the build step (receipt:9:4499), no kit ever flew; it held the first kit forever
    _kit_mission(quoted, "LM-D-51-0", "FAILED", last_error="build receipt not ok")
    assert _repeat_holds(quoted) == []


@pytest.mark.parametrize("state,params", [
    ("FAILED", {"flight_ref": "flight:flt-1"}),     # flew, then lost or failed to deploy
    ("COMPLETE", {"flight_ref": "flight:flt-2"}),
    ("OPERATING", {}),
    ("DEPLOYED", {}),
    ("LOST", {}),
])
def test_a_kit_that_flew_still_makes_the_next_one_a_repeat(quoted, state, params):
    _kit_mission(quoted, "LM-D-9-0", state, **params)
    assert len(_repeat_holds(quoted)) == 2


def test_a_kit_dropped_before_launch_is_not_a_repeat(quoted):
    # live LM-D-72-0: a kit mission whose kit was dropped (admin drop-kit) flew to orbit empty (flight_ref set)
    _kit_mission(quoted, "LM-D-72-0", "COMPLETE", flight_ref="flight:flt-42761", kit_dropped=True)
    assert _repeat_holds(quoted) == []
