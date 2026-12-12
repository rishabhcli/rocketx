"""The daemon's 1 Hz loop: hold the lease, correlate receipts, expand directives, advance missions, send batches (research/10 section 2.1).

No HTTP happens unless DISPATCH_ENABLED=1 AND this process holds the 'daemon' lease. Receipt
correlation and the admin route read and write only the DB.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time

import httpx
from sqlalchemy.engine import Engine

from ground_segment.common import db
from ground_segment.daemon import approvals, directives, durable_engine, receipts, stands
from ground_segment.daemon.admin import current_tick, make_app
from ground_segment.daemon.dispatcher import Dispatcher, adopt_inflight
from ground_segment.daemon.executor import Executor

log = logging.getLogger("daemon")

LEASE_NAME = "daemon"
LEASE_TTL_MS = 5000


def holder_id(boot_ms: int | None = None) -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{boot_ms if boot_ms is not None else db.now_ms()}"


class Daemon:
    def __init__(self, engine: Engine, dispatcher: Dispatcher, holder: str, stand_runner=None):
        self.engine = engine
        self.dispatcher = dispatcher
        self.holder = holder
        self.fencing_token: int | None = None
        self.executor = Executor(dispatch_enabled=dispatcher.dispatch_enabled)
        self.stand_runner = stand_runner or stands.StandRunner(engine, dispatcher.http,
                                                               dispatch_enabled=dispatcher.dispatch_enabled)
        self.durable = durable_engine.from_env(engine)   # DURABLE_WORKFLOW_MODE=durable: launch_mission runs on Durable

    def tick_once(self) -> dict:
        with self.engine.begin() as c:
            token = db.acquire_lease(c, LEASE_NAME, self.holder, ttl_ms=LEASE_TTL_MS)
            tick = current_tick(c)
        if token != self.fencing_token:
            log.info("lease %s holder=%s fencing=%s", "acquired" if token is not None else "lost", self.holder, token)
            self.fencing_token = token
            if token is not None:   # takeover (restart, handover): re-send the old holder's in-flight batches
                with self.engine.begin() as c:
                    adopt_inflight(c, token)
        if token is None:
            return {"leader": False, "tick": tick}
        with self.engine.begin() as c:
            corr = receipts.correlate(c, tick)
        with self.engine.begin() as c:
            stands.mark_stale_submitted(c, tick)
            appr = approvals.sync(c, tick)
        with self.engine.begin() as c:
            expanded = directives.expand(c, tick)
        with self.engine.begin() as c:
            missions = self.executor.run(c, tick, token)
        if self.durable is not None:
            try:
                self.durable.tick()
            except Exception as e:  # Durable never stops the SQL engine
                log.warning("durable_tick_failed error=%r", e)
        stand_runs = [self.stand_runner.run(**r) for r in self.executor.stand_requests]
        sent = self.dispatcher.send_pending(tick, token)
        return {"leader": True, "tick": tick, "fencing": token, "correlation": corr, "approvals": appr,
                "directives": expanded, "missions": missions, "stand_runs": stand_runs, "sent": sent}

    def run_forever(self, period_s: float = 1.0) -> None:
        while True:
            started = time.monotonic()
            try:
                self.tick_once()
            except Exception as e:  # one bad tick never stops the loop
                log.exception("tick_failed error=%r", e)
            time.sleep(max(0.0, period_s - (time.monotonic() - started)))


def serve_admin(engine: Engine, listen: str) -> threading.Thread:
    import uvicorn
    host, _, port = listen.rpartition(":")
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError(f"ADMIN_LISTEN must be localhost, got {listen!r}")
    server = uvicorn.Server(uvicorn.Config(make_app(engine), host=host, port=int(port), log_level="warning"))
    t = threading.Thread(target=server.run, name="admin", daemon=True)
    t.start()
    return t


def build(engine: Engine, api_url: str | None, token: str | None, dispatch_enabled: bool) -> Daemon:
    http = None
    if dispatch_enabled:
        if not api_url or not token:
            raise RuntimeError("DISPATCH_ENABLED=1 needs SPACERACE_API_URL and SPACERACE_API_TOKEN")
        http = httpx.Client(base_url=api_url.rstrip("/"), timeout=20.0,
                            headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip",
                                     "X-Spacerace-Source": "daemon"})
    return Daemon(engine, Dispatcher(engine, http, dispatch_enabled=dispatch_enabled), holder_id())
