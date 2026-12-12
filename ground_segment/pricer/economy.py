"""Live money and resources for Mission Control (read-only DB queries, no secrets).

Two entry points, both cheap enough to call every second:

  status_nev(conn), status_revenue(conn)  -> the exact `nev` and `revenue` blocks of /status (research/13 §11)
  economy(conn)                           -> the full live ledger for an Economy panel / GET /economy

S5 (AVemmos) mounts them in ground_segment/web; S4 owns the numbers.
Sim dollars and real dollars are never mixed: LLM spend (agent_calls.cost_usd) is real money
and is reported separately under `real_usd`.
"""
from __future__ import annotations

import json
from statistics import median

from . import store
from ..desk import snapshots

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..common.db import now_ms

P2P_FEE = 0.005
SERIES_POINTS = 300
OPEN_ORDER = ("open", "resting", "partially_filled")
TERMINAL = ("COMPLETE", "FAILED", "PARKED", "CANCELED", "SETTLED", "DEFAULTED", "LOST", "NO_BID", "REJECTED",
            "DECLINED", "OPERATING")


def _j(s):
    try:
        return json.loads(s) if s else None
    except ValueError:
        return None


def _scalar(conn, sql, **kw):
    return conn.execute(text(sql), kw).scalar()


def _latest_sample(conn) -> dict | None:
    """Newest nev_samples row; until the world cache supplies NEV (whoami), fall back to the ingestor's
    telemetry for cash, debt and revenue counters (nev_usd is then None: unknown, not guessed)."""
    r = conn.execute(text("SELECT * FROM nev_samples ORDER BY tick DESC LIMIT 1")).mappings().first()
    t = conn.execute(text("""SELECT tick, cash_usd, credit_debt_usd, orbital_compute_revenue_usd,
                             beamed_power_revenue_usd FROM telemetry ORDER BY tick DESC, stream_epoch DESC LIMIT 1""")).first()
    if r and (t is None or r["tick"] >= t[0]):
        return dict(r)
    if t is None:
        return dict(r) if r else None
    return {"tick": t[0], "nev_usd": None, "cash_usd": t[1], "debt_usd": t[2], "off_earth_assets_usd": None,
            "compute_revenue_cum_usd": t[3], "power_revenue_cum_usd": t[4], "lane_breakdown_json": json.dumps(
                {"b_compute": t[3] or 0.0, "c_energy": t[4] or 0.0}, sort_keys=True, separators=(",", ":")),
            "source": "telemetry"}


_TELEMETRY_COL = {"cash_usd": "cash_usd", "debt_usd": "credit_debt_usd"}


def _series(conn, col: str, points: int = SERIES_POINTS) -> list[list]:
    rows = conn.execute(text(f"SELECT tick, {col} FROM nev_samples WHERE {col} IS NOT NULL "
                             f"ORDER BY tick DESC LIMIT :n"), {"n": points}).all()
    if not rows and col in _TELEMETRY_COL:
        rows = conn.execute(text(f"SELECT tick, {_TELEMETRY_COL[col]} FROM telemetry "
                                 f"ORDER BY tick DESC LIMIT :n"), {"n": points}).all()
    return [[int(t), float(v)] for t, v in reversed(rows)]


def _lane_rates(conn, window: int) -> dict[str, float]:
    """Revenue per tick by lane, from cumulative counters over the last `window` ticks."""
    rows = conn.execute(text("SELECT tick, lane_breakdown_json FROM nev_samples ORDER BY tick DESC LIMIT :n"),
                        {"n": window + 1}).all()
    if len(rows) < 2:     # no NEV samples yet: the same counters straight from telemetry
        rows = [(t, json.dumps({"b_compute": c or 0.0, "c_energy": pw or 0.0})) for t, c, pw in conn.execute(text(
            """SELECT tick, orbital_compute_revenue_usd, beamed_power_revenue_usd FROM telemetry
               ORDER BY tick DESC LIMIT :n"""), {"n": window + 1})]
    if len(rows) < 2:
        return {}
    (t1, new), (t0, old) = rows[0], rows[-1]
    a, b = _j(new) or {}, _j(old) or {}
    dt = max(1, int(t1) - int(t0))
    return {k: round((float(a.get(k) or 0) - float(b.get(k) or 0)) / dt, 2) for k in sorted(set(a) | set(b))}


# ---- /status blocks (exact shapes) -------------------------------------------

def status_nev(conn: Connection) -> dict:
    s = _latest_sample(conn)
    return {"nev_usd": float(s["nev_usd"]) if s and s["nev_usd"] is not None else 0.0,
            "cash_usd": float(s["cash_usd"]) if s else 0.0,
            "debt_usd": float(s["debt_usd"]) if s else 0.0, "series": _series(conn, "nev_usd")}


def status_revenue(conn: Connection) -> dict:
    s = _latest_sample(conn)
    return {"per_tick_by_lane": _lane_rates(conn, 1),
            "compute_cum_usd": float(s["compute_revenue_cum_usd"] or 0) if s else 0.0,
            "power_cum_usd": float(s["power_revenue_cum_usd"] or 0) if s else 0.0}


# ---- full live ledger --------------------------------------------------------

def _priorities(conn, options) -> list[dict]:
    from .priorities import recommend
    try:
        return recommend(conn, options)
    except Exception as e:   # a ranking bug must never take the money panel down
        return [{"rank": 1, "action": "priorities unavailable", "why": repr(e)[:200], "refs": [], "priority": "info"}]


def economy(conn: Connection, burn_window: int = 60) -> dict:
    s = _latest_sample(conn)
    first = conn.execute(text("SELECT tick, nev_usd, cash_usd, debt_usd, compute_revenue_cum_usd, power_revenue_cum_usd FROM nev_samples ORDER BY tick LIMIT 1")).first()
    pol = {r[0]: r[1] for r in conn.execute(text("SELECT param_name, param_value FROM policy_params"))}
    reserve = float(pol.get("reserve_floor_usd", 600_000))
    tick = int(s["tick"]) if s else None
    cash = float(s["cash_usd"]) if s else 0.0
    debt = float(s["debt_usd"]) if s else 0.0
    nev = float(s["nev_usd"]) if s and s["nev_usd"] is not None else None
    nev_source = (s or {}).get("source", "nev_samples") if s else None

    # Money already spoken for (unknown mission budgets count as the full cap, same rule as the desk)
    from ..desk.inputs import DEFAULT_MISSION_CAP, committed_budget
    committed, unknown_budgets, _, _ = committed_budget(conn, float(pol.get("per_mission_cap_usd", DEFAULT_MISSION_CAP)))
    escrow_orders = 0.0
    for side, px, q, rem in conn.execute(text(
            "SELECT side, limit_price_usd, quantity_t, remaining_t FROM orders WHERE status IN ('open','resting','partially_filled')")):
        if side == "buy":
            escrow_orders += px * (rem if rem is not None else q)
    escrow_bonds = 0.1 * float(_scalar(conn, "SELECT coalesce(sum(my_bid_usd), 0) FROM rfps "
                                             "WHERE status = 'open' AND my_bid_usd IS NOT NULL") or 0)
    from ..desk.inputs import outstanding_delivery_cost
    delivery = outstanding_delivery_cost(conn)
    free = cash - debt - reserve - committed - delivery

    # Burn and runway: cash change per tick over the window, revenue included (net burn)
    past = conn.execute(text("SELECT tick, cash_usd FROM nev_samples WHERE tick <= :t ORDER BY tick DESC LIMIT 1"),
                        {"t": (tick or 0) - burn_window}).first() if s else None
    if s and past is None:
        past = conn.execute(text("SELECT tick, cash_usd FROM telemetry WHERE tick <= :t ORDER BY tick DESC LIMIT 1"),
                            {"t": tick - burn_window}).first()
    if s and past is None:   # less history than the window: use the oldest point we have (>= 5 ticks back)
        src = "nev_samples" if s.get("source") != "telemetry" else "telemetry"
        past = conn.execute(text(f"SELECT tick, cash_usd FROM {src} WHERE tick <= :t ORDER BY tick LIMIT 1"),
                            {"t": tick - 5}).first()
    burn = None
    if past and tick is not None and tick > past[0]:
        burn = round((float(past[1]) - cash) / (tick - past[0]), 2)       # + = cash going down
    runway = None if not burn or burn <= 0 else int(max(0.0, free) / burn)

    baseline = first or conn.execute(text("""SELECT tick, NULL, cash_usd, credit_debt_usd,
        orbital_compute_revenue_usd, beamed_power_revenue_usd FROM telemetry ORDER BY tick LIMIT 1""")).first()
    start = baseline[0] if baseline else 0
    # Metered spend we can attribute exactly (sim $), and real $ separately
    hitl = float(_scalar(conn, "SELECT coalesce(sum(cost_usd), 0) FROM stand_runs WHERE created_tick>:t AND created_tick<=:end", t=start, end=tick) or 0)
    state_pulls = float(_scalar(conn, "SELECT coalesce(sum(cost_usd), 0) FROM world_snapshots WHERE tick>:t AND tick<=:end", t=start, end=tick) or 0)
    fees = float(_scalar(conn, "SELECT coalesce(sum(price_usd * quantity_t), 0) FROM fills "
                               "WHERE our_side IN ('buy','sell') AND tick>:t AND tick<=:end", t=start, end=tick) or 0) * P2P_FEE
    llm = float(_scalar(conn, "SELECT coalesce(sum(cost_usd), 0) FROM agent_calls WHERE canary = 0") or 0)
    llm_hour = float(_scalar(conn, "SELECT coalesce(sum(cost_usd), 0) FROM agent_calls WHERE canary = 0 "
                                   "AND created_ms >= :t", t=now_ms() - 3_600_000) or 0)
    rev_cum = (float(s["compute_revenue_cum_usd"] or 0) + float(s["power_revenue_cum_usd"] or 0)) if s else 0.0
    # Net of opening revenue counters and changes in debt. Escrow and asset conversions may remain.
    cash_spent = (baseline[2] - cash + debt - baseline[3] + rev_cum - (baseline[4] or 0)
                  - (baseline[5] or 0)) if baseline and s else 0.0
    receipt_cost = 0
    unpriced = []
    for r in conn.execute(text("""
            SELECT r.stream_epoch, r.seq, r.payload_json, a.kind FROM receipts r
            JOIN batch_actions a ON a.receipt_epoch=r.stream_epoch AND a.receipt_seq=r.seq
            WHERE r.tick>:lo AND r.tick<=:hi AND r.ok=1 AND a.kind IN ('build_assembly','spot_trade','build_earth_pad')
            ORDER BY r.tick DESC"""), {"lo":start, "hi":tick}):
        amount = (_j(r.payload_json) or {}).get("cost_usd")
        if type(amount) in (float,int) and amount >= 0:
            receipt_cost += amount
        else:
            unpriced.append(f"receipt:{r.stream_epoch}:{r.seq}")
    residual = round(cash_spent - hitl - state_pulls - fees - receipt_cost, 2)

    # Resources: newest row per assembly
    fleet = []
    for r in conn.execute(text("""
            SELECT a.assembly_id, a.label, a.node_id, a.link_tier, a.health, a.fuel_t, a.battery_kwh,
                   a.bus_temp_k, a.has_fault, a.alive, a.status, a.tick
            FROM assembly_telemetry a
            JOIN (SELECT assembly_id, max(tick) AS mt FROM assembly_telemetry GROUP BY assembly_id) m
              ON a.assembly_id = m.assembly_id AND a.tick = m.mt ORDER BY a.assembly_id""")).mappings():
        fleet.append({k: r[k] for k in ("assembly_id", "label", "node_id", "link_tier", "health", "fuel_t",
                                        "battery_kwh", "bus_temp_k", "status")}
                     | {"fault": bool(r["has_fault"]), "alive": r["alive"] != 0, "as_of_tick": int(r["tick"])})
    inv_row = conn.execute(text("SELECT tick, payload_json FROM world_snapshots WHERE source IN ('state','telemetry_full','telemetry_compact') "
                                "ORDER BY tick DESC, fetched_ms DESC LIMIT 1")).first()
    inventories = ((_j(inv_row[1]) or {}).get("inventories") if inv_row else None) or {}

    # Desk
    desk_open = int(_scalar(conn, "SELECT count(*) FROM orders WHERE status IN ('open','resting','partially_filled')") or 0)
    desk_fills = int(_scalar(conn, "SELECT count(*) FROM fills WHERE our_side IN ('buy','sell')") or 0)

    now = max(tick or 0, _scalar(conn, "SELECT last_tick FROM stream_cursor WHERE id=1") or 0)
    max_age = int(pol.get("stale_data_ticks", 10))
    payback_rows = store.current_paybacks(conn, now, max_age)
    observed = _scalar(conn, "SELECT max(tick) FROM world_snapshots WHERE source='whoami' AND tick<=:t", t=now)
    experiments = [dict(r) for r in conn.execute(text(
        "SELECT experiment_id, start_tick, end_tick, delta_usd, verdict FROM nev_experiments ORDER BY experiment_id")
    ).mappings()]

    for experiment in experiments:
        if experiment["experiment_id"] == "NX-1":
            experiment["opening_cash_minus_nev_usd"] = experiment.pop("delta_usd")
            experiment["delta_usd"] = None
    from ..desk.inputs import load as load_desk
    from .opportunities import compute_options

    desk_inputs = load_desk(conn)
    options = compute_options(conn)
    from .priorities import pad_case
    return {
        "tick": tick, "generated_ms": now_ms(),
        "money": {
            "nev_as_of_tick": observed, "nev_stale": observed is None or now-observed > max_age,
            "rfp_delivery_reserved_usd": delivery,
            "nev_usd": nev, "nev_source": nev_source, "cash_usd": cash, "debt_usd": debt,
            "nev_start_usd": float(first[1]) if first else None,
            "nev_change_usd": round(nev - float(first[1]), 2) if first and nev is not None else None,
            "nev_change_pct": round(100 * (nev - float(first[1])) / float(first[1]), 2)
            if first and first[1] and nev is not None else None,
            "reserve_floor_usd": reserve, "committed_missions_usd": round(committed, 2),
            "missions_with_unknown_budget": unknown_budgets,
            "escrow_orders_usd": round(escrow_orders, 2), "escrow_rfp_bonds_usd": round(escrow_bonds, 2),
            "free_cash_usd": round(free, 2), "net_burn_per_tick_usd": burn, "runway_ticks_to_reserve": runway,
            "halt": pol.get("halt", 0) == 1, "tier2_unlocked": pol.get("tier2_unlocked", 0) == 1,
        },
        "revenue": {"per_tick_by_lane": _lane_rates(conn, 1), "avg_30_ticks_by_lane": _lane_rates(conn, 30),
                    "cum_usd": round(rev_cum, 2)},
        "spend": {"cash_spent_total_usd": round(cash_spent, 2), "hitl_usd": hitl, "state_pull_overage_usd": state_pulls,
                  "p2p_fees_usd": round(fees, 2), "other_usd": residual, "unreconciled_usd": residual,
                  "from_tick": start, "receipt_cost_usd": round(receipt_cost, 2),
                  "unpriced_receipts": unpriced[:20], "unpriced_count": len(unpriced)},
        "real_usd": {"llm_total_usd": round(llm, 2), "llm_last_hour_usd": round(llm_hour, 2)},
        "resources": {"fleet": fleet, "totals": {
            "assemblies": len(fleet), "alive": sum(1 for f in fleet if f["alive"]),
            "faults": sum(1 for f in fleet if f["fault"]),
            "fuel_t": round(sum(f["fuel_t"] or 0 for f in fleet), 3),
            "battery_kwh": round(sum(f["battery_kwh"] or 0 for f in fleet), 1)},
            "inventories": inventories, "inventories_as_of_tick": int(inv_row[0]) if inv_row else None},
        "desk": {"open_orders": desk_open, "fills": desk_fills,
                 "exposure_usd": round(desk_inputs.book.total_exposure, 2),
                 "pnl_usd": None if desk_inputs.book.pnl_blind else round(desk_inputs.book.desk_pnl_usd, 2)},
        "payback": payback_rows, "nev_experiments": experiments,
        "priorities": _priorities(conn, options),
        "compute_opportunities": options, "second_dish": pad_case(conn, now),
        "market_watch": _watch(conn, now, max_age, desk_inputs.config.license_floor_usd),
        "series": {"nev": _series(conn, "nev_usd"), "cash": _series(conn, "cash_usd")},
    }


def _watch(conn, tick, max_age, license_floor):
    """Quotes describe asks, never guaranteed proceeds. Missing feeds stay visibly unknown."""
    watch = {"speculative_budget_usd": 0, "license_floor_usd": license_floor, "ages": {}}
    for source in ("orderbook", "rfps", "p2p_listings", "macro"):
        snap = store.latest_market(conn, source)
        age = tick - snap[0] if snap else None
        watch["ages"][source] = age
        if age is None or not 0 <= age <= max_age:
            continue
        payload = snap[1]
        try:
            if source == "orderbook" and ("orders" in payload or "bids" in payload or "asks" in payload):
                orders, trades = snapshots.orderbook(payload)
                watch.update(bids=sum(o.side == "buy" for o in orders), asks=sum(o.side == "sell" for o in orders),
                             recent_trades=len(trades))
            if source == "rfps" and "rfps" in payload:
                requests = snapshots.rfps(payload)
                watch.update(rfps_seen=len(requests), bid_windows_open=sum(
                    r.status == "open" and r.bid_deadline_tick >= tick + 5 and r.my_bid is None for r in requests))
            if source == "p2p_listings" and "listings" in payload:
                asks = [a.unit_price for a in snapshots.listings(payload) if a.service_kind == "software_license"]
                watch.update(license_asks=len(asks), license_asks_at_floor=sum(p >= license_floor for p in asks),
                             license_median_ask_usd=median(asks) if asks else None)
        except (KeyError, TypeError, ValueError):
            continue
    return watch
