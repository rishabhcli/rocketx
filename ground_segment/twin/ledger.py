"""Called Shots: the PredictionLedger (research/13 §10.4) and the S2 registration hooks.

Insert-only. Rows get ids from the atomic PR counter; registration is idempotent on (kind, subject_ref, metric).
Only the grader (S5's ground_segment/pricer/grader.py, run by the twin process) updates the grade columns.
Registration never blocks the action it predicts: hooks log and return [] on any error (§10.4 invariant 4).
"""
from __future__ import annotations

import logging
import math

from sqlalchemy import text

from ground_segment.common.db import next_counter, now_ms

from .store import engine_for

log = logging.getLogger(__name__)

UNITS = {"apoapsis_km": "km", "periapsis_km": "km", "max_q_kpa": "kpa", "orbit_ok": "bool"}
APSIS_TOL_KM = 2.0      # research/13 §10.3: SECO apsides within 2 km
MAX_Q_TOL_FRAC = 0.03   # research/13 §10.3: peak Q within 3%


def current_tick(conn) -> int:
    tick = conn.execute(text("SELECT last_tick FROM stream_cursor WHERE id = 1")).scalar_one_or_none()
    return int(tick or 0)


class PredictionLedger:
    def __init__(self, db_url: str | None = None, engine=None):
        """engine: a caller's own engine (the pricer passes its DB_URL engine); else db_url or the twin's DB_URL."""
        self.engine = engine if engine is not None else engine_for(db_url)

    def register(self, kind: str, subject_ref: str, metric: str, unit: str, lo: float, hi: float,
                 point: float | None, basis_ref: str, due_tick: int | None = None) -> str:
        """Insert one 'open' row stamped with the current tick; returns its PR-n (the existing id on a repeat)."""
        if lo > hi:
            raise ValueError(f"lo {lo} > hi {hi} for {kind} {subject_ref} {metric}")
        with self.engine.begin() as c:
            existing = c.execute(text("SELECT prediction_id FROM predictions WHERE kind = :k AND subject_ref = :s "
                                      "AND metric = :m"), {"k": kind, "s": subject_ref, "m": metric}).scalar()
            if existing:
                return existing
            pid = f"PR-{next_counter(c, 'PR')}"
            c.execute(text(
                "INSERT INTO predictions (prediction_id, kind, subject_ref, metric, unit, point_value, lo_value, "
                "hi_value, basis_ref, made_tick, made_ms, due_tick, status) VALUES (:p, :k, :s, :m, :u, :pt, :lo, "
                ":hi, :b, :tick, :ms, :due, 'open')"),
                {"p": pid, "k": kind, "s": subject_ref, "m": metric, "u": unit, "pt": point, "lo": lo, "hi": hi,
                 "b": basis_ref, "tick": current_tick(c), "ms": now_ms(), "due": due_tick})
        return pid

    def grade_pending(self, now_tick: int) -> int:
        from ground_segment.pricer.grader import grade_once   # S5 owns the grader
        return grade_once(self.engine, now_tick)


# ---------------------------------------------------------------------------
# shot ranges from twin summaries (research/14 §5.3 shape)
# ---------------------------------------------------------------------------
def nominal_shots(seed0: dict) -> list[tuple[str, float, float, float]]:
    """hitl_nominal: point = twin seed 0; lo/hi = point -/+ the §10.3 tolerance. (metric, lo, hi, point)."""
    orbit = 1.0 if seed0.get("outcome") == "orbit" else 0.0
    out = [("orbit_ok", orbit, orbit, orbit)]
    if orbit:
        peri, apo = seed0["periapsis_m"] / 1e3, seed0["apoapsis_m"] / 1e3
        q = seed0["peak_q_pa"] / 1e3
        out += [("apoapsis_km", apo - APSIS_TOL_KM, apo + APSIS_TOL_KM, apo),
                ("periapsis_km", peri - APSIS_TOL_KM, peri + APSIS_TOL_KM, peri),
                ("max_q_kpa", q * (1 - MAX_Q_TOL_FRAC), q * (1 + MAX_Q_TOL_FRAC), q)]
    return [(m, round(lo, 3), round(hi, 3), round(p, 3)) for m, lo, hi, p in out]


def sweep_shots(seeds: list[dict]) -> list[tuple[str, float, float, None]]:
    """hitl_seeded, weather_go, flight: min/max over the sweep's seeds. orbit_ok is 1 only if every seed made orbit."""
    orbit = [r for r in seeds if r.get("outcome") == "orbit"]
    lo = 1.0 if seeds and len(orbit) == len(seeds) else 0.0   # every seed made orbit
    hi = 1.0 if orbit else 0.0                                   # at least one did
    out: list[tuple[str, float, float, None]] = [("orbit_ok", lo, hi, None)]
    if orbit:
        apo = [r["apoapsis_m"] / 1e3 for r in orbit if r.get("apoapsis_m") is not None and math.isfinite(r["apoapsis_m"])]
        peri = [r["periapsis_m"] / 1e3 for r in orbit]
        q = [r["peak_q_pa"] / 1e3 for r in orbit]
        if apo:
            out.append(("apoapsis_km", round(min(apo), 3), round(max(apo), 3), None))
        out += [("periapsis_km", round(min(peri), 3), round(max(peri), 3), None),
                ("max_q_kpa", round(min(q), 3), round(max(q), 3), None)]
    return out


def _register_all(ledger: PredictionLedger, kind: str, subject_ref: str, shots, basis_ref: str,
                  due_tick: int | None = None) -> list[str]:
    return [ledger.register(kind, subject_ref, m, UNITS[m], lo, hi, pt, basis_ref, due_tick)
            for m, lo, hi, pt in shots]


# ---------------------------------------------------------------------------
# hooks
# ---------------------------------------------------------------------------
def register_hitl_shots(program_hash: str, g1_summary: dict, g1_run: str, g2_summary: dict, g2_run: str,
                        db_url: str | None = None) -> list[str]:
    """When G2 passes, so before any G3 stand call: hitl_nominal (seed 0) and hitl_seeded (seeds 1-3).
    The stand request must send the same wind_shear_ms the G2 sweep used (research/13 §10.4)."""
    try:
        ledger = PredictionLedger(db_url)
        seed0 = next(r for r in g1_summary["seeds"] if r["seed"] == 0)
        ids = _register_all(ledger, "hitl_nominal", f"program:{program_hash}:seed0", nominal_shots(seed0),
                            f"twin:{g1_run}")
        seeded = sweep_shots(g2_summary["seeds"])
        for seed in (1, 2, 3):
            ids += _register_all(ledger, "hitl_seeded", f"program:{program_hash}:seed{seed}", seeded, f"twin:{g2_run}")
        return ids
    except Exception:   # never block qualification
        log.exception("hitl shot registration failed for %s", program_hash)
        return []


def register_sweep_shots(kind: str, subject_ref: str, run_id: str, db_url: str | None = None) -> list[str]:
    """`flight` at GO (subject batch:m:<mission>:launch:<n>) and `weather_go` before a caution stand call
    (subject stand:SR-n): min/max of the 50-seed twin run `run_id` at the live (or caution) shear."""
    if kind not in ("flight", "weather_go"):
        raise ValueError(f"register_sweep_shots does not register {kind!r}")
    try:
        from .store import TwinRunStore
        summary = TwinRunStore(db_url).get(run_id)
        if summary is None:
            raise LookupError(f"unknown twin run {run_id}")
        return _register_all(PredictionLedger(db_url), kind, subject_ref, sweep_shots(summary["seeds"]),
                             f"twin:{run_id}")
    except Exception:
        log.exception("%s shot registration failed for %s", kind, subject_ref)
        return []
