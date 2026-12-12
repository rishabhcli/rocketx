"""Shared helpers for tests/agents (a plain module, not conftest, so names stay unique across folders)."""
from __future__ import annotations

from sqlalchemy import text

from ground_segment.agents import cards
from ground_segment.common import db

T0_MS = 1_765_000_000_000


def make_engine(tmp_path):
    eng = db.make_engine(f"sqlite:///{tmp_path / 't.db'}")
    db.bootstrap(eng)
    return eng


def release_prompt(conn, prompt_id: str, version: str = "v1", system_text: str = "frozen prefix",
                   schema: dict | None = None) -> None:
    c = cards.card(prompt_id)
    conn.execute(text("""
        INSERT INTO prompts (prompt_id, version, active, model, effort, system_text, schema_json, sha256, created_ms)
        VALUES (:p, :v, 1, :m, :e, :s, :sj, 'x', :t)"""),
        {"p": prompt_id, "v": version, "m": c.model, "e": c.effort, "s": system_text,
         "sj": db.dumps_json(schema or {"type": "object"}), "t": T0_MS})


def set_tick(conn, tick: int, epoch: int = 1) -> None:
    db.advance_cursor(conn, epoch, tick, tick, at_ms=T0_MS)
    conn.execute(text("UPDATE stream_cursor SET last_tick = :t, stream_epoch = :e WHERE id = 1"),
                 {"t": tick, "e": epoch})


def add_telemetry(conn, tick: int, cash: float = 1_000_000.0, clearance: str = "clear", epoch: int = 1) -> None:
    conn.execute(text("""
        INSERT INTO telemetry (stream_epoch, tick, seq, cash_usd, credit_debt_usd, home_clearance, payload_json)
        VALUES (:e, :t, :t, :c, 0, :cl, '{}')"""), {"e": epoch, "t": tick, "c": cash, "cl": clearance})


def tasks(conn) -> list[dict]:
    return [dict(r._mapping) for r in conn.execute(text("SELECT * FROM agent_tasks ORDER BY created_ms, task_id"))]
