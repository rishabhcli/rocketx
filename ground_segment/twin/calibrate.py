"""Twin-vs-HITL calibration (research/13 §10.3; research/10 §4 item 4).

After the first nominal G3 stand run of a blueprint the qualification pipeline replays the same program, payload,
spaceport and azimuth on the twin (seed 0), aligns both traces on t, applies the tolerance table and writes a
`twin_calibrations` row (CAL-n). `twin_replay` re-runs that case with candidate constants for the Engineer tool;
`rerun_proposals` re-runs router-written calibration_proposals independently; `lock_approved` sets 'locked' only
after a human approved the daemon's approvals row (intent_ref calibration:<CAL-n>).

The stand response's sample keys are [CONFIRM AT the first G3 run]; we read the flight_playback keys
(PROTOCOL_ICD §5.6) plus the raw flight-VM telem keys in each telemetry sample.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import replace

from sqlalchemy import text

from ground_segment.common.db import dumps_json, next_counter, now_ms

from .flight_twin import FlightConfig, FlightResult
from .physics import DEFAULT_CAL, EARTH_NODES, Calibration
from .store import TwinRunStore, engine_for

SAMPLE_EVERY_S = 10.0
SAMPLE_FIELDS = ("alt_m", "v_radial_ms", "v_tangential_ms", "dyn_pressure_pa", "mass_t")
UNITS = {"alt_m": "m", "v_radial_ms": "m/s", "v_tangential_ms": "m/s", "dyn_pressure_pa": "Pa", "mass_t": "t"}
EVENT_TOL_S = {"stage_sep_t": 1.0, "fairing_jettison_t": 2.0, "seco_t": 2.0}
TRACE_CONSTANTS = ("max_q_limit_pa", "body_radius_m", "rot_vel_ms", "target_alt_m")
# the Engineer's constants (research/14 §3.5 twin_replay input), in this order
CAL_CONSTANTS = ("max_q_limit_pa", "body_radius_m", "rot_vel_ms", "fairing_mass_t", "s1_dry_t", "s2_dry_t",
                 "pad_elevation_m")


class CalibrationError(ValueError):
    pass


# ---------------------------------------------------------------------------
# tolerance table (research/13 §10.3)
# ---------------------------------------------------------------------------
def _allowance(field: str, twin: float) -> float:
    if field == "alt_m":
        return max(250.0, 0.005 * abs(twin))
    if field == "v_radial_ms":
        return 5.0
    if field == "v_tangential_ms":
        return max(10.0, 0.003 * abs(twin))
    if field == "dyn_pressure_pa":
        return max(300.0, 0.03 * abs(twin))
    if field == "mass_t":
        return 0.2
    raise KeyError(field)


def _num(x) -> str:
    x = float(x)
    return str(int(x)) if x.is_integer() else f"{x:g}"


def _pair(p) -> tuple[float | None, float | None]:
    if not isinstance(p, dict):
        return None, None
    return p.get("twin"), p.get("hitl")


def evaluate(diff: dict) -> list[str]:
    """Violations in the contract order: samples, events, peaks, SECO, constants."""
    out: list[str] = []
    for s in diff.get("samples") or []:
        t = float(s["t"])
        tw, hi = _pair(s.get("stage_idx"))
        if tw is not None and hi is not None and tw != hi:
            out.append(f"t={t:.1f} stage_idx: twin {tw} != stand {hi}")
        for f in SAMPLE_FIELDS:
            tw, hi = _pair(s.get(f))
            if tw is None or hi is None:
                continue
            d, allow = float(hi) - float(tw), _allowance(f, float(tw))
            # mass_t is inclusive; the epsilon absorbs float noise in 440.0 - 440.2
            bad = abs(d) > allow + 1e-9 if f == "mass_t" else abs(d) > allow
            if bad:
                fmt = ".1f" if f in ("v_radial_ms", "v_tangential_ms", "mass_t") else ".0f"
                out.append(f"t={t:.1f} {f}: |{abs(d):{fmt}}| {UNITS[f]} > {allow:{fmt}} {UNITS[f]}")
    events = diff.get("events") or {}
    for name, allow in EVENT_TOL_S.items():
        tw, hi = _pair(events.get(name))
        if tw is None and hi is None:
            continue
        if tw is None or hi is None:
            out.append(f"{name}: twin {tw if tw is None else _num(tw)}, stand {hi if hi is None else _num(hi)}")
        elif abs(float(hi) - float(tw)) > allow:
            out.append(f"{name}: |{abs(float(hi) - float(tw)):.1f}| s > {allow:.1f} s")
    peaks = diff.get("peaks") or {}
    tw, hi = _pair(peaks.get("peak_q_pa"))
    if tw is not None and hi is not None and abs(float(hi) - float(tw)) > 0.03 * abs(float(tw)):
        out.append(f"peak_q_pa: |{abs(float(hi) - float(tw)):.0f}| Pa > {0.03 * abs(float(tw)):.0f} Pa")
    tw, hi = _pair(peaks.get("peak_g_load"))
    if tw is not None and hi is not None and abs(float(hi) - float(tw)) > 0.2 + 1e-9:
        out.append(f"peak_g_load: |{abs(float(hi) - float(tw)):.2f}| g > 0.2 g")
    seco = diff.get("seco_state") or {}
    st, sh = seco.get("twin") or {}, seco.get("hitl") or {}
    if seco:
        if not (st.get("commanded") and sh.get("commanded")):
            out.append(f"seco commanded: twin {bool(st.get('commanded'))}, stand {bool(sh.get('commanded'))}")
        for k in ("periapsis_m", "apoapsis_m"):
            a, b = st.get(k), sh.get(k)
            if a is not None and b is not None and abs(float(b) - float(a)) > 2000.0:
                out.append(f"seco {k}: |{abs(float(b) - float(a)):.0f}| m > 2000 m")
    for k, p in (diff.get("constants") or {}).items():
        tw, hi = _pair(p)
        if tw is None or hi is None:
            continue   # not in the trace: nothing to compare
        if not math.isclose(float(tw), float(hi), rel_tol=1e-9, abs_tol=1e-3):
            out.append(f"{k}: twin {_num(tw)} != stand {_num(hi)}")
    return out


def verdict_of(violations: list[str]) -> str:
    return "within_tolerance" if not violations else "out_of_tolerance"


# ---------------------------------------------------------------------------
# traces
# ---------------------------------------------------------------------------
def twin_trace(res: FlightResult, cal: Calibration, cfg: FlightConfig) -> dict:
    return {
        "samples": res.samples,
        "events": dict(res.events),
        "peaks": {"peak_q_pa": res.peak_q_pa, "peak_g_load": res.peak_g},
        "seco": {"commanded": res.seco_t is not None, "periapsis_m": res.periapsis_m,
                 "apoapsis_m": res.apoapsis_m if math.isfinite(res.apoapsis_m) else None},
        "constants": {"max_q_limit_pa": cal.max_q_limit_pa, "body_radius_m": cal.body_radius_m,
                      "rot_vel_ms": cal.v_eq_rot_ms * math.cos(math.radians(cfg.lat_deg)),
                      "target_alt_m": cfg.target_alt_m},
    }


_EVENT_RE = re.compile(r"T\+\s*([0-9]+(?:\.[0-9]+)?)\s*s\b(.*)", re.IGNORECASE)


def _unwrap(response) -> dict:
    d = response if isinstance(response, dict) else {}
    for k in ("data", "result"):   # flat, or wrapped as the daemon's outcome_passed also accepts
        if isinstance(d.get(k), dict):
            return d[k]
    return d


def hitl_trace(response) -> dict:
    """Normalize a flight-stand response (flight_playback keys; raw telem keys per sample)."""
    d = _unwrap(response)
    tele = [s for s in d.get("telemetry") or [] if isinstance(s, dict) and "t" in s]
    events: dict = {}
    for line in d.get("events") or []:
        m = _EVENT_RE.search(str(line))
        if not m:
            continue
        t, what = float(m.group(1)), m.group(2).lower()
        if "separation" in what and "stage_sep_t" not in events:
            events["stage_sep_t"] = t
        elif "fairing" in what and "fairing_jettison_t" not in events:
            events["fairing_jettison_t"] = t
        elif "seco" in what and "seco_t" not in events:
            events["seco_t"] = t
    for prev, cur in zip(tele, tele[1:]):   # fall back on telemetry transitions
        if "stage_sep_t" not in events and prev.get("stage_idx", 0) == 0 and cur.get("stage_idx", 0) >= 1:
            events["stage_sep_t"] = float(cur["t"])
        if ("fairing_jettison_t" not in events and prev.get("fairing_attached") is True
                and cur.get("fairing_attached") is False):
            events["fairing_jettison_t"] = float(cur["t"])
    outcome = d.get("outcome")
    if "seco_t" not in events and outcome == "success" and d.get("flight_time_s") is not None:
        events["seco_t"] = float(d["flight_time_s"])
    q_vals = [float(s["dyn_pressure_pa"]) for s in tele if s.get("dyn_pressure_pa") is not None]
    g_vals = [float(s["g_load"]) for s in tele if s.get("g_load") is not None]
    first = tele[0] if tele else {}
    return {
        "samples": tele,
        "events": events,
        "peaks": {"peak_q_pa": d.get("peak_q_pa", max(q_vals) if q_vals else None),
                  "peak_g_load": d.get("peak_g_load", max(g_vals) if g_vals else None)},
        "seco": {"commanded": outcome == "success" or "seco_t" in events,
                 "periapsis_m": d.get("achieved_periapsis_m"), "apoapsis_m": d.get("achieved_apoapsis_m")},
        "constants": {k: first.get(k) for k in TRACE_CONSTANTS},
        "wind_shear_ms": first.get("wind_shear_ms"),
        "outcome": outcome,
    }


def _r(x):
    return None if x is None else round(float(x), 3)


def build_diff(twin: dict, hitl: dict, *, calibration_id: str | None, hitl_qual_ref: str | None,
               twin_run_id: str | None, sample_every_s: float = SAMPLE_EVERY_S) -> dict:
    by_t = {round(float(s["t"]) * 2) / 2: s for s in twin["samples"]}   # the twin samples every 0.5 s step
    samples = []
    for h in hitl["samples"]:
        t = float(h["t"])
        k = t / sample_every_s
        if abs(k - round(k)) > 1e-6:
            continue
        tw = by_t.get(round(t * 2) / 2)
        if tw is None:
            continue
        row = {"t": t, "stage_idx": {"twin": tw.get("stage_idx"), "hitl": h.get("stage_idx")}}
        for f in SAMPLE_FIELDS:
            if h.get(f) is None or tw.get(f) is None:
                continue
            row[f] = {"twin": _r(tw[f]), "hitl": _r(h[f]), "delta": _r(float(h[f]) - float(tw[f]))}
        samples.append(row)

    def pair(a, b):
        out = {"twin": _r(a), "hitl": _r(b)}
        if a is not None and b is not None:
            out["delta"] = _r(float(b) - float(a))
        return out

    names = set(twin["events"]) | set(hitl["events"])
    diff = {
        "calibration_id": calibration_id,
        "hitl_qual_ref": hitl_qual_ref,
        "twin_run_id": twin_run_id,
        "aligned_on": "t",
        "sample_every_s": sample_every_s,
        "samples": samples,
        "events": {n: pair(twin["events"].get(n), hitl["events"].get(n)) for n in EVENT_TOL_S if n in names},
        "peaks": {k: pair(twin["peaks"].get(k), hitl["peaks"].get(k)) for k in ("peak_q_pa", "peak_g_load")},
        "seco_state": {"twin": {k: (_r(v) if k != "commanded" else bool(v)) for k, v in twin["seco"].items()},
                       "hitl": {k: (_r(v) if k != "commanded" else bool(v)) for k, v in hitl["seco"].items()}},
        "constants": {k: {"twin": _r(twin["constants"].get(k)), "hitl": _r(hitl["constants"].get(k))}
                      for k in TRACE_CONSTANTS},
    }
    diff["violations"] = evaluate(diff)
    diff["verdict"] = verdict_of(diff["violations"])
    return diff


# ---------------------------------------------------------------------------
# constants <-> Calibration
# ---------------------------------------------------------------------------
def calibration_for(constants: dict | None, *, lat_deg: float, elevation_m: float, base: Calibration = DEFAULT_CAL,
                    calibration_id: str | None = None) -> Calibration:
    """Apply the Engineer's constants. rot_vel_ms is the trace's surface speed at the pad: v_eq = rot / cos(lat)."""
    c = dict(constants or {})
    unknown = set(c) - set(CAL_CONSTANTS)
    if unknown:
        raise CalibrationError(f"unknown constants {sorted(unknown)}; allowed {list(CAL_CONSTANTS)}")
    kw: dict = {"pad_elevation_m": float(c.get("pad_elevation_m", elevation_m))}
    for k in ("max_q_limit_pa", "body_radius_m", "fairing_mass_t", "s1_dry_t", "s2_dry_t"):
        if c.get(k) is not None:
            kw[k] = float(c[k])
    if c.get("rot_vel_ms") is not None:
        kw["v_eq_rot_ms"] = float(c["rot_vel_ms"]) / math.cos(math.radians(lat_deg))
    return replace(base, calibration_id=calibration_id, **kw)


def constants_of(cal: Calibration, lat_deg: float) -> dict:
    """The seven contract constants in force, plus v_eq_rot_ms so a field-name loader picks the rotation up."""
    return {"max_q_limit_pa": cal.max_q_limit_pa, "body_radius_m": cal.body_radius_m,
            "rot_vel_ms": round(cal.v_eq_rot_ms * math.cos(math.radians(lat_deg)), 6),
            "fairing_mass_t": cal.fairing_mass_t, "s1_dry_t": round(cal.s1_dry, 4), "s2_dry_t": round(cal.s2_dry, 4),
            "pad_elevation_m": cal.pad_elevation_m, "v_eq_rot_ms": cal.v_eq_rot_ms}


# ---------------------------------------------------------------------------
# the stand case and its replay
# ---------------------------------------------------------------------------
def _loads(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def stand_request(request_json) -> dict:
    """The stand request body. The daemon stores {"label": ..., "body": {...}} (daemon/stands.py); a flat body
    is accepted too. The label ("nominal", "seed1"...) is copied in as "_label"."""
    req = _loads(request_json) if not isinstance(request_json, dict) else request_json
    if isinstance(req.get("body"), dict):
        return {**req["body"], "_label": req.get("label")}
    return req


def stand_seed(req: dict) -> int | None:
    """None for a nominal run, else the dispersion seed."""
    seed = req.get("dispersion_seed", req.get("seed"))
    if seed is None and str(req.get("_label") or "").startswith("seed"):
        seed = req["_label"][4:]
    return None if seed is None else int(seed)


def stand_case(conn, stand_run_id: str) -> dict:
    """Everything needed to replay a flight-stand run on the twin. Takes SR-n or a G3 run_ref stand:SR-n."""
    stand_run_id = stand_run_id.removeprefix("stand:")
    from .api import spaceport
    from .sweep import HOME_SPACEPORT
    sr = conn.execute(text("SELECT stand_run_id, kind, program_hash, request_json, response_json, status "
                           "FROM stand_runs WHERE stand_run_id = :s"), {"s": stand_run_id}).mappings().first()
    if sr is None:
        raise CalibrationError(f"no stand run {stand_run_id}")
    if sr["kind"] != "flight":
        raise CalibrationError(f"{stand_run_id} is a {sr['kind']} stand run, not flight")
    req, resp = stand_request(sr["request_json"]), _loads(sr["response_json"])
    prog = conn.execute(text("SELECT source_text, envelope_json FROM programs WHERE program_hash = :h"),
                        {"h": sr["program_hash"]}).mappings().first()
    env = _loads(prog["envelope_json"]) if prog else {}
    source = req.get("script") or req.get("program_source") or (prog["source_text"] if prog else None)
    if not source:
        raise CalibrationError(f"{stand_run_id}: no program source (request script or programs row)")
    port_id = req.get("spaceport_id") or env.get("spaceport_id") or HOME_SPACEPORT
    port = spaceport(port_id)
    hitl = hitl_trace(resp)
    az = req.get("launch_azimuth_deg", env.get("launch_azimuth_deg"))
    if az is None:   # the stand's rule: 90 clamped into the corridor
        az = min(max(90.0, port["min_azimuth_deg"]), port["max_azimuth_deg"])
    target = hitl["constants"].get("target_alt_m")
    if target is None and env.get("destination_node") in EARTH_NODES:
        target = EARTH_NODES[env["destination_node"]][0]
    shear = req.get("wind_shear_ms", hitl.get("wind_shear_ms"))
    return {"stand_run_id": stand_run_id, "program_hash": sr["program_hash"], "source": source,
            "blueprint_id": req.get("blueprint_id"), "payload_mass_t": float(req.get("payload_mass_t", 0.0)),
            "spaceport_id": port_id, "lat_deg": float(port["lat_deg"]), "elevation_m": float(port.get("elevation_m", 0.0)),
            "launch_azimuth_deg": float(az), "target_alt_m": float(target or 0.0),
            "wind_shear_ms": None if shear is None else float(shear),
            "seed": stand_seed(req) or 0, "hitl": hitl}


def replay(case: dict, cal: Calibration) -> tuple[FlightResult, FlightConfig]:
    """Seed `case['seed']` on the twin in the sandbox child, sampling every 0.5 s step for alignment."""
    from .sweep import run_seeds
    cfg = FlightConfig(payload_t=case["payload_mass_t"], lat_deg=case["lat_deg"],
                       azimuth_deg=case["launch_azimuth_deg"], elevation_m=None,   # None = cal.pad_elevation_m
                       target_alt_m=case["target_alt_m"], wind_shear_ms=case["wind_shear_ms"], sample_every_s=0.5)
    (_, res, _, _), = run_seeds(case["source"], cfg, [case["seed"]], cal, workers=1)
    return res, cfg


def _replay_summary(res: FlightResult, diff: dict, case: dict, constants: dict, calibration_id: str | None) -> dict:
    within = diff["verdict"] == "within_tolerance"
    return {"kind": "calibration_replay", "calibration_id": calibration_id, "program_hash": case["program_hash"],
            "verdict": diff["verdict"], "within_tolerance": within, "violations": diff["violations"],
            "constants": constants, "passed": within, "pass_count": int(within), "run_count": 1,
            "seeds": [{**res.seed_row(case["seed"]), "g1_pass": res.outcome == "orbit"}],
            "inputs": {k: case[k] for k in ("stand_run_id", "spaceport_id", "launch_azimuth_deg", "payload_mass_t",
                                            "wind_shear_ms", "target_alt_m")}}


def _insert_calibration(conn, *, hitl_qual_ref: str, twin_run_id: str, diff: dict, constants: dict) -> str:
    cid = f"CAL-{next_counter(conn, 'CAL')}"
    diff = {**diff, "calibration_id": cid}
    conn.execute(text(
        "INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, constants_json, "
        "verdict, approval_id, locked_ms, created_ms) VALUES (:c, :q, :r, :d, :k, :v, NULL, NULL, :ms)"),
        {"c": cid, "q": hitl_qual_ref, "r": twin_run_id, "d": dumps_json(diff), "k": dumps_json(constants),
         "v": diff["verdict"], "ms": now_ms()})
    return cid


def _run_and_diff(case: dict, constants: dict | None, *, kind: str, calibration_id: str | None,
                  hitl_qual_ref: str | None, requested_by_task: str | None, db_url: str | None):
    cal = calibration_for(constants, lat_deg=case["lat_deg"], elevation_m=case["elevation_m"])
    res, cfg = replay(case, cal)
    diff = build_diff(twin_trace(res, cal, cfg), case["hitl"], calibration_id=calibration_id,
                      hitl_qual_ref=hitl_qual_ref, twin_run_id=None)
    used = constants_of(cal, case["lat_deg"])
    summary = _replay_summary(res, diff, case, used, calibration_id)
    summary["kind"] = kind
    run_id = TwinRunStore(db_url).insert(kind=kind, program_hash=case["program_hash"], params={"constants": used},
                                         seeds=[case["seed"]], calibration_id=calibration_id, summary=summary,
                                         requested_by_task=requested_by_task)
    diff["twin_run_id"] = run_id
    return run_id, diff, used, summary


# ---------------------------------------------------------------------------
# pipeline entry points
# ---------------------------------------------------------------------------
def calibrate_stand_run(qual_id: str, db_url: str | None = None) -> str:
    """Build CAL-n from a nominal G3 qual_results row: replay on the default twin, diff, write twin_calibrations."""
    eng = engine_for(db_url)
    with eng.connect() as c:
        q = c.execute(text("SELECT qual_id, run_ref, gate, mode FROM qual_results WHERE qual_id = :q"),
                      {"q": qual_id}).mappings().first()
        if q is None or q["gate"] != "G3" or q["mode"] != "flight" or not q["run_ref"]:
            raise CalibrationError(f"{qual_id} is not a flight G3 row with a stand run")
        case = stand_case(c, q["run_ref"])
    run_id, diff, used, _ = _run_and_diff(case, None, kind="flight_nominal", calibration_id=None,
                                          hitl_qual_ref=f"qual:{qual_id}", requested_by_task=None, db_url=db_url)
    with eng.begin() as c:
        return _insert_calibration(c, hitl_qual_ref=f"qual:{qual_id}", twin_run_id=run_id, diff=diff, constants=used)


def _case_for_calibration(conn, calibration_id: str) -> tuple[dict, str]:
    row = conn.execute(text("SELECT hitl_qual_ref FROM twin_calibrations WHERE calibration_id = :c"),
                       {"c": calibration_id}).first()
    if row is None:
        raise CalibrationError(f"unknown calibration {calibration_id}")
    qual_id = row[0].split(":", 1)[1]
    run_ref = conn.execute(text("SELECT run_ref FROM qual_results WHERE qual_id = :q"), {"q": qual_id}).scalar()
    if not run_ref:
        raise CalibrationError(f"{row[0]} has no stand run")
    return stand_case(conn, run_ref), row[0]


def twin_replay(calibration_id: str, constants: dict, *, requested_by_task: str | None = None,
                db_url: str | None = None) -> dict:
    """The Engineer tool (research/14 §5.2): replay the calibration's stand case with candidate constants.
    Stores a twin_runs row of kind calibration_replay; returns its summary (verdict, violations, run_id)."""
    missing = [k for k in CAL_CONSTANTS if k not in (constants or {})]
    if missing:
        raise CalibrationError(f"constants missing {missing}")
    with engine_for(db_url).connect() as c:
        case, qual_ref = _case_for_calibration(c, calibration_id)
    run_id, diff, used, summary = _run_and_diff(case, constants, kind="calibration_replay",
                                                calibration_id=calibration_id, hitl_qual_ref=qual_ref,
                                                requested_by_task=requested_by_task, db_url=db_url)
    return {**summary, "run_id": run_id}


def rerun_proposals(db_url: str | None = None) -> list[str]:
    """Re-run each 'proposed' calibration_proposals row independently; write a new twin_calibrations row for it.
    The router owns calibration_proposals.status; we only read it. A proposal counts as re-run once a
    calibration's diff_json names it."""
    eng = engine_for(db_url)
    made = []
    with eng.connect() as c:
        rows = c.execute(text("SELECT proposal_id, calibration_id, constants_json, code_defect_suspected "
                              "FROM calibration_proposals WHERE status = 'proposed' ORDER BY created_ms")).mappings().all()
        todo = []
        for p in rows:
            marker = '%' + dumps_json({"proposal_id": p["proposal_id"]})[1:-1] + '%'
            if c.execute(text("SELECT 1 FROM twin_calibrations WHERE diff_json LIKE :m"), {"m": marker}).first():
                continue
            todo.append(p)
    for p in todo:
        with eng.connect() as c:
            base = c.execute(text("SELECT constants_json FROM twin_calibrations WHERE calibration_id = :c"),
                             {"c": p["calibration_id"]}).scalar()
            case, qual_ref = _case_for_calibration(c, p["calibration_id"])
        constants = {k: v for k, v in _loads(base).items() if k in CAL_CONSTANTS}
        constants.update({k: v for k, v in _loads(p["constants_json"]).items() if k in CAL_CONSTANTS})
        run_id, diff, used, _ = _run_and_diff(case, constants, kind="calibration_replay",
                                              calibration_id=p["calibration_id"], hitl_qual_ref=qual_ref,
                                              requested_by_task=None, db_url=db_url)
        diff["proposal_id"] = p["proposal_id"]
        diff["base_calibration_id"] = p["calibration_id"]
        with eng.begin() as c:
            made.append(_insert_calibration(c, hitl_qual_ref=qual_ref, twin_run_id=run_id, diff=diff, constants=used))
    return made


def lock_approved(db_url: str | None = None) -> list[str]:
    """within_tolerance + an approved approvals row (intent_ref calibration:<CAL-n>) -> 'locked'.

    out_of_tolerance locks too when its row is approved: daemon/approvals.py raises rows only for within_tolerance
    calibrations and reviewed proposals, so an approved row for an out_of_tolerance one is a human operator override
    (used live for CAL-1, whose twin was conservative on every safety metric)."""
    locked = []
    with engine_for(db_url).begin() as c:
        rows = c.execute(text(
            "SELECT t.calibration_id, a.approval_id FROM twin_calibrations t JOIN approvals a "
            "ON a.intent_ref = 'calibration:' || t.calibration_id "
            "WHERE t.verdict IN ('within_tolerance', 'out_of_tolerance') AND a.status = 'approved' "
            "ORDER BY t.created_ms")).all()
        for cid, aid in rows:
            n = c.execute(text("UPDATE twin_calibrations SET verdict = 'locked', approval_id = :a, locked_ms = :ms "
                               "WHERE calibration_id = :c AND verdict IN ('within_tolerance', 'out_of_tolerance')"),
                          {"a": aid, "ms": now_ms(), "c": cid}).rowcount
            if n:
                locked.append(cid)
    return locked


def latest_locked(db_url: str | None = None) -> Calibration | None:
    """The locked calibration in force (D-F5), as a Calibration, or None."""
    with engine_for(db_url).connect() as c:
        row = c.execute(text("SELECT calibration_id, constants_json FROM twin_calibrations WHERE verdict = 'locked' "
                             "ORDER BY locked_ms DESC LIMIT 1")).first()
    if row is None:
        return None
    k = _loads(row[1])
    kw = {f: float(k[f]) for f in ("max_q_limit_pa", "body_radius_m", "fairing_mass_t", "s1_dry_t", "s2_dry_t",
                                   "pad_elevation_m", "v_eq_rot_ms") if k.get(f) is not None}
    return replace(DEFAULT_CAL, calibration_id=row[0], **kw)
