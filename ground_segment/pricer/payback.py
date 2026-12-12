"""Payback calculator (research/13 §9.1-§9.2). Pure functions; the pricer process writes the rows.

Every number in a row's inputs_json carries its source: catalog | receipt:<...> |
macro@<tick> | assumed, so the Strategist and Reviewer can tell measured from guessed.
Formulas match research/calc/plan_math.py [E2]/[E3] (tests/pricer/test_pricer_payback.py).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

CLUSTER_PFLOPS = 4.5
COMPUTE_P_BASE = 620.0
ELASTICITY = 0.65
DISH_HALF_DEG = 118.0
PAD_DISH_CAPEX_USD = 900_000.0       # $650k pad + $250k dish (spec)
DISH_CAPEX_USD = 250_000.0

# Planning assumptions. The active controller limits duty to 1 even in continuous sunlight.
LEO_DUTY, GEO_DUTY = 0.88, 1.0
SSO_KEY = "cluster_sso_polar_duty0.88"
POWER_KEY = "power_scenario_2mwh"
PAD_BUILD_TICKS = 12
RECOVERY_TICKS = 600
SCHEDULED_END_TICK = 10_080  # observed match horizon, /v1/health.default_match_ticks
LEO_KEY, GEO_KEY = f"cluster_leo_duty{LEO_DUTY:.2f}", f"cluster_geo_duty{GEO_DUTY:.2f}"
CLUSTER_OPTIONS = ((LEO_KEY, LEO_DUTY), (GEO_KEY, GEO_DUTY))


def pass_fraction(n_dishes: int) -> float:
    """One dish sees a target 2*118/360 of the time; two dishes >= 124 deg apart see it always ([C1], [C2])."""
    return 2.0 * DISH_HALF_DEG / 360.0 if n_dishes <= 1 else 1.0


def junction(t_bus_k: float) -> float:
    """Compute derate: 1.0 in 218..335 K, linear to 0 at 385 K, 0 outside."""
    if t_bus_k < 218.0 or t_bus_k > 385.0:
        return 0.0
    return 1.0 if t_bus_k <= 335.0 else (385.0 - t_bus_k) / 50.0


def export_price_compute(q_world: float, q_cap: float = 90.0) -> float:
    return COMPUTE_P_BASE / (1.0 + ELASTICITY * q_world / q_cap)


def cluster_revenue(n_clusters: int, n_dishes: int, duty: float, q_rival: float = 0.0,
                    q_cap: float = 90.0, t_bus_k: float = 300.0) -> float:
    """$/tick for n clusters, price self-consistent with our own supply ([E2])."""
    q_own = n_clusters * CLUSTER_PFLOPS * duty * junction(t_bus_k) * pass_fraction(n_dishes)
    return q_own * export_price_compute(q_own + q_rival, q_cap)


def dish_gain(n_clusters: int, duty: float, q_rival: float = 0.0, q_cap: float = 90.0) -> float:
    """Extra $/tick from a second dish ([E3])."""
    return (cluster_revenue(n_clusters, 2, duty, q_rival, q_cap)
            - cluster_revenue(n_clusters, 1, duty, q_rival, q_cap))


def clusters_for_dish(duty: float, limit_ticks: float = 600.0, q_rival: float = 0.0, q_cap: float = 90.0,
                      max_n: int = 12) -> int | None:
    """Smallest cluster count at which a pad + dish pays back within limit_ticks (R16), or None."""
    for n in range(1, max_n + 1):
        g = dish_gain(n, duty, q_rival, q_cap)
        if g > 0 and PAD_DISH_CAPEX_USD / g <= limit_ticks:
            return n
    return None


def payback(capex_usd: float, revenue_per_tick_usd: float) -> float | None:
    """capex / revenue; None (NULL) when revenue <= 0 (research/13 §9.2)."""
    if revenue_per_tick_usd <= 0:
        return None
    return capex_usd / revenue_per_tick_usd


@dataclass
class Inputs:
    """What the pricer knows this tick. Missing market data disables forecasts."""
    cluster_capex_usd: float | None = None      # catalog: kit build cost
    q_world_compute: float | None = None        # macro: everyone's PFLOP/tick
    q_cap_compute: float | None = None          # macro: Q_cap(tick)
    macro_tick: int | None = None
    n_dishes: int = 1                           # whoami / state: our operational dishes
    our_clusters: int = 0                       # asset_care: OPERATING clusters
    starter_flight_cost_usd: float | None = None   # receipts: propellant + pad fees of a flight
    starter_flight_ref: str | None = None
    starter_payload_value_usd: float | None = None
    q_world_energy: float | None = None
    q_cap_energy: float | None = None
    power_capex_usd: float | None = None
    fuel_usd: float | None = None
    qualification_usd: float | None = None
    coverage: float | None = None
    observed_compute_per_tick: float | None = None
    max_age: int = 10
    cluster_duties: list[float] | None = None


ASSUMED_CLUSTER_CAPEX = 1_500_000.0    # placeholder until the kit's catalog cost is read
ASSUMED_FLIGHT_COST = 1_000_000.0       # [E7] middle case
ASSUMED_PAYLOAD_VALUE = 0.0
PLANNING_DUTY = LEO_DUTY               # first registered SSO kit
# research/13 §9.2 lists n1..n3; n4..n6 are additive so R16 has a row when LEO needs 4 clusters for the dish.
DISH_ROW_CLUSTERS = (1, 2, 3, 4, 5, 6)


def fleet_duty(duties: list[float] | None) -> tuple[float, str]:
    """Average duty the dish would multiply: measured fleet if we have one, else the SSO plan."""
    if duties:
        return sum(duties) / len(duties), "asset_care"
    return PLANNING_DUTY, "assumed"


def _src(value, source):
    return {"value": value, "source": source}


def valid_market(tick, inputs, energy=False):
    q, cap = ((inputs.q_world_energy, inputs.q_cap_energy) if energy else
              (inputs.q_world_compute, inputs.q_cap_compute))
    return (inputs.macro_tick is not None and 0 <= tick - inputs.macro_tick <= inputs.max_age
            and all(type(x) in (int, float) and math.isfinite(x) for x in (q, cap)) and q >= 0 and cap > 0)


def coverage(inp):
    return inp.coverage if inp.coverage is not None else pass_fraction(inp.n_dishes)


def fleet_output(inp):
    return CLUSTER_PFLOPS * (sum(inp.cluster_duties) if inp.cluster_duties else inp.our_clusters * PLANNING_DUTY)


def marginal_compute(inp, duty):
    """Price the full in-pass output, including dilution of current fleet earnings."""
    old = fleet_output(inp)
    rivals = max(0.0, inp.q_world_compute - old * coverage(inp))
    new = old + duty * CLUSTER_PFLOPS
    return coverage(inp) * (new * export_price_compute(rivals + new, inp.q_cap_compute)
                            - old * export_price_compute(rivals + old, inp.q_cap_compute))


def energy_crossover(inp, revenue):
    """Delivered MWh/tick to equal compute gross after our own price impact."""
    if inp.q_cap_energy is None or inp.q_world_energy is None or inp.q_cap_energy <= 0:
        return None
    denom = 480 * inp.q_cap_energy - ELASTICITY * revenue
    return revenue * (inp.q_cap_energy + ELASTICITY * inp.q_world_energy) / denom if denom > 0 else None


def pad_gain(inp, n):
    if inp.n_dishes > 1:
        return 0.0
    duty, _ = fleet_duty(inp.cluster_duties)
    q = n * CLUSTER_PFLOPS * duty
    rivals = max(0.0, inp.q_world_compute - fleet_output(inp) * coverage(inp))
    gross = q * export_price_compute(rivals + q, inp.q_cap_compute)
    # Bound incremental revenue by actual paid performance for the operating fleet.
    if n == inp.our_clusters and inp.observed_compute_per_tick is not None:
        gross = min(gross, inp.observed_compute_per_tick / coverage(inp) if coverage(inp) else 0)
    return (1 - coverage(inp)) * gross


def build_rows(tick: int, inputs: Inputs) -> list[dict]:
    """First-flight scenarios on the existing starter. Never authorizes a purchase."""
    fresh = valid_market(tick, inputs)
    energy = valid_market(tick, inputs, energy=True)
    macro = f"macro@{inputs.macro_tick}" if inputs.macro_tick is not None else "unavailable"
    common = {"q_world_compute": _src(inputs.q_world_compute, macro),
              "q_cap_compute": _src(inputs.q_cap_compute, macro), "market_valid": _src(fresh, macro),
              "coverage": _src(coverage(inputs), "telemetry" if inputs.coverage is not None else "assumed"),
              "n_dishes": _src(inputs.n_dishes, "missions" if inputs.n_dishes > 1 else "assumed")}
    rows = []

    def add(lane, key, capex, rev, evidence, complete=True, delay=0):
        recovery = payback(capex, rev) if complete else None
        rows.append({"row_id": f"pb-{tick}-{key}", "tick": tick, "lane": lane, "option_key": key,
                     "capex_usd": float(capex), "revenue_per_tick_usd": round(rev, 4),
                     "payback_ticks": None if recovery is None else round(recovery + delay, 2),
                     "inputs_json": json.dumps(evidence, sort_keys=True, separators=(",", ":"))})

    def scenario(lane, key, kit, rev, evidence):
        complete = bool(kit and inputs.fuel_usd and inputs.qualification_usd)
        total = round((kit or ASSUMED_CLUSTER_CAPEX) + ((inputs.fuel_usd + inputs.qualification_usd) if complete else 0), 2)
        evidence.update({"capex_usd": _src(total, "catalog" if kit else "assumed"),
                         "insured_kit_usd": _src(kit, "catalog"), "starter_fuel_usd": _src(inputs.fuel_usd, "catalog"),
                         "qualification_usd": _src(inputs.qualification_usd, "assumed"),
                         "first_flight_estimate": _src(complete, "assumed")})
        if complete and rev:
            evidence.update({"payback_at_80pct_uptime": _src(round(total / (0.8 * rev), 2), "assumed"),
                             "net_cash_at_200_ticks": _src(round(rev * 200 - total, 2), "assumed"),
                             "net_cash_at_600_ticks": _src(round(rev * 600 - total, 2), "assumed")})
        add(lane, key, total, rev, evidence, complete)

    options = CLUSTER_OPTIONS + (((SSO_KEY, LEO_DUTY),) if inputs.fuel_usd else ())
    for key, duty in options:
        rev = marginal_compute(inputs, duty) if fresh else 0.0
        scenario("b_compute", key, inputs.cluster_capex_usd, rev, {**common, "duty": _src(duty, "assumed")})

    if inputs.power_capex_usd:
        delivered = 2.0
        gross = (480 * delivered / (1 + ELASTICITY * (inputs.q_world_energy + delivered) / inputs.q_cap_energy)
                 if energy else 0.0)
        crossover = energy_crossover(inputs, marginal_compute(inputs, LEO_DUTY)) if fresh and energy else None
        scenario("c_energy", POWER_KEY, inputs.power_capex_usd, gross,
                 {"delivered_mwh": _src(delivered, "assumed"), "market_valid": _src(energy, macro),
                  "q_world_energy": _src(inputs.q_world_energy, macro), "q_cap_energy": _src(inputs.q_cap_energy, macro),
                  "match_sso_gross_mwh": _src(crossover, "assumed")})

    duty, source = fleet_duty(inputs.cluster_duties)
    for n in DISH_ROW_CLUSTERS:
        gain = pad_gain(inputs, n) if fresh else 0.0
        add("b_compute", f"second_pad_dish_n{n}", PAD_DISH_CAPEX_USD, gain,
            {**common, "clusters_served": _src(n, "assumed"), "duty": _src(round(duty, 3), source),
             "build_ticks": _src(PAD_BUILD_TICKS, "assumed"), "capex_usd": _src(PAD_DISH_CAPEX_USD, "catalog")},
            delay=PAD_BUILD_TICKS)

    flight = inputs.starter_flight_cost_usd or ASSUMED_FLIGHT_COST
    value = inputs.starter_payload_value_usd or ASSUMED_PAYLOAD_VALUE
    add("a_launch", "starter_reflight", flight, value,
        {"flight_cost_usd": _src(flight, inputs.starter_flight_ref or "assumed"),
         "payload_value_usd": _src(value, "assumed")}, bool(inputs.starter_flight_ref and inputs.starter_flight_cost_usd))
    return rows
