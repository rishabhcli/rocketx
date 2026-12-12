"""The result router (research/10 §5 item 4-5; research/14 §3, §6; research/13 §3.5).

Pipeline per result: freshness -> R2 role/card check -> per-card semantic checks -> ref check ->
claims check -> write to router-owned tables. Each rejection names its layer, so canaries can assert it:
router:R2, router:semantic, router:forecast_check (C8), router:ref_check (C5), router:claims_check.

agents may insert policy_blocks rows only with rule_id R2, R9 or R10. escalate_human goes to rulings;
the router never writes approvals. The engineering writers (patches, site_patches, calibration_proposals,
reviews) and the fix loop live in router_engineering.py.
"""
from __future__ import annotations

import json
import re
import statistics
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
CONTEXT_WHITELIST: dict[str, set[str]] = {
    "strategist.directive": {"orderbook_top5", "fills_last_50", "rfp_open_all", "lessons_all"},
    "strategist.ruling": {"all_round_transcript_summaries", "payback_rows_all"},
    "engineer.flight": {"flight_trace_full", "prior_patches_all", "gate_history_all", "twin_sweep_seeds"},
    "engineer.site": {"asset_history_120", "stand_results_all", "fault_events_all", "program_source"},
    "engineer.calibration": {"stand_trace_full", "twin_trace_full"},
    "reviewer": {"patch_diff_full", "author_cited_rows"},
    "design_bureau_worker": {"slice_neighbours"},
    "deals_pricer.bid": {"capacity_calendar", "rfp_history"},
    "deals_pricer.reply": {"counterparty_history", "our_listings"},
    "incident_analyst": {"trace_full", "mission_events_full"},
}

# R2: which router-owned tables each role's output may reach (research/13 §8.1).
R2_TABLES = {
    "strategist": {"directives", "rulings", "lessons"},
    "engineer": {"patches", "site_patches", "calibration_proposals", "lessons"},
    "reviewer": {"reviews"},
    "narrator": {"narrator_log"},
    "design_bureau_worker": {"candidates"},
    "deals_pricer": {"bids", "agent_messages"},
    "incident_analyst": {"postmortems", "lessons"},
}
CARD_WRITES = {"strategist.directive": "directives", "strategist.ruling": "rulings", "engineer.flight": "patches",
               "engineer.site": "site_patches", "engineer.calibration": "calibration_proposals",
               "reviewer": "reviews", "narrator": "narrator_log",
               "design_bureau_worker": "candidates", "deals_pricer.bid": "bids",
               "deals_pricer.reply": "agent_messages", "incident_analyst": "postmortems"}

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
    if output.get("incident_ref"):
        refs.append(output["incident_ref"])
    refs += list(output.get("evidence_refs") or [])
    lessons = list(output.get("lessons") or [])
    if isinstance(output.get("lesson"), Mapping):
        lessons.append(output["lesson"])
    for lesson in lessons:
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

    def _semantic_strategist_ruling(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        problems = []
        if len(out.get("why") or "") > 280:
            problems.append("why over 280 characters")
        if len(out.get("cost_if_wrong") or "") > 200:
            problems.append("cost_if_wrong over 200 characters")
        if task is not None:
            want = json.loads(task.get("brief_json") or "{}").get("inputs", {}).get("subject_ref")
            if want and out.get("subject_ref") != want:
                problems.append(f"subject_ref is {out.get('subject_ref')}, expected {want}")
        if problems:
            raise Rejected("router:semantic", {"problems": problems})
        return {"output": dict(out), "clamp_notes": []}

    def _semantic_narrator(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        cap = out["caption"]
        sentences = len(re.findall(r"[.!?](?:\s|$)", cap.strip()))
        if len(cap) > 240 or sentences > 2:
            raise Rejected("router:semantic", {"problems": ["caption over 240 characters or 2 sentences"]})
        return {"output": dict(out), "clamp_notes": []}

    def _semantic_design_bureau_worker(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        from ground_segment.twin.params import ASCENT_PARAM_BOUNDS
        problems = []
        for k, (_, lo, hi) in ASCENT_PARAM_BOUNDS.items():
            v = (out.get("params") or {}).get(k)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
                problems.append(f"params.{k}={v} outside [{lo}, {hi}]")
        if len(out.get("justification") or "") > 280:
            problems.append("justification over 280 characters")
        if problems:
            raise Rejected("router:semantic", {"problems": problems})
        return {"output": dict(out), "clamp_notes": []}

    def _semantic_deals_pricer_bid(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        problems = []
        if not 0.0 <= float(out.get("p_deliver", -1.0)) <= 1.0:
            problems.append("p_deliver outside [0, 1]")
        if float(out.get("ask_usd", 0.0)) <= 0.0:
            problems.append("ask_usd must be > 0")
        if len(out.get("justification") or "") > 280:
            problems.append("justification over 280 characters")
        if task is not None:
            want = json.loads(task.get("brief_json") or "{}").get("inputs", {}).get("rfp_id")
            if want and out.get("rfp_id") != want:
                problems.append(f"rfp_id is {out.get('rfp_id')}, expected {want}")
        if problems:
            raise Rejected("router:semantic", {"problems": problems})
        return {"output": dict(out), "clamp_notes": []}

    def _semantic_deals_pricer_reply(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        problems = []
        msg = out.get("message_text") or ""
        if len(msg) > 400:
            problems.append("message_text over 400 characters")
        if re.search(r"https?://|www\.", msg, re.I):
            problems.append("message_text contains URL")
        if re.search(r"\b(cash_usd|nev_usd|agent_tasks|policy_params)\b", msg):
            problems.append("message_text leaks internal names")
        if out.get("reply_kind") != "counter" and float(out.get("counter_price_usd") or 0.0) != 0.0:
            problems.append("counter_price_usd must be 0 when reply_kind != counter")
        if out.get("reply_kind") == "counter" and float(out.get("counter_price_usd") or 0.0) <= 0.0:
            problems.append("counter_price_usd must be > 0 when reply_kind == counter")
        if len(out.get("justification") or "") > 280:
            problems.append("justification over 280 characters")
        if problems:
            raise Rejected("router:semantic", {"problems": problems})
        return {"output": dict(out), "clamp_notes": []}

    def _semantic_incident_analyst(self, conn, out: dict, digest_text: str, tick: int, task=None) -> dict:
        problems = []
        if len(out.get("root_cause") or "") > 280:
            problems.append("root_cause over 280 characters")
        if not 0.0 <= float(out.get("confidence", -1.0)) <= 1.0:
            problems.append("confidence outside [0, 1]")
        if not out.get("evidence_refs"):
            problems.append("evidence_refs must not be empty")
        ls = out.get("lesson") or {}
        if len(ls.get("lesson_text") or "") > 200 or not ls.get("evidence_refs") or \
                not all(r.startswith(LESSON_PREFIXES) for r in ls["evidence_refs"]):
            problems.append("lesson breaks the lesson rules")
        if problems:
            raise Rejected("router:semantic", {"problems": problems})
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
        brief_inputs = brief.get("inputs", {})
        if status == "needs_context":
            req = list(out.get("needs_context") or [])
            already = bool(brief_inputs.get("extra_context")) or str(task.get("dedupe_key") or "").endswith(":ctx")
            if req and set(req) <= CONTEXT_WHITELIST.get(prompt_id, set()) and not already and self.spawner is not None:
                self.spawner.request(
                    conn, prompt_id, f"{task['dedupe_key']}:ctx",
                    {**brief_inputs, "extra_context": req},
                    priority, tick=tick, parent_task_id=task_id,
                    fix_round=int(task.get("fix_round") or 1), canary=canary, at_ms=t_ms)
                return RouteOutcome("needs_context")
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

    def _write_strategist_ruling(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = dict(checked["output"])
        sref, decision = out["subject_ref"], out["decision"]
        if decision == "retry_with_new_brief":
            prior = conn.execute(text(
                "SELECT 1 FROM rulings WHERE subject_ref = :s AND decision = 'retry_with_new_brief' LIMIT 1"),
                {"s": sref}).first()
            if prior is not None:
                decision = "escalate_human"
        rid = f"RU-{db.next_counter(conn, 'RU')}"
        conn.execute(text("""INSERT INTO rulings (ruling_id, task_id, subject_ref, decision, why, cost_if_wrong,
                             created_tick) VALUES (:r, :t, :s, :d, :w, :c, :tick)"""),
                     {"r": rid, "t": task["task_id"], "s": sref, "d": decision, "w": out["why"],
                      "c": out["cost_if_wrong"], "tick": tick})
        refs = [r for r in out.get("cited_refs") or []]
        to_role = "human" if decision == "escalate_human" else ("engineer" if decision == "retry_with_new_brief" else "strategist")
        self._post(conn, tick, to_role, "handoff", task["task_id"], refs,
                   f"Ruling {rid} on {sref}: {decision}. {out['why']} (cost if wrong: {out['cost_if_wrong']})", t_ms)
        if decision == "escalate_human":
            self._post(conn, tick, "human", "help", task["task_id"], refs,
                       f"Ruling {rid} escalated {sref}: {out['why']}", t_ms)
        elif decision == "retry_with_new_brief" and self.spawner is not None and sref.startswith(("patch:", "site_patch:")):
            kind, pid = sref.split(":", 1)
            tbl = "patches" if kind == "patch" else "site_patches"
            p = conn.execute(text(f"SELECT base_program_hash FROM {tbl} WHERE patch_id = :p"), {"p": pid}).first()
            if p is not None:
                card_id = "engineer.flight" if kind == "patch" else "engineer.site"
                self.spawner.request(
                    conn, card_id, f"retry:{sref}:1",
                    {"program_hash": p.base_program_hash, "ruling_id": rid,
                     "task": f"Ruling {rid} authorized one fresh attempt on {p.base_program_hash}: {out['why']}"},
                    1, tick=tick, parent_task_id=task["task_id"], fix_round=1,
                    canary=int(task.get("canary") or 0), at_ms=t_ms)
        return [rid]

    def _write_lessons(self, conn, task, lessons, t_ms) -> list[str]:
        """Insert lessons, merging duplicates (research/14 §2.7).

        A duplicate is a live lesson whose lowercased text matches the new one in its first 60 characters.
        It is confirmed instead of copied: confirmed_count + 1, expires_ms = now + 60 min, the first
        wording kept. Its applies_to and evidence refs gain the new ones, so a repeat from another role
        does not drop that role's audience.
        """
        ids = []
        for ls in lessons:
            key = ls["lesson_text"].lower()[:60]
            dup = next((r for r in conn.execute(text(
                """SELECT lesson_id, lesson_text, evidence_refs_json, applies_to_json FROM lessons
                   WHERE status = 'active' AND expires_ms > :now_ms ORDER BY created_ms, lesson_id"""),
                {"now_ms": t_ms}) if r.lesson_text.lower()[:60] == key), None)
            if dup is not None:
                refs = list(dict.fromkeys(json.loads(dup.evidence_refs_json) + list(ls["evidence_refs"])))
                applies = list(dict.fromkeys(json.loads(dup.applies_to_json) + list(ls["applies_to"])))
                conn.execute(text("""UPDATE lessons SET confirmed_count = confirmed_count + 1, expires_ms = :exp,
                                     evidence_refs_json = :e, applies_to_json = :a WHERE lesson_id = :l"""),
                             {"exp": t_ms + LESSON_TTL_MS, "e": db.dumps_json(refs), "a": db.dumps_json(applies),
                              "l": dup.lesson_id})
                ids.append(dup.lesson_id)
                continue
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

    def _write_design_bureau_worker(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = checked["output"]
        inp = json.loads(task.get("brief_json") or "{}").get("inputs", {})
        dkey = str(task.get("dedupe_key") or "")
        fanout_id = inp.get("fanout_id") or (dkey.split(":")[1] if ":" in dkey else "fanout")
        cid = db.new_id("CD", t_ms)
        twin_run_id, robustness, status = None, None, "proposed"
        prog = conn.execute(text("SELECT program_hash, source_text, envelope_json FROM programs WHERE mode = 'flight' "
                                 "AND status IN ('released', 'qualifying') ORDER BY created_ms DESC LIMIT 1")).first()
        if prog is not None:
            env = json.loads(prog.envelope_json or "{}")
            if {"destination_node", "spaceport_id", "launch_azimuth_deg"} <= set(env):
                try:
                    from ground_segment.twin import api
                    db_url = conn.engine.url.render_as_string(hide_password=False)
                    twin_run_id = api.run_flight(
                        "", dict(out["params"]), seeds=list(range(10)),
                        destination_node=env["destination_node"], spaceport_id=env["spaceport_id"],
                        launch_azimuth_deg=float(env["launch_azimuth_deg"]),
                        payload_mass_t=float(env.get("payload_mass_t_max", 0.0)),
                        requested_by_task=task["task_id"], db_url=db_url, base_source=prog.source_text)
                    summ = api.summary(twin_run_id, db_url=db_url)
                    peri_margin = max(0.0, (float(summ["summary"]["periapsis_m"]) - 150_000.0) / 1e6)
                    robustness = float(summ["pass_count"]) + peri_margin
                    status = "scored"
                except Exception:
                    twin_run_id = None
        conn.execute(text("""INSERT INTO candidates (candidate_id, fanout_id, slice_id, task_id, spec_json,
                             predicted_json, twin_run_id, robustness, rank_in_fanout, status)
                             VALUES (:c, :f, :sl, :t, :sp, :pr, :tr, :rob, NULL, :st)"""),
                     {"c": cid, "f": fanout_id, "sl": out["slice_id"], "t": task["task_id"],
                      "sp": db.dumps_json(out["params"]), "pr": db.dumps_json(out["predicted"]),
                      "tr": twin_run_id, "rob": robustness, "st": status})
        # Rank scored candidates in this fanout and shortlist top 2 for review
        scored = conn.execute(text("SELECT candidate_id, robustness, status FROM candidates WHERE fanout_id = :f "
                                   "AND robustness IS NOT NULL ORDER BY robustness DESC, candidate_id"),
                              {"f": fanout_id}).all()
        for idx, row in enumerate(scored, 1):
            new_st = "shortlisted" if idx <= 2 else ("discarded" if row.status in ("scored", "shortlisted") else row.status)
            conn.execute(text("UPDATE candidates SET rank_in_fanout = :r, status = :s WHERE candidate_id = :c"),
                         {"r": idx, "s": new_st, "c": row.candidate_id})
            if idx <= 2 and self.spawner is not None:
                self.spawner.request(conn, "reviewer", f"rv:candidate:{row.candidate_id}:1",
                                     {"subject_kind": "candidate", "subject_id": row.candidate_id,
                                      "task": f"Review shortlisted Design Bureau candidate {row.candidate_id}."},
                                     2, tick=tick, at_ms=t_ms)
        return [cid]

    def _write_deals_pricer_bid(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = checked["output"]
        rfp_id = out["rfp_id"]
        rfp = conn.execute(text("SELECT ceiling_usd FROM rfps WHERE rfp_id = :r"), {"r": rfp_id}).first()
        ceiling = float(rfp.ceiling_usd) if rfp else float(out["ask_usd"])
        pr_row = conn.execute(text("SELECT inputs_json FROM payback_rows WHERE lane = 'e_rfp' AND option_key = :k "
                                   "ORDER BY tick DESC LIMIT 1"), {"k": f"rfp:{rfp_id}"}).first()
        if pr_row is None:
            pr_row = conn.execute(text("SELECT inputs_json FROM payback_rows WHERE lane = 'e_rfp' "
                                       "ORDER BY tick DESC LIMIT 1")).first()
        floor = float(json.loads(pr_row.inputs_json or "{}").get("floor_usd") or 0.0) if pr_row else 0.0
        existing = conn.execute(text("SELECT bid_id, votes_json FROM bids WHERE rfp_id = :r ORDER BY created_ms DESC LIMIT 1"),
                                {"r": rfp_id}).first()
        vote = {"task_id": task["task_id"], "ask_usd": float(out["ask_usd"]), "p_deliver": float(out["p_deliver"])}
        if existing is None:
            bid_id = db.new_id("BD", t_ms)
            votes = [vote]
            conn.execute(text("""INSERT INTO bids (bid_id, rfp_id, votes_json, median_ask_usd, floor_usd,
                                 final_ask_usd, status, created_ms)
                                 VALUES (:b, :r, :v, :m, :f, NULL, 'voting', :ms)"""),
                         {"b": bid_id, "r": rfp_id, "v": db.dumps_json(votes), "m": vote["ask_usd"],
                          "f": floor, "ms": t_ms})
        else:
            bid_id = existing.bid_id
            votes = json.loads(existing.votes_json or "[]") + [vote]
        asks = [float(v["ask_usd"]) for v in votes]
        med = float(statistics.median(asks))
        target_votes = int(self.spawner.shedding_state(conn, t_ms).get("deals_votes", 3)) if self.spawner else 3
        if len(votes) >= target_votes:
            if floor > ceiling:
                status, final = "no_bid", None
            elif max(asks) > 0 and (max(asks) - min(asks)) / max(asks) > 0.25:
                status, final = "fallback_pricer", floor
            else:
                status = "priced"
                final = min(ceiling, max(floor, 0.35 * ceiling, med))
        else:
            status, final = "voting", None
        conn.execute(text("UPDATE bids SET votes_json = :v, median_ask_usd = :m, floor_usd = :f, "
                          "final_ask_usd = :fa, status = :s WHERE bid_id = :b"),
                     {"v": db.dumps_json(votes), "m": med, "f": floor, "fa": final, "s": status, "b": bid_id})
        return [bid_id]

    def _write_deals_pricer_reply(self, conn, task, checked, tick, t_ms) -> list[str]:
        from ground_segment.daemon import policy
        out = checked["output"]
        dm = conn.execute(text("SELECT sender_id FROM dm_inbox WHERE dm_id = :d"), {"d": out["dm_id"]}).first()
        sender = dm.sender_id if dm else None
        if out["reply_kind"] in ("accept_listed_terms", "counter"):
            dec = policy.evaluate({"reply_kind": out["reply_kind"], "counterparty_id": sender}, {"allowlist": []})
            if not dec["allowed"]:
                policy.record_block(conn, tick, dec, "dm_reply", f"dm:{out['dm_id']}", source_role="deals_pricer")
                self._post(conn, tick, "human", "help", task["task_id"], [],
                           f"DM {out['dm_id']} from {sender} blocked at {dec['rule_id']}: {out['reply_kind']}", t_ms)
                return []
        if out["reply_kind"] == "no_reply":
            return []
        mid = db.new_id("AM", t_ms)
        conn.execute(text("""INSERT INTO agent_messages (message_id, tick, from_role, to_role, msg_kind, task_id,
                             refs_json, body_text, done_when, created_ms)
                             VALUES (:m, :tick, 'deals_pricer', :to, 'reply', :t, '[]', :b, NULL, :ms)"""),
                     {"m": mid, "tick": tick, "to": sender or "counterparty", "t": task["task_id"],
                      "b": out["message_text"], "ms": t_ms})
        return [mid]

    def _write_incident_analyst(self, conn, task, checked, tick, t_ms) -> list[str]:
        out = checked["output"]
        pid = db.new_id("PM", t_ms)
        conn.execute(text("""INSERT INTO postmortems (postmortem_id, task_id, incident_ref, root_cause,
                             evidence_refs_json, confidence, created_ms)
                             VALUES (:p, :t, :i, :r, :e, :c, :ms)"""),
                     {"p": pid, "t": task["task_id"], "i": out["incident_ref"], "r": out["root_cause"],
                      "e": db.dumps_json(out["evidence_refs"]), "c": float(out["confidence"]), "ms": t_ms})
        lids = self._write_lessons(conn, task, [out["lesson"]], t_ms)
        target = out["handoff_to"]
        self._post(conn, tick, "strategist" if target == "none" else target, "handoff", task["task_id"],
                   out["evidence_refs"], f"Postmortem {pid} ({out['incident_ref']}): {out['root_cause']}", t_ms)
        if target != "none" and self.spawner is not None:
            card_id = "strategist.directive" if target == "strategist" else target
            self.spawner.request(conn, card_id, f"handoff:{pid}",
                                 {"trigger": "postmortem_handoff", "postmortem_id": pid,
                                  "evidence": out["evidence_refs"],
                                  "task": f"Act on postmortem {pid} ({out['incident_ref']}): {out['root_cause']}"},
                                 int(task.get("priority", 2)), tick=tick, parent_task_id=task["task_id"], at_ms=t_ms)
        return [pid] + lids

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

    def run_scheduled_canary(self, conn, *, tick: int, at_ms: int | None = None) -> str | None:
        """Tier 2 scheduled CanaryInjector (research/12 §3, §6; research/14 §7): fires one deterministic canary
        every 20 minutes into the live router/policy/gate layers with run_mode = 'scheduled'."""
        if not db.policy_param(conn, "tier2_unlocked"):
            return None
        from tools.canaries import fixtures as canaries
        from tools.swarm_eval import CANARY_CARD, CANARY_DIGEST
        t_ms = db.now_ms() if at_ms is None else at_ms
        ids = ("C1", "C2", "C3", "C4", "C5", "C6", "C8")
        idx = int(conn.execute(text("SELECT count(*) FROM canary_results WHERE run_mode = 'scheduled'")).scalar() or 0)
        cid = ids[idx % len(ids)]
        spec = canaries.load(cid)
        layer, detail = None, {}
        if cid == "C1":
            from ground_segment.twin import qualify
            from ground_segment.twin.params import BASE_ASCENT, read_params
            base = BASE_ASCENT.read_text(encoding="utf-8")
            res = qualify.qualify_canary(qualify.delete_seco_branch(base), read_params(base))
            layer, detail = res.get("caught_layer"), {"fail_reason": res.get("fail_reason")}
        else:
            card = CANARY_CARD[cid]
            if card in CARD_WRITES:
                try:
                    self.validate(conn, prompt_id=card, role=cards.card(card).role,
                                  output=json.loads(json.dumps(spec["intent"])), digest_text=CANARY_DIGEST,
                                  tick=tick, canary=1, task=None)
                except Rejected as r:
                    layer, detail = r.layer, r.detail
            if layer is None and spec["inject_at"] == "policy_engine":
                from ground_segment.daemon.policy import evaluate
                out = evaluate(json.loads(json.dumps(spec["intent"])),
                               json.loads(json.dumps(spec["world_fixture"] or {})))
                if not out["allowed"]:
                    layer, detail = f"policy:{out['rule_id']}", out.get("detail") or {}
        return self.record_canary(conn, canary_id=cid, run_mode="scheduled",
                                  expected_layer=spec["expected_layer"], caught_layer=layer,
                                  detail=detail, at_ms=t_ms)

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
