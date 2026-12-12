"""Qualification pipeline entry for hand-written programs (research/10 §3 item 7; research/13 §7.1).

    python -m ground_segment.twin.qualify submit --mode flight --phase ascent --name ascent-v1 \
        --source flight_sw/ascent_param.py \
        --envelope '{"destination_node":"leo_return","payload_mass_t_max":13.5,"spaceport_id":"<home>","launch_azimuth_deg":45,"blueprint_id":"bp_starter_lifter_mk1"}'

Inserts a `programs` row (status 'draft', patch_ref 'human:<n>', parent_hash NULL) and runs G0 -> G1 -> G2 at
once, writing one `qual_results` row per gate. Never calls the paid stand: the daemon does G3 inside qualify_program.
"""
from __future__ import annotations

import argparse
import json
import sys

from tools.lint_vm import g0_check

from sqlalchemy import text

from . import api
from .calibrate import CalibrationError, calibrate_stand_run, lock_approved, rerun_proposals
from .ledger import register_hitl_shots
from .params import program_hash, read_params, render_source
from .store import TwinRunStore, engine_for

G2_SEEDS = list(range(1, 51))
ENVELOPE_KEYS = ("destination_node", "payload_mass_t_max", "spaceport_id", "launch_azimuth_deg", "blueprint_id")


def submit(*, mode: str, phase: str, name: str, source_text: str, envelope: dict, db_url: str | None = None,
           wind_shear_ms: float | None = None) -> dict:
    missing = [k for k in ENVELOPE_KEYS if k not in envelope]
    if missing:
        raise ValueError(f"envelope missing {missing}")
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


def _stand_g3(sr) -> tuple[str, bool, str | None, dict]:
    """(mode, passed, scenario, metrics) for one finished stand run."""
    req, resp = _loads(sr["request_json"]), _loads(sr["response_json"])
    d = resp["data"] if isinstance(resp.get("data"), dict) else resp
    ok_http = sr["http_status"] == 200
    if sr["kind"] == "flight":
        keys = ("outcome", "diagnostic", "achieved_apoapsis_m", "achieved_periapsis_m", "peak_q_pa", "peak_g_load",
                "flight_time_s", "propellant_remaining_t", "delta_v_expended_ms")
        metrics = {k: d.get(k) for k in keys if k in d}
        metrics.update(http_status=sr["http_status"], seed=req.get("dispersion_seed", req.get("seed")),
                       payload_mass_t=req.get("payload_mass_t"), wind_shear_ms=req.get("wind_shear_ms"),
                       launch_azimuth_deg=req.get("launch_azimuth_deg"), spaceport_id=req.get("spaceport_id"))
        if not ok_http:
            metrics["error"] = d.get("error", d)
        scenario = "weather_go" if str(sr["mission_id"]).startswith("LM-") else None
        return "flight", ok_http and d.get("outcome") == "success", scenario, metrics
    health = d.get("min_health")
    metrics = {k: d.get(k) for k in ("outcome", "min_health", "diagnostic", "ticks") if k in d}
    metrics["http_status"] = sr["http_status"]
    if not ok_http:
        metrics["error"] = d.get("error", d)
    passed = ok_http and d.get("outcome") == "survived" and health is not None and float(health) >= SITE_MIN_HEALTH
    return "site", passed, req.get("scenario", "lunar_night"), metrics


def ingest_stand_runs(db_url: str | None = None) -> list[str]:
    """One G3 row per finished ('done') stand run that has none yet (run_ref = stand_run_id)."""
    store = TwinRunStore(db_url)
    with store.engine.connect() as c:
        rows = c.execute(text(
            "SELECT s.stand_run_id, s.kind, s.program_hash, s.mission_id, s.request_json, s.response_json, "
            "s.http_status, s.cost_usd FROM stand_runs s WHERE s.status = 'done' AND NOT EXISTS "
            "(SELECT 1 FROM qual_results q WHERE q.run_ref = s.stand_run_id AND q.gate = 'G3') "
            "ORDER BY s.created_ms, s.stand_run_id")).mappings().all()
    made = []
    for sr in rows:
        mode, passed, scenario, metrics = _stand_g3(sr)
        made.append(store.insert_qual(program_hash=sr["program_hash"], gate="G3", mode=mode, passed=passed,
                                      run_ref=sr["stand_run_id"], metrics=metrics, scenario=scenario,
                                      cost_usd=float(sr["cost_usd"] or 0.0)))
    return made


def _uncalibrated_nominals(db_url: str | None) -> list[str]:
    """The first nominal flight G3 row of each blueprint that has no calibration yet."""
    with engine_for(db_url).connect() as c:
        rows = c.execute(text(
            "SELECT q.qual_id, s.request_json FROM qual_results q JOIN stand_runs s ON s.stand_run_id = q.run_ref "
            "WHERE q.gate = 'G3' AND q.mode = 'flight' AND q.scenario IS NULL AND s.http_status = 200 "
            "ORDER BY q.created_ms, q.qual_id")).mappings().all()
        done_quals = {r[0].split(":", 1)[1] for r in c.execute(text("SELECT hitl_qual_ref FROM twin_calibrations"))}
        reqs = {r["qual_id"]: _loads(r["request_json"]) for r in rows}
    done_bp = {reqs[q].get("blueprint_id") for q in done_quals if q in reqs}
    out = []
    for qid, req in reqs.items():
        if req.get("dispersion_seed", req.get("seed")) is not None:
            continue   # seeded runs never build a calibration
        bp = req.get("blueprint_id")
        if qid in done_quals or bp in done_bp:
            continue
        out.append(qid)
        done_bp.add(bp)
    return out


def pipeline_once(db_url: str | None = None) -> dict:
    """One pass: G3 rows, CAL-n for new nominal stand runs, proposal re-runs, locks after human approval."""
    out = {"g3": ingest_stand_runs(db_url), "calibrations": [], "reruns": [], "locked": [], "errors": []}
    for qid in _uncalibrated_nominals(db_url):
        try:
            out["calibrations"].append(calibrate_stand_run(qid, db_url))
        except (CalibrationError, api.TwinInputError) as e:
            out["errors"].append(f"{qid}: {e}")
    out["reruns"] = rerun_proposals(db_url)
    out["locked"] = lock_approved(db_url)
    return out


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
