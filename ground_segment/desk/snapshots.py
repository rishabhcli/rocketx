"""Normalize public market payloads into small typed records.

The live JSON field names are NOT confirmed offline (the portal archive gives
endpoint descriptions, not schemas). Every raw-field lookup lives in this file
so one person can fix them against /v1/schema at 10:30 without touching logic.
Lookups marked CONFIRM are best guesses from the portal text.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class RestingOrder:
    node_id: str
    commodity: str
    side: str
    limit_price: float
    quantity: float
    company_id: str | None = None


@dataclass(frozen=True)
class Trade:
    tick: int
    node_id: str
    commodity: str
    price: float
    quantity: float


@dataclass(frozen=True)
class Rfp:
    rfp_id: str
    ceiling: float
    bid_deadline_tick: int
    status: str
    bid_count: int
    my_bid: float | None
    payload: dict


@dataclass(frozen=True)
class Listing:
    listing_id: str
    company_id: str
    service_kind: str
    node_id: str
    unit_price: float
    capacity: float


@dataclass(frozen=True)
class MacroCurve:
    curve: str
    q_world: float
    q_cap: float
    price: float | None


@dataclass(frozen=True)
class LeaderRow:
    company_id: str
    nev: float
    debt: float | None
    rank: int | None = None


def _f(d: dict, *keys, default=None):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def orderbook(payload: dict) -> tuple[list[RestingOrder], list[Trade]]:
    # CONFIRM: "orders" / "bids"+"asks"; "recent_trades" is named in the portal.
    raw_orders = _f(payload, "orders", default=None)
    if raw_orders is None:
        raw_orders = [dict(o, side="buy") for o in payload.get("bids", [])] + \
                     [dict(o, side="sell") for o in payload.get("asks", [])]
    orders = [RestingOrder(
        node_id=o.get("node_id", payload.get("node_id", "")),
        commodity=o.get("commodity", payload.get("commodity", "")),
        side=o["side"], limit_price=float(_f(o, "limit_price", "price")),
        quantity=float(_f(o, "remaining_qty", "remaining", "quantity", "quantity_t", default=0.0)),
        company_id=o.get("company_id"),
    ) for o in raw_orders]
    trades = [Trade(
        tick=int(t.get("tick", 0)),
        node_id=t.get("node_id", payload.get("node_id", "")),
        commodity=t.get("commodity", payload.get("commodity", "")),
        price=float(_f(t, "price", "clearing_price")),
        quantity=float(_f(t, "quantity", "volume", default=0.0)),
    ) for t in payload.get("recent_trades", [])]
    return [o for o in orders if o.quantity > 0], trades


def rfps(payload: dict) -> list[Rfp]:
    # bid_count, my_bid and bid_deadline_tick are named in the portal; ceiling field CONFIRM.
    out = []
    for r in _f(payload, "rfps", "active", default=[]):
        out.append(Rfp(
            rfp_id=r["rfp_id"] if "rfp_id" in r else r["id"],
            ceiling=float(_f(r, "payout", "ceiling", "max_payout", "ceiling_usd")),   # live: "payout"
            bid_deadline_tick=int(r["bid_deadline_tick"]),
            status=r.get("status", "open"),
            bid_count=int(r.get("bid_count", 0)),
            my_bid=_f(r, "my_bid"),
            payload=r,
        ))
    return out


def listings(payload: dict) -> list[Listing]:
    return [Listing(
        listing_id=_f(x, "listing_id", "id"), company_id=x.get("company_id", ""),
        service_kind=x["service_kind"], node_id=x["node_id"],
        unit_price=float(x["unit_price"]), capacity=float(x.get("capacity", 0.0)),
    ) for x in _f(payload, "listings", default=[])]


def macro(payload: dict) -> dict[str, MacroCurve]:
    """Live shape (confirmed 2026-12-12): {"sectors": {name: {"tick_world_supply", "demand_capacity",
    "clearing_price_usd", "base_price_usd", "saturation_ratio"}}}, also under macro_economy.sectors."""
    curves = (payload.get("sectors") or (payload.get("macro_economy") or {}).get("sectors")
              or _f(payload, "curves", "demand", default=payload))
    out = {}
    for name in ("beamed_energy", "orbital_compute", "zero_g_manufacturing", "rare_metals"):
        c = curves.get(name) if isinstance(curves, dict) else None
        if c:
            q_cap = _f(c, "demand_capacity", "q_cap", "Q_cap")
            q_world = _f(c, "tick_world_supply", "q_world", "Q_world")
            if (not all(type(v) in (float, int) and math.isfinite(v) for v in (q_world, q_cap))
                    or q_cap <= 0 or q_world < 0):
                continue
            out[name] = MacroCurve(name, q_world, q_cap, _f(c, "clearing_price_usd", "price", "p"))
    return out


def leaderboard(payload: dict) -> list[LeaderRow]:
    """Protocol ICD 3.1: {tick, leaderboard: [{rank, score: {...}}]}.

    Inner score keys are CONFIRM; rivals' cash/debt are redacted, ours is not.
    """
    out = []
    for r in _f(payload, "leaderboard", "rows", default=[]):
        sc = r.get("score") if isinstance(r.get("score"), dict) else r
        nev = _f(sc, "net_economic_value", "nev", "total", default=None)
        if nev is None and not isinstance(r.get("score"), dict):
            nev = r.get("score")
        out.append(LeaderRow(
            company_id=_f(r, "company_id", "id", default=_f(sc, "company_id", default="")),
            nev=float(nev or 0.0),
            debt=_f(sc, "credit_debt", "debt"),
            rank=r.get("rank")))
    return out
