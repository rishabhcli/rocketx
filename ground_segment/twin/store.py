"""S2-owned tables through the shared DB layer (research/13 §3.5): twin_runs (insert-only, atomic TR counter),
programs and qual_results (Q counter). Tables come from ground_segment/common/schema.sql via bootstrap.
"""
from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ground_segment.common.db import dumps_json, get_engine, make_engine, next_counter, now_ms

_by_url: dict[str, Engine] = {}


def engine_for(db_url: str | None = None) -> Engine:
    """The twin process engine from DB_URL, or an explicit URL (tests, CLI overrides)."""
    if db_url is None:
        return get_engine("twin")
    if db_url not in _by_url:
        _by_url[db_url] = make_engine(db_url)
    return _by_url[db_url]


def dispose(db_url: str) -> None:
    eng = _by_url.pop(db_url, None)
    if eng is not None:
        eng.dispose()


class TwinRunStore:
    def __init__(self, db_url: str | None = None):
        self.engine = engine_for(db_url)

    # ---- twin_runs ------------------------------------------------------------
    def insert(self, *, kind: str, program_hash: str, params: dict, seeds: list[int], calibration_id: str | None,
               summary: dict, requested_by_task: str | None) -> str:
        with self.engine.begin() as c:
            run_id = f"TR-{next_counter(c, 'TR')}"
            summary = {**summary, "run_id": run_id}
            c.execute(text(
                "INSERT INTO twin_runs (run_id, kind, program_hash, params_json, seeds_json, calibration_id, passed, "
                "pass_count, run_count, summary_json, requested_by_task, created_ms) VALUES (:run_id, :kind, "
                ":program_hash, :params_json, :seeds_json, :calibration_id, :passed, :pass_count, :run_count, "
                ":summary_json, :requested_by_task, :created_ms)"),
                {"run_id": run_id, "kind": kind, "program_hash": program_hash, "params_json": dumps_json(params),
                 "seeds_json": dumps_json(seeds), "calibration_id": calibration_id, "passed": int(summary["passed"]),
                 "pass_count": summary["pass_count"], "run_count": summary["run_count"],
                 "summary_json": dumps_json(summary), "requested_by_task": requested_by_task,
                 "created_ms": now_ms()})
        return run_id

    def get(self, run_id: str) -> dict | None:
        with self.engine.connect() as c:
            row = c.execute(text("SELECT summary_json FROM twin_runs WHERE run_id = :r"), {"r": run_id}).first()
        return json.loads(row[0]) if row else None

    # ---- programs ---------------------------------------------------------------
    def insert_human_program(self, *, program_hash: str, mode: str, phase: str, name: str, source_text: str,
                             params: dict, envelope: dict) -> str:
        """Insert a hand-written program (status 'draft', patch_ref 'human:<n>'). Raises on a duplicate hash."""
        with self.engine.begin() as c:
            if c.execute(text("SELECT 1 FROM programs WHERE program_hash = :h"), {"h": program_hash}).first():
                raise ValueError(f"program {program_hash} already exists; qualification results are per hash")
            n = c.execute(text("SELECT count(*) FROM programs WHERE patch_ref LIKE 'human:%'")).scalar_one() + 1
            c.execute(text(
                "INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                "parent_hash, patch_ref, status, created_ms) VALUES (:h, :mode, :phase, :name, :src, :params, :env, "
                "NULL, :ref, 'draft', :ms)"),
                {"h": program_hash, "mode": mode, "phase": phase, "name": name, "src": source_text,
                 "params": dumps_json(params), "env": dumps_json(envelope), "ref": f"human:{n}", "ms": now_ms()})
        return f"human:{n}"

    def insert_patch_program(self, *, program_hash: str, mode: str, phase: str, name: str, source_text: str,
                             params: dict, envelope: dict, parent_hash: str, patch_ref: str) -> bool:
        """A program built from a router-written patch or site patch (status 'draft', patch_ref = the patch id).
        False, and nothing written, if this patch already has its program or the hash already exists."""
        with self.engine.begin() as c:
            if c.execute(text("SELECT 1 FROM programs WHERE program_hash = :h OR patch_ref = :ref"),
                         {"h": program_hash, "ref": patch_ref}).first():
                return False
            c.execute(text(
                "INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                "parent_hash, patch_ref, status, created_ms) VALUES (:h, :mode, :phase, :name, :src, :params, :env, "
                ":parent, :ref, 'draft', :ms)"),
                {"h": program_hash, "mode": mode, "phase": phase, "name": name, "src": source_text,
                 "params": dumps_json(params), "env": dumps_json(envelope), "parent": parent_hash, "ref": patch_ref,
                 "ms": now_ms()})
        return True

    def set_program_status(self, program_hash: str, status: str) -> None:
        with self.engine.begin() as c:
            c.execute(text("UPDATE programs SET status = :s WHERE program_hash = :h"), {"s": status, "h": program_hash})

    # ---- qual_results -----------------------------------------------------------
    def insert_qual(self, *, program_hash: str, gate: str, mode: str, passed: bool, run_ref: str | None,
                    metrics: dict, scenario: str | None = None, cost_usd: float = 0.0) -> str:
        with self.engine.begin() as c:
            qual_id = f"Q-{next_counter(c, 'Q')}"
            tick = c.execute(text("SELECT last_tick FROM stream_cursor WHERE id = 1")).scalar_one_or_none()
            c.execute(text(
                "INSERT INTO qual_results (qual_id, program_hash, gate, mode, scenario, passed, status, run_ref, "
                "metrics_json, cost_usd, created_tick, created_ms) VALUES (:q, :h, :gate, :mode, :scenario, :passed, "
                "'done', :run_ref, :metrics, :cost, :tick, :ms)"),
                {"q": qual_id, "h": program_hash, "gate": gate, "mode": mode, "scenario": scenario,
                 "passed": int(passed), "run_ref": run_ref, "metrics": dumps_json(metrics), "cost": cost_usd,
                 "tick": int(tick or 0), "ms": now_ms()})
        return qual_id
