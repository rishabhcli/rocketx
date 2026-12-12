"""Downside projections for automatic compute purchases. No orders or network I/O."""
from __future__ import annotations

from dataclasses import replace
import json
import math

from sqlalchemy import text

from . import payback
from .costs import COMPUTE_BLUEPRINT
from .prices import _curve

UPTIME = 0.80
COST_BUFFER = 1.10
SETUP_TICKS = 30
PROOF_TICKS = 50


def finite(value):
    return type(value) in (int, float) and -1e16 < value < 1e16 and math.isfinite(value)


def recent_crowding(conn, tick):
    """Worst supply/capacity in one recovery window. Do not assume a price spike persists."""
    samples = {}
    for at, raw in conn.execute(text("""
        SELECT tick, payload_json FROM market_snapshots WHERE source='macro' AND tick BETWEEN :lo AND :hi
    """), {"lo": tick - payback.RECOVERY_TICKS + 1, "hi": tick}):
        try:
            curve = _curve(json.loads(raw), "orbital_compute") or {}
        except (ValueError, TypeError, AttributeError):
            continue
        q, cap = curve.get("q_world"), curve.get("q_cap")
        if finite(q) and q >= 0 and finite(cap) and cap > 0:
            samples[at] = max(samples.get(at, 0), q / cap)
    if not samples or not finite(max(samples.values())):
        return None
    # Require a recent continuous sample, allowing the normal macro polling cadence.
    times = sorted(t for t in samples if t >= tick - 40)
    if not times or times[0] > tick - 30 or any(b - a > 10 for a, b in zip(times, times[1:] + [tick])):
        return None
    return max(samples.values())


def realized_rate(conn, tick, assets):
    """Bound repeat income by both compute receipts and net cash growth per deployed kit."""
    lo = tick - PROOF_TICKS
    if not assets or any(start > lo for _, _, start in assets.values()):
        return None
    rows = conn.execute(text("""
        SELECT tick, stream_epoch, cash_usd, credit_debt_usd, orbital_compute_revenue_usd AS compute,
               beamed_power_revenue_usd AS power FROM telemetry WHERE tick BETWEEN :lo AND :hi ORDER BY tick
    """), {"lo": lo, "hi": tick}).all()
    if len(rows) != PROOF_TICKS + 1:
        return None
    for i, r in enumerate(rows):
        if (r.tick != lo + i or r.stream_epoch != rows[0].stream_epoch
                or not all(finite(v) and v >= 0 for v in (r.cash_usd, r.credit_debt_usd, r.compute, r.power))
                or i and (r.compute < rows[i-1].compute or r.power < rows[i-1].power)):
            return None
    for asm, (_, node, _) in assets.items():
        health = conn.execute(text("""
            SELECT tick, stream_epoch, node_id, blueprint_id, alive, in_transit, has_fault, power_ok,
                   power_ratio, health, health_bucket, link_tier, shape FROM assembly_telemetry
            WHERE assembly_id=:asm AND tick > :lo AND tick <= :hi ORDER BY tick
        """), {"asm": asm, "lo": lo, "hi": tick}).all()
        if len(health) != PROOF_TICKS:
            return None
        for r in health:
            full = (r.shape == "full" and r.link_tier == "high_gain_pass" and r.alive != 0
                    and finite(r.health) and r.health >= 0.8 and finite(r.power_ratio) and r.power_ratio >= 1)
            beacon = (r.shape == "bucketed" and r.link_tier == "low_rate_beacon" and r.alive == 1
                      and r.health_bucket == "nominal" and r.power_ok == 1)
            if (r.stream_epoch != rows[0].stream_epoch or not node or r.node_id != node
                    or r.blueprint_id != COMPUTE_BLUEPRINT or r.in_transit != 0 or r.has_fault != 0
                    or not (full or beacon)):
                return None
    first, last = rows[0], rows[-1]
    net = last.cash_usd - first.cash_usd - max(0, last.credit_debt_usd - first.credit_debt_usd)
    net -= last.power - first.power
    return max(0, min(net, last.compute - first.compute)) / (PROOF_TICKS * len(assets))


def downside(tick, inp, duty, cost, crowding, realized=None):
    """Stress the marginal kit, including price dilution of the existing fleet."""
    horizon = max(0, min(payback.RECOVERY_TICKS, payback.SCHEDULED_END_TICK - tick - SETUP_TICKS))
    rate = net = None
    if payback.valid_market(tick, inp) and crowding is not None:
        worst = replace(inp, q_world_compute=max(inp.q_world_compute, crowding * inp.q_cap_compute))
        rate = UPTIME * payback.marginal_compute(worst, duty)
        if realized is not None:
            rate = min(rate, realized)
        if finite(cost) and cost > 0 and finite(rate):
            net = rate * horizon - COST_BUFFER * cost
    return {"downside_ticks": horizon, "downside_rate_usd": rate, "downside_net_usd": net,
            "worst_supply_to_capacity": crowding, "observed_net_per_kit_usd": realized}


def starter_scenario(tick, inp, fuel_bound, crowding, fee=40.0):
    """Planning only. A listed tariff is not proof that a provider will cover our missed passes."""
    if (inp.our_clusters or not payback.valid_market(tick, inp) or
            not all(finite(x) and x > 0 for x in (fuel_bound, inp.cluster_capex_usd, inp.qualification_usd))):
        return None
    cost = inp.cluster_capex_usd + fuel_bound + inp.qualification_usd
    single = replace(inp, coverage=payback.pass_fraction(1))
    stress = downside(tick, single, payback.LEO_DUTY, cost, crowding)
    horizon = stress["downside_ticks"]
    if not horizon:
        return None
    f = single.coverage
    required = COST_BUFFER * cost / horizon
    full = UPTIME * payback.marginal_compute(replace(single, coverage=1.0), payback.LEO_DUTY)
    target = (required - fee * f) / (full - fee) if full > fee else None
    stressed_full = stress["downside_rate_usd"] / f if stress["downside_rate_usd"] is not None else None
    return {"ticks": horizon, "starter_cost_usd": cost, "cost_with_buffer_usd": COST_BUFFER * cost,
            "home_net_usd": horizon * full * f - cost,
            "home_downside_net_usd": stress["downside_net_usd"],
            "assumed_external_pass_fee_usd": fee,
            "required_coverage": max(f, target) if target is not None else None,
            "full_peering_net_usd": horizon * (full - (1 - f) * fee) - cost,
            "full_peering_downside_net_usd": (horizon * (stressed_full - (1 - f) * fee - required)
                                              if stressed_full is not None else None)}
