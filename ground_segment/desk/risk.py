"""Capital discipline enforced in code. The model can never widen these.

research/market-plan.md: "Capital discipline" with the review's fixes (research/09):
10% of liquid cash until the first revenue asset earns, then 20%;
5% per (node, commodity); a reserve floor; no debt-funded speculation;
custody required for sells; a kill switch.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import constants as C


@dataclass
class DeskConfig:
    reserve_floor_usd: float = 600_000.0        # R4 default (research/13 8.1)
    book_frac_pre_revenue: float = 0.10
    book_frac_post_revenue: float = 0.20
    pair_frac: float = 0.05
    tier2_unlocked: bool = False
    killed: bool = False
    escalate_notional_usd: float = 250_000.0   # Reviewer above this (R3 contracts threshold)
    stale_data_ticks: int = 10                  # R15: older market data -> no new risk
    license_floor_usd: float = 150_000.0        # research/09: >= $100k-200k per license
    license_block_top_n: int = 5                # never license to the top ~5 by NEV
    endgame_frac: float = 0.20                  # last 20% of the match (research/02 7)


@dataclass
class Book:
    """What the desk currently has at risk. Built from orders + inventory snapshots."""
    liquid_cash: float
    debt: float = 0.0
    revenue_online: bool = False
    # (node, commodity) -> notional USD in open orders + trading inventory
    exposure: dict[tuple[str, str], float] = field(default_factory=dict)
    # (node, commodity) -> tonnes we physically hold there
    custody: dict[tuple[str, str], float] = field(default_factory=dict)
    resting_orders: int = 0

    @property
    def total_exposure(self) -> float:
        return sum(self.exposure.values())


@dataclass(frozen=True)
class Check:
    ok: bool
    reason: str = ""
    escalate: bool = False


def check_order(cfg: DeskConfig, book: Book, node: str, commodity: str, side: str,
                price: float, qty_t: float) -> Check:
    if cfg.killed:
        return Check(False, "kill switch engaged")
    if not cfg.tier2_unlocked:
        return Check(False, "tier2 locked (policy_params.tier2_unlocked = 0)")
    if commodity not in C.COMMODITIES:
        return Check(False, f"unknown commodity {commodity}")
    if side not in ("buy", "sell"):
        return Check(False, f"bad side {side}")
    if qty_t <= 0 or qty_t > C.MAX_ORDER_QTY_T:
        return Check(False, f"qty {qty_t} outside (0, {C.MAX_ORDER_QTY_T}]")
    if price <= 0:
        return Check(False, "non-positive price")
    if book.resting_orders >= C.MAX_RESTING_ORDERS:
        return Check(False, "32 resting orders already")

    pair = (node, commodity)
    if side == "sell":
        held = book.custody.get(pair, 0.0)
        if held < qty_t:
            return Check(False, f"custody {held:.1f} t < {qty_t:.1f} t at {node}")
        return _escalate_if_big(cfg, price * qty_t)

    # buys spend cash
    notional = price * qty_t * (1 + C.P2P_FEE)
    if book.debt > 0 and book.liquid_cash - notional < book.debt:
        return Check(False, "would be debt-funded speculation")
    if book.liquid_cash - notional < cfg.reserve_floor_usd:
        return Check(False, "breaches reserve floor")
    frac = cfg.book_frac_post_revenue if book.revenue_online else cfg.book_frac_pre_revenue
    if book.total_exposure + notional > frac * book.liquid_cash:
        return Check(False, f"book cap {frac:.0%} of liquid cash")
    if book.exposure.get(pair, 0.0) + notional > cfg.pair_frac * book.liquid_cash:
        return Check(False, f"pair cap {cfg.pair_frac:.0%} for {node}/{commodity}")
    return _escalate_if_big(cfg, notional)


def _escalate_if_big(cfg: DeskConfig, notional: float) -> Check:
    if notional > cfg.escalate_notional_usd:
        return Check(True, f"notional ${notional:,.0f} needs Reviewer", escalate=True)
    return Check(True)


def check_listing(cfg: DeskConfig, service_kind: str, unit_price: float) -> Check:
    if cfg.killed or not cfg.tier2_unlocked:
        return Check(False, "halted or tier2 locked")
    if service_kind == "software_license" and unit_price < cfg.license_floor_usd:
        return Check(False, f"license below ${cfg.license_floor_usd:,.0f} floor (a licensee adds compute supply)")
    return Check(True)


def in_endgame(cfg: DeskConfig, tick: int, match_end_tick: int | None) -> bool:
    return match_end_tick is not None and tick >= match_end_tick * (1 - cfg.endgame_frac)
