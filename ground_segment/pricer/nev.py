"""NEV samples and NEV attribution experiments (research/02 §6, research/13 §3.4.4).

nev_samples: one row per tick, built from the latest whoami (NEV, off-Earth assets)
and the tick's telemetry_pulse (cash, debt, revenue counters).
nev_experiments: six controlled actions that measure how NEV appraises things.
Each experiment is also a Called Shot (kind nev_experiment, see shots.py).
Field names in whoami are [CONFIRM] against /v1/schema; lookups are in _num().
"""
from __future__ import annotations

import json
from dataclasses import dataclass


def _num(d: dict | None, *keys) -> float | None:
    for k in keys:
        if d and d.get(k) is not None:
            try:
                return float(d[k])
            except (TypeError, ValueError):
                return None
    return None


def build_sample(tick: int, whoami: dict | None, telemetry: dict | None) -> dict | None:
    """A nev_samples row, or None if we don't know NEV for this tick yet."""
    nev = _num(whoami, "net_economic_value", "nev", "nev_usd")
    if nev is None:
        return None
    cash = _num(telemetry, "cash_usd", "cash") if telemetry else None
    if cash is None:
        cash = _num(whoami, "cash_usd", "cash")
    debt = _num(telemetry, "credit_debt_usd", "credit_debt") if telemetry else None
    if debt is None:
        debt = _num(whoami, "credit_debt", "credit_debt_usd", "debt") or 0.0
    compute = _num(telemetry, "orbital_compute_revenue_usd") if telemetry else None
    power = _num(telemetry, "beamed_power_revenue_usd") if telemetry else None
    lanes = {"b_compute": compute or 0.0, "c_energy": power or 0.0}
    return {"tick": int(tick), "nev_usd": nev, "cash_usd": cash if cash is not None else 0.0,
            "debt_usd": debt, "off_earth_assets_usd": _num(whoami, "physical_off_earth_assets_value"),
            "compute_revenue_cum_usd": compute, "power_revenue_cum_usd": power,
            "lane_breakdown_json": json.dumps(lanes, sort_keys=True, separators=(",", ":"))}


@dataclass(frozen=True)
class Experiment:
    n: int
    hypothesis: str
    # Predicted dNEV as a fraction of the action's spend, and the +/- band (02 §6: +/- 5% of spend).
    predicted_frac_of_spend: float
    band_frac_of_spend: float = 0.05
    after_first_flight: bool = False

    @property
    def experiment_id(self) -> str:
        return f"NX-{self.n}"

    def band(self, spend_usd: float) -> tuple[float, float, float]:
        """(lo, hi, point) dNEV in USD for a given spend."""
        point = self.predicted_frac_of_spend * spend_usd
        half = self.band_frac_of_spend * spend_usd
        return point - half, point + half, point


EXPERIMENTS = {
    1: Experiment(1, "Starting snapshot: NEV equals cash at match start (no assets appraised yet)", 0.0, 0.0),
    2: Experiment(2, "Fuel bought on Earth and held in tanks is appraised at mid: dNEV ~ -7% of spend "
                     "(spread and fees)", -0.07),
    3: Experiment(3, "An Earth-built kit/assembly is appraised near build cost: dNEV ~ -7% of spend", -0.07,
                  0.05, True),
    4: Experiment(4, "A spent upper stage in LEO adds no off-Earth infrastructure value", 0.0, 0.05, True),
    5: Experiment(5, "An active off-Earth asset is appraised at 1.10x build cost: dNEV ~ +10% of build cost",
                  0.10, 0.05, True),
    6: Experiment(6, "Our small Earth spot buy does not move public spot prices for other teams "
                     "(dNEV ~ -7% of spend, price unchanged)", -0.07, 0.05, True),
}


def start_row(exp: Experiment, action_ref: str, tick: int, nev_before: float) -> dict:
    return {"experiment_id": exp.experiment_id, "hypothesis": exp.hypothesis, "action_ref": action_ref,
            "start_tick": tick, "nev_before_usd": nev_before}


def verdict(delta: float, lo: float, hi: float, tolerance_usd: float = 1.0) -> str:
    """Pricer's own read of the experiment (the Called Shots grader grades the prediction separately)."""
    if lo - tolerance_usd <= delta <= hi + tolerance_usd:
        return "confirmed"
    span = max(hi - lo, tolerance_usd)
    return "refuted" if abs(delta - (lo + hi) / 2) > 2 * span else "inconclusive"
