"""Shared fixtures for the CP5 launch tests: a fake sim (telemetry, receipts, playback, a mock actions endpoint),
released programs with their qual_results, a locked calibration, and a fake twin library. Nothing reaches the sim.
"""
from __future__ import annotations

import json
from concurrent.futures import Executor, Future
from types import SimpleNamespace

import httpx
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import go_poll, receipts
from ground_segment.daemon.admin import mission_start
from ground_segment.daemon.dispatcher import Dispatcher
from ground_segment.daemon.executor import Executor as WorkflowExecutor
from ground_segment.ingest import store

NOW = 10_000_000
PAD = "earth_esrange"
VEHICLE = "asm_starter_lifter_1"
KIT = "RocketX-Compute-01"
FLIGHT_HASH = "sha256:asc1"
SITE_HASH = "sha256:fdir1"
ENVELOPE = {"destination_node": "sso_polar", "spaceport_id": PAD, "launch_azimuth_deg": -15.0,
            "payload_mass_t_max": 10.1, "blueprint_id": "bp_starter_lifter_mk1"}


def make_engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:
        assert db.acquire_lease(c, "daemon", "me", ttl_ms=10**12, at_ms=1000) == 1
    return eng


class Inline(Executor):
    """A thread executor that runs the job at once (deterministic tests)."""

    def submit(self, fn, /, *args, **kwargs):
        f = Future()
        try:
            f.set_result(fn(*args, **kwargs))
        except BaseException as e:  # noqa: BLE001 - a future carries any exception
            f.set_exception(e)
        return f


class Sim:
    """A fixture world: telemetry pulses, receipts, flight playback and a mock actions endpoint."""

    def __init__(self, engine):
        self.engine, self.seq, self.tick, self.cash, self.sent = engine, 100, 50, 3990000.0, []
        self.clearance, self.shear, self.revenue = "clear", 7.0, None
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

    def pulse(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        d = {"tick": self.tick, "cash": self.cash, "credit_debt": 0.0, "home_spaceport_id": PAD,
             "home_weather": {"clearance": self.clearance, "wind_shear_ms": self.shear, "next_clear_eta_ticks": 0},
             "assemblies": [{"assembly_id": VEHICLE, "label": "Starter Lifter Mk-I", "node_id": PAD,
                             "in_transit": False, "link_tier": "high_gain_pass", "health": 1.0, "battery_kwh": 60.0,
                             "fuel_t": 0.0, "power_ratio": 1.0, "bus_temp_k": 296.0, "has_fault": False}]}
        if self.revenue is not None:
            d["orbital_compute_revenue_usd"] = self.revenue
            d["assemblies"].append({"assembly_id": "asm-kit", "label": KIT, "node_id": "sso_polar",
                                    "health": 1.0, "alive": True, "link_tier": "high_gain_pass"})
        self.packet("telemetry_pulse", d)

    def next_tick(self, **kw):
        self.tick += 1
        self.pulse(**kw)

    def receipt(self, ok, summary, created_id=None):
        d = {"ok": ok, "summary": summary, "tick": self.tick}
        if created_id:
            d["created_id"] = created_id
        self.packet("action_receipt", d)

    def playback(self, flight_id, outcome="success", assembly_id=VEHICLE):
        self.packet("flight_playback", {
            "id": flight_id, "tick": self.tick, "assembly_id": assembly_id, "phase": "ascent", "outcome": outcome,
            "diagnostic": "" if outcome == "success" else "RUD at T+71.5s: max-Q exceeded", "body_id": "earth",
            "from_node": PAD, "to_node": "sso_polar", "achieved_apoapsis_m": 230000.0,
            "achieved_periapsis_m": 160000.0, "peak_q_pa": 31200.0, "peak_g_load": 4.1})


def q(engine, sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).fetchall()


def qual(c, h, gate, passed=True, scenario=None, run_ref=None, mode="flight"):
    qid = f"Q-{db.next_counter(c, 'Q')}"
    c.execute(text("INSERT INTO qual_results (qual_id, program_hash, gate, mode, scenario, passed, status, run_ref, "
                   "metrics_json, cost_usd, created_tick, created_ms) VALUES (:q, :h, :g, :m, :s, :p, 'done', :r, "
                   "'{}', 0, 40, :t)"),
              {"q": qid, "h": h, "g": gate, "m": mode, "s": scenario, "p": int(passed), "r": run_ref,
               "t": 1000 + int(qid[2:])})
    return qid


def live_catalog(engine, risk=12.0, tick=0):
    """The world cache's catalog refresh: destination risk the GO poll's orbit station reads."""
    with engine.begin() as c:
        for sec, val in (("nodes", {"sso_polar": {"collision_risk_pct": risk, "orbital_debris_t": 3.0}}), ("tick", tick)):
            c.execute(text("INSERT INTO catalog_cache (section, content_sha256, payload_json, fetched_ms) VALUES "
                           "(:s, 'x', :p, 1) ON CONFLICT (section) DO UPDATE SET payload_json = excluded.payload_json"),
                      {"s": sec, "p": json.dumps(val)})


def release_flight(engine, h=FLIGHT_HASH, *, gates=("G0", "G1", "G2", "G2R"), stands=4, lock=True):
    """A released flight program with passing gates, G3 stand runs, and (by default) a locked CAL-1."""
    with engine.begin() as c:
        c.execute(text("INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                       "status, created_ms) VALUES (:h, 'flight', 'ascent', 'ascent-v1', :src, :p, :e, 'released', 1)"),
                  {"h": h, "src": "def step(telem, mem):\n    return {}\n", "p": json.dumps({"pitch_kick_deg": 3.0}),
                   "e": json.dumps(ENVELOPE)})
        for g in gates:
            qual(c, h, g)
        nominal = None
        for i in range(stands):
            qid = qual(c, h, "G3", run_ref=f"SR-{i + 1}")
            nominal = nominal or qid
        if lock:
            c.execute(text("INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, "
                           "constants_json, verdict, approval_id, locked_ms, created_ms) VALUES ('CAL-1', :r, 'TR-1', "
                           "'{}', :k, 'locked', 'A-1', 5, 5)"),
                      {"r": f"qual:{nominal}", "k": json.dumps({"max_q_limit_pa": 54000.0})})
    return h


def release_site(engine, h=SITE_HASH):
    with engine.begin() as c:
        c.execute(text("INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                       "status, created_ms) VALUES (:h, 'site', 'site', 'fdir-v1', :src, :p, :e, 'released', 2)"),
                  {"h": h, "src": "def step_site(telem, mem):\n    return {}\n", "p": json.dumps({"duty_max": 0.8}),
                   "e": json.dumps({"blueprint_id": "bp-kit-1", "scenarios_passed": [], "duty_cycle_start": 0.6})})
    return h


def start(engine, kit=False):
    with engine.begin() as c:
        if kit:
            return mission_start(c, kind="compute_sat", dest="sso_polar", az=-15.0, spaceport=PAD,
                                 payload="compute_kit", kit_cost_usd=199962, kit_blueprint="bp-kit-1", kit_label=KIT)["mission_id"]
        return mission_start(c, kind="orbit_demo", dest="sso_polar", az=-15.0, spaceport=PAD)["mission_id"]


def tick(engine, sim, enabled=True, executor=None):
    """One daemon tick, the same order as Daemon.tick_once."""
    with engine.begin() as c:
        receipts.correlate(c, sim.tick)
        report = (executor or WorkflowExecutor()).run(c, sim.tick, 1, now_ms=NOW)
    sent = Dispatcher(engine, sim.http, dispatch_enabled=enabled, sleep=lambda s: None).send_pending(sim.tick, 1)
    return report, sent


def state(engine, mid):
    return q(engine, "SELECT state FROM missions WHERE mission_id = :m", m=mid)[0][0]


def params(engine, mid):
    return json.loads(q(engine, "SELECT params_json FROM missions WHERE mission_id = :m", m=mid)[0][0])


def batch_keys(engine):
    return [r[0] for r in q(engine, "SELECT batch_id FROM batches ORDER BY created_ms, batch_id")]


def polls(engine):
    return q(engine, "SELECT poll_id, decision, prediction_ids_json FROM go_polls ORDER BY tick, created_ms")


class FakeTwin:
    """Stands in for the twin library at GO: run_flight + summary (the sweep), register_flight_shots (the shots),
    calibrate.latest_locked, register_calibration and register_spaceport."""

    def __init__(self, passed=50, total=50, predictions=("PR-1", "PR-2", "PR-3", "PR-4"), register_error=None,
                 cal_id="CAL-1"):
        self.passed, self.total, self.predictions = passed, total, list(predictions)
        self.register_error, self.cal_id = register_error, cal_id
        self.runs, self.registrations, self.calibrations, self.spaceports = [], [], [], []

    def run_flight(self, program_hash, params, **kw):
        self.runs.append({"program_hash": program_hash, "params": params, **kw})
        return f"TR-{40 + len(self.runs)}"

    def summary(self, run_id, db_url=None):
        return {"run_id": run_id, "passed": self.passed == self.total, "pass_count": self.passed,
                "run_count": self.total, "seeds": []}

    def register_flight_shots(self, run_id, batch_ref, db_url=None):
        self.registrations.append((run_id, batch_ref))
        if self.register_error is not None:
            raise self.register_error
        return list(self.predictions)

    def latest_locked(self, db_url=None):
        return SimpleNamespace(calibration_id=self.cal_id) if self.cal_id else None

    def register_calibration(self, cal):
        self.calibrations.append(cal.calibration_id)

    def register_spaceport(self, spaceport_id, **kw):
        self.spaceports.append((spaceport_id, kw))


def install_twin(monkeypatch, fake: FakeTwin, executor=None):
    from ground_segment.twin import api, calibrate
    for name in ("run_flight", "summary", "register_flight_shots", "register_calibration", "register_spaceport"):
        monkeypatch.setattr(api, name, getattr(fake, name))
    monkeypatch.setattr(calibrate, "latest_locked", fake.latest_locked)
    go_poll.set_runner(go_poll.SweepRunner(executor or Inline()))
    return fake


def walk_to_fueled(engine, sim, kit=False):
    """PLANNED -> BUILT -> FUELED on fixture receipts."""
    mid = start(engine, kit=kit)
    tick(engine, sim)                                    # PLANNED: build batch (kit) or straight to BUILT
    if kit:
        sim.next_tick()
        sim.receipt(True, f"Built kit {KIT}", created_id="kit-77")
        tick(engine, sim)                                # -> BUILT
    tick(engine, sim)                                    # fuel batch
    sim.next_tick()
    for s in ("Bought 415 t lox", "Bought 91 t lch4", "Bought 16 t lh2", f"Refueled {VEHICLE}"):
        sim.receipt(True, s)
    tick(engine, sim)                                    # -> FUELED
    assert state(engine, mid) == "FUELED"
    return mid


def walk_to_awaiting_weather(engine, sim, kit=False):
    mid = walk_to_fueled(engine, sim, kit=kit)
    tick(engine, sim)                                    # upload batch
    sim.next_tick()
    sim.receipt(True, "Uploaded ascent-v1", created_id="gnc-a1")
    if kit:
        sim.receipt(True, "Uploaded fdir-v1", created_id="edge-f1")
    tick(engine, sim)                                    # -> UPLOADED
    tick(engine, sim)                                    # bind batch
    sim.next_tick()
    sim.receipt(True, f"Bound gnc-a1 to {VEHICLE}")
    tick(engine, sim)                                    # -> PROGRAM_BOUND
    tick(engine, sim)                                    # -> AWAITING_WEATHER
    assert state(engine, mid) == "AWAITING_WEATHER"
    return mid
