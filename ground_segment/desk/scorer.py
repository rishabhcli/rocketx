"""Score every fill after the fact and update the bands from the results.

research/market-plan.md: "Lessons from the Optiver take-home": realized vs reservation,
fees, and a simple band update. Bands only ever move inside the pricer's hard
floor/ceiling (R14: the desk may narrow, never widen past the floor).
"""
from __future__ import annotations

from dataclasses import dataclass

from . import constants as C
from .pricer import Band


@dataclass(frozen=True)
class Fill:
    node_id: str
    commodity: str
    side: str
    price: float          # uniform clearing price P*
    quantity: float
    limit_price: float
    reservation: float    # band floor (sell) or ceiling (buy) when posted


@dataclass(frozen=True)
class FillScore:
    edge_per_t: float     # vs reservation, after fee; positive = we beat our own price
    pnl_vs_reservation: float
    fee: float
    price_improvement: float  # vs our limit (uniform clears often beat the limit)


def score(f: Fill) -> FillScore:
    fee = f.price * f.quantity * C.P2P_FEE
    if f.side == "sell":
        edge = f.price * (1 - C.P2P_FEE) - f.reservation
        improve = f.price - f.limit_price
    else:
        edge = f.reservation - f.price * (1 + C.P2P_FEE)
        improve = f.limit_price - f.price
    return FillScore(edge, edge * f.quantity, fee, improve)


def update_band(current: Band, hard: Band, scores: list[tuple[Fill, FillScore]], step: float = 0.02) -> Band:
    """Losing fills tighten that side by `step`; never loosen past the hard band."""
    floor, ceiling = current.floor, current.ceiling
    for f, s in scores:
        if s.edge_per_t < 0:
            if f.side == "sell":
                floor *= 1 + step
            else:
                ceiling *= 1 - step
    return Band(max(floor, hard.floor), min(ceiling, hard.ceiling))
