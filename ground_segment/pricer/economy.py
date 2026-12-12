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
    r = conn.execute(text("SELECT * FROM nev_samples ORDER BY tick DESC LIMIT 1")).mappings().first()
    return dict(r) if r else None


def _series(conn, col: str, points: int = SERIES_POINTS) -> list[list]:
    rows = conn.execute(text(f"SELECT tick, {col} FROM nev_samples WHERE {col} IS NOT NULL "
                             f"ORDER BY tick DESC LIMIT :n"), {"n": points}).all()
    return [[int(t), float(v)] for t, v in reversed(rows)]


def _lane_rates(conn, window: int) -> dict[str, float]:
    """Revenue per tick by lane, from cumulative counters over the last `window` ticks."""
    rows = conn.execute(text("SELECT tick, lane_breakdown_json FROM nev_samples ORDER BY tick DESC LIMIT :n"),
                        {"n": window + 1}).all()
    if len(rows) < 2:
        return {}
    (t1, new), (t0, old) = rows[0], rows[-1]
    a, b = _j(new) or {}, _j(old) or {}
    dt = max(1, int(t1) - int(t0))
    return {k: round((float(a.get(k) or 0) - float(b.get(k) or 0)) / dt, 2) for k in sorted(set(a) | set(b))}


# ---- /status blocks (exact shapes) -------------------------------------------

def status_nev(conn: Connection) -> dict:
    s = _latest_sample(conn)
    return {"nev_usd": float(s["nev_usd"]) if s else 0.0, "cash_usd": float(s["cash_usd"]) if s else 0.0,
            "debt_usd": float(s["debt_usd"]) if s else 0.0, "series": _series(conn, "nev_usd")}


def status_revenue(conn: Connection) -> dict:
    s = _latest_sample(conn)
    return {"per_tick_by_lane": _lane_rates(conn, 1),
            "compute_cum_usd": float(s["compute_revenue_cum_usd"] or 0) if s else 0.0,
            "power_cum_usd": float(s["power_revenue_cum_usd"] or 0) if s else 0.0}


# ---- full live ledger --------------------------------------------------------

def economy(conn: Connection, burn_window: int = 60) -> dict:
    s = _latest_sample(conn)
    first = conn.execute(text("SELECT tick, nev_usd, cash_usd FROM nev_samples ORDER BY tick LIMIT 1")).first()
    pol = {r[0]: r[1] for r in conn.execute(text("SELECT param_name, param_value FROM policy_params"))}
    reserve = float(pol.get("reserve_floor_usd", 600_000))
    tick = int(s["tick"]) if s else None
    cash = float(s["cash_usd"]) if s else 0.0
    debt = float(s["debt_usd"]) if s else 0.0
    nev = float(s["nev_usd"]) if s else 0.0

    # Money already spoken for
    committed = 0.0
    for wf, state, params in conn.execute(text("SELECT workflow, state, params_json FROM missions WHERE canary = 0")):
        p = _j(params) or {}
        if wf in ("launch_mission", "capex") and state not in TERMINAL:
            committed += max(0.0, float(p.get("max_spend_usd") or 0) - float(p.get("spent_usd") or 0))
    escrow_orders = 0.0
    for side, px, q, rem in conn.execute(text(
            "SELECT side, limit_price_usd, quantity_t, remaining_t FROM orders WHERE status IN ('open','resting','partially_filled')")):
        if side == "buy":
            escrow_orders += px * (rem if rem is not None else q)
    escrow_bonds = 0.1 * float(_scalar(conn, "SELECT coalesce(sum(my_bid_usd), 0) FROM rfps "
                                             "WHERE status = 'open' AND my_bid_usd IS NOT NULL") or 0)
    free = cash - debt - reserve - committed

    # Burn and runway: cash change per tick over the window, revenue included (net burn)
    past = conn.execute(text("SELECT tick, cash_usd FROM nev_samples WHERE tick <= :t ORDER BY tick DESC LIMIT 1"),
                        {"t": (tick or 0) - burn_window}).first() if s else None
    burn = None
    if past and tick is not None and tick > past[0]:
        burn = round((float(past[1]) - cash) / (tick - past[0]), 2)       # + = cash going down
    runway = None if not burn or burn <= 0 else int(max(0.0, cash - reserve) / burn)

    # Metered spend we can attribute exactly (sim $), and real $ separately
    hitl = float(_scalar(conn, "SELECT coalesce(sum(cost_usd), 0) FROM stand_runs") or 0)
    state_pulls = float(_scalar(conn, "SELECT coalesce(sum(cost_usd), 0) FROM world_snapshots") or 0)
    fees = float(_scalar(conn, "SELECT coalesce(sum(price_usd * quantity_t), 0) FROM fills "
                               "WHERE our_side IN ('buy','sell')") or 0) * P2P_FEE
    llm = float(_scalar(conn, "SELECT coalesce(sum(cost_usd), 0) FROM agent_calls WHERE canary = 0") or 0)
    llm_hour = float(_scalar(conn, "SELECT coalesce(sum(cost_usd), 0) FROM agent_calls WHERE canary = 0 "
                                   "AND created_ms >= :t", t=now_ms() - 3_600_000) or 0)
    rev_cum = (float(s["compute_revenue_cum_usd"] or 0) + float(s["power_revenue_cum_usd"] or 0)) if s else 0.0
    cash_spent = (float(first[2]) - cash + rev_cum) if (first and s) else 0.0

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
    inv_row = conn.execute(text("SELECT tick, payload_json FROM world_snapshots WHERE source IN ('state','telemetry_full') "
                                "ORDER BY tick DESC, fetched_ms DESC LIMIT 1")).first()
    inventories = ((_j(inv_row[1]) or {}).get("inventories") if inv_row else None) or {}

    # Desk
    desk_open = int(_scalar(conn, "SELECT count(*) FROM orders WHERE status IN ('open','resting','partially_filled')") or 0)
    desk_fills = int(_scalar(conn, "SELECT count(*) FROM fills WHERE our_side IN ('buy','sell')") or 0)

    payback_rows = [dict(r) for r in conn.execute(text("""
        SELECT p.lane, p.option_key, p.capex_usd, p.revenue_per_tick_usd, p.payback_ticks, p.tick FROM payback_rows p
        JOIN (SELECT option_key, max(tick) AS mt FROM payback_rows GROUP BY option_key) m
          ON p.option_key = m.option_key AND p.tick = m.mt ORDER BY p.lane, p.option_key""")).mappings()]
    experiments = [dict(r) for r in conn.execute(text(
        "SELECT experiment_id, start_tick, end_tick, delta_usd, verdict FROM nev_experiments ORDER BY experiment_id")
    ).mappings()]

    return {
        "tick": tick, "generated_ms": now_ms(),
        "money": {
            "nev_usd": nev, "cash_usd": cash, "debt_usd": debt,
            "nev_start_usd": float(first[1]) if first else None,
            "nev_change_usd": round(nev - float(first[1]), 2) if first else None,
            "nev_change_pct": round(100 * (nev - float(first[1])) / float(first[1]), 2) if first and first[1] else None,
            "reserve_floor_usd": reserve, "committed_missions_usd": round(committed, 2),
            "escrow_orders_usd": round(escrow_orders, 2), "escrow_rfp_bonds_usd": round(escrow_bonds, 2),
            "free_cash_usd": round(free, 2), "net_burn_per_tick_usd": burn, "runway_ticks_to_reserve": runway,
            "halt": pol.get("halt", 0) == 1, "tier2_unlocked": pol.get("tier2_unlocked", 0) == 1,
        },
        "revenue": {"per_tick_by_lane": _lane_rates(conn, 1), "avg_30_ticks_by_lane": _lane_rates(conn, 30),
                    "cum_usd": round(rev_cum, 2)},
        "spend": {"cash_spent_total_usd": round(cash_spent, 2), "hitl_usd": hitl, "state_pull_overage_usd": state_pulls,
                  "p2p_fees_usd": round(fees, 2), "other_usd": round(cash_spent - hitl - state_pulls - fees, 2)},
        "real_usd": {"llm_total_usd": round(llm, 2), "llm_last_hour_usd": round(llm_hour, 2)},
        "resources": {"fleet": fleet, "totals": {
            "assemblies": len(fleet), "alive": sum(1 for f in fleet if f["alive"]),
            "faults": sum(1 for f in fleet if f["fault"]),
            "fuel_t": round(sum(f["fuel_t"] or 0 for f in fleet), 3),
            "battery_kwh": round(sum(f["battery_kwh"] or 0 for f in fleet), 1)},
            "inventories": inventories, "inventories_as_of_tick": int(inv_row[0]) if inv_row else None},
        "desk": {"open_orders": desk_open, "fills": desk_fills},
        "payback": payback_rows, "nev_experiments": experiments,
        "series": {"nev": _series(conn, "nev_usd"), "cash": _series(conn, "cash_usd")},
    }
