"""Policy engine (research/13 section 8.1; research/10 section 2.1 step 5).

evaluate(intent, world) -> {"allowed", "rule_id", "detail"}. Rules run in priority order; the first
failing rule blocks. A missing world key takes its permissive default (cash = +inf, halt = 0,
clearance = clear, data fresh, calibration locked, programs released), so a fixture names only what
its rule needs. R0 is the dispatcher's guard, not here. R2, R9, R10 are S3's.

Owned subset in Tier 1: R1, R3 (transfers and deal replies), R4, R5, R6 v1, R8, R12, R13, R14 (bid floor), R15.
"""
from __future__ import annotations

import math

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db

INF = math.inf
TICK_MS = 2500                     # live /v1/health tick_ms on 2026-12-12 (the plan assumed 1000)
BUY_SPREAD = 1.07                  # ask = 1.07 x mid (physics spec)
SAFE_HOLD_KINDS = {"repay_credit", "cancel_queued_command"}
TRANSFER_KINDS = {"transfer_cargo", "transfer_power", "set_trusted_peers"}
BIND_KINDS = {"bind_flight_software"}
LAUNCH_KINDS = {"launch_transit"}
ACCEPTING_REPLIES = {"accept_listed_terms", "accept", "counter"}


def _ok() -> dict:
    return {"allowed": True, "rule_id": None, "detail": {}}


def _no(rule: str, **detail) -> dict:
    return {"allowed": False, "rule_id": rule, "detail": {"rule_id": rule, **detail}}


def _actions(intent: dict) -> list[dict]:
    return [a for a in intent.get("actions") or [] if isinstance(a, dict)]


def _is_safe_hold(intent: dict) -> bool:
    acts = _actions(intent)
    if not acts:
        return False
    for a in acts:
        k = a.get("kind")
        if k in SAFE_HOLD_KINDS:
            continue
        if k == "set_policy" and (a.get("enabled") is False or "duty_cycle" in a and float(a["duty_cycle"]) <= 0.35):
            continue          # a duty shed
        return False
    return True


def intent_cost(intent: dict, world: dict) -> float:
    """Projected spend of an intent: explicit est_cost_usd, else directive max_spend_usd, else priced buys."""
    if intent.get("est_cost_usd") is not None:
        return float(intent["est_cost_usd"])
    if intent.get("missions_to_start") is not None:
        return float(sum(float(m.get("max_spend_usd") or 0) for m in intent["missions_to_start"]))
    prices = world.get("mid_price_usd_per_t") or {}
    total = 0.0
    for a in _actions(intent):
        if a.get("kind") == "spot_trade" and float(a.get("delta_tonnes") or 0) > 0:
            total += float(a["delta_tonnes"]) * float(prices.get(a.get("commodity"), 0.0)) * BUY_SPREAD
    return total


def evaluate(intent: dict, world: dict) -> dict:
    acts = _actions(intent)
    kinds = {a.get("kind") for a in acts}
    safe = _is_safe_hold(intent)

    # R1 kill switch
    if int(world.get("halt", 0)) == 1 and not safe:
        return _no("R1", reason="halt = 1: only safe-hold actions pass")

    # R3 human approval: transfers to companies off the allowlist, and deal replies that would act on them
    allow = set(world.get("allowlist") or [])
    for a in acts:
        if a.get("kind") in TRANSFER_KINDS:
            to = a.get("to_company_id") or a.get("company_id")
            if a.get("kind") == "set_trusted_peers" or to not in allow:
                return _no("R3", reason="transfer to a counterparty not on the allowlist", to_company_id=to)
    if intent.get("reply_kind") in ACCEPTING_REPLIES:
        sender = (world.get("dm") or {}).get("sender_id") or intent.get("counterparty_id")
        if sender not in allow:
            return _no("R3", reason="transfer to a counterparty not on the allowlist", counterparty_id=sender)

    # Kit funding is cash-only. No borrowing without an implemented repayment workflow.
    if "draw_credit" in kinds:
        return _no("R4", reason="credit disabled")
    if "build_assembly" in kinds:
        from ground_segment.pricer.costs import positive
        if not positive(intent.get("est_cost_usd")) or not math.isfinite(float(world.get("cash_usd", INF))):
            return _no("R4", reason="missing build quote or cash telemetry")
    if "build_earth_pad" in kinds and not world.get("pad_review_verified"):
        return _no("R16", reason="pad purchase requires reviewed workflow")
    # R4 cash floor
    floor = float(world.get("reserve_floor_usd", 600000.0))
    cash = float(world.get("cash_usd", INF))
    cash -= float(world.get("debt_usd", 0)) + float(world.get("reserved_usd", 0))
    cost = intent_cost(intent, world)
    if cost > 0 and world.get("cash_unavailable"):
        return _no("R15", reason="cash telemetry missing or stale")
    if not math.isfinite(cost) or cost < 0 or math.isnan(cash):
        return _no("R4", reason="invalid cost estimate")
    if cost > 0 and cash - cost < floor:
        return _no("R4", projected_cash_usd=cash - cost, reserve_floor_usd=floor, cost_usd=cost)

    # R5 per-mission cap on total committed spend
    cap = float(world.get("per_mission_cap_usd", INF))
    if intent.get("max_spend_usd") is not None:
        cap = min(cap, float(intent["max_spend_usd"]))
    for m in intent.get("missions_to_start") or []:
        if float(m.get("max_spend_usd") or 0) > float(world.get("per_mission_cap_usd", INF)):
            return _no("R5", max_spend_usd=float(m["max_spend_usd"]), per_mission_cap_usd=world.get("per_mission_cap_usd"))
    committed = float(intent.get("committed_usd", 0.0))
    if cost > 0 and committed + cost > cap:
        return _no("R5", committed_usd=committed, cost_usd=cost, cap_usd=cap)

    # R6 weather gate v1: weather_override is never sent; launches hold on caution and scrub
    if any("weather_override" in a for a in acts):
        return _no("R6", reason="weather_override is never sent")
    if kinds & LAUNCH_KINDS or intent.get("step") == "launch":
        clearance = world.get("home_clearance", "clear")
        if clearance != "clear":
            return _no("R6", clearance=clearance, next_clear_eta_ticks=world.get("home_next_clear_eta_ticks"))

    # R8 test-stand spend per rolling hour (transport_unknown rows count at the full fee)
    if intent.get("stand_fee_usd") is not None:
        spent = float(world.get("stand_spend_last_hour_usd", 0.0))
        cap8 = float(world.get("hitl_usd_per_hour", INF))
        if spent + float(intent["stand_fee_usd"]) > cap8:
            return _no("R8", spent_last_hour_usd=spent, fee_usd=float(intent["stand_fee_usd"]), cap_usd=cap8)

    # R12 calibration gate: nothing binds to a real vehicle before a locked calibration
    if (kinds & BIND_KINDS or intent.get("step") in ("upload", "bind")) and not world.get("calibration_locked", True):
        return _no("R12", reason="no locked twin calibration")

    # R13 qualification gate: only released programs bind or fly
    if (kinds & BIND_KINDS or intent.get("step") in ("upload", "bind", "launch")) \
            and not world.get("programs_released", True):
        return _no("R13", reason="flight (and kit site) program not released",
                   missing=world.get("unreleased_programs", []))

    # R14 price bands (Tier 2 lanes): an RFP ask below the pricer floor
    if intent.get("ask_usd") is not None and world.get("pricer_floor_usd") is not None:
        if float(intent["ask_usd"]) < float(world["pricer_floor_usd"]):
            return _no("R14", floor_usd=float(world["pricer_floor_usd"]), ask_usd=float(intent["ask_usd"]))

    # R15 stale data
    if float(world.get("data_age_ticks", 0)) > float(world.get("stale_data_ticks", 10)) and not safe:
        return _no("R15", data_age_ticks=world.get("data_age_ticks"), stale_data_ticks=world.get("stale_data_ticks", 10))

    return _ok()


# ---- live world from the DB -------------------------------------------------------

def build_world(conn: Connection, now_ms: int | None = None) -> dict:
    """The world the daemon evaluates live intents against. Only DB reads."""
    now = db.now_ms() if now_ms is None else now_ms
    w: dict = {}
    for name in ("halt", "reserve_floor_usd", "per_mission_cap_usd", "stale_data_ticks", "tier2_unlocked",
                 "hitl_usd_per_hour"):
        v = db.policy_param(conn, name)
        if v is not None:
            w[name] = float(v)
    t = conn.execute(text("""SELECT tick, cash_usd, credit_debt_usd, home_spaceport_id, home_clearance, home_next_clear_eta_ticks
                             FROM telemetry ORDER BY stream_epoch DESC, tick DESC LIMIT 1""")).mappings().first()
    if t:
        w.update(tick=int(t["tick"]), cash_usd=float(t["cash_usd"]), home_spaceport_id=t["home_spaceport_id"],
                 home_clearance=t["home_clearance"] or "clear", home_next_clear_eta_ticks=t["home_next_clear_eta_ticks"])
        w["debt_usd"] = float(t["credit_debt_usd"])
        from ground_segment.pricer import store
        mids = store.catalog_section(conn, "spot_prices_by_hub") or {}
        w["mid_price_usd_per_t"] = mids.get(t["home_spaceport_id"]) or {}
    from ground_segment.desk.inputs import committed_budget, outstanding_delivery_cost
    reserved, _, _, _ = committed_budget(conn, w.get("per_mission_cap_usd", 1500000))
    w["reserved_usd"] = reserved + outstanding_delivery_cost(conn)
    cursor = conn.execute(text("SELECT last_tick FROM stream_cursor WHERE id=1")).scalar()
    w["cash_unavailable"] = not t or bool(cursor and cursor - t["tick"] > w.get("stale_data_ticks", 10))
    newest = conn.execute(text("SELECT max(received_ms) FROM stream_packets")).scalar()
    w["data_age_ticks"] = INF if newest is None else max(0.0, (now - int(newest)) / TICK_MS)
    from ground_segment.daemon.stands import stand_spend_last_hour
    w["stand_spend_last_hour_usd"] = stand_spend_last_hour(conn, now)
    w["calibration_locked"] = conn.execute(text(
        "SELECT 1 FROM twin_calibrations WHERE verdict = 'locked' LIMIT 1")).first() is not None
    return w


def record_block(conn: Connection, tick: int, decision: dict, intent_kind: str, intent_ref: str,
                 source_role: str = "daemon", canary: bool = False) -> str:
    t = db.now_ms()
    block_id = db.new_id("PB", t)
    conn.execute(text("""
        INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, source_role, canary, detail_json, created_ms)
        VALUES (:id, :tick, :r, :k, :ref, :role, :c, :d, :t)"""),
        {"id": block_id, "tick": tick, "r": decision["rule_id"], "k": intent_kind, "ref": intent_ref,
         "role": source_role, "c": int(canary), "d": db.dumps_json(decision["detail"]), "t": t})
    return block_id
