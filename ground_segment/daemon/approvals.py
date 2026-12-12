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
    return {"raised": raised, "expired": expired}
