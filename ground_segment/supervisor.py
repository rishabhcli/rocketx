"""Supervisor: one container, six children, HTTP on 0.0.0.0:8080 (research/10 2.2, research/13 2).

- Serves /status and / via S4's router (ground_segment.web.app:router) and its own /healthz.
- Starts python -m ground_segment.<child> for ingest, world, daemon, agents, twin, pricer,
  each with ONLY its env allowlist (common/config.py).
- Writes /tmp/gs/<child>.pid on every start (Kill It reads it).
- Restarts a child that exits: 1 s after the first exit, then 2, 5, 10 s backoff
  (reset after 60 s of healthy running).
- Logs one JSON line per start and exit.

Local knobs (supervisor's own env, never passed to children):
  SUPERVISOR_PORT (default 8080), SUPERVISOR_CHILDREN (comma list, default all six), GS_PID_DIR (default /tmp/gs).
"""
from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time

from .common import config

CHILDREN = ("ingest", "world", "daemon", "agents", "twin", "pricer")
BACKOFF_S = (1, 2, 5, 10)
HEALTHY_RESET_S = 60


def log(event: str, **kw) -> None:
    print(json.dumps({"ts_ms": int(time.time() * 1000), "event": event, **kw}, sort_keys=True), flush=True)


class Child:
    def __init__(self, name: str, pid_dir: pathlib.Path):
        self.name = name
        self.pid_dir = pid_dir
        self.proc: subprocess.Popen | None = None
        self.restarts = 0
        self.started_at = 0.0
        self.next_start_at = 0.0

    def start(self) -> None:
        env = config.child_env(self.name)
        self.proc = subprocess.Popen([sys.executable, "-m", f"ground_segment.{self.name}"], env=env,
                                     cwd=str(pathlib.Path(__file__).resolve().parents[1]))
        self.started_at = time.time()
        (self.pid_dir / f"{self.name}.pid").write_text(str(self.proc.pid))
        log("child_start", child=self.name, pid=self.proc.pid, restarts=self.restarts,
            env_keys=sorted(env))   # names only, never values

    def poll(self, now: float) -> None:
        if self.proc is None:
            if now >= self.next_start_at:
                self.start()
            return
        code = self.proc.poll()
        if code is None:
            if self.restarts and now - self.started_at > HEALTHY_RESET_S:
                self.restarts = 0
            return
        delay = BACKOFF_S[min(self.restarts, len(BACKOFF_S) - 1)]
        log("child_exit", child=self.name, pid=self.proc.pid, code=code, restart_in_s=delay)
        self.proc = None
        self.restarts += 1
        self.next_start_at = now + delay

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def state(self) -> dict:
        alive = self.proc is not None and self.proc.poll() is None
        return {"alive": alive, "pid": self.proc.pid if alive else None, "restarts": self.restarts}


def build_app(children: dict[str, Child]):
    from fastapi import FastAPI

    app = FastAPI(title="ground segment")
    try:
        from .web.app import router
        app.include_router(router)
    except Exception as e:   # S4's router failing to import must not take the supervisor down
        log("web_router_import_failed", error=repr(e))

    @app.get("/healthz")
    def healthz() -> dict:
        states = {n: c.state() for n, c in children.items()}
        return {"ok": all(s["alive"] for s in states.values()), "children": states}

    return app


def serve_http(app, port: int) -> threading.Thread:
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, name="http", daemon=True)
    t.start()
    return t


def bootstrap_db() -> None:
    """Create every table and seed counters/policy before any child starts (idempotent)."""
    from .common import db
    url = config.db_url()
    eng = db.make_engine(url)
    try:
        db.bootstrap(eng)
        log("db_bootstrapped", dialect=eng.dialect.name)
    finally:
        eng.dispose()


def main() -> int:
    if os.environ.get("SUPERVISOR_SKIP_DB_BOOTSTRAP") != "1":
        bootstrap_db()
    pid_dir = pathlib.Path(os.environ.get("GS_PID_DIR", "/tmp/gs"))
    pid_dir.mkdir(parents=True, exist_ok=True)
    names = [n.strip() for n in os.environ.get("SUPERVISOR_CHILDREN", ",".join(CHILDREN)).split(",") if n.strip()]
    children = {n: Child(n, pid_dir) for n in names}
    port = int(os.environ.get("SUPERVISOR_PORT", "8080"))
    serve_http(build_app(children), port)
    log("supervisor_start", port=port, children=names, pid=os.getpid())

    stopping = threading.Event()

    def _stop(signum, _frame):
        log("supervisor_stop", signal=signum)
        stopping.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    while not stopping.is_set():
        now = time.time()
        for c in children.values():
            c.poll(now)
        stopping.wait(0.25)
    for c in children.values():
        c.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
