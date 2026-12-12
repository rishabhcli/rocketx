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

PARKED_SQL = {"patch": "SELECT 1 FROM patches WHERE patch_id = :s AND status = 'parked'",
              "site_patch": "SELECT 1 FROM site_patches WHERE patch_id = :s AND status = 'parked'"}


def _loads(s: str | None) -> dict:
    try:
        v = json.loads(s or "{}")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def record_review_signals(conn: Connection, wf) -> list[str]:
    """Section 7: each router-written review of a qualifying program becomes one wf_signals row ('review',
    dedupe_key = the review id). A review names its program as subject_kind 'program' + program_hash (human
    programs, rv:program:<hash>:1) or 'patch' / 'site_patch' + programs.patch_ref. Canary reviews never signal.
    'parked' records whether the router parked the patch (after fix round 3), which turns a reject into PARKED."""
    rows = conn.execute(text("""
        SELECT m.mission_id, r.review_id, r.decision, r.subject_kind, r.subject_id
        FROM missions m
        JOIN programs p ON m.subject_ref = 'program:' || p.program_hash
        JOIN reviews r ON r.canary = 0
             AND ((r.subject_kind = 'program' AND r.subject_id = p.program_hash)
               OR (r.subject_kind IN ('patch', 'site_patch') AND r.subject_id = p.patch_ref))
        WHERE m.workflow = 'qualify_program' AND m.canary = 0 AND m.state NOT IN ('RELEASED', 'REJECTED', 'PARKED')
          AND NOT EXISTS (SELECT 1 FROM wf_signals s WHERE s.dedupe_key = r.review_id)
        ORDER BY r.created_ms, r.review_id""")).mappings().all()
    out = []
    for r in rows:
        sql = PARKED_SQL.get(r["subject_kind"])
        parked = sql is not None and conn.execute(text(sql), {"s": r["subject_id"]}).first() is not None
        payload = {"review_id": r["review_id"], "decision": r["decision"], "subject_kind": r["subject_kind"],
                   "subject_id": r["subject_id"], "parked": parked}
        if wf.signal(conn, r["mission_id"], "review", payload, dedupe_key=r["review_id"]):
            out.append(r["review_id"])
            log.info("review_signal mission=%s review=%s decision=%s", r["mission_id"], r["review_id"], r["decision"])
    return out


def locked_calibration(conn: Connection, blueprint_id: str | None) -> dict | None:
    """The newest 'locked' twin calibration for this blueprint. twin_calibrations has no blueprint column, so the
    link is hitl_qual_ref ('qual:Q-n', section 10.3) -> the G3 row -> its program's envelope blueprint_id.
    A calibration that resolves to another blueprint never counts. One whose hitl_qual_ref resolves to no program,
    or a program envelope without a blueprint, counts for any blueprint (Tier 1 flies one blueprint)."""
    rows = conn.execute(text("""
        SELECT c.calibration_id, c.locked_ms, p.envelope_json
        FROM twin_calibrations c
        LEFT JOIN qual_results q ON c.hitl_qual_ref = 'qual:' || q.qual_id OR c.hitl_qual_ref = q.qual_id
        LEFT JOIN programs p ON p.program_hash = q.program_hash
        WHERE c.verdict = 'locked'
        ORDER BY CASE WHEN c.locked_ms IS NULL THEN 1 ELSE 0 END, c.locked_ms DESC, c.created_ms DESC""")).mappings().all()
    for r in rows:
        bp = _loads(r["envelope_json"]).get("blueprint_id")
        if blueprint_id is None or bp is None or bp == blueprint_id:
            return {"calibration_id": r["calibration_id"], "locked_ms": r["locked_ms"], "blueprint_id": bp}
    return None


def g3_by_run(conn: Connection, program_hash: str) -> dict[str, dict]:
    """The pipeline's G3 rows for this program keyed by stand run id; newest wins. research/13 3.4.5 says
    run_ref = 'SR-n'; the S2 pipeline writes 'stand:SR-n'. Both are read."""
    out: dict[str, dict] = {}
    for r in conn.execute(text("""
            SELECT qual_id, run_ref, passed, scenario FROM qual_results
            WHERE program_hash = :h AND gate = 'G3' AND status = 'done' AND run_ref IS NOT NULL
            ORDER BY created_ms, qual_id"""), {"h": program_hash}).mappings():
        ref = r["run_ref"]
        out[ref.removeprefix("stand:")] = dict(r)
    return out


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
