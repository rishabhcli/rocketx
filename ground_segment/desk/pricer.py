"""Deterministic pricer: reservation prices from the ledger. No model calls.

research/market-plan.md: "The trading desk / Pricer" and research/13 section 9.1.
Every function is pure so the Reviewer can recompute any number it sees.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import constants as C


# ---- Earth and export prices -------------------------------------------------

def earth_buy_price(mid: float, qty_t: float, commodity: str, region_mult: float = 1.0,
                    average_impact: bool = True) -> float:
    """Per-tonne cost of an Earth spot buy: mid * 1.07 * impact * region.

    The impact form (point vs average over the order) is CONFIRM AT 10:35 from
    the first fuel receipt; average is the conservative default for sizing.
    """
    k = C.impact_k(commodity)
    if qty_t <= 0:
        impact = 1.0
    elif average_impact:
        impact = (math.exp(k * qty_t) - 1.0) / (k * qty_t)
    else:
        impact = math.exp(k * qty_t)
    return mid * C.EARTH_ASK_MULT * impact * region_mult


def export_price(curve: str, q_world: float, q_cap: float, p_base: float | None = None) -> float:
    base = p_base if p_base is not None else C.EXPORT_CURVES[curve]["p_base"]
    return base / (1.0 + C.EXPORT_ELASTICITY * q_world / max(q_cap, 1e-9))


def earth_sale_value(commodity: str, mid: float, macro: dict | None = None) -> float:
    """What Earth pays per tonne. Exports use their demand curve; else 0.5x scrap."""
    if commodity in C.EXPORT_COMMODITIES and macro:
        curve, p_base = C.EXPORT_COMMODITIES[commodity]
        m = macro.get(curve)
        if m:
            return export_price(curve, m["q_world"], m["q_cap"], p_base)
    return mid * C.SCRAP_MULT


def orbital_value(earth_ask_per_t: float, flight_cost: float, payload_t: float) -> float:
    """Propellant already in orbit = ground price + avoided launch cost per tonne."""
    return earth_ask_per_t + flight_cost / max(payload_t, 1e-9)


# ---- Reservation prices ------------------------------------------------------

@dataclass(frozen=True)
class SellInputs:
    marginal_cost: float          # per tonne, what it cost us to have it here
    slot_opportunity: float = 0.0
    expected_failure_cost: float = 0.0
    carrying_cost: float = 0.0
    min_margin: float = 0.05      # fraction


@dataclass(frozen=True)
class BuyInputs:
    value_in_use: float           # per tonne at this node and time
    transport_cost: float = 0.0
    delay_risk: float = 0.0
    haircut: float = 0.10         # safety haircut, fraction


def sell_floor(x: SellInputs) -> float:
    """Never sell below this. Grossed up for the 0.5% clearing fee."""
    base = x.marginal_cost + x.slot_opportunity + x.expected_failure_cost + x.carrying_cost
    return base * (1.0 + x.min_margin) / (1.0 - C.P2P_FEE)


def buy_ceiling(x: BuyInputs) -> float:
    """Never pay above this. Net of the 0.5% fee we pay on top of the clear."""
    net = (x.value_in_use - x.transport_cost - x.delay_risk) * (1.0 - x.haircut)
    return max(0.0, net / (1.0 + C.P2P_FEE))


@dataclass(frozen=True)
class Band:
    floor: float      # minimum acceptable sell price
    ceiling: float    # maximum acceptable buy price

    def allows(self, side: str, price: float) -> bool:
        return price >= self.floor if side == "sell" else price <= self.ceiling


# ---- RFPs --------------------------------------------------------------------

def rfp_ask_floor(fulfil_cost: float, p_deliver: float, carry_ticks: int = 0,
                  margin: float = 0.15) -> float:
    """research/13 9.1 [E6]: covers cost, bond loss on failure and bond carry."""
    denom = p_deliver - C.RFP_BOND * (1 - p_deliver) - C.RFP_BOND * C.CREDIT_INTEREST_PER_TICK * carry_ticks
    if denom <= 0:
        return math.inf
    return (1 + margin) * fulfil_cost / denom


def rfp_bid(ceiling: float, floor: float, bid_count: int = 0, urgency: float = 0.0) -> float | None:
    """Sealed reverse auction. None = NO_BID (floor above ceiling).

    Shade from the ceiling toward our floor as competition rises; urgency
    (0..1, buyer's need) pulls back toward the ceiling.
    """
    lo = max(floor, C.RFP_MIN_FRACTION * ceiling)
    if lo > ceiling:
        return None
    shade = min(1.0, 0.25 * bid_count) * (1.0 - urgency)
    return round(ceiling - shade * (ceiling - lo), 2)


# ---- Hurdles -----------------------------------------------------------------

def should_insure(p_fail: float) -> bool:
    return p_fail > C.INSURANCE_PREMIUM / C.INSURANCE_PAYOUT   # 0.178


def credit_clears_hurdle(return_per_tick: float, principal: float, payback_ticks: float) -> bool:
    if principal <= 0 or payback_ticks <= 0:
        return False
    return return_per_tick / principal > C.CREDIT_INTEREST_PER_TICK + C.CREDIT_ORIGINATION / payback_ticks


def edge_clears_costs(expected_edge_per_t: float, price: float, msg_cost: float = 0.0, qty_t: float = 1.0) -> bool:
    """Quote only where edge beats the fee and the per-message cost (market plan, trade evaluation)."""
    return expected_edge_per_t * qty_t > price * qty_t * C.P2P_FEE + msg_cost


# ---- Exports (the main revenue engine, research/09 issue 1) -------------------

def export_sell_qty(held_t: float, floor_per_t: float, curve: str, p_base: float,
                    q_world: float, q_cap: float, max_t: float = C.MAX_ORDER_QTY_T) -> float:
    """Largest chunk to sell to Earth this tick so the post-sale price stays >= floor.

    Conservative: assumes our own tonnes add to Q_world in the same tick.
    P(Q_world + q) >= floor  <=>  q <= Q_cap * (p_base / floor - 1) / 0.65 - Q_world
    """
    if floor_per_t <= 0 or held_t <= 0:
        return 0.0
    room = q_cap * (p_base / floor_per_t - 1.0) / C.EXPORT_ELASTICITY - q_world
    return max(0.0, min(held_t, max_t, room))


# ---- Deals votes (research/12: 3 Claude votes, median clamped to the band) ---

def combine_votes(votes: list[float], floor: float, ceiling: float,
                  max_spread: float = 0.25) -> tuple[float | None, bool]:
    """Return (ask, flagged). Votes are advisory; the band is law (R14).

    If the votes disagree by more than 25% the pricer floor wins and the case
    is flagged for a human. No votes -> deterministic floor.
    """
    lo = max(floor, C.RFP_MIN_FRACTION * ceiling)
    if lo > ceiling:
        return None, False
    clean = sorted(v for v in votes if v == v and v > 0)
    if not clean:
        return round(lo, 2), False
    mid = clean[len(clean) // 2] if len(clean) % 2 else (clean[len(clean) // 2 - 1] + clean[len(clean) // 2]) / 2
    if (clean[-1] - clean[0]) / clean[-1] > max_spread:
        return round(lo, 2), True
    return round(min(max(mid, lo), ceiling), 2), False


# ---- Called Shots (research/15): every desk order states its expected outcome --

def fill_shot(side: str, limit: float, reservation: float, best_other: float | None) -> tuple[float, float, float]:
    """(lo, hi, point) for the clearing price if we fill.

    Uniform-price clearing pays P* between our limit and the best opposing
    quote, so a sell clears in [limit, best_bid] and a buy in [best_ask, limit].
    """
    if side == "sell":
        hi = max(limit, best_other or limit)
        return limit, hi, (limit + hi) / 2
    lo = min(limit, best_other or limit)
    return lo, limit, (lo + limit) / 2
