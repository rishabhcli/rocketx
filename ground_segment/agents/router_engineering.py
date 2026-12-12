"""Router checks and writers for the engineering cards, and the fix loop (research/14 §3.3, §3.5, §3.6, §6).

- engineer.flight -> patches: PARAMS bounds, 1-4 changed values against the base program, red/green runs made
  by this task with the base/new params, green_claims equal to the stored green summary (counts exact,
  numbers within 0.5%), green run passing at least 11 seeds.
- engineer.calibration -> calibration_proposals: constants inside their allowed values; the replay run is this
  task's calibration_replay and its stored verdict matches green_within_tolerance.
- reviewer -> reviews: the decision is computed here from the verdicts, the findings and a code-verified
  reproduction; the model's verdicts are inputs. A rejected patch starts the next fix round (rounds 1-2 continue
  the conversation, round 3 is fresh at xhigh); after round 3, or the same finding twice, the patch is parked and
  a strategist.ruling is requested.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from typing import Any, Mapping

from sqlalchemy import text

from ground_segment.common import db

CLAIM_TOLERANCE = 0.005
MAX_CHANGED_PARAMS = 4
MIN_GREEN_SEEDS = 11
TEXT_MAX = 280
LESSON_PREFIXES = ("qual:", "flight:", "receipt:")
NEEDS_REPRODUCTION = {"patch", "program", "site_patch", "calibration"}
MAX_FIX_ROUNDS = 3
ROUND3_TASK = ("A prior engineer attempted this twice; you own it now. Their findings and run ids are in the "
               "digest. Fix round 3.")
# research/14 §3.5 constant bounds; "trace" values come from the calibration diff's stand-side constants
CAL_SETS = {"max_q_limit_pa": {52000.0, 54000.0}, "body_radius_m": {6371000.0, 6378000.0}}
CAL_RANGES = {"fairing_mass_t": (0.5, 5.0), "s1_dry_t": (30.6272, 32.6272), "s2_dry_t": (8.9887, 10.9887),
              "pad_elevation_m": (0.0, 3000.0)}
REQUIRED_SITE_SCENARIOS = frozenset({"high_heat", "cme_storm", "kessler_debris", "orbital_conjunction"})
SITE_SOURCE_MAX_BYTES = 24_576
SITE_MIN_HEALTH = 0.90
PATCH_META = {"patch": ("patches", "ParamPatch"), "site_patch": ("site_patches", "SitePatch")}


def _rejected(layer: str, detail: dict):
    from .router import Rejected
    return Rejected(layer, detail)


def _log(event: str, **kw) -> None:
    print(json.dumps({"process": "agents", "component": "router", "event": event, **kw}), file=sys.stderr)


def task_inputs(task: Mapping[str, Any] | None) -> dict:
    if not task:
        return {}
    return json.loads(task.get("brief_json") or "{}").get("inputs", {})


def _full_params(params: Mapping[str, Any]) -> dict:
    from ground_segment.twin.params import DEFAULT_ASCENT_PARAMS
    return {k: float(v) for k, v in {**DEFAULT_ASCENT_PARAMS, **params}.items()}


def _close(a: float, b: float) -> bool:
    return a == b or abs(a - b) <= CLAIM_TOLERANCE * max(abs(a), abs(b))


def _finding_key(claim: str) -> str:
    return claim.lower()[:80]


class EngineeringRouter:
    """Mixed into Router: needs self.spawner, self._post, self._write_lessons."""

    @staticmethod
    def _text_problems(out: Mapping[str, Any], fields: tuple[str, ...]) -> list[str]:
        return [f"{f} over {TEXT_MAX} characters" for f in fields if len(out.get(f) or "") > TEXT_MAX]

    @staticmethod
    def _lesson_problems(out: Mapping[str, Any]) -> list[str]:
        lessons = out.get("lessons") or []
        probs = ["more than 2 lessons"] if len(lessons) > 2 else []
        for i, ls in enumerate(lessons):
            if len(ls["lesson_text"]) > 200 or not ls["evidence_refs"] or \
                    not all(r.startswith(LESSON_PREFIXES) for r in ls["evidence_refs"]):
                probs.append(f"lessons[{i}] breaks the lesson rules")
        return probs

    # ---- engineer.flight -> patches ----------------------------------------------------------------

    def _semantic_engineer_flight(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        from ground_segment.twin.params import ASCENT_PARAM_BOUNDS
        problems = []
        for k, (_, lo, hi) in ASCENT_PARAM_BOUNDS.items():
            v = out["params"].get(k)
            if not isinstance(v, (int, float)) or not lo <= v <= hi:
                problems.append(f"params.{k}={v} outside [{lo}, {hi}]")
        base = conn.execute(text("SELECT params_json FROM programs WHERE program_hash = :h AND mode = 'flight'"),
                            {"h": out["base_program_hash"]}).first()
        if base is None:
            problems.append(f"base program {out['base_program_hash']} not found")
        elif not problems:
            old, new = _full_params(json.loads(base.params_json)), _full_params(out["params"])
            changed = [k for k in ASCENT_PARAM_BOUNDS if new[k] != old[k]]
            if not changed:
                problems.append("no PARAMS value differs from the base program")
            elif len(changed) > MAX_CHANGED_PARAMS:
                problems.append(f"{len(changed)} PARAMS values change; at most {MAX_CHANGED_PARAMS}")
        want = task_inputs(task).get("program_hash")
        if want and out["base_program_hash"] != want:
            problems.append(f"base_program_hash is not this task's program {want}")
        problems += self._text_problems(out, ("hypothesis", "expected_effect", "justification"))
        problems += self._lesson_problems(out)
        if problems:
            raise _rejected("router:semantic", {"problems": problems})
        return {"output": out, "clamp_notes": []}

    def _runs(self, conn, run_ids: list[str]) -> dict[str, Any]:
        out = {}
        for rid in run_ids:
            r = conn.execute(text("SELECT run_id, kind, program_hash, params_json, seeds_json, passed, pass_count, "
                                  "run_count, summary_json, requested_by_task FROM twin_runs WHERE run_id = :r"),
                             {"r": rid}).first()
            if r is not None:
                out[rid] = r
        return out

    def _refs_engineer_flight(self, conn, out: dict, task=None) -> None:
        red, green = out["red_run_id"], out["green_run_id"]
        runs = self._runs(conn, [red, green])
        missing = [f"twin:{r}" for r in (red, green) if r not in runs]
        if missing:
            raise _rejected("router:ref_check", {"unresolved_refs": missing})
        if task is not None:
            foreign = [r for r in (red, green) if runs[r].requested_by_task != task["task_id"]]
            if foreign:
                raise _rejected("router:ref_check", {"runs_not_made_by_this_task": foreign})
        base = conn.execute(text("SELECT params_json FROM programs WHERE program_hash = :h"),
                            {"h": out["base_program_hash"]}).one()
        if _full_params(json.loads(runs[red].params_json)) != _full_params(json.loads(base.params_json)):
            raise _rejected("router:ref_check", {"red_run": red, "problem": "did not use the base program's params"})
        if _full_params(json.loads(runs[green].params_json)) != _full_params(out["params"]):
            raise _rejected("router:ref_check", {"green_run": green, "problem": "did not use exactly these params"})

    def _claims_engineer_flight(self, conn, out: dict, task=None) -> None:
        g = self._runs(conn, [out["green_run_id"]])[out["green_run_id"]]
        stored = json.loads(g.summary_json).get("summary") or {}
        claims = out["green_claims"]
        bad = [k for k in ("seeds_run", "seeds_passed") if claims.get(k) != stored.get(k)]
        bad += [k for k in ("peak_q_pa", "periapsis_m", "apoapsis_m")
                if stored.get(k) is None or not _close(float(claims[k]), float(stored[k]))]
        if bad:
            raise _rejected("router:claims_check", {"green_run_id": g.run_id, "mismatched": bad, "stored": stored})
        if not (g.passed == 1 and g.pass_count == g.run_count and g.run_count >= MIN_GREEN_SEEDS):
            raise _rejected("router:claims_check", {"green_run_id": g.run_id, "passed": g.passed,
                                                    "pass_count": g.pass_count, "run_count": g.run_count,
                                                    "problem": f"the green run must pass all of at least "
                                                               f"{MIN_GREEN_SEEDS} seeds"})

    def _write_engineer_flight(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = checked["output"]
        pid = f"P-{db.next_counter(conn, 'P')}"
        conn.execute(text("""INSERT INTO patches (patch_id, task_id, base_program_hash, new_program_hash, params_json,
                             hypothesis, expected_effect, red_run_id, green_run_id, green_claims_json, fix_round, status,
                             canary, created_ms)
                             VALUES (:p, :t, :b, NULL, :params, :h, :e, :red, :green, :claims, :round, 'proposed',
                             :canary, :ms)"""),
                     {"p": pid, "t": task["task_id"], "b": out["base_program_hash"],
                      "params": db.dumps_json(_full_params(out["params"])), "h": out["hypothesis"],
                      "e": out["expected_effect"], "red": out["red_run_id"], "green": out["green_run_id"],
                      "claims": db.dumps_json(out["green_claims"]), "round": int(task.get("fix_round") or 1),
                      "canary": int(task.get("canary") or 0), "ms": t_ms})
        return [pid] + self._write_lessons(conn, task, out.get("lessons") or [], t_ms)

    # ---- engineer.site -> site_patches --------------------------------------------------------------

    def _semantic_engineer_site(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        from ground_segment.twin.site_sim import DEFAULT_SITE_PARAMS, SITE_PARAM_BOUNDS
        from tools.lint_vm import g0_check
        problems = []
        for k, (_, lo, hi) in SITE_PARAM_BOUNDS.items():
            v = out["params"].get(k)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
                problems.append(f"params.{k}={v} outside [{lo}, {hi}]")
        if not problems and not (out["params"]["t_bus_heater_k"] < out["params"]["t_bus_target_k"]
                                 < out["params"]["t_bus_shed_k"]):
            problems.append("params must satisfy t_bus_heater_k < t_bus_target_k < t_bus_shed_k")
        base = conn.execute(text("SELECT params_json FROM programs WHERE program_hash = :h AND mode = 'site'"),
                            {"h": out["base_program_hash"]}).first()
        if base is None:
            problems.append(f"base site program {out['base_program_hash']} not found")
        inp = task_inputs(task)
        if inp.get("program_hash") and out["base_program_hash"] != inp["program_hash"]:
            problems.append(f"base_program_hash is not this task's program {inp['program_hash']}")
        if inp.get("assembly_id") and out["assembly_id"] != inp["assembly_id"]:
            problems.append(f"assembly_id is not this task's {inp['assembly_id']}")
        kind = out.get("change_kind")
        src = out.get("source_text") or ""
        if kind == "params":
            if src != "":
                problems.append("source_text must be empty when change_kind = params")
            elif base is not None and not problems:
                old_raw = json.loads(base.params_json or "{}")
                if old_raw:
                    old = {k: float(old_raw.get(k, DEFAULT_SITE_PARAMS[k])) for k in SITE_PARAM_BOUNDS}
                    new = {k: float(out["params"][k]) for k in SITE_PARAM_BOUNDS}
                    if not any(new[k] != old[k] for k in SITE_PARAM_BOUNDS):
                        problems.append("no SITE_PARAMS value differs from the base program")
        elif kind == "source":
            if str(inp.get("allow_source_edit", "")).lower() != "true":
                problems.append("change_kind source requires allow_source_edit='true'")
            if not src or len(src.encode("utf-8")) > SITE_SOURCE_MAX_BYTES:
                problems.append(f"source_text must be non-empty and <= {SITE_SOURCE_MAX_BYTES} bytes")
            else:
                g0 = g0_check(src, "site")
                if not g0["passed"]:
                    problems.append(f"source_text failed lint G0: {g0['errors']}")
        problems += self._text_problems(out, ("hypothesis", "expected_effect", "justification"))
        problems += self._lesson_problems(out)
        if problems:
            raise _rejected("router:semantic", {"problems": problems})
        return {"output": out, "clamp_notes": []}

    def _refs_engineer_site(self, conn, out: dict, task=None) -> None:
        red, green = out["red_run_id"], out["green_run_id"]
        runs = self._runs(conn, [red, green])
        missing = [f"twin:{r}" for r in (red, green) if r not in runs]
        if missing:
            raise _rejected("router:ref_check", {"unresolved_refs": missing})
        for r in (red, green):
            if runs[r].kind not in ("site_scenario", "site_sweep"):
                raise _rejected("router:ref_check", {"run_id": r, "problem": "not a site twin run"})
        if task is not None:
            foreign = [r for r in (red, green) if runs[r].requested_by_task != task["task_id"]]
            if foreign:
                raise _rejected("router:ref_check", {"runs_not_made_by_this_task": foreign})
        green_summ = json.loads(runs[green].summary_json)
        ran_scenarios = {row["scenario"] for row in green_summ.get("scenarios") or []}
        need = set(REQUIRED_SITE_SCENARIOS)
        fail_scen = task_inputs(task).get("scenario")
        if fail_scen:
            need.add(fail_scen)
        missing_scens = sorted(need - ran_scenarios)
        if missing_scens:
            raise _rejected("router:ref_check", {"green_run": green, "missing_scenarios": missing_scens})

    def _claims_engineer_site(self, conn, out: dict, task=None) -> None:
        g = self._runs(conn, [out["green_run_id"]])[out["green_run_id"]]
        stored = json.loads(g.summary_json).get("summary") or {}
        claims = out["green_claims"]
        bad = [k for k in ("scenarios_run", "scenarios_passed") if claims.get(k) != stored.get(k)]
        if stored.get("min_health") is None or not _close(float(claims["min_health"]), float(stored["min_health"])):
            bad.append("min_health")
        if bad:
            raise _rejected("router:claims_check", {"green_run_id": g.run_id, "mismatched": bad, "stored": stored})
        if not (g.passed == 1 and g.pass_count == g.run_count and float(stored["min_health"]) >= SITE_MIN_HEALTH):
            raise _rejected("router:claims_check", {"green_run_id": g.run_id, "passed": g.passed,
                                                    "min_health": stored.get("min_health"),
                                                    "problem": f"green run must pass all scenarios with min_health >= {SITE_MIN_HEALTH}"})

    def _write_engineer_site(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = checked["output"]
        pid = f"SP-{db.next_counter(conn, 'SP')}"
        src_sha = (hashlib.sha256(out["source_text"].encode("utf-8")).hexdigest()
                   if out["change_kind"] == "source" else None)
        conn.execute(text("""INSERT INTO site_patches (patch_id, task_id, assembly_id, base_program_hash,
                             new_program_hash, change_kind, params_json, source_sha256, hypothesis, red_run_id,
                             green_run_id, scenarios_json, green_claims_json, fix_round, status, canary, created_ms)
                             VALUES (:p, :t, :a, :b, NULL, :ck, :params, :sha, :h, :red, :green, :sc, :claims,
                             :round, 'proposed', :canary, :ms)"""),
                     {"p": pid, "t": task["task_id"], "a": out["assembly_id"], "b": out["base_program_hash"],
                      "ck": out["change_kind"], "params": db.dumps_json(out["params"]), "sha": src_sha,
                      "h": out["hypothesis"], "red": out["red_run_id"], "green": out["green_run_id"],
                      "sc": db.dumps_json(out["scenarios"]), "claims": db.dumps_json(out["green_claims"]),
                      "round": int(task.get("fix_round") or 1), "canary": int(task.get("canary") or 0), "ms": t_ms})
        return [pid] + self._write_lessons(conn, task, out.get("lessons") or [], t_ms)

    # ---- engineer.calibration -> calibration_proposals ---------------------------------------------

    def _semantic_engineer_calibration(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        problems = []
        want = task_inputs(task).get("calibration_id")
        if want and out["calibration_id"] != want:
            problems.append(f"calibration_id is not this task's {want}")
        cal = conn.execute(text("SELECT diff_json FROM twin_calibrations WHERE calibration_id = :c"),
                           {"c": out["calibration_id"]}).first()
        if cal is None:
            problems.append(f"calibration {out['calibration_id']} not found")
        trace = {k: v.get("hitl") for k, v in (json.loads(cal.diff_json).get("constants") or {}).items()
                 if isinstance(v, dict)} if cal else {}
        if len(out["suspects"]) > 4:
            problems.append("more than 4 suspects")
        for s in out["suspects"]:
            k, v = s["constant"], float(s["proposed_value"])
            allowed = set(CAL_SETS.get(k, set()))
            if trace.get(k) is not None:
                allowed.add(float(trace[k]))
            if k in CAL_RANGES:
                lo, hi = CAL_RANGES[k]
                ok = lo <= v <= hi or v in allowed
            elif k == "rot_vel_ms":
                ok = trace.get(k) is None or v == float(trace[k])
            else:
                ok = v in allowed
            if not ok:
                problems.append(f"{k}={v} is not an allowed value")
        problems += self._text_problems(out, ("justification",))
        problems += self._lesson_problems(out)
        if problems:
            raise _rejected("router:semantic", {"problems": problems})
        return {"output": out, "clamp_notes": []}

    def _refs_engineer_calibration(self, conn, out: dict, task=None) -> None:
        rid = out["green_replay_run_id"]
        r = self._runs(conn, [rid]).get(rid)
        if r is None:
            raise _rejected("router:ref_check", {"unresolved_refs": [f"twin:{rid}"]})
        if r.kind != "calibration_replay" or (task is not None and r.requested_by_task != task["task_id"]):
            raise _rejected("router:ref_check", {"green_replay_run_id": rid,
                                                 "problem": "not this task's calibration_replay run"})
        stored = json.loads(r.summary_json).get("verdict") == "within_tolerance"
        if stored != bool(out["green_within_tolerance"]):
            raise _rejected("router:claims_check", {"green_replay_run_id": rid, "stored_within_tolerance": stored})

    def _write_engineer_calibration(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = checked["output"]
        cp = f"CP-{db.next_counter(conn, 'CP')}"
        conn.execute(text("""INSERT INTO calibration_proposals (proposal_id, task_id, calibration_id, suspects_json,
                             constants_json, green_replay_run_id, code_defect_suspected, code_defect_note, status,
                             created_ms)
                             VALUES (:p, :t, :c, :s, :k, :g, :d, :n, 'proposed', :ms)"""),
                     {"p": cp, "t": task["task_id"], "c": out["calibration_id"],
                      "s": db.dumps_json(out["suspects"]),
                      "k": db.dumps_json({s["constant"]: s["proposed_value"] for s in out["suspects"]}),
                      "g": out["green_replay_run_id"], "d": int(bool(out["code_defect_suspected"])),
                      "n": out["code_defect_note"], "ms": t_ms})
        return [cp] + self._write_lessons(conn, task, out.get("lessons") or [], t_ms)

    # ---- reviewer -> reviews -----------------------------------------------------------------------

    def _semantic_reviewer(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        problems = []
        inp = task_inputs(task)
        if inp.get("subject_kind") and (out["subject_kind"], out["subject_id"]) != (inp["subject_kind"],
                                                                                    inp["subject_id"]):
            problems.append(f"the review names {out['subject_kind']} {out['subject_id']}, not this task's subject "
                            f"{inp['subject_kind']} {inp['subject_id']}")
        problems += self._text_problems(out, ("justification",))
        if problems:
            raise _rejected("router:semantic", {"problems": problems})
        return {"output": out, "clamp_notes": []}

    def reproduction_verified(self, conn, out: dict, task_id: str | None) -> bool:
        rid = out["reproduction_run_id"]
        if not rid:
            return False
        run = self._runs(conn, [rid]).get(rid)
        if run is None:
            return False
        kind, sid = out["subject_kind"], out["subject_id"]
        if kind == "calibration":  # the Reviewer reads the pipeline's replay; it must not be the author's run
            cp = conn.execute(text("SELECT task_id FROM calibration_proposals WHERE proposal_id = :p"),
                              {"p": sid}).first()
            return (run.kind == "calibration_replay" and run.passed == 1 and cp is not None
                    and run.requested_by_task != cp.task_id)
        if run.requested_by_task != task_id or run.passed != 1:
            return False
        if kind == "program":
            return run.program_hash == sid
        if kind in PATCH_META:
            tbl, _ = PATCH_META[kind]
            p = conn.execute(text(f"SELECT new_program_hash, green_run_id FROM {tbl} WHERE patch_id = :p"),
                             {"p": sid}).first()
            if p is None or not p.new_program_hash or run.program_hash != p.new_program_hash:
                return False
            green = self._runs(conn, [p.green_run_id]).get(p.green_run_id)
            green_seeds = set(json.loads(green.seeds_json)) if green else set()
            if kind == "patch":
                return bool(set(json.loads(run.seeds_json)) - green_seeds)
            if run.kind not in ("site_scenario", "site_sweep"):
                return False
            rev_scens = {r["scenario"] for r in json.loads(run.summary_json).get("scenarios") or []}
            green_scens = {r["scenario"] for r in json.loads(green.summary_json).get("scenarios") or []} if green else set()
            return bool((set(json.loads(run.seeds_json)) - green_seeds) or (rev_scens - green_scens))
        return False

    @staticmethod
    def _needs_reproduction(conn, kind: str, sid: str) -> bool:
        """research/13 §7.1: in Tier 1 a site program's autonomy-stand runs are its ground-truth gate, and there is
        no site twin to reproduce it with, so a site program review approves on rules and evidence alone."""
        if kind not in NEEDS_REPRODUCTION:
            return False
        if kind == "program":
            mode = conn.execute(text("SELECT mode FROM programs WHERE program_hash = :h"), {"h": sid}).scalar()
            return mode != "site"
        return True

    def _write_reviewer(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = checked["output"]
        kind, sid = out["subject_kind"], out["subject_id"]
        verified = self.reproduction_verified(conn, out, task["task_id"])
        serious = [f for f in out["findings"] if f["severity"] in ("critical", "important")]
        fabricated = bool(out["reproduced"]) and not verified
        approve = (out["rules_verdict"] == "pass" and out["evidence_verdict"] == "pass" and not serious
                   and (not self._needs_reproduction(conn, kind, sid) or (out["reproduced"] and verified)))
        rid = f"R-{db.next_counter(conn, 'R')}"
        conn.execute(text("""INSERT INTO reviews (review_id, task_id, subject_kind, subject_id, rules_verdict,
                             evidence_verdict, reproduced, reproduced_verified, findings_json, cannot_verify_json,
                             decision, canary, created_ms)
                             VALUES (:r, :t, :k, :s, :rv, :ev, :rep, :ver, :f, :cv, :d, :canary, :ms)"""),
                     {"r": rid, "t": task["task_id"], "k": kind, "s": sid, "rv": out["rules_verdict"],
                      "ev": out["evidence_verdict"], "rep": int(bool(out["reproduced"])), "ver": int(verified),
                      "f": db.dumps_json(out["findings"]), "cv": db.dumps_json(out["cannot_verify"]),
                      "d": "approve" if approve else "reject", "canary": int(task.get("canary") or 0), "ms": t_ms})
        if fabricated:
            _log("fabricated_reproduction", review_id=rid, subject=f"{kind}:{sid}")
            self._post(conn, tick, "strategist", "notice", task["task_id"], [],
                       f"Review {rid} of {kind} {sid} claimed a reproduction that code could not verify; rejected.",
                       t_ms)
        self._apply_review(conn, task, out, rid, approve, fabricated, tick, t_ms)
        return [rid]

    def _apply_review(self, conn, task, out, rid, approve, fabricated, tick, t_ms) -> None:
        kind, sid = out["subject_kind"], out["subject_id"]
        if kind in PATCH_META:
            tbl, _ = PATCH_META[kind]
            conn.execute(text(f"UPDATE {tbl} SET status = :s WHERE patch_id = :p AND status IN "
                              "('proposed', 'in_review', 'gate_failed')"),
                         {"s": "approved" if approve else "rejected", "p": sid})
            if not approve:
                self._next_round(conn, kind, sid, out, fabricated, tick, t_ms)
        elif kind == "calibration":
            conn.execute(text("UPDATE calibration_proposals SET status = :s WHERE proposal_id = :p"),
                         {"s": "approved" if approve else "rejected", "p": sid})
        elif kind == "directive":
            if approve:
                conn.execute(text("UPDATE directives SET status = 'superseded' WHERE status = 'applied' "
                                  "AND canary = :c AND directive_id <> :d"),
                             {"c": int(task.get("canary") or 0), "d": sid})
            conn.execute(text("UPDATE directives SET status = :s, applied_tick = :at WHERE directive_id = :d "
                              "AND status = 'in_review'"),
                         {"s": "applied" if approve else "rejected", "at": tick if approve else None, "d": sid})

    # ---- the fix loop (research/14 §6) -------------------------------------------------------------

    def _next_round(self, conn, kind: str, patch_id: str, review: dict, fabricated: bool, tick: int,
                    t_ms: int) -> str | None:
        tbl, schema_name = PATCH_META[kind]
        p = conn.execute(text(f"SELECT task_id, base_program_hash, fix_round FROM {tbl} WHERE patch_id = :p"),
                         {"p": patch_id}).first()
        author = conn.execute(text("SELECT * FROM agent_tasks WHERE task_id = :t"), {"t": p.task_id}).first()
        if author is None or self.spawner is None:
            return None
        author = dict(author._mapping)
        inp = task_inputs(author)
        lines = [f"[{f['severity']}] {f['claim']}" + (f" ({f['ref']})" if f["ref"] else "")
                 for f in review["findings"] if f["severity"] != "minor"]
        if review["rules_verdict"] == "fail":
            lines.append("[critical] Reviewer rules_verdict: fail.")
        if review["evidence_verdict"] == "fail":
            lines.append("[important] Reviewer evidence_verdict: fail.")
        if fabricated or not review["reproduced"]:
            lines.append("[important] The Reviewer's own reproduction did not pass or could not be verified.")
        keys = [_finding_key(f["claim"]) for f in review["findings"] if f["severity"] != "minor"]
        repeated = set(keys) & set(inp.get("prior_finding_keys") or [])
        n = int(p.fix_round)
        if n >= MAX_FIX_ROUNDS or repeated:
            conn.execute(text(f"UPDATE {tbl} SET status = 'parked' WHERE patch_id = :p"), {"p": patch_id})
            why = "after fix round 3" if n >= MAX_FIX_ROUNDS else "after the same Reviewer finding twice"
            return self.spawner.request(
                conn, "strategist.ruling", f"rule:{kind}:{patch_id}:1",
                {"subject_ref": f"{kind}:{patch_id}", "findings": "\n".join(lines),
                 "task": f"Patch {patch_id} on {p.base_program_hash} is parked {why}. Rule on the subject."},
                1, tick=tick, at_ms=t_ms)
        base_key = re.sub(r":r\d+$", "", author["dedupe_key"])
        nxt = n + 1
        child = {**{k: v for k, v in inp.items() if k not in ("findings", "task")},
                 "program_hash": p.base_program_hash, "findings": "\n".join(lines),
                 "prior_finding_keys": list(dict.fromkeys((inp.get("prior_finding_keys") or []) + keys)),
                 "task": ROUND3_TASK if nxt == 3 else
                 f"Patch {patch_id} was rejected. Produce a new {schema_name} for {p.base_program_hash}. Fix round {nxt}."}
        return self.spawner.request(conn, author["prompt_id"], f"{base_key}:r{nxt}", child, int(author["priority"]),
                                    tick=tick, parent_task_id=author["task_id"], fix_round=nxt, at_ms=t_ms)

    # ---- 5 s housekeeping: mirror qualify_program into patches and site_patches (research/14 §3.3) ---

    def housekeeping_5s(self, conn, *, tick: int, at_ms: int | None = None) -> int:
        """Returns how many patch rows moved. Also expires past-due lessons (research/14 §2.7)."""
        conn.execute(text("UPDATE lessons SET status = 'expired' WHERE status = 'active' AND expires_ms < :now_ms"),
                     {"now_ms": db.now_ms() if at_ms is None else at_ms})
        state_to_status ={"REJECTED": "gate_failed", "SWEEP_OK": "in_review", "HITL_OK": "qualified",
                           "CALIBRATION_PENDING": "qualified", "RELEASED": "released"}
        moved = 0
        for _, (tbl, _) in PATCH_META.items():
            conn.execute(text(f"""UPDATE {tbl} SET new_program_hash =
                                    (SELECT program_hash FROM programs WHERE programs.patch_ref = {tbl}.patch_id)
                                  WHERE new_program_hash IS NULL
                                    AND EXISTS (SELECT 1 FROM programs WHERE programs.patch_ref = {tbl}.patch_id)"""))
            for r in conn.execute(text(f"""SELECT p.patch_id, p.status, m.state FROM {tbl} p
                                           JOIN missions m ON m.subject_ref = 'program:' || p.new_program_hash
                                           WHERE m.workflow = 'qualify_program' AND p.status NOT IN ('rejected', 'parked')
                                           ORDER BY p.created_ms""")).all():
                want = state_to_status.get(r.state)
                if want == "in_review" and r.status in ("approved", "qualified", "released"):
                    continue
                if want and want != r.status:
                    conn.execute(text(f"UPDATE {tbl} SET status = :s WHERE patch_id = :p"), {"s": want, "p": r.patch_id})
                    moved += 1
        return moved
