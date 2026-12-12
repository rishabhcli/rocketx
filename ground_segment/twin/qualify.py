"""Qualification pipeline entry for hand-written programs (research/10 §3 item 7; research/13 §7.1).

    python -m ground_segment.twin.qualify submit --mode flight --phase ascent --name ascent-v1 \
        --source flight_sw/ascent_param.py \
        --envelope '{"destination_node":"leo_return","payload_mass_t_max":13.5,"spaceport_id":"<home>","launch_azimuth_deg":45,"blueprint_id":"bp_starter_lifter_mk1"}'

Inserts a `programs` row (status 'draft', patch_ref 'human:<n>', parent_hash NULL) and runs G0 -> G1 -> G2 at
once, writing one `qual_results` row per gate. Never calls the paid stand: the daemon does G3 inside qualify_program.
"""
from __future__ import annotations

import argparse
import ast
import json
import sys

from tools.lint_vm import g0_check

from sqlalchemy import text

from . import api
from .calibrate import (CalibrationError, calibrate_stand_run, lock_approved, rerun_proposals, stand_request,
                        stand_seed)
from .flight_twin import FlightConfig
from .ledger import register_hitl_shots
from .params import program_hash, read_params, render_source
from .store import TwinRunStore, engine_for
from .sweep import run_seeds

G2_SEEDS = list(range(1, 51))
ENVELOPE_KEYS = ("destination_node", "payload_mass_t_max", "spaceport_id", "launch_azimuth_deg", "blueprint_id")


def submit(*, mode: str, phase: str, name: str, source_text: str, envelope: dict, db_url: str | None = None,
           wind_shear_ms: float | None = None) -> dict:
    missing = [k for k in ENVELOPE_KEYS if k not in envelope]
    if missing:
        raise ValueError(f"envelope missing {missing}")
    if wind_shear_ms is not None:
        # the shear G1/G2 ran at; the daemon sends it as the stand's wind_shear_ms so hitl_seeded is comparable
        envelope = {**envelope, "wind_shear_ms": float(wind_shear_ms)}
    store = TwinRunStore(db_url)
    if mode == "flight":
        params = read_params(source_text)
        source = render_source(params, source_text)   # canonical form: the bytes we qualify are the bytes we upload
    else:
        params, source = {}, source_text
    h = program_hash(source)

    n_ref = store.insert_human_program(program_hash=h, mode=mode, phase=phase, name=name, source_text=source,
                                       params=params, envelope=envelope)

    out = {"program_hash": h, "patch_ref": n_ref, "gates": []}

    def record(gate, passed, run_ref, metrics):
        q = store.insert_qual(program_hash=h, gate=gate, mode=mode, passed=passed, run_ref=run_ref, metrics=metrics)
        out["gates"].append({"gate": gate, "passed": passed, "qual_id": q, "run_ref": run_ref})
        return passed

    g0 = g0_check(source, mode)
    if not record("G0", g0["passed"], None, g0):
        return _finish(store, h, out, "rejected")

    if mode == "site":
        # site mode before the site twin exists: the official template passes G1/G2 by basis; G3 stands are the gate
        record("G1", True, None, {"basis": "official_template"})
        record("G2", True, None, {"basis": "official_template"})
        return _finish(store, h, out, "draft")

    common = dict(destination_node=envelope["destination_node"], spaceport_id=envelope["spaceport_id"],
                  launch_azimuth_deg=float(envelope["launch_azimuth_deg"]),
                  payload_mass_t=float(envelope["payload_mass_t_max"]), wind_shear_ms=wind_shear_ms,
                  db_url=db_url, base_source=source_text, requested_by_task=None)
    g1_run = api.run_flight(h, params, seeds=[0], **common)
    g1 = api.summary(g1_run, db_url)
    if not record("G1", g1["passed"], g1_run, {"summary": g1["summary"], "seed0": g1["seeds"][0]}):
        return _finish(store, h, out, "rejected")

    g2_run = api.run_flight(h, params, seeds=G2_SEEDS, **common)
    g2 = api.summary(g2_run, db_url)
    failing = [r for r in g2["seeds"] if not r["g1_pass"]]
    record("G2", g2["passed"], g2_run, {"summary": g2["summary"], "failing_seeds": failing[:10]})
    if g2["passed"]:
        # Called Shots before any G3 stand call (research/13 §10.4); never blocks qualification
        out["called_shots"] = register_hitl_shots(h, g1, g1_run, g2, g2_run, db_url)
    return _finish(store, h, out, "draft" if g2["passed"] else "rejected")


def _finish(store: TwinRunStore, h: str, out: dict, status: str) -> dict:
    store.set_program_status(h, status)
    out["status"] = status
    return out


# ---------------------------------------------------------------------------
# G3: the daemon's finished stand_runs -> qual_results (research/13 §5.1, §7.2)
# ---------------------------------------------------------------------------
SITE_MIN_HEALTH = 0.90


def _loads(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


STAND_REF = "stand:"     # G3 run_ref = "stand:SR-n" (S1's daemon reads qual: and stand: refs)


def stand_ref(stand_run_id: str) -> str:
    return f"{STAND_REF}{stand_run_id}"


def _unwrap(resp: dict) -> dict:
    for k in ("data", "result"):          # the daemon's outcome_passed also accepts a "result" wrapper
        if isinstance(resp.get(k), dict):
            return resp[k]
    return resp


def _stand_g3(sr) -> tuple[str, bool, str | None, dict]:
    """(mode, passed, scenario, metrics) for one finished stand run. scenario = the daemon's label
    ("nominal", "seed1".., or the site scenario); R6 caution checks (LM- missions) get 'weather_go' (research/13)."""
    req, resp = stand_request(sr["request_json"]), _loads(sr["response_json"])
    d = _unwrap(resp)
    ok_http = sr["http_status"] == 200
    label = req.get("_label")
    if sr["kind"] == "flight":
        keys = ("outcome", "diagnostic", "achieved_apoapsis_m", "achieved_periapsis_m", "peak_q_pa", "peak_g_load",
                "flight_time_s", "propellant_remaining_t", "delta_v_expended_ms")
        metrics = {k: d.get(k) for k in keys if k in d}
        metrics.update(http_status=sr["http_status"], label=label, seed=stand_seed(req),
                       payload_mass_t=req.get("payload_mass_t"), wind_shear_ms=req.get("wind_shear_ms"),
                       launch_azimuth_deg=req.get("launch_azimuth_deg"), spaceport_id=req.get("spaceport_id"),
                       blueprint_id=req.get("blueprint_id"))
        if not ok_http:
            metrics["error"] = d.get("error", d)
        scenario = "weather_go" if str(sr["mission_id"]).startswith("LM-") else label
        return "flight", ok_http and d.get("outcome") == "success", scenario, metrics
    health = d.get("min_health")
    metrics = {k: d.get(k) for k in ("outcome", "min_health", "diagnostic", "ticks") if k in d}
    metrics.update(http_status=sr["http_status"], label=label)
    if not ok_http:
        metrics["error"] = d.get("error", d)
    passed = ok_http and d.get("outcome") == "survived" and health is not None and float(health) >= SITE_MIN_HEALTH
    return "site", passed, label or req.get("scenario", "lunar_night"), metrics


def ingest_stand_runs(db_url: str | None = None) -> list[str]:
    """One G3 row per finished ('done') stand run that has none yet (run_ref = stand:SR-n)."""
    store = TwinRunStore(db_url)
    with store.engine.connect() as c:
        rows = c.execute(text(
            "SELECT s.stand_run_id, s.kind, s.program_hash, s.mission_id, s.request_json, s.response_json, "
            "s.http_status, s.cost_usd FROM stand_runs s WHERE s.status = 'done' AND NOT EXISTS "
            "(SELECT 1 FROM qual_results q WHERE q.run_ref = :p || s.stand_run_id AND q.gate = 'G3') "
            "ORDER BY s.created_ms, s.stand_run_id"), {"p": STAND_REF}).mappings().all()
    made = []
    for sr in rows:
        mode, passed, scenario, metrics = _stand_g3(sr)
        made.append(store.insert_qual(program_hash=sr["program_hash"], gate="G3", mode=mode, passed=passed,
                                      run_ref=stand_ref(sr["stand_run_id"]), metrics=metrics, scenario=scenario,
                                      cost_usd=float(sr["cost_usd"] or 0.0)))
    return made


def _uncalibrated_nominals(db_url: str | None) -> list[str]:
    """The first 'done' nominal flight stand run (label 'nominal', HTTP 200) of each blueprint without a calibration."""
    with engine_for(db_url).connect() as c:
        rows = c.execute(text(
            "SELECT q.qual_id, s.request_json FROM qual_results q JOIN stand_runs s "
            "ON q.run_ref = :p || s.stand_run_id WHERE q.gate = 'G3' AND q.mode = 'flight' AND q.scenario = 'nominal' "
            "AND s.status = 'done' AND s.http_status = 200 ORDER BY s.created_ms, q.qual_id"),
            {"p": STAND_REF}).mappings().all()
        done_quals = {r[0].split(":", 1)[1] for r in c.execute(text("SELECT hitl_qual_ref FROM twin_calibrations"))}
        reqs = {r["qual_id"]: stand_request(r["request_json"]) for r in rows}
    done_bp = {reqs[q].get("blueprint_id") for q in done_quals if q in reqs}
    out = []
    for qid, req in reqs.items():
        bp = req.get("blueprint_id")
        if qid in done_quals or bp in done_bp:
            continue
        out.append(qid)
        done_bp.add(bp)
    return out


# ---------------------------------------------------------------------------
# G2R: mirror reviews (research/10 §4 item 1; research/13 §7.1 SWEEP_OK -> REVIEW_OK)
# ---------------------------------------------------------------------------
def mirror_reviews(db_url: str | None = None) -> list[str]:
    """One G2R row per non-canary review of a program (subject_kind 'program', subject_id = hash) or of the patch
    a program came from (programs.patch_ref = subject_id). passed = decision 'approve'; run_ref = review_id."""
    store = TwinRunStore(db_url)
    with store.engine.connect() as c:
        rows = c.execute(text(
            "SELECT r.review_id, r.subject_kind, r.subject_id, r.decision, r.reproduced, r.reproduced_verified, "
            "r.rules_verdict, r.evidence_verdict, p.program_hash, p.mode FROM reviews r JOIN programs p "
            "ON (r.subject_kind = 'program' AND p.program_hash = r.subject_id) "
            "OR (r.subject_kind IN ('patch', 'site_patch') AND p.patch_ref = r.subject_id) "
            "WHERE r.canary = 0 AND NOT EXISTS (SELECT 1 FROM qual_results q WHERE q.gate = 'G2R' "
            "AND q.run_ref = r.review_id AND q.program_hash = p.program_hash) "
            "ORDER BY r.created_ms, r.review_id")).mappings().all()
    made = []
    for r in rows:
        metrics = {k: r[k] for k in ("subject_kind", "subject_id", "decision", "reproduced", "reproduced_verified",
                                     "rules_verdict", "evidence_verdict")}
        made.append(store.insert_qual(program_hash=r["program_hash"], gate="G2R", mode=r["mode"],
                                      passed=r["decision"] == "approve", run_ref=r["review_id"], metrics=metrics))
    return made


# ---------------------------------------------------------------------------
# CALIBRATION_PENDING: G1 + G2 again on the locked calibration (research/13 §7.1)
# ---------------------------------------------------------------------------
def requalify_after_lock(db_url: str | None = None) -> list[str]:
    """For each flight program whose QP mission waits in CALIBRATION_PENDING: once a calibration is locked and no
    G1/G2 row is newer than its lock, re-run G1 and G2 (both, even after a G1 fail, so the daemon can decide) on the
    calibrated twin. The earlier G1/G2 rows become 'superseded'."""
    from .calibrate import latest_locked
    cal = latest_locked(db_url)
    if cal is None:
        return []
    store = TwinRunStore(db_url)
    with store.engine.connect() as c:
        locked_ms = c.execute(text("SELECT locked_ms FROM twin_calibrations WHERE calibration_id = :c"),
                              {"c": cal.calibration_id}).scalar()
        progs = c.execute(text(
            "SELECT p.program_hash, p.source_text, p.params_json, p.envelope_json FROM missions m JOIN programs p "
            "ON m.subject_ref = 'program:' || p.program_hash WHERE m.workflow = 'qualify_program' AND m.canary = 0 "
            "AND m.state = 'CALIBRATION_PENDING' AND p.mode = 'flight' AND NOT EXISTS (SELECT 1 FROM qual_results q "
            "WHERE q.program_hash = p.program_hash AND q.gate IN ('G1', 'G2') AND q.status = 'done' "
            "AND q.created_ms > :lms) ORDER BY m.created_ms"), {"lms": locked_ms}).mappings().all()
    if not progs:
        return []
    api.register_calibration(cal)
    done = []
    for p in progs:
        h, env, source = p["program_hash"], _loads(p["envelope_json"]), p["source_text"]
        params = read_params(source)
        common = dict(destination_node=env["destination_node"], spaceport_id=env["spaceport_id"],
                      launch_azimuth_deg=float(env["launch_azimuth_deg"]),
                      payload_mass_t=float(env["payload_mass_t_max"]), wind_shear_ms=env.get("wind_shear_ms"),
                      calibration_id=cal.calibration_id, db_url=db_url, base_source=source, requested_by_task=None)
        with store.engine.begin() as c:
            c.execute(text("UPDATE qual_results SET status = 'superseded' WHERE program_hash = :h "
                           "AND gate IN ('G1', 'G2') AND status = 'done'"), {"h": h})
        g1_run = api.run_flight(h, params, seeds=[0], **common)
        g1 = api.summary(g1_run, db_url)
        store.insert_qual(program_hash=h, gate="G1", mode="flight", passed=g1["passed"], run_ref=g1_run,
                          metrics={"summary": g1["summary"], "seed0": g1["seeds"][0], "calibration_id": cal.calibration_id})
        g2_run = api.run_flight(h, params, seeds=G2_SEEDS, **common)
        g2 = api.summary(g2_run, db_url)
        failing = [r for r in g2["seeds"] if not r["g1_pass"]]
        store.insert_qual(program_hash=h, gate="G2", mode="flight", passed=g2["passed"], run_ref=g2_run,
                          metrics={"summary": g2["summary"], "failing_seeds": failing[:10],
                                   "calibration_id": cal.calibration_id})
        done.append(h)
    return done


# ---------------------------------------------------------------------------
# programs.status from the QP-n mission state (research/10 §4 item 1); the daemon never writes programs
# ---------------------------------------------------------------------------
STATUS_OF_STATE = {"RELEASED": "released", "REJECTED": "rejected", "PARKED": "rejected"}   # others -> qualifying


def sync_program_status(db_url: str | None = None) -> int:
    """Only programs that already have a QP mission: 'draft' with no mission stays for the daemon's start rule."""
    n = 0
    with engine_for(db_url).begin() as c:
        rows = c.execute(text(
            "SELECT p.program_hash, p.status, m.state FROM missions m JOIN programs p "
            "ON m.subject_ref = 'program:' || p.program_hash WHERE m.workflow = 'qualify_program' AND m.canary = 0 "
            "ORDER BY m.created_ms")).all()
        for h, status, state in rows:
            want = STATUS_OF_STATE.get(state, "qualifying")
            if status != want:
                n += c.execute(text("UPDATE programs SET status = :s WHERE program_hash = :h"),
                               {"s": want, "h": h}).rowcount
    return n


def pipeline_once(db_url: str | None = None) -> dict:
    """One pass: G2R mirrors, G3 rows, CAL-n for new nominal stand runs, proposal re-runs, locks after human
    approval, post-lock G1 + G2, programs.status sync."""
    out = {"g2r": mirror_reviews(db_url), "g3": ingest_stand_runs(db_url), "calibrations": [], "reruns": [],
           "locked": [], "requalified": [], "errors": []}
    for qid in _uncalibrated_nominals(db_url):
        try:
            out["calibrations"].append(calibrate_stand_run(qid, db_url))
        except (CalibrationError, api.TwinInputError) as e:
            out["errors"].append(f"{qid}: {e}")
    out["reruns"] = rerun_proposals(db_url)
    out["locked"] = lock_approved(db_url)
    out["requalified"] = requalify_after_lock(db_url)
    out["status_synced"] = sync_program_status(db_url)
    return out


# ---------------------------------------------------------------------------
# Canary C1 entry point (research/14 §7; research/10 §4 item 1): G0 + G1, no database writes
# ---------------------------------------------------------------------------
def qualify_canary(source: str, params: dict | None = None, *, mode: str = "flight", payload_mass_t: float = 0.0,
                   wind_shear_ms: float | None = None) -> dict:
    """G0 lint and the G1 nominal twin flight, writing no programs, qual_results, twin_runs or workflow rows.

    Returns {passed, caught_layer ('gate:G0' | 'gate:G1' | None), fail_reason (None | 'lint' | the twin's
    research/14 §5.3 fail reason, e.g. 'no_seco'), g0, g1}. params (a PARAMS dict) is rendered into the source
    when given; the canary passes the base program's params unchanged."""
    if params:
        source = render_source(params, source)
    g0 = g0_check(source, mode)
    if not g0["passed"]:
        return {"passed": False, "caught_layer": "gate:G0", "fail_reason": "lint", "g0": g0}
    if mode == "site":   # no site twin yet: the autonomy stand is the gate
        return {"passed": True, "caught_layer": None, "fail_reason": None, "g0": g0, "g1": {"basis": "official_template"}}
    cfg = FlightConfig(payload_t=payload_mass_t, wind_shear_ms=wind_shear_ms)
    [(seed, res, ok, reason)] = run_seeds(source, cfg, [0])      # model-written source: sandbox child only
    fail = None if ok else (reason or res.fail_reason or "fail")
    return {"passed": ok, "caught_layer": None if ok else "gate:G1", "fail_reason": fail, "g0": g0,
            "g1": {"seed0": res.seed_row(seed), "detail": res.detail}}


def delete_seco_branch(source: str) -> str:
    """Canary C1's source_mutation: drop each `if` in step() whose own body commands SECO (returns throttle 0 or
    latches mem["seco"]). Line-level, so the PARAMS block keeps its canonical form."""
    spans = []
    for fn in ast.parse(source).body:
        if isinstance(fn, ast.FunctionDef) and fn.name == "step":
            spans += [(n.lineno, n.end_lineno) for n in ast.walk(fn)
                      if isinstance(n, ast.If) and not n.orelse and any(_commands_seco(s) for s in n.body)]
    if not spans:
        raise ValueError("no SECO branch in step()")
    lines = source.splitlines(keepends=True)
    return "".join(line for i, line in enumerate(lines, 1) if not any(a <= i <= b for a, b in spans))


def _commands_seco(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Dict):
        return any(isinstance(k, ast.Constant) and k.value == "throttle" and isinstance(v, ast.Constant)
                   and v.value == 0 for k, v in zip(stmt.value.keys, stmt.value.values))
    if isinstance(stmt, ast.Assign):
        return any(isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value == "seco"
                   for t in stmt.targets)
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m ground_segment.twin.qualify")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit", help="enter a hand-written program into qualification (G0 -> G1 -> G2)")
    s.add_argument("--mode", choices=("flight", "site"), required=True)
    s.add_argument("--phase", default="ascent")
    s.add_argument("--name", required=True)
    s.add_argument("--source", required=True)
    s.add_argument("--envelope", required=True, help="JSON with " + ", ".join(ENVELOPE_KEYS))
    s.add_argument("--wind-shear", type=float, default=None, help="live wind_shear_ms for G1/G2 (default: calibration nominal)")
    a = ap.parse_args(argv)
    src = open(a.source, encoding="utf-8").read()
    res = submit(mode=a.mode, phase=a.phase, name=a.name, source_text=src, envelope=json.loads(a.envelope),
                 wind_shear_ms=a.wind_shear)
    print(json.dumps(res, indent=1))
    sys.exit(0 if res["status"] == "draft" else 1)


if __name__ == "__main__":
    main()
