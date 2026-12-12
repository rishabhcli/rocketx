"""Build the desk's inputs from the shared DB (read-only). No HTTP, no writes.

    from ground_segment.desk import inputs, desk
    with engine.begin() as conn:
        di = inputs.load(conn, our_company="co-...")
    result = desk.tick(di.snapshots, di.context, di.config, di.book,
                       our_company=di.our_company, our_orders=di.our_orders,
                       mission_pending=di.mission_pending, match_end_tick=di.match_end_tick)

Where each input comes from (single writers, research/13 §3.5):
| Desk input | Table (writer) |
| --- | --- |
| orderbooks, rfps, listings, macro, leaderboard, data_tick | market_snapshots (world, S5) |
| our_orders, exposure, resting order count | orders (world, S5) |
| desk P&L | fills (ingest, S1): our_side + price + quantity |
| dm_rows (quarantined) | dm_inbox (ingest, S1) |
| cash, debt, tick | telemetry (ingest, S1) |
| custody, export holdings | world_snapshots 'state' / 'telemetry_full' inventories (world, S5) [CONFIRM field] |
| link_ok | assembly_telemetry.link_tier (ingest, S1) |
| committed_usd, vehicle_free, revenue_assets | missions (daemon, S1) |
| mission_pending | batches with an m: key in 'pending' (daemon, S1) |
| open_rfps, rfp_commitments | commitments (daemon) + rfps.my_bid (world) |
| bands, halt, tier2_unlocked, reserve, autonomy_level | policy_params (daemon) |
| rfp_costs | payback_rows lane e_rfp (pricer, S4) |
Fields marked [CONFIRM] depend on live payload shapes; each lookup is in one helper below.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.engine import Connection

from . import constants as C
from .desk import Snapshots, TickResult, tick as evaluate
from .playbook import Context
from .pricer import Band
from .risk import Book, DeskConfig
from .snapshots import macro as parse_macro

TERMINAL = ("COMPLETE", "FAILED", "PARKED", "CANCELED", "SETTLED", "DEFAULTED", "LOST", "NO_BID", "REJECTED",
            "DECLINED", "OPERATING", "OPERATIONAL", "CANCELLED")   # OPERATING missions no longer hold unspent budget
OPEN_ORDER = ("open", "resting", "partially_filled")


@dataclass
class DeskInputs:
    snapshots: Snapshots
    context: Context
    book: Book
    config: DeskConfig
    our_orders: list[dict]
    our_company: str | None
    mission_pending: bool
    match_end_tick: int | None
    notes: list[str] = field(default_factory=list)   # what was missing, for the trace


DEFAULT_MISSION_CAP = 1_500_000.0   # per_mission_cap_usd default (research/13 §8.1 R5)


def mission_commitment(params: dict, per_mission_cap: float = DEFAULT_MISSION_CAP) -> tuple[float, bool]:
    """Unspent budget an active launch/capex mission still holds, and whether it was unknown.

    Fail safe: if the daemon hasn't written max_spend_usd, assume the full per-mission cap is committed,
    so the desk can never spend money a mission needs just because a field is missing."""
    spent = float(params.get("spent_usd") or 0)
    if params.get("max_spend_usd") is None:
        return max(0.0, per_mission_cap - spent), True
    return max(0.0, float(params["max_spend_usd"]) - spent), False


def committed_budget(conn, per_mission_cap: float = DEFAULT_MISSION_CAP, *, exclude_mission_id=None) -> tuple[float, int, bool, int]:
    """(committed USD, unknown-budget missions, any active launch, OPERATING asset_care count)."""
    committed, unknown, active_launch, revenue_assets = 0.0, 0, False, 0
    for mid, wf, state, params in conn.execute(text("SELECT mission_id, workflow, state, params_json FROM missions WHERE canary = 0")):
        if mid == exclude_mission_id:
            continue
        if wf == "asset_care" and state == "OPERATING":
            revenue_assets += 1
        if state in TERMINAL or wf not in ("launch_mission", "capex"):
            continue
        if wf == "launch_mission":
            active_launch = True
        amt, was_unknown = mission_commitment(_j(params) or {}, per_mission_cap)
        committed += amt
        unknown += was_unknown
    return committed, unknown, active_launch, revenue_assets


def outstanding_delivery_cost(conn):
    return sum(max(0, float((_j(raw) or {}).get("delivery_cost_usd") or 0)) for raw, in conn.execute(text("""
        SELECT obligation_json FROM commitments WHERE source='rfp' AND status IN ('open','at_risk')""")))


def fills_blind(conn) -> tuple[bool, str]:
    """True when we can't measure the desk's trading P&L: our orders have filled, or the stream carried
    order_fill packets, but the fills table doesn't have them. The drawdown stop would be blind, so
    trading buys must wait (sells, exports and mission supplies may continue)."""
    fills = conn.execute(text("SELECT count(*) FROM fills")).scalar() or 0
    packets = conn.execute(text("SELECT count(*) FROM stream_packets WHERE kind = 'order_fill'")).scalar() or 0
    if packets > fills:
        return True, f"{packets} order_fill packets but {fills} fills rows (ingest fan-out missing)"
    filled = conn.execute(text("""SELECT count(*) FROM orders WHERE remaining_t IS NOT NULL
                                  AND remaining_t < quantity_t - 1e-9""")).scalar() or 0
    if filled and not fills:
        return True, f"{filled} of our orders show fills but the fills table is empty"
    return False, ""


def _j(s):
    try:
        return json.loads(s) if s else None
    except ValueError:
        return None


def _latest_market(conn, source: str, at_or_before: int | None = None):
    q = "SELECT tick, payload_json FROM market_snapshots WHERE source = :s"
    if at_or_before is not None:
        q += " AND tick <= :t"
    row = conn.execute(text(q + " ORDER BY tick DESC, fetched_ms DESC LIMIT 1"),
                       {"s": source, "t": at_or_before}).first()
    return (int(row[0]), _j(row[1]) or {}) if row else (None, None)


def _policy(conn) -> dict[str, float]:
    return {r[0]: r[1] for r in conn.execute(text("SELECT param_name, param_value FROM policy_params"))}


def _orderbooks(payload: dict | None) -> dict[tuple[str, str], dict]:
    """Group a whole-market orderbook payload into one payload per (node, commodity)."""
    if not payload:
        return {}
    rows = payload.get("orders")
    if rows is None:
        rows = [dict(o, side="buy") for o in payload.get("bids", [])] + \
               [dict(o, side="sell") for o in payload.get("asks", [])]
    out: dict[tuple[str, str], dict] = {}
    for o in rows:
        node = o.get("node_id", payload.get("node_id"))
        com = o.get("commodity", payload.get("commodity"))
        if node and com:
            out.setdefault((node, com), {"orders": [], "node_id": node, "commodity": com})["orders"].append(o)
    return out


def _inventories(conn, tick: int, max_age: int, field="inventories") -> dict[tuple[str, str], float]:
    """(node, commodity) -> tonnes we hold, from the newest state/telemetry_full snapshot. [CONFIRM field]"""
    row = conn.execute(text("""SELECT payload_json FROM world_snapshots WHERE source IN ('state', 'telemetry_full', 'telemetry_compact')
                               AND tick BETWEEN :oldest AND :tick ORDER BY tick DESC, fetched_ms DESC LIMIT 1"""),
                       {"oldest": tick - max_age, "tick": tick}).first()
    inv = (_j(row[0]) or {}).get(field) if row else None
    out: dict[tuple[str, str], float] = {}
    if isinstance(inv, dict):
        for node, coms in inv.items():
            if isinstance(coms, dict):
                for com, t in coms.items():
                    try:
                        out[(node, com)] = float(t)
                    except (TypeError, ValueError):
                        pass
    elif isinstance(inv, list):
        for r in inv:
            if isinstance(r, dict) and r.get("node_id") and r.get("commodity"):
                out[(r["node_id"], r["commodity"])] = float(r.get("quantity_t", r.get("tonnes", 0)) or 0)
    return out


def _bands(policy: dict[str, float]) -> dict[tuple[str, str], Band]:
    """policy_params band_<node>_<commodity>_floor / _ceiling (research/13 §8.2)."""
    raw: dict[tuple[str, str], dict] = {}
    for name, val in policy.items():
        if not name.startswith("band_") or not (name.endswith("_floor") or name.endswith("_ceiling")):
            continue
        body, edge = name[5:].rsplit("_", 1)
        com = next((c for c in sorted(C.COMMODITIES, key=len, reverse=True) if body.endswith("_" + c)), None)
        if com:
            raw.setdefault((body[: -len(com) - 1], com), {})[edge] = float(val)
    return {k: Band(v.get("floor", float("inf")), v.get("ceiling", 0.0)) for k, v in raw.items()}


def _desk_long(conn) -> dict[tuple[str, str], tuple[float, float]]:
    """(node, commodity) -> (qty, cost) of goods the desk bought and still holds (fills replayed in order)."""
    long_: dict[tuple[str, str], tuple[float, float]] = {}
    for node, com, side, px, q in conn.execute(text(
            "SELECT node_id, commodity, our_side, price_usd, quantity_t FROM fills "
            "WHERE our_side IN ('buy','sell') ORDER BY tick, fill_id")):
        qty, cost = long_.get((node, com), (0.0, 0.0))
        if side == "buy":
            long_[(node, com)] = (qty + q, cost + px * q * (1 + C.P2P_FEE))
        elif qty > 0:
            take = min(q, qty)
            long_[(node, com)] = (qty - take, cost - cost / qty * take)
    return {k: v for k, v in long_.items() if v[0] > 1e-9}


def _desk_pnl(conn, last_prices: dict[tuple[str, str], float]) -> float:
    """Trading P&L on goods the DESK bought: realized on sells up to the desk-bought quantity (vs average
    cost, fees included), plus the open desk-bought quantity marked to the last trade (or at cost).
    Selling stock we already owned is inventory turning into cash, not trading profit: it counts 0, so it
    can never hide a trading loss from the drawdown stop."""
    pnl, long_ = 0.0, {}
    for node, com, side, px, q in conn.execute(text(
            "SELECT node_id, commodity, our_side, price_usd, quantity_t FROM fills "
            "WHERE our_side IN ('buy','sell') ORDER BY tick, fill_id")):
        qty, cost = long_.get((node, com), (0.0, 0.0))
        if side == "buy":
            long_[(node, com)] = (qty + q, cost + px * q * (1 + C.P2P_FEE))
        else:
            take = min(q, qty)
            if take > 0:
                avg = cost / qty
                pnl += take * (px * (1 - C.P2P_FEE) - avg)
                long_[(node, com)] = (qty - take, cost - avg * take)
    for pair, (qty, cost) in long_.items():
        if qty > 1e-9:
            pnl += qty * last_prices.get(pair, cost / qty) - cost
    return pnl


def load(conn: Connection, our_company: str | None = None, match_end_tick: int | None = None,
         macro_lookback: int = 100, leaderboard_lookback: int = 300) -> DeskInputs:
    notes: list[str] = []
    pol = _policy(conn)
    tel = conn.execute(text("SELECT tick, cash_usd, credit_debt_usd FROM telemetry "
                            "ORDER BY tick DESC, stream_epoch DESC LIMIT 1")).first()
    cursor = conn.execute(text("SELECT last_tick FROM stream_cursor WHERE id = 1")).scalar()
    tick = max(int(tel[0]) if tel else 0, int(cursor or 0))
    max_age = int(pol.get("stale_data_ticks", 10))
    cash_fresh = tel is not None and tick - int(tel[0]) <= max_age

    def fresh_market(source):
        at, payload = _latest_market(conn, source, tick)
        return (at, payload) if at is not None and tick - at <= max_age else (None, None)
    if not tel:
        notes.append("no telemetry yet")
    elif not cash_fresh:
        notes.append("cash telemetry stale: new commitments blocked")

    # Public market data (world cache)
    ob_tick, ob = fresh_market("orderbook")
    rf_tick, rfps = fresh_market("rfps")
    _, listings = fresh_market("p2p_listings")
    mc_tick, macro = fresh_market("macro")
    _, macro_past = _latest_market(conn, "macro", (mc_tick or 0) - macro_lookback) if mc_tick else (None, None)
    lb_tick, lb = fresh_market("leaderboard")
    _, lb_past = _latest_market(conn, "leaderboard", (lb_tick or 0) - leaderboard_lookback) if lb_tick else (None, None)
    data_ticks = [t for t in (ob_tick, rf_tick, mc_tick, lb_tick) if t is not None]
    dms = [{"id": r[0], "sender_id": r[1], "topic": r[2], "body": r[3]} for r in conn.execute(text(
        "SELECT dm_id, sender_id, topic, body_text FROM dm_inbox WHERE tick >= :t ORDER BY tick"), {"t": tick - 16})]
    snaps = Snapshots(orderbooks=_orderbooks(ob), rfps=rfps, listings=listings, macro=macro, macro_past=macro_past,
                      leaderboard=lb, leaderboard_past=lb_past, dm_rows=dms,
                      data_tick=min(max(data_ticks, default=tick), int(tel[0])) if cash_fresh
                      else tick - max_age - 1)

    last_prices = {}
    for t in (ob or {}).get("recent_trades", []):
        if t.get("node_id") and t.get("commodity") and t.get("price") is not None:
            last_prices[(t["node_id"], t["commodity"])] = float(t["price"])

    # Our orders (world cache)
    orders = [dict(r) for r in conn.execute(text(
        "SELECT order_id, node_id, commodity, side, limit_price_usd, quantity_t, remaining_t, status, updated_tick "
        "FROM orders")).mappings()]
    open_orders = [o for o in orders if o["status"] in OPEN_ORDER]
    # Exposure = desk-held inventory at cost + open buy orders. Counting only open orders would let
    # filled buys drop out of the cap, so the book could grow past its limit over many ticks.
    exposure: dict[tuple[str, str], float] = {k: cost for k, (q, cost) in _desk_long(conn).items()}
    for o in open_orders:
        if o["side"] == "buy":
            q = o["remaining_t"] if o["remaining_t"] is not None else o["quantity_t"]
            exposure[(o["node_id"], o["commodity"])] = exposure.get((o["node_id"], o["commodity"]), 0.0) + \
                o["limit_price_usd"] * q * (1 + C.P2P_FEE)

    # Missions (daemon). Unknown budgets count as the full cap (fail safe).
    committed, unknown_budgets, active_launch, revenue_assets = committed_budget(
        conn, float(pol.get("per_mission_cap_usd", DEFAULT_MISSION_CAP)))
    if unknown_budgets:
        notes.append(f"{unknown_budgets} active mission(s) without max_spend_usd: counted at the full cap")
    blind, blind_why = fills_blind(conn)
    if blind:
        notes.append("trading P&L not measurable: " + blind_why)
    pending = conn.execute(text("SELECT count(*) FROM batches WHERE batch_id LIKE 'm:%' AND status IN ('pending', 'sent', 'queued', 'deduplicated', 'unconfirmed')")
                           ).scalar() or 0

    # RFP commitments (daemon) and our open bids (world)
    rfp_commit, rfp_delivery, open_rfps = 0.0, 0.0, 0
    for (ob_json,) in conn.execute(text("SELECT obligation_json FROM commitments "
                                        "WHERE source = 'rfp' AND status IN ('open', 'at_risk')")):
        o = _j(ob_json) or {}
        delivery = float(o.get("delivery_cost_usd") or 0)
        rfp_delivery += delivery
        rfp_commit += float(o.get("bond_usd") or 0) + delivery
        open_rfps += 1
    for (bid,) in conn.execute(text("SELECT my_bid_usd FROM rfps WHERE status = 'open' AND my_bid_usd IS NOT NULL")):
        rfp_commit += C.RFP_BOND * float(bid)
        open_rfps += 1

    # Links and custody
    link_ok: dict[str, bool] = {}
    for node, tier in conn.execute(text("""
            SELECT a.node_id, a.link_tier FROM assembly_telemetry a
            JOIN (SELECT assembly_id, max(tick) AS mt FROM assembly_telemetry GROUP BY assembly_id) m
              ON a.assembly_id = m.assembly_id AND a.tick = m.mt
              WHERE a.tick BETWEEN :oldest AND :tick"""), {"oldest": tick - max_age, "tick": tick}):
        if node:
            link_ok[node] = link_ok.get(node, False) or tier == "high_gain_pass"
    custody = _inventories(conn, tick, max_age)
    if not custody:
        notes.append("no inventories snapshot: custody empty (sells blocked)")
    # Only explicit, current provenance evidence counts. Unknown snapshot formats leave exports on hold.
    proof = _inventories(conn, tick, max_age, "off_earth_provenance")
    exports = {k: min(v, proof[k]) for k, v in custody.items() if k[1] in C.EXPORT_COMMODITIES
               and (k[0] == "earth" or k[0].startswith("earth_")) and v > 0 and proof.get(k, 0) > 0}
    if any(k[1] in C.EXPORT_COMMODITIES and v > exports.get(k, 0) for k, v in custody.items()):
        notes.append("unverified off-Earth provenance: export withheld")

    bands = _bands(pol)
    rfp_costs = {}
    for key, inputs_json in conn.execute(text("""
            SELECT p.option_key, p.inputs_json FROM payback_rows p
            JOIN (SELECT option_key, max(tick) AS mt FROM payback_rows WHERE lane = 'e_rfp' GROUP BY option_key) m
              ON p.option_key = m.option_key AND p.tick = m.mt WHERE p.lane='e_rfp'
              AND p.tick BETWEEN :lo AND :t"""), {"lo": tick-max_age, "t": tick}):
        i = _j(inputs_json) or {}
        if key.startswith("rfp:") and "cost_usd" in i and "p_deliver" in i:
            val = lambda v: v["value"] if isinstance(v, dict) else v  # noqa: E731
            rfp_costs[key[4:]] = (float(val(i["cost_usd"])), float(val(i["p_deliver"])))

    ctx = Context(tick=tick, bands=bands, custody=custody, link_ok=link_ok, export_holdings=exports,
                  export_floors={com: b.floor for (node, com), b in bands.items() if com in C.EXPORT_COMMODITIES},
                  macro=parse_macro(macro) if macro else {}, rfp_costs=rfp_costs,
                  vehicle_free=not active_launch)
    book = Book(liquid_cash=float(tel[1]) if tel else 0.0, debt=float(tel[2]) if tel else 0.0,
                revenue_assets=revenue_assets, committed_usd=max(0.0, committed),
                desk_pnl_usd=_desk_pnl(conn, last_prices), pnl_blind=blind or not cash_fresh,
                open_rfps=open_rfps, rfp_commitments_usd=rfp_commit, rfp_delivery_reserved_usd=rfp_delivery,
                exposure=exposure, custody=dict(custody), resting_orders=len(open_orders))
    cfg = DeskConfig(reserve_floor_usd=float(pol.get("reserve_floor_usd", 600_000)),
                     tier2_unlocked=pol.get("tier2_unlocked", 0) == 1, killed=pol.get("halt", 0) == 1,
                     autonomy_level=int(pol.get("autonomy_level", 0)), stale_data_ticks=max_age)
    return DeskInputs(snaps, ctx, book, cfg, open_orders, our_company, pending > 0, match_end_tick, notes)


def evaluate_tick(conn: Connection, *, our_company: str, match_end_tick: int,
                  rfp_fulfillment_ready: bool = False) -> TickResult:
    """Build one daemon-facing proposal set. The caller owns the lease, persistence and dispatch.

    Keep RFPs out until the caller can reserve delivery cash and vehicle capacity through settlement.
    The deterministic inputs and batch keys let a restarted daemon evaluate the same tick again.
    """
    data = load(conn, our_company=our_company, match_end_tick=match_end_tick)
    # No speculative buy budget in the running desk. Explicit mission supplies have their own check.
    data.config.book_frac_by_stage = (0.0, 0.0, 0.0)
    if not rfp_fulfillment_ready:
        data.snapshots.rfps = None
    result = evaluate(data.snapshots, data.context, data.config, data.book,
                      our_company=data.our_company, our_orders=data.our_orders,
                      mission_pending=data.mission_pending, match_end_tick=data.match_end_tick)
    result.trace.extend({"tick": data.context.tick, "event": "input_hold", "why": note}
                        for note in data.notes)
    return result
