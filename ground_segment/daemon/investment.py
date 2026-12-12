"""Pin the terms of an automated compute investment across planning, batching and dispatch."""
from __future__ import annotations

import json

from sqlalchemy import text

from ..pricer import opportunities, reinvestment

TERMS = ("destination_node", "spaceport_id", "kit_blueprint_id", "launch_azimuth_deg",
         "flight_program_hash", "site_program_hash", "launch_cost_source")


def automated(mission, params):
    return bool(mission.get("directive_id") or str(params.get("requested_by", "")).startswith("directive:")) and (
        params.get("payload_kind") in ("compute_kit", "power_kit") or
        params.get("mission_kind") in ("compute_sat", "power_sat"))


def pin(option):
    costs = option["costs"]
    return {**{k: option[k] for k in TERMS}, "vehicle_assembly_id": option["vehicle_assembly_id"],
            "vehicle_cost_usd": costs["vehicle_usd"], "kit_cost_usd": costs["insured_kit_usd"],
            "fees_usd": costs["fees_usd"], "fuel_quote_usd": costs["fuel_usd"],
            "approved_cost_usd": option["cost_usd"]}


def hold_reason(conn, mission, params, tick):
    if not automated(mission, params):
        return None
    if (params.get("kit_dropped") or params.get("payload_kind") != "compute_kit"
            or params.get("mission_kind") != "compute_sat"
            or params.get("vehicle_blueprint_id") != opportunities.STARTER_BLUEPRINT):
        return "automated purchase requires the approved compute payload"
    directive = conn.execute(text("""
        SELECT expires_tick FROM directives WHERE directive_id=:d AND status='applied' AND canary=0
    """), {"d": mission.get("directive_id")}).scalar()
    if directive is None or directive < tick:
        return "directive revoked or expired"
    options = opportunities.compute_options(conn, exclude_mission_id=mission["mission_id"])
    option = next((o for o in options if o["destination_node"] == params.get("destination_node")), None)
    if not option or not option["eligible"]:
        return ", ".join(option["hold_reasons"]) if option else "opportunity unavailable"
    if option["as_of_tick"] < tick or directive < option["as_of_tick"]:
        return "opportunity and directive must be current"
    terms = pin(option)
    if any(params.get(k) != v for k, v in terms.items() if k != "vehicle_assembly_id"):
        return "quote, program or launch terms changed"
    vehicle = params.get("vehicle_assembly_id")
    if vehicle != terms["vehicle_assembly_id"] or (mission["state"] == "BUILT" and not vehicle):
        return "approved starter missing or changed"
    limit = params.get("max_spend_usd")
    if not reinvestment.finite(limit) or limit < option["cost_usd"] * reinvestment.COST_BUFFER:
        return "mission budget must cover the downside cost"
    return None


def pending_hold(conn, row, tick):
    """Only check a new send. Previously sent keys still need idempotent reconciliation."""
    if not row["mission_id"] or row["step"] not in ("build", "fuel") or row["sent_tick"] is not None:
        return None
    mission = conn.execute(text("SELECT * FROM missions WHERE mission_id=:m"),
                           {"m": row["mission_id"]}).mappings().first()
    if not mission:
        return None
    params = json.loads(mission["params_json"])
    if not automated(mission, params):
        return None
    if mission["state"] != {"build": "PLANNED", "fuel": "BUILT"}[row["step"]]:
        return "mission moved beyond pending purchase"
    from . import policy
    world = policy.build_world(conn)
    if world["data_age_ticks"] > world.get("stale_data_ticks", 10) or world["cash_unavailable"]:
        return "stale telemetry at dispatch"
    return hold_reason(conn, mission, params, tick)
