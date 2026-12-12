"""What the qualify_program reducer reads, and the review signals it consumes (research/13 sections 7, 7.1, 10.3).

The reducer stays pure; the executor calls these while building its world. They read rows other single writers
own (programs, qual_results, twin_runs, twin_calibrations: the twin pipeline; reviews, patches, site_patches: the
router) and write only daemon tables (wf_signals).
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

log = logging.getLogger("daemon.qualify")


def _loads(s: str | None) -> dict:
    try:
        v = json.loads(s or "{}")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def sweep_wind_shear_ms(conn: Connection, program_hash: str) -> float | None:
    """The wind shear the newest G2 sweep ran at, so the seeded stand runs match the hitl_seeded shots (section 10.4:
    min/max of the 50-seed sweep at the stand's wind_shear_ms). Read from twin_runs.summary_json inputs.wind_shear_ms
    of the G2 row's run_ref, as ground_segment/twin/api.py run_flight records it; S2's ledger.register_hitl_shots
    registers hitl_seeded from that same G2 run and expects the stand request to send its shear."""
    ref = conn.execute(text("""
        SELECT run_ref FROM qual_results
        WHERE program_hash = :h AND gate = 'G2' AND status = 'done' AND run_ref IS NOT NULL
        ORDER BY created_ms DESC, qual_id DESC LIMIT 1"""), {"h": program_hash}).scalar_one_or_none()
    if ref is None:
        return None
    summary = conn.execute(text("SELECT summary_json FROM twin_runs WHERE run_id = :r"), {"r": ref}).scalar_one_or_none()
    shear = _loads(summary).get("inputs", {}).get("wind_shear_ms")
    return float(shear) if isinstance(shear, (int, float)) else None


def live_wind_shear_ms(conn: Connection) -> float | None:
    v = conn.execute(text("SELECT home_wind_shear_ms FROM telemetry ORDER BY stream_epoch DESC, tick DESC LIMIT 1")
                     ).scalar_one_or_none()
    return float(v) if v is not None else None
