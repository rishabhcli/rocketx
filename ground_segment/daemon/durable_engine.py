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

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from ground_segment.common import config, db

log = logging.getLogger("daemon.durable")

DURABLE_WORKFLOWS = ("launch_mission",)
TIMEOUT_S = 2.0                           # research/13 §6: a Durable round trip must stay under 2 s   # research/11 §3.3: other workflows may stay on SQL


class DurableTransport(Protocol):
    def start_run(self, *, workflow: str, workflow_id: str, input: dict, start_tick: int) -> str:
        """Idempotent on workflow_id. Returns Durable's run id."""

    def append_step(self, run_id: str, step: dict) -> None:
        """At most once per step['dedupe_key']."""


class DurableUnavailable(RuntimeError):
    """Durable refused or failed a call. Its MCP server answers errors as HTTP 200 with isError, so check that."""


class McpDurableTransport:
    """Durable Intelligence over its MCP server (JSON-RPC tools/call; stateless, no session needed).

    Live contract (probed 2026-12-12 against di.staging.nenya.durableintel.com):
    - auth: Authorization: Bearer dik_..., plus the DI-Project: prj_... header;
    - di_undertaking_create(kind="run", ...) returns {"id": "und_..."}: one undertaking per launch_mission;
    - di_cache_upsert(object_type="checkpoint") is idempotent on object_key, so the step's dedupe_key is the key;
    - issuer_class "verified_receipt" needs an authenticated connector receipt (403), so the daemon writes
      as "assistant_commitment" and carries our receipt:/packet: refs in evidence_refs;
    - failures come back as HTTP 200 with result.isError = true.
    """

    def __init__(self, mcp_url: str, api_key: str, project_id: str, *, client: httpx.Client | None = None):
        self._url = mcp_url
        self._headers = {"Authorization": f"Bearer {api_key}", "DI-Project": project_id,
                         "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        self._http = client or httpx.Client(timeout=TIMEOUT_S)
        self._id = 0

    def _call(self, tool: str, args: dict) -> dict:
        self._id += 1
        try:
            r = self._http.post(self._url, headers=self._headers, json={
                "jsonrpc": "2.0", "id": self._id, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        except httpx.HTTPError as e:
            raise DurableUnavailable(f"{tool}: {e!r}") from e
        if r.status_code != 200:
            raise DurableUnavailable(f"{tool}: HTTP {r.status_code}")
        body = r.text
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            body = "\n".join(line[5:].strip() for line in body.splitlines() if line.startswith("data:"))
        msg = json.loads(body)
        if "error" in msg:
            raise DurableUnavailable(f"{tool}: {msg['error']}")
        res = msg.get("result") or {}
        text_out = "".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
        if res.get("isError"):
            raise DurableUnavailable(f"{tool}: {text_out[:300]}")
        return json.loads(text_out) if text_out else {}

    def start_run(self, *, workflow: str, workflow_id: str, input: dict, start_tick: int) -> str:
        out = self._call("di_undertaking_create", {
            "kind": "run", "title": f"{workflow} {workflow_id}", "status": "running",
            "goal": f"{workflow} {workflow_id} for {input.get('subject_ref') or workflow_id}",
            "metadata": {"mission_id": workflow_id, "workflow": workflow, "start_tick": start_tick,
                         "directive_id": input.get("directive_id"), "params": input.get("params")}})
        if not out.get("id"):
            raise DurableUnavailable(f"di_undertaking_create returned no id: {str(out)[:200]}")
        return out["id"]

    def append_step(self, run_id: str, step: dict) -> None:
        self._call("di_cache_upsert", {
            "undertaking_id": run_id, "object_key": step["dedupe_key"], "object_type": "checkpoint",
            "title": f"{step['from_state']} -> {step['to_state']} ({step['trigger']})",
            "issuer_class": "assistant_commitment", "issuer_actor": "daemon", "status": "written",   # checkpoint: written|restored
            "subject_key": step["workflow_id"], "payload": step,
            "evidence_refs": [r for r in (step.get("evidence_ref"), step.get("idempotency_key")) if r]})


def credentials(client: httpx.Client | None = None) -> dict | None:
    """Durable credentials: DURABLE_API_KEY / DURABLE_ENDPOINT (or DURABLE_MCP_URL) / DURABLE_PROJECT_ID from the
    env, else the durable_intelligence block the Space Race server hands each team in GET /v1/company/whoami
    (the daemon already holds that token, so Azure needs no extra secret). None if neither is available."""
    key, project = config.get("DURABLE_API_KEY"), config.get("DURABLE_PROJECT_ID")
    mcp = config.get("DURABLE_MCP_URL") or (config.get("DURABLE_ENDPOINT") and
                                            config.get("DURABLE_ENDPOINT").rstrip("/") + "/v1/mcp")
    if key and project and mcp:
        return {"api_key": key, "mcp_url": mcp, "project_id": project}
    url, token = config.get("SPACERACE_API_URL"), config.get("SPACERACE_API_TOKEN")
    if not (url and token):
        return None
    try:
        http = client or httpx.Client(timeout=TIMEOUT_S * 5)
        r = http.get(url.rstrip("/") + "/v1/company/whoami", headers={"Authorization": f"Bearer {token}"})
        di = (r.json() or {}).get("durable_intelligence") or {} if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError) as e:
        log.warning("durable_credentials_unavailable error=%r", e)
        return None
    if not (di.get("api_key") and di.get("mcp_url") and di.get("project_id")):
        return None
    return {"api_key": di["api_key"], "mcp_url": di["mcp_url"], "project_id": di["project_id"]}


def transport_from_env() -> DurableTransport | None:
    creds = credentials()
    if creds is None:
        log.warning("durable_fallback reason=no Durable credentials (env or whoami) using=sql")
        return None
    return McpDurableTransport(creds["mcp_url"], creds["api_key"], creds["project_id"])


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
