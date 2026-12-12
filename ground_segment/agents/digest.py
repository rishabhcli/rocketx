"""Digest builder: the volatile user turn of every task (research/14 §2.1).

Sections are compact, keep ids on every line, and render citable evidence as refs
(metric:<key>, mission:<id>, lesson:<id>, flight:<id>) so the router's ref check can find them.
Built so far: strategist.directive with D-S2a, D-S3, D-S6, D-L1 (research/10 §6 step 2 order) and
the narrator's D-N1..D-N4. Other cards render their spawner inputs until their blueprints land.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db

TERMINAL_STATES = ("RELEASED", "REJECTED", "PARKED", "COMPLETE", "OPERATING", "FAILED", "LOST", "OPERATIONAL",
                   "SETTLED", "NO_BID", "DEFAULTED", "DECLINED")


def _num(x: Any) -> str:
    if x is None:
        return "n/a"
    f = float(x)
    return str(int(f)) if f.is_integer() else f"{f:g}"


def _strategist(conn: Connection, tick: int, epoch: int, at_ms: int) -> list[str]:
    out = ["## telemetry (D-S2a)"]
    t = conn.execute(text("""SELECT tick, orbital_compute_revenue_usd, beamed_power_revenue_usd, cash_usd,
                             credit_debt_usd, home_clearance, home_next_clear_eta_ticks
                             FROM telemetry WHERE stream_epoch = :e AND tick <= :t ORDER BY tick DESC LIMIT 1"""),
                     {"e": epoch, "t": tick}).first()
    if t is None:
        out.append("no telemetry yet")
    else:
        out.append(f"tick {t.tick} · metric:cash_usd {_num(t.cash_usd)} · metric:credit_debt_usd "
                   f"{_num(t.credit_debt_usd)} · metric:orbital_compute_revenue_usd "
                   f"{_num(t.orbital_compute_revenue_usd)} · metric:beamed_power_revenue_usd "
                   f"{_num(t.beamed_power_revenue_usd)} · home_clearance {t.home_clearance or 'n/a'} · "
                   f"next_clear_eta_ticks {_num(t.home_next_clear_eta_ticks)}")
    out.append("## live missions (D-S3)")
    placeholders = ", ".join(f":s{i}" for i in range(len(TERMINAL_STATES)))
    rows = conn.execute(text(f"""SELECT mission_id, workflow, state, state_since_tick, attempt, last_error
                                 FROM missions WHERE canary = 0 AND state NOT IN ({placeholders})
                                 ORDER BY created_ms"""),
                        {f"s{i}": s for i, s in enumerate(TERMINAL_STATES)}).all()
    out += [f"mission:{m.mission_id} {m.workflow} {m.state} since {m.state_since_tick} attempt {m.attempt} "
            f"last_error {m.last_error or '-'}" for m in rows] or ["none"]
    out.append("## policy params (D-S6)")
    out += [f"{p.param_name} {_num(p.param_value)} [{_num(p.min_value)}, {_num(p.max_value)}] set_by {p.set_by}"
            for p in conn.execute(text("SELECT param_name, param_value, min_value, max_value, set_by "
                                       "FROM policy_params ORDER BY param_name"))]
    out += _lessons(conn, "strategist", at_ms)
    last = conn.execute(text("SELECT directive_id, clamp_notes_json FROM directives WHERE canary = 0 "
                             "ORDER BY tick DESC LIMIT 1")).first()
    if last is not None:
        out.append("## last directive clamps")
        out.append(f"{last.directive_id} {last.clamp_notes_json}")
    return out


def _lessons(conn: Connection, applies_to: str, at_ms: int) -> list[str]:
    out = ["## lessons (D-L1)"]
    rows = conn.execute(text("""SELECT lesson_id, lesson_text, evidence_refs_json, confirmed_count, expires_ms
                                FROM lessons
                                WHERE status = 'active' AND expires_ms > :now_ms AND applies_to_json LIKE :applies_like
                                ORDER BY created_ms DESC LIMIT 10"""),
                        {"now_ms": at_ms, "applies_like": f'%"{applies_to}"%'}).all()
    out += [f"lesson:{r.lesson_id} {r.lesson_text} (confirmed {r.confirmed_count}; evidence "
            f"{' '.join(json.loads(r.evidence_refs_json))})" for r in rows] or ["none"]
    return out


def _narrator(conn: Connection, tick: int, epoch: int, at_ms: int) -> list[str]:
    out = ["## mission transitions (D-N1)"]
    out += [f"T{r.tick} mission:{r.mission_id} {r.from_state} -> {r.to_state}"
            + (f" evidence {r.evidence_ref}" if r.evidence_ref else "")
            for r in conn.execute(text("SELECT mission_id, tick, from_state, to_state, evidence_ref FROM mission_events "
                                       "WHERE tick >= :t ORDER BY tick DESC LIMIT 10"), {"t": tick - 60})] or ["none"]
    out.append("## events (D-N2)")
    out += [f"T{r.tick} {r.severity} {r.category}: {r.message}"
            for r in conn.execute(text("SELECT tick, severity, category, message FROM events WHERE tick >= :t "
                                       "ORDER BY tick DESC LIMIT 8"), {"t": tick - 60})] or ["none"]
    out.append("## flights (D-N3)")
    out += [f"flight:{r.flight_id} outcome {r.outcome} to {r.to_node or 'n/a'} periapsis_m "
            f"{_num(r.achieved_periapsis_m)} apoapsis_m {_num(r.achieved_apoapsis_m)}"
            for r in conn.execute(text("SELECT flight_id, outcome, to_node, achieved_periapsis_m, achieved_apoapsis_m "
                                       "FROM flight_logs WHERE tick >= :t"), {"t": tick - 60})] or ["none"]
    out.append("## NEV (D-N4)")
    out += [f"T{r.tick} metric:nev@{r.tick} {_num(r.nev_usd)}"
            for r in conn.execute(text("""SELECT tick, nev_usd FROM nev_samples
                                          WHERE tick = (SELECT max(tick) FROM nev_samples)
                                             OR tick = (SELECT max(tick) FROM nev_samples WHERE tick <= :t)
                                          ORDER BY tick DESC"""), {"t": tick - 60})] or ["none"]
    return out


BUILDERS = {"strategist.directive": _strategist, "narrator": _narrator}


def build(conn: Connection, task: Mapping[str, Any], *, tick: int, epoch: int, at_ms: int | None = None) -> str:
    t_ms = db.now_ms() if at_ms is None else at_ms
    inputs = json.loads(task["brief_json"] or "{}").get("inputs", {})
    unlocked = "true" if db.policy_param(conn, "tier2_unlocked") else "false"
    head = (f'<digest built_at_tick="{tick}" task_id="{task["task_id"]}" role="{task["role"]}" '
            f'mode="{task["mode"] or ""}" tier2_unlocked="{unlocked}" prompt_version="{task["prompt_version"]}">')
    builder = BUILDERS.get(task["prompt_id"])
    if builder is not None:
        body = builder(conn, tick, epoch, t_ms)
    else:
        body = ["## inputs", db.dumps_json({k: v for k, v in inputs.items() if k != "task"})]
    task_line = inputs.get("task") or ""
    return "\n".join([head, *body, "</digest>", "<task>", task_line, "</task>"])
