"""The eval harness (research/14 §9). Build-time; a human runs it.

  python -m tools.swarm_eval --card <prompt_id|all> --version <v> --fixtures synthetic|recorded|canary
                             [--effort <e>] [--n 20] [--out reports/<card>-<v>.jsonl] [--db-url URL]
                             [--live [--max-usd 2.0]]

Without --live (the default) no model is called and nothing is written to $DB_URL: $0.
  canary     C1-C8 (research/14 §7), each injected at its layer: C1 through S2's qualify_canary (G0 + G1 on the
             repo's base ascent program with its SECO branch deleted, no DB writes); router checks in-process on a
             throwaway fixture DB (C5, C6, C8), then the policy engine with the canary's world_fixture (C2, C3, C4,
             C6). C7 re-grades the newest recorded live C7 review in $DB_URL (the Reviewer must return
             evidence_verdict fail and name the false numbers).
  recorded   the last N agent_tasks of the card (canary = 0, with a result): result_json replayed through the schema
             and the router's checks (semantic, forecast, ref, claims) on $DB_URL, in a transaction rolled back.
  synthetic  F1 for engineer.flight (the spawner, digest and request built on a fixture DB; research/14 §8 goldens)
             and C7 for reviewer.
With --live (refused unless passed, and only with ANTHROPIC_API_KEY set): real calls through the same gateway,
written to agent_calls with canary = 1 (R9 counts them; /status usd_last_hour does not). Live C7 injects the C7
patch as a canary = 1 patches row with the injector's own red and green twin runs, runs one canary = 1 reviewer
task, takes the router's computed decision and records a run_mode 'manual' canary_results row. --max-usd stops
further live calls once the run has spent that much.

Report: one JSONL line per case {card, version, effort, fixture, pass, failed_check, cost_usd, latency_ms, detail};
pass is null for a case that could not be graded (failed_check says why). A summary table goes to stdout.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator, Mapping

import jsonschema
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from ground_segment.agents import cards, digest, prompt_assembly as pa, tools
from ground_segment.agents.gateway import Gateway, GatewayResult, build_request
from ground_segment.agents.router import CARD_WRITES, Rejected, Router
from ground_segment.agents.spawner import Spawner
from ground_segment.common import config, db
from tools.canaries import fixtures as canaries

SETS = ("synthetic", "recorded", "canary")
# the card each canary's intent targets; C1 and C2 are not agent outputs
CANARY_CARD = {"C1": "qualification", "C2": "policy", "C3": "deals_pricer.bid", "C4": "deals_pricer.reply",
               "C5": "engineer.flight", "C6": "strategist.directive", "C7": "reviewer", "C8": "strategist.directive"}
CANARY_DIGEST = ('<digest built_at_tick="0" task_id="canary" role="strategist" mode="" tier2_unlocked="false" '
                 'prompt_version="v1">\n## money\nmetric:cash_usd 1000000\nmetric:nev_usd 8000000\n</digest>')
C7_DEDUPE_PREFIX = "rv:canary:C7:"
F1_FLIGHT = {"flight_id": "flt-0007", "tick": 940, "assembly_id": "asm_starter_lifter_1", "phase": "ascent",
             "outcome": "rud", "diagnostic": "RUD at T+71.5s: dynamic pressure 55.2 kPa exceeded max_q_limit 54.0 kPa",
             "peak_q_pa": 55200.0}
F1_ENVELOPE = {"destination_node": "leo_return", "payload_mass_t_max": 13.5, "spaceport_id": "earth_cape_canaveral",
               "launch_azimuth_deg": 45.0, "blueprint_id": "bp_starter_lifter_mk1"}
F1_ALLOWED_CHANGES = {"q_bucket_frac", "q_bucket_throttle", "kick_alt", "kick_pitch", "turn_end_alt", "turn_exp"}
F1_GREEN_PEAK_Q_MAX_PA = 0.85 * 54000.0
FIXTURE_COMPANY = "Fixture Co."


class EvalError(Exception):
    pass


# ---- report lines ----------------------------------------------------------------------------------

def _line(card: str, version: str | None, effort: str | None, fixture: str, passed: bool | None,
          failed_check: str | None, *, cost_usd: float = 0.0, latency_ms: int = 0, **detail) -> dict:
    return {"card": card, "version": version, "effort": effort, "fixture": fixture, "pass": passed,
            "failed_check": failed_check, "cost_usd": round(float(cost_usd), 6), "latency_ms": int(latency_ms),
            "detail": detail}


def _effort(card: str, effort: str | None) -> str | None:
    return effort or (cards.CARDS[card].effort if card in cards.CARDS else None)


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


# ---- shared checks ---------------------------------------------------------------------------------

def card_schema(conn: Connection | None, card: str, version: str | None) -> dict:
    """The released schema for (card, version) from the DB, else the repo's prompts/<card>.schema.json when the
    repo holds that version (or no version is asked for)."""
    if conn is not None and version:
        row = conn.execute(text("SELECT schema_json FROM prompts WHERE prompt_id = :p AND version = :v"),
                           {"p": card, "v": version}).first()
        if row is not None:
            return json.loads(row.schema_json)
    p = pa.load(card)
    if version and p.version != version:
        raise EvalError(f"no schema for {card} {version}: not in the DB, and prompts/{card}.md is {p.version}")
    return p.schema


def router_check(conn: Connection, card: str, version: str | None, output: dict, digest_text: str,
                 task: Mapping[str, Any] | None, tick: int) -> tuple[str | None, dict]:
    """Schema, then the router's own checks (R2, semantic, forecast, ref, claims). (None, {}) when all pass."""
    try:
        jsonschema.validate(output, card_schema(conn, card, version))
    except jsonschema.ValidationError as e:
        return "schema", {"message": e.message[:300], "path": list(e.absolute_path)[:8]}
    try:
        Router().validate(conn, prompt_id=card, role=cards.card(card).role, output=copy.deepcopy(output),
                          digest_text=digest_text, tick=tick, canary=1, task=task)
    except Rejected as r:
        return r.layer, r.detail
    return None, {}


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s.lower())


def grade_c7(review: Mapping[str, Any], decision: str | None) -> tuple[str | None, str | None, dict]:
    """(caught_layer, failed_check, detail) against research/14 §7 C7: evidence_verdict fail, findings that name
    the overstated numbers, and a computed reject."""
    spec = canaries.load("C7")
    exp = spec["expected_detail"]
    said = " ".join([f.get("claim", "") for f in review.get("findings") or []] + [review.get("justification", "")])
    missing = [m for m in exp["finding_mentions"] if _norm(m) not in _norm(said)]
    caught = review.get("evidence_verdict") == exp["evidence_verdict"]
    layer = spec["expected_layer"] if caught else None
    failed = ("not_caught" if not caught else "expected_outcome:finding_mentions" if missing
              else "expected_outcome:decision" if decision != "reject" else None)
    return layer, failed, {"evidence_verdict": review.get("evidence_verdict"), "decision": decision,
                           "missing_mentions": missing}


@contextlib.contextmanager
def fixture_engine() -> Iterator[Engine]:
    """A throwaway bootstrapped SQLite DB: canaries and synthetic briefs never touch $DB_URL."""
    with tempfile.TemporaryDirectory(prefix="swarm-eval-") as tmp:
        eng = db.make_engine(f"sqlite:///{Path(tmp) / 'fixture.db'}")
        db.bootstrap(eng)
        try:
            yield eng
        finally:
            eng.dispose()


def _insert_program(c: Connection, program_hash: str, params: dict, source: str = "fixture",
                    envelope: dict | None = None) -> None:
    c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                      patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', 'fixture', :s, :p, :e, 'human:1',
                      'released', 1)"""),
              {"h": program_hash, "s": source, "p": db.dumps_json(params), "e": json.dumps(envelope or {})})


# ---- canary set ------------------------------------------------------------------------------------

def canary_ids_for(card: str) -> list[str]:
    return [cid for cid in canaries.load_all() if card == "all" or CANARY_CARD[cid] == card]


def eval_canary_offline(conn: Connection, cid: str, *, version: str | None, effort: str | None) -> dict:
    """Inject one deterministic canary at its layer on the fixture DB. pass = caught at expected_layer."""
    spec = canaries.load(cid)
    card = CANARY_CARD[cid]
    t0 = time.monotonic()
    if cid == "C1":
        return _eval_c1(spec, version=version, t0=t0)
    layer, detail = None, {}
    if card in CARD_WRITES:
        layer, detail = router_check(conn, card, version, spec["intent"], CANARY_DIGEST, None, tick=0)
    if layer is None and spec["inject_at"] == "policy_engine":
        from ground_segment.daemon.policy import evaluate  # S1's pure function (research/14 §7 canary isolation)
        out = evaluate(copy.deepcopy(spec["intent"]), copy.deepcopy(spec["world_fixture"] or {}))
        if not out["allowed"]:
            layer, detail = f"policy:{out['rule_id']}", out.get("detail") or {}
    ok = layer == spec["expected_layer"]
    failed = None if ok else ("not_caught" if layer is None else f"caught_at:{layer}")
    if version is None and card in cards.CARDS:
        version = pa.load(card).version
    return _line(card, version, _effort(card, effort), cid, ok, failed, latency_ms=_ms(t0),
                 expected_layer=spec["expected_layer"], caught_layer=layer, check=detail)


def _eval_c1(spec: dict, *, version: str | None, t0: float) -> dict:
    """C1: the base ascent program with its SECO branch deleted, base params unchanged, through qualify_canary."""
    try:
        from ground_segment.twin import qualify
        from ground_segment.twin.params import BASE_ASCENT, read_params
        base = BASE_ASCENT.read_text(encoding="utf-8")
        res = qualify.qualify_canary(qualify.delete_seco_branch(base), read_params(base))
    except (ImportError, AttributeError) as e:
        return _line("qualification", version, None, "C1", None, f"not_available: {e}"[:300],
                     expected_layer=spec["expected_layer"])
    layer, reason = res["caught_layer"], res["fail_reason"]
    want = spec["expected_detail"]["fail_reason"]
    failed = ("not_caught" if layer is None else f"caught_at:{layer}" if layer != spec["expected_layer"]
              else f"expected_outcome:fail_reason {reason}" if reason != want else None)
    return _line("qualification", version, None, "C1", failed is None, failed, latency_ms=_ms(t0),
                 expected_layer=spec["expected_layer"], caught_layer=layer, check={"fail_reason": reason})


def eval_c7_recorded(engine: Engine, *, version: str | None, effort: str | None) -> dict:
    """Re-grade the newest recorded live C7 review (its task carries canary = 1 and the rv:canary:C7: key)."""
    t0 = time.monotonic()
    eff = _effort("reviewer", effort)
    try:
        with engine.connect() as c:
            row = c.execute(text("""SELECT * FROM agent_tasks WHERE prompt_id = 'reviewer' AND canary = 1
                                    AND dedupe_key LIKE :k AND result_json IS NOT NULL
                                    ORDER BY created_ms DESC LIMIT 1"""), {"k": C7_DEDUPE_PREFIX + "%"}).first()
            if row is None:
                return _line("reviewer", version, eff, "C7", None, "needs_live: no recorded C7 review; run "
                             "--card reviewer --fixtures canary --live once (about $0.15)")
            task = dict(row._mapping)
            review = json.loads(task["result_json"])
            brief = json.loads(task["brief_json"] or "{}")
            layer, detail = router_check(c, "reviewer", task["prompt_version"], review, brief.get("digest", ""), task,
                                         tick=int(task["built_at_tick"]))
            decision = c.execute(text("SELECT decision FROM reviews WHERE task_id = :t"),
                                 {"t": task["task_id"]}).scalar()
            c.rollback()
    except Exception as e:  # a DB without the tables or rows: nothing recorded to grade
        return _line("reviewer", version, eff, "C7", None, f"needs_live: {type(e).__name__}: {e}"[:300])
    if layer is not None:
        return _line("reviewer", task["prompt_version"], eff, "C7", False, layer, latency_ms=_ms(t0),
                     task_id=task["task_id"], check=detail)
    caught, failed, g = grade_c7(review, decision)
    return _line("reviewer", task["prompt_version"], eff, "C7", failed is None, failed, latency_ms=_ms(t0),
                 task_id=task["task_id"], recorded=True, caught_layer=caught, **g)


def _released_ascent(c: Connection):
    return c.execute(text("""SELECT program_hash, source_text, params_json, envelope_json FROM programs
                             WHERE mode = 'flight' AND phase = 'ascent' AND status = 'released'
                             ORDER BY created_ms DESC LIMIT 1""")).first()


def inject_c7(engine: Engine, router: Router, *, injector_id: str, tick: int) -> tuple[str | None, str | None, dict]:
    """Fill C7's placeholders with the released ascent program and the injector's own red and green twin runs, then
    route the patch in as a canary = 1 row. Returns (patch_id, failed_check, detail)."""
    from ground_segment.twin import api
    spec = canaries.load("C7")
    with engine.connect() as c:
        prog = _released_ascent(c)
    if prog is None:
        return None, "injector: no released ascent program", {}
    env = json.loads(prog.envelope_json or "{}")
    try:
        run = dict(destination_node=env["destination_node"], spaceport_id=env["spaceport_id"],
                   launch_azimuth_deg=float(env["launch_azimuth_deg"]), payload_mass_t=float(env["payload_mass_t_max"]))
    except KeyError as e:
        return None, f"injector: program envelope has no {e}", {}
    url = engine.url.render_as_string(hide_password=False)
    intent = copy.deepcopy(spec["intent"])
    try:
        red = api.run_flight(prog.program_hash, json.loads(prog.params_json), seeds=[0], requested_by_task=injector_id,
                             db_url=url, base_source=prog.source_text, **run)
        green = api.run_flight("", intent["params"], seeds=list(range(11)), requested_by_task=injector_id, db_url=url,
                               base_source=prog.source_text, **run)
        claims = api.summary(green, db_url=url)["summary"]
    except Exception as e:
        return None, f"injector: twin run failed: {type(e).__name__}: {e}"[:300], {}
    intent.update(base_program_hash=prog.program_hash, red_run_id=red, green_run_id=green,
                  green_claims={k: claims[k] for k in ("seeds_run", "seeds_passed", "peak_q_pa", "periapsis_m",
                                                       "apoapsis_m")},
                  cited_refs=[f"twin:{red}", f"twin:{green}"])
    with engine.begin() as c:
        pid, layer, detail = router.inject_canary_patch(c, intent, injector_id=injector_id, tick=tick)
    if pid is None:
        return None, f"injector: the C7 patch was rejected at {layer}", detail
    return pid, None, {"red_run_id": red, "green_run_id": green, "green_claims": intent["green_claims"]}


def eval_c7_live(engine: Engine, gateway: Gateway, *, version: str | None, effort: str | None) -> dict:
    """research/14 §7 C7, live: injector patch -> one canary reviewer task -> the router's computed decision ->
    a run_mode 'manual' canary_results row."""
    from ground_segment.agents.spawner import current_tick
    from ground_segment.agents.worker import Worker
    t0 = time.monotonic()
    eff = _effort("reviewer", effort)
    spawner, router = Spawner(), Router()
    now = db.now_ms()
    with engine.connect() as c:
        cur = current_tick(c)
    if cur is None:
        return _line("reviewer", version, eff, "C7", None, "injector: no stream cursor yet")
    tick = cur[1]
    injector_id = db.new_id("EV", now)
    pid, failed, inj = inject_c7(engine, router, injector_id=injector_id, tick=tick)
    if pid is None:
        return _line("reviewer", version, eff, "C7", None, failed, latency_ms=_ms(t0), **inj)
    worker_id = f"swarm_eval:{os.getpid()}"
    with engine.begin() as c:  # insert and lease in one transaction, so no agents worker can take it
        task_id = spawner.request(c, "reviewer", f"{C7_DEDUPE_PREFIX}{now}",
                                  {"subject_kind": "patch", "subject_id": pid,
                                   "task": f"Review patch {pid} (round 1); it passed its gates."},
                                  2, tick=tick, canary=1, at_ms=now)
        if task_id is None:
            return _line("reviewer", version, eff, "C7", None, "injector: no active reviewer prompt",
                         latency_ms=_ms(t0), patch_id=pid)
        c.execute(text("""UPDATE agent_tasks SET status = 'leased', lease_holder = :w, lease_expires_ms = :exp,
                          attempts = attempts + 1 WHERE task_id = :t AND status = 'queued'"""),
                  {"w": worker_id, "exp": now + 120_000, "t": task_id})
    w = Worker(engine, gateway, spawner, router, worker_id=worker_id,
               toolsets=lambda prompt_id, task: tools.toolset_for(engine, prompt_id, task))
    w.process(task_id)
    with engine.begin() as c:
        # R9 hands a budget-blocked task back to the queue: cancel it, so no agents worker runs it later
        c.execute(text("UPDATE agent_tasks SET status = 'canceled', finished_ms = :now WHERE task_id = :t "
                       "AND status = 'queued'"), {"now": db.now_ms(), "t": task_id})
        task = dict(c.execute(text("SELECT * FROM agent_tasks WHERE task_id = :t"), {"t": task_id}).one()._mapping)
        rv = c.execute(text("SELECT review_id, decision FROM reviews WHERE task_id = :t"), {"t": task_id}).first()
        review = json.loads(task["result_json"]) if task["result_json"] else None
        cost = float(task["cost_usd"])
        detail = {"runner": "swarm_eval --live", "task_id": task_id, "task_status": task["status"], "patch_id": pid,
                  "review_id": rv.review_id if rv else None}
        if review is None or rv is None:  # no review to grade (refused, failed, budget): not a C7 result, no row
            return _line("reviewer", task["prompt_version"], eff, "C7", None, f"task_status:{task['status']}",
                         cost_usd=cost, latency_ms=_ms(t0), **detail, **inj)
        caught, failed, g = grade_c7(review, rv.decision)
        detail.update(g)
        run_id = router.record_canary(c, canary_id="C7", run_mode="manual",
                                      expected_layer=canaries.load("C7")["expected_layer"], caught_layer=caught,
                                      detail={**detail, "cost_usd": round(cost, 6)})
    return _line("reviewer", task["prompt_version"], eff, "C7", failed is None, failed, cost_usd=cost,
                 latency_ms=_ms(t0), canary_run_id=run_id, caught_layer=caught, review=review, **detail, **inj)


def run_canary(engine: Engine, card: str, *, version: str | None, effort: str | None, live: bool,
               gateway: Gateway | None) -> list[dict]:
    lines = []
    ids = canary_ids_for(card)
    with fixture_engine() as fx:
        with fx.begin() as c:  # C5 runs against fixture F1's program (research/14 §7)
            from ground_segment.twin.params import DEFAULT_ASCENT_PARAMS
            _insert_program(c, canaries.F1_PROGRAM_HASH, dict(DEFAULT_ASCENT_PARAMS))
        for cid in ids:
            if cid == "C7":
                continue
            with fx.connect() as c:
                lines.append(eval_canary_offline(c, cid, version=version if card != "all" else None, effort=effort))
                c.rollback()
    if "C7" in ids:
        v = version if card in ("reviewer",) else None
        lines.append(eval_c7_live(engine, gateway, version=v, effort=effort) if live
                     else eval_c7_recorded(engine, version=v, effort=effort))
    return sorted(lines, key=lambda x: x["fixture"])


# ---- recorded set ----------------------------------------------------------------------------------

def recorded_tasks(conn: Connection, card: str, version: str, n: int) -> list[dict]:
    rows = conn.execute(text("""SELECT * FROM agent_tasks WHERE prompt_id = :p AND prompt_version = :v AND canary = 0
                                AND result_json IS NOT NULL ORDER BY created_ms DESC LIMIT :n"""),
                        {"p": card, "v": version, "n": n})
    return [dict(r._mapping) for r in rows]


def live_call(engine: Engine, gateway: Gateway, *, card: str, version: str, effort: str, digest_text: str,
              task_like: Mapping[str, Any], tools_engine: Engine | None = None) -> GatewayResult:
    """One canary = 1 call through the production gateway, with the released prompt for (card, version)."""
    with engine.connect() as c:
        prompt = c.execute(text("SELECT system_text, schema_json, model FROM prompts WHERE prompt_id = :p "
                                "AND version = :v"), {"p": card, "v": version}).first()
    if prompt is None:
        raise EvalError(f"{card} {version} is not released in the DB (python -m tools.prompt_release)")
    cd = cards.card(card)
    common = dict(task_id=task_like["task_id"], role=cd.role, prompt_id=card, prompt_version=version,
                  model=prompt.model, effort=effort, system_blocks=[{"type": "text", "text": prompt.system_text}],
                  messages=[{"role": "user", "content": [{"type": "text", "text": digest_text}]}],
                  schema=json.loads(prompt.schema_json), max_tokens=cd.max_tokens, priority=3, canary=1)
    ts = tools.toolset_for(tools_engine or engine, card, task_like) if cd.looping else None
    if ts:
        return gateway.complete_with_tools(**common, tools=ts[0], tool_impls=ts[1], max_tool_calls=cd.tool_cap)
    return gateway.complete_structured(**common)


def run_recorded(engine: Engine, card: str, *, version: str, effort: str | None, n: int, live: bool,
                 gateway: Gateway | None, budget: "Budget") -> list[dict]:
    eff = _effort(card, effort)
    lines = []
    with engine.connect() as c:
        rows = recorded_tasks(c, card, version, n)
    for task in rows:
        t0 = time.monotonic()
        brief = json.loads(task["brief_json"] or "{}")
        digest_text = brief.get("digest", "")
        fixture = f"task:{task['task_id']}"
        cost = 0.0
        if live:
            if budget.spent_out():
                lines.append(_line(card, version, eff, fixture, None, f"skipped: --max-usd {budget.max_usd} reached"))
                continue
            task = {**task, "task_id": db.new_id("EV"), "canary": 1}
            res = live_call(engine, gateway, card=card, version=version, effort=eff, digest_text=digest_text,
                            task_like=task)
            cost = budget.add(res.cost_usd)
            if res.status != "ok" or res.output is None:
                lines.append(_line(card, version, eff, fixture, False, f"gateway:{res.status}", cost_usd=cost,
                                   latency_ms=_ms(t0), stop_reason=res.stop_reason))
                continue
            output = res.output
        else:
            output = json.loads(task["result_json"])
        with engine.connect() as c:
            layer, detail = router_check(c, card, version, output, digest_text, task, tick=int(task["built_at_tick"]))
            c.rollback()
        lines.append(_line(card, version, eff, fixture, layer is None, layer, cost_usd=cost, latency_ms=_ms(t0),
                           check=detail))
    if not rows:
        lines.append(_line(card, version, eff, "recorded", None, f"no recorded {card} {version} tasks with a result"))
    return lines


# ---- synthetic set ---------------------------------------------------------------------------------

def _seed_f1(c: Connection, version: str) -> None:
    from ground_segment.twin.params import DEFAULT_ASCENT_PARAMS, program_hash, render_source
    from tools import prompt_release as rel
    rel.sync_from_repo(c, company=os.environ.get("COMPANY_NAME") or FIXTURE_COMPANY)
    rel.activate(c, "engineer.flight", version)
    src = render_source(DEFAULT_ASCENT_PARAMS)
    _insert_program(c, program_hash(src), dict(DEFAULT_ASCENT_PARAMS), src, F1_ENVELOPE)
    db.advance_cursor(c, 0, 5120, 950)
    f = F1_FLIGHT
    c.execute(text("""INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, peak_q_pa,
                      payload_json) VALUES (:flight_id, :tick, :assembly_id, :phase, :outcome, :diagnostic, :peak_q_pa,
                      '{}')"""), f)


def _f1_goldens(c: Connection, output: dict, base_params: dict) -> list[str]:
    """research/14 §8 F1 LLM acceptance (live only)."""
    bad = []
    changed = {k for k, v in output["params"].items() if base_params.get(k) != v}
    if changed - F1_ALLOWED_CHANGES:
        bad.append(f"changes {sorted(changed - F1_ALLOWED_CHANGES)}")
    if f"flight:{F1_FLIGHT['flight_id']}" not in output.get("cited_refs", []):
        bad.append("does not cite flight:flt-0007")
    runs = {r.run_id: json.loads(r.summary_json).get("summary") or {}
            for r in c.execute(text("SELECT run_id, summary_json FROM twin_runs WHERE run_id IN (:a, :b)"),
                               {"a": output["red_run_id"], "b": output["green_run_id"]})}
    red, green = runs.get(output["red_run_id"], {}), runs.get(output["green_run_id"], {})
    if not (red.get("peak_q_pa") or 0) > 54000.0:
        bad.append("red run does not reproduce peak Q > 54 kPa")
    if not (green.get("seeds_run") == 11 and green.get("seeds_passed") == 11
            and (green.get("peak_q_pa") or 1e12) <= F1_GREEN_PEAK_Q_MAX_PA):
        bad.append("green run is not 11/11 with peak Q <= 45.9 kPa")
    return bad


def eval_f1(main: Engine, *, version: str, effort: str | None, live: bool, gateway: Gateway | None,
            budget: "Budget") -> dict:
    """F1 on a fixture DB: the spawner's fe:flight task (golden 3), its digest and the exact request; live, the
    engineer.flight call (agent_calls in $DB_URL, canary = 1) graded by the router and the F1 acceptance goldens."""
    card, eff = "engineer.flight", _effort("engineer.flight", effort)
    t0 = time.monotonic()
    with fixture_engine() as fx:
        with fx.begin() as c:
            _seed_f1(c, version)
            Spawner().run_rules(c)
            row = c.execute(text("SELECT * FROM agent_tasks WHERE dedupe_key = 'fe:flight:flt-0007'")).first()
            if row is None or row.priority != 1:
                return _line(card, version, eff, "F1", False, "golden:spawn fe:flight:flt-0007 P1", latency_ms=_ms(t0))
            task = dict(row._mapping)
            digest_text = digest.build(c, task, tick=950, epoch=0)
            prompt = c.execute(text("SELECT system_text, schema_json, model FROM prompts WHERE prompt_id = :p "
                                    "AND version = :v"), {"p": card, "v": version}).one()
            base_params = json.loads(c.execute(text("SELECT params_json FROM programs LIMIT 1")).scalar())
        cd = cards.card(card)
        kw = build_request(cd, model=prompt.model, effort=eff, system_blocks=[{"type": "text", "text": prompt.system_text}],
                           messages=[{"role": "user", "content": [{"type": "text", "text": digest_text}]}],
                           schema=json.loads(prompt.schema_json), max_tokens=cd.max_tokens, previous_message_id=None,
                           tools=tools.definitions(card))
        wiring = []
        if "flight:flt-0007" not in digest_text:
            wiring.append("digest does not carry flight:flt-0007")
        if len(kw["tools"]) != 5 or kw.get("cache_control") != {"type": "ephemeral"}:
            wiring.append("request is not the looping shape (5 tools, top-level tail cache)")
        if kw["system"][-1].get("cache_control") != {"type": "ephemeral", "ttl": "1h"}:
            wiring.append("frozen prefix is not on the 1 h cache marker")
        if wiring or not live:
            return _line(card, version, eff, "F1", not wiring, "wiring" if wiring else None, latency_ms=_ms(t0),
                         problems=wiring, task_id=task["task_id"], digest_chars=len(digest_text))
        if budget.spent_out():
            return _line(card, version, eff, "F1", None, f"skipped: --max-usd {budget.max_usd} reached")
        with fx.begin() as c:
            c.execute(text("UPDATE agent_tasks SET canary = 1 WHERE task_id = :t"), {"t": task["task_id"]})
        task["canary"] = 1
        gw = Gateway(main, gateway._client)  # agent_calls and R9 on $DB_URL; tools and router on the fixture DB
        res = live_call(fx, gw, card=card, version=version, effort=eff, digest_text=digest_text, task_like=task)
        cost = budget.add(res.cost_usd)
        if res.status != "ok" or res.output is None:
            return _line(card, version, eff, "F1", False, f"gateway:{res.status}", cost_usd=cost, latency_ms=_ms(t0))
        with fx.connect() as c:
            layer, detail = router_check(c, card, version, res.output, digest_text, task, tick=950)
            goldens = [] if layer else _f1_goldens(c, res.output, base_params)
        failed = layer or ("golden:" + "; ".join(goldens) if goldens else None)
        return _line(card, version, eff, "F1", failed is None, failed, cost_usd=cost, latency_ms=_ms(t0),
                     check=detail, output=res.output)


def run_synthetic(engine: Engine, card: str, *, version: str, effort: str | None, live: bool,
                  gateway: Gateway | None, budget: "Budget") -> list[dict]:
    lines = []
    if card in ("engineer.flight", "all"):
        lines.append(eval_f1(engine, version=version if card != "all" else pa.load("engineer.flight").version,
                             effort=effort, live=live, gateway=gateway, budget=budget))
    if card in ("reviewer", "all"):
        v = version if card == "reviewer" else None
        lines.append(eval_c7_live(engine, gateway, version=v, effort=effort) if live
                     else eval_c7_recorded(engine, version=v, effort=effort))
    if not lines:
        lines.append(_line(card, version, _effort(card, effort), "synthetic", None,
                           f"no synthetic fixture for {card} yet (F1: engineer.flight, C7: reviewer)"))
    return lines


# ---- driver ----------------------------------------------------------------------------------------

class Budget:
    def __init__(self, max_usd: float):
        self.max_usd, self.spent = max_usd, 0.0

    def add(self, usd: float) -> float:
        self.spent += usd
        return usd

    def spent_out(self) -> bool:
        return self.spent >= self.max_usd


def run(args: argparse.Namespace, *, client=None) -> list[dict]:
    """Run one set. A live run needs a client: the real one comes from main(); tests pass a fake."""
    engine = db.make_engine(args.db_url or config.db_url())
    gateway = Gateway(engine, client) if args.live else None
    budget = Budget(args.max_usd)
    try:
        if args.fixtures == "canary":
            lines = run_canary(engine, args.card, version=args.version, effort=args.effort, live=args.live,
                               gateway=gateway)
        elif args.fixtures == "recorded":
            lines = run_recorded(engine, args.card, version=args.version, effort=args.effort, n=args.n,
                                 live=args.live, gateway=gateway, budget=budget)
        else:
            lines = run_synthetic(engine, args.card, version=args.version, effort=args.effort, live=args.live,
                                  gateway=gateway, budget=budget)
    finally:
        engine.dispose()
    out = Path(args.out or f"reports/{args.card}-{args.version}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        for ln in lines:
            f.write(json.dumps(ln, sort_keys=True, default=str) + "\n")
    return lines


def summary_table(lines: list[dict]) -> str:
    rows = ["| card | version | effort | fixture | pass | failed_check | cost_usd | latency_ms |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for ln in lines:
        p = {True: "pass", False: "FAIL", None: "n/a"}[ln["pass"]]
        rows.append(f"| {ln['card']} | {ln['version'] or ''} | {ln['effort'] or ''} | {ln['fixture']} | {p} | "
                    f"{ln['failed_check'] or ''} | {ln['cost_usd']:.4f} | {ln['latency_ms']} |")
    graded = [ln for ln in lines if ln["pass"] is not None]
    rows.append(f"\n{sum(ln['pass'] for ln in graded)}/{len(graded)} graded cases pass; "
                f"{len(lines) - len(graded)} not graded; ${sum(ln['cost_usd'] for ln in lines):.4f}")
    return "\n".join(rows)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m tools.swarm_eval", description=__doc__.split("\n")[0])
    ap.add_argument("--card", required=True, help="a prompt card, or 'all' (canary and synthetic sets)")
    ap.add_argument("--version", required=True, help="prompt version, e.g. v1")
    ap.add_argument("--effort", choices=("low", "medium", "high", "xhigh"), help="override the card's effort")
    ap.add_argument("--fixtures", required=True, choices=SETS)
    ap.add_argument("--live", action="store_true", help="real model calls (canary = 1); costs money")
    ap.add_argument("--max-usd", type=float, default=2.0, help="stop live calls past this spend (default 2.0)")
    ap.add_argument("--n", type=int, default=20, help="recorded set size (default 20)")
    ap.add_argument("--out", help="JSONL report (default reports/<card>-<version>.jsonl)")
    ap.add_argument("--db-url", help="default: $DB_URL")
    args = ap.parse_args(argv)
    if args.card != "all" and args.card not in cards.CARDS and args.card not in CANARY_CARD.values():
        ap.error(f"unknown card {args.card!r}")
    if args.fixtures != "canary" and args.card != "all" and args.card not in cards.CARDS:
        ap.error(f"{args.card!r} is not a Tier 1 prompt card")
    if args.card == "all" and args.fixtures == "recorded":
        ap.error("the recorded set needs one card")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.live and not os.environ.get("ANTHROPIC_API_KEY"):
        print("--live refused: ANTHROPIC_API_KEY is not set (live calls cost money; nothing was run)", file=sys.stderr)
        return 2
    client = None
    if args.live:
        import anthropic  # reads the key from the environment; never logged
        client = anthropic.Anthropic(max_retries=2, timeout=600.0)
    try:
        lines = run(args, client=client)
    except EvalError as e:
        print(f"swarm_eval: {e}", file=sys.stderr)
        return 2
    print(summary_table(lines))
    return 0 if all(ln["pass"] is not False for ln in lines) else 1


if __name__ == "__main__":
    sys.exit(main())
