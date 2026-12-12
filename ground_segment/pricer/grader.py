"""Called Shots grader (research/13 §10.4, research/15 §3, research/14 §8 fixture F7). Owner S5.

The twin process calls grade_once(engine) every 5 s. Each pass:
1. copies each applied directive's forecast_json into one `directive_forecast` prediction
   (made_tick = the directive's tick, due_tick = made_tick + horizon_ticks; '{}' is skipped);
2. grades every 'open' prediction whose evidence exists:
   - void if observed_tick <= made_tick (registered after the event, F7), checked before the band;
   - void if the event never happened: no evidence 30 ticks after due_tick, or 600 ticks after made_tick
     when due_tick is NULL;
   - hit iff lo_value <= observed_value <= hi_value, otherwise miss
     (a payback not repaid by due_tick is a miss).

It writes only status, observed_value, observed_ref, observed_tick, graded_tick and graded_ms, with the
conditional `AND status = 'open'` update, so a graded row is never re-graded. It never deletes a row or
touches a registration column. Where a source table has no writer yet, the shot simply stays open
(and is voided by the never-happened rule once its window passes).
"""
from __future__ import annotations

from . import store

import json
import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from ground_segment.common import db

log = logging.getLogger(__name__)

VOID_AFTER_DUE_TICKS = 30
VOID_AFTER_MADE_TICKS = 600
OPERATING_WINDOW_TICKS = 30          # asset_revenue: mean over the first 30 OPERATING ticks
FORECAST_UNITS = {"revenue_per_tick_usd": "usd_per_tick", "cash_usd": "usd", "nev_usd": "usd"}

_UPDATE = text("""
    UPDATE predictions
    SET status = :status, observed_value = :observed_value, observed_ref = :observed_ref,
        observed_tick = :observed_tick, graded_tick = :graded_tick, graded_ms = :graded_ms
    WHERE prediction_id = :prediction_id AND status = 'open'
""")

# An observation: (value, ref, tick). value None with a ref means "evidence, but the shot missed by default"
# (payback overdue).
Obs = tuple


# ---- entry point -----------------------------------------------------------------

def grade_once(engine: Engine, now_tick: int | None = None) -> int:
    """One grading pass. Returns the number of rows graded (hit, miss or void) in this pass."""
    with engine.begin() as c:
        tick = _now_tick(c) if now_tick is None else int(now_tick)
        if tick is None:
            return 0
        copy_directive_forecasts(c)
        ms = db.now_ms()
        graded = 0
        rows = c.execute(text("SELECT * FROM predictions WHERE status = 'open' ORDER BY made_tick, prediction_id"))
        for p in [dict(r) for r in rows.mappings()]:
            try:
                with c.begin_nested():   # a savepoint, so a failed read cannot abort the pass on Postgres
                    outcome = _grade(c, p, tick)
            except Exception:   # one bad row never stops the pass
                log.exception("grader: cannot grade %s", p["prediction_id"])
                continue
            if outcome is None:
                continue
            status, value, ref, obs_tick = outcome
            res = c.execute(_UPDATE, {"status": status, "observed_value": value, "observed_ref": ref,
                                      "observed_tick": obs_tick, "graded_tick": tick, "graded_ms": ms,
                                      "prediction_id": p["prediction_id"]})
            graded += res.rowcount
        return graded


def _now_tick(c: Connection) -> int | None:
    t = c.execute(text("SELECT max(tick) FROM telemetry")).scalar()
    n = c.execute(text("SELECT max(tick) FROM nev_samples")).scalar()
    ticks = [int(x) for x in (t, n) if x is not None]
    return max(ticks) if ticks else None


def _grade(c: Connection, p: dict, now_tick: int):
    obs = OBSERVERS[p["kind"]](c, p)
    if obs is not None:
        value, ref, obs_tick = obs
        if obs_tick is not None and obs_tick <= p["made_tick"]:
            return "void", value, ref, obs_tick
        if value is None:
            return "miss", None, ref, obs_tick
        return ("hit" if p["lo_value"] <= value <= p["hi_value"] else "miss"), value, ref, obs_tick
    if p["kind"] == "payback":
        overdue = _payback_overdue(c, p)
        if overdue is not None:
            return "miss", None, overdue[0], overdue[1]
    deadline = (p["due_tick"] + VOID_AFTER_DUE_TICKS if p["due_tick"] is not None
                else p["made_tick"] + VOID_AFTER_MADE_TICKS)
    if now_tick > deadline:
        return "void", None, None, None
    return None


# ---- directive_forecast copy -----------------------------------------------------

def copy_directive_forecasts(c: Connection) -> int:
    """Register one directive_forecast row per applied, non-canary directive with a forecast. Idempotent."""
    rows = c.execute(text("""
        SELECT d.directive_id, d.tick, d.forecast_json
        FROM directives d
        WHERE (d.status = 'applied' OR d.applied_tick IS NOT NULL)
          AND d.canary = 0
          AND d.forecast_json <> '{}'
          AND NOT EXISTS (SELECT 1 FROM predictions p
                          WHERE p.kind = 'directive_forecast'
                            AND p.subject_ref = 'directive:' || d.directive_id)
        ORDER BY d.tick, d.directive_id
    """)).mappings().all()
    made = 0
    for d in rows:
        try:
            f = json.loads(d["forecast_json"])
            metric, lo, hi, horizon = f["metric"], float(f["lo"]), float(f["hi"]), int(f["horizon_ticks"])
        except (ValueError, KeyError, TypeError):
            log.warning("grader: directive %s has an unreadable forecast_json", d["directive_id"])
            continue
        if metric not in FORECAST_UNITS or lo > hi:
            log.warning("grader: directive %s forecast rejected (metric %r, lo %s, hi %s)",
                        d["directive_id"], metric, lo, hi)
            continue
        made_tick = int(d["tick"])
        pid = f"PR-{db.next_counter(c, 'PR')}"
        res = c.execute(text("""
            INSERT INTO predictions (prediction_id, kind, subject_ref, metric, unit, point_value, lo_value, hi_value,
                                     basis_ref, made_tick, made_ms, due_tick, status)
            VALUES (:prediction_id, 'directive_forecast', :subject_ref, :metric, :unit, NULL, :lo, :hi,
                    :basis_ref, :made_tick, :made_ms, :due_tick, 'open')
            ON CONFLICT DO NOTHING
        """), {"prediction_id": pid, "subject_ref": f"directive:{d['directive_id']}", "metric": metric,
               "unit": FORECAST_UNITS[metric], "lo": lo, "hi": hi, "basis_ref": f"directive:{d['directive_id']}",
               "made_tick": made_tick, "made_ms": db.now_ms(), "due_tick": made_tick + horizon})
        made += res.rowcount
    return made


# ---- shared readers --------------------------------------------------------------

def _loads(s) -> dict:
    if not s:
        return {}
    try:
        v = json.loads(s)
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def _flight_metric(metric: str, src: dict) -> float | None:
    """flight_playback-style keys (portal §5.6; the stand response uses the same keys, research/13 §11 default)."""
    if metric == "orbit_ok":
        out = src.get("outcome")
        return None if out is None else (1.0 if out == "success" else 0.0)
    key = {"apoapsis_km": "achieved_apoapsis_m", "periapsis_km": "achieved_periapsis_m",
           "max_q_kpa": "peak_q_pa"}[metric]
    v = src.get(key)
    return None if v is None else float(v) / 1000.0


def _revenue(row) -> float:
    return float(row["orbital_compute_revenue_usd"] or 0.0) + float(row["beamed_power_revenue_usd"] or 0.0)


def _packet(row) -> str:
    return f"packet:{row['stream_epoch']}:{row['seq']}"


_TEL = "SELECT stream_epoch, tick, seq, orbital_compute_revenue_usd, beamed_power_revenue_usd FROM telemetry"


def _launch_assemblies(c: Connection, subject_ref: str) -> list[tuple[str, str | None, int | None]]:
    """(assembly_id, destination_node, sent_tick) of the launch_transit actions behind a batch: or mission: ref."""
    if subject_ref.startswith("batch:"):
        batches = c.execute(text("SELECT batch_id, actions_json, sent_tick FROM batches WHERE batch_id = :b"),
                            {"b": subject_ref[len("batch:"):]}).mappings().all()
    elif subject_ref.startswith("mission:"):
        batches = c.execute(text("""SELECT batch_id, actions_json, sent_tick FROM batches
                                    WHERE mission_id = :m AND step = 'launch'
                                    ORDER BY created_ms, batch_id"""),
                            {"m": subject_ref[len("mission:"):]}).mappings().all()
    else:
        return []
    out = []
    for b in batches:
        try:
            actions = json.loads(b["actions_json"])
        except ValueError:
            actions = []
        found = False
        for a in actions if isinstance(actions, list) else []:
            if isinstance(a, dict) and a.get("kind") == "launch_transit" and a.get("assembly_id"):
                out.append((a["assembly_id"], a.get("destination_node"), b["sent_tick"]))
                found = True
        if not found:
            for r in c.execute(text("""SELECT subject_id FROM batch_actions
                                       WHERE batch_id = :b AND kind = 'launch_transit' AND subject_id IS NOT NULL
                                       ORDER BY action_index"""), {"b": b["batch_id"]}):
                out.append((r[0], None, b["sent_tick"]))
    return out


# ---- observers: one per kind -----------------------------------------------------

STAND_REF = "stand:"     # G3 run_ref is 'stand:SR-n' (twin/qualify.py); a bare 'SR-n' is read the same way


def _stand_run_id(run_ref: str | None) -> str | None:
    return run_ref[len(STAND_REF):] if run_ref and run_ref.startswith(STAND_REF) else run_ref


def _stand_row(c: Connection, run_ref: str | None, column: str) -> dict:
    """request_json or response_json of the stand run behind a G3 run_ref, parsed ({} if none)."""
    sid = _stand_run_id(run_ref)
    if not sid:
        return {}
    return _loads(c.execute(text(f"SELECT {column} FROM stand_runs WHERE stand_run_id = :s"), {"s": sid}).scalar())


def _stand_seed(req: dict):
    """The dispersion seed of a stand request: the daemon stores {"label", "body": {...}} (daemon/stands.py), so
    the body comes first, then a flat request's top level. None = the nominal run."""
    body = req.get("body") if isinstance(req.get("body"), dict) else {}
    for src in (body, req):
        seed = src.get("dispersion_seed", src.get("seed"))
        if seed is not None:
            return seed
    return None


def _stand_obs(c: Connection, p: dict, qual) -> Obs | None:
    if qual is None:
        return None
    src = _stand_row(c, qual["run_ref"], "response_json")
    for wrapper in ("data", "result"):      # flat, or wrapped (the daemon's outcome_passed reads "result")
        if isinstance(src.get(wrapper), dict):
            src = src[wrapper]
            break
    value = _flight_metric(p["metric"], src)
    if value is None:
        value = _flight_metric(p["metric"], _loads(qual["metrics_json"]))
    if value is None:
        return None
    return value, f"qual:{qual['qual_id']}", int(qual["created_tick"])


_QUAL = "SELECT qual_id, run_ref, metrics_json, created_tick, program_hash, scenario FROM qual_results"


def observe_stand(c: Connection, p: dict) -> Obs | None:
    """hitl_nominal, hitl_seeded, weather_go: the stand response behind a G3 qual_results row (qual:Q-n)."""
    ref = p["subject_ref"]
    if ref.startswith("qual:"):
        q = c.execute(text(f"{_QUAL} WHERE qual_id = :q"), {"q": ref[len("qual:"):]}).mappings().first()
        return _stand_obs(c, p, q)
    if ref.startswith(STAND_REF):
        sid = ref[len(STAND_REF):]
        q = c.execute(text(f"""{_QUAL} WHERE (run_ref = :prefixed OR run_ref = :bare) AND gate = 'G3'
                               ORDER BY created_tick, qual_id"""),
                      {"prefixed": f"{STAND_REF}{sid}", "bare": sid}).mappings().first()
        return _stand_obs(c, p, q)
    if ref.startswith("program:") and ":seed" in ref:
        program_hash, _, seed_s = ref[len("program:"):].rpartition(":seed")
        try:
            seed = int(seed_s)
        except ValueError:
            return None
        quals = c.execute(text(f"""{_QUAL} WHERE program_hash = :h AND gate = 'G3' AND mode = 'flight'
                                   AND (scenario IS NULL OR scenario <> 'weather_go')
                                   ORDER BY created_tick, qual_id"""), {"h": program_hash}).mappings().all()
        for q in quals:
            run_seed = _stand_seed(_stand_row(c, q["run_ref"], "request_json"))
            if (run_seed is None and seed == 0) or (run_seed is not None and int(run_seed) == seed):
                return _stand_obs(c, p, q)
    return None


def observe_flight(c: Connection, p: dict) -> Obs | None:
    """flight: the first flight_playback (flight_logs) of the launched assembly after the launch batch was sent."""
    for asm, _dest, sent_tick in _launch_assemblies(c, p["subject_ref"]):
        if sent_tick is None:   # launch not sent yet: an older flight of this vehicle must not be used
            continue
        f = c.execute(text("""SELECT * FROM flight_logs WHERE assembly_id = :a AND tick >= :t
                              ORDER BY tick, flight_id"""),
                      {"a": asm, "t": sent_tick}).mappings().first()
        if f is None:
            continue
        value = _flight_metric(p["metric"], dict(f))
        if value is None:
            return None
        return value, f"flight:{f['flight_id']}", int(f["tick"])
    return None


def _operating_tick(c: Connection, subject_ref: str) -> int | None:
    if subject_ref.startswith("mission:"):
        mid = subject_ref[len("mission:"):]
        return c.execute(text("""SELECT min(tick) FROM mission_events
                                 WHERE mission_id = :m AND to_state = 'OPERATING'"""), {"m": mid}).scalar()
    if subject_ref.startswith("asset:"):
        asm = subject_ref[len("asset:"):]
        # Exact id only: match it as a quoted JSON string, with LIKE wildcards (_ and %) escaped,
        # so asm_kit_1 never matches asm_kit_10.
        esc = asm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f'%"{esc}"%'
        return c.execute(text("""
            SELECT min(e.tick) FROM mission_events e JOIN missions m ON m.mission_id = e.mission_id
            WHERE e.to_state = 'OPERATING' AND m.workflow IN ('launch_mission','asset_care')
              AND (m.subject_ref = :asm OR m.subject_ref = :aref
                   OR m.params_json LIKE :like ESCAPE '\\' OR e.detail_json LIKE :like ESCAPE '\\')"""),
            {"asm": asm, "aref": subject_ref, "like": like}).scalar()
    return None


def observe_asset_revenue(c: Connection, p: dict) -> Obs | None:
    """Mean revenue/tick over the first 30 OPERATING ticks, from the telemetry revenue counters.

    Base = the telemetry pulse at (or just before) the OPERATING tick; end = the 30th pulse after it.
    """
    op = _operating_tick(c, p["subject_ref"])
    if op is None:
        return None
    base = c.execute(text(f"{_TEL} WHERE tick <= :t ORDER BY tick DESC LIMIT 1"), {"t": op}).mappings().first()
    if base is None:
        return None
    pulses = c.execute(text(f"{_TEL} WHERE tick > :t ORDER BY tick LIMIT {OPERATING_WINDOW_TICKS}"),
                       {"t": base["tick"]}).mappings().all()
    if len(pulses) < OPERATING_WINDOW_TICKS:
        return None
    end = pulses[-1]
    if p.get("basis_ref", "").startswith("metric:payback:cluster_"):
        from .process import compute_assets
        if len(compute_assets(c, op + OPERATING_WINDOW_TICKS)) > 1:
            return None
        changes = store.counter_growth(c, op, op + OPERATING_WINDOW_TICKS)
        if changes is None or end["tick"] != op + OPERATING_WINDOW_TICKS:
            return None
        value = changes[0] / OPERATING_WINDOW_TICKS
    else:
        value = (_revenue(end) - _revenue(base)) / (int(end["tick"]) - int(base["tick"]))
    return round(value, 6), _packet(end), int(end["tick"])


def _payback_inputs(c: Connection, p: dict):
    """(capex_usd, base telemetry row) or None. Capex from the payback_rows option named by basis_ref."""
    prefix = "metric:payback:"
    if not p["basis_ref"].startswith(prefix):
        return None
    capex = c.execute(text("""SELECT capex_usd FROM payback_rows WHERE option_key = :k
                              ORDER BY CASE WHEN tick <= :t THEN 0 ELSE 1 END,
                                       CASE WHEN tick <= :t THEN -tick ELSE tick END LIMIT 1"""),
                      {"k": p["basis_ref"][len(prefix):], "t": p["made_tick"]}).scalar()
    if capex is None:
        return None
    base = c.execute(text(f"{_TEL} WHERE tick <= :t ORDER BY tick DESC LIMIT 1"),
                     {"t": p["made_tick"]}).mappings().first()
    if base is None:
        base = c.execute(text(f"{_TEL} WHERE tick > :t ORDER BY tick LIMIT 1"),
                         {"t": p["made_tick"]}).mappings().first()
    if base is None:
        return None
    return float(capex), base


def observe_payback(c: Connection, p: dict) -> Obs | None:
    """Ticks from made_tick until revenue earned since made_tick >= capex (the crossing pulse's packet)."""
    inputs = _payback_inputs(c, p)
    if inputs is None:
        return None
    capex, base = inputs
    pad = p["basis_ref"].startswith("metric:payback:second_pad_dish_n")
    if pad:
        # Credit only the increase over pre-order compute receipts, from verified activation.
        mission = c.execute(text("""SELECT state, state_since_tick, params_json FROM missions
            WHERE workflow='capex' AND mission_id=:mid"""), {"mid":p["subject_ref"].removeprefix("mission:")}).first()
        if not mission or mission.state != "OPERATIONAL":
            return None
        params = _loads(mission.params_json)
        baseline = params.get("baseline_usd_per_tick")
        if baseline is None:
            return None
        base = c.execute(text(f"{_TEL} WHERE tick=:t"), {"t":mission.state_since_tick}).mappings().first()
        if not base or base["orbital_compute_revenue_usd"] is None:
            return None
    for r in c.execute(text(f"{_TEL} WHERE tick > :t ORDER BY tick"), {"t": base["tick"]}).mappings():
        if p["due_tick"] is not None and r["tick"] > p["due_tick"]:
            return None   # not repaid by due_tick: _payback_overdue grades the miss
        if pad:
            if r["stream_epoch"] != base["stream_epoch"] or r["orbital_compute_revenue_usd"] is None:
                return None
            earned = (r["orbital_compute_revenue_usd"] - base["orbital_compute_revenue_usd"]
                      - baseline * (r["tick"] - base["tick"]))
        else:
            earned = _revenue(r) - _revenue(base)
        if earned >= capex:
            return float(int(r["tick"]) - int(p["made_tick"])), _packet(r), int(r["tick"])
    return None


def _payback_overdue(c: Connection, p: dict):
    """(ref, tick) of the first pulse past due_tick when the capex is still not repaid; else None."""
    if p["due_tick"] is None or _payback_inputs(c, p) is None:
        return None
    r = c.execute(text(f"{_TEL} WHERE tick > :t ORDER BY tick LIMIT 1"), {"t": p["due_tick"]}).mappings().first()
    return None if r is None else (_packet(r), int(r["tick"]))


def _nev_at_or_before(c: Connection, tick: int):
    return c.execute(text("SELECT tick, nev_usd FROM nev_samples WHERE tick <= :t ORDER BY tick DESC LIMIT 1"),
                     {"t": tick}).mappings().first()


def observe_nev_experiment(c: Connection, p: dict) -> Obs | None:
    """ΔNEV from nev_samples between the experiment's start_tick and end_tick (metric:nev@<end_tick>)."""
    if not p["subject_ref"].startswith("experiment:"):
        return None
    e = c.execute(text("SELECT start_tick, end_tick, delta_usd, verdict FROM nev_experiments WHERE experiment_id = :x"),
                  {"x": p["subject_ref"][len("experiment:"):]}).mappings().first()
    if e is None or e["end_tick"] is None:
        return None
    if e["verdict"] == "inconclusive":
        return None
    if e["delta_usd"] is not None:
        return float(e["delta_usd"]), f"metric:nev@{e['end_tick']}", int(e["end_tick"])
    start, end = _nev_at_or_before(c, int(e["start_tick"])), _nev_at_or_before(c, int(e["end_tick"]))
    if start is not None and end is not None and end["tick"] > start["tick"]:
        value = float(end["nev_usd"]) - float(start["nev_usd"])
    else:
        return None
    return value, f"metric:nev@{e['end_tick']}", int(e["end_tick"])


def observe_directive_forecast(c: Connection, p: dict) -> Obs | None:
    """The metric at due_tick: the first sample in [due_tick, due_tick + 30] (metric:<metric>@<tick>)."""
    due = p["due_tick"]
    if due is None:
        return None
    window = {"lo": due, "hi": due + VOID_AFTER_DUE_TICKS}
    metric = p["metric"]
    if metric in ("nev_usd", "cash_usd"):
        r = c.execute(text(f"""SELECT tick, {metric} AS v FROM nev_samples WHERE tick >= :lo AND tick <= :hi
                               ORDER BY tick LIMIT 1"""), window).mappings().first()
        if r is None:
            return None
        return float(r["v"]), f"metric:{metric}@{r['tick']}", int(r["tick"])
    if metric == "revenue_per_tick_usd":
        r = c.execute(text(f"{_TEL} WHERE tick >= :lo AND tick <= :hi ORDER BY tick LIMIT 1"),
                      window).mappings().first()
        if r is None:
            return None
        prev = c.execute(text(f"{_TEL} WHERE tick < :t ORDER BY tick DESC LIMIT 1"),
                         {"t": r["tick"]}).mappings().first()
        if prev is None:
            return None
        value = (_revenue(r) - _revenue(prev)) / (int(r["tick"]) - int(prev["tick"]))
        return round(value, 6), f"metric:{metric}@{r['tick']}", int(r["tick"])
    return None


def observe_transfer_arrival(c: Connection, p: dict) -> Obs | None:
    """The first tick the transferred assembly is at its destination node and not in transit (packet:)."""
    for asm, dest, sent_tick in _launch_assemblies(c, p["subject_ref"]):
        if not dest:
            continue
        r = c.execute(text("""
            SELECT a.tick, t.stream_epoch, t.seq FROM assembly_telemetry a
            JOIN telemetry t ON t.stream_epoch = a.stream_epoch AND t.tick = a.tick
            WHERE a.assembly_id = :a AND a.node_id = :n AND (a.in_transit IS NULL OR a.in_transit = 0)
              AND a.tick >= :s
            ORDER BY a.tick LIMIT 1"""), {"a": asm, "n": dest, "s": sent_tick if sent_tick is not None else -1}
        ).mappings().first()
        if r is not None:
            return float(r["tick"]), _packet(r), int(r["tick"])
    return None


OBSERVERS = {
    "hitl_nominal": observe_stand,
    "hitl_seeded": observe_stand,
    "weather_go": observe_stand,
    "flight": observe_flight,
    "asset_revenue": observe_asset_revenue,
    "payback": observe_payback,
    "nev_experiment": observe_nev_experiment,
    "directive_forecast": observe_directive_forecast,
    "transfer_arrival": observe_transfer_arrival,
}
