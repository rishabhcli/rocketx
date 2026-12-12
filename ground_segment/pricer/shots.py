"""The pricer's three Called Shots kinds (research/13 §10.4, research/15 §3).

The pricer builds the arguments; registration goes through S2's PredictionLedger
(ground_segment/twin/ledger.py, insert-only, idempotent on kind+subject+metric) with the
pricer's own engine. If registration fails, the shot stays pending and is retried.
"""
from __future__ import annotations

from . import payback as pb

# [E2] duty band per lane: the asset_revenue range spans the duty we expect to hold.
# Duty band per orbit for the real kit: ~10% below the bus-check duty up to it.
DUTY_BAND = {"leo": (pb.LEO_DUTY * 0.9, pb.LEO_DUTY), "geo": (pb.GEO_DUTY * 0.9, pb.GEO_DUTY)}


def asset_revenue(assembly_id: str, orbit: str, n_dishes: int, q_rival: float, q_cap: float,
                  basis_key: str, *, coverage=None) -> dict:
    """At the first DEPLOYED/OPERATING: mean revenue/tick over the first 30 OPERATING ticks."""
    lo_duty, hi_duty = DUTY_BAND[orbit]
    def estimate(duty):
        q = pb.CLUSTER_PFLOPS * duty
        fraction = pb.pass_fraction(n_dishes) if coverage is None else coverage
        return fraction * q * pb.export_price_compute(q + q_rival, q_cap)
    lo, hi = estimate(lo_duty), estimate(hi_duty)
    return {"kind": "asset_revenue", "subject_ref": f"asset:{assembly_id}", "metric": "revenue_per_tick_usd",
            "unit": "usd_per_tick", "lo": round(min(lo, hi) * 0.9, 2), "hi": round(max(lo, hi) * 1.1, 2),
            "point": round((lo + hi) / 2, 2), "basis_ref": f"metric:payback:{basis_key}", "due_tick": None}


def payback_shot(mission_id: str, payback_ticks: float, made_tick: int, basis_key: str) -> dict:
    """At each capex start: [E3] payback x (0.75, 1.25); due_tick = made_tick + hi."""
    lo, hi = payback_ticks * 0.75, payback_ticks * 1.25
    return {"kind": "payback", "subject_ref": f"mission:{mission_id}", "metric": "payback_ticks", "unit": "ticks",
            "lo": round(lo, 1), "hi": round(hi, 1), "point": round(payback_ticks, 1),
            "basis_ref": f"metric:payback:{basis_key}", "due_tick": made_tick + int(round(hi))}


def nev_experiment(experiment_id: str, lo: float, hi: float, point: float, nev_tick: int) -> dict:
    return {"kind": "nev_experiment", "subject_ref": f"experiment:{experiment_id}", "metric": "delta_nev_usd",
            "unit": "usd", "lo": round(lo, 2), "hi": round(hi, 2), "point": round(point, 2),
            "basis_ref": f"metric:nev@{nev_tick}", "due_tick": None}


def _ledger_cls():
    from ground_segment.twin.ledger import PredictionLedger   # S2 (Blar); insert-only, idempotent
    return PredictionLedger


def register(shot: dict, engine=None) -> bool:
    """Register through S2's PredictionLedger with the pricer's own engine. False (keep pending) if the
    ledger can't be imported or the insert fails; registration never blocks the pricer."""
    try:
        ledger = _ledger_cls()(engine=engine)
        ledger.register(shot["kind"], shot["subject_ref"], shot["metric"], shot["unit"],
                        shot["lo"], shot["hi"], shot["point"], shot["basis_ref"], shot["due_tick"])
        return True
    except ImportError:
        return False
    except Exception:   # noqa: BLE001 - keep the shot pending and retry next pass
        return False
