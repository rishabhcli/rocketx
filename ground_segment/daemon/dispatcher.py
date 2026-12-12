"""Dispatcher: the only code path that POSTs actions to the sim (research/13 sections 5.1-5.2, research/10 section 2.1 step 1).

Guards, in order, before any HTTP:
  R0       canary batch or canary: key -> blocked, never sent
  R0-dry   DISPATCH_ENABLED != 1 -> blocked, never sent
  fencing  the lease token moved since the batch was written -> left pending, never sent
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Callable

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from ground_segment.common import db

log = logging.getLogger("daemon.dispatcher")

KEY_RE = re.compile(r"^[A-Za-z0-9:_.\-]{1,64}$")
RETRY_STATUS = {429, 502, 503, 504}
RETRY_WAITS_S = (0.35, 0.8, 1.6)
MAX_ACTIONS = 64

# research/13 section 5.3 step 3 ([CONFIRM] the full list against live receipts)
CREATED_PREFIX = {
    "launch_transit": "tr",          # live ids are trn-<n> (receipt 10:5022); fixtures use tr-<hex>
    "upload_flight_software": "gnc-",
    "upload_site_autonomy": "edge-",
    "register_blueprint": "bp-",
    "design_parametric_vehicle": "bp-",
}
SUBJECT_KEYS = ("assembly_id", "kit_id", "program_id", "spaceport_id", "command_id", "commodity", "node_id")


def mission_key(mission_id: str, step: str, attempt: int) -> str:
    return check_key(f"m:{mission_id}:{step}:{attempt}")


def check_key(key: str) -> str:
    if not KEY_RE.match(key):
        raise ValueError(f"bad idempotency key {key!r}: <= 64 chars of [A-Za-z0-9:_.-]")
    return key


def is_canary_key(key: str) -> bool:
    return key.startswith("canary:")


# ---- writing batches -------------------------------------------------------------

def create_batch(conn: Connection, batch_id: str, actions: list[dict], *, step: str, attempt: int,
                 fencing_token: int, mission_id: str | None = None, canary: bool = False,
                 at_ms: int | None = None) -> bool:
    """Insert a pending batch and its batch_actions. Idempotent on batch_id. Returns True if new."""
    check_key(batch_id)
    if not 1 <= len(actions) <= MAX_ACTIONS:
        raise ValueError(f"a batch holds 1-{MAX_ACTIONS} actions, got {len(actions)}")
    for a in actions:
        if not isinstance(a, dict) or not a.get("kind"):
            raise ValueError(f"every action needs a kind: {a!r}")
    t = db.now_ms() if at_ms is None else at_ms
    res = conn.execute(text("""
        INSERT INTO batches (batch_id, mission_id, step, attempt, fencing_token, deduplicated, queued_sends, canary,
          actions_json, status, created_ms, updated_ms)
        VALUES (:b, :m, :step, :att, :f, 0, 0, :c, :a, 'pending', :t, :t)
        ON CONFLICT (batch_id) DO NOTHING"""),
        {"b": batch_id, "m": mission_id, "step": step, "att": attempt, "f": fencing_token,
         "c": int(canary or is_canary_key(batch_id)), "a": db.dumps_json(actions), "t": t})
    if res.rowcount != 1:
        return False
    for i, a in enumerate(actions):
        kind = a["kind"]
        prefix = CREATED_PREFIX.get(kind)
        if kind == "build_assembly":
            prefix = "kit-" if a.get("packed") else "asm-"
        subject = next((str(a[k]) for k in SUBJECT_KEYS if a.get(k) is not None), None)
        conn.execute(text("""
            INSERT INTO batch_actions (batch_id, action_index, kind, subject_id, expect_created_prefix)
            VALUES (:b, :i, :k, :s, :p)"""), {"b": batch_id, "i": i, "k": kind, "s": subject, "p": prefix})
    return True


def _block(conn: Connection, batch_id: str, rule_id: str, tick: int, detail: dict, canary: bool) -> None:
    t = db.now_ms()
    conn.execute(text("UPDATE batches SET status = 'blocked', updated_ms = :t WHERE batch_id = :b"),
                 {"t": t, "b": batch_id})
    conn.execute(text("""
        INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, source_role, canary,
          detail_json, created_ms)
        VALUES (:id, :tick, :r, 'batch', :b, 'daemon', :c, :d, :t)"""),
        {"id": db.new_id("PB", t), "tick": tick, "r": rule_id, "b": batch_id, "c": int(canary),
         "d": db.dumps_json(detail), "t": t})
    log.info("batch_blocked batch=%s rule=%s", batch_id, rule_id)


# ---- sending ---------------------------------------------------------------------

class Dispatcher:
    def __init__(self, engine: Engine, http: httpx.Client | None, *, dispatch_enabled: bool, lease_name: str = "daemon",
                 sleep: Callable[[float], None] = time.sleep):
        self.engine = engine
        self.http = http
        self.dispatch_enabled = dispatch_enabled
        self.lease_name = lease_name
        self.sleep = sleep

    def _lease_token(self) -> int | None:
        with self.engine.connect() as c:
            return c.execute(text("SELECT fencing_token FROM lease WHERE lease_name = :n"),
                             {"n": self.lease_name}).scalar_one_or_none()

    def _update(self, batch_id: str, **cols) -> None:
        cols["updated_ms"] = db.now_ms()
        sets = ", ".join(f"{k} = :{k}" for k in cols)
        with self.engine.begin() as c:
            c.execute(text(f"UPDATE batches SET {sets} WHERE batch_id = :batch_id"), {**cols, "batch_id": batch_id})

    def send(self, batch_id: str, tick: int) -> str:
        """Send one pending batch. Returns the batch status afterwards ('aborted' = left pending by fencing)."""
        with self.engine.connect() as c:
            row = c.execute(text("SELECT status, canary, fencing_token, actions_json, queued_sends, mission_id, step, sent_tick FROM batches "
                                 "WHERE batch_id = :b"), {"b": batch_id}).mappings().first()
        if row is None:
            raise LookupError(batch_id)
        if row["status"] not in ("pending", "sent"):
            return row["status"]
        canary = bool(row["canary"]) or is_canary_key(batch_id)
        if canary:
            with self.engine.begin() as c:
                _block(c, batch_id, "R0", tick, {"reason": "canary batch never reaches the sim"}, True)
            return "blocked"
        if not self.dispatch_enabled:
            with self.engine.begin() as c:
                _block(c, batch_id, "R0-dry", tick, {"reason": "DISPATCH_ENABLED != 1"}, False)
            return "blocked"

        if row["mission_id"] and row["step"] in ("build", "fuel") and row["sent_tick"] is None:
            from .investment import pending_hold
            with self.engine.begin() as c:
                reason = pending_hold(c, row, tick)
                if reason:
                    _block(c, batch_id, "R4", tick, {"reason": reason}, False)
                    return "blocked"
        body = {"idempotency_key": batch_id, "actions": json.loads(row["actions_json"])}
        waits = list(RETRY_WAITS_S)
        while True:
            if self._lease_token() != row["fencing_token"]:
                log.warning("fencing_abort batch=%s batch_token=%s", batch_id, row["fencing_token"])
                return "aborted"
            self._update(batch_id, status="sent", sent_tick=tick)
            try:
                r = self.http.post("/v1/company/actions", json=body)
            except (httpx.TransportError,) as e:
                status, payload = None, {"error": repr(e)}
            else:
                status = r.status_code
                try:
                    payload = r.json()
                except ValueError:
                    payload = {"text": r.text[:500]}

            if status == 200:
                dedup = bool(payload.get("deduplicated"))
                cols = {"http_status": 200, "response_json": db.dumps_json(payload),
                        "queued_count": int(payload.get("queued") or 0)}
                if dedup:
                    self._update(batch_id, status="deduplicated", deduplicated=1, **cols)
                    return "deduplicated"
                self._update(batch_id, status="queued", queued_sends=row["queued_sends"] + 1, **cols)
                return "queued"
            if status == 400:
                self._update(batch_id, status="rejected", http_status=400, response_json=db.dumps_json(payload))
                log.error("batch_rejected batch=%s response=%s", batch_id, payload)
                return "rejected"
            if status == 401:
                self._update(batch_id, status="failed", http_status=401, response_json=db.dumps_json(payload))
                log.error("unauthorized batch=%s: stop dispatching and page a human", batch_id)
                return "failed"
            if status is None or status in RETRY_STATUS:
                self._update(batch_id, http_status=status, response_json=db.dumps_json(payload))
                if not waits:
                    log.warning("retries_exhausted batch=%s last_status=%s", batch_id, status)
                    return "sent"
                wait = waits.pop(0)
                if status == 429:
                    wait = max(wait, float(payload.get("retry_after_seconds") or 0))
                self.sleep(wait)
                continue
            self._update(batch_id, status="failed", http_status=status, response_json=db.dumps_json(payload))
            log.error("unexpected_status batch=%s status=%s", batch_id, status)
            return "failed"

    def send_pending(self, tick: int, fencing_token: int) -> list[tuple[str, str]]:
        """Send every pending batch written under the current fencing token, oldest first."""
        with self.engine.connect() as c:
            ids = [r[0] for r in c.execute(text(
                "SELECT batch_id FROM batches WHERE status = 'pending' AND fencing_token = :f ORDER BY created_ms, batch_id"),
                {"f": fencing_token})]
        return [(b, self.send(b, tick)) for b in ids]


def adopt_inflight(conn: Connection, fencing_token: int) -> list[str]:
    """A new lease holder takes over the previous holder's in-flight batches (research/13 section 2.1 item 6).

    Every non-canary batch still 'pending' or 'sent' under an older token is re-stamped with the new token and set
    back to 'pending', so send_pending re-sends it with the SAME idempotency key (the server dedupes). Only the lease
    holder calls this, right after acquiring; a stale holder still fails the lease re-read in send(). Idempotent.
    """
    ids = [r[0] for r in conn.execute(text(
        "SELECT batch_id FROM batches WHERE status IN ('pending', 'sent') AND fencing_token < :f AND canary = 0 "
        "ORDER BY created_ms, batch_id"), {"f": fencing_token})]
    ids = [b for b in ids if not is_canary_key(b)]
    for b in ids:
        conn.execute(text("UPDATE batches SET fencing_token = :f, status = 'pending', updated_ms = :t "
                          "WHERE batch_id = :b AND fencing_token < :f"), {"f": fencing_token, "t": db.now_ms(), "b": b})
    if ids:
        log.warning("adopted_inflight fencing=%s batches=%s", fencing_token, ids)
    return ids
