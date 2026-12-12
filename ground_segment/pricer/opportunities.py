"""Read-only evidence for reinvestment. The daemon owns authorization and spending."""
from __future__ import annotations

import json
import math

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..common.db import policy_param
from ..desk.inputs import committed_budget
from . import kit, payback, process, store
from .prices import _curve

KIT_BLUEPRINT = "bp-38059"
FIRST_DESTINATION = "sso_polar"
STARTER_BLUEPRINT = "bp_starter_lifter_mk1"
STARTER_FUEL_T = {"lox": 415.0, "lch4": 91.0, "lh2": 16.0}


def _object(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _positive(value) -> bool:
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _fresh(at: int | None, tick: int, max_age: int) -> bool:
    return at is not None and 0 <= tick - at <= max_age


def _port(conn: Connection, home: str | None) -> dict:
    ports = store.catalog_section(conn, "earth_spaceports") or []
    return next((port for port in (ports.values() if isinstance(ports, dict) else ports)
                 if isinstance(port, dict) and port.get("id") == home), {})


def _fuel_estimate(conn: Connection, port: dict) -> float | None:
    prices = (store.catalog_section(conn, "spot_prices_by_hub") or {}).get("earth", {})
    multiplier = port.get("propellant_cost_mult")
    if not _positive(multiplier) or not all(_positive(prices.get(name)) for name in STARTER_FUEL_T):
        return None
    # Use the end-of-order ask as a conservative estimate until a current quote is available.
    return sum(prices[name] * tonnes * 1.07 * math.exp(0.00026 * tonnes) * multiplier
               for name, tonnes in STARTER_FUEL_T.items())


def _released_envelopes(conn: Connection) -> dict[str, list[tuple[str, dict]]]:
    out: dict[str, list[tuple[str, dict]]] = {"flight": [], "site": []}
    for mode, hash_, raw in conn.execute(text("""
        SELECT mode, program_hash, envelope_json FROM programs
        WHERE status = 'released' AND (mode = 'site' OR (mode = 'flight' AND phase = 'ascent'))
        ORDER BY created_ms DESC, program_hash
    """)):
        out[mode].append((hash_, _object(raw)))
    return out


def compute_options(conn: Connection) -> list[dict]:
    """Rank compute destinations with qualification, cost provenance, and explicit hold reasons.

    The optional current launch quote is a starter_reflight row with inputs_json.launch_quote,
    containing source (a receipt ref), destination_node, spaceport_id, and USD components
    fuel_usd, vehicle_usd and fees_usd. Require all components, including explicit zero costs.
    A catalog fuel estimate is useful for planning and never makes the option executable.
    """
    tick = max(store.latest_tick(conn) or 0, conn.execute(
        text("SELECT last_tick FROM stream_cursor WHERE id = 1")).scalar() or 0)
    max_age = int(policy_param(conn, "stale_data_ticks") or 10)
    company = conn.execute(text("""
        SELECT tick, payload_json FROM world_snapshots WHERE source = 'whoami' AND tick <= :tick
        ORDER BY tick DESC, fetched_ms DESC LIMIT 1
    """), {"tick": tick}).first()
    home = _object(company.payload_json).get("home_spaceport_id") if company else None
    port = _port(conn, home)
    specs = kit.parse_modules({"modules": store.catalog_section(conn, "modules") or []})
    plan = kit.plan(specs, kit.size_counts(specs), cost_mult=process.kit_cost_mult(conn))
    insured = plan.insured_cost_usd if port and not plan.missing else None
    market = store.latest_market(conn, "macro")
    curve = _curve(market[1], "orbital_compute") if market else None
    measured = bool(curve and _positive(curve.get("q_cap")) and isinstance(curve.get("q_world"), (int, float))
                    and math.isfinite(curve["q_world"]) and curve["q_world"] >= 0)
    telemetry = conn.execute(text("""
        SELECT tick, cash_usd, credit_debt_usd FROM telemetry WHERE tick <= :tick
        ORDER BY tick DESC, stream_epoch DESC LIMIT 1
    """), {"tick": tick}).first()
    committed, _, launch_active, _ = committed_budget(conn, float(policy_param(conn, "per_mission_cap_usd")))
    reserve = float(policy_param(conn, "reserve_floor_usd"))
    free = float(telemetry.cash_usd - telemetry.credit_debt_usd) - committed - reserve if telemetry else None
    if free is not None:
        free -= _outstanding_delivery_cost(conn)
    envs = _released_envelopes(conn)
    flight = {env["destination_node"]: (ref, env) for ref, env in reversed(envs["flight"])
              if env.get("spaceport_id") == home and home and env.get("blueprint_id") == STARTER_BLUEPRINT
              and isinstance(env.get("destination_node"), str) and _positive(env.get("payload_mass_t_max"))
              and plan.mass_t is not None and env["payload_mass_t_max"] + 1e-8 >= plan.mass_t}
    site = {env["destination_node"]: ref for ref, env in reversed(envs["site"])
            if env.get("blueprint_id") == KIT_BLUEPRINT and env.get("spaceport_id") == home
            and isinstance(env.get("destination_node"), str)
            and _positive(env.get("payload_mass_t_max")) and plan.mass_t is not None
            and env["payload_mass_t_max"] + 1e-8 >= plan.mass_t}
    quote_row = conn.execute(text("""
        SELECT tick, inputs_json FROM payback_rows WHERE option_key = 'starter_reflight' AND tick <= :tick
        ORDER BY tick DESC, row_id DESC LIMIT 1
    """), {"tick": tick}).first()
    quote = _object(quote_row.inputs_json).get("launch_quote", {}) if quote_row else {}
    estimate = _fuel_estimate(conn, port)
    old_supply = sum(process.payback_inputs(conn, tick).cluster_duties or []) * payback.CLUSTER_PFLOPS
    coverage = payback.pass_fraction(1)
    options = []
    for node in {FIRST_DESTINATION, *flight}:
        matching_quote = _matching_quote(conn, quote, quote_row, node, home, tick, max_age)
        costs = dict(matching_quote) if matching_quote else {"fuel_usd": estimate, "vehicle_usd": None, "fees_usd": None}
        costs["insured_kit_usd"] = insured
        total = sum(costs.values()) if all(v is not None for v in costs.values()) else None
        revenue = None
        if measured:
            duty = payback.GEO_DUTY if node == "geo_ring" else payback.LEO_DUTY
            rivals = max(0.0, curve["q_world"] - old_supply * coverage)
            before = old_supply * coverage
            after = before + duty * payback.CLUSTER_PFLOPS * coverage
            revenue = (after * payback.export_price_compute(rivals + after, curve["q_cap"])
                       - before * payback.export_price_compute(rivals + before, curve["q_cap"]))
        reasons = []
        if node not in flight or node not in site:
            reasons.append("released flight and site envelopes must cover this kit and destination")
        if not (measured and _fresh(market[0], tick, max_age)) or not _fresh(
                company.tick if company else None, tick, max_age):
            reasons.append("fresh compute market and company state required")
        if total is None:
            reasons.append("fresh complete launch quote and insured kit cost required")
        if not _fresh(telemetry.tick if telemetry else None, tick, max_age) or free is None:
            reasons.append("fresh cash and debt required")
        elif (total is not None and (total > free or total > float(policy_param(conn, "per_mission_cap_usd")))
              or insured is not None and insured > 0.4 * float(telemetry.cash_usd)):
            reasons.append("insufficient cash above reserve or mission cap")
        if launch_active or policy_param(conn, "halt"):
            reasons.append("active launch or halt")
        if not revenue or revenue <= 0:
            reasons.append("positive marginal revenue required")
        options.append({
            "lane": "b_compute", "destination_node": node, "kit_blueprint_id": KIT_BLUEPRINT,
            "flight_program_hash": flight[node][0] if node in flight else None, "site_program_hash": site.get(node),
            "as_of_tick": tick, "market_age_ticks": tick - market[0] if market else None,
            "costs": costs, "cost_usd": total, "launch_cost_source": quote["source"] if matching_quote else "estimate",
            "expected_revenue_per_tick_usd": revenue,
            "payback_ticks": payback.payback(total, revenue) if total is not None and revenue else None,
            "free_cash_usd": free, "eligible": not reasons, "hold_reasons": reasons,
        })
    return sorted(options, key=lambda option: (
        not option["eligible"], option["payback_ticks"] is None, option["payback_ticks"] or 0,
        option["destination_node"] != FIRST_DESTINATION, option["destination_node"]))


def _matching_quote(conn, quote, row, node, home, tick, max_age) -> dict:
    if not row or not _fresh(row.tick, tick, max_age) or not isinstance(quote, dict):
        return {}
    if (quote.get("destination_node") != node or quote.get("spaceport_id") != home
            or not str(quote.get("source", "")).startswith("receipt:")):
        return {}
    parts = quote["source"].split(":")
    if len(parts) != 3 or not all(value.isdecimal() for value in parts[1:]):
        return {}
    if not conn.execute(text("""
        SELECT 1 FROM receipts WHERE stream_epoch = :epoch AND seq = :seq AND ok = 1 AND tick <= :tick
    """), {"epoch": int(parts[1]), "seq": int(parts[2]), "tick": tick}).scalar():
        return {}
    keys = ("fuel_usd", "vehicle_usd", "fees_usd")
    if any(not (_positive(quote.get(key)) or type(quote.get(key)) in (float, int) and quote[key] == 0) for key in keys):
        return {}
    return {key: float(quote[key]) for key in keys}


def _outstanding_delivery_cost(conn: Connection) -> float:
    return sum(float(_object(raw).get("delivery_cost_usd") or 0) for raw, in conn.execute(text("""
        SELECT obligation_json FROM commitments WHERE source = 'rfp' AND status IN ('open', 'at_risk')
    """)))
