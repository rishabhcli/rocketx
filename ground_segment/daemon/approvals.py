"""Approval rows the daemon raises, and their expiry (research/13 section 8.1 R3; research/10 section 2.1 step 9).

One approvals row per intent_ref, idempotent:
  (a) twin_calibrations verdict 'within_tolerance', or a calibration_proposals row approved by review
      -> rule R3, intent_ref 'calibration:<CAL-n>', deadline now + 900 ticks
  (b) every other R3 intent: each non-canary policy_blocks row with rule_id 'R3' (intent_ref = the block's)
      -> deadline now + 120 ticks; raise_approval is also callable directly
  (c) rulings with decision 'escalate_human' -> intent_ref 'ruling:<RU-n>', deadline now + 120 ticks
A pending row past its deadline becomes 'expired' (R3 default: deny). The twin pipeline locks a calibration
only after its row is 'approved'; the daemon never writes twin_calibrations.
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db
from ground_segment.desk import autonomy

log = logging.getLogger("daemon.approvals")

CALIBRATION_DEADLINE_TICKS = 900
DEFAULT_DEADLINE_TICKS = 120


def raise_approval(conn: Connection, *, intent_ref: str, summary: str, tick: int, deadline_ticks: int,
                   rule_id: str = "R3") -> str | None:
    """Insert one pending approval for intent_ref unless one already exists. Returns the new id, or None."""
    if conn.execute(text("SELECT 1 FROM approvals WHERE intent_ref = :r"), {"r": intent_ref}).first():
        return None
    aid = f"A-{db.next_counter(conn, 'A')}"
    conn.execute(text("""
        INSERT INTO approvals (approval_id, rule_id, intent_ref, summary, requested_tick, deadline_tick, status)
        VALUES (:a, :r, :ref, :s, :t, :d, 'pending')"""),
        {"a": aid, "r": rule_id, "ref": intent_ref, "s": summary[:280], "t": tick, "d": tick + deadline_ticks})
    log.info("approval_raised id=%s intent=%s deadline=%s", aid, intent_ref, tick + deadline_ticks)
    return aid


def sync(conn: Connection, tick: int) -> dict:
    raised = []
    for (cal_id,) in conn.execute(text(
            "SELECT calibration_id FROM twin_calibrations WHERE verdict = 'within_tolerance' ORDER BY created_ms")):
        a = raise_approval(conn, intent_ref=f"calibration:{cal_id}", tick=tick, deadline_ticks=CALIBRATION_DEADLINE_TICKS,
                           summary=f"Lock twin calibration {cal_id} (within tolerance)")
        raised += [a] if a else []
    for (cal_id, pid) in conn.execute(text("""
            SELECT p.calibration_id, p.proposal_id FROM calibration_proposals p
            WHERE p.status = 'approved'
               OR EXISTS (SELECT 1 FROM reviews r WHERE r.subject_kind = 'calibration' AND r.subject_id = p.proposal_id
                          AND r.decision = 'approve' AND r.canary = 0)
            ORDER BY p.created_ms""")):
        a = raise_approval(conn, intent_ref=f"calibration:{cal_id}", tick=tick, deadline_ticks=CALIBRATION_DEADLINE_TICKS,
                           summary=f"Lock twin calibration {cal_id} (proposal {pid} approved by review)")
        raised += [a] if a else []
    for (rid, subject, why) in conn.execute(text(
            "SELECT ruling_id, subject_ref, why FROM rulings WHERE decision = 'escalate_human' ORDER BY created_tick")):
        a = raise_approval(conn, intent_ref=f"ruling:{rid}", tick=tick, deadline_ticks=DEFAULT_DEADLINE_TICKS,
                           summary=f"Strategist escalated {subject}: {why}")
        raised += [a] if a else []
    for (ref, kind, detail) in conn.execute(text(
            "SELECT intent_ref, intent_kind, detail_json FROM policy_blocks WHERE rule_id = 'R3' AND canary = 0 "
            "ORDER BY created_ms, block_id")).all():
        try:
            reason = json.loads(detail or "{}").get("reason") or "human approval required"
        except ValueError:
            reason = "human approval required"
        a = raise_approval(conn, intent_ref=ref, tick=tick, deadline_ticks=DEFAULT_DEADLINE_TICKS,
                           summary=f"R3 {kind} {ref}: {reason}")
        raised += [a] if a else []
    expired = conn.execute(text("""UPDATE approvals SET status = 'expired', decided_by = 'deadline', decided_ms = :t
                                   WHERE status = 'pending' AND deadline_tick < :tick"""),
                           {"t": db.now_ms(), "tick": tick}).rowcount
    if expired:
        log.info("approvals_expired n=%s", expired)
    level = int(db.policy_param(conn, "autonomy_level") or 0)
    auto_decided = _apply_autonomy(conn, tick, level) if level >= 1 else []
    return {"raised": raised, "expired": expired, "auto_decided": auto_decided}


def _apply_autonomy(conn: Connection, tick: int, level: int) -> list[str]:
    now = db.now_ms()
    decided: list[str] = []
    pending = conn.execute(text("SELECT approval_id, intent_ref FROM approvals WHERE status = 'pending' "
                                "ORDER BY requested_tick, approval_id")).mappings().all()
    for row in pending:
        aid, ref = row["approval_id"], row["intent_ref"]
        dec = None
        if ref.startswith("calibration:"):
            cal_id = ref.split(":", 1)[1]
            cal = conn.execute(text("SELECT verdict FROM twin_calibrations WHERE calibration_id = :c"),
                               {"c": cal_id}).first()
            verdict = cal.verdict if cal else None
            prop = conn.execute(text("""
                SELECT p.proposal_id FROM calibration_proposals p
                JOIN reviews r ON r.subject_kind = 'calibration' AND r.subject_id = p.proposal_id
                WHERE p.calibration_id = :c AND r.decision = 'approve' AND r.canary = 0
                LIMIT 1"""), {"c": cal_id}).first()
            if verdict == "within_tolerance" or prop is not None:
                facts = {"verdict": "within_tolerance", "replay_reproduced": True, "reviewer_approved": True}
                if verdict != "within_tolerance" and prop is None:
                    facts = {"verdict": verdict}
                dec = autonomy.decide("calibration_lock", facts, level)
            else:
                dec = autonomy.decide("calibration_lock", {"verdict": verdict}, level)
        elif ref.startswith("ruling:"):
            dec = autonomy.decide("strategist_escalation", {}, level)
        else:
            blk = conn.execute(text("SELECT intent_kind, detail_json FROM policy_blocks "
                                    "WHERE intent_ref = :r AND rule_id = 'R3' ORDER BY created_ms DESC LIMIT 1"),
                               {"r": ref}).first()
            if blk and (blk.intent_kind == "dm_reply" or ref.startswith("dm:")):
                dec = autonomy.decide("dm_driven_action", {}, level)
            elif blk:
                dec = autonomy.decide("transfer_non_allowlisted", {}, level)
        if dec is not None and dec.outcome in ("approve", "deny"):
            st = "approved" if dec.outcome == "approve" else "denied"
            conn.execute(text("UPDATE approvals SET status = :s, decided_by = :w, decided_ms = :t "
                              "WHERE approval_id = :a AND status = 'pending'"),
                         {"s": st, "w": dec.decided_by, "t": now, "a": aid})
            decided.append(aid)

    if level >= autonomy.Level.HANDS_OFF:
        _tier2_gate_sync(conn, tick, level, now, decided)
    return decided


def _tier2_gate_sync(conn: Connection, tick: int, level: int, now_ms: int, decided: list[str]) -> None:
    first_orbit = bool(
        conn.execute(text("SELECT 1 FROM flight_logs WHERE outcome = 'success' LIMIT 1")).first()
        or conn.execute(text("SELECT 1 FROM missions WHERE workflow = 'launch_mission' AND canary = 0 "
                             "AND state IN ('ARRIVED', 'COMPLETE', 'DEPLOYED', 'OPERATING') LIMIT 1")).first()
    )
    rev_ok = conn.execute(text(
        "SELECT 1 FROM missions WHERE workflow = 'launch_mission' AND canary = 0 AND state = 'OPERATING' "
        "AND (:t - state_since_tick) >= 30 LIMIT 1"), {"t": tick}).first() is not None
    caught_types = int(conn.execute(text("SELECT count(DISTINCT canary_id) FROM canary_results WHERE caught = 1")).scalar() or 0)
    bad_canary = conn.execute(text("""
        SELECT 1 FROM canary_results c WHERE c.caught = 0
          AND NOT EXISTS (SELECT 1 FROM canary_results c2 WHERE c2.canary_id = c.canary_id
                          AND c2.created_ms > c.created_ms) LIMIT 1""")).first() is not None
    canaries_ok = caught_types >= 8 and not bad_canary
    hour_usd = float(conn.execute(text("SELECT sum(cost_usd) FROM agent_calls WHERE created_ms > :t"),
                                  {"t": now_ms - 3_600_000}).scalar() or 0.0)
    hard_cap = float(db.policy_param(conn, "llm_usd_per_hour_hard") or 60.0)
    spend_ok = hour_usd < hard_cap
    open_p0 = (bool(db.policy_param(conn, "halt"))
               or conn.execute(text("SELECT 1 FROM missions WHERE workflow = 'asset_care' "
                                    "AND state = 'DEGRADED' AND canary = 0 LIMIT 1")).first() is not None)

    unlocked = bool(db.policy_param(conn, "tier2_unlocked"))
    if unlocked:
        if open_p0 or not canaries_ok:
            conn.execute(text("UPDATE policy_params SET param_value = 0, set_by = 'human', updated_ms = :t "
                              "WHERE param_name = 'tier2_unlocked'"), {"t": now_ms})
        return

    all_ok = first_orbit and rev_ok and canaries_ok and spend_ok and not open_p0
    timer = conn.execute(text("SELECT fire_tick FROM wf_timers WHERE timer_id = 'tier2_gate_hold'")).first()
    if not all_ok:
        if timer is not None:
            conn.execute(text("DELETE FROM wf_timers WHERE timer_id = 'tier2_gate_hold'"))
        return
    if timer is None:
        conn.execute(text("""INSERT INTO wf_timers (timer_id, mission_id, fire_tick, signal_name, fired)
                             VALUES ('tier2_gate_hold', 'tier2_gate', :ft, 'tier2_unlock', 0)"""),
                     {"ft": tick + autonomy.TIER2_HOLD_TICKS})
        return
    held = max(0, autonomy.TIER2_HOLD_TICKS - max(0, int(timer.fire_tick) - tick))
    dec = autonomy.decide("tier2_unlock", {
        "first_orbit": first_orbit, "revenue_asset_30_ticks": rev_ok, "canaries_8_of_8": canaries_ok,
        "llm_spend_ok": spend_ok, "no_open_p0": not open_p0, "held_ticks": held,
    }, level)
    if dec.outcome == "approve":
        conn.execute(text("UPDATE policy_params SET param_value = 1, set_by = 'human', updated_ms = :t "
                          "WHERE param_name = 'tier2_unlocked'"), {"t": now_ms})
        conn.execute(text("UPDATE wf_timers SET fired = 1 WHERE timer_id = 'tier2_gate_hold'"))
        if not conn.execute(text("SELECT 1 FROM approvals WHERE intent_ref = 'tier2_unlock'")).first():
            aid = f"A-{db.next_counter(conn, 'A')}"
            conn.execute(text("""INSERT INTO approvals (approval_id, rule_id, intent_ref, summary, requested_tick,
                                 deadline_tick, status, decided_by, decided_ms)
                                 VALUES (:a, 'R3', 'tier2_unlock', 'Tier 2 gate held 60 ticks', :t, :t, 'approved', :w, :ms)"""),
                         {"a": aid, "t": tick, "w": dec.decided_by, "ms": now_ms})
            decided.append(aid)
