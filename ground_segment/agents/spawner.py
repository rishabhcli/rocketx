"""The spawner: the only code that inserts agent_tasks (research/13 §3.5, research/14 §3.0).

- request(): idempotent on dedupe_key (INSERT ... ON CONFLICT (dedupe_key) DO NOTHING). The router
  calls it in-process for follow-up work; the rule table below calls it once a second.
- free_slots(): the R10 concurrency caps (global 8; per role) that workers check before leasing.
- sweep_expired(): the research/13 §3.2 lease-expiry statements, run every 5 s.

Rules still to add once their inputs are defined: first orbit, new asset OPERATING, compute price
move > 10% in 300 ticks and mission blocked > 60 ticks (strategist events; research/14 §3.0).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db

from . import cards

TIER2_PROMPT_ROLES = {"design_bureau_worker": "design_bureau_worker", "deals_pricer.bid": "deals_pricer",
                      "deals_pricer.reply": "deals_pricer", "incident_analyst": "incident_analyst"}
NARRATOR_DAY_STOP_USD = 300.0  # R9 day total (research/13 §8.1; research/04 §5.2)
DEALS_DAY_STOP_USD = 400.0     # R9 day total for Deals (research/13 §8.1)
DEFAULT_TICK_MS = 1000         # research/14 §3.0 assumes 1 tick/s; the live server measured 2500 ms


class TickClock:
    """The server's tick period, measured from the ingest cursor the spawner already reads every second.

    The agents process never holds the Space Race token, so it cannot ask the server. research/14 §3.0 turns
    seconds into ticks (cadence_ticks = strategist_cadence_s x ticks/s); with 2.5 s ticks, 90 ticks would be
    225 s. Seen on Azure: after a restart ingest backfills old ticks a few per second and catches up in jumps,
    and any estimate that drifts moves the cadence buckets, so each bucket change spawns another task. Hence:
    - only the moments the tick advances are kept; steps longer than 10 s (pauses) are dropped;
    - a trimmed mean: steps whose ms per tick is far from the median (backfill, catch-up) are dropped;
    - 60 s of kept steps before leaving research/14's 1 tick/s;
    - a latch: the period changes only when a new estimate differs by more than 15% (a real speed change).
    """
    WINDOW_MS = 300_000
    MIN_SPAN_MS = 60_000
    MAX_STEP_MS = 10_000
    TRIM_LOW, TRIM_HIGH = 0.4, 2.5
    RELATCH = 0.15

    def __init__(self) -> None:
        self._changes: list[tuple[int, int]] = []
        self._latched: int | None = None

    def observe(self, at_ms: int, tick: int) -> None:
        if not self._changes or tick != self._changes[-1][1]:
            self._changes.append((at_ms, tick))
        self._changes = [c for c in self._changes if c[0] >= at_ms - self.WINDOW_MS]

    def _estimate(self) -> float | None:
        steps = [(m1 - m0, t1 - t0) for (m0, t0), (m1, t1) in zip(self._changes, self._changes[1:])
                 if t1 > t0 and m1 - m0 <= self.MAX_STEP_MS]
        if not steps:
            return None
        ratios = sorted(dm / dt for dm, dt in steps)
        med = ratios[len(ratios) // 2]
        kept = [(dm, dt) for dm, dt in steps if self.TRIM_LOW * med <= dm / dt <= self.TRIM_HIGH * med]
        span = sum(dm for dm, _ in kept)
        return span / sum(dt for _, dt in kept) if span >= self.MIN_SPAN_MS else None

    def tick_ms(self) -> int:
        est = self._estimate()
        if est is not None and (self._latched is None or abs(est - self._latched) > self.RELATCH * self._latched):
            self._latched = max(100, int(round(est / 100.0)) * 100)
        return self._latched or DEFAULT_TICK_MS

    def ticks_for_seconds(self, seconds: float) -> int:
        return max(1, int(round(seconds * 1000.0 / self.tick_ms())))


INSERT_TASK = text("""
INSERT INTO agent_tasks (task_id, role, mode, kind, priority, dedupe_key, parent_task_id, mission_id, brief_json,
                         prompt_id, prompt_version, model, effort, fix_round, built_at_tick, deadline_tick, status,
                         attempts, canary, created_ms)
VALUES (:task_id, :role, :mode, :kind, :priority, :dedupe_key, :parent_task_id, :mission_id, :brief_json,
        :prompt_id, :prompt_version, :model, :effort, :fix_round, :built_at_tick, :deadline_tick, 'queued',
        0, :canary, :created_ms)
ON CONFLICT (dedupe_key) DO NOTHING
""")


def _log(event: str, **kw) -> None:
    print(json.dumps({"process": "agents", "component": "spawner", "event": event, **kw}), file=sys.stderr)


def current_tick(conn: Connection) -> tuple[int, int] | None:
    """(stream_epoch, last_tick) from the ingestor's cursor, or None before the stream starts."""
    row = conn.execute(text("SELECT stream_epoch, last_tick FROM stream_cursor WHERE id = 1")).first()
    return (int(row[0]), int(row[1])) if row else None


def active_prompt(conn: Connection, prompt_id: str) -> dict | None:
    row = conn.execute(text("SELECT version, model, effort, system_text, schema_json FROM prompts "
                            "WHERE prompt_id = :p AND active = 1 ORDER BY created_ms DESC LIMIT 1"),
                       {"p": prompt_id}).first()
    return dict(row._mapping) if row else None


def hour_spend_usd(conn: Connection, at_ms: int) -> float:
    v = conn.execute(text("SELECT sum(cost_usd) FROM agent_calls WHERE created_ms > :t"),
                     {"t": at_ms - 3_600_000}).scalar()
    return float(v or 0.0)


def day_spend_usd(conn: Connection, at_ms: int) -> float:
    day0 = datetime.fromtimestamp(at_ms / 1000, tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    v = conn.execute(text("SELECT sum(cost_usd) FROM agent_calls WHERE created_ms >= :d"),
                     {"d": int(day0.timestamp() * 1000)}).scalar()
    return float(v or 0.0)


class Spawner:
    def __init__(self) -> None:
        self._warned: set[str] = set()  # log a missing prompt once per card, not every second
        self.clock = TickClock()

    def request(self, conn: Connection, prompt_id: str, dedupe_key: str, inputs: dict,
                priority: int | None = None, deadline_tick: int | None = None, *, tick: int,
                parent_task_id: str | None = None, mission_id: str | None = None, fix_round: int = 1,
                canary: int = 0, at_ms: int | None = None) -> str | None:
        """Insert one queued task. Returns its task_id, or None for a repeated key or a refused card."""
        t_ms = db.now_ms() if at_ms is None else at_ms
        if prompt_id in TIER2_PROMPT_ROLES:
            if not db.policy_param(conn, "tier2_unlocked"):
                self._block(conn, "R10", tick, dedupe_key, canary, t_ms,
                            {"reason": "tier2_locked", "prompt_id": prompt_id})
                return None
        card = cards.card(prompt_id)
        prompt = active_prompt(conn, prompt_id)
        if prompt is None:
            if prompt_id not in self._warned:
                self._warned.add(prompt_id)
                _log("no_active_prompt", prompt_id=prompt_id, dedupe_key=dedupe_key)
            return None
        task_id = db.new_id("AT", t_ms)
        res = conn.execute(INSERT_TASK, {
            "task_id": task_id, "role": card.role, "mode": card.mode, "kind": card.kind,
            "priority": card.default_priority if priority is None else priority,
            "dedupe_key": dedupe_key, "parent_task_id": parent_task_id, "mission_id": mission_id,
            "brief_json": db.dumps_json({"inputs": inputs}), "prompt_id": prompt_id,
            "prompt_version": prompt["version"], "model": prompt["model"], "effort": card.effort,
            "fix_round": fix_round, "built_at_tick": tick,
            "deadline_tick": tick + card.deadline_ticks if deadline_tick is None else deadline_tick,
            "canary": canary, "created_ms": t_ms})
        if res.rowcount != 1:
            return None
        _log("spawned", task_id=task_id, prompt_id=prompt_id, dedupe_key=dedupe_key)
        return task_id

    def _block(self, conn: Connection, rule_id: str, tick: int, dedupe_key: str, canary: int, at_ms: int,
               detail: dict) -> None:
        conn.execute(text("""INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, source_role,
                             canary, detail_json, created_ms)
                             VALUES (:b, :tick, :r, 'spawn', :ref, 'spawner', :canary, :d, :ms)"""),
                     {"b": db.new_id("PB", at_ms), "tick": tick, "r": rule_id, "ref": f"spawn:{dedupe_key}",
                      "canary": canary, "d": db.dumps_json(detail), "ms": at_ms})

    # ---- R10 and the lease-expiry sweep -------------------------------------------------------

    def free_slots(self, conn: Connection) -> dict[str, int]:
        leased = {r[0]: int(r[1]) for r in conn.execute(
            text("SELECT role, count(*) FROM agent_tasks WHERE status = 'leased' GROUP BY role"))}
        global_free = max(0, cards.GLOBAL_CONCURRENCY - sum(leased.values()))
        return {role: max(0, min(cap - leased.get(role, 0), global_free))
                for role, cap in cards.ROLE_CONCURRENCY.items()}

    def sweep_expired(self, conn: Connection, at_ms: int | None = None) -> tuple[int, int]:
        t = db.now_ms() if at_ms is None else at_ms
        requeued = conn.execute(text("""
            UPDATE agent_tasks
            SET status = 'queued', lease_holder = NULL, lease_expires_ms = NULL
            WHERE status = 'leased' AND lease_expires_ms < :now_ms AND attempts < 3"""), {"now_ms": t}).rowcount
        failed = conn.execute(text("""
            UPDATE agent_tasks
            SET status = 'failed', finished_ms = :now_ms
            WHERE status = 'leased' AND lease_expires_ms < :now_ms AND attempts >= 3"""), {"now_ms": t}).rowcount
        return requeued, failed

    def expire_stale(self, conn: Connection, *, tick: int, at_ms: int | None = None) -> int:
        """Queued tasks past their deadline are never leased (research/13 §3.2); mark them expired."""
        return conn.execute(text("""
            UPDATE agent_tasks SET status = 'expired', finished_ms = :now_ms
            WHERE status = 'queued' AND deadline_tick IS NOT NULL AND deadline_tick < :tick"""),
            {"now_ms": db.now_ms() if at_ms is None else at_ms, "tick": tick}).rowcount

    # ---- load shedding (research/12 §2 rule 6, research/14 §3.0) -------------------------------

    def shedding_state(self, conn: Connection, at_ms: int) -> dict:
        """Never sheds P0. Sheds in order: P3 (narrator), Tier 2 fan-out width, Deals votes 3->1, Strategist cadence x2."""
        soft = db.policy_param(conn, "llm_usd_per_hour_soft")
        hour = hour_spend_usd(conn, at_ms)
        leased = int(conn.execute(text("SELECT count(*) FROM agent_tasks WHERE status = 'leased'")).scalar() or 0)
        over_soft = soft is not None and hour >= float(soft)
        busy = leased >= max(1, cards.GLOBAL_CONCURRENCY - 1)
        if not over_soft and not busy:
            return {"shed_p3": False, "fanout_divisor": 1, "deals_votes": 3, "cadence_mult": 1.0}
        return {
            "shed_p3": True,
            "fanout_divisor": 2,
            "deals_votes": 1,
            "cadence_mult": 2.0 if (over_soft or leased >= cards.GLOBAL_CONCURRENCY) else 1.0,
        }

    # ---- the rule table (research/14 §3.0), polled once a second -------------------------------

    def run_rules(self, conn: Connection, at_ms: int | None = None) -> list[str]:
        t_ms = db.now_ms() if at_ms is None else at_ms
        cur = current_tick(conn)
        if cur is None:
            return []
        epoch, tick = cur
        self.clock.observe(t_ms, tick)
        shed = self.shedding_state(conn, t_ms)
        self._current_shed = shed
        spawned: list[str] = []
        rules = [self._strategist_rules, self._engineer_rules, self._reviewer_rules, self._narrator_rule]
        if db.policy_param(conn, "tier2_unlocked"):
            rules.append(self._tier2_rules)
        for rule in rules:
            for prompt_id, key, inputs, priority in rule(conn, epoch, tick, t_ms):
                tid = self.request(conn, prompt_id, key, inputs, priority, tick=tick, at_ms=t_ms)
                if tid:
                    spawned.append(tid)
        return spawned

    def _strategist_rules(self, conn, epoch, tick, t_ms):
        mult = getattr(self, "_current_shed", {}).get("cadence_mult", 1.0)
        cadence_ticks = self.clock.ticks_for_seconds(float(db.policy_param(conn, "strategist_cadence_s") or 90) * mult)
        yield ("strategist.directive", f"strat:t{tick // cadence_ticks}",
               {"trigger": "cadence", "task": f"Set the company directive for tick {tick}."}, 2)

        # Event: first orbit
        if conn.execute(text("SELECT 1 FROM flight_logs WHERE outcome = 'success' LIMIT 1")).first() or conn.execute(
                text("SELECT 1 FROM missions WHERE workflow = 'launch_mission' AND canary = 0 "
                     "AND state IN ('ARRIVED', 'COMPLETE', 'DEPLOYED', 'OPERATING') LIMIT 1")).first():
            yield ("strategist.directive", "strat:ev:first_orbit",
                   {"trigger": "first_orbit", "task": "First orbit achieved. Reassess company strategy and lane weights."}, 2)

        # Event: new asset OPERATING
        for m in conn.execute(text("SELECT mission_id, params_json FROM missions WHERE workflow = 'launch_mission' "
                                   "AND state = 'OPERATING' AND canary = 0 ORDER BY updated_ms")).all():
            params = json.loads(m.params_json or "{}")
            asm = params.get("kit_assembly_id") or params.get("vehicle_assembly_id") or m.mission_id
            yield ("strategist.directive", f"strat:ev:online:{asm}",
                   {"trigger": "asset_online", "assembly_id": asm, "mission_id": m.mission_id,
                    "task": f"Asset {asm} ({m.mission_id}) is OPERATING. Reassess growth and capacity."}, 2)

        # Event: compute export price moved > 10% in 300 ticks
        now_snap = conn.execute(text("SELECT payload_json FROM market_snapshots WHERE source = 'macro' "
                                     "AND tick <= :t ORDER BY tick DESC LIMIT 1"), {"t": tick}).first()
        old_snap = conn.execute(text("SELECT payload_json FROM market_snapshots WHERE source = 'macro' "
                                     "AND tick <= :t ORDER BY tick DESC LIMIT 1"), {"t": tick - 300}).first()
        if now_snap and old_snap:
            from ground_segment.pricer import prices
            p_now = prices.export_price(json.loads(now_snap.payload_json), "orbital_compute")
            p_old = prices.export_price(json.loads(old_snap.payload_json), "orbital_compute")
            if p_now is not None and p_old is not None and p_old > 0 and abs(p_now - p_old) / p_old > 0.10:
                pct = ((p_now - p_old) / p_old) * 100.0
                yield ("strategist.directive", f"strat:ev:price:{tick // 300}",
                       {"trigger": "price_move", "pct_change": round(pct, 1),
                        "task": f"Compute export price moved {pct:+.1f}% over 300 ticks (${p_old:.1f} -> ${p_now:.1f}). "
                                "Review lane weights."}, 2)

        # Event: mission blocked > 60 ticks
        for m in conn.execute(text("""
                SELECT mission_id, state, state_since_tick, last_error, directive_id FROM missions
                WHERE canary = 0 AND (:t - state_since_tick) > 60
                  AND state NOT IN ('RELEASED', 'REJECTED', 'PARKED', 'COMPLETE', 'OPERATING', 'FAILED', 'LOST',
                                    'OPERATIONAL', 'SETTLED', 'NO_BID', 'DEFAULTED', 'DECLINED')
                ORDER BY created_ms"""), {"t": tick}).all():
            has_block = bool(m.last_error) or conn.execute(
                text("SELECT 1 FROM policy_blocks WHERE canary = 0 AND (intent_ref = :mref OR intent_ref LIKE :mpfx) LIMIT 1"),
                {"mref": f"mission:{m.mission_id}", "mpfx": f"m:{m.mission_id}:%"}).first() is not None
            if has_block:
                yield ("strategist.directive", f"strat:ev:blocked:{m.mission_id}",
                       {"trigger": "mission_blocked", "mission_id": m.mission_id, "state": m.state,
                        "task": f"Mission {m.mission_id} has been blocked in {m.state} for {tick - m.state_since_tick} ticks "
                                f"({m.last_error or 'policy hold'}). Reassess or adjust directive."}, 2)

        last = conn.execute(text("SELECT tick, cash_usd, home_clearance FROM telemetry "
                                 "WHERE stream_epoch = :e AND tick <= :t ORDER BY tick DESC LIMIT 1"),
                            {"e": epoch, "t": tick}).first()
        if last is None:
            return
        floor = db.policy_param(conn, "reserve_floor_usd")
        if floor is not None and last.cash_usd < floor:
            yield ("strategist.directive", f"strat:ev:cash:{tick // 60}",
                   {"trigger": "cash_below_floor", "task": f"Cash ${last.cash_usd:,.0f} is under the reserve "
                    f"floor ${floor:,.0f}. Set a directive that protects the floor."}, 1)
        if last.home_clearance == "scrub":
            last_ok = conn.execute(text("SELECT max(tick) FROM telemetry WHERE stream_epoch = :e AND tick <= :t "
                                        "AND (home_clearance IS NULL OR home_clearance <> 'scrub')"),
                                   {"e": epoch, "t": tick}).scalar()
            start = conn.execute(text("SELECT min(tick) FROM telemetry WHERE stream_epoch = :e AND tick <= :t "
                                      "AND home_clearance = 'scrub' AND tick > :ok"),
                                 {"e": epoch, "t": tick, "ok": -1 if last_ok is None else last_ok}).scalar()
            if start is not None and tick - start > 60:
                yield ("strategist.directive", f"strat:ev:scrub:{tick // 60}",
                       {"trigger": "scrub", "task": f"Home weather has been scrub for {tick - start} ticks. "
                        "Set a directive for the hold."}, 2)

    def _engineer_rules(self, conn, epoch, tick, t_ms):
        fl = cards.card("engineer.flight")
        site = cards.card("engineer.site")
        for q in conn.execute(text("""
                SELECT qual_id, program_hash, gate, mode, scenario, created_tick FROM qual_results
                WHERE passed = 0 AND status = 'done' AND gate IN ('G0', 'G1', 'G2', 'G3') AND created_tick >= :since
                ORDER BY created_tick"""), {"since": tick - fl.deadline_ticks}):
            ref = f"qual:{q.qual_id}"
            if q.mode == "flight":
                yield ("engineer.flight", f"fe:{q.program_hash}:{q.gate}",
                       {"trigger": "gate_fail", "program_hash": q.program_hash, "gate": q.gate, "evidence": [ref],
                        "task": f"Program {q.program_hash} failed gate {q.gate} ({ref}). Produce a ParamPatch. "
                                "Fix round 1."}, None)
            elif q.created_tick >= tick - site.deadline_ticks:
                scen = q.scenario if q.gate == "G3" and q.scenario else q.gate
                yield ("engineer.site", f"se:q:{q.program_hash}:{scen}",
                       {"trigger": "site_gate_fail", "program_hash": q.program_hash, "gate": q.gate,
                        "scenario": q.scenario, "evidence": [ref],
                        "task": f"Site program {q.program_hash} failed {q.gate} {q.scenario or ''} ({ref}). "
                                "Produce a SitePatch. Fix round 1."}, None)
        for f in conn.execute(text("SELECT flight_id, outcome FROM flight_logs "
                                   "WHERE outcome <> 'success' AND tick >= :since ORDER BY tick"),
                              {"since": tick - fl.deadline_ticks}):
            yield ("engineer.flight", f"fe:flight:{f.flight_id}",
                   {"trigger": "flight_fail", "flight_id": f.flight_id, "evidence": [f"flight:{f.flight_id}"],
                    "task": f"Flight {f.flight_id} failed with outcome {f.outcome}. Produce a ParamPatch. "
                            "Fix round 1."}, 1)  # R13 blocks relaunch until a newer program releases (F1: P1)
        for cal in conn.execute(text("SELECT calibration_id, hitl_qual_ref FROM twin_calibrations "
                                     "WHERE verdict = 'out_of_tolerance' ORDER BY created_ms")):
            yield ("engineer.calibration", f"cal:{cal.calibration_id}",
                   {"trigger": "calibration_out_of_tolerance", "calibration_id": cal.calibration_id,
                    "evidence": [cal.hitl_qual_ref],
                    "task": f"Twin calibration {cal.calibration_id} is out of tolerance. Produce a "
                            "CalibrationDiagnosis."}, 1)
        for m in conn.execute(text("SELECT mission_id FROM missions WHERE workflow = 'asset_care' "
                                   "AND state = 'DEGRADED' AND canary = 0 ORDER BY created_ms")):
            asm = m.mission_id[len("AC-"):]
            yield ("engineer.site", f"se:{asm}:{tick // 60}",
                   {"trigger": "asset_degraded", "assembly_id": asm, "evidence": [f"mission:{m.mission_id}"],
                    "task": f"Asset {asm} is DEGRADED. Produce a SitePatch."}, 0)

    def _reviewer_rules(self, conn, epoch, tick, t_ms):
        for m in conn.execute(text("""
                SELECT m.mission_id, p.program_hash, p.patch_ref FROM missions m
                JOIN programs p ON m.subject_ref = 'program:' || p.program_hash
                WHERE m.workflow = 'qualify_program' AND m.state = 'SWEEP_OK' AND m.canary = 0
                ORDER BY m.created_ms""")):
            ref = m.patch_ref or ""
            base = {"trigger": "sweep_ok", "program_hash": m.program_hash, "evidence": [f"mission:{m.mission_id}"]}
            if ref.startswith("human:"):
                yield ("reviewer", f"rv:program:{m.program_hash}:1",
                       {**base, "subject_kind": "program", "subject_id": m.program_hash,
                        "task": f"Review program {m.program_hash}; it passed G0-G2."}, 2)
                continue
            for kind, table in (("patch", "patches"), ("site_patch", "site_patches")):
                p = conn.execute(text(f"SELECT x.patch_id, x.fix_round, t.priority FROM {table} x "
                                      "LEFT JOIN agent_tasks t ON t.task_id = x.task_id WHERE x.patch_id = :r"),
                                 {"r": ref}).first()
                if p:
                    yield ("reviewer", f"rv:{kind}:{p.patch_id}:{p.fix_round}",
                           {**base, "subject_kind": kind, "subject_id": p.patch_id,
                            "task": f"Review {kind} {p.patch_id} (round {p.fix_round}); it passed its gates."},
                           2 if p.priority is None else int(p.priority))
        for cp in conn.execute(text("SELECT proposal_id FROM calibration_proposals WHERE status = 'in_review' "
                                    "ORDER BY created_ms")):
            yield ("reviewer", f"rv:calibration:{cp.proposal_id}:1",
                   {"trigger": "calibration_replay_ok", "subject_kind": "calibration", "subject_id": cp.proposal_id,
                    "task": f"Review calibration proposal {cp.proposal_id}; its replay is within tolerance."}, 1)
        for d in conn.execute(text("SELECT directive_id FROM directives WHERE status = 'in_review' AND canary = 0 "
                                   "ORDER BY tick")):
            yield ("reviewer", f"rv:directive:{d.directive_id}:1",
                   {"trigger": "directive_review", "subject_kind": "directive", "subject_id": d.directive_id,
                    "task": f"Review directive {d.directive_id}; it requests capex or a mission over $1M."}, 2)

    def _narrator_rule(self, conn, epoch, tick, t_ms):
        if getattr(self, "_current_shed", {}).get("shed_p3"):
            return
        if active_prompt(conn, "narrator") is None:
            return
        if day_spend_usd(conn, t_ms) >= NARRATOR_DAY_STOP_USD:
            return
        # "every 60 s while enabled" (research/14 §3.0): 60 s of ticks at the measured rate
        yield ("narrator", f"nar:{tick // self.clock.ticks_for_seconds(60)}",
               {"trigger": "cadence", "task": "Write the caption."}, 3)

    def _tier2_rules(self, conn, epoch, tick, t_ms):
        shed = getattr(self, "_current_shed", {})
        # 1. Design Bureau fan-out from latest applied directive
        d = conn.execute(text("SELECT directive_id, directive_json FROM directives WHERE status = 'applied' "
                              "AND canary = 0 ORDER BY tick DESC LIMIT 1")).first()
        if d:
            fan = (json.loads(d.directive_json or "{}").get("design_fanout") or {})
            n_req = min(12, int(fan.get("n") or 0))
            n = max(1, n_req // shed.get("fanout_divisor", 1)) if n_req > 0 else 0
            axes = fan.get("axes") or ["default"]
            obj = fan.get("objective") or "robust ascent"
            for i in range(n):
                axis = axes[i % len(axes)]
                slice_id = f"{axis}-{i + 1}"
                yield ("design_bureau_worker", f"db:{d.directive_id}:{i}",
                       {"trigger": "design_fanout", "fanout_id": d.directive_id, "slice_id": slice_id,
                        "objective": obj,
                        "task": f"Explore slice {slice_id!r} for objective: {obj}."}, 2)

        # 2. Deals Pricer (respects R9 $400/day stop)
        if day_spend_usd(conn, t_ms) < DEALS_DAY_STOP_USD:
            votes = int(shed.get("deals_votes", 3))
            for r in conn.execute(text("SELECT rfp_id FROM rfps WHERE status = 'open' AND bid_deadline_tick > :t "
                                       "ORDER BY bid_deadline_tick"), {"t": tick}).all():
                if conn.execute(text("SELECT 1 FROM bids WHERE rfp_id = :r AND status <> 'voting' LIMIT 1"),
                                {"r": r.rfp_id}).first():
                    continue
                for v in range(1, votes + 1):
                    yield ("deals_pricer.bid", f"bid:{r.rfp_id}:v{v}",
                           {"trigger": "open_rfp", "rfp_id": r.rfp_id, "vote": v,
                            "task": f"Price sealed bid vote {v}/{votes} for {r.rfp_id}."}, 2)
            for dm in conn.execute(text("SELECT dm_id FROM dm_inbox WHERE tick >= :since ORDER BY tick"),
                                   {"since": tick - 60}).all():
                yield ("deals_pricer.reply", f"dm:{dm.dm_id}",
                       {"trigger": "inbound_dm", "dm_id": dm.dm_id,
                        "task": f"Draft a quarantined reply for inbound DM {dm.dm_id}."}, 2)

        # 3. Incident Analyst: Called Shots misses, flight failures, degraded/lost assets, real policy blocks
        for p in conn.execute(text("SELECT prediction_id, kind, observed_tick FROM predictions WHERE status = 'miss' "
                                   "ORDER BY graded_ms")).all():
            pri = 1 if (p.kind == "flight" or p.kind == "weather_go" or str(p.kind).startswith("hitl_")) else 2
            yield ("incident_analyst", f"ia:pred:{p.prediction_id}",
                   {"trigger": "prediction_miss", "prediction_id": p.prediction_id, "tick": p.observed_tick or tick,
                    "task": f"Explain why called shot {p.prediction_id} ({p.kind}) missed."}, pri)
        for f in conn.execute(text("SELECT flight_id, tick FROM flight_logs WHERE outcome <> 'success' "
                                   "AND tick >= :since ORDER BY tick"), {"since": tick - 180}).all():
            yield ("incident_analyst", f"ia:flight:{f.flight_id}",
                   {"trigger": "flight_incident", "flight_id": f.flight_id, "tick": f.tick,
                    "task": f"Postmortem for failed flight {f.flight_id}."}, 2)
        for m in conn.execute(text("SELECT mission_id, state_since_tick FROM missions WHERE workflow = 'asset_care' "
                                   "AND state IN ('DEGRADED', 'LOST') AND canary = 0")).all():
            asm = m.mission_id[len("AC-"):]
            yield ("incident_analyst", f"ia:asset:{asm}:{tick // 60}",
                   {"trigger": "asset_incident", "assembly_id": asm, "mission_id": m.mission_id,
                    "tick": m.state_since_tick or tick,
                    "task": f"Postmortem for degraded/lost asset {asm}."}, 2)
        for b in conn.execute(text("""SELECT block_id, tick, rule_id, intent_ref FROM policy_blocks
                                      WHERE canary = 0 AND rule_id NOT IN ('R0-dry', 'R10') AND tick >= :since
                                      ORDER BY created_ms"""), {"since": tick - 180}).all():
            yield ("incident_analyst", f"ia:block:{b.intent_ref}",
                   {"trigger": "policy_block", "block_id": b.block_id, "tick": b.tick,
                    "task": f"Explain why intent {b.intent_ref} was blocked by {b.rule_id}."}, 2)
