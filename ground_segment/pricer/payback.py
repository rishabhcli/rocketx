"""Payback calculator (research/13 §9.1-§9.2). Pure functions; the pricer process writes the rows.

Every number in a row's inputs_json carries its source: catalog | receipt:<...> |
macro@<tick> | assumed, so the Strategist and Reviewer can tell measured from guessed.
Formulas match research/calc/plan_math.py [E2]/[E3] (tests/pricer/test_pricer_payback.py).
"""
from __future__ import annotations

import json
from dataclasses import dataclass

CLUSTER_PFLOPS = 4.5
COMPUTE_P_BASE = 620.0
ELASTICITY = 0.65
DISH_HALF_DEG = 118.0
PAD_DISH_CAPEX_USD = 900_000.0       # $650k pad + $250k dish (spec)
DISH_CAPEX_USD = 250_000.0

# Duties that hold 330 K on our real kit (live catalog 2026-12-12: 2 x 120 kW solar, 180 + 30 kW heat
# rejection; `plan_math.py bus --solar-kw 240 --rad-cap-kw 210`): LEO 0.879 (power and thermal), GEO 1.249.
# research/13 §9.2 names the keys cluster_<orbit>_duty<X> "or the duties from plan_math bus with live numbers".
LEO_DUTY, GEO_DUTY = 0.88, 1.25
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
    """What the pricer knows this tick. None = not measured yet (falls back to an assumption)."""
    cluster_capex_usd: float | None = None      # catalog: kit build cost
    q_world_compute: float | None = None        # macro: everyone's PFLOP/tick
    q_cap_compute: float | None = None          # macro: Q_cap(tick)
    macro_tick: int | None = None
    n_dishes: int = 1                           # whoami / state: our operational dishes
    our_clusters: int = 0                       # asset_care: OPERATING clusters
    starter_flight_cost_usd: float | None = None   # receipts: propellant + pad fees of a flight
    starter_flight_ref: str | None = None
    starter_payload_value_usd: float | None = None
    # Duty of each OPERATING cluster (GEO ~0.61, LEO ~0.43 on an Earth-built bus, [T3]). Empty = planning.
    cluster_duties: list[float] | None = None


ASSUMED_CLUSTER_CAPEX = 1_500_000.0    # placeholder until the kit's catalog cost is read
ASSUMED_FLIGHT_COST = 1_000_000.0       # [E7] middle case
ASSUMED_PAYLOAD_VALUE = 0.0
PLANNING_DUTY = GEO_DUTY               # policy: new clusters go to GEO when reachable
# research/13 §9.2 lists n1..n3; n4..n6 are additive so R16 has a row when LEO needs 4 clusters for the dish.
DISH_ROW_CLUSTERS = (1, 2, 3, 4, 5, 6)


def fleet_duty(duties: list[float] | None) -> tuple[float, str]:
    """Average duty the dish would multiply: measured fleet if we have one, else the GEO-first plan."""
    if duties:
        return sum(duties) / len(duties), "asset_care"
    return PLANNING_DUTY, "assumed"


def _src(value, source):
    return {"value": value, "source": source}


def build_rows(tick: int, inputs: Inputs) -> list[dict]:
    """The research/13 §9.2 rows for one tick. Row ids are deterministic per (tick, key)."""
    macro_src = f"macro@{inputs.macro_tick}" if inputs.macro_tick is not None else "assumed"
    q_cap = inputs.q_cap_compute if inputs.q_cap_compute else 90.0
    q_world = inputs.q_world_compute if inputs.q_world_compute is not None else 0.0
    # Rival supply = world supply minus what our own clusters add.
    own_now = inputs.our_clusters * CLUSTER_PFLOPS * pass_fraction(inputs.n_dishes)
    q_rival = max(0.0, q_world - own_now)
    capex = inputs.cluster_capex_usd if inputs.cluster_capex_usd else ASSUMED_CLUSTER_CAPEX
    capex_src = "catalog" if inputs.cluster_capex_usd else "assumed"
    common = {"q_world_compute": _src(q_world, macro_src), "q_cap_compute": _src(q_cap, macro_src),
              "q_rival": _src(round(q_rival, 4), macro_src), "n_dishes": _src(inputs.n_dishes, "assumed")}
    rows = []

    def add(lane, key, capex_usd, rev, inputs_json):
        rows.append({"row_id": f"pb-{tick}-{key}", "tick": tick, "lane": lane, "option_key": key,
                     "capex_usd": float(capex_usd), "revenue_per_tick_usd": round(rev, 4),
                     "payback_ticks": None if payback(capex_usd, rev) is None else round(payback(capex_usd, rev), 2),
                     "inputs_json": json.dumps(inputs_json, sort_keys=True, separators=(",", ":"))})

    for key, duty in CLUSTER_OPTIONS:
        n = inputs.our_clusters + 1        # the marginal cluster: total revenue with it minus without
        rev = (cluster_revenue(n, inputs.n_dishes, duty, q_rival, q_cap)
               - cluster_revenue(n - 1, inputs.n_dishes, duty, q_rival, q_cap))
        add("b_compute", key, capex, rev, {**common, "duty": _src(duty, "assumed"),
                                           "capex_usd": _src(capex, capex_src)})

    # Second dish: at the duty our clusters actually run (duty 1.0 overstated the gain 1.6-2.3x).
    duty, duty_src = fleet_duty(inputs.cluster_duties)
    for n in DISH_ROW_CLUSTERS:
        gain = dish_gain(n, duty, q_rival, q_cap)
        add("b_compute", f"second_pad_dish_n{n}", PAD_DISH_CAPEX_USD, gain,
            {**common, "clusters_served": _src(n, "assumed"), "duty": _src(round(duty, 3), duty_src),
             "capex_usd": _src(PAD_DISH_CAPEX_USD, "catalog")})

    flight = inputs.starter_flight_cost_usd or ASSUMED_FLIGHT_COST
    flight_src = inputs.starter_flight_ref or ("receipt:unknown" if inputs.starter_flight_cost_usd else "assumed")
    value = inputs.starter_payload_value_usd or ASSUMED_PAYLOAD_VALUE
    # Reflight earns nothing by itself; its "revenue" is the payload value it delivers per flight.
    add("a_launch", "starter_reflight", flight, value,
        {"flight_cost_usd": _src(flight, flight_src),
         "payload_value_usd": _src(value, "assumed" if not inputs.starter_payload_value_usd else "receipt:unknown")})
    return rows
