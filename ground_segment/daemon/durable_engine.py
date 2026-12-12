"""Durable engine face for launch_mission (research/11 §3.3, research/13 §6).

DURABLE_WORKFLOW_MODE=durable puts every launch_mission run and transition on Durable. The SQL engine
(workflow.SqlWorkflows) still executes the reducer, so a Durable outage can't block or roll back the 1 Hz loop,
and an env flip back to sql changes no code (the §6 kill test).

Threading: push() runs off the loop thread and only READS the DB; it posts runs and steps to the transport and
queues what Durable acknowledged. persist() runs on the loop thread and is the only writer: it stores
missions.durable_run_id and params_json.durable_acked_seq. Steps go out in event_seq order, each with the
dedupe key "<mission_id>:<event_seq>", so a restart resumes from the persisted cursor (Kill It drill).
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import threading
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from ground_segment.common import config, db

log = logging.getLogger("daemon.durable")

DURABLE_WORKFLOWS = ("launch_mission",)   # research/11 §3.3: other workflows may stay on SQL


class DurableTransport(Protocol):
    def start_run(self, *, workflow: str, workflow_id: str, input: dict, start_tick: int) -> str:
        """Idempotent on workflow_id. Returns Durable's run id."""

    def append_step(self, run_id: str, step: dict) -> None:
        """At most once per step['dedupe_key']."""


def transport_from_env() -> DurableTransport | None:
    """The HTTP transport. Durable has not published its workflow API (no base URL, paths or SDK as of
    2026-12-12), so there is nothing to call yet: we never guess endpoint names. Fill this in from Durable's
    docs once DURABLE_ENDPOINT and DURABLE_API_KEY arrive."""
    if not (config.get("DURABLE_ENDPOINT") and config.get("DURABLE_API_KEY")):
        log.warning("durable_fallback reason=missing DURABLE_ENDPOINT or DURABLE_API_KEY using=sql")
        return None
    log.warning("durable_fallback reason=Durable workflow API shape not confirmed using=sql")
    return None


def from_env(engine: Engine, transport: DurableTransport | None = None) -> "DurableSync | None":
    if config.workflow_mode() != "durable":
        return None
    transport = transport or transport_from_env()
    if transport is None:
        return None
    log.info("durable_engine workflows=%s", ",".join(DURABLE_WORKFLOWS))
    return DurableSync(engine, transport, background=True)


class DurableSync:
    def __init__(self, engine: Engine, transport: DurableTransport, *, background: bool = False):
        self._db = engine
        self._t = transport
        self._lock = threading.Lock()
        self._runs: dict[str, str] = {}      # mission_id -> run id, not yet persisted
        self._acked: dict[str, int] = {}     # mission_id -> highest acked event_seq, not yet persisted
        self._pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="durable") if background else None
        self._future: concurrent.futures.Future | None = None
        self.last_error: str | None = None

    # ---- loop thread ---------------------------------------------------------------------

    def tick(self) -> None:
        """Called once per daemon tick: persist what Durable acknowledged, then start the next push."""
        with self._db.begin() as c:
            self.persist(c)
        if self._pool is None:
            self.push()
        elif self._future is None or self._future.done():
            self._future = self._pool.submit(self.push)

    def persist(self, conn: Connection) -> None:
        with self._lock:
            runs, acked = self._runs, self._acked
            self._runs, self._acked = {}, {}
        for m, run_id in runs.items():
            conn.execute(text("UPDATE missions SET durable_run_id = :r WHERE mission_id = :m AND durable_run_id IS NULL"),
                         {"r": run_id, "m": m})
        for m, seq in acked.items():
            raw = conn.execute(text("SELECT params_json FROM missions WHERE mission_id = :m"), {"m": m}).scalar_one()
            params = json.loads(raw)
            if seq > int(params.get("durable_acked_seq") or 0):
                params["durable_acked_seq"] = seq
                conn.execute(text("UPDATE missions SET params_json = :p WHERE mission_id = :m"),
                             {"p": db.dumps_json(params), "m": m})

    # ---- push side (read-only DB) ----------------------------------------------------------

    def push(self) -> None:
        try:
            with self._db.connect() as c:
                missions = [dict(r) for r in c.execute(text(
                    "SELECT mission_id, workflow, subject_ref, state_since_tick, params_json, directive_id, "
                    "durable_run_id, created_ms FROM missions WHERE canary = 0 AND workflow IN ('launch_mission') "
                    "ORDER BY created_ms, mission_id")).mappings()]
                pending = {}
                for m in missions:
                    acked = self._acked_seq(m)
                    pending[m["mission_id"]] = [dict(e) for e in c.execute(text(
                        "SELECT * FROM mission_events WHERE mission_id = :m AND event_seq > :s ORDER BY event_seq"),
                        {"m": m["mission_id"], "s": acked}).mappings()]
            for m in missions:
                self._push_mission(m, pending[m["mission_id"]])
            self.last_error = None
        except Exception as e:  # Durable down or slow: SQL keeps running; missed steps replay next push
            self.last_error = repr(e)
            log.warning("durable_unavailable error=%r", e)

    def _acked_seq(self, m: dict) -> int:
        with self._lock:
            mem = self._acked.get(m["mission_id"], 0)
        return max(mem, int(json.loads(m["params_json"]).get("durable_acked_seq") or 0))

    def _push_mission(self, m: dict, events: list[dict]) -> None:
        mid = m["mission_id"]
        with self._lock:
            run_id = m["durable_run_id"] or self._runs.get(mid)
        if run_id is None:
            run_id = self._t.start_run(workflow=m["workflow"], workflow_id=mid, start_tick=int(m["state_since_tick"]),
                                       input={"subject_ref": m["subject_ref"], "directive_id": m["directive_id"],
                                              "params": json.loads(m["params_json"])})
            with self._lock:
                self._runs[mid] = run_id
        for e in events:
            self._t.append_step(run_id, {
                "workflow_id": mid, "event_seq": int(e["event_seq"]), "tick": int(e["tick"]),
                "from_state": e["from_state"], "to_state": e["to_state"], "trigger": e["trigger_name"],
                "evidence_ref": e["evidence_ref"], "idempotency_key": e["idempotency_key"],
                "detail": json.loads(e["detail_json"]), "dedupe_key": f"{mid}:{e['event_seq']}"})
            with self._lock:
                self._acked[mid] = max(self._acked.get(mid, 0), int(e["event_seq"]))
