"""Workers and the agents main loop (research/10 §5 item 2; research/13 §3.2; research/14 §6).

A worker leases one task (R10 caps checked first), renews the lease every 30 s while the model runs,
builds the digest, calls the gateway, and hands the result to the router. The router's writes and the
task's final status commit in one transaction, guarded by the lease: if the lease was lost, nothing
is applied (exactly-once apply).
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import threading
import time
from typing import Callable, Mapping

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ground_segment.common import db

from . import cards, digest, prompt_assembly, tools
from .gateway import Gateway, GatewayResult
from .router import Router
from .spawner import Spawner, current_tick

BUDGET_BACKOFF_S = 60.0
RENEW_EVERY_S = 30.0


def _log(event: str, **kw) -> None:
    print(json.dumps({"process": "agents", "component": "worker", "event": event, **kw}), file=sys.stderr)


class LostLease(Exception):
    pass


class Worker:
    _lease_lock = threading.Lock()  # one agents process: R10 counting and leasing are serialized here

    def __init__(self, engine: Engine, gateway: Gateway, spawner: Spawner, router: Router, *, worker_id: str,
                 toolsets=None, clock: Callable[[], int] = db.now_ms):
        """toolsets: a mapping prompt_id -> (definitions, impls), or a callable (prompt_id, task) -> that or None."""
        self.engine, self.gateway, self.spawner, self.router = engine, gateway, spawner, router
        self.worker_id = worker_id
        self.toolsets = toolsets if callable(toolsets) else dict(toolsets or {})
        self.clock = clock
        self._backoff: dict[str, float] = {}

    # ---- leasing ------------------------------------------------------------------------------

    def lease_next(self) -> str | None:
        with Worker._lease_lock, self.engine.begin() as c:
            cur = current_tick(c)
            if cur is None:
                return None
            tick = cur[1]
            slots = self.spawner.free_slots(c)
            queued = c.execute(text("""SELECT role, min(priority) AS p, min(created_ms) AS m FROM agent_tasks
                                       WHERE status = 'queued' AND (deadline_tick IS NULL OR deadline_tick >= :t)
                                       GROUP BY role ORDER BY p, m"""), {"t": tick}).all()
            for r in queued:
                if slots.get(r.role, 0) <= 0 or self._backoff.get(r.role, 0.0) > time.monotonic():
                    continue
                tid = db.lease_task(c, r.role, self.worker_id, tick, at_ms=self.clock())
                if tid:
                    return tid
        return None

    def renew(self, task_id: str) -> bool:
        with self.engine.begin() as c:
            return c.execute(text("""UPDATE agent_tasks SET lease_expires_ms = :now_ms + 120000
                                     WHERE task_id = :task_id AND lease_holder = :worker_id AND status = 'leased'"""),
                             {"now_ms": self.clock(), "task_id": task_id, "worker_id": self.worker_id}).rowcount == 1

    def run_once(self) -> str | None:
        tid = self.lease_next()
        if tid:
            self.process(tid)
        return tid

    # ---- one task -----------------------------------------------------------------------------

    def process(self, task_id: str) -> str:
        try:
            return self._process(task_id)
        except LostLease:
            _log("lost_lease", task_id=task_id)
            return "lost_lease"
        except Exception as e:  # a bug must fail the task, never kill the worker
            _log("task_crashed", task_id=task_id, error=f"{type(e).__name__}: {e}")
            with self.engine.begin() as c:
                c.execute(text("""UPDATE agent_tasks SET status = 'failed', finished_ms = :now
                                  WHERE task_id = :t AND lease_holder = :w AND status = 'leased'"""),
                          {"now": self.clock(), "t": task_id, "w": self.worker_id})
            return "failed"

    def _task(self, c, task_id: str) -> dict:
        return dict(c.execute(text("SELECT * FROM agent_tasks WHERE task_id = :t"), {"t": task_id}).one()._mapping)

    def _process(self, task_id: str) -> str:
        now = self.clock()
        with self.engine.begin() as c:
            task = self._task(c, task_id)
            epoch, tick = current_tick(c) or (0, int(task["built_at_tick"]))
            prompt = c.execute(text("SELECT system_text, schema_json FROM prompts WHERE prompt_id = :p AND version = :v"),
                               {"p": task["prompt_id"], "v": task["prompt_version"]}).first()
            if prompt is None:
                raise RuntimeError(f"prompt {task['prompt_id']} {task['prompt_version']} is missing")
            digest_text = digest.build(c, task, tick=tick, epoch=epoch, at_ms=now)
            brief = json.loads(task["brief_json"] or "{}")
            brief["digest"] = digest_text
            if c.execute(text("""UPDATE agent_tasks SET brief_json = :b, built_at_tick = :tick
                                 WHERE task_id = :t AND lease_holder = :w AND status = 'leased'"""),
                         {"b": db.dumps_json(brief), "tick": tick, "t": task_id, "w": self.worker_id}).rowcount != 1:
                raise LostLease(task_id)
        card = cards.card(task["prompt_id"])
        common = dict(task_id=task_id, role=task["role"], prompt_id=task["prompt_id"],
                      prompt_version=task["prompt_version"], model=task["model"], effort=task["effort"],
                      system_blocks=[{"type": "text", "text": prompt.system_text}],
                      messages=self._messages(task, card, digest_text, brief.get("inputs", {})),
                      schema=json.loads(prompt.schema_json), max_tokens=card.max_tokens,
                      priority=int(task["priority"]), canary=int(task["canary"]))
        toolset = (self.toolsets(task["prompt_id"], task) if callable(self.toolsets)
                   else self.toolsets.get(task["prompt_id"]))
        if card.looping and toolset:
            result = self.gateway.complete_with_tools(**common, tools=toolset[0], tool_impls=toolset[1],
                                                      max_tool_calls=card.tool_cap)
        else:
            result = self.gateway.complete_structured(**common)
        return self._finish(task_id, task["role"], result)

    def _messages(self, task: dict, card: cards.Card, digest_text: str, inputs: dict) -> list[dict]:
        """research/14 §6: round 2 continues the parent's conversation with one findings turn; round 3 is a fresh
        conversation with the per-message xhigh effort message after its first user turn (§1.1.1 c)."""
        first = [{"role": "user", "content": [{"type": "text", "text": digest_text}]}]
        n = int(task.get("fix_round") or 1)
        if not card.looping or n < 2:
            return first
        if n == 2 and task.get("parent_task_id"):
            with self.engine.connect() as c:
                tr = c.execute(text("SELECT transcript_json FROM agent_tasks WHERE task_id = :t"),
                               {"t": task["parent_task_id"]}).scalar()
            hist = json.loads(tr) if tr else []
            if hist and hist[-1].get("role") == "assistant":
                schema_name = prompt_assembly.SPECS[task["prompt_id"]].schema_name
                turn = (f'<findings round="{n - 1}">\n{inputs.get("findings", "")}\n</findings>\n'
                        f"Produce a new {schema_name} that addresses these findings.")
                return hist + [{"role": "user", "content": [{"type": "text", "text": turn}]}]
            return first
        return first + [{"role": "system", "content": [], "output_config": {"effort": "xhigh"}}]

    def _finish(self, task_id: str, role: str, result: GatewayResult) -> str:
        now = self.clock()
        args = {"t": task_id, "w": self.worker_id, "now": now, "cost": result.cost_usd}
        if result.status == "budget_blocked":
            self._backoff[role] = time.monotonic() + BUDGET_BACKOFF_S
            with self.engine.begin() as c:  # not the task's fault: give the attempt back
                c.execute(text("""UPDATE agent_tasks SET status = 'queued', lease_holder = NULL, lease_expires_ms = NULL,
                                  attempts = attempts - 1
                                  WHERE task_id = :t AND lease_holder = :w AND status = 'leased'"""), args)
            return "queued"
        if result.status == "api_error":
            with self.engine.begin() as c:
                c.execute(text("""UPDATE agent_tasks SET
                                  status = CASE WHEN attempts >= 3 THEN 'failed' ELSE 'queued' END,
                                  lease_holder = CASE WHEN attempts >= 3 THEN lease_holder ELSE NULL END,
                                  lease_expires_ms = CASE WHEN attempts >= 3 THEN lease_expires_ms ELSE NULL END,
                                  finished_ms = CASE WHEN attempts >= 3 THEN :now ELSE NULL END,
                                  cost_usd = cost_usd + :cost
                                  WHERE task_id = :t AND lease_holder = :w AND status = 'leased'"""), args)
                return c.execute(text("SELECT status FROM agent_tasks WHERE task_id = :t"), args).scalar_one()
        with self.engine.begin() as c:
            task = self._task(c, task_id)
            cur = current_tick(c)
            tick = cur[1] if cur else int(task["built_at_tick"])
            outcome = self.router.handle(c, task, result, tick=tick, at_ms=now)
            res = c.execute(text("""UPDATE agent_tasks SET status = :s, result_json = :r, transcript_json = :tr,
                                    result_applied = :a, cost_usd = cost_usd + :cost, in_tok = in_tok + :i,
                                    out_tok = out_tok + :o, cache_read_tok = cache_read_tok + :cr, finished_ms = :now
                                    WHERE task_id = :t AND lease_holder = :w AND status = 'leased'"""),
                            {**args, "s": outcome.task_status,
                             "r": db.dumps_json(result.output) if result.output is not None else None,
                             "tr": db.dumps_json(result.transcript), "a": int(outcome.applied),
                             "i": result.usage["in"], "o": result.usage["out"], "cr": result.usage["cache_read"]})
            if res.rowcount != 1:
                raise LostLease(task_id)  # rolls back the router's writes too
        _log("task_finished", task_id=task_id, status=outcome.task_status, applied=outcome.applied,
             rejected_layer=outcome.rejected_layer, cost_usd=round(result.cost_usd, 6))
        return outcome.task_status


# ---- the process loop ----------------------------------------------------------------------------

async def run(engine: Engine, gateway: Gateway, *, n_workers: int = cards.GLOBAL_CONCURRENCY, poll_s: float = 0.5,
              max_seconds: float | None = None, stop_when: Callable[[], bool] | None = None,
              toolsets=None) -> None:
    """Spawner rules every 1 s, lease sweep every 5 s, router housekeeping every 60 s, N workers."""
    spawner = Spawner()
    router = Router(spawner)
    base = f"{socket.gethostname()}:{os.getpid()}"
    if toolsets is None:
        toolsets = lambda prompt_id, task: tools.toolset_for(engine, prompt_id, task)  # noqa: E731
    workers = [Worker(engine, gateway, spawner, router, worker_id=f"{base}:w{i}", toolsets=toolsets)
               for i in range(n_workers)]
    stop = asyncio.Event()
    started = time.monotonic()
    last = {"sweep": float("-inf"), "hk": float("-inf"), "canary": float("-inf")}

    def control_once() -> None:
        now = time.monotonic()
        with engine.begin() as c:
            cur = current_tick(c)
            if cur is None:
                return
            spawner.run_rules(c)
            if now - last["sweep"] >= 5.0:
                spawner.sweep_expired(c)
                spawner.expire_stale(c, tick=cur[1])
                router.housekeeping_5s(c, tick=cur[1])
                last["sweep"] = now
            if now - last["hk"] >= 60.0:
                router.housekeeping(c, tick=cur[1])
                last["hk"] = now
            if now - last["canary"] >= 1200.0:
                if db.policy_param(c, "tier2_unlocked"):
                    router.run_scheduled_canary(c, tick=cur[1])
                    last["canary"] = now

    async def control_loop() -> None:
        while not stop.is_set():
            try:
                await asyncio.to_thread(control_once)
            except Exception as e:  # keep the loop alive; the supervisor restarts us only on fatal errors
                _log("control_error", error=f"{type(e).__name__}: {e}")
            if stop_when and await asyncio.to_thread(stop_when):
                stop.set()
            if max_seconds is not None and time.monotonic() - started > max_seconds:
                stop.set()
            await asyncio.sleep(min(1.0, poll_s * 2))

    async def renew_loop(w: Worker, tid: str) -> None:
        while True:
            await asyncio.sleep(RENEW_EVERY_S)
            await asyncio.to_thread(w.renew, tid)

    async def worker_loop(w: Worker) -> None:
        while not stop.is_set():
            tid = await asyncio.to_thread(w.lease_next)
            if tid is None:
                await asyncio.sleep(poll_s)
                continue
            renewer = asyncio.create_task(renew_loop(w, tid))
            try:
                await asyncio.to_thread(w.process, tid)
            finally:
                renewer.cancel()

    await asyncio.gather(control_loop(), *(worker_loop(w) for w in workers))
