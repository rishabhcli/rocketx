"""S1 CP3 walk on fixtures: launch_mission PLANNED -> BUILT -> FUELED, then the R12/R13 hold at FUELED.

Receipts are fed through the real ingest store and matched by the real correlator; HTTP is a MockTransport.
Nothing reaches the sim.
"""
import json

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import directives, receipts
from ground_segment.daemon.admin import drop_kit, mission_start
from ground_segment.daemon.dispatcher import Dispatcher
from ground_segment.daemon.executor import Executor
from ground_segment.ingest import store

NOW = 10_000_000


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:
        assert db.acquire_lease(c, "daemon", "me", ttl_ms=10**12, at_ms=1000) == 1
    yield eng
    eng.dispose()


class Sim:
    """A fixture world: telemetry pulses, receipts and a mock actions endpoint."""

    def __init__(self, engine):
        self.engine, self.seq, self.tick, self.cash, self.sent = engine, 100, 50, 3990000.0, []
        self.http = httpx.Client(base_url="https://sim.test", transport=httpx.MockTransport(self._actions))
        self.pulse()

    def _actions(self, req):
        body = json.loads(req.content)
        dup = any(b["idempotency_key"] == body["idempotency_key"] for b in self.sent)
        self.sent.append(body)
        return httpx.Response(200, json={"ok": True, "queued": 0 if dup else len(body["actions"]), "deduplicated": dup})

    def packet(self, kind, data):
        self.seq += 1
        with self.engine.begin() as c:
            store.ingest_packet(c, 7, {"seq": self.seq, "tick": self.tick, "kind": kind, "data": data},
                                source="ws", received_ms=NOW)

    def pulse(self, clearance="clear"):
        self.packet("telemetry_pulse", {
            "tick": self.tick, "cash": self.cash, "credit_debt": 0.0, "home_spaceport_id": "earth_esrange",
            "home_weather": {"clearance": clearance, "wind_shear_ms": 7.0, "next_clear_eta_ticks": 0},
            "assemblies": [{"assembly_id": "asm_starter_lifter_1", "label": "Starter Lifter Mk-I",
                            "node_id": "earth_esrange", "in_transit": False, "link_tier": "high_gain_pass",
                            "health": 1.0, "battery_kwh": 60.0, "fuel_t": 0.0, "power_ratio": 1.0,
                            "bus_temp_k": 296.0, "has_fault": False}]})

    def receipt(self, ok, summary, created_id=None):
        d = {"ok": ok, "summary": summary, "tick": self.tick}
        if created_id:
            d["created_id"] = created_id
        self.packet("action_receipt", d)


def program(engine, hash_, mode, status, dest="sso_polar"):
    env = {"destination_node": dest, "spaceport_id": "earth_esrange", "launch_azimuth_deg": -15.0} if mode == "flight" else {}
    with engine.begin() as c:
        c.execute(text("INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                       "status, created_ms) VALUES (:h, :m, :ph, :n, 'x', '{}', :e, :s, 1)"),
                  {"h": hash_, "m": mode, "ph": "ascent" if mode == "flight" else "site", "n": hash_,
                   "e": json.dumps(env), "s": status})


def tick(engine, sim, enabled=True):
    """One daemon tick, the same order as Daemon.tick_once."""
    with engine.begin() as c:
        receipts.correlate(c, sim.tick)
        directives.expand(c, sim.tick, now_ms=NOW)
        report = Executor().run(c, sim.tick, 1, now_ms=NOW)
    sent = Dispatcher(engine, sim.http, dispatch_enabled=enabled, sleep=lambda s: None).send_pending(sim.tick, 1)
    return report, sent


def q(engine, sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).fetchall()


def start(engine, **kw):
    with engine.begin() as c:
        return mission_start(c, kind="orbit_demo", dest="sso_polar", az=-15.0, spaceport="earth_esrange", **kw)["mission_id"]


def test_cp3_walk_planned_built_fueled_then_hold(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "qualifying")
    mid = start(engine)

    # PLANNED: the starter is at the pad and no kit -> nothing to build -> BUILT at once
    tick(engine, sim)
    assert q(engine, "SELECT state FROM missions") == [("BUILT",)]

    # BUILT: one fuel batch, sent once with its key
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:fuel:1", "queued")]
    assert [a["kind"] for a in sim.sent[0]["actions"]] == ["spot_trade"] * 3 + ["refuel_assembly"]
    assert sim.sent[0]["actions"][3]["assembly_id"] == "asm_starter_lifter_1"

    # Four ok receipts -> confirmed -> FUELED with receipt evidence
    sim.tick += 1
    for s in ("Bought 415 t lox", "Bought 91 t lch4", "Bought 16 t lh2", "Refueled asm_starter_lifter_1"):
        sim.receipt(True, s)
    sim.cash -= 250000.0
    sim.pulse()
    tick(engine, sim)
    assert q(engine, "SELECT state FROM missions") == [("FUELED",)]
    assert q(engine, "SELECT status FROM batches") == [("confirmed",)]
    assert q(engine, "SELECT count(*) FROM batch_actions WHERE receipt_seq IS NOT NULL") == [(4,)]
    ev = q(engine, "SELECT from_state, to_state, trigger_name, evidence_ref FROM mission_events ORDER BY event_seq")
    assert [e[:3] for e in ev] == [("PLANNED", "BUILT", "nothing_to_build"), ("BUILT", "FUELED", "fuel_receipts")]
    assert ev[1][3].startswith("receipt:7:")

    # FUELED: no locked calibration -> R12 hold, recorded once however many ticks pass
    for _ in range(3):
        tick(engine, sim)
    assert q(engine, "SELECT rule_id, intent_ref FROM policy_blocks") == [("R12", f"mission:{mid}:upload")]
    assert len(sim.sent) == 1                       # money moved once


def test_restart_resends_same_key_and_is_deduplicated(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "released")
    mid = start(engine)
    tick(engine, sim)
    tick(engine, sim)                                # fuel batch queued
    with engine.begin() as c:                        # simulate a crash after 'sent': the restart path re-sends
        c.execute(text("UPDATE batches SET status = 'pending'"))
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:fuel:1", "deduplicated")]
    assert [b["idempotency_key"] for b in sim.sent] == [f"m:{mid}:fuel:1"] * 2
    assert q(engine, "SELECT deduplicated FROM batches") == [(1,)]


def test_partial_fuel_rebuys_only_the_missing_commodity(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "released")
    mid = start(engine)
    tick(engine, sim)
    tick(engine, sim)
    sim.tick += 1
    sim.receipt(True, "Bought 415 t lox")
    sim.receipt(False, "spot_trade rejected: insufficient liquidity")
    sim.receipt(True, "Bought 16 t lh2")
    sim.receipt(False, "refuel_assembly rejected: missing lch4")
    tick(engine, sim)                                # partial -> attempt 2 noted
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:fuel:2", "queued")]
    retry = sim.sent[-1]["actions"]
    assert [(a["kind"], a.get("commodity")) for a in retry] == [("spot_trade", "lch4"), ("refuel_assembly", None)]


def test_dispatch_off_blocks_but_never_advances(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "released")
    start(engine)
    tick(engine, sim, enabled=False)
    _, sent = tick(engine, sim, enabled=False)
    assert sent[0][1] == "blocked" and sim.sent == []
    tick(engine, sim, enabled=False)
    assert q(engine, "SELECT state FROM missions") == [("BUILT",)]
    assert q(engine, "SELECT rule_id FROM policy_blocks") == [("R0-dry",)]


def test_no_program_holds_planned(engine):
    sim = Sim(engine)
    start(engine)
    tick(engine, sim)
    tick(engine, sim)
    assert q(engine, "SELECT state, last_error FROM missions") == [("PLANNED", "held by guard:program")]
    assert q(engine, "SELECT rule_id FROM policy_blocks") == [("guard:program",)]


def test_cash_floor_holds_fuel(engine):
    sim = Sim(engine)
    sim.cash = 700000.0
    sim.tick += 1
    sim.pulse()
    program(engine, "sha256:asc1", "flight", "released")
    start(engine)
    tick(engine, sim)
    tick(engine, sim)
    assert q(engine, "SELECT state FROM missions") == [("BUILT",)]
    assert q(engine, "SELECT rule_id FROM policy_blocks") == [("R4",)]
    assert sim.sent == []


def test_stale_data_holds(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "released")
    start(engine)
    with engine.begin() as c:
        c.execute(text("UPDATE stream_packets SET received_ms = :t"), {"t": NOW - 60_000})   # 24 ticks old
    tick(engine, sim)
    tick(engine, sim)
    assert ("R15",) in q(engine, "SELECT rule_id FROM policy_blocks")
    assert sim.sent == []


def test_kit_mission_builds_kit_then_drop_kit(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "released")
    program(engine, "sha256:fdir", "site", "qualifying")
    with engine.begin() as c:
        mid = mission_start(c, kind="compute_sat", dest="sso_polar", az=-15.0, spaceport="earth_esrange",
                            payload="compute_kit", kit_cost_usd=199962, kit_blueprint="bp-kit-1", kit_label="RocketX-Compute-01")["mission_id"]
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:build:1", "queued")]
    kit = sim.sent[0]["actions"][0]
    assert kit == {"kind": "build_assembly", "blueprint_id": "bp-kit-1", "node_id": "earth_esrange", "packed": True,
                   "insured": True, "label": "RocketX-Compute-01"}
    sim.tick += 1
    sim.receipt(True, "Built kit", created_id="kit-77")
    tick(engine, sim)
    assert q(engine, "SELECT state FROM missions") == [("BUILT",)]
    with engine.begin() as c:
        drop_kit(c, mid)
    tick(engine, sim)
    params = json.loads(q(engine, "SELECT params_json FROM missions")[0][0])
    assert params["kit_dropped"] is True
    assert q(engine, "SELECT consumed FROM wf_signals") == [(1,)]
    assert ("BUILT", "BUILT", "drop_kit") in q(engine, "SELECT from_state, to_state, trigger_name FROM mission_events")


def test_directive_expansion_is_idempotent_and_checks_bounds(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "released")
    d = {"missions_to_start": [
            {"mission_kind": "orbit_demo", "vehicle_blueprint_id": "bp_starter_lifter_mk1", "payload_kind": "none",
             "destination_node": "sso_polar", "max_spend_usd": 400000.0},
            {"mission_kind": "orbit_demo", "payload_kind": "none", "destination_node": "sso_polar",
             "max_spend_usd": 2000000.0}],                                         # above the $1.5M cap -> R5
         "budget_caps": {"reserve_floor_usd": 100000.0, "per_mission_cap_usd": None}}
    with engine.begin() as c:
        c.execute(text("INSERT INTO directives (directive_id, task_id, tick, status, directive_json, forecast_json, "
                       "clamp_notes_json, expires_tick) VALUES ('D-1', 't', 50, 'applied', :d, '{}', '{}', 230)"),
                  {"d": json.dumps(d)})
        out1 = directives.expand(c, 50, now_ms=NOW)
        out2 = directives.expand(c, 51, now_ms=NOW)
    assert out1["started"] == ["LM-D-1-0"] and out1["blocked"] == [("LM-D-1-1", "R5")]
    assert out2["started"] == []
    assert out1["clamps"] == [{"param": "reserve_floor_usd", "asked": 100000.0, "set": 400000.0}]
    params = json.loads(q(engine, "SELECT params_json FROM missions WHERE mission_id = 'LM-D-1-0'")[0][0])
    assert params["spaceport_id"] == "earth_esrange" and params["launch_azimuth_deg"] == -15.0
    assert q(engine, "SELECT count(*) FROM policy_blocks WHERE rule_id = 'R5'") == [(1,)]


def test_canary_missions_never_advance(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "released")
    mid = start(engine)
    with engine.begin() as c:
        c.execute(text("UPDATE missions SET canary = 1 WHERE mission_id = :m"), {"m": mid})
    tick(engine, sim)
    assert q(engine, "SELECT state FROM missions") == [("PLANNED",)]
