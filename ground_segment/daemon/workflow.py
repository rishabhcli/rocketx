"""Workflow engine, SQL face (research/13 section 6; research/10 section 2.1 step 4).

Each workflow is a reducer advance(mission, world, signals, timers) -> list[Step]. The daemon's 1 Hz loop
calls it for every non-terminal mission and applies the Steps in order. Nothing sleeps; transitions happen
only on evidence, through checkpoint() with a from_state guard.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db

log = logging.getLogger("daemon.workflow")

TERMINAL = {
    "qualify_program": {"RELEASED", "REJECTED", "PARKED"},
    "launch_mission": {"COMPLETE", "OPERATING", "FAILED"},
    "asset_care": {"LOST"},
    "capex": {"OPERATIONAL", "FAILED"},
    "rfp_bid": {"LOST", "NO_BID", "SETTLED", "DEFAULTED"},
    "deal": {"DECLINED", "SETTLED", "DEFAULTED"},
}


# ---- steps ------------------------------------------------------------------------

@dataclass
class Checkpoint:
    to_state: str
    trigger: str
    evidence_ref: str | None = None
    idempotency_key: str | None = None
    detail: dict = field(default_factory=dict)


@dataclass
class Batch:
    key: str
    step: str
    attempt: int
    actions: list[dict]
    est_cost_usd: float = 0.0


@dataclass
class Block:
    """A policy decision that held the mission this tick (recorded once per change of rule)."""
    decision: dict
    intent_ref: str


@dataclass
class Note:
    """Merge into params_json (e.g. last_error, committed_usd, kit_dropped)."""
    params: dict


@dataclass
class ConsumeSignal:
    signal_id: str


@dataclass
class StandRequest:
    """Ask the stand runner for one paid run; executed after the executor's transaction commits."""
    kind: str
    label: str
    body: dict
    program_hash: str


# CP5 launch steps (launch_flight.apply_effect writes them for the executor)

@dataclass
class RecordUpload:
    """A program_uploads row from an upload receipt's created_id (gnc-* / edge-*)."""
    program_hash: str
    program_id: str
    upload_kind: str              # 'flight' | 'site'
    phase: str | None
    receipt_ref: str


@dataclass
class GoPollRow:
    """One go_polls row: written only when the mission's GO poll decision changes (research/13 section 7.2)."""
    decision: str                 # 'go' | 'no_go' | 'hold'
    votes: list[dict]
    prediction_ids: list[str]
    weather_clearance: str        # 'clear' | 'caution' | 'scrub' | 'unknown'
    live_shear_ms: float | None


@dataclass
class StartSweep:
    """Start the live-shear 50-seed sweep in the daemon's thread executor; a later tick reads the result."""
    kwargs: dict


@dataclass
class RegisterShots:
    """At GO: register the 'flight' called shots from the sweep run, off the loop thread, before the launch batch."""
    subject_ref: str              # batch:m:<mission_id>:launch:<n>
    run_id: str


@dataclass
class Timer:
    fire_tick: int
    signal_name: str


# ---- SQL engine ---------------------------------------------------------------------

class SqlWorkflows:
    engine = "sql"

    def start(self, conn: Connection, workflow: str, mission_id: str, subject_ref: str, params: dict, *,
              start_tick: int, directive_id: str | None = None, state: str = "PLANNED") -> bool:
        t = db.now_ms()
        res = conn.execute(text("""
            INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, attempt, params_json,
              directive_id, canary, created_ms, updated_ms)
            VALUES (:m, :w, :s, :st, :tick, 1, :p, :d, 0, :t, :t)
            ON CONFLICT (mission_id) DO NOTHING"""),
            {"m": mission_id, "w": workflow, "s": subject_ref, "st": state, "tick": start_tick,
             "p": db.dumps_json(params), "d": directive_id, "t": t})
        return res.rowcount == 1

    def signal(self, conn: Connection, mission_id: str, name: str, payload: dict, *, dedupe_key: str) -> bool:
        t = db.now_ms()
        res = conn.execute(text("""
            INSERT INTO wf_signals (signal_id, mission_id, signal_name, dedupe_key, payload_json, consumed, created_ms)
            VALUES (:id, :m, :n, :k, :p, 0, :t) ON CONFLICT (dedupe_key) DO NOTHING"""),
            {"id": db.new_id("SIG", t), "m": mission_id, "n": name, "k": dedupe_key, "p": db.dumps_json(payload), "t": t})
        return res.rowcount == 1

    def checkpoint(self, conn: Connection, mission_id: str, *, from_state: str, to_state: str, trigger: str,
                   tick: int, evidence_ref: str | None, idempotency_key: str | None, detail: dict) -> int | None:
        """Append one transition. Returns event_seq, or None if from_state is stale (someone else moved it)."""
        t = db.now_ms()
        res = conn.execute(text("""
            UPDATE missions SET state = :to, state_since_tick = :tick, updated_ms = :t
            WHERE mission_id = :m AND state = :from"""),
            {"to": to_state, "tick": tick, "t": t, "m": mission_id, "from": from_state})
        if res.rowcount != 1:
            return None
        seq = int(conn.execute(text("SELECT coalesce(max(event_seq), 0) + 1 FROM mission_events WHERE mission_id = :m"),
                               {"m": mission_id}).scalar_one())
        conn.execute(text("""
            INSERT INTO mission_events (mission_id, event_seq, tick, from_state, to_state, trigger_name, evidence_ref,
              idempotency_key, detail_json, created_ms)
            VALUES (:m, :s, :tick, :f, :to, :tr, :ev, :k, :d, :t)"""),
            {"m": mission_id, "s": seq, "tick": tick, "f": from_state, "to": to_state, "tr": trigger,
             "ev": evidence_ref, "k": idempotency_key, "d": db.dumps_json(detail), "t": t})
        log.info("checkpoint mission=%s %s -> %s trigger=%s evidence=%s", mission_id, from_state, to_state, trigger,
                 evidence_ref)
        return seq

    def history(self, conn: Connection, mission_id: str, limit: int = 100) -> list[dict]:
        rows = conn.execute(text("SELECT * FROM mission_events WHERE mission_id = :m ORDER BY event_seq DESC LIMIT :n"),
                            {"m": mission_id, "n": limit}).mappings().all()
        return [dict(r) for r in reversed(rows)]


# ---- helpers reducers use --------------------------------------------------------------

def batch_view(conn: Connection, key: str) -> dict | None:
    """A batch and its receipt matches, for reducers to read evidence from."""
    b = conn.execute(text("SELECT batch_id, status, sent_tick FROM batches WHERE batch_id = :b"), {"b": key}).mappings().first()
    if b is None:
        return None
    acts = conn.execute(text("""
        SELECT action_index, kind, subject_id, receipt_epoch, receipt_seq, receipt_ok, created_id
        FROM batch_actions WHERE batch_id = :b ORDER BY action_index"""), {"b": key}).mappings().all()
    out = dict(b)
    out["actions"] = [dict(a) for a in acts]
    if acts and b["status"] in ("confirmed", "partial") and all(a["receipt_ok"] is not None for a in acts):
        from ground_segment.pricer.costs import positive
        # Only explicit receipt amounts release cash. Keep the reservation on ambiguous settlement.
        charged = [a for a in acts if a["receipt_ok"] and a["kind"] in ("build_assembly", "spot_trade")]
        amounts = []
        for action in charged:
            raw = conn.execute(text("SELECT payload_json FROM receipts WHERE stream_epoch=:e AND seq=:s"),
                               {"e": action["receipt_epoch"], "s": action["receipt_seq"]}).scalar()
            data = json.loads(raw or "{}")
            amounts.append(positive((data.get("data") or data).get("cost_usd")))
        if all(amounts):
            out["settled_cost_usd"] = sum(amounts)
    last = [a for a in acts if a["receipt_seq"] is not None]
    out["evidence_ref"] = (f"receipt:{last[-1]['receipt_epoch']}:{last[-1]['receipt_seq']}" if last else None)
    return out


def params_of(mission: dict) -> dict:
    p = mission.get("params_json")
    return json.loads(p) if isinstance(p, str) else dict(p or {})
