"""The tool layer (research/14 §5): strict definitions, semantic input checks and implementations.

Implementations read our DB and call the twin library ground_segment/twin/api.py in-process; twin_run,
site_twin_run and twin_replay write twin_runs rows, through the library, with requested_by_task set to
this task. Each result is one JSON object of at most ~8 KB. Errors are ToolError(code, message) with the
research/14 §5.1 codes; the gateway sends them back as {"error": {"code", "message"}} with is_error true,
so the model can fix the call.
"""
from __future__ import annotations

import concurrent.futures
import dataclasses
import json
import math
from typing import Any, Callable, Mapping

from sqlalchemy import text
from sqlalchemy.engine import Engine

from . import prompt_assembly as pa

TOOLSETS: dict[str, tuple[str, ...]] = {
    "engineer.flight": ("trace_summary", "qual_results", "metric_series", "twin_run", "twin_run_summary"),
    "engineer.site": ("asset_status", "top_events", "qual_results", "site_twin_run", "twin_run_summary"),
    "engineer.calibration": ("twin_diff", "trace_summary", "twin_replay"),
    "reviewer": ("qual_results", "twin_run_summary", "trace_summary", "twin_run", "site_twin_run"),
    "incident_analyst": ("trace_summary", "top_events", "qual_results"),
}
RESULT_MAX_BYTES = 8000
TIMEOUT_S = {"twin_run": 60.0, "site_twin_run": 60.0, "twin_replay": 30.0}
# research/14 §5.1 says 10 seeds per call for engineers, but §3.3 step 4 asks for the failing seed plus seeds 1-10
# and the router needs a green run of >= 11 seeds; engineers get 11 (logged in docs/CHANGES.md).
SEED_CAP = {"reviewer": 5}
ENGINEER_SEED_CAP = 11
SCENARIO_CAP = {"reviewer": 2}      # engineers: 7
PROFILE_EVERY_S = 20.0
DIFF_SAMPLE_EVERY_S = 30.0
# research/14 §5.2 twin_replay constants, in schema order (the same seven names as calibrate.CAL_CONSTANTS)
CAL_CONSTANTS = ("max_q_limit_pa", "body_radius_m", "rot_vel_ms", "fairing_mass_t", "s1_dry_t", "s2_dry_t",
                 "pad_elevation_m")
UNCHANGED_ABS = 1e-3     # twin_diff shows values rounded to 3 decimals; that close to the twin's value = unchanged
MAX_SERIES = 200

# Sent without "strict": with them strict, the API 400s reviewer and engineer.flight requests ("The compiled grammar
# is too large ... reduce the number of strict tools"). Their bounds are checked by the implementations below, and a
# missing or malformed field comes back to the model as a tool error (gateway._run_tool).
NON_STRICT = frozenset({"twin_run", "site_twin_run"})

_DEFS: list[dict] | None = None


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def definitions(prompt_id: str) -> list[dict]:
    global _DEFS
    if _DEFS is None:
        _DEFS = json.loads((pa.PROMPTS_DIR / "tools.json").read_text())
    by_name = {d["name"]: d for d in _DEFS}
    return [({k: v for k, v in by_name[n].items() if k != "strict"} if n in NON_STRICT else by_name[n])
            for n in TOOLSETS.get(prompt_id, ())]


def toolset_for(engine: Engine | None, prompt_id: str, task: Mapping[str, Any]):
    """(definitions, implementations) for a looping card's task, or None for cards without tools."""
    if prompt_id not in TOOLSETS:
        return None
    layer = ToolLayer(engine, task_id=task["task_id"], role=task["role"])
    return definitions(prompt_id), layer.impls(prompt_id)


def _fit(obj: dict) -> dict:
    """Keep a result under the budget by shortening its longest list, never by cutting an object."""
    while len(json.dumps(obj, separators=(",", ":"))) > RESULT_MAX_BYTES:
        lists = [(k, v) for k, v in obj.items() if isinstance(v, list) and len(v) > 1]
        if not lists:
            break
        k, v = max(lists, key=lambda kv: len(json.dumps(kv[1])))
        keep = max(1, len(v) // 2)
        obj = {**obj, k: v[:keep], f"{k}_omitted": obj.get(f"{k}_omitted", 0) + len(v) - keep}
    return obj


def _row(r) -> dict:
    return dict(r._mapping)


class ToolLayer:
    def __init__(self, engine: Engine, *, task_id: str, role: str):
        self.engine = engine
        self.task_id = task_id
        self.role = role

    def impls(self, prompt_id: str) -> dict[str, Callable[[dict], dict]]:
        return {name: getattr(self, name) for name in TOOLSETS.get(prompt_id, ())}

    def _db_url(self) -> str:
        return self.engine.url.render_as_string(hide_password=False)

    def _timed(self, name: str, fn: Callable[[], Any]):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            fut = ex.submit(fn)
            try:
                return fut.result(timeout=TIMEOUT_S[name])
            except concurrent.futures.TimeoutError:
                raise ToolError("timeout", f"{name} took longer than {TIMEOUT_S[name]:.0f} s") from None

    # ---- input checks (research/14 §5.1) ---------------------------------------------------------

    def _check_seeds(self, seeds: list) -> list[int]:
        cap = SEED_CAP.get(self.role, ENGINEER_SEED_CAP)
        if not seeds:
            raise ToolError("invalid_argument", "seeds must list at least one seed")
        if len(seeds) > cap:
            raise ToolError("out_of_bounds", f"seeds: at most {cap} per call for the {self.role}, got {len(seeds)}")
        for s in seeds:
            if not isinstance(s, int) or isinstance(s, bool) or not 0 <= s <= 9999:
                raise ToolError("out_of_bounds", f"seeds must be integers 0-9999, got {s!r}")
        return list(seeds)

    @staticmethod
    def _check_params(params: dict) -> dict:
        from ground_segment.twin.params import ASCENT_PARAM_BOUNDS
        for k, (_, lo, hi) in ASCENT_PARAM_BOUNDS.items():
            v = params.get(k)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
                raise ToolError("out_of_bounds", f"params.{k} must be in [{lo}, {hi}], got {v!r}")
        return dict(params)

    # ---- twin tools ------------------------------------------------------------------------------

    def twin_run(self, a: dict) -> dict:
        from ground_segment.twin import api
        params = self._check_params(a["params"])
        seeds = self._check_seeds(a["seeds"])
        if not 0 <= a["payload_mass_t"] <= 30:
            raise ToolError("out_of_bounds", f"payload_mass_t must be in [0, 30], got {a['payload_mass_t']}")
        if a["wind_shear_ms"] is not None and a["wind_shear_ms"] < 0:
            raise ToolError("out_of_bounds", f"wind_shear_ms must be null or >= 0, got {a['wind_shear_ms']}")
        with self.engine.connect() as c:
            prog = c.execute(text("SELECT source_text FROM programs WHERE program_hash = :h AND mode = 'flight'"),
                             {"h": a["program_hash"]}).first()
            cal = c.execute(text("SELECT calibration_id, constants_json FROM twin_calibrations WHERE verdict = 'locked' "
                                 "ORDER BY locked_ms DESC LIMIT 1")).first()
        if prog is None:
            raise ToolError("not_found", f"no flight program {a['program_hash']}")
        cal_id = self._register_calibration(cal) if cal else None

        def run() -> str:
            # program_hash "" skips the library's hash check: new PARAMS give the program a new hash,
            # which the library computes from the base source and records on the run.
            return api.run_flight("", params, seeds=seeds, destination_node=a["destination_node"],
                                  spaceport_id=a["spaceport_id"], launch_azimuth_deg=a["launch_azimuth_deg"],
                                  payload_mass_t=a["payload_mass_t"], calibration_id=cal_id,
                                  requested_by_task=self.task_id, wind_shear_ms=a["wind_shear_ms"],
                                  db_url=self._db_url(), base_source=prog.source_text)
        try:
            run_id = self._timed("twin_run", run)
        except api.TwinInputError as e:
            raise ToolError("invalid_argument", str(e)) from None
        except ValueError as e:  # ParamError and friends
            raise ToolError("out_of_bounds", str(e)) from None
        return _fit(api.summary(run_id, db_url=self._db_url()))

    @staticmethod
    def _register_calibration(cal) -> str:
        """The library keeps calibrations per process; load the locked one from the DB before a run."""
        from ground_segment.twin import api
        from ground_segment.twin.physics import DEFAULT_CAL
        constants = json.loads(cal.constants_json or "{}")
        fields = {f.name for f in dataclasses.fields(DEFAULT_CAL)}
        values = {k: float(v) for k, v in constants.items() if k in fields and isinstance(v, (int, float))}
        api.register_calibration(dataclasses.replace(DEFAULT_CAL, calibration_id=cal.calibration_id, **values))
        return cal.calibration_id

    def twin_run_summary(self, a: dict) -> dict:
        with self.engine.connect() as c:
            row = c.execute(text("SELECT summary_json FROM twin_runs WHERE run_id = :r"), {"r": a["run_id"]}).first()
        if row is None:
            raise ToolError("not_found", f"no twin run {a['run_id']}")
        return _fit(json.loads(row[0]))

    def site_twin_run(self, a: dict) -> dict:
        from ground_segment.twin import api, site_sim
        cap = SCENARIO_CAP.get(self.role, 7)
        if not a["scenarios"] or len(a["scenarios"]) > cap:
            raise ToolError("out_of_bounds", f"scenarios: 1 to {cap} per call for the {self.role}")
        bad = [s for s in a["scenarios"] if s not in site_sim.SITE_SCENARIOS]
        if bad:
            raise ToolError("invalid_argument", f"unknown site scenarios: {bad}")
        if not 1 <= a["ticks"] <= 72:
            raise ToolError("out_of_bounds", f"ticks must be in [1, 72], got {a['ticks']}")
        seed = a["seed"]
        if not isinstance(seed, int) or isinstance(seed, bool) or not 0 <= seed <= 9999:
            raise ToolError("out_of_bounds", f"seed must be an integer 0-9999, got {seed!r}")
        try:
            params = site_sim.validate_site_params(dict(a["params"]))
        except ValueError as e:
            raise ToolError("out_of_bounds", str(e)) from None
        with self.engine.connect() as c:
            prog = c.execute(text("SELECT source_text FROM programs WHERE program_hash = :h AND mode = 'site'"),
                             {"h": a["program_hash"]}).first()
        if prog is None:
            raise ToolError("not_found", f"no site program {a['program_hash']}")

        def run() -> str:
            return api.run_site("", params, scenarios=list(a["scenarios"]), ticks=int(a["ticks"]),
                                seeds=[seed], requested_by_task=self.task_id, db_url=self._db_url(),
                                base_source=prog.source_text)
        try:
            run_id = self._timed("site_twin_run", run)
        except api.TwinInputError as e:
            raise ToolError("invalid_argument", str(e)) from None
        return _fit(api.summary(run_id, db_url=self._db_url()))

    def twin_diff(self, a: dict) -> dict:
        with self.engine.connect() as c:
            row = c.execute(text("SELECT calibration_id, hitl_qual_ref, twin_run_id, diff_json, constants_json, "
                                 "verdict FROM twin_calibrations WHERE calibration_id = :c"),
                            {"c": a["calibration_id"]}).first()
        if row is None:
            raise ToolError("not_found", f"no calibration {a['calibration_id']}")
        diff = json.loads(row.diff_json)
        samples = diff.get("samples") or []
        diff["samples"] = [s for s in samples
                           if isinstance(s.get("t"), (int, float)) and s["t"] % DIFF_SAMPLE_EVERY_S == 0]
        diff.setdefault("verdict", row.verdict)
        constants = json.loads(row.constants_json or "{}")
        # the twin's seven constants, so the model can fill twin_replay and name each twin_value
        diff["twin_constants"] = {k: constants[k] for k in CAL_CONSTANTS if k in constants}
        return _fit({"calibration_id": row.calibration_id, "hitl_qual_ref": row.hitl_qual_ref,
                     "twin_run_id": row.twin_run_id, **diff})

    def _check_constants(self, calibration_id: str, constants: dict) -> dict:
        """All seven constants as numbers. A constant that differs from the calibration's twin value must be inside
        its research/14 §3.5 bound (the router's check on suspects), so a green replay is one the router accepts.
        An unchanged constant is replayed at the twin's exact value."""
        from .router_engineering import CAL_RANGES, CAL_SETS
        with self.engine.connect() as c:
            row = c.execute(text("SELECT diff_json, constants_json FROM twin_calibrations WHERE calibration_id = :c"),
                            {"c": calibration_id}).first()
        if row is None:
            raise ToolError("not_found", f"no calibration {calibration_id}")
        missing = [k for k in CAL_CONSTANTS if constants.get(k) is None]
        extra = sorted(set(constants) - set(CAL_CONSTANTS))
        if missing or extra:
            raise ToolError("invalid_argument", f"constants must list exactly {list(CAL_CONSTANTS)}; "
                                                f"missing {missing}, unknown {extra}")
        twin = json.loads(row.constants_json or "{}")
        trace = {k: v.get("hitl") for k, v in (json.loads(row.diff_json or "{}").get("constants") or {}).items()
                 if isinstance(v, dict)}
        out = {}
        for k in CAL_CONSTANTS:
            v = constants[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
                raise ToolError("out_of_bounds", f"constants.{k} must be a finite number, got {v!r}")
            v, base = float(v), twin.get(k)
            if isinstance(base, (int, float)) and math.isclose(v, base, rel_tol=1e-9, abs_tol=UNCHANGED_ABS):
                out[k] = float(base)
                continue
            tv = trace.get(k)
            allowed = sorted(set(CAL_SETS.get(k, ())) | ({float(tv)} if tv is not None else set()))
            match = next((x for x in allowed if math.isclose(v, x, rel_tol=1e-9, abs_tol=1e-9)), None)
            if k in CAL_RANGES:
                lo, hi = CAL_RANGES[k]
                ok, bound = lo <= v <= hi or match is not None, f"[{lo}, {hi}]" + (f" or {allowed}" if allowed else "")
            elif k == "rot_vel_ms":
                ok, bound = tv is None or match is not None, f"the stand trace value {tv}"
            else:
                ok, bound = match is not None, f"one of {allowed}"
            if not ok:
                raise ToolError("out_of_bounds", f"constants.{k}={v:g} is outside its bound: keep the twin value "
                                                 f"{base} or use {bound}")
            out[k] = v if match is None else match
        return out

    def twin_replay(self, a: dict) -> dict:
        from ground_segment.twin import api
        constants = self._check_constants(a["calibration_id"], dict(a["constants"]))

        def run() -> dict:
            return api.twin_replay(a["calibration_id"], constants, requested_by_task=self.task_id,
                                   db_url=self._db_url())
        try:
            out = self._timed("twin_replay", run)
        except ValueError as e:   # TwinInputError: the calibration's stand case cannot be replayed
            raise ToolError("internal", f"twin_replay cannot replay {a['calibration_id']}: {e}") from None
        used = out.get("constants") or {}
        return _fit({"run_id": out["run_id"], "kind": "calibration_replay", "calibration_id": a["calibration_id"],
                     "verdict": out["verdict"], "within_tolerance": bool(out["within_tolerance"]),
                     "violations": list(out["violations"]),
                     "constants": {k: used[k] for k in CAL_CONSTANTS if k in used},
                     "seeds": out.get("seeds") or [], "inputs": out.get("inputs") or {}})

    # ---- read tools ------------------------------------------------------------------------------

    def trace_summary(self, a: dict) -> dict:
        prefix, ident = a["flight_ref"].split(":", 1)
        with self.engine.connect() as c:
            if prefix == "flight":
                row = c.execute(text("SELECT * FROM flight_logs WHERE flight_id = :i"), {"i": ident}).first()
                if row is None:
                    raise ToolError("not_found", f"no flight {ident}")
                r = _row(row)
                payload = json.loads(r.pop("payload_json") or "{}")
                tele = [s for s in payload.get("telemetry") or [] if isinstance(s, dict) and "t" in s]
                profile = [s for s in tele if float(s["t"]) % PROFILE_EVERY_S == 0]
                if tele and (not profile or profile[-1] is not tele[-1]):
                    profile.append(tele[-1])
                return _fit({**r, "events": payload.get("events") or [], "profile": profile})
            row = c.execute(text("SELECT qual_id, program_hash, gate, mode, scenario, passed, run_ref, metrics_json, "
                                 "cost_usd, created_tick FROM qual_results WHERE qual_id = :i"), {"i": ident}).first()
            if row is None:
                raise ToolError("not_found", f"no qualification result {ident}")
            r = _row(row)
            r["metrics"] = json.loads(r.pop("metrics_json") or "{}")
            return _fit(r)

    def qual_results(self, a: dict) -> dict:
        sql = ("SELECT qual_id, gate, mode, scenario, passed, status, run_ref, metrics_json, created_tick "
               "FROM qual_results WHERE program_hash = :h")
        args: dict[str, Any] = {"h": a["program_hash"]}
        if a["gate"] != "any":
            sql += " AND gate = :g"
            args["g"] = a["gate"]
        with self.engine.connect() as c:
            rows = [_row(r) for r in c.execute(text(sql + " ORDER BY created_ms DESC LIMIT 10"), args)]
        for r in rows:
            r["metrics"] = json.loads(r.pop("metrics_json") or "{}")
        return _fit({"program_hash": a["program_hash"], "results": rows})

    def metric_series(self, a: dict) -> dict:
        n = a["last_n"]
        if not isinstance(n, int) or not 1 <= n <= MAX_SERIES:
            raise ToolError("out_of_bounds", f"last_n must be in [1, {MAX_SERIES}], got {n!r}")
        name = a["name"]
        simple = {"nev_usd": ("nev_samples", "nev_usd"), "cash_usd": ("nev_samples", "cash_usd"),
                  "debt_usd": ("nev_samples", "debt_usd"),
                  "compute_revenue_usd": ("telemetry", "orbital_compute_revenue_usd"),
                  "power_revenue_usd": ("telemetry", "beamed_power_revenue_usd"),
                  "home_wind_shear_ms": ("telemetry", "home_wind_shear_ms")}
        with self.engine.connect() as c:
            if name in simple:
                table, col = simple[name]
                rows = c.execute(text(f"SELECT tick, {col} AS v FROM {table} WHERE {col} IS NOT NULL "
                                      "ORDER BY tick DESC LIMIT :n"), {"n": n}).all()
                points = [{"tick": int(r.tick), "value": float(r.v)} for r in reversed(rows)]
            elif name in ("llm_usd_per_hour", "hitl_usd_per_hour"):
                table = "agent_calls" if name == "llm_usd_per_hour" else "stand_runs"
                rows = c.execute(text(f"SELECT created_ms, cost_usd FROM {table} ORDER BY created_ms DESC")).all()
                buckets: dict[int, float] = {}
                for r in rows:
                    buckets[int(r.created_ms) // 3_600_000] = buckets.get(int(r.created_ms) // 3_600_000, 0.0) + float(r.cost_usd)
                hours = sorted(buckets)[-n:]
                points = [{"hour_ms": h * 3_600_000, "value": round(buckets[h], 4)} for h in hours]
            else:  # compute_price_usd, q_world_compute: from the world cache's macro snapshots
                from ground_segment.pricer import prices
                rows = c.execute(text("SELECT tick, payload_json FROM market_snapshots WHERE source = 'macro' "
                                      "ORDER BY tick DESC LIMIT :n"), {"n": n}).all()
                points = []
                for r in reversed(rows):
                    macro = json.loads(r.payload_json)
                    if name == "compute_price_usd":
                        v = prices.export_price(macro, "orbital_compute")
                    else:
                        curve = prices._curve(macro, "orbital_compute") or {}
                        v = curve.get("q_world")
                    if v is not None:
                        points.append({"tick": int(r.tick), "value": float(v)})
        return _fit({"name": name, "points": points})

    def top_events(self, a: dict) -> dict:
        k = a["k"]
        if not isinstance(k, int) or not 1 <= k <= 20:
            raise ToolError("out_of_bounds", f"k must be in [1, 20], got {k!r}")
        with self.engine.connect() as c:
            if a["category"] == "policy_block":
                rows = [_row(r) for r in c.execute(text(
                    "SELECT tick, rule_id, intent_kind, intent_ref, source_role FROM policy_blocks "
                    "ORDER BY tick DESC LIMIT :k"), {"k": k})]
            elif a["category"] == "any":
                rows = [_row(r) for r in c.execute(text(
                    "SELECT tick, severity, category, message FROM events ORDER BY tick DESC LIMIT :k"), {"k": k})]
            else:
                rows = [_row(r) for r in c.execute(text(
                    "SELECT tick, severity, category, message FROM events WHERE category = :cat "
                    "ORDER BY tick DESC LIMIT :k"), {"cat": a["category"], "k": k})]
        return _fit({"category": a["category"], "events": rows})

    def asset_status(self, a: dict) -> dict:
        with self.engine.connect() as c:
            rows = [_row(r) for r in c.execute(text(
                "SELECT tick, label, node_id, link_tier, shape, health, health_bucket, alive, battery_kwh, power_ratio, "
                "bus_temp_k, has_fault, status, next_pass_tick FROM assembly_telemetry WHERE assembly_id = :a "
                "ORDER BY tick DESC LIMIT 10"), {"a": a["assembly_id"]})]
        if not rows:
            raise ToolError("not_found", f"no telemetry for assembly {a['assembly_id']}")
        trend = [{k: r[k] for k in ("tick", "health", "bus_temp_k", "battery_kwh", "power_ratio")} for r in reversed(rows)]
        return _fit({"assembly_id": a["assembly_id"], "latest": rows[0], "trend": trend})
