"""S2 pipeline against the daemon's real formats (S1: daemon/stands.py, daemon/qualify_program.py, daemon/executor.py).

The daemon's own functions build the fixtures: start_qualifications creates QP-n, stand_body builds each stand
request, stand_runs rows are written the way StandRunner.run writes them ({"label", "body"}), and qualify_world +
advance show whether the daemon state machine moves on the rows the pipeline writes. No test-stand call anywhere.
"""
import json
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import text

from ground_segment.common.db import bootstrap, dumps_json, next_counter, now_ms
from ground_segment.daemon import qualify_program
from ground_segment.daemon.executor import qualify_world, start_qualifications
from ground_segment.daemon.workflow import Checkpoint, SqlWorkflows
from ground_segment.twin import api, calibrate, qualify
from ground_segment.twin.store import dispose, engine_for

ENV = {"destination_node": "sso_polar", "payload_mass_t_max": 9.25, "spaceport_id": "test_polar",
       "launch_azimuth_deg": -15.0, "blueprint_id": "bp_starter_lifter_mk1"}
TRUTH = {"max_q_limit_pa": 54000.0, "s2_dry_t": 10.8}   # where the "server" differs from our default twin


@pytest.fixture()
def db_url():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:   # removed after the test: no leftovers
        url = f"sqlite:///{(Path(d) / 'gs.db').as_posix()}"
        eng = engine_for(url)
        bootstrap(eng)
        _set_tick(eng, 100)
        yield url
        dispose(url)


@pytest.fixture(autouse=True)
def polar_port():
    api.register_spaceport("test_polar", lat_deg=67.893, elevation_m=330.0, min_azimuth_deg=-15.0, max_azimuth_deg=95.0)


def _set_tick(eng, tick):
    with eng.begin() as c:
        c.execute(text("INSERT INTO stream_cursor (id, stream_epoch, last_seq, last_tick, updated_ms) "
                       "VALUES (1, 1, :t, :t, 0) ON CONFLICT (id) DO UPDATE SET last_tick = :t, last_seq = :t"),
                  {"t": tick})


def _program(eng, h) -> dict:
    with eng.connect() as c:
        p = dict(c.execute(text("SELECT program_hash, mode, phase, source_text, envelope_json FROM programs "
                                "WHERE program_hash = :h"), {"h": h}).mappings().first())
    p["envelope"] = json.loads(p.pop("envelope_json"))
    return p


def _mission(eng, h) -> dict:
    with eng.connect() as c:
        return dict(c.execute(text("SELECT * FROM missions WHERE workflow = 'qualify_program' AND subject_ref = :s"),
                              {"s": f"program:{h}"}).mappings().first())


def _set_state(eng, mid, state):   # what the daemon's checkpoint does to the row
    with eng.begin() as c:
        c.execute(text("UPDATE missions SET state = :s WHERE mission_id = :m"), {"s": state, "m": mid})


def _world(eng, h) -> dict:
    m = _mission(eng, h)
    with eng.connect() as c:
        return qualify_world(c, {}, m, json.loads(m["params_json"]))


def _stand_response(source):
    """A flat stand response produced by the twin with the 'true' constants (flight_playback keys)."""
    case = {"source": source, "payload_mass_t": 9.25, "lat_deg": 67.893, "elevation_m": 330.0,
            "launch_azimuth_deg": -15.0, "target_alt_m": 620000.0, "wind_shear_ms": 9.0, "seed": 0,
            "program_hash": "x"}
    cal = calibrate.calibration_for(TRUTH, lat_deg=67.893, elevation_m=330.0)
    res, cfg = calibrate.replay(case, cal)
    consts = {**calibrate.twin_trace(res, cal, cfg)["constants"], "wind_shear_ms": 9.0}
    ev = res.events
    return {"outcome": "success" if res.outcome == "orbit" else "failure", "flight_time_s": res.seco_t,
            "peak_q_pa": res.peak_q_pa, "peak_g_load": res.peak_g,
            "achieved_apoapsis_m": res.apoapsis_m, "achieved_periapsis_m": res.periapsis_m,
            "events": [f"T+{ev['stage_sep_t']:.1f}s Stage 1 separation",
                       f"T+{ev['fairing_jettison_t']:.1f}s Fairing jettison",
                       f"T+{ev['seco_t']:.1f}s SECO - Stable orbit achieved!"],
            "telemetry": [{**s, **consts} for s in res.samples if float(s["t"]).is_integer()]}


def _stand_run(eng, mission_id, program, label, response, *, tick=101, http_status=200) -> str:
    """Write a finished stand_runs row exactly as daemon/stands.py StandRunner.run does."""
    kind, body = qualify_program.stand_body(program, label)
    with eng.begin() as c:
        sid = f"SR-{next_counter(c, 'SR')}"
        t = now_ms()
        c.execute(text("""
            INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, fencing_token, request_json, status,
              cost_usd, created_tick, created_ms, updated_ms)
            VALUES (:id, :k, :h, :m, 1, :r, 'submitted', 0, :tick, :t, :t)"""),
            {"id": sid, "k": kind, "h": program["program_hash"], "m": mission_id,
             "r": dumps_json({"label": label, "body": body}), "tick": tick, "t": t})
        c.execute(text("UPDATE stand_runs SET status = 'done', http_status = :h, response_json = :r, cost_usd = :c, "
                       "updated_ms = :t WHERE stand_run_id = :id"),
                  {"h": http_status, "r": dumps_json(response), "c": 2000.0 if kind == "flight" else 750.0,
                   "t": now_ms(), "id": sid})
    return sid


def _review(eng, subject_kind, subject_id, decision, rid="RV-1"):
    with eng.begin() as c:
        c.execute(text("INSERT INTO reviews (review_id, task_id, subject_kind, subject_id, rules_verdict, "
                       "evidence_verdict, reproduced, reproduced_verified, findings_json, cannot_verify_json, decision, "
                       "canary, created_ms) VALUES (:r, 'T-1', :k, :s, 'pass', 'pass', 1, 1, '[]', '[]', :d, 0, :ms)"),
                  {"r": rid, "k": subject_kind, "s": subject_id, "d": decision, "ms": now_ms()})


def _submit(eng, db_url) -> str:
    src = Path("flight_sw/ascent_param.py").read_text(encoding="utf-8")
    res = qualify.submit(mode="flight", phase="ascent", name="ascent-esrange", source_text=src, envelope=ENV,
                         db_url=db_url, wind_shear_ms=9.0)
    assert res["status"] == "draft"
    with eng.begin() as c:   # the daemon's start rule
        assert start_qualifications(c, SqlWorkflows(), 100) == ["QP-1"]
    return res["program_hash"]


def _status(eng, h):
    with eng.connect() as c:
        return c.execute(text("SELECT status FROM programs WHERE program_hash = :h"), {"h": h}).scalar()


def test_twin_pipeline_daemon_end_to_end(db_url):
    eng = engine_for(db_url)
    h = _submit(eng, db_url)
    mid = _mission(eng, h)["mission_id"]
    program = _program(eng, h)

    # (6) status sync: the mission exists, so the program is 'qualifying'
    qualify.pipeline_once(db_url)
    assert _status(eng, h) == "qualifying"

    # (4) G2R: the Reviewer's decision on rv:program:<hash>:1 becomes one G2R row the daemon reads
    _set_state(eng, mid, "SWEEP_OK")
    _review(eng, "program", h, "approve", "RV-1")
    out = qualify.pipeline_once(db_url)
    assert len(out["g2r"]) == 1
    assert qualify.pipeline_once(db_url)["g2r"] == []                       # mirrored once
    w = _world(eng, h)
    assert w["qual"]["G2R"]["passed"] == 1
    cmds = qualify_program.advance(_mission(eng, h), {}, w, {}, [])
    assert isinstance(cmds[0], Checkpoint) and cmds[0].to_state == "REVIEW_OK"
    with eng.connect() as c:
        assert c.execute(text("SELECT run_ref FROM qual_results WHERE gate = 'G2R'")).scalar() == "RV-1"

    # (1)(2)(3) stand runs in the daemon's {label, body} format -> G3 rows: run_ref stand:SR-n, scenario = label
    _set_state(eng, mid, "REVIEW_OK")
    resp = _stand_response(program["source_text"])
    sr1 = _stand_run(eng, mid, program, "nominal", resp)
    sr2 = _stand_run(eng, mid, program, "seed1", resp)
    _set_tick(eng, 102)
    out = qualify.pipeline_once(db_url)
    assert len(out["g3"]) == 2 and out["calibrations"] == ["CAL-1"] and out["errors"] == []
    with eng.connect() as c:
        g3 = {r.scenario: r for r in c.execute(text(
            "SELECT run_ref, scenario, passed, metrics_json FROM qual_results WHERE gate = 'G3'"))}
        cal = c.execute(text("SELECT hitl_qual_ref, diff_json FROM twin_calibrations WHERE calibration_id = 'CAL-1'")).first()
        nominal_qual = c.execute(text("SELECT qual_id FROM qual_results WHERE run_ref = :r"), {"r": f"stand:{sr1}"}).scalar()
    assert g3["nominal"].run_ref == f"stand:{sr1}" and g3["seed1"].run_ref == f"stand:{sr2}"
    m_nom, m_s1 = json.loads(g3["nominal"].metrics_json), json.loads(g3["seed1"].metrics_json)
    assert (m_nom["seed"], m_s1["seed"]) == (None, 1)
    assert m_nom["payload_mass_t"] == 9.25 and m_nom["spaceport_id"] == "test_polar"
    assert cal.hitl_qual_ref == f"qual:{nominal_qual}"                     # built from the nominal run only
    assert "max_q_limit_pa: twin 52000 != stand 54000" in json.loads(cal.diff_json)["violations"]
    assert qualify.pipeline_once(db_url)["g3"] == []                        # stand:SR-n dedupe

    # (5) the Engineer's proposal is re-run, a human approves, the lock triggers G1 + G2 on the calibrated twin
    _set_state(eng, mid, "CALIBRATION_PENDING")
    base = calibrate.constants_of(calibrate.calibration_for(None, lat_deg=67.893, elevation_m=330.0), 67.893)
    cand = {**{k: base[k] for k in calibrate.CAL_CONSTANTS}, **TRUTH}
    rep = api.twin_replay("CAL-1", cand, requested_by_task="T-9", db_url=db_url)
    assert rep["verdict"] == "within_tolerance"
    with eng.begin() as c:
        c.execute(text("INSERT INTO calibration_proposals (proposal_id, task_id, calibration_id, suspects_json, "
                       "constants_json, green_replay_run_id, code_defect_suspected, code_defect_note, status, "
                       "created_ms) VALUES ('CP-1', 'T-9', 'CAL-1', '[]', :k, :g, 0, '', 'proposed', :ms)"),
                  {"k": dumps_json(TRUTH), "g": rep["run_id"], "ms": now_ms()})
    assert qualify.pipeline_once(db_url)["reruns"] == ["CAL-2"]
    with eng.begin() as c:
        c.execute(text("INSERT INTO approvals (approval_id, rule_id, intent_ref, summary, requested_tick, "
                       "deadline_tick, status, decided_by, decided_ms) VALUES ('A-1', 'R3', 'calibration:CAL-2', "
                       "'lock CAL-2', 102, 1002, 'approved', 'test', :ms)"), {"ms": now_ms()})
    out = qualify.pipeline_once(db_url)
    assert out["locked"] == ["CAL-2"] and out["requalified"] == [h]
    assert qualify.pipeline_once(db_url)["requalified"] == []                # once per lock
    w = _world(eng, h)
    assert w["qual"]["G1_after_lock"]["passed"] == 1 and w["qual"]["G2_after_lock"]["passed"] == 1
    with eng.connect() as c:
        sup = c.execute(text("SELECT count(*) FROM qual_results WHERE program_hash = :h AND gate IN ('G1', 'G2') "
                             "AND status = 'superseded'"), {"h": h}).scalar()
        runs = c.execute(text("SELECT calibration_id FROM twin_runs WHERE run_id IN (SELECT run_ref FROM qual_results "
                              "WHERE program_hash = :h AND gate IN ('G1', 'G2') AND status = 'done')"), {"h": h}).all()
    assert sup == 2 and {r[0] for r in runs} == {"CAL-2"}
    cmds = qualify_program.advance(_mission(eng, h), {}, w, {}, [])
    assert cmds[0].to_state == "RELEASED"

    # (6) the daemon releases it -> programs.status 'released'
    _set_state(eng, mid, "RELEASED")
    qualify.pipeline_once(db_url)
    assert _status(eng, h) == "released"


def test_twin_pipeline_requal_failure_rejects(db_url):
    eng = engine_for(db_url)
    h = _submit(eng, db_url)
    mid = _mission(eng, h)["mission_id"]
    _set_state(eng, mid, "CALIBRATION_PENDING")
    with eng.begin() as c:   # a locked calibration under which the program cannot reach orbit (S2 dry 40 t)
        c.execute(text("INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, "
                       "constants_json, verdict, approval_id, locked_ms, created_ms) VALUES ('CAL-1', 'qual:Q-9', "
                       "'TR-9', '{}', :k, 'locked', 'A-1', :ms, :ms)"),
                  {"k": dumps_json({"s2_dry_t": 40.0}), "ms": now_ms()})
    out = qualify.pipeline_once(db_url)
    assert out["requalified"] == [h]
    w = _world(eng, h)
    assert w["qual"]["G1_after_lock"]["passed"] == 0
    assert "G2_after_lock" in w["qual"]          # G2 runs even after a G1 fail, so the daemon can decide
    assert qualify_program.advance(_mission(eng, h), {}, w, {}, [])[0].to_state == "REJECTED"
    _set_state(eng, mid, "REJECTED")
    qualify.pipeline_once(db_url)
    assert _status(eng, h) == "rejected"


def test_twin_pipeline_g2r_reject_and_patch_review(db_url):
    eng = engine_for(db_url)
    h = _submit(eng, db_url)
    _review(eng, "program", h, "reject", "RV-3")
    qualify.pipeline_once(db_url)
    w = _world(eng, h)
    assert w["qual"]["G2R"]["passed"] == 0
    # a patch review maps onto the program created from that patch (programs.patch_ref = patch_id)
    with eng.begin() as c:
        c.execute(text("UPDATE programs SET patch_ref = 'P-7' WHERE program_hash = :h"), {"h": h})
        c.execute(text("UPDATE qual_results SET status = 'superseded' WHERE gate = 'G2R'"))
    _review(eng, "patch", "P-7", "approve", "RV-4")
    assert len(qualify.pipeline_once(db_url)["g2r"]) == 1
    with eng.connect() as c:
        assert c.execute(text("SELECT passed FROM qual_results WHERE run_ref = 'RV-4'")).scalar() == 1


def test_twin_pipeline_weather_go_and_site_labels(db_url):
    eng = engine_for(db_url)
    flight = {"program_hash": "sha256:f", "mode": "flight", "phase": "ascent", "source_text": "def step(t, m): pass",
              "envelope": ENV}
    site = {"program_hash": "sha256:s", "mode": "site", "phase": "site", "source_text": "def step_site(t, m): pass",
            "envelope": {}}
    _stand_run(eng, "LM-D-1-1", flight, "nominal", {"outcome": "success"})            # an R6 caution check
    _stand_run(eng, "QP-2", site, "high_heat", {"outcome": "survived", "min_health": 0.95})
    _stand_run(eng, "QP-2", site, "cme_storm", {"outcome": "survived", "min_health": 0.80})
    _stand_run(eng, "QP-2", site, "kessler_debris", {"error": "compile_error"}, http_status=400)
    out = qualify.pipeline_once(db_url)
    assert out["calibrations"] == []              # a caution run never builds a calibration
    with eng.connect() as c:
        rows = {r.scenario: r for r in c.execute(text("SELECT run_ref, mode, scenario, passed FROM qual_results "
                                                      "WHERE gate = 'G3'"))}
    assert rows["weather_go"].mode == "flight" and rows["weather_go"].run_ref.startswith("stand:SR-")
    assert (rows["high_heat"].passed, rows["cme_storm"].passed, rows["kessler_debris"].passed) == (1, 0, 0)
    assert rows["high_heat"].mode == "site"


# The live autonomy stand (SR-6, 2026-12-12) answers with `survived` (bool) and `final_health`, not the
# portal cookbook's `outcome` / `min_health`; the trace, when it carries health, gives the minimum.
LIVE_SITE_KEYS = {"brownout_ticks": 0, "execution_backend": "vm", "fee_charged_usd": 750.0, "final_battery_kwh": 80.0,
                  "final_bus_temp_k": 300.0, "final_mem": {}, "max_bus_temp_k": 330.0, "min_bus_temp_k": 260.0,
                  "ok": True, "overheat_ticks": 0, "remaining_cash_est_usd": 3.4e6, "scenario": "high_heat",
                  "ticks_simulated": 72, "total_boiloff_t": 0.0, "total_mined_t": 0.0, "trace": [], "vm_fault": None}


def test_twin_pipeline_site_live_response_fields(db_url):
    eng = engine_for(db_url)
    site = {"program_hash": "sha256:s2", "mode": "site", "phase": "site", "source_text": "def step_site(t, m): pass",
            "envelope": {}}
    _stand_run(eng, "QP-5", site, "high_heat", {**LIVE_SITE_KEYS, "survived": True, "final_health": 0.97})
    _stand_run(eng, "QP-5", site, "lunar_night", {**LIVE_SITE_KEYS, "survived": False, "final_health": 0.97})
    _stand_run(eng, "QP-5", site, "cme_storm", {**LIVE_SITE_KEYS, "survived": True, "final_health": 0.85})
    _stand_run(eng, "QP-5", site, "cryo_boiloff", {**LIVE_SITE_KEYS, "survived": True, "final_health": 0.99,
                                                   "vm_fault": "sel_latched"})
    _stand_run(eng, "QP-5", site, "kessler_debris", {**LIVE_SITE_KEYS, "survived": True, "final_health": 0.99,
                                                     "trace": [{"tick": 1, "health": 1.0}, {"tick": 2, "health": 0.80},
                                                               {"tick": 3, "health": 0.99}]})
    qualify.pipeline_once(db_url)
    with eng.connect() as c:
        rows = {r.scenario: r for r in c.execute(text("SELECT scenario, passed, metrics_json FROM qual_results "
                                                      "WHERE gate = 'G3' AND mode = 'site'"))}
    got = {s: rows[s].passed for s in rows}
    assert got == {"high_heat": 1, "lunar_night": 0, "cme_storm": 0, "cryo_boiloff": 0, "kessler_debris": 0}
    m = json.loads(rows["high_heat"].metrics_json)
    assert m["survived"] is True and m["final_health"] == 0.97 and m["min_health"] == 0.97
    assert m["health_basis"] == "final_health" and m["fields_recognised"] is True
    k = json.loads(rows["kessler_debris"].metrics_json)
    assert k["min_health"] == 0.80 and k["health_basis"] == "trace"
