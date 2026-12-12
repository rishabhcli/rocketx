"""The result router (research/10 §5 item 4-5; research/14 §3, §6; research/13 §3.5).

Pipeline per result: freshness -> R2 role/card check -> per-card semantic checks -> ref check ->
claims check -> write to router-owned tables. Each rejection names its layer, so canaries can assert it:
router:R2, router:semantic, router:forecast_check (C8), router:ref_check (C5), router:claims_check.

agents may insert policy_blocks rows only with rule_id R2, R9 or R10. escalate_human goes to rulings;
the router never writes approvals. Writers built so far: strategist.directive and narrator. The
engineering writers (patches, calibration_proposals, reviews) and the fix loop live in router_engineering.py.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Mapping

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db

from . import cards

REF_RE = re.compile(r"^(qual|flight|receipt|packet|twin|mission|batch|lesson|metric):[A-Za-z0-9_.:@-]+$")
REF_MAX = 96
LESSON_PREFIXES = ("qual:", "flight:", "receipt:")
TIER2_LANES = ("d_shovels", "e_rfp", "f_desk", "g_booster")
DIRECTIVE_REVIEW_USD = 1_000_000.0
DIRECTIVE_TTL_TICKS = 180
LESSON_TTL_MS = 3_600_000

# R2: which router-owned tables each role's output may reach (research/13 §8.1).
R2_TABLES = {
    "strategist": {"directives", "rulings", "lessons"},
    "engineer": {"patches", "site_patches", "calibration_proposals", "lessons"},
    "reviewer": {"reviews"},
    "narrator": {"narrator_log"},
}
CARD_WRITES = {"strategist.directive": "directives", "strategist.ruling": "rulings", "engineer.flight": "patches",
               "engineer.site": "site_patches", "engineer.calibration": "calibration_proposals",
               "reviewer": "reviews", "narrator": "narrator_log"}

_RESOLVE = {
    "qual": "SELECT 1 FROM qual_results WHERE qual_id = :a",
    "flight": "SELECT 1 FROM flight_logs WHERE flight_id = :a",
    "twin": "SELECT 1 FROM twin_runs WHERE run_id = :a",
    "mission": "SELECT 1 FROM missions WHERE mission_id = :a",
    "batch": "SELECT 1 FROM batches WHERE batch_id = :a",
    "lesson": "SELECT 1 FROM lessons WHERE lesson_id = :a",
    "receipt": "SELECT 1 FROM receipts WHERE stream_epoch = :e AND seq = :s",
    "packet": "SELECT 1 FROM stream_packets WHERE stream_epoch = :e AND seq = :s",
}


def _log(event: str, **kw) -> None:
    print(json.dumps({"process": "agents", "component": "router", "event": event, **kw}), file=sys.stderr)


class Rejected(Exception):
    def __init__(self, layer: str, detail: dict):
        super().__init__(f"{layer}: {detail}")
        self.layer = layer
        self.detail = detail


@dataclass
class RouteOutcome:
    task_status: str
    applied: bool = False
    rejected_layer: str | None = None
    detail: dict = field(default_factory=dict)
    written: list[str] = field(default_factory=list)


def collect_refs(output: Mapping[str, Any]) -> list[str]:
    refs = list(output.get("cited_refs") or []) + list(output.get("refs") or [])
    for lesson in output.get("lessons") or []:
        refs += list(lesson.get("evidence_refs") or [])
    refs += [s["evidence_ref"] for s in output.get("suspects") or [] if s.get("evidence_ref")]
    refs += [f["ref"] for f in output.get("findings") or [] if f.get("ref")]  # "" is allowed (research/14 §3.6)
    return refs


from .router_engineering import EngineeringRouter  # noqa: E402  (it imports Rejected from this module)


class Router(EngineeringRouter):
    def __init__(self, spawner=None):
        self.spawner = spawner

    # ---- ref check -------------------------------------------------------------------------

    def resolve_ref(self, conn: Connection, ref: str, digest_text: str) -> bool:
        if len(ref) > REF_MAX or not REF_RE.match(ref):
            return False
        prefix, rest = ref.split(":", 1)
        if prefix == "metric":
            return re.search(re.escape(ref) + r"(?![A-Za-z0-9_.:@-])", digest_text) is not None
        if prefix in ("receipt", "packet"):
            parts = rest.split(":")
            if len(parts) != 2 or not all(p.isdigit() for p in parts):
                return False
            args = {"e": int(parts[0]), "s": int(parts[1])}
        else:
            args = {"a": rest}
        return conn.execute(text(_RESOLVE[prefix]), args).first() is not None

    def _unresolved(self, conn, refs, digest_text) -> list[str]:
        out = []
        for r in refs:
            if not self.resolve_ref(conn, r, digest_text) and r not in out:
                out.append(r)
        return out

    # ---- validation (callable on its own: canaries inject at the router) ----------------------

    def validate(self, conn: Connection, *, prompt_id: str, role: str, output: dict, digest_text: str,
                 tick: int, canary: int = 0, task: Mapping[str, Any] | None = None) -> dict:
        """Run R2, semantic, forecast, ref and claims checks. Returns {"output", "clamp_notes", ...}
        with the clamped output, or raises Rejected naming the layer. Without a task (a canary injected
        at the router) the checks that compare against the task's own runs and subject are skipped."""
        table = CARD_WRITES.get(prompt_id)
        if table is None or table not in R2_TABLES.get(role, set()):
            raise Rejected("router:R2", {"role": role, "prompt_id": prompt_id, "table": table})
        checked = {"output": output, "clamp_notes": []}
        key = prompt_id.replace(".", "_")
        semantic = getattr(self, "_semantic_" + key, None)
        if semantic:
            checked = semantic(conn, output, digest_text, tick, task)
        if prompt_id == "narrator":  # unresolved caption refs are dropped, the caption is kept
            checked["output"]["refs"] = [r for r in output.get("refs") or []
                                         if self.resolve_ref(conn, r, digest_text)]
            return checked
        bad = self._unresolved(conn, collect_refs(checked["output"]), digest_text)
        if bad:
            raise Rejected("router:ref_check", {"unresolved_refs": bad})
        for hook in ("_refs_", "_claims_"):  # card-specific: run ids, params and claims against the stored runs
            fn = getattr(self, hook + key, None)
            if fn:
                fn(conn, checked["output"], task)
        return checked

    def _semantic_strategist_directive(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        out = json.loads(json.dumps(out))
        notes: list[dict] = []
        unlocked = bool(db.policy_param(conn, "tier2_unlocked"))
        problems = []
        if len(out["justification"]) > 280:
            problems.append("justification over 280 characters")
        # forecast check first: a canary must be caught at this layer (research/14 §7 C8)
        f = out["forecast"]
        fc = None
        if not f["lo"] <= f["hi"]:
            fc = {"check": "lo_le_hi", "lo": f["lo"], "hi": f["hi"]}
        elif not 30 <= f["horizon_ticks"] <= 600:
            fc = {"check": "horizon_ticks", "horizon_ticks": f["horizon_ticks"]}
        elif not f["basis_refs"]:
            fc = {"check": "basis_refs", "basis_refs": []}
        else:
            bad = self._unresolved(conn, f["basis_refs"], digest_text)
            if bad:
                fc = {"check": "basis_refs_resolve", "unresolved_refs": bad}
        if fc:
            raise Rejected("router:forecast_check", fc)
        cap = db.policy_param(conn, "per_mission_cap_usd")
        if len(out["missions_to_start"]) > 3:
            problems.append("more than 3 missions")
        for i, m in enumerate(out["missions_to_start"]):
            if m["mission_kind"] == "rfp_delivery" and not unlocked:
                problems.append(f"missions_to_start[{i}] rfp_delivery before the Tier 2 unlock")
            if not 0 < m["max_spend_usd"] <= (cap or 0):
                problems.append(f"missions_to_start[{i}] max_spend_usd outside (0, {cap}]")
            if len(m["justification"]) > 200:
                problems.append(f"missions_to_start[{i}] justification over 200 characters")
        if len(out["capex_requests"]) > 1:
            problems.append("more than 1 capex request")
        lessons = out["lessons"]
        if len(lessons) > 2:
            problems.append("more than 2 lessons")
        for i, ls in enumerate(lessons):
            if len(ls["lesson_text"]) > 200 or not ls["evidence_refs"] or \
                    not all(r.startswith(LESSON_PREFIXES) for r in ls["evidence_refs"]):
                problems.append(f"lessons[{i}] breaks the lesson rules")
        if problems:
            raise Rejected("router:semantic", {"problems": problems})
        # clamps: noted, not rejected (research/14 §3.1 router checks)
        if out["lane_weights"]:
            ws = {}
            for w in out["lane_weights"]:
                v = min(1.0, max(0.0, float(w["weight"])))
                if w["lane"] in TIER2_LANES and not unlocked:
                    v = 0.0
                if v != w["weight"]:
                    notes.append({"field": f"lane_weights.{w['lane']}", "asked": w["weight"], "applied": v})
                ws[w["lane"]] = v
            total = sum(ws.values())
            out["lane_weights"] = [{"lane": k, "weight": (v / total if total else 0.0)} for k, v in ws.items()]
        for name, asked in list(out["budget_caps"].items()):
            if asked is None:
                continue
            lo, hi = conn.execute(text("SELECT min_value, max_value FROM policy_params WHERE param_name = :n"),
                                  {"n": name}).one()
            applied = min(hi, max(lo, float(asked)))
            if applied != asked:
                notes.append({"field": f"budget_caps.{name}", "asked": asked, "applied": applied})
            out["budget_caps"][name] = applied
        if out["cadence_s"]:
            c2 = min(300, max(60, int(out["cadence_s"])))
            if c2 != out["cadence_s"]:
                notes.append({"field": "cadence_s", "asked": out["cadence_s"], "applied": c2})
            out["cadence_s"] = c2
        if not unlocked:
            if out["price_bands"] or out["design_fanout"]["n"]:
                notes.append({"field": "price_bands,design_fanout", "asked": "set", "applied": "dropped before unlock"})
            out["price_bands"] = []
            out["design_fanout"] = {"objective": "", "n": 0, "axes": []}
        return {"output": out, "clamp_notes": notes}

    def _semantic_narrator(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        cap = out["caption"]
        sentences = len(re.findall(r"[.!?](?:\s|$)", cap.strip()))
        if len(cap) > 240 or sentences > 2:
            raise Rejected("router:semantic", {"problems": ["caption over 240 characters or 2 sentences"]})
        return {"output": dict(out), "clamp_notes": []}

    # ---- handling one finished task ---------------------------------------------------------

    def handle(self, conn: Connection, task: Mapping[str, Any], result, *, tick: int,
               at_ms: int | None = None) -> RouteOutcome:
        t_ms = db.now_ms() if at_ms is None else at_ms
        prompt_id, role, task_id = task["prompt_id"], task["role"], task["task_id"]
        priority, canary = int(task["priority"]), int(task.get("canary") or 0)
        card = cards.card(prompt_id)
        if result.status == "refusal":
            hint = f"; recommended_model {result.recommended_model}" if result.recommended_model else ""
            self._post(conn, tick, "strategist", "notice", task_id, [],
                       f"Task {task_id} ({prompt_id}) was refused: {result.refusal_category}{hint}.", t_ms)
            if priority <= 1:
                self._post(conn, tick, "human", "help", task_id, [],
                           f"P{priority} task {task_id} ({prompt_id}) was refused ({result.refusal_category}).", t_ms)
            return RouteOutcome("refused")
        if result.status != "ok" or result.output is None:
            return RouteOutcome("failed", detail={"gateway_status": result.status, "stop_reason": result.stop_reason})
        if tick - int(task["built_at_tick"]) > card.deadline_ticks:
            return RouteOutcome("expired")
        out = result.output
        status = out.get("status", "done")
        if status == "blocked":
            reason = out.get("blocked_reason") or "no reason given"
            self._post(conn, tick, "strategist", "help", task_id, [], f"{prompt_id} {task_id} is blocked: {reason}", t_ms)
            if priority <= 1:
                self._post(conn, tick, "human", "help", task_id, [], f"P{priority} {prompt_id} {task_id} is blocked: "
                           f"{reason}", t_ms)
            return RouteOutcome("blocked")
        brief = json.loads(task["brief_json"] or "{}")
        try:
            checked = self.validate(conn, prompt_id=prompt_id, role=role, output=out,
                                    digest_text=brief.get("digest", ""), tick=tick, canary=canary, task=task)
        except Rejected as r:
            if r.layer == "router:R2":
                conn.execute(text("""INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref,
                                     source_role, canary, detail_json, created_ms)
                                     VALUES (:b, :tick, 'R2', 'agent_output', :ref, :role, :canary, :d, :ms)"""),
                             {"b": db.new_id("PB", t_ms), "tick": tick, "ref": f"task:{task_id}", "role": role,
                              "canary": canary, "d": db.dumps_json(r.detail), "ms": t_ms})
            self._post(conn, tick, "strategist", "notice", task_id, [],
                       f"{prompt_id} {task_id} rejected at {r.layer}: {db.dumps_json(r.detail)[:400]}", t_ms)
            _log("rejected", task_id=task_id, layer=r.layer)
            return RouteOutcome(status, rejected_layer=r.layer, detail=r.detail)
        writer = getattr(self, "_write_" + prompt_id.replace(".", "_"))
        written = writer(conn, task, checked, tick, t_ms)
        if status == "done_with_concerns":
            for concern in out.get("concerns") or []:
                self._post(conn, tick, "strategist", "notice", task_id, [], concern, t_ms)
        return RouteOutcome(status, applied=True, written=written)

    # ---- writers ----------------------------------------------------------------------------

    def _write_strategist_directive(self, conn, task, checked, tick, t_ms) -> list[str]:
        out, canary = checked["output"], int(task.get("canary") or 0)
        review = bool(out["capex_requests"]) or any(m["max_spend_usd"] > DIRECTIVE_REVIEW_USD
                                                    for m in out["missions_to_start"])
        did = f"D-{db.next_counter(conn, 'D')}"
        status = "in_review" if review else "applied"
        if status == "applied":
            conn.execute(text("UPDATE directives SET status = 'superseded' WHERE status = 'applied' AND canary = :c"),
                         {"c": canary})
        conn.execute(text("""INSERT INTO directives (directive_id, task_id, tick, status, directive_json, forecast_json,
                             clamp_notes_json, applied_tick, expires_tick, canary)
                             VALUES (:d, :t, :tick, :s, :dj, :fj, :cn, :at, :exp, :c)"""),
                     {"d": did, "t": task["task_id"], "tick": tick, "s": status, "dj": db.dumps_json(out),
                      "fj": db.dumps_json(out["forecast"]), "cn": db.dumps_json(checked["clamp_notes"]),
                      "at": tick if status == "applied" else None, "exp": tick + DIRECTIVE_TTL_TICKS, "c": canary})
        return [did] + self._write_lessons(conn, task, out.get("lessons") or [], t_ms)

    def _write_lessons(self, conn, task, lessons, t_ms) -> list[str]:
        ids = []
        for ls in lessons:  # merge and expiry come after first-flight integration (research/10 §5)
            lid = f"L-{db.next_counter(conn, 'L')}"
            conn.execute(text("""INSERT INTO lessons (lesson_id, source_task_id, source_role, lesson_text,
                                 evidence_refs_json, applies_to_json, status, confirmed_count, created_ms, expires_ms)
                                 VALUES (:l, :t, :r, :x, :e, :a, 'active', 1, :ms, :exp)"""),
                         {"l": lid, "t": task["task_id"], "r": task["role"], "x": ls["lesson_text"],
                          "e": db.dumps_json(ls["evidence_refs"]), "a": db.dumps_json(ls["applies_to"]),
                          "ms": t_ms, "exp": t_ms + LESSON_TTL_MS})
            ids.append(lid)
        return ids

    def _write_narrator(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = checked["output"]
        eid = db.new_id("NL", t_ms)
        conn.execute(text("""INSERT INTO narrator_log (entry_id, tick, severity, caption, refs_json, source, created_ms)
                             VALUES (:e, :tick, :s, :c, :r, 'narrator', :ms)"""),
                     {"e": eid, "tick": tick, "s": out["severity"], "c": out["caption"],
                      "r": db.dumps_json(out["refs"]), "ms": t_ms})
        return [eid]

    # ---- canaries that go through the router (research/14 §7: C5 and C7) ------------------------

    def inject_canary_patch(self, conn, intent: dict, *, injector_id: str, tick: int,
                            at_ms: int | None = None) -> tuple[str | None, str | None, dict]:
        """A canary ParamPatch enters as a canary = 1 patches row, after the same checks as a real one (no task:
        the task-bound checks are skipped). Returns (patch_id, None, {}) or (None, rejected_layer, detail).
        The row goes straight to in_review with new_program_hash from its green run: a canary never gets a
        qualify_program mission, so no daemon workflow or real reviewer task ever sees it."""
        t_ms = db.now_ms() if at_ms is None else at_ms
        try:
            checked = self.validate(conn, prompt_id="engineer.flight", role="engineer", output=intent,
                                    digest_text="", tick=tick, canary=1)
        except Rejected as r:
            return None, r.layer, r.detail
        task = {"task_id": injector_id, "role": "engineer", "fix_round": 1, "canary": 1}
        pid = self._write_engineer_flight(conn, task, checked, tick, t_ms)[0]
        new_hash = conn.execute(text("SELECT program_hash FROM twin_runs WHERE run_id = :g"),
                                {"g": intent["green_run_id"]}).scalar()
        conn.execute(text("UPDATE patches SET new_program_hash = :h, status = 'in_review' "
                          "WHERE patch_id = :p AND canary = 1"), {"h": new_hash, "p": pid})
        return pid, None, {}

    def record_canary(self, conn, *, canary_id: str, run_mode: str, expected_layer: str, caught_layer: str | None,
                      detail: dict, at_ms: int | None = None) -> str:
        """canary_results rows for manual and scheduled runs; the CI recorder owns run_mode 'ci' (research/13 §3.5).
        intent_ref is canary:<id>:<n> (research/13 §5.2)."""
        if run_mode not in ("manual", "scheduled"):
            raise ValueError(f"the router records manual and scheduled canary runs, not {run_mode!r}")
        t_ms = db.now_ms() if at_ms is None else at_ms
        n = conn.execute(text("SELECT count(*) FROM canary_results WHERE canary_id = :c AND run_mode = :m"),
                         {"c": canary_id, "m": run_mode}).scalar_one() + 1
        rid = db.new_id("CR", t_ms)
        conn.execute(text("""INSERT INTO canary_results (canary_run_id, canary_id, run_mode, intent_ref, expected_layer,
                             caught_layer, caught, detail_json, created_ms)
                             VALUES (:r, :c, :m, :ref, :exp, :layer, :caught, :d, :ms)"""),
                     {"r": rid, "c": canary_id, "m": run_mode, "ref": f"canary:{canary_id}:{n}", "exp": expected_layer,
                      "layer": caught_layer, "caught": int(caught_layer == expected_layer),
                      "d": db.dumps_json(detail), "ms": t_ms})
        return rid

    def _post(self, conn, tick, to_role, kind, task_id, refs, body, t_ms) -> None:
        conn.execute(text("""INSERT INTO agent_messages (message_id, tick, from_role, to_role, msg_kind, task_id,
                             refs_json, body_text, done_when, created_ms)
                             VALUES (:m, :tick, 'router', :to, :k, :t, :r, :b, NULL, :ms)"""),
                     {"m": db.new_id("AM", t_ms), "tick": tick, "to": to_role, "k": kind, "t": task_id,
                      "r": db.dumps_json(refs), "b": body, "ms": t_ms})

    # ---- 60 s housekeeping: deterministic captions (research/14 §3.7) --------------------------

    def housekeeping(self, conn: Connection, *, tick: int, at_ms: int | None = None) -> str | None:
        """Write a deterministic caption unless one (from either source) was written in the last 60 ticks."""
        t_ms = db.now_ms() if at_ms is None else at_ms
        if conn.execute(text("SELECT 1 FROM narrator_log WHERE tick > :t"), {"t": tick - 60}).first():
            return None
        ev = conn.execute(text("SELECT mission_id, from_state, to_state FROM mission_events "
                               "ORDER BY tick DESC, event_seq DESC LIMIT 1")).first()
        transition = f"{ev.mission_id} {ev.from_state} → {ev.to_state}" if ev else "no mission transitions yet"
        now = conn.execute(text("SELECT tick, nev_usd FROM nev_samples WHERE tick <= :t ORDER BY tick DESC LIMIT 1"),
                           {"t": tick}).first()
        then = conn.execute(text("SELECT tick, nev_usd FROM nev_samples WHERE tick <= :t ORDER BY tick DESC LIMIT 1"),
                            {"t": tick - 60}).first()
        if now is None:
            nev = "NEV n/a"
        elif then is None:
            nev = f"NEV ${now.nev_usd:,.0f}"
        else:
            nev = f"NEV ${now.nev_usd:,.0f} ({now.nev_usd - then.nev_usd:+,.0f} in 60 ticks)"
        n_done = conn.execute(text("SELECT count(*) FROM agent_tasks WHERE status IN ('done', 'done_with_concerns') "
                                   "AND canary = 0 AND created_ms > :t"), {"t": t_ms - 3_600_000}).scalar()
        caption = f"T{tick} · {transition} · {nev} · {n_done} agent tasks this hour"
        eid = db.new_id("NL", t_ms)
        conn.execute(text("""INSERT INTO narrator_log (entry_id, tick, severity, caption, refs_json, source, created_ms)
                             VALUES (:e, :tick, 'info', :c, :r, 'deterministic', :ms)"""),
                     {"e": eid, "tick": tick, "c": caption,
                      "r": db.dumps_json([f"mission:{ev.mission_id}"] if ev else []), "ms": t_ms})
        return eid
