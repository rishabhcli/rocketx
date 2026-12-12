"""GO/NO-GO poll for launch_mission in AWAITING_WEATHER (research/13 section 7.2; research/15 section 5; CP5).

Nine stations vote in this fixed order: lint (G0), twin (G1), sweep (G2 + the live-shear sweep), reviewer (G2R),
stand (G3), calibration (lock), weather (R6), policy (evaluate() on the launch batch, R6 excluded) and budget
(R4/R5 headroom). Decision: any no_go -> no_go; otherwise any hold -> hold; otherwise go.

Everything here is DB reads (load_facts), pure functions (stations, decide) or the one go_polls INSERT. The twin
library work runs in a thread executor (SweepRunner) so the 1 Hz loop never waits on it: the 50-seed live-shear
sweep starts on entering AWAITING_WEATHER, and the flight shots register at GO; the executor starts each job
and a later tick's reducer reads its result from the world.
"""
from __future__ import annotations

import json
import logging
import math
import threading
from concurrent.futures import Executor, ThreadPoolExecutor

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db
from ground_segment.daemon import policy
from ground_segment.daemon.workflow import GoPollRow

log = logging.getLogger("daemon.go_poll")

STATIONS = ("lint", "twin", "sweep", "reviewer", "stand", "calibration", "weather", "orbit", "policy", "budget")
# orbit: the destination's LIVE collision risk from the world cache's catalog refresh (every 8 ticks).
# Two kits died at sso_polar (100% risk, Kessler cascade 87 t -> 1,400 t debris); LEO followed within ~200 ticks.
ORBIT_RISK_LIMIT_PCT = 30.0     # the kessler_debris stand at 38% kept health 1.0 for 72 ticks; keep a margin
ORBIT_DATA_MAX_AGE_TICKS = 20
CLEARANCES = ("clear", "caution", "scrub")
SWEEP_SEEDS = list(range(1, 51))      # the live-shear sweep: seeds 1-50 (research/13 sections 7.2, 10.2 G2)
# The sweep starts as soon as the mission enters AWAITING_WEATHER (research/10 section 2.1 step 12 allows it; a
# 50-seed sweep measured ~0.2 s, so this costs nothing) and its result is used at GO while it is valid. It goes
# stale when the live shear has moved materially since it ran (max(1.0 m/s, 10% of the swept shear)), when it is
# older than STALE_SWEEP_TICKS, or when the locked calibration changed; a stale sweep is simply re-run.
# STALE_SWEEP_TICKS = 60 (2.5 min at the live 2.5 s/tick): sweeps are cheap, so the shots stay close to the launch.
SHEAR_MATERIAL_MS = 1.0
SHEAR_MATERIAL_FRAC = 0.10
STALE_SWEEP_TICKS = 60
SWEEP_RETRY_TICKS = 10                # a sweep that raised is retried after this many ticks
LONG_HOLD_TICKS = 60                  # hold or scrub longer than this -> the Strategist event (section 7.2)
# [CONFIRM] whether launch_transit charges anything at the home pad. Fuel is bought in the fuel step, so the
# launch step's own spend is taken as $0 until a receipt shows otherwise; the budget station uses this number.
LAUNCH_EST_COST_USD = 0.0


# ---- DB reads ----------------------------------------------------------------------------

def _loads(s, default):
    try:
        v = json.loads(s) if isinstance(s, str) else s
    except ValueError:
        return default
    return default if v is None else v


def locked_calibration(conn: Connection, blueprint_id: str | None) -> dict | None:
    """The newest locked calibration for this blueprint. A calibration's blueprint comes from its HITL qual row's
    program envelope; when either side is unknown, any locked calibration counts (as R12 does)."""
    rows = conn.execute(text("""
        SELECT c.calibration_id, c.constants_json, c.locked_ms, p.envelope_json
        FROM twin_calibrations c
        LEFT JOIN qual_results q ON 'qual:' || q.qual_id = c.hitl_qual_ref
        LEFT JOIN programs p ON p.program_hash = q.program_hash
        WHERE c.verdict = 'locked'
        ORDER BY coalesce(c.locked_ms, 0) DESC, c.created_ms DESC""")).mappings().all()
    for r in rows:
        bp = _loads(r["envelope_json"], {}).get("blueprint_id")
        if blueprint_id is None or bp is None or bp == blueprint_id:
            return {"calibration_id": r["calibration_id"], "constants_json": r["constants_json"]}
    return None


def _catalog_spaceport(conn: Connection, spaceport_id: str | None) -> dict | None:
    if not spaceport_id:
        return None
    row = conn.execute(text("SELECT payload_json FROM catalog_cache WHERE section = 'earth_spaceports'")).first()
    ports = _loads(row[0], []) if row else []
    for p in ports if isinstance(ports, list) else []:
        if isinstance(p, dict) and p.get("id") == spaceport_id:
            return p
    return None


def load_facts(conn: Connection, mission: dict, params: dict, flight: dict | None) -> dict:
    """Everything the nine stations read, for the program bound to this mission."""
    h = flight["program_hash"] if flight else None
    quals: dict[str, list[dict]] = {}
    if h:
        for r in conn.execute(text("""
                SELECT qual_id, gate, passed, scenario, run_ref, created_tick, created_ms FROM qual_results
                WHERE program_hash = :h AND mode = 'flight' AND status = 'done'
                ORDER BY created_ms DESC, created_tick DESC, qual_id DESC"""), {"h": h}).mappings():
            quals.setdefault(r["gate"], []).append(dict(r))
    blueprint = params.get("vehicle_blueprint_id") or ((flight or {}).get("envelope") or {}).get("blueprint_id")
    pulse = conn.execute(text("""
        SELECT stream_epoch, seq, tick, home_spaceport_id, home_clearance, home_wind_shear_ms
        FROM telemetry ORDER BY stream_epoch DESC, tick DESC LIMIT 1""")).mappings().first()
    weather = None
    if pulse is not None:
        weather = {"ref": f"packet:{pulse['stream_epoch']}:{pulse['seq']}", "tick": int(pulse["tick"]),
                   "home_spaceport_id": pulse["home_spaceport_id"], "clearance": pulse["home_clearance"],
                   "wind_shear_ms": None if pulse["home_wind_shear_ms"] is None else float(pulse["home_wind_shear_ms"])}
    last = conn.execute(text("""
        SELECT poll_id, decision, tick FROM go_polls WHERE mission_id = :m
        ORDER BY tick DESC, created_ms DESC LIMIT 1"""), {"m": mission["mission_id"]}).mappings().first()
    return {
        "program_hash": h,
        "quals": quals,
        "calibration": locked_calibration(conn, blueprint),
        "weather": weather,
        "r6_caution_go": float(db.policy_param(conn, "r6_caution_go") or 0.0),
        "spaceport_id": params.get("spaceport_id"),
        "spaceport": _catalog_spaceport(conn, params.get("spaceport_id")),
        "last_poll": dict(last) if last else None,
        "orbit": _orbit_facts(conn, params.get("destination_node")),
        "has_kit": params.get("payload_kind") in ("compute_kit", "power_kit") and not params.get("kit_dropped"),
        "pulse_tick": None if pulse is None else int(pulse["tick"]),
    }


def _orbit_facts(conn: Connection, dest: str | None) -> dict:
    """The destination node's live collision risk and debris, with the catalog tick they were read at."""
    rows = {r[0]: r[1] for r in conn.execute(text(
        "SELECT section, payload_json FROM catalog_cache WHERE section IN ('nodes', 'tick')"))}
    nodes = _loads(rows.get("nodes"), {})
    node = (nodes.get(dest) if isinstance(nodes, dict) else
            next((n for n in nodes if isinstance(n, dict) and n.get("id") == dest), None)) if dest else None
    tick = _loads(rows.get("tick"), None)
    return {"dest": dest, "risk_pct": _num((node or {}).get("collision_risk_pct")),
            "debris_t": _num((node or {}).get("orbital_debris_t")), "catalog_tick": tick if type(tick) is int else None}


# ---- stations (pure) -------------------------------------------------------------------------

def _vote(station: str, vote: str, ref: str | None = None, **detail) -> dict:
    return {"station": station, "vote": vote, "ref": ref, "detail": detail}


def _num(v):
    return None if v is None or (isinstance(v, float) and math.isinf(v)) else v


def _gate(station: str, rows: list[dict], gate: str) -> dict:
    if not rows:
        return _vote(station, "no_go", None, reason=f"no {gate} result for the bound program")
    r = rows[0]
    ref = f"qual:{r['qual_id']}"
    return _vote(station, "go", ref) if r["passed"] else _vote(station, "no_go", ref, reason=f"{gate} failed")


def sweep_passed(live: dict | None) -> bool:
    if not live or live.get("state") != "done":
        return False
    total = int(live.get("total") or 0)
    return total == len(SWEEP_SEEDS) and int(live.get("passed") or 0) == total and live.get("all_ok") is not False


def shear_moved(swept_ms: float | None, live_ms: float | None) -> bool:
    if swept_ms is None or live_ms is None:
        return False
    return abs(float(live_ms) - float(swept_ms)) >= max(SHEAR_MATERIAL_MS, SHEAR_MATERIAL_FRAC * abs(float(swept_ms)))


def sweep_stale(live: dict, live_shear_ms: float | None, tick: int | None, calibration_id: str | None) -> str | None:
    """Why a finished sweep no longer stands for this launch, or None while it does."""
    if shear_moved(live.get("wind_shear_ms"), live_shear_ms):
        return f"live shear {live_shear_ms} m/s vs {live.get('wind_shear_ms')} m/s swept"
    done = live.get("done_tick")
    if tick is not None and done is not None and tick - int(done) > STALE_SWEEP_TICKS:
        return f"older than {STALE_SWEEP_TICKS} ticks (done at tick {done})"
    if calibration_id and live.get("calibration_id") and calibration_id != live["calibration_id"]:
        return f"calibration {calibration_id} replaced {live['calibration_id']}"
    return None


def g2_passed(facts: dict) -> bool:
    rows = (facts.get("quals") or {}).get("G2") or []
    return bool(rows and rows[0]["passed"])


def _sweep(rows: list[dict], live: dict | None) -> dict:
    g2 = _gate("sweep", rows, "G2")
    if g2["vote"] != "go":
        return g2
    g2_ref = g2["ref"]
    state = (live or {}).get("state")
    if state is None or state == "idle":
        return _vote("sweep", "hold", g2_ref, reason="live-shear sweep runs when every other station is go")
    if state == "running":
        return _vote("sweep", "hold", g2_ref, reason="live-shear sweep running", started_tick=live.get("tick"))
    if state == "error":
        return _vote("sweep", "hold", g2_ref, reason="live-shear sweep error", error=live.get("error"))
    ref = f"twin:{live['run_id']}" if live.get("run_id") else g2_ref
    detail = {"g2_ref": g2_ref, "passed": live.get("passed"), "total": live.get("total"),
              "wind_shear_ms": live.get("wind_shear_ms"), "calibration_id": live.get("calibration_id")}
    if sweep_passed(live):
        return _vote("sweep", "go", ref, **detail)
    return _vote("sweep", "hold", ref, reason=f"live-shear sweep {live.get('passed')}/{live.get('total')}", **detail)


def _stand(rows: list[dict]) -> dict:
    rows = [r for r in rows if r.get("scenario") != "weather_go"]    # R6 caution checks never gate the program
    if not rows:
        return _vote("stand", "no_go", None, reason="no G3 stand result for the bound program")
    bad = [r for r in rows if not r["passed"]]
    if bad:
        return _vote("stand", "no_go", f"qual:{bad[0]['qual_id']}", reason="a G3 stand run failed")
    return _vote("stand", "go", f"qual:{rows[0]['qual_id']}", runs=len(rows))


def _calibration(cal: dict | None) -> dict:
    if cal is None:
        return _vote("calibration", "hold", None, reason="no locked calibration for the blueprint")
    return _vote("calibration", "go", cal["calibration_id"])


def clearance_of(facts: dict) -> str:
    c = (facts.get("weather") or {}).get("clearance")
    return c if c in CLEARANCES else "unknown"


def _weather(facts: dict) -> dict:
    w = facts.get("weather")
    if w is None:
        return _vote("weather", "hold", None, reason="no telemetry pulse yet", clearance="unknown")
    ref, clearance = w["ref"], clearance_of(facts)
    port, home = facts.get("spaceport_id"), w.get("home_spaceport_id")
    if port and home and port != home:
        # [CONFIRM] where live weather for a second pad appears (research/13 section 7.2): home pad only until then
        return _vote("weather", "hold", ref, reason="live weather is known only for the home pad", clearance="unknown",
                     spaceport_id=port, home_spaceport_id=home)
    if clearance == "clear":
        return _vote("weather", "go", ref, clearance=clearance, wind_shear_ms=w.get("wind_shear_ms"))
    reason = "R6 v1: caution and scrub hold" if clearance in ("caution", "scrub") else "clearance unknown"
    if clearance == "caution" and facts.get("r6_caution_go"):
        # R6 v2 (the caution stand check) is research/10 section 2.3, after CP5; keep the v1 hold until it exists.
        reason = "R6 v2 caution check not built yet: v1 holds"
    return _vote("weather", "hold", ref, reason=reason, clearance=clearance, wind_shear_ms=w.get("wind_shear_ms"))


def _orbit(facts: dict) -> dict:
    """Kit launches only: NO_GO into a live >= 30% collision orbit; HOLD when the risk is unknown or stale."""
    o = facts.get("orbit") or {}
    if not facts.get("has_kit"):
        return _vote("orbit", "go", None, reason="no kit aboard")
    ref = f"metric:catalog@{o.get('catalog_tick')}" if o.get("catalog_tick") is not None else None
    if o.get("risk_pct") is None or o.get("catalog_tick") is None:
        return _vote("orbit", "hold", ref, reason=f"no live collision risk for {o.get('dest')}")
    pulse = facts.get("pulse_tick")
    if pulse is not None and pulse - o["catalog_tick"] > ORBIT_DATA_MAX_AGE_TICKS:
        return _vote("orbit", "hold", ref, reason=f"collision risk is {pulse - o['catalog_tick']} ticks old")
    if o["risk_pct"] >= ORBIT_RISK_LIMIT_PCT:
        return _vote("orbit", "no_go", ref, reason=f"{o['dest']} collision risk {o['risk_pct']:.1f}% >= "
                                                   f"{ORBIT_RISK_LIMIT_PCT:.0f}% (debris {o.get('debris_t') or 0:.1f} t)")
    return _vote("orbit", "go", ref, risk_pct=o["risk_pct"])


def _policy(world: dict, intent: dict) -> dict:
    pw = dict(world)
    pw["home_clearance"] = "clear"           # R6 is the weather station's vote, not this one
    d = policy.evaluate(intent, pw)
    if d["allowed"]:
        return _vote("policy", "go", None)
    return _vote("policy", "no_go", d["rule_id"], rule_id=d["rule_id"],
                 **{k: _num(v) for k, v in d["detail"].items() if k != "rule_id"})


def _budget(world: dict, intent: dict, params: dict) -> dict:
    cost = float(intent.get("est_cost_usd") or 0.0)
    cash = float(world.get("cash_usd", math.inf))
    floor = float(world.get("reserve_floor_usd", 600000.0))
    cap = float(world.get("per_mission_cap_usd", math.inf))
    if params.get("max_spend_usd") is not None:
        cap = min(cap, float(params["max_spend_usd"]))
    committed = float(params.get("committed_usd") or 0.0)
    detail = {"cost_usd": cost, "cash_headroom_usd": _num(cash - cost - floor),
              "cap_headroom_usd": _num(cap - committed - cost)}
    # Same convention as policy.evaluate: a $0 step is never blocked by R4/R5.
    if cost > 0 and cash - cost < floor:
        return _vote("budget", "hold", None, rule_id="R4", **detail)
    if cost > 0 and committed + cost > cap:
        return _vote("budget", "hold", None, rule_id="R5", **detail)
    return _vote("budget", "go", None, **detail)


def stations(facts: dict, world: dict, intent: dict, live: dict | None, params: dict) -> list[dict]:
    """The ten votes, in the fixed order."""
    q = facts.get("quals") or {}
    return [
        _gate("lint", q.get("G0") or [], "G0"),
        _gate("twin", q.get("G1") or [], "G1"),
        _sweep(q.get("G2") or [], live),
        _gate("reviewer", q.get("G2R") or [], "G2R"),
        _stand(q.get("G3") or []),
        _calibration(facts.get("calibration")),
        _weather(facts),
        _orbit(facts),
        _policy(world, intent),
        _budget(world, intent, params),
    ]


def decide(votes: list[dict]) -> str:
    vs = {v["vote"] for v in votes}
    return "no_go" if "no_go" in vs else "hold" if "hold" in vs else "go"


# ---- the one write --------------------------------------------------------------------------

def insert_poll(conn: Connection, mission_id: str, tick: int, row: GoPollRow) -> str:
    poll_id = f"GP-{db.next_counter(conn, 'GP')}"
    conn.execute(text("""
        INSERT INTO go_polls (poll_id, mission_id, tick, decision, votes_json, prediction_ids_json, weather_clearance,
          live_shear_ms, created_ms)
        VALUES (:p, :m, :tick, :d, :v, :pr, :w, :s, :t)"""),
        {"p": poll_id, "m": mission_id, "tick": tick, "d": row.decision, "v": db.dumps_json(row.votes),
         "pr": db.dumps_json(list(row.prediction_ids)), "w": row.weather_clearance, "s": row.live_shear_ms,
         "t": db.now_ms()})
    not_go = [f"{v['station']}={v['vote']}" for v in row.votes if v["vote"] != "go"]
    log.info("go_poll poll=%s mission=%s decision=%s not_go=%s predictions=%s", poll_id, mission_id, row.decision,
             not_go, row.prediction_ids)
    if row.decision == "no_go":
        log.warning("go_poll_no_go mission=%s stations=%s: alert the station owners", mission_id, not_go)
    return poll_id


# ---- the live-shear sweep, off the loop thread -------------------------------------------------

class SweepRunner:
    """Background jobs per mission, off the 1 Hz loop thread: 'sweep' (the live-shear sweep) and 'shots'
    (registering the flight shots at GO, a few inserts). The reducer reads their status from the world."""

    def __init__(self, executor: Executor | None = None):
        self._executor = executor
        self._jobs: dict[tuple[str, str], dict] = {}
        self._lock = threading.Lock()

    def _pool(self) -> Executor:
        if self._executor is None:
            # 2 workers: a GO-time shot registration never queues behind another mission's sweep
            self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="go-sweep")
        return self._executor

    def submit(self, mission_id: str, kind: str, tick: int, fn, kwargs: dict) -> bool:
        """Start fn(**kwargs) unless this mission's job of this kind is still running. Returns True if started."""
        with self._lock:
            j = self._jobs.get((mission_id, kind))
            if j and not j["future"].done():
                return False
            fut = self._pool().submit(fn, **kwargs)
            self._jobs[(mission_id, kind)] = {"future": fut, "tick": tick, "subject_ref": kwargs.get("subject_ref"),
                                              "wind_shear_ms": kwargs.get("wind_shear_ms")}
        log.info("go_job_started mission=%s kind=%s tick=%s", mission_id, kind, tick)
        return True

    def wait(self, mission_id: str, kind: str, timeout: float | None = None) -> None:
        """Block until the job finishes (tests and shutdown only; the loop never calls this)."""
        with self._lock:
            j = self._jobs.get((mission_id, kind))
        if j is not None:
            try:
                j["future"].result(timeout)
            except Exception:
                pass

    def status(self, mission_id: str, kind: str, subject_ref: str | None = None) -> dict | None:
        with self._lock:
            j = self._jobs.get((mission_id, kind))
        if j is None or (subject_ref is not None and j["subject_ref"] != subject_ref):
            return None
        base = {"tick": j["tick"]}
        if kind == "sweep":
            base["wind_shear_ms"] = j["wind_shear_ms"]
        else:
            base["subject_ref"] = j["subject_ref"]
        f = j["future"]
        if not f.done():
            return {**base, "state": "running"}
        exc = f.exception()
        if exc is not None:
            return {**base, "state": "error", "error": repr(exc)[:300]}
        res = dict(f.result() or {})
        out = {**base, "state": "done"}
        if kind == "sweep":
            out.update(run_id=res.get("run_id"), passed=int(res.get("passed") or 0), total=int(res.get("total") or 0),
                       all_ok=bool(res.get("all_ok")), calibration_id=res.get("calibration_id"))
        else:
            out["prediction_ids"] = [str(p) for p in (res.get("prediction_ids") or []) if isinstance(p, str)]
            if res.get("registration_error"):
                out["registration_error"] = str(res["registration_error"])[:200]
        return out


_RUNNER: SweepRunner | None = None


def runner() -> SweepRunner:
    global _RUNNER
    if _RUNNER is None:
        _RUNNER = SweepRunner()
    return _RUNNER


def set_runner(r: SweepRunner | None) -> None:
    """Tests (and a restarted daemon) start from a fresh runner: in-flight jobs do not survive a restart."""
    global _RUNNER
    _RUNNER = r


def _register_spaceport(twin, spaceport: dict | None) -> None:
    """The twin library looks spaceports up in a catalog file the daemon may not have; the world cache holds the
    catalog in catalog_cache, so hand the pad to the library first. Best effort."""
    if spaceport and all(k in spaceport for k in ("id", "lat_deg", "min_azimuth_deg", "max_azimuth_deg")):
        try:
            twin.register_spaceport(spaceport["id"], lat_deg=float(spaceport["lat_deg"]),
                                    elevation_m=float(spaceport.get("elevation_m") or 0.0),
                                    min_azimuth_deg=float(spaceport["min_azimuth_deg"]),
                                    max_azimuth_deg=float(spaceport["max_azimuth_deg"]))
        except Exception as e:  # the twin may still find the catalog itself
            log.warning("go_sweep_spaceport_not_registered id=%s error=%r", spaceport.get("id"), e)


def run_sweep_job(*, program_hash: str, params: dict, source_text: str | None, destination_node: str,
                  spaceport_id: str, launch_azimuth_deg: float, payload_mass_t: float, wind_shear_ms: float,
                  spaceport: dict | None = None, db_url: str | None = None) -> dict:
    """Runs in the background thread, through the twin library (S2): seeds 1-50 at the live shear on the locked
    calibration. A failing sweep raises, and the sweep station holds."""
    from ground_segment.twin import api as twin     # imported lazily: the daemon only needs it at GO
    from ground_segment.twin import calibrate
    from ground_segment.twin.params import read_params

    cal = calibrate.latest_locked(db_url)            # the library keeps calibrations per process: load it first
    if cal is not None:
        twin.register_calibration(cal)
    _register_spaceport(twin, spaceport)
    try:
        params = read_params(source_text) if source_text else params    # what the pipeline qualified
    except Exception:
        pass
    run_id = twin.run_flight(program_hash, params, seeds=list(SWEEP_SEEDS), destination_node=destination_node,
                             spaceport_id=spaceport_id, launch_azimuth_deg=float(launch_azimuth_deg),
                             payload_mass_t=float(payload_mass_t), wind_shear_ms=float(wind_shear_ms),
                             calibration_id=cal.calibration_id if cal is not None else None, db_url=db_url,
                             base_source=source_text)
    s = twin.summary(run_id, db_url=db_url)
    return {"run_id": run_id, "passed": int(s.get("pass_count") or 0), "total": int(s.get("run_count") or 0),
            "all_ok": bool(s.get("passed")), "calibration_id": cal.calibration_id if cal is not None else None}


def register_shots_job(*, run_id: str, subject_ref: str, db_url: str | None = None) -> dict:
    """At GO, before the launch batch: the four 'flight' shots from the sweep run, on subject_ref
    (batch:m:<mission_id>:launch:<n>). Never raises: a failing registration never blocks the launch
    (research/13 section 10.4 invariant 4); the launch goes with no prediction ids."""
    try:
        from ground_segment.twin import api as twin
        ids = [str(p) for p in (twin.register_flight_shots(run_id, subject_ref, db_url=db_url) or [])]
    except Exception as e:
        log.warning("flight_shots_not_registered subject=%s run=%s error=%r: launching without them",
                    subject_ref, run_id, e)
        return {"prediction_ids": [], "registration_error": repr(e)[:200]}
    if not ids:
        return {"prediction_ids": [], "registration_error": "register_flight_shots returned no ids"}
    return {"prediction_ids": ids}
