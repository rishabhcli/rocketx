"""Reinvestment evidence and operator quotes. The daemon owns authorization and spending."""
from __future__ import annotations

import json
from types import SimpleNamespace

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..common.db import policy_param
from ..desk.inputs import committed_budget, outstanding_delivery_cost
from . import costs as catalog_costs, kit, payback, process, reinvestment, store

KIT_BLUEPRINT = catalog_costs.COMPUTE_BLUEPRINT
FIRST_DESTINATION = "sso_polar"
STARTER_BLUEPRINT = "bp_starter_lifter_mk1"
STARTER_FUEL_T = catalog_costs.STARTER_BUY_T


def _object(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _positive(value) -> bool:
    return reinvestment.finite(value) and value > 0


def _fresh(at: int | None, tick: int, max_age: int) -> bool:
    return at is not None and 0 <= tick - at <= max_age


def _port(conn: Connection, home: str | None) -> dict:
    ports = store.catalog_section(conn, "earth_spaceports") or []
    return next((port for port in (ports.values() if isinstance(ports, dict) else ports)
                 if isinstance(port, dict) and port.get("id") == home), {})


def _fuel_estimate(conn: Connection, port: dict) -> float | None:
    prices = (store.catalog_section(conn, "spot_prices_by_hub") or {}).get(port.get("id"), {})
    return catalog_costs.fuel_quote(prices, conservative=True)


def _released_envelopes(conn: Connection) -> dict[str, list[tuple[str, dict]]]:
    out: dict[str, list[tuple[str, dict]]] = {"flight": [], "site": []}
    for mode, hash_, raw in conn.execute(text("""
        SELECT mode, program_hash, envelope_json FROM programs
        WHERE status = 'released' AND (mode = 'site' OR (mode = 'flight' AND phase = 'ascent'))
        ORDER BY created_ms DESC, program_hash
    """)):
        out[mode].append((hash_, _object(raw)))
    return out


def _starter(conn, home, tick):
    """A free vehicle requires current evidence of an empty, intact starter at this port."""
    return conn.execute(text("""
        SELECT a.assembly_id FROM assembly_telemetry a
        WHERE a.tick BETWEEN :lo AND :hi AND a.node_id=:home
          AND (a.blueprint_id=:bp OR (a.blueprint_id IS NULL AND a.assembly_id='asm_starter_lifter_1'
                                      AND a.label='Starter Lifter Mk-I'))
          AND a.shape='full' AND (a.alive IS NULL OR a.alive=1) AND a.in_transit=0 AND a.health>=0.8 AND a.has_fault=0 AND a.fuel_t=0
          AND NOT EXISTS (SELECT 1 FROM assembly_telemetry b
                          WHERE b.assembly_id=a.assembly_id AND b.tick>a.tick)
        ORDER BY a.tick DESC, a.assembly_id LIMIT 1
    """), {"home": home, "lo": tick-1, "hi": tick, "bp": STARTER_BLUEPRINT}).scalar()


def compute_options(conn: Connection, *, exclude_mission_id=None) -> list[dict]:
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
    plan = kit.plan(specs, catalog_costs.COMPUTE_BOM, cost_mult=process.kit_cost_mult(conn))
    insured = catalog_costs.kit_quote(conn, home) if port and not plan.missing else None
    market = store.latest_market(conn, "macro")
    inp = process.payback_inputs(conn, tick)
    measured = payback.valid_market(tick, inp)
    telemetry = conn.execute(text("""
        SELECT tick, cash_usd, credit_debt_usd FROM telemetry WHERE tick <= :tick
        ORDER BY tick DESC, stream_epoch DESC LIMIT 1
    """), {"tick": tick}).first()
    mission_cap = float(policy_param(conn, "per_mission_cap_usd"))
    committed, _, launch_active, _ = committed_budget(conn, mission_cap, exclude_mission_id=exclude_mission_id)
    reserve = float(policy_param(conn, "reserve_floor_usd"))
    free = float(telemetry.cash_usd - telemetry.credit_debt_usd) - committed - reserve if telemetry else None
    if free is not None:
        free -= outstanding_delivery_cost(conn)
        if not reinvestment.finite(free) or telemetry.credit_debt_usd < 0:
            free = None
    envs = _released_envelopes(conn)
    flight = {env["destination_node"]: (ref, env) for ref, env in reversed(envs["flight"])
              if env.get("spaceport_id") == home and home and env.get("blueprint_id") == STARTER_BLUEPRINT
              and reinvestment.finite(env.get("launch_azimuth_deg")) and -360 < env["launch_azimuth_deg"] < 360
              and isinstance(env.get("destination_node"), str) and _positive(env.get("payload_mass_t_max"))
              and plan.mass_t is not None and env["payload_mass_t_max"] + 1e-8 >= plan.mass_t}
    site = {env["destination_node"]: ref for ref, env in reversed(envs["site"])
            if env.get("blueprint_id") == KIT_BLUEPRINT and env.get("spaceport_id") == home
            and isinstance(env.get("destination_node"), str)
            and _positive(env.get("payload_mass_t_max")) and plan.mass_t is not None
            and env["payload_mass_t_max"] + 1e-8 >= plan.mass_t}
    quote_rows = conn.execute(text("""
        SELECT tick, inputs_json FROM payback_rows WHERE option_key = 'starter_reflight' AND tick BETWEEN :lo AND :tick
          AND inputs_json LIKE '%"launch_quote"%' ORDER BY tick DESC, row_id DESC
    """), {"tick": tick, "lo": tick - max_age}).all()
    estimate = _fuel_estimate(conn, port)
    # A kit counts as flown once it reached orbit (DEPLOYED, OPERATING, LOST) or its mission ended with a flight
    # (flight_ref), unless its kit was dropped (admin drop-kit; live LM-D-72-0 flew to orbit empty). A kit mission
    # that FAILED before launch, like live LM-D-51-0 at the build step, flew nothing:
    # counting it held the first kit behind "50 ticks of healthy compute", which no kit can ever produce.
    prior = conn.execute(text("""SELECT state, params_json FROM missions WHERE workflow='launch_mission'
        AND canary=0 AND state IN ('DEPLOYED','OPERATING','LOST','COMPLETE','FAILED')"""))
    repeat = inp.our_clusters or any(
        _object(raw).get("payload_kind") == "compute_kit" and not _object(raw).get("kit_dropped")
        and (state in ("DEPLOYED", "OPERATING", "LOST") or bool(_object(raw).get("flight_ref")))
        for state, raw in prior)
    calibrated = conn.execute(text("SELECT 1 FROM twin_calibrations WHERE verdict='locked' LIMIT 1")).scalar()
    starter = _starter(conn, home, tick)
    catalog_tick = store.catalog_section(conn, "tick")
    nodes = store.catalog_section(conn, "nodes") or []
    risks = {n.get("id"): n.get("collision_risk_pct") for n in
             (nodes.values() if isinstance(nodes, dict) else nodes) if isinstance(n, dict)}
    crowding = reinvestment.recent_crowding(conn, tick)
    realized = reinvestment.realized_rate(conn, tick, process.compute_assets(conn, tick)) if repeat else None
    options = []
    for node in {FIRST_DESTINATION, *flight}:
        matching_quote = {}
        for quote_row in quote_rows:
            quote = _object(quote_row.inputs_json).get("launch_quote", {})
            if isinstance(quote, dict) and quote.get("destination_node") == node:
                matching_quote = _matching_quote(conn, quote, quote_row, node, home, tick, max_age)
                break
        costs = dict(matching_quote) if matching_quote else {"fuel_usd": estimate, "vehicle_usd": None, "fees_usd": None}
        if matching_quote and estimate:
            costs["fuel_usd"] = max(estimate, costs["fuel_usd"])
        costs["insured_kit_usd"] = insured
        total = sum(costs.values()) if all(v is not None for v in costs.values()) else None
        revenue = None
        duty = payback.GEO_DUTY if node == "geo_ring" else payback.LEO_DUTY
        if measured:
            revenue = payback.marginal_compute(inp, duty)
        reasons = []
        risk = risks.get(node)
        if type(catalog_tick) is not int or not _fresh(catalog_tick, tick, max_age) or not estimate:
            reasons.append("fresh catalog and local fuel prices required")
        if not reinvestment.finite(risk) or not 0 <= risk < 100:
            reasons.append("destination collision indicator missing or at maximum")
        if matching_quote and not costs["vehicle_usd"] and not starter:
            reasons.append("zero vehicle cost requires a verified empty starter at the port")
        if repeat:
            if not _positive(realized) or not _positive(inp.observed_compute_per_tick) or not inp.coverage:
                reasons.append("verify 50 ticks of healthy compute and positive net cash before repeating")
            elif revenue is not None:
                revenue = min(revenue, inp.observed_compute_per_tick / inp.our_clusters)
            if not matching_quote or not matching_quote.get("vehicle_usd"):
                reasons.append("verify replacement vehicle cost before repeating")
        stress = reinvestment.downside(tick, inp, duty, total, crowding, realized)
        if crowding is None:
            reasons.append("at least 30 ticks of recent compute prices required")
        if total is not None and not _positive(stress["downside_net_usd"]):
            reasons.append("downside revenue must cover 110% of costs within the recovery window")
        if not calibrated:
            reasons.append("locked calibration required before spending")
        if node not in flight or node not in site:
            reasons.append("released flight and site envelopes must cover this kit and destination")
        if not (measured and _fresh(market[0], tick, max_age)) or not _fresh(
                company.tick if company else None, tick, max_age):
            reasons.append("fresh compute market and company state required")
        if total is None:
            reasons.append("fresh complete launch quote and insured kit cost required")
        if not _fresh(telemetry.tick if telemetry else None, tick, max_age) or free is None:
            reasons.append("fresh cash and debt required")
        elif (total is not None and (total * reinvestment.COST_BUFFER > min(free, mission_cap))
              or insured is not None and insured > 0.4 * float(telemetry.cash_usd)):
            reasons.append("insufficient cash above reserve or mission cap")
        if launch_active or policy_param(conn, "halt"):
            reasons.append("active launch or halt")
        if not revenue or revenue <= 0:
            reasons.append("positive marginal revenue required")
        scenario = (reinvestment.starter_scenario(tick, inp, estimate, crowding)
                    if not repeat and node == FIRST_DESTINATION else None)
        options.append({
            "starter_scenario": scenario,
            "lane": "b_compute", "destination_node": node, "spaceport_id": home,
            "launch_azimuth_deg": flight[node][1].get("launch_azimuth_deg") if node in flight else None, "kit_blueprint_id": KIT_BLUEPRINT,
            "flight_program_hash": flight[node][0] if node in flight else None, "site_program_hash": site.get(node),
            "as_of_tick": tick, "market_age_ticks": tick - market[0] if market else None,
            "costs": costs, "cost_usd": total, "launch_cost_source": quote["source"] if matching_quote else "estimate",
            **stress, "collision_risk_pct": risk, "vehicle_assembly_id": starter,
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
    if len(parts) != 3 or not all(value.isascii() and value.isdecimal() and len(value) <= 18 for value in parts[1:]):
        return {}
    receipt = conn.execute(text("""
        SELECT a.kind, a.subject_id, a.receipt_ok, a.action_index, b.actions_json FROM receipts r JOIN batch_actions a
          ON r.stream_epoch=a.receipt_epoch AND r.seq=a.receipt_seq
        JOIN batches b ON b.batch_id=a.batch_id AND b.canary=0 AND b.step='fuel' AND b.status='confirmed'
        WHERE r.stream_epoch=:epoch AND r.seq=:seq AND r.ok=1 AND r.tick BETWEEN :lo AND :tick
    """), {"epoch": int(parts[1]), "seq": int(parts[2]), "lo": tick - max_age, "tick": row.tick}).first()
    if not receipt or receipt.kind != "spot_trade" or receipt.subject_id not in STARTER_FUEL_T:
        return {}
    try:
        action = json.loads(receipt.actions_json)[receipt.action_index]
        if (not receipt.receipt_ok or action.get("kind") != "spot_trade" or action.get("node_id") not in (home, "earth")
                or not _positive(action.get("delta_tonnes")) or action.get("commodity") != receipt.subject_id):
            return {}
    except (IndexError, KeyError, ValueError, TypeError, AttributeError):
        return {}
    keys = ("fuel_usd", "vehicle_usd", "fees_usd")
    if any(not (_positive(quote.get(key)) or type(quote.get(key)) in (float, int) and quote[key] == 0) for key in keys):
        return {}
    if not quote["fuel_usd"]:
        return {}
    return {key: float(quote[key]) for key in keys}


def record_quote(conn, receipt, destination, fuel, vehicle, fees):
    """Store an operator-supplied total against a matched fuel purchase. No dispatch or approval."""
    tick = max(store.latest_tick(conn) or 0, conn.execute(text(
        "SELECT last_tick FROM stream_cursor WHERE id=1")).scalar() or 0)
    max_age = int(policy_param(conn, "stale_data_ticks") or 10)
    at = conn.execute(text("SELECT max(tick) FROM world_snapshots WHERE source='whoami'")).scalar()
    home = (store.whoami_at_or_before(conn, tick) or {}).get("home_spaceport_id")
    quote = {"source": receipt, "spaceport_id": home, "destination_node": destination, "fuel_usd": fuel,
             "vehicle_usd": vehicle, "fees_usd": fees}
    if not home or not destination or not _fresh(at, tick, max_age) or not _matching_quote(
            conn, quote, SimpleNamespace(tick=tick), destination, home, tick, max_age):
        return None
    from ..common.db import new_id, now_ms
    store.insert_payback_rows(conn, [{"row_id": new_id("quote", now_ms()), "tick": tick,
        "option_key": "starter_reflight", "lane": "a_launch", "capex_usd": fuel + vehicle + fees,
        "revenue_per_tick_usd": 0, "payback_ticks": None, "inputs_json": json.dumps({"launch_quote": quote})}])
    return quote
