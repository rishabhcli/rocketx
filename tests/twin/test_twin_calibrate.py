"""Calibration (research/13 §10.3), Called Shots hooks (§10.4) and the stand_runs -> G3 pipeline."""
import json
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import text

from ground_segment.common.db import bootstrap, dumps_json, now_ms
from ground_segment.twin import api, calibrate, qualify
from ground_segment.twin.ledger import PredictionLedger, nominal_shots, sweep_shots
from ground_segment.twin.physics import DEFAULT_CAL
from ground_segment.twin.store import dispose, engine_for

# research/13 §10.3 example, verbatim: the research/14 F5 golden input
F5_DIFF = {
    "calibration_id": "CAL-1", "hitl_qual_ref": "qual:Q-3", "twin_run_id": "TR-12", "aligned_on": "t",
    "sample_every_s": 10.0,
    "samples": [{"t": 60.0, "stage_idx": {"twin": 0, "hitl": 0},
                 "alt_m": {"twin": 9120.0, "hitl": 9050.0, "delta": -70.0},
                 "v_radial_ms": {"twin": 301.0, "hitl": 298.5, "delta": -2.5},
                 "v_tangential_ms": {"twin": 436.0, "hitl": 433.0, "delta": -3.0},
                 "dyn_pressure_pa": {"twin": 24100.0, "hitl": 24250.0, "delta": 150.0},
                 "mass_t": {"twin": 440.2, "hitl": 440.0, "delta": -0.2}}],
    "events": {"stage_sep_t": {"twin": 179.0, "hitl": 178.5, "delta": -0.5},
               "fairing_jettison_t": {"twin": 301.0, "hitl": 301.5, "delta": 0.5},
               "seco_t": {"twin": 512.0, "hitl": 515.0, "delta": 3.0}},
    "peaks": {"peak_q_pa": {"twin": 31800.0, "hitl": 31200.0, "delta": -600.0},
              "peak_g_load": {"twin": 4.0, "hitl": 4.1, "delta": 0.1}},
    "seco_state": {"twin": {"commanded": True, "periapsis_m": 158000.0, "apoapsis_m": 231000.0},
                   "hitl": {"commanded": True, "periapsis_m": 162400.0, "apoapsis_m": 224800.0}},
    "constants": {"max_q_limit_pa": {"twin": 52000.0, "hitl": 54000.0},
                  "body_radius_m": {"twin": 6371000.0, "hitl": 6371000.0}},
}


def test_twin_calibrate_f5_golden_four_violations_in_order():
    v = calibrate.evaluate(F5_DIFF)
    assert v == ["seco_t: |3.0| s > 2.0 s",
                 "seco periapsis_m: |4400| m > 2000 m",
                 "seco apoapsis_m: |6200| m > 2000 m",
                 "max_q_limit_pa: twin 52000 != stand 54000"]
    assert calibrate.verdict_of(v) == "out_of_tolerance"


def test_twin_calibrate_tolerance_edges():
    d = json.loads(json.dumps(F5_DIFF))
    d["events"]["seco_t"]["hitl"] = 514.0                      # 2.0 s: inside (strict >)
    d["seco_state"]["hitl"].update(periapsis_m=160000.0, apoapsis_m=229000.0)
    d["constants"]["max_q_limit_pa"]["hitl"] = 52000.0
    assert calibrate.evaluate(d) == []
    d["samples"][0]["mass_t"]["hitl"] = 439.99                 # 0.21 t: outside the inclusive 0.2 t
    d["samples"][0]["stage_idx"]["hitl"] = 1
    assert calibrate.evaluate(d) == ["t=60.0 stage_idx: twin 0 != stand 1", "t=60.0 mass_t: |0.2| t > 0.2 t"]


def test_twin_ledger_shot_ranges():
    seed0 = {"seed": 0, "outcome": "orbit", "periapsis_m": 170000.0, "apoapsis_m": 330000.0, "peak_q_pa": 26000.0}
    shots = {m: (lo, hi, p) for m, lo, hi, p in nominal_shots(seed0)}
    assert shots["periapsis_km"] == (168.0, 172.0, 170.0)
    assert shots["apoapsis_km"] == (328.0, 332.0, 330.0)
    assert shots["max_q_kpa"] == (25.22, 26.78, 26.0)
    assert shots["orbit_ok"] == (1.0, 1.0, 1.0)
    fail = {"seed": 2, "outcome": "fail", "periapsis_m": 90000.0, "apoapsis_m": 200000.0, "peak_q_pa": 30000.0}
    sw = {m: (lo, hi) for m, lo, hi, _ in sweep_shots([seed0, fail])}
    assert sw["orbit_ok"] == (0.0, 1.0) and sw["periapsis_km"] == (170.0, 170.0)


# ---------------------------------------------------------------------------
# end to end on a scratch DB
# ---------------------------------------------------------------------------
@pytest.fixture()
def db_url():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:   # removed after the test: no leftovers
        url = f"sqlite:///{(Path(d) / 'gs.db').as_posix()}"
        eng = engine_for(url)
        bootstrap(eng)
        _set_tick(eng, 100)
        yield url
        dispose(url)


def _set_tick(eng, tick):
    with eng.begin() as c:
        c.execute(text("INSERT INTO stream_cursor (id, stream_epoch, last_seq, last_tick, updated_ms) "
                       "VALUES (1, 1, :t, :t, 0) ON CONFLICT (id) DO UPDATE SET last_tick = :t, last_seq = :t"),
                  {"t": tick})


@pytest.fixture(autouse=True)
def polar_port():
    api.register_spaceport("test_polar", lat_deg=67.893, elevation_m=330.0, min_azimuth_deg=-15.0, max_azimuth_deg=95.0)


ENV = {"destination_node": "sso_polar", "payload_mass_t_max": 9.25, "spaceport_id": "test_polar",
       "launch_azimuth_deg": -15.0, "blueprint_id": "bp_starter_lifter_mk1"}
TRUTH = {"max_q_limit_pa": 54000.0, "s2_dry_t": 10.8}   # the "server" differs from our default twin here


def _stand_response(case_cal_constants, source):
    """A flight_playback-shaped stand response produced by the twin with the 'true' constants."""
    case = {"source": source, "payload_mass_t": 9.25, "lat_deg": 67.893, "elevation_m": 330.0,
            "launch_azimuth_deg": -15.0, "target_alt_m": 620000.0, "wind_shear_ms": 9.0, "seed": 0,
            "program_hash": "x"}
    cal = calibrate.calibration_for(case_cal_constants, lat_deg=67.893, elevation_m=330.0)
    res, cfg = calibrate.replay(case, cal)
    consts = {**calibrate.twin_trace(res, cal, cfg)["constants"], "wind_shear_ms": 9.0}
    tele = [{**s, **consts} for s in res.samples if float(s["t"]).is_integer()]
    ev = res.events
    return {"data": {
        "outcome": "success" if res.outcome == "orbit" else "failure", "flight_time_s": res.seco_t,
        "peak_q_pa": res.peak_q_pa, "peak_g_load": res.peak_g,
        "achieved_apoapsis_m": res.apoapsis_m, "achieved_periapsis_m": res.periapsis_m,
        "events": [f"T+{ev['stage_sep_t']:.1f}s Stage 1 separation", f"T+{ev['fairing_jettison_t']:.1f}s Fairing jettison",
                   f"T+{ev['seco_t']:.1f}s SECO - Stable orbit achieved!"],
        "telemetry": tele}}


def _insert_stand_run(eng, sr_id, program_hash, source, response, *, seed=None, tick=101, mission="QP-1"):
    body = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "spaceport_id": "test_polar",
            "launch_azimuth_deg": -15.0, "payload_mass_t": 9.25, "wind_shear_ms": 9.0, "script": source}
    if seed is not None:
        body["dispersion_seed"] = seed
    req = {"label": "nominal" if seed is None else f"seed{seed}", "body": body}   # daemon/stands.py format
    with eng.begin() as c:
        c.execute(text(
            "INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, fencing_token, request_json, status, "
            "http_status, response_json, cost_usd, created_tick, created_ms, updated_ms) VALUES (:s, 'flight', :h, :m, "
            "1, :req, 'done', 200, :resp, 2000.0, :tick, :ms, :ms)"),
            {"s": sr_id, "h": program_hash, "m": mission, "req": dumps_json(req), "resp": dumps_json(response),
             "tick": tick, "ms": now_ms()})


def test_twin_calibrate_end_to_end(db_url):
    eng = engine_for(db_url)
    src = Path("flight_sw/ascent_param.py").read_text(encoding="utf-8")
    res = qualify.submit(mode="flight", phase="ascent", name="ascent-esrange", source_text=src, envelope=ENV,
                         db_url=db_url, wind_shear_ms=9.0)
    assert res["status"] == "draft"
    h = res["program_hash"]
    with eng.connect() as c:
        env = json.loads(c.execute(text("SELECT envelope_json FROM programs WHERE program_hash = :h"), {"h": h}).scalar())
    assert env["wind_shear_ms"] == 9.0      # the daemon sends this as the stand's wind_shear_ms

    # Called Shots: registered when G2 passed, before any stand run (made_tick 100 < stand tick 101)
    with eng.connect() as c:
        rows = c.execute(text("SELECT kind, subject_ref, metric, lo_value, hi_value, made_tick FROM predictions "
                              "ORDER BY prediction_id")).mappings().all()
    nominal = [r for r in rows if r["kind"] == "hitl_nominal"]
    assert {r["metric"] for r in nominal} == {"apoapsis_km", "periapsis_km", "max_q_kpa", "orbit_ok"}
    assert all(r["subject_ref"] == f"program:{h}:seed0" and r["made_tick"] == 100 for r in nominal)
    assert len([r for r in rows if r["kind"] == "hitl_seeded"]) == 12
    assert len(res["called_shots"]) == 16
    assert PredictionLedger(db_url).register("hitl_nominal", f"program:{h}:seed0", "orbit_ok", "bool", 1, 1, 1,
                                             "twin:TR-1") == res["called_shots"][0]   # idempotent

    # the daemon's nominal stand run comes back; the server's constants differ from our default twin
    with eng.connect() as c:
        source = c.execute(text("SELECT source_text FROM programs WHERE program_hash = :h"), {"h": h}).scalar()
    _insert_stand_run(eng, "SR-1", h, source, _stand_response(TRUTH, source))
    _set_tick(eng, 102)
    out = qualify.pipeline_once(db_url)
    assert len(out["g3"]) == 1 and out["calibrations"] == ["CAL-1"] and out["errors"] == []
    with eng.connect() as c:
        g3 = c.execute(text("SELECT passed, scenario, run_ref, cost_usd FROM qual_results WHERE gate = 'G3'")).first()
        cal1 = c.execute(text("SELECT verdict, diff_json, constants_json FROM twin_calibrations "
                              "WHERE calibration_id = 'CAL-1'")).first()
    assert (g3.passed, g3.scenario, g3.run_ref, g3.cost_usd) == (1, "nominal", "stand:SR-1", 2000.0)
    diff = json.loads(cal1.diff_json)
    assert cal1.verdict == "out_of_tolerance"
    assert "max_q_limit_pa: twin 52000 != stand 54000" in diff["violations"]
    assert any(v.startswith("seco_t") or v.startswith("seco ") for v in diff["violations"])
    assert diff["samples"] and diff["samples"][0]["t"] == 0.0
    assert json.loads(cal1.constants_json)["max_q_limit_pa"] == 52000.0

    # a second pass does nothing new; a seeded run never builds a calibration
    _insert_stand_run(eng, "SR-2", h, source, _stand_response(TRUTH, source), seed=1)
    out2 = qualify.pipeline_once(db_url)
    assert len(out2["g3"]) == 1 and out2["calibrations"] == []

    # the Engineer's tool: the true constants close the gap
    base = json.loads(cal1.constants_json)
    cand = {k: base[k] for k in calibrate.CAL_CONSTANTS}
    cand.update(TRUTH)
    rep = api.twin_replay("CAL-1", cand, requested_by_task="T-9", db_url=db_url)
    assert rep["verdict"] == "within_tolerance" and rep["violations"] == []
    with eng.connect() as c:
        run = c.execute(text("SELECT kind, requested_by_task, summary_json FROM twin_runs WHERE run_id = :r"),
                        {"r": rep["run_id"]}).first()
    assert run.kind == "calibration_replay" and run.requested_by_task == "T-9"
    assert json.loads(run.summary_json)["verdict"] == "within_tolerance"   # what the router checks
    with pytest.raises(api.TwinInputError):
        api.twin_replay("CAL-1", {"max_q_limit_pa": 54000.0}, db_url=db_url)

    # the router writes a proposal; the pipeline re-runs it independently, then a human approval locks it
    with eng.begin() as c:
        c.execute(text("INSERT INTO calibration_proposals (proposal_id, task_id, calibration_id, suspects_json, "
                       "constants_json, green_replay_run_id, code_defect_suspected, code_defect_note, status, "
                       "created_ms) VALUES ('CP-1', 'T-9', 'CAL-1', '[]', :k, :g, 0, '', 'proposed', :ms)"),
                  {"k": dumps_json(TRUTH), "g": rep["run_id"], "ms": now_ms()})
    out3 = qualify.pipeline_once(db_url)
    assert out3["reruns"] == ["CAL-2"] and out3["locked"] == []
    assert qualify.pipeline_once(db_url)["reruns"] == []                     # re-run once only
    with eng.begin() as c:
        assert c.execute(text("SELECT verdict FROM twin_calibrations WHERE calibration_id = 'CAL-2'")).scalar() \
            == "within_tolerance"
        c.execute(text("INSERT INTO approvals (approval_id, rule_id, intent_ref, summary, requested_tick, "
                       "deadline_tick, status, decided_by, decided_ms) VALUES ('A-1', 'R3', 'calibration:CAL-2', "
                       "'lock CAL-2', 102, 1002, 'approved', 'test', :ms)"), {"ms": now_ms()})
    assert qualify.pipeline_once(db_url)["locked"] == ["CAL-2"]
    locked = calibrate.latest_locked(db_url)
    assert locked.calibration_id == "CAL-2" and locked.max_q_limit_pa == 54000.0
    assert locked.s2_dry == pytest.approx(10.8)

    # S5's grader scores the nominal shots against the stand response
    from ground_segment.pricer.grader import grade_once
    _set_tick(eng, 110)
    grade_once(eng, now_tick=110)   # the grader reads its tick from telemetry, empty here
    with eng.connect() as c:
        st = dict(c.execute(text("SELECT metric, status FROM predictions WHERE kind = 'hitl_nominal'")).all())
    assert st["orbit_ok"] == "hit"
    assert set(st.values()) <= {"hit", "miss"}


def test_twin_calibrate_site_stand_run_g3(db_url):
    eng = engine_for(db_url)
    with eng.begin() as c:
        for sr, health in (("SR-7", 0.95), ("SR-8", 0.80)):
            c.execute(text(
                "INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, fencing_token, request_json, "
                "status, http_status, response_json, cost_usd, created_tick, created_ms, updated_ms) VALUES (:s, "
                "'autonomy', 'sha256:site', 'QP-2', 1, :req, 'done', 200, :resp, 750.0, 101, :ms, :ms)"),
                {"s": sr, "req": dumps_json({"code": "def step_site(telem, mem): return {}", "scenario": "high_heat"}),
                 "resp": dumps_json({"outcome": "survived", "min_health": health}), "ms": now_ms()})
    made = qualify.ingest_stand_runs(db_url)
    with eng.connect() as c:
        rows = c.execute(text("SELECT run_ref, mode, scenario, passed FROM qual_results WHERE gate = 'G3' "
                              "ORDER BY run_ref")).all()
    assert len(made) == 2
    assert [tuple(r) for r in rows] == [("stand:SR-7", "site", "high_heat", 1), ("stand:SR-8", "site", "high_heat", 0)]
