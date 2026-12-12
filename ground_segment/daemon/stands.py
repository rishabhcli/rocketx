"""Test-stand runner: the only caller of POST /v1/company/test-stand/{flight,autonomy} (research/13 section 5.1;
research/10 section 2.1 step 7).

Every call is metered and never auto-retried blindly:
  1. a write-ahead stand_runs row (status 'submitted', fencing token) is committed BEFORE the HTTP call;
  2. the response sets the final status from the section 5.1 table;
  3. a resubmit is always a NEW row, and only where the table allows it (429 after retry_after_ticks,
     503 after 10 ticks, transport_unknown once after 10 ticks).
R0 applies here too: canary missions never reach a stand, and with DISPATCH_ENABLED != 1 nothing is sent.
"""
from __future__ import annotations

import json
import logging

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine

from ground_segment.common import db

log = logging.getLogger("daemon.stands")

FEE_USD = {"flight": 2000.0, "autonomy": 750.0}
PATH = {"flight": "/v1/company/test-stand/flight", "autonomy": "/v1/company/test-stand/autonomy"}
FREE_400 = {"bad_request", "unknown_program", "missing_program", "compile_error"}
SUBMITTED_STALE_TICKS = 10      # a 'submitted' row this old (daemon died mid-call) becomes transport_unknown
# research/13 section 5.1: these outcomes need a person (log level ERROR = the Mission Control alert strip)
ALERT_REASON = {402: "cash below the stand fee", 503: "stand worker timeout or circuit breaker (refunded)",
                401: "unauthorized: check the token or the site-password gate"}


def _alert(sid: str, mission_id: str, label: str, code: int | None, status: str, reason: str) -> None:
    log.error("stand_alert id=%s mission=%s label=%s http=%s status=%s reason=%s", sid, mission_id, label, code,
              status, reason)


class StandRunner:
    def __init__(self, engine: Engine, http: httpx.Client | None, *, dispatch_enabled: bool, lease_name: str = "daemon"):
        self.engine = engine
        self.http = http
        self.dispatch_enabled = dispatch_enabled
        self.lease_name = lease_name

    def _lease_token(self) -> int | None:
        with self.engine.connect() as c:
            return c.execute(text("SELECT fencing_token FROM lease WHERE lease_name = :n"),
                             {"n": self.lease_name}).scalar_one_or_none()

    def _final(self, sid: str, status: str, http_status: int | None, response: dict, cost: float) -> None:
        with self.engine.begin() as c:
            c.execute(text("""UPDATE stand_runs SET status = :s, http_status = :h, response_json = :r, cost_usd = :c,
                              updated_ms = :t WHERE stand_run_id = :id"""),
                      {"s": status, "h": http_status, "r": db.dumps_json(response), "c": cost, "t": db.now_ms(), "id": sid})

    def run(self, *, mission_id: str, kind: str, program_hash: str, body: dict, label: str, tick: int,
            fencing_token: int, canary: bool = False) -> dict:
        """Write-ahead, call once, record. Returns {stand_run_id, status, http_status, response}."""
        if kind not in FEE_USD:
            raise ValueError(f"kind must be flight or autonomy, got {kind!r}")
        if canary:
            raise RuntimeError("R0: a canary never reaches a test stand")
        request = {"label": label, "body": body}
        with self.engine.begin() as c:
            n = db.next_counter(c, "SR")
            sid = f"SR-{n}"
            t = db.now_ms()
            c.execute(text("""
                INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, fencing_token, request_json, status,
                  cost_usd, created_tick, created_ms, updated_ms)
                VALUES (:id, :k, :h, :m, :f, :r, 'submitted', 0, :tick, :t, :t)"""),
                {"id": sid, "k": kind, "h": program_hash, "m": mission_id, "f": fencing_token,
                 "r": db.dumps_json(request), "tick": tick, "t": t})
            if not self.dispatch_enabled:
                c.execute(text("""UPDATE stand_runs SET status = 'not_run', response_json = :r, updated_ms = :t
                                  WHERE stand_run_id = :id"""),
                          {"r": db.dumps_json({"blocked": "R0-dry"}), "t": t, "id": sid})
                c.execute(text("""INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, source_role,
                                  canary, detail_json, created_ms)
                                  VALUES (:b, :tick, 'R0-dry', 'stand_run', :ref, 'daemon', 0, :d, :t)"""),
                          {"b": db.new_id("PB", t), "tick": tick, "ref": f"stand:{sid}",
                           "d": db.dumps_json({"reason": "DISPATCH_ENABLED != 1"}), "t": t})
                return {"stand_run_id": sid, "status": "not_run", "http_status": None, "response": {"blocked": "R0-dry"}}
        if self._lease_token() != fencing_token:
            self._final(sid, "not_run", None, {"aborted": "fencing token changed"}, 0.0)
            return {"stand_run_id": sid, "status": "not_run", "http_status": None, "response": {"aborted": "fencing"}}

        try:
            r = self.http.post(PATH[kind], json=body)
        except httpx.TransportError as e:
            self._final(sid, "transport_unknown", None, {"error": repr(e)}, 0.0)
            log.warning("stand_transport_unknown id=%s mission=%s", sid, mission_id)
            _alert(sid, mission_id, label, None, "transport_unknown", "no response: the fee may have been charged")
            return {"stand_run_id": sid, "status": "transport_unknown", "http_status": None, "response": {}}
        try:
            payload = r.json()
        except ValueError:
            payload = {"text": r.text[:500]}
        code = r.status_code
        if code == 200:
            status, cost = "done", FEE_USD[kind]
        elif code == 400:
            status, cost = "done", 0.0          # a payload or program bug: the gate fails at $0
        elif code in (402, 429, 503):
            status, cost = "not_run", 0.0
        elif code >= 500:
            # Not in the 5.1 table. A gateway error may come after the worker ran and billed, so treat it like a
            # reset: the charge is unknown and R8 counts the full fee. [CONFIRM] 500/502/504 billing on the live stand.
            status, cost = "transport_unknown", 0.0
            log.error("stand_unexpected_status id=%s status=%s", sid, code)
        else:
            status, cost = "not_run", 0.0
            log.error("stand_unexpected_status id=%s status=%s", sid, code)
        self._final(sid, status, code, payload, cost)
        log.info("stand_run id=%s kind=%s label=%s status=%s http=%s", sid, kind, label, status, code)
        if code in ALERT_REASON or status == "transport_unknown" or (status == "not_run" and code != 429):
            _alert(sid, mission_id, label, code, status, ALERT_REASON.get(code, "unexpected stand response"))
        return {"stand_run_id": sid, "status": status, "http_status": code, "response": payload}


def mark_stale_submitted(conn, tick: int) -> int:
    """A daemon that died mid-call leaves 'submitted' rows; after 10 ticks they count as transport_unknown."""
    res = conn.execute(text("""UPDATE stand_runs SET status = 'transport_unknown', updated_ms = :t
                               WHERE status = 'submitted' AND created_tick <= :old"""),
                       {"t": db.now_ms(), "old": tick - SUBMITTED_STALE_TICKS})
    if res.rowcount:
        log.error("stand_alert stale_submitted n=%s tick=%s reason=daemon died mid-call; charge unknown",
                  res.rowcount, tick)
    return res.rowcount


def stand_spend_last_hour(conn, now_ms: int) -> float:
    """R8 input: stand_runs cost in the rolling hour, transport_unknown rows counted at the full fee."""
    rows = conn.execute(text("""SELECT kind, status, cost_usd FROM stand_runs WHERE created_ms >= :since"""),
                        {"since": now_ms - 3_600_000}).all()
    return float(sum(FEE_USD[k] if s == "transport_unknown" else float(c or 0) for k, s, c in rows))


def outcome_passed(kind: str, run: dict) -> bool | None:
    """Pass/fail of a finished run per research/13 section 7.1. None = not a usable result.
    [CONFIRM] the response field names against the first live stand response."""
    if run["status"] != "done":
        return None
    try:
        resp = json.loads(run["response_json"] or "{}")
    except ValueError:
        return False
    if run.get("http_status") == 400:
        return False
    res = resp.get("result") if isinstance(resp.get("result"), dict) else resp
    outcome = str(res.get("outcome", "")).lower()
    if kind == "flight":
        return outcome == "success"
    return site_survived(res)


SITE_MIN_HEALTH = 0.90


def site_survived(res: dict) -> bool:
    """research/13 section 7.1 site pass. Live autonomy responses (SR-6) carry `survived` (bool), `final_health`
    and `vm_fault` and no `outcome`/`min_health`; the older documented shape is still accepted."""
    if "survived" in res:
        health = res.get("final_health")
        return (res.get("survived") is True and not res.get("vm_fault")
                and isinstance(health, (int, float)) and float(health) >= SITE_MIN_HEALTH)
    health = res.get("min_health")
    return str(res.get("outcome", "")).lower() == "survived" and health is not None and float(health) >= SITE_MIN_HEALTH
