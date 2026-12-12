"""S5 owns this router (research/10 section 9). The supervisor mounts it on 0.0.0.0:8080.

/status v0 (section 9 item 1): built from DB reads only. The full contract is
research/13 section 11; it never returns a token, key, DSN, email or raw DM text.
"""
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.engine import Engine

from ground_segment.common import db
from ground_segment.common.db import now_ms

router = APIRouter()

HEALTHY_MAX_PACKET_AGE_S = 10.0   # research/13 section 11: healthy = age < 10 and lease held
LEASE_NAME = "daemon"


def get_engine() -> Engine:
    return db.get_engine("supervisor")


def _cursor(c, now: int) -> dict:
    row = c.execute(text("SELECT stream_epoch, last_seq, last_tick, updated_ms FROM stream_cursor WHERE id = 1")).first()
    if row is None or not row.updated_ms:
        return {"stream_epoch": 0, "last_seq": 0, "last_tick": 0, "last_packet_age_s": None}
    return {"stream_epoch": int(row.stream_epoch), "last_seq": int(row.last_seq), "last_tick": int(row.last_tick),
            "last_packet_age_s": max(0.0, (now - int(row.updated_ms)) / 1000.0)}


def _lease(c, now: int) -> dict:
    row = c.execute(text("SELECT holder, fencing_token, expires_ms FROM lease WHERE lease_name = :n"),
                    {"n": LEASE_NAME}).first()
    if row is None:
        return {"holder": "", "fencing_token": 0, "expires_in_s": 0.0}
    return {"holder": row.holder, "fencing_token": int(row.fencing_token),
            "expires_in_s": max(0.0, (int(row.expires_ms) - now) / 1000.0)}


def _missions(c) -> list[dict]:
    rows = c.execute(text("""
        SELECT m.mission_id, m.workflow, m.state, m.state_since_tick,
               (SELECT e.evidence_ref FROM mission_events e
                 WHERE e.mission_id = m.mission_id AND e.evidence_ref IS NOT NULL
                 ORDER BY e.event_seq DESC LIMIT 1) AS last_evidence_ref
        FROM missions m
        WHERE m.canary = 0
        ORDER BY m.created_ms DESC, m.mission_id
    """)).all()
    return [{"mission_id": r.mission_id, "workflow": r.workflow, "state": r.state,
             "state_since_tick": int(r.state_since_tick), "last_evidence_ref": r.last_evidence_ref} for r in rows]


def _policy(c) -> dict:
    attempted = c.execute(text("SELECT count(*) FROM policy_blocks WHERE rule_id <> 'R0-dry'")).scalar_one()
    executed = c.execute(text("""
        SELECT count(DISTINCT p.intent_ref) FROM policy_blocks p
        JOIN batches b ON b.batch_id = p.intent_ref
        WHERE b.status IN ('queued', 'confirmed', 'partial')
    """)).scalar_one()
    pending = c.execute(text("SELECT count(*) FROM approvals WHERE status = 'pending'")).scalar_one()
    halt = db.policy_param(c, "halt")
    return {"violations_attempted": int(attempted), "violations_executed": int(executed),
            "pending_approvals": int(pending), "halt": bool(halt)}


@router.get("/status")
def status(engine: Engine = Depends(get_engine)) -> dict:
    now = now_ms()
    with engine.connect() as c:
        cur = _cursor(c, now)
        lease = _lease(c, now)
        body = {**cur, "missions": _missions(c), "policy": _policy(c), "lease": lease}
    age = cur["last_packet_age_s"]
    body["healthy"] = age is not None and age < HEALTHY_MAX_PACKET_AGE_S and lease["expires_in_s"] > 0
    if age is None:
        body["last_packet_age_s"] = -1.0   # no packet yet; the contract wants a number
    return body
