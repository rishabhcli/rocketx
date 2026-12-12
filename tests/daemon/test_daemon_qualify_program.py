"""S1 CP4 on fixtures: qualify_program from a 'draft' program to RELEASED, with the paid stand step run by the
daemon's runner against a MockTransport, plus approvals and R8. Nothing reaches the sim."""
import json

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import approvals, stands
from ground_segment.daemon.dispatcher import Dispatcher
from ground_segment.daemon.loop import Daemon
from ground_segment.daemon.policy import evaluate
from ground_segment.daemon.stands import StandRunner

NOW = db.now_ms()
FLIGHT_ENV = {"destination_node": "sso_polar", "payload_mass_t_max": 9.25, "spaceport_id": "earth_esrange",
              "launch_azimuth_deg": -15.0, "blueprint_id": "bp_starter_lifter_mk1"}


class Stand:
    def __init__(self, outcome=None):
        self.calls = []
        self.outcome = outcome or {}

    def __call__(self, req):
        body = json.loads(req.content)
        self.calls.append((req.url.path, body))
        if req.url.path.endswith("/autonomy"):
            return httpx.Response(200, json=self.outcome.get(body["scenario"], {"outcome": "survived", "min_health": 0.97}))
        key = f"seed{body['dispersion_seed']}" if "dispersion_seed" in body else "nominal"
        return httpx.Response(200, json=self.outcome.get(key, {"outcome": "success"}))


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:   # fresh data so R15 passes
        c.execute(text("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json, received_ms, source) "
                       "VALUES (7, 1, 500, 'telemetry_pulse', '{}', :t, 'ws')"), {"t": NOW + 10**9})
        db.advance_cursor(c, 7, 1, 500)
        c.execute(text("INSERT INTO telemetry (stream_epoch, tick, seq, cash_usd, credit_debt_usd, home_wind_shear_ms, "
                       "payload_json) VALUES (7, 500, 1, 3990000, 0, 7.0, '{}')"))
    yield eng
    eng.dispose()


def daemon(engine, stand, enabled=True):
    http = httpx.Client(base_url="https://sim.test", transport=httpx.MockTransport(stand))
    d = Daemon(engine, Dispatcher(engine, http, dispatch_enabled=enabled, sleep=lambda s: None), "me",
               stand_runner=StandRunner(engine, http, dispatch_enabled=enabled))
    d.executor.dispatch_enabled = enabled
    tick_once = d.tick_once
    d.tick_once = lambda: (g3_pipeline(engine), tick_once())[1]
    return d


def g3_pipeline(engine):
    """The twin pipeline's part: one G3 row per finished stand run (run_ref = SR-n), judged on the response."""
    with engine.connect() as c:
        rows = c.execute(text("SELECT s.*, p.mode FROM stand_runs s JOIN programs p ON p.program_hash = s.program_hash "
                              "WHERE s.status = 'done' AND NOT EXISTS (SELECT 1 FROM qual_results q WHERE q.gate = 'G3' "
                              "AND q.run_ref = s.stand_run_id)")).mappings().all()
    for r in rows:
        qual(engine, r["program_hash"], "G3", passed=bool(stands.outcome_passed(r["kind"], dict(r))), mode=r["mode"],
             run_ref=r["stand_run_id"])


def program(engine, h, mode, env):
    with engine.begin() as c:
        c.execute(text("INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                       "status, created_ms) VALUES (:h, :m, :ph, :h, 'def step(t, m):\n    return {}\n', '{}', :e, 'draft', 1)"),
                  {"h": h, "m": mode, "ph": "ascent" if mode == "flight" else "site", "e": json.dumps(env)})


def qual(engine, h, gate, passed=True, mode="flight", at=None, run_ref=None):
    with engine.begin() as c:
        n = db.next_counter(c, "Q")
        c.execute(text("INSERT INTO qual_results (qual_id, program_hash, gate, mode, passed, status, run_ref, metrics_json, "
                       "created_tick, created_ms) VALUES (:q, :h, :g, :m, :p, 'done', :r, '{}', 500, :t)"),
                  {"q": f"Q-{n}", "h": h, "g": gate, "m": mode, "p": int(passed), "r": run_ref, "t": at or db.now_ms()})


def q(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).fetchall()


def state(engine, mid="QP-1"):
    return q(engine, f"SELECT state FROM missions WHERE mission_id = '{mid}'")[0][0]


def test_site_program_walks_to_released_with_four_autonomy_runs(engine):
    stand = Stand()
    d = daemon(engine, stand)
    program(engine, "sha256:fdir", "site", {"destination_node": "sso_polar"})
    d.tick_once()
    assert q(engine, "SELECT mission_id, workflow, subject_ref, state FROM missions") == [
        ("QP-1", "qualify_program", "program:sha256:fdir", "DRAFT")]
    for gate in ("G0", "G1", "G2", "G2R"):
        qual(engine, "sha256:fdir", gate, mode="site")
        d.tick_once()
    assert state(engine) == "REVIEW_OK"
    for _ in range(4):                               # one stand run per tick
        d.tick_once()
    assert [b["scenario"] for _, b in stand.calls] == ["high_heat", "cme_storm", "kessler_debris", "orbital_conjunction"]
    assert all(b["ticks"] == 72 and b["seed"] == 42 for _, b in stand.calls)
    d.tick_once()
    d.tick_once()
    assert state(engine) == "RELEASED"
    assert q(engine, "SELECT count(*), sum(cost_usd) FROM stand_runs WHERE status = 'done'") == [(4, 3000.0)]
    trail = [r[0] for r in q(engine, "SELECT to_state FROM mission_events ORDER BY event_seq")]
    assert trail == ["LINT_OK", "TWIN_OK", "SWEEP_OK", "REVIEW_OK", "HITL_OK", "RELEASED"]
    d.tick_once()
    assert len(stand.calls) == 4                     # nothing is re-run once released


def test_flight_program_nominal_then_seeds_then_calibration_pending_then_released(engine):
    stand = Stand()
    d = daemon(engine, stand)
    program(engine, "sha256:asc", "flight", FLIGHT_ENV)
    d.tick_once()
    for gate in ("G0", "G1", "G2", "G2R"):
        qual(engine, "sha256:asc", gate)
        d.tick_once()
    for _ in range(5):
        d.tick_once()
    bodies = [b for _, b in stand.calls]
    assert [b.get("dispersion_seed") for b in bodies] == [None, 1, 2, 3]
    assert bodies[0] == {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "spaceport_id": "earth_esrange",
                         "launch_azimuth_deg": -15.0, "payload_mass_t": 9.25,
                         "script": "def step(t, m):\n    return {}\n"}
    d.tick_once()
    assert state(engine) == "CALIBRATION_PENDING"

    # The pipeline builds CAL-1 within tolerance -> the daemon raises a 900-tick approval
    with engine.begin() as c:
        c.execute(text("INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, "
                       "constants_json, verdict, created_ms) VALUES ('CAL-1', 'qual:Q-5', 'TR-1', '{}', '{}', "
                       "'within_tolerance', 1)"))
    d.tick_once()
    assert q(engine, "SELECT approval_id, intent_ref, deadline_tick, status FROM approvals") == [
        ("A-1", "calibration:CAL-1", 1400, "pending")]
    # A human approves; the pipeline locks it and re-runs G1 + G2 on the calibrated twin
    with engine.begin() as c:
        c.execute(text("UPDATE approvals SET status = 'approved'"))
        c.execute(text("UPDATE twin_calibrations SET verdict = 'locked', locked_ms = :t"), {"t": db.now_ms()})
    qual(engine, "sha256:asc", "G1", at=db.now_ms() + 1000)
    qual(engine, "sha256:asc", "G2", at=db.now_ms() + 1000)
    d.tick_once()
    assert state(engine) == "RELEASED"


def test_failed_stand_rejects_and_stops_spending(engine):
    stand = Stand({"cme_storm": {"outcome": "lost", "min_health": 0.02}})
    d = daemon(engine, stand)
    program(engine, "sha256:fdir", "site", {})
    d.tick_once()
    for gate in ("G0", "G1", "G2", "G2R"):
        qual(engine, "sha256:fdir", gate, mode="site")
        d.tick_once()
    for _ in range(5):
        d.tick_once()
    assert state(engine) == "REJECTED"
    assert len(stand.calls) == 2                     # high_heat passed, cme_storm failed, nothing after


def test_gate_failure_rejects_before_any_stand(engine):
    stand = Stand()
    d = daemon(engine, stand)
    program(engine, "sha256:bad", "flight", FLIGHT_ENV)
    d.tick_once()
    qual(engine, "sha256:bad", "G0")
    d.tick_once()
    qual(engine, "sha256:bad", "G1", passed=False)
    d.tick_once()
    assert state(engine) == "REJECTED" and stand.calls == []


def test_dispatch_off_holds_without_new_rows_each_tick(engine):
    stand = Stand()
    d = daemon(engine, stand, enabled=False)
    program(engine, "sha256:fdir", "site", {})
    d.tick_once()
    for gate in ("G0", "G1", "G2", "G2R"):
        qual(engine, "sha256:fdir", gate, mode="site")
        d.tick_once()
    for _ in range(5):
        d.tick_once()
    assert stand.calls == []
    assert q(engine, "SELECT count(*), status FROM stand_runs") == [(1, "not_run")]
    assert state(engine) == "REVIEW_OK"


def test_r8_blocks_stand_over_hourly_budget():
    out = evaluate({"kind": "stand_run", "stand_fee_usd": 2000.0},
                   {"stand_spend_last_hour_usd": 39000.0, "hitl_usd_per_hour": 40000.0})
    assert out["rule_id"] == "R8"
    assert evaluate({"kind": "stand_run", "stand_fee_usd": 750.0},
                    {"stand_spend_last_hour_usd": 39000.0, "hitl_usd_per_hour": 40000.0})["allowed"]


def test_r8_holds_the_mission(engine):
    stand = Stand()
    d = daemon(engine, stand)
    with engine.begin() as c:
        c.execute(text("UPDATE policy_params SET param_value = 1000 WHERE param_name = 'hitl_usd_per_hour'"))
    program(engine, "sha256:asc", "flight", FLIGHT_ENV)
    d.tick_once()
    for gate in ("G0", "G1", "G2", "G2R"):
        qual(engine, "sha256:asc", gate)
        d.tick_once()
    d.tick_once()
    d.tick_once()
    assert stand.calls == []
    assert q(engine, "SELECT rule_id FROM policy_blocks") == [("R8",)]


def test_approvals_rulings_and_expiry(engine):
    with engine.begin() as c:
        c.execute(text("INSERT INTO rulings (ruling_id, task_id, subject_ref, decision, why, cost_if_wrong, created_tick) "
                       "VALUES ('RU-1', 't', 'mission:LM-D-1-0', 'escalate_human', 'two breaker trips', 'one starter', 500)"))
        assert approvals.sync(c, 500)["raised"] == ["A-1"]
        assert approvals.sync(c, 501)["raised"] == []                 # idempotent on intent_ref
        assert approvals.sync(c, 620)["expired"] == 0
        assert approvals.sync(c, 621)["expired"] == 1
    assert q(engine, "SELECT intent_ref, status, decided_by FROM approvals") == [("ruling:RU-1", "expired", "deadline")]
