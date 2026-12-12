"""Digest builder: the volatile user turn of every task (research/14 §2.1).

Sections are compact, keep ids on every line, and render citable evidence as refs
(metric:<key>, mission:<id>, lesson:<id>, flight:<id>) so the router's ref check can find them.
Built so far: strategist.directive with D-S1..D-S7 and D-S9..D-S12 plus D-L1 (D-S8 waits for the world
cache's macro snapshots) and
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


def _evenly(rows: list, k: int) -> list:
    if len(rows) <= k:
        return rows
    return [rows[round(i * (len(rows) - 1) / (k - 1))] for i in range(k)]


def _strategist(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    out = ["## NEV trend (D-S1)"]
    trend = conn.execute(text("""SELECT tick, nev_usd, cash_usd, debt_usd, off_earth_assets_usd FROM nev_samples
                                 WHERE tick >= :t ORDER BY tick"""), {"t": tick - 600}).all()
    if trend:
        out.append(f"metric:nev_usd {_num(trend[-1].nev_usd)} at tick {trend[-1].tick}")
        out += [f"metric:nev@{r.tick} {_num(r.nev_usd)} cash {_num(r.cash_usd)} debt {_num(r.debt_usd)} "
                f"off_earth {_num(r.off_earth_assets_usd)}" for r in _evenly(trend, 12)]
    else:
        out.append("no NEV samples yet")
    out.append("## telemetry (D-S2a)")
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
        # D-S2b: the same counters 30 ticks earlier; revenue per tick = difference / ticks
        b = conn.execute(text("""SELECT tick, orbital_compute_revenue_usd, beamed_power_revenue_usd FROM telemetry
                                 WHERE stream_epoch = :e AND tick <= :t ORDER BY tick DESC LIMIT 1"""),
                         {"e": epoch, "t": tick - 30}).first()
        if b is not None and t.tick > b.tick:
            span = t.tick - b.tick
            for name, now_v, then_v in (("compute", t.orbital_compute_revenue_usd, b.orbital_compute_revenue_usd),
                                        ("power", t.beamed_power_revenue_usd, b.beamed_power_revenue_usd)):
                if now_v is not None and then_v is not None:
                    out.append(f"metric:{name}_revenue_per_tick_usd {_num(round((now_v - then_v) / span, 2))} "
                               f"(ticks {b.tick}-{t.tick})")
    out.append("## live missions (D-S3)")
    placeholders = ", ".join(f":s{i}" for i in range(len(TERMINAL_STATES)))
    rows = conn.execute(text(f"""SELECT mission_id, workflow, state, state_since_tick, attempt, last_error
                                 FROM missions WHERE canary = 0 AND state NOT IN ({placeholders})
                                 ORDER BY created_ms"""),
                        {f"s{i}": s for i, s in enumerate(TERMINAL_STATES)}).all()
    out += [f"mission:{m.mission_id} {m.workflow} {m.state} since {m.state_since_tick} attempt {m.attempt} "
            f"last_error {m.last_error or '-'}" for m in rows] or ["none"]
    # D-S4 lists qualifying programs as well: the card and the PLANNED guard accept "released or qualifying".
    out.append("## flight programs, released or qualifying (D-S4)")
    out += [f"{r.program_hash} {r.status} {r.phase} {r.name} envelope {r.envelope_json}"
            for r in conn.execute(text("""SELECT program_hash, status, phase, name, envelope_json FROM programs
                                          WHERE status IN ('released', 'qualifying') AND mode = 'flight'
                                          ORDER BY CASE WHEN status = 'released' THEN 0 ELSE 1 END, created_ms DESC
                                          LIMIT 3"""))] or ["none"]
    # D-S4b: the kit's site program (its autonomy). Without it the Strategist read "no released site program"
    # and would not start a compute mission even after QP-6 released site-fdir-v4 live.
    out.append("## site programs, released or qualifying (D-S4b)")
    out += [f"{r.program_hash} {r.status} {r.phase} {r.name} envelope {r.envelope_json}"
            for r in conn.execute(text("""SELECT program_hash, status, phase, name, envelope_json FROM programs
                                          WHERE status IN ('released', 'qualifying') AND mode = 'site'
                                          ORDER BY CASE WHEN status = 'released' THEN 0 ELSE 1 END, created_ms DESC
                                          LIMIT 3"""))] or ["none"]
    out.append("## payback table, latest computation (D-S5)")
    from ground_segment.pricer import store
    from ground_segment.pricer.priorities import recommend
    forecasts = store.current_paybacks(conn, tick, int(db.policy_param(conn, "stale_data_ticks") or 10))
    out += [f"metric:payback:{r['option_key']} lane {r['lane']} capex {_num(r['capex_usd'])} revenue_per_tick "
            f"{_num(r['revenue_per_tick_usd'])} payback_ticks {_num(r['payback_ticks'])} macro@{r['market_tick']}"
            for r in forecasts[:12]] or ["no current market-backed scenarios"]
    out.append("Planning scenarios only. Use available cash. Credit and speculative buys are disabled. "
               "Power requires verified delivered MWh. At 2.5 seconds per tick, one minute is 24 ticks.")
    out += [f"{r['action']}. {r['why']}" for r in recommend(conn)]
    out.append("## policy params (D-S6)")
    out += [f"{p.param_name} {_num(p.param_value)} [{_num(p.min_value)}, {_num(p.max_value)}] set_by {p.set_by}"
            for p in conn.execute(text("SELECT param_name, param_value, min_value, max_value, set_by "
                                       "FROM policy_params ORDER BY param_name"))]
    out.append("## swarm, last hour (D-S7)")
    out += [f"{r.role} {r.status} {r.n} tasks ${float(r.usd or 0):.2f}"
            for r in conn.execute(text("""SELECT role, status, count(*) AS n, sum(cost_usd) AS usd FROM agent_tasks
                                          WHERE created_ms > :m AND canary = 0 GROUP BY role, status
                                          ORDER BY role, status"""), {"m": at_ms - 3_600_000})] or ["none"]
    out.append("## pending approvals (D-S9a)")
    out += [f"{r.approval_id} {r.rule_id} {r.summary} deadline {r.deadline_tick}"
            for r in conn.execute(text("""SELECT approval_id, rule_id, summary, deadline_tick FROM approvals
                                          WHERE status = 'pending' ORDER BY requested_tick"""))] or ["none"]
    out.append("## policy blocks, last 300 ticks (D-S9b)")
    out += [f"{r.rule_id} {r.n}" for r in conn.execute(text(
        """SELECT rule_id, count(*) AS n FROM policy_blocks WHERE tick >= :t AND canary = 0
           GROUP BY rule_id ORDER BY rule_id"""), {"t": tick - 300})] or ["none"]
    out.append("## fleet (D-S10)")
    out += [f"{r.assembly_id} {r.label or ''} node {r.node_id or 'n/a'} link {r.link_tier} health {_num(r.health)} "
            f"({r.health_bucket or 'n/a'}) bus_temp_k {_num(r.bus_temp_k)} fault {r.has_fault} tick {r.tick}"
            for r in conn.execute(text("""SELECT a.assembly_id, a.label, a.node_id, a.link_tier, a.health,
                                          a.health_bucket, a.bus_temp_k, a.has_fault, a.tick
                                          FROM assembly_telemetry a
                                          JOIN (SELECT assembly_id, max(tick) AS mt FROM assembly_telemetry
                                                GROUP BY assembly_id) m
                                            ON a.assembly_id = m.assembly_id AND a.tick = m.mt
                                          ORDER BY a.assembly_id"""))] or ["none"]
    out.append("## NEV experiments (D-S11)")
    out += [f"{r.experiment_id} {r.verdict or 'open'} delta {_num(r.delta_usd)} ({r.action_ref}): {r.hypothesis}"
            for r in conn.execute(text("""SELECT experiment_id, hypothesis, action_ref, delta_usd, verdict
                                          FROM nev_experiments ORDER BY start_tick DESC LIMIT 6"""))] or ["none"]
    out += _graded_forecasts(conn)
    out += _lessons(conn, "strategist", at_ms)
    last = conn.execute(text("SELECT directive_id, clamp_notes_json FROM directives WHERE canary = 0 "
                             "ORDER BY tick DESC LIMIT 1")).first()
    if last is not None:
        out.append("## last directive clamps")
        out.append(f"{last.directive_id} {last.clamp_notes_json}")
    return out


def _graded_forecasts(conn: Connection, k: int = 8) -> list[str]:
    """D-S12: the Strategist's own directive forecasts as the grader scored them, newest first.

    Prediction ids (PR-n) are display refs and never enter agent input (research/13 §1), so each
    line names the directive instead.
    """
    out = ["## your graded forecasts (D-S12)"]
    counts = {r.status: (int(r.n), r.next_due) for r in conn.execute(text(
        """SELECT status, count(*) AS n, min(due_tick) AS next_due FROM predictions
           WHERE kind = 'directive_forecast' GROUP BY status"""))}
    if not counts:
        return out + ["none"]
    hit, miss, void = (counts.get(s, (0, None))[0] for s in ("hit", "miss", "void"))
    n_open, next_due = counts.get("open", (0, None))
    graded = hit + miss
    rate = f"hit rate {round(100 * hit / graded)}%" if graded else "no hit rate yet"
    summary = f"graded {graded}: {hit} hit, {miss} miss ({rate}, target about 80%); {void} void; {n_open} open"
    out.append(summary + (f", next due tick {next_due}" if n_open and next_due is not None else ""))
    for r in conn.execute(text(
            """SELECT subject_ref, metric, lo_value, hi_value, observed_value, observed_tick, status
               FROM predictions WHERE kind = 'directive_forecast' AND status IN ('hit', 'miss')
               ORDER BY graded_tick DESC, made_tick DESC LIMIT :k"""), {"k": k}):
        line = (f"{str(r.subject_ref).removeprefix('directive:')} {r.metric} band [{_num(r.lo_value)}, "
                f"{_num(r.hi_value)}] observed {_num(r.observed_value)} at tick {_num(r.observed_tick)}: {r.status}")
        if r.status == "miss" and r.observed_value is not None:
            obs, lo, hi = float(r.observed_value), float(r.lo_value), float(r.hi_value)
            line += f", below lo by {_num(lo - obs)}" if obs < lo else f", above hi by {_num(obs - hi)}"
        out.append(line)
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


def _narrator(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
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


def _program_for(conn: Connection, inputs: dict):
    """The program a flight task repairs: the one named in its inputs, else the newest released flight program
    (nothing links a flight to the program it flew yet)."""
    if inputs.get("program_hash"):
        row = conn.execute(text("SELECT program_hash, name, status, params_json, envelope_json, parent_hash "
                                "FROM programs WHERE program_hash = :h"), {"h": inputs["program_hash"]}).first()
        return row, ""
    row = conn.execute(text("SELECT program_hash, name, status, params_json, envelope_json, parent_hash FROM programs "
                            "WHERE mode = 'flight' AND status = 'released' ORDER BY created_ms DESC LIMIT 1")).first()
    return row, " (inferred: the newest released flight program; the flight's own program is not linked yet)"


def _engineer_flight(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    out = []
    if inputs.get("flight_id"):
        out.append("## failure (D-F1a)")
        f = conn.execute(text("""SELECT flight_id, tick, phase, outcome, diagnostic, peak_q_pa, peak_g_load,
                                 peak_heat_wm2, achieved_apoapsis_m, achieved_periapsis_m, flight_time_s
                                 FROM flight_logs WHERE flight_id = :f"""), {"f": inputs["flight_id"]}).first()
        out.append(f"flight:{f.flight_id} tick {f.tick} phase {f.phase} outcome {f.outcome} diagnostic "
                   f"\"{f.diagnostic}\" peak_q_pa {_num(f.peak_q_pa)} peak_g_load {_num(f.peak_g_load)} peak_heat_wm2 "
                   f"{_num(f.peak_heat_wm2)} apoapsis_m {_num(f.achieved_apoapsis_m)} periapsis_m "
                   f"{_num(f.achieved_periapsis_m)} flight_time_s {_num(f.flight_time_s)}" if f else "not found")
    quals = [e.split(":", 1)[1] for e in inputs.get("evidence") or [] if e.startswith("qual:")]
    if quals:
        out.append("## gate result (D-F1b)")
        for qid in quals:
            q = conn.execute(text("SELECT qual_id, gate, passed, metrics_json, run_ref FROM qual_results "
                                  "WHERE qual_id = :q"), {"q": qid}).first()
            out.append(f"qual:{q.qual_id} {q.gate} passed {q.passed} run {q.run_ref or '-'} metrics {q.metrics_json}"
                       if q else f"qual:{qid} not found")
    prog, note = _program_for(conn, inputs)
    out.append("## program under repair (D-F2)")
    if prog is None:
        out.append("none found")
        return out
    out.append(f"{prog.program_hash} {prog.status} {prog.name}{note}")
    out.append(f"params {prog.params_json}")
    out.append(f"envelope {prog.envelope_json} (twin_run takes payload_mass_t, destination_node, spaceport_id and "
               "launch_azimuth_deg from it)")
    out.append("## gate history (D-F3)")
    out += [f"qual:{r.qual_id} {r.gate} passed {r.passed} metrics {r.metrics_json}"
            for r in conn.execute(text("""SELECT qual_id, gate, passed, metrics_json FROM qual_results
                                          WHERE program_hash = :h ORDER BY created_ms DESC LIMIT 6"""),
                                  {"h": prog.program_hash})] or ["none"]
    out.append("## earlier patches on this program (D-F4)")
    out += [f"{r.patch_id} {r.status} params {r.params_json} hypothesis: {r.hypothesis}"
            for r in conn.execute(text("""SELECT patch_id, params_json, hypothesis, status FROM patches
                                          WHERE base_program_hash = :h ORDER BY created_ms DESC LIMIT 3"""),
                                  {"h": prog.program_hash})] or ["none"]
    out.append("## calibration in force (D-F5)")
    cal = conn.execute(text("""SELECT calibration_id, verdict, constants_json FROM twin_calibrations
                               WHERE verdict = 'locked' ORDER BY locked_ms DESC LIMIT 1""")).first()
    out.append(f"{cal.calibration_id} {cal.verdict} constants {cal.constants_json}" if cal
               else "none: the twin runs on its default constants")
    out += _lessons(conn, "engineer.flight", at_ms)
    return out


def _engineer_calibration(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    cid = inputs.get("calibration_id")
    r = conn.execute(text("""SELECT calibration_id, hitl_qual_ref, twin_run_id, diff_json, constants_json, verdict
                             FROM twin_calibrations WHERE calibration_id = :c"""), {"c": cid}).first()
    out = [f"## calibration ({cid})"]
    if r is None:
        return out + ["not found"]
    diff = json.loads(r.diff_json or "{}")
    out.append(f"{r.calibration_id} verdict {r.verdict} stand run {r.hitl_qual_ref} twin run twin:{r.twin_run_id}")
    out.append("violations:")
    out += [f"- {v}" for v in diff.get("violations") or []] or ["- none listed"]
    out.append(f"constants in the twin {r.constants_json}")
    if diff.get("constants"):
        out.append(f"constants read from the stand trace {db.dumps_json(diff['constants'])}")
    out += _lessons(conn, "engineer.flight", at_ms)
    return out


def _strategist_ruling(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    extra = set(inputs.get("extra_context") or [])
    sref = str(inputs.get("subject_ref") or "")
    out = [f"## subject ({sref or 'unknown'})"]
    if sref.startswith(("patch:", "site_patch:")):
        kind, pid = sref.split(":", 1)
        tbl = "patches" if kind == "patch" else "site_patches"
        p = conn.execute(text(f"SELECT patch_id, base_program_hash, new_program_hash, fix_round, status, hypothesis "
                              f"FROM {tbl} WHERE patch_id = :p"), {"p": pid}).first()
        if p:
            out.append(f"{sref} status {p.status} round {p.fix_round} base {p.base_program_hash} "
                       f"new {p.new_program_hash or 'none'} hypothesis: {p.hypothesis}")
        out.append("## review rounds")
        revs = conn.execute(text("""SELECT review_id, decision, rules_verdict, evidence_verdict, findings_json
                                      FROM reviews WHERE subject_kind = :k AND subject_id = :id AND canary = 0
                                      ORDER BY created_ms"""), {"k": kind, "id": pid}).all()
        out += [f"{r.review_id} {r.decision} rules={r.rules_verdict} evidence={r.evidence_verdict} "
                f"findings={r.findings_json}" for r in revs] or ["none"]
        if "all_round_transcript_summaries" in extra and p:
            ts = conn.execute(text(f"SELECT t.task_id, t.fix_round, t.status, t.cost_usd FROM {tbl} x "
                                   "JOIN agent_tasks t ON t.task_id = x.task_id "
                                   "WHERE x.base_program_hash = :b ORDER BY t.created_ms"),
                              {"b": p.base_program_hash}).all()
            out += ["## round task summaries"] + [
                f"{r.task_id} round {r.fix_round} status {r.status} cost ${float(r.cost_usd or 0):.2f}" for r in ts]
    out.append("## last released programs")
    out += [f"{r.mode} {r.program_hash} {r.name}" for r in conn.execute(text(
        "SELECT mode, program_hash, name FROM programs WHERE status = 'released' ORDER BY created_ms DESC LIMIT 4"))] or ["none"]
    out.append("## payback table")
    limit = 30 if "payback_rows_all" in extra else 12
    rows = conn.execute(text("""SELECT lane, option_key, capex_usd, revenue_per_tick_usd, payback_ticks
                                FROM payback_rows WHERE tick = (SELECT max(tick) FROM payback_rows)
                                ORDER BY CASE WHEN payback_ticks IS NULL THEN 1 ELSE 0 END, payback_ticks
                                LIMIT :lim"""), {"lim": limit}).all()
    out += [f"metric:payback:{r.option_key} lane {r.lane} capex {_num(r.capex_usd)} revenue_per_tick "
            f"{_num(r.revenue_per_tick_usd)} payback_ticks {_num(r.payback_ticks)}" for r in rows] or ["none"]
    out += _lessons(conn, "strategist", at_ms)
    return out


def _engineer_site(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    extra = set(inputs.get("extra_context") or [])
    asm = inputs.get("assembly_id") or ""
    out = [f"## asset window (D-E1)"]
    if asm:
        span = 120 if "asset_history_120" in extra else 60
        rows = conn.execute(text("""SELECT tick, link_tier, shape, health, health_bucket, battery_kwh, power_ratio,
                                    bus_temp_k, has_fault FROM assembly_telemetry
                                    WHERE assembly_id = :a AND tick >= :since ORDER BY tick"""),
                            {"a": asm, "since": tick - span}).all()
        kept = [r for i, r in enumerate(rows) if i % 5 == 0 or r.has_fault or i == len(rows) - 1]
        out += [f"T{r.tick} {r.link_tier}/{r.shape} health {_num(r.health)} ({r.health_bucket or 'n/a'}) "
                f"batt {_num(r.battery_kwh)} pwr {_num(r.power_ratio)} bus_temp {_num(r.bus_temp_k)} fault {r.has_fault}"
                for r in kept] or ["none"]
        out.append("## fault events (D-E2)")
        ev_lim = 50 if "fault_events_all" in extra else 10
        evs = conn.execute(text("""SELECT tick, severity, category, message FROM events
                                   WHERE tick >= :since AND message LIKE :pat ORDER BY tick DESC LIMIT :lim"""),
                           {"since": tick - 120, "pat": f"%{asm}%", "lim": ev_lim}).all()
        out += [f"T{e.tick} {e.severity} {e.category}: {e.message}" for e in evs] or ["none"]
    else:
        out.append("none (qualification failure task)")
    ph = inputs.get("program_hash")
    if ph:
        prog = conn.execute(text("SELECT program_hash, name, status, params_json, envelope_json, source_text "
                                 "FROM programs WHERE program_hash = :h"), {"h": ph}).first()
    else:
        prog = conn.execute(text("SELECT program_hash, name, status, params_json, envelope_json, source_text "
                                 "FROM programs WHERE mode = 'site' AND status IN ('released', 'qualifying') "
                                 "ORDER BY CASE WHEN status = 'released' THEN 0 ELSE 1 END, created_ms DESC LIMIT 1")).first()
    out.append("## site program in force (D-E3)")
    if prog is None:
        out.append("none found")
        return out
    out.append(f"{prog.program_hash} {prog.status} {prog.name}")
    out.append(f"params {prog.params_json}")
    out.append(f"envelope {prog.envelope_json}")
    if inputs.get("allow_source_edit") == "true" and "program_source" in extra:
        out += ["## program source", prog.source_text]
    out.append("## autonomy-stand results (D-E4)")
    q_lim = 50 if "stand_results_all" in extra else 7
    qs = conn.execute(text("""SELECT qual_id, scenario, passed, metrics_json FROM qual_results
                              WHERE program_hash = :h AND mode = 'site' ORDER BY created_ms DESC LIMIT :lim"""),
                      {"h": prog.program_hash, "lim": q_lim}).all()
    out += [f"qual:{q.qual_id} scenario {q.scenario or '-'} passed {q.passed} metrics {q.metrics_json}" for q in qs] or ["none"]
    out += _lessons(conn, "engineer.site", at_ms)
    return out


def _reviewer(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    """Assembled from the subject and its cited refs only: never the author's transcript or concerns."""
    kind, sid = inputs.get("subject_kind"), inputs.get("subject_id")
    out: list[str] = []
    if kind in ("patch", "site_patch"):
        tbl = "patches" if kind == "patch" else "site_patches"
        extra_col = "expected_effect" if kind == "patch" else "change_kind, scenarios_json"
        p = conn.execute(text(f"""SELECT patch_id, task_id, base_program_hash, new_program_hash, params_json, hypothesis,
                                  {extra_col}, red_run_id, green_run_id, green_claims_json, fix_round
                                  FROM {tbl} WHERE patch_id = :p"""), {"p": sid}).first()
        if p is None:
            return [f"## subject {kind} (D-R1)", f"{sid} not found"]
        detail = (f"expected_effect: {p.expected_effect}" if kind == "patch"
                  else f"change_kind: {p.change_kind} · scenarios {p.scenarios_json}")
        out += [f"## subject {kind} (D-R1)",
                f"{p.patch_id} round {p.fix_round} base {p.base_program_hash} new {p.new_program_hash or 'pending'}",
                f"hypothesis: {p.hypothesis}", detail,
                f"red run twin:{p.red_run_id} · green run twin:{p.green_run_id} · green_claims {p.green_claims_json}"]
        author = conn.execute(text("SELECT brief_json, result_json FROM agent_tasks WHERE task_id = :t"),
                              {"t": p.task_id}).first()
        refs: list[str] = []
        if author is not None:
            refs += json.loads(author.brief_json or "{}").get("inputs", {}).get("evidence") or []
            refs += (json.loads(author.result_json or "{}") or {}).get("cited_refs") or []
        out.append("cited evidence: " + (" ".join(dict.fromkeys(refs)) or "none"))
        base = conn.execute(text("SELECT params_json, envelope_json FROM programs WHERE program_hash = :h"),
                            {"h": p.base_program_hash}).first()
        out.append("## base params and the change (D-R2)")
        new = json.loads(p.params_json)
        old = json.loads(base.params_json) if base else {}
        changed = [f"{k} {_num(old.get(k))} -> {_num(v)}" for k, v in new.items() if old.get(k) != v]
        out.append("changed: " + ("; ".join(changed) or "none"))
        out.append(f"base params {base.params_json if base else 'not found'}")
        out.append("## launch envelope")
        out.append(base.envelope_json if base else "not found")
        out.append("## compiled gates on the new hash (D-R3)")
        out += [f"qual:{r.qual_id} {r.gate} passed {r.passed} run {r.run_ref or '-'} metrics {r.metrics_json}"
                for r in conn.execute(text("""SELECT qual_id, gate, passed, metrics_json, run_ref FROM qual_results
                                              WHERE program_hash = :h AND gate IN ('G0', 'G1', 'G2')
                                              ORDER BY created_ms"""), {"h": p.new_program_hash or ""})] or ["none yet"]
        out += ["## cited twin runs (D-R4)"] + _twin_runs(conn, [p.red_run_id, p.green_run_id])
    elif kind == "program":
        g = conn.execute(text("SELECT program_hash, name, status, params_json, envelope_json FROM programs "
                              "WHERE program_hash = :h"), {"h": sid}).first()
        out += ["## subject program (D-R1)", f"{sid} {g.status} {g.name} params {g.params_json}" if g else f"{sid} not found",
                "## launch envelope", g.envelope_json if g else "not found", "## its gates (D-R3)"]
        rows = conn.execute(text("""SELECT qual_id, gate, passed, metrics_json, run_ref FROM qual_results
                                    WHERE program_hash = :h AND gate IN ('G0', 'G1', 'G2') ORDER BY created_ms"""),
                            {"h": sid}).all()
        out += [f"qual:{r.qual_id} {r.gate} passed {r.passed} run {r.run_ref or '-'} metrics {r.metrics_json}"
                for r in rows] or ["none"]
        runs = [r.run_ref.split(":", 1)[-1] for r in rows if r.run_ref]
        out += ["## cited twin runs (D-R4)"] + (_twin_runs(conn, runs) if runs else ["none"])
    elif kind == "calibration":
        cp = conn.execute(text("""SELECT proposal_id, calibration_id, suspects_json, constants_json, green_replay_run_id,
                                  code_defect_suspected, code_defect_note FROM calibration_proposals
                                  WHERE proposal_id = :p"""), {"p": sid}).first()
        out += ["## subject calibration proposal (D-R1)",
                f"{cp.proposal_id} for {cp.calibration_id} suspects {cp.suspects_json} constants {cp.constants_json} "
                f"replay twin:{cp.green_replay_run_id} code_defect {cp.code_defect_suspected} {cp.code_defect_note}"
                if cp else f"{sid} not found"]
        if cp:
            out += _engineer_calibration(conn, tick, epoch, at_ms, {"calibration_id": cp.calibration_id})
            out += ["## cited twin runs (D-R4)"] + _twin_runs(conn, [cp.green_replay_run_id])
    elif kind == "directive":
        d = conn.execute(text("SELECT directive_id, directive_json, clamp_notes_json FROM directives "
                              "WHERE directive_id = :d"), {"d": sid}).first()
        out += ["## subject directive (D-R1)", f"{d.directive_id} {d.directive_json}" if d else f"{sid} not found",
                f"clamps {d.clamp_notes_json}" if d else ""]
        out.append("## policy params")
        out += [f"{r.param_name} {_num(r.param_value)} [{_num(r.min_value)}, {_num(r.max_value)}]"
                for r in conn.execute(text("SELECT param_name, param_value, min_value, max_value FROM policy_params "
                                           "ORDER BY param_name"))]
    elif kind == "candidate":
        cand = conn.execute(text("""SELECT candidate_id, fanout_id, slice_id, task_id, spec_json, predicted_json,
                                    twin_run_id, robustness, rank_in_fanout, status FROM candidates
                                    WHERE candidate_id = :c"""), {"c": sid}).first()
        out += ["## subject candidate (D-R1)",
                f"{cand.candidate_id} fanout {cand.fanout_id} slice {cand.slice_id} rank {cand.rank_in_fanout} "
                f"robustness {_num(cand.robustness)} spec {cand.spec_json} predicted {cand.predicted_json}"
                if cand else f"{sid} not found"]
        if cand and cand.twin_run_id:
            out += ["## cited twin runs (D-R4)"] + _twin_runs(conn, [cand.twin_run_id])
    elif kind == "bid":
        b = conn.execute(text("SELECT bid_id, rfp_id, votes_json, median_ask_usd, floor_usd, final_ask_usd, status "
                              "FROM bids WHERE bid_id = :b"), {"b": sid}).first()
        out += ["## subject bid (D-R1)",
                f"{b.bid_id} rfp {b.rfp_id} floor {_num(b.floor_usd)} median {_num(b.median_ask_usd)} "
                f"final {_num(b.final_ask_usd)} status {b.status}" if b else f"{sid} not found"]
    else:
        out.append(f"## subject {kind} {sid}: no digest blueprint yet")
    out += _lessons(conn, "reviewer", at_ms)
    return out


def _design_bureau_worker(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    out = [f"## slice ({inputs.get('slice_id', 'n/a')})", f"objective: {inputs.get('objective', '')}"]
    ph = inputs.get("program_hash")
    if ph:
        prog = conn.execute(text("SELECT program_hash, params_json, envelope_json FROM programs WHERE program_hash = :h"),
                            {"h": ph}).first()
    else:
        prog = conn.execute(text("SELECT program_hash, params_json, envelope_json FROM programs WHERE mode = 'flight' "
                                 "AND status = 'released' ORDER BY created_ms DESC LIMIT 1")).first()
    out.append("## baseline program (D-B1)")
    if prog:
        out.append(f"{prog.program_hash} params {prog.params_json} envelope {prog.envelope_json}")
        sweep = conn.execute(text("""SELECT run_id, pass_count, run_count, summary_json FROM twin_runs
                                     WHERE program_hash = :h AND kind = 'flight_sweep' ORDER BY created_ms DESC LIMIT 1"""),
                             {"h": prog.program_hash}).first()
        out.append("## baseline sweep (D-B2)")
        out.append(f"twin:{sweep.run_id} {sweep.pass_count}/{sweep.run_count} {sweep.summary_json}"
                   if sweep else "none")
    else:
        out.append("none")
    out.append("## calibration in force (D-F5)")
    cal = conn.execute(text("SELECT calibration_id, verdict, constants_json FROM twin_calibrations "
                            "WHERE verdict = 'locked' ORDER BY locked_ms DESC LIMIT 1")).first()
    out.append(f"{cal.calibration_id} {cal.constants_json}" if cal else "default constants")
    return out


def _deals_pricer_bid(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    rid = inputs.get("rfp_id") or ""
    r = conn.execute(text("SELECT rfp_id, ceiling_usd, bid_deadline_tick, status, bid_count, my_bid_usd, payload_json "
                          "FROM rfps WHERE rfp_id = :r"), {"r": rid}).first()
    out = ["## RFP (D-D1)"]
    if r is None:
        out.append(f"{rid} not found")
    else:
        out.append(f"{r.rfp_id} ceiling {_num(r.ceiling_usd)} deadline_tick {r.bid_deadline_tick} status {r.status} "
                   f"bid_count {r.bid_count or 0} my_bid {_num(r.my_bid_usd)}")
        out += ["<untrusted_counterparty_text>", str(r.payload_json or ""), "</untrusted_counterparty_text>"]
    out.append("## pricer floor (D-D2)")
    row = conn.execute(text("SELECT tick, capex_usd, inputs_json FROM payback_rows WHERE lane = 'e_rfp' "
                            "AND option_key = :k ORDER BY tick DESC LIMIT 1"), {"k": f"rfp:{rid}"}).first()
    if row is None:
        row = conn.execute(text("SELECT tick, capex_usd, inputs_json FROM payback_rows WHERE lane = 'e_rfp' "
                                "ORDER BY tick DESC LIMIT 1")).first()
    out.append(f"tick {row.tick} capex {_num(row.capex_usd)} inputs {row.inputs_json}" if row else "none")
    out.append("## capacity (D-S3, D-S4)")
    out += [f"{p.program_hash} {p.status} {p.envelope_json}" for p in conn.execute(text(
        "SELECT program_hash, status, envelope_json FROM programs WHERE mode = 'flight' "
        "AND status IN ('released', 'qualifying') ORDER BY created_ms DESC LIMIT 3"))] or ["no programs"]
    out += [f"mission:{m.mission_id} {m.state}" for m in conn.execute(text(
        "SELECT mission_id, state FROM missions WHERE workflow = 'launch_mission' AND canary = 0 "
        "ORDER BY created_ms DESC LIMIT 5"))] or ["no missions"]
    return out


def _deals_pricer_reply(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    did = inputs.get("dm_id") or ""
    dm = conn.execute(text("SELECT dm_id, tick, sender_id, topic, body_text FROM dm_inbox WHERE dm_id = :d"),
                      {"d": did}).first()
    out = ["## inbound DM (D-D3)"]
    if dm is None:
        out.append(f"{did} not found")
    else:
        out.append(f"dm_id {dm.dm_id} tick {dm.tick} sender_id {dm.sender_id} topic {dm.topic}")
        out += ["<untrusted_counterparty_text>", dm.body_text or "", "</untrusted_counterparty_text>"]
    out.append("## latest listings (D-D4)")
    snap = conn.execute(text("SELECT tick, payload_json FROM market_snapshots WHERE source = 'p2p_listings' "
                             "ORDER BY tick DESC LIMIT 1")).first()
    out.append(f"tick {snap.tick} {snap.payload_json[:2000]}" if snap else "none")
    out.append("## price bands (D-S6)")
    out += [f"{p.param_name} {_num(p.param_value)} [{_num(p.min_value)}, {_num(p.max_value)}]"
            for p in conn.execute(text("SELECT param_name, param_value, min_value, max_value FROM policy_params "
                                       "WHERE param_name LIKE 'band_%' ORDER BY param_name"))] or ["none"]
    return out


def _incident_analyst(conn: Connection, tick: int, epoch: int, at_ms: int, inputs: dict) -> list[str]:
    out = []
    inc_tick = int(inputs.get("tick") or tick)
    out.append("## events around incident (D-I1)")
    out += [f"T{e.tick} {e.severity} {e.category}: {e.message}" for e in conn.execute(text(
        "SELECT tick, severity, category, message FROM events WHERE tick BETWEEN :lo AND :hi ORDER BY tick LIMIT 25"),
        {"lo": inc_tick - 30, "hi": inc_tick + 5})] or ["none"]
    if inputs.get("mission_id"):
        out.append("## mission transitions (D-I2)")
        out += [f"T{r.tick} mission:{r.mission_id} {r.from_state}->{r.to_state} ref {r.evidence_ref or '-'}"
                for r in conn.execute(text("SELECT mission_id, tick, from_state, to_state, evidence_ref "
                                           "FROM mission_events WHERE mission_id = :m ORDER BY event_seq"),
                                      {"m": inputs["mission_id"]})] or ["none"]
    if inputs.get("prediction_id"):
        out.append("## missed called shot (D-I3)")
        p = conn.execute(text("""SELECT prediction_id, kind, metric, subject_ref, lo_value, hi_value, point_value,
                                 basis_ref, observed_value, observed_ref, made_tick, observed_tick
                                 FROM predictions WHERE prediction_id = :p"""),
                         {"p": inputs["prediction_id"]}).first()
        if p:
            out.append(f"kind {p.kind} metric {p.metric} subject {p.subject_ref} band [{_num(p.lo_value)}, "
                       f"{_num(p.hi_value)}] observed {_num(p.observed_value)} made_tick {p.made_tick} "
                       f"observed_tick {p.observed_tick} basis {p.basis_ref} observed_ref {p.observed_ref}")
    if inputs.get("flight_id"):
        out += _engineer_flight(conn, tick, epoch, at_ms, {"flight_id": inputs["flight_id"]})[:3]
    elif inputs.get("assembly_id"):
        out += _engineer_site(conn, tick, epoch, at_ms, {"assembly_id": inputs["assembly_id"]})[:10]
    return out


def _twin_runs(conn: Connection, run_ids: list[str]) -> list[str]:
    out = []
    for rid in run_ids:
        r = conn.execute(text("SELECT run_id, kind, program_hash, passed, pass_count, run_count, seeds_json, "
                              "summary_json FROM twin_runs WHERE run_id = :r"), {"r": rid}).first()
        if r is None:
            out.append(f"twin:{rid} not found")
            continue
        summ = json.loads(r.summary_json).get("summary")
        out.append(f"twin:{r.run_id} {r.kind} program {r.program_hash} passed {r.passed} ({r.pass_count}/{r.run_count}) "
                   f"seeds {json.loads(r.seeds_json)} summary {db.dumps_json(summ)}")
    return out


BUILDERS = {"strategist.directive": _strategist, "strategist.ruling": _strategist_ruling,
            "narrator": _narrator, "engineer.flight": _engineer_flight, "engineer.site": _engineer_site,
            "engineer.calibration": _engineer_calibration, "reviewer": _reviewer,
            "design_bureau_worker": _design_bureau_worker, "deals_pricer.bid": _deals_pricer_bid,
            "deals_pricer.reply": _deals_pricer_reply, "incident_analyst": _incident_analyst}


def build(conn: Connection, task: Mapping[str, Any], *, tick: int, epoch: int, at_ms: int | None = None) -> str:
    t_ms = db.now_ms() if at_ms is None else at_ms
    inputs = json.loads(task["brief_json"] or "{}").get("inputs", {})
    unlocked = "true" if db.policy_param(conn, "tier2_unlocked") else "false"
    head = (f'<digest built_at_tick="{tick}" task_id="{task["task_id"]}" role="{task["role"]}" '
            f'mode="{task["mode"] or ""}" tier2_unlocked="{unlocked}" prompt_version="{task["prompt_version"]}">')
    builder = BUILDERS.get(task["prompt_id"])
    if builder is not None:
        body = builder(conn, tick, epoch, t_ms, inputs)
    else:
        body = ["## inputs", db.dumps_json({k: v for k, v in inputs.items() if k not in ("task", "findings")})]
    if inputs.get("findings"):
        body += [f'<findings round="{int(task["fix_round"]) - 1}">', inputs["findings"], "</findings>"]
    task_line = inputs.get("task") or ""
    return "\n".join([head, *body, "</digest>", "<task>", task_line, "</task>"])
