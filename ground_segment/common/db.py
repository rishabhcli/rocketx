"""Database layer shared by every process (research/13 section 3).

One engine per process. SQLite (WAL) locally and on a VM, Postgres on Azure.
Every statement is portable: SQLAlchemy Core text() with :name binds, the
section 3.2 upsert/lease/counter patterns, app-generated ids and times.
"""
from __future__ import annotations

import json
import pathlib
import re
import secrets
import time

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine

SCHEMA_PATH = pathlib.Path(__file__).with_name("schema.sql")

# One row per counter name, each with a single owning writer (research/13 section 3.5).
COUNTERS = ("A", "CAL", "CP", "D", "GP", "H", "KD", "L", "P", "PR", "Q", "QP", "R", "RU", "SP", "SR", "TR")

_engines: dict[str, Engine] = {}


# ---- helpers -----------------------------------------------------------------

def dumps_json(obj) -> str:
    """The one JSON encoding for *_json columns (sorted keys, compact) so LIKE membership works."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id(prefix: str, at_ms: int | None = None) -> str:
    """<prefix>-<13-digit epoch ms><8 hex>: time-sortable, no library."""
    return f"{prefix}-{(now_ms() if at_ms is None else at_ms):013d}{secrets.token_hex(4)}"


# ---- engine ------------------------------------------------------------------

def _sqlite_pragmas(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.execute("PRAGMA foreign_keys=OFF")
    cur.close()


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        _ensure_sqlite_dir(url)
        if url in ("sqlite://", "sqlite:///:memory:"):
            # In-RAM DB (schema tests only): one shared connection so every checkout sees the same DB.
            from sqlalchemy.pool import StaticPool
            eng = create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
        else:
            eng = create_engine(url, pool_size=1, max_overflow=0, connect_args={"timeout": 5})
        event.listen(eng, "connect", _sqlite_pragmas)
        with eng.connect() as c:
            v = c.exec_driver_sql("select sqlite_version()").scalar_one()
        if tuple(int(x) for x in v.split(".")[:2]) < (3, 35):
            raise RuntimeError(f"SQLite {v} < 3.35: RETURNING is required (research/13 section 3.1)")
        return eng
    return create_engine(url, pool_pre_ping=True)


def _ensure_sqlite_dir(url: str) -> None:
    path = url.split("///", 1)[-1] if "///" in url else ""
    if path and path != ":memory:" and not url.endswith("sqlite://"):
        pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)


def get_engine(process_name: str, url: str | None = None) -> Engine:
    """One engine per process, from DB_URL."""
    if process_name not in _engines:
        from . import config
        _engines[process_name] = make_engine(url or config.db_url())
    return _engines[process_name]


# ---- schema and seed ---------------------------------------------------------

def schema_statements() -> list[str]:
    """CREATE statements in file order, comments stripped (they may contain ':' which text() would bind)."""
    body = "\n".join(re.sub(r"--.*$", "", line) for line in SCHEMA_PATH.read_text().splitlines())
    return [s.strip() for s in body.split(";") if s.strip()]


def apply_schema(engine: Engine) -> int:
    stmts = schema_statements()
    with engine.begin() as c:
        for s in stmts:
            c.exec_driver_sql(s)
    return len(stmts)


# research/13 8.1 defaults, plus autonomy_level (PROPOSED: docs/proposals/R3-autonomy.md; 0 = today's contract).
POLICY_SEED = """
INSERT INTO policy_params (param_name, param_value, min_value, max_value, set_by, directive_id, updated_ms) VALUES
  ('reserve_floor_usd', 600000, 400000, 2000000, 'default', NULL, :now_ms),
  ('per_mission_cap_usd', 1500000, 100000, 2500000, 'default', NULL, :now_ms),
  ('hitl_usd_per_hour', 40000, 0, 80000, 'default', NULL, :now_ms),
  ('credit_max_payback_ticks', 600, 200, 1200, 'default', NULL, :now_ms),
  ('capex_max_payback_ticks', 600, 200, 1200, 'default', NULL, :now_ms),
  ('llm_usd_per_hour_soft', 40, 10, 80, 'default', NULL, :now_ms),
  ('llm_usd_per_hour_hard', 60, 10, 80, 'default', NULL, :now_ms),
  ('stale_data_ticks', 10, 10, 10, 'default', NULL, :now_ms),
  ('strategist_cadence_s', 90, 60, 300, 'default', NULL, :now_ms),
  ('halt', 0, 0, 1, 'default', NULL, :now_ms),
  ('tier2_unlocked', 0, 0, 1, 'default', NULL, :now_ms),
  ('r6_caution_go', 0, 0, 1, 'default', NULL, :now_ms),
  ('lane_weight_a_launch', 0.3, 0, 1, 'default', NULL, :now_ms),
  ('lane_weight_b_compute', 0.7, 0, 1, 'default', NULL, :now_ms),
  ('lane_weight_c_energy', 0, 0, 1, 'default', NULL, :now_ms),
  ('autonomy_level', 0, 0, 2, 'default', NULL, :now_ms)
ON CONFLICT (param_name) DO NOTHING
"""


def seed(engine: Engine, at_ms: int | None = None) -> None:
    """Idempotent: counters start at 1, policy_params get the research/13 8.1 defaults."""
    t = now_ms() if at_ms is None else at_ms
    with engine.begin() as c:
        for name in COUNTERS:
            c.execute(text("INSERT INTO id_counters (counter_name, next_value) VALUES (:n, 1) "
                           "ON CONFLICT (counter_name) DO NOTHING"), {"n": name})
        c.execute(text(POLICY_SEED), {"now_ms": t})


def bootstrap(engine: Engine) -> None:
    apply_schema(engine)
    seed(engine)


# ---- research/13 section 3.2 patterns ----------------------------------------

def next_counter(conn: Connection, name: str) -> int:
    row = conn.execute(text("UPDATE id_counters SET next_value = next_value + 1 "
                            "WHERE counter_name = :counter_name RETURNING next_value - 1"),
                       {"counter_name": name}).first()
    if row is None:
        raise KeyError(f"unknown counter {name!r}")
    return int(row[0])


def advance_cursor(conn: Connection, stream_epoch: int, last_seq: int, last_tick: int, at_ms: int | None = None) -> None:
    """Monotonic within an epoch; a new epoch resets it."""
    conn.execute(text("""
        INSERT INTO stream_cursor (id, stream_epoch, last_seq, last_tick, updated_ms)
        VALUES (1, :stream_epoch, :last_seq, :last_tick, :now_ms)
        ON CONFLICT (id) DO UPDATE SET
          stream_epoch = excluded.stream_epoch,
          last_seq = excluded.last_seq,
          last_tick = excluded.last_tick,
          updated_ms = excluded.updated_ms
        WHERE excluded.stream_epoch <> stream_cursor.stream_epoch
           OR excluded.last_seq > stream_cursor.last_seq
    """), {"stream_epoch": stream_epoch, "last_seq": last_seq, "last_tick": last_tick,
           "now_ms": now_ms() if at_ms is None else at_ms})


def acquire_lease(conn: Connection, lease_name: str, holder: str, ttl_ms: int = 5000,
                  at_ms: int | None = None) -> int | None:
    """Acquire or renew. Returns the fencing token if we hold the lease, else None."""
    t = now_ms() if at_ms is None else at_ms
    conn.execute(text("INSERT INTO lease (lease_name, holder, expires_ms, fencing_token) "
                      "VALUES (:lease_name, '', 0, 0) ON CONFLICT (lease_name) DO NOTHING"),
                 {"lease_name": lease_name})
    res = conn.execute(text("""
        UPDATE lease
        SET fencing_token = CASE WHEN holder = :holder THEN fencing_token ELSE fencing_token + 1 END,
            holder = :holder,
            expires_ms = :now_ms + :ttl_ms
        WHERE lease_name = :lease_name
          AND (holder = :holder OR expires_ms < :now_ms)
    """), {"lease_name": lease_name, "holder": holder, "now_ms": t, "ttl_ms": ttl_ms})
    if res.rowcount != 1:
        return None
    return int(conn.execute(text("SELECT fencing_token FROM lease WHERE lease_name = :n"),
                            {"n": lease_name}).scalar_one())


def lease_task(conn: Connection, role: str, worker_id: str, tick: int, at_ms: int | None = None) -> str | None:
    """Agent task lease; the outer status check makes concurrent workers safe."""
    row = conn.execute(text("""
        UPDATE agent_tasks
        SET status = 'leased', lease_holder = :worker_id, lease_expires_ms = :now_ms + 120000, attempts = attempts + 1
        WHERE task_id = (
            SELECT task_id FROM agent_tasks
            WHERE status = 'queued' AND role = :role
              AND (deadline_tick IS NULL OR deadline_tick >= :tick)
            ORDER BY priority, created_ms
            LIMIT 1)
          AND status = 'queued'
        RETURNING task_id
    """), {"worker_id": worker_id, "now_ms": now_ms() if at_ms is None else at_ms, "role": role,
           "tick": tick}).first()
    return row[0] if row else None


def policy_param(conn: Connection, name: str) -> float | None:
    return conn.execute(text("SELECT param_value FROM policy_params WHERE param_name = :n"),
                        {"n": name}).scalar_one_or_none()
