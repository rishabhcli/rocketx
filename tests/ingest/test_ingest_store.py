"""S1 ingest: packet persistence, typed fan-out and hello handling (research/13 section 4, research/10 section 1).

Fixtures F1, F2 and F6 are copied verbatim from research/14 section 8.
"""
import copy
import logging

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.ingest import store

F1 = {"seq": 5120, "tick": 940, "kind": "flight_playback", "data": {"id": "flt-0007", "tick": 940, "company_id": "co-a1b2c3", "company_name": "Apoapsis Inc.", "assembly_id": "asm_starter_lifter_1", "assembly_label": "Apo-Lifter-01", "body_id": "earth", "from_node": "earth_cape_canaveral", "to_node": "leo_return", "phase": "ascent", "outcome": "rud", "diagnostic": "RUD at T+71.5s: dynamic pressure 55.2 kPa exceeded max_q_limit 54.0 kPa", "flight_time_s": 71.5, "peak_q_pa": 55200.0, "peak_mach": 1.8, "peak_g_load": 2.3, "peak_heat_wm2": 900.0, "achieved_apoapsis_m": 0.0, "achieved_periapsis_m": 0.0, "booster_recovered": False, "booster_touchdown_ms": 0.0, "booster_pad_error_m": 0.0, "delta_v_expended_ms": 1290.0, "propellant_used_t": 163.0, "propellant_remaining_t": 357.0, "events": ["T+0.0s Liftoff", "T+71.5s RUD: Max-Q exceeded (55.2 kPa > 54.0 kPa)"], "telemetry": [], "booster_telemetry": []}}

F2 = {"seq": 6001, "tick": 1210, "kind": "telemetry_pulse", "data": {"tick": 1210, "cash": 2950000.0, "credit_debt": 0.0, "beamed_power_revenue_usd": 0.0, "orbital_compute_revenue_usd": 182400.0, "home_spaceport_id": "earth_cape_canaveral", "home_weather": {"spaceport_id": "earth_cape_canaveral", "wind_shear_ms": 11.5, "cloud_cover": 0.4, "lightning_risk": 0.05, "clearance": "clear", "next_clear_eta_ticks": 0}, "in_transit_count": 0, "command_queue_len": 1, "assemblies": [
    {"assembly_id": "asm-0101", "label": "Apo-Compute-01", "node_id": "leo_return", "in_transit": False, "link_tier": "high_gain_pass", "health": 0.91, "battery_kwh": 210.0, "fuel_t": 0.0, "power_ratio": 0.97, "bus_temp_k": 338.6, "has_fault": True},
    {"assembly_id": "asm-0102", "label": "Apo-Compute-02", "blueprint_id": "bp-compute-bus-1", "node_id": "leo_return", "in_transit": False, "link_tier": "low_rate_beacon", "alive": True, "health_bucket": "degraded", "power_ok": True, "fault_flag": True, "next_pass_tick": 1213},
    {"assembly_id": "asm-0103", "label": "Apo-Compute-03", "node_id": "leo_return", "in_transit": False, "link_tier": "occluded_blackout", "status": "blackout", "next_pass_tick": 1215},
]}}

F6 = [
    {"seq": 4411, "tick": 813, "kind": "action_receipt", "data": {"company_id": "co-a1b2c3", "ok": True, "summary": "Launched asm_starter_lifter_1 -> leo_return (azimuth 51.6 deg, transit tr-9f2a)", "created_id": "tr-9f2a", "tick": 813}},
    {"seq": 4412, "tick": 813, "kind": "command_queued", "data": {"command_id": "cmd-0041", "target_node": "shackleton_rim", "queued_tick": 813, "queued_for_pass_tick": 815, "execute_tick": 816}},
    {"seq": 4420, "tick": 814, "kind": "action_receipt", "data": {"company_id": "co-a1b2c3", "ok": False, "summary": "spot_trade rejected: insufficient cash", "tick": 814}},
]

# The hello frame the live server sent on 2026-12-12 (company id kept, nothing secret in it).
LIVE_HELLO = {"buffer_evicted_before_seq": 417, "buffer_evicted_before_tick": 371, "company_id": "co-36969", "current_tick": 387, "home_spaceport_id": "earth_esrange", "kind": "hello", "latest_seq": 433, "min_available_seq": 417, "retention_window_ticks": 16, "stream_epoch": 6}


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def q(engine, sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).fetchall()


def ingest(engine, pkt, epoch=0, source="ws"):
    with engine.begin() as c:
        return store.ingest_packet(c, epoch, pkt, source=source, received_ms=1)


def test_same_packet_twice_leaves_one_row(engine):
    assert ingest(engine, F2) is True
    assert ingest(engine, F2) is False
    assert q(engine, "SELECT count(*) FROM stream_packets")[0][0] == 1
    assert q(engine, "SELECT count(*) FROM telemetry")[0][0] == 1
    assert q(engine, "SELECT count(*) FROM assembly_telemetry")[0][0] == 3


def test_f2_three_assembly_shapes(engine):
    ingest(engine, F2)
    assert q(engine, "SELECT cash_usd, credit_debt_usd, assemblies_count, home_clearance, home_wind_shear_ms "
                     "FROM telemetry") == [(2950000.0, 0.0, 3, "clear", 11.5)]
    rows = {r[0]: r[1:] for r in q(engine, "SELECT assembly_id, shape, link_tier, health, has_fault, alive, "
                                           "health_bucket, status, next_pass_tick FROM assembly_telemetry")}
    assert rows["asm-0101"] == ("full", "high_gain_pass", 0.91, 1, None, None, None, None)
    assert rows["asm-0102"] == ("bucketed", "low_rate_beacon", None, 1, 1, "degraded", None, 1213)
    assert rows["asm-0103"] == ("blackout", "occluded_blackout", None, None, None, None, "blackout", 1215)


def test_unknown_link_tier_keeps_raw_row(engine, caplog):
    pkt = copy.deepcopy(F2)
    pkt["data"]["assemblies"] = [{"assembly_id": "asm-9", "link_tier": "laser_mesh", "health": 1.0}]
    ingest(engine, pkt)
    assert q(engine, "SELECT shape, link_tier, health FROM assembly_telemetry") == [("unknown", "unknown", None)]


def test_f1_flight_playback(engine):
    ingest(engine, F1)
    assert q(engine, "SELECT stream_epoch, seq FROM stream_packets") == [(0, 5120)]
    assert q(engine, "SELECT flight_id, outcome, peak_q_pa, booster_recovered, diagnostic FROM flight_logs") == [
        ("flt-0007", "rud", 55200.0, 0, F1["data"]["diagnostic"])]


def test_f6_receipts_and_queued_command(engine):
    for p in F6:
        ingest(engine, p)
    assert q(engine, "SELECT seq, ok, created_id, summary FROM receipts ORDER BY seq") == [
        (4411, 1, "tr-9f2a", F6[0]["data"]["summary"]),
        (4420, 0, None, F6[2]["data"]["summary"])]
    assert q(engine, "SELECT command_id, target_node, queued_for_pass_tick, execute_tick, first_seen_seq "
                     "FROM queued_commands") == [("cmd-0041", "shackleton_rim", 815, 816, 4412)]


def test_malformed_packet_keeps_raw_and_continues(engine, caplog):
    bad = {"seq": 7000, "tick": 1300, "kind": "telemetry_pulse", "data": {"credit_debt": 0.0}}  # no cash
    with caplog.at_level(logging.WARNING):
        assert ingest(engine, bad) is True
    assert q(engine, "SELECT seq FROM stream_packets") == [(7000,)]
    assert q(engine, "SELECT count(*) FROM telemetry")[0][0] == 0
    assert "typed_parse_failed" in caplog.text
    # the next packet still lands, and the cursor moved past the bad one
    ingest(engine, F2)
    assert q(engine, "SELECT last_seq FROM stream_cursor") == [(7000,)]
    assert q(engine, "SELECT count(*) FROM telemetry")[0][0] == 1


def test_unknown_kind_stored_raw(engine):
    ingest(engine, {"seq": 10, "tick": 5, "kind": "brand_new_kind", "data": {"x": 1}})
    assert q(engine, "SELECT kind FROM stream_packets") == [("brand_new_kind",)]


def test_cursor_advances_monotonically(engine):
    ingest(engine, F6[2])          # seq 4420
    ingest(engine, F6[0])          # seq 4411 arrives late (backfill)
    assert q(engine, "SELECT stream_epoch, last_seq, last_tick FROM stream_cursor") == [(0, 4420, 814)]


def test_first_hello_on_new_epoch_resets_and_marks_eviction(engine):
    with engine.begin() as c:
        action = store.handle_hello(c, LIVE_HELLO, now=1)
    assert action == {"epoch": 6, "after_seq": 0, "backfill": True}
    assert q(engine, "SELECT stream_epoch, last_seq FROM stream_cursor") == [(6, 0)]
    gaps = q(engine, "SELECT reason, stream_epoch, after_seq FROM stream_gaps ORDER BY reason")
    assert gaps == [("epoch_reset", 6, 0), ("evicted", 6, 0)]


def test_epoch_change_resets_cursor(engine):
    ingest(engine, F2, epoch=6)
    hello = dict(LIVE_HELLO, stream_epoch=7, latest_seq=5, buffer_evicted_before_seq=None)
    with engine.begin() as c:
        action = store.handle_hello(c, hello, now=1)
    assert action == {"epoch": 7, "after_seq": 0, "backfill": True}
    assert q(engine, "SELECT stream_epoch, last_seq FROM stream_cursor") == [(7, 0)]
    assert q(engine, "SELECT reason FROM stream_gaps") == [("epoch_reset",)]


def test_latest_seq_behind_cursor_resets(engine):
    ingest(engine, F2, epoch=6)                     # cursor (6, 6001)
    hello = dict(LIVE_HELLO, latest_seq=100, buffer_evicted_before_seq=None)
    with engine.begin() as c:
        assert store.handle_hello(c, hello, now=1)["after_seq"] == 0
    assert q(engine, "SELECT reason FROM stream_gaps") == [("epoch_reset",)]


def test_hello_in_sync_writes_nothing(engine):
    ingest(engine, F2, epoch=6)                     # cursor (6, 6001)
    hello = dict(LIVE_HELLO, latest_seq=6005, buffer_evicted_before_seq=5990)
    with engine.begin() as c:
        assert store.handle_hello(c, hello, now=1) == {"epoch": 6, "after_seq": 6001, "backfill": False}
    assert q(engine, "SELECT count(*) FROM stream_gaps")[0][0] == 0


def test_lagged_writes_gap(engine):
    ingest(engine, F2, epoch=6)
    with engine.begin() as c:
        store.record_gap(c, 6, 6001, "lagged", {"skipped": 42}, now=1)
    assert q(engine, "SELECT reason, after_seq FROM stream_gaps") == [("lagged", 6001)]
