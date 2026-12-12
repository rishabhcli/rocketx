"""twin_runs writer (insert-only), the atomic TR and Q counters, and the qualification tables (research/13 §3.2, §3.5).

Stdlib sqlite3 until the Phase 0 DB layer lands; then swap `_connect` for the shared get_engine("twin").
The CREATE statements are the research/13 DDL verbatim and are no-ops once bootstrap has made the tables.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

DDL = """
CREATE TABLE IF NOT EXISTS id_counters (
  counter_name  TEXT PRIMARY KEY,
  next_value    BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS twin_runs (
  run_id              TEXT PRIMARY KEY,
  kind                TEXT NOT NULL CHECK (kind IN ('flight_nominal', 'flight_sweep', 'site_scenario', 'site_sweep', 'calibration_replay')),
  program_hash        TEXT NOT NULL,
  params_json         TEXT NOT NULL,
  seeds_json          TEXT NOT NULL,
  calibration_id      TEXT,
  passed              INTEGER NOT NULL CHECK (passed IN (0, 1)),
  pass_count          INTEGER NOT NULL,
  run_count           INTEGER NOT NULL,
  summary_json        TEXT NOT NULL,
  requested_by_task   TEXT,
  created_ms          BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS programs (
  program_hash         TEXT PRIMARY KEY,
  mode                 TEXT NOT NULL CHECK (mode IN ('flight', 'site')),
  phase                TEXT NOT NULL,
  name                 TEXT NOT NULL,
  source_text          TEXT NOT NULL,
  params_json          TEXT NOT NULL,
  envelope_json        TEXT NOT NULL,
  parent_hash          TEXT,
  patch_ref            TEXT,
  status               TEXT NOT NULL CHECK (status IN ('draft', 'qualifying', 'released', 'rejected', 'retired')),
  created_ms           BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS qual_results (
  qual_id         TEXT PRIMARY KEY,
  program_hash    TEXT NOT NULL,
  gate            TEXT NOT NULL CHECK (gate IN ('G0', 'G1', 'G2', 'G2R', 'G3', 'G4')),
  mode            TEXT NOT NULL CHECK (mode IN ('flight', 'site')),
  scenario        TEXT,
  passed          INTEGER NOT NULL CHECK (passed IN (0, 1)),
  status          TEXT NOT NULL CHECK (status IN ('done', 'superseded')),
  run_ref         TEXT,
  metrics_json    TEXT NOT NULL,
  cost_usd        DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_tick    BIGINT NOT NULL,
  created_ms      BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qual_results_program ON qual_results (program_hash, gate);
INSERT INTO id_counters (counter_name, next_value) VALUES ('TR', 1) ON CONFLICT (counter_name) DO NOTHING;
INSERT INTO id_counters (counter_name, next_value) VALUES ('Q', 1) ON CONFLICT (counter_name) DO NOTHING;
"""


def sqlite_path(db_url: str | None = None) -> Path:
    url = db_url or os.environ.get("DB_URL", "sqlite:///data/gs.db")
    if not url.startswith("sqlite:///"):
        raise RuntimeError(f"twin store supports sqlite:/// URLs until the shared DB layer lands, got {url.split(':')[0]}")
    return Path(url[len("sqlite:///"):])


class TwinRunStore:
    def __init__(self, db_url: str | None = None):
        self.path = sqlite_path(db_url)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = self._connect()
        try:
            con.executescript(DDL)
        finally:
            con.close()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA busy_timeout=5000")
        return con

    @staticmethod
    def next_id(con: sqlite3.Connection, counter: str) -> str:
        n = con.execute("UPDATE id_counters SET next_value = next_value + 1 WHERE counter_name = ? "
                        "RETURNING next_value - 1", (counter,)).fetchone()[0]
        return f"{counter}-{n}"

    def next_run_id(self, con: sqlite3.Connection) -> str:
        return self.next_id(con, "TR")

    def insert(self, *, kind: str, program_hash: str, params: dict, seeds: list[int], calibration_id: str | None,
               summary: dict, requested_by_task: str | None) -> str:
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            run_id = self.next_run_id(con)
            summary = {**summary, "run_id": run_id}
            con.execute(
                "INSERT INTO twin_runs (run_id, kind, program_hash, params_json, seeds_json, calibration_id, passed, "
                "pass_count, run_count, summary_json, requested_by_task, created_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, kind, program_hash, json.dumps(params, sort_keys=True), json.dumps(seeds), calibration_id,
                 int(summary["passed"]), summary["pass_count"], summary["run_count"], json.dumps(summary),
                 requested_by_task, int(time.time() * 1000)))
            con.execute("COMMIT")
            return run_id
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def get(self, run_id: str) -> dict | None:
        con = self._connect()
        try:
            row = con.execute("SELECT summary_json FROM twin_runs WHERE run_id = ?", (run_id,)).fetchone()
        finally:
            con.close()
        return json.loads(row[0]) if row else None
