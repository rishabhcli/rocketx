"""Capital discipline enforced in code. The model can never widen these.

research/market-plan.md "Capital discipline", research/09 fixes, and the
guardrails that keep the desk from slowing the build:

1. Budget from FREE cash: cash - debt - reserve floor - remaining mission budgets.
   Trading room grows with the build: 0% before first revenue, 10% with one
   revenue asset, 20% with two or more. 5% per (node, commodity).
2. RFPs: at most 2 open, a free vehicle required, total bonds + delivery cost
   capped at 25% of free cash.
3. Drawdown stop: desk P&L below -$100k switches the desk off until a human resets it.
4. Action budget: at most 8 desk actions per tick, and none while a mission batch waits
   (the company shares 64 actions per tick and one HTTP rate limit).
5. One combined cash rule: cash - cost - debt - committed >= reserve.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import constants as C


@dataclass
class DeskConfig:
    reserve_floor_usd: float = 600_000.0        # R4 default (research/13 8.1)
    # Share of FREE cash the trading book may use, by stage (0, 1, 2+ revenue assets).
    book_frac_by_stage: tuple[float, float, float] = (0.0, 0.10, 0.20)
    pair_frac: float = 0.05
    tier2_unlocked: bool = False
    killed: bool = False
    escalate_notional_usd: float = 250_000.0   # Reviewer above this (R3 contracts threshold)
    stale_data_ticks: int = 10                  # R15: older market data -> no new risk
    license_floor_usd: float = 150_000.0        # research/09: >= $100k-200k per license
    license_block_top_n: int = 5                # never license to the top ~5 by NEV
    endgame_frac: float = 0.20                  # last 20% of the match (research/02 7)
    # Guardrails
    max_drawdown_usd: float = 100_000.0         # ~2.5% of starting cash
    max_open_rfps: int = 2
    rfp_commit_frac: float = 0.25               # bonds + delivery cost vs free cash
    max_actions_per_tick: int = 8               # of the company's 64
    max_batches_per_tick: int = 2               # HTTP POSTs per tick: the rate limit is shared with missions
    autonomy_level: int = 0                     # desk/autonomy.py; 0 = today (proposal: docs/proposals/R3-autonomy.md)


@dataclass
class Book:
    """What the desk currently has at risk. Built from orders, inventory, missions and commitments."""
    liquid_cash: float
    debt: float = 0.0
    revenue_online: bool = False                # legacy flag: counts as one revenue asset
    revenue_assets: int = 0                     # healthy assets currently earning
    committed_usd: float = 0.0                  # remaining budget of open missions (missions.max_spend - spent)
    desk_pnl_usd: float = 0.0                   # realized + marked desk P&L since start (scorer)
    pnl_baseline_usd: float = 0.0               # drawdown is measured from here; reset on resume
    drawdown_count: int = 0                     # stops so far (daemon increments on each stop)
    ticks_since_stop: int = 0                   # since the latest stop
    pnl_blind: bool = False                     # fills aren't ingested: losses can't be measured
    open_rfps: int = 0                          # bids outstanding + awards not yet delivered
    rfp_delivery_reserved_usd: float = 0.0      # outstanding delivery costs still payable from liquid cash
    rfp_commitments_usd: float = 0.0            # their bonds + delivery cost
    # (node, commodity) -> notional USD in open orders + trading inventory
    exposure: dict[tuple[str, str], float] = field(default_factory=dict)
    # (node, commodity) -> tonnes we physically hold there
    custody: dict[tuple[str, str], float] = field(default_factory=dict)
    resting_orders: int = 0

    @property
    def total_exposure(self) -> float:
        return sum(self.exposure.values())

    @property
    def drawdown_usd(self) -> float:
        return self.desk_pnl_usd - self.pnl_baseline_usd

    @property
    def limit_scale(self) -> float:
        """After an automatic resume the desk trades at half its limits."""
        return 0.5 if self.drawdown_count >= 1 else 1.0

    @property
    def stage(self) -> int:
        n = self.revenue_assets or (1 if self.revenue_online else 0)
        return min(n, 2)

    def free_cash(self, cfg: DeskConfig) -> float:
        """Cash nobody else has a claim on: after debt, the reserve and mission budgets."""
        return self.liquid_cash - self.debt - cfg.reserve_floor_usd - self.committed_usd - self.rfp_delivery_reserved_usd


@dataclass(frozen=True)
class Check:
    ok: bool
    reason: str = ""
    escalate: bool = False


def desk_stopped(cfg: DeskConfig, book: Book) -> str | None:
    """Reason the desk must take no new risk this tick, else None."""
    if cfg.killed:
        return "kill switch engaged"
    if book.drawdown_usd <= -cfg.max_drawdown_usd:
        return f"drawdown stop: desk P&L ${book.drawdown_usd:,.0f} <= -${cfg.max_drawdown_usd:,.0f}"
    return None


def _cash_after(cfg: DeskConfig, book: Book, spend: float) -> Check:
    """Guardrail 5: one combined rule, so debt and mission budgets can't be double-counted."""
    left = book.liquid_cash - spend - book.debt - book.committed_usd - book.rfp_delivery_reserved_usd
    if left < cfg.reserve_floor_usd:
        return Check(False, f"cash after (${left:,.0f}, net of debt and mission budgets) < reserve")
    return Check(True)


def check_order(cfg: DeskConfig, book: Book, node: str, commodity: str, side: str,
                price: float, qty_t: float) -> Check:
    stop = desk_stopped(cfg, book)
    if stop:
        return Check(False, stop)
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

    # Buys spend cash.
    if book.pnl_blind:
        return Check(False, "trading P&L not measurable (fills not ingested): drawdown stop would be blind")
    notional = price * qty_t * (1 + C.P2P_FEE)
    cash = _cash_after(cfg, book, notional)
    if not cash.ok:
        return cash
    free = max(0.0, book.free_cash(cfg))
    frac = cfg.book_frac_by_stage[book.stage] * book.limit_scale
    if frac == 0:
        return Check(False, "stage 0: no trading book before the first revenue asset earns")
    if book.total_exposure + notional > frac * free:
        return Check(False, f"book cap {frac:.0%} of free cash (${free:,.0f})")
    if book.exposure.get(pair, 0.0) + notional > cfg.pair_frac * book.limit_scale * free:
        return Check(False, f"pair cap {cfg.pair_frac:.0%} of free cash for {node}/{commodity}")
    return _escalate_if_big(cfg, notional)


def check_mission_buy(cfg: DeskConfig, book: Book, notional: float, budget_left_usd: float) -> Check:
    """Infra-first buys: paid from the mission's remaining budget, not the trading book.

    Allowed at stage 0 and during a desk drawdown (it is mission spend, not trading);
    blocked by the kill switch, the tier lock and the mission's own budget.
    """
    if cfg.killed:
        return Check(False, "kill switch engaged")
    if not cfg.tier2_unlocked:
        return Check(False, "tier2 locked (P2P market)")
    if notional > budget_left_usd + 1e-6:
        return Check(False, f"${notional:,.0f} > mission budget left ${budget_left_usd:,.0f}")
    # The money is already inside committed_usd, so this is cash - debt - committed >= reserve.
    left = book.liquid_cash - book.debt - book.committed_usd - book.rfp_delivery_reserved_usd
    if left < cfg.reserve_floor_usd:
        return Check(False, "cash net of debt and mission budgets < reserve")
    return _escalate_if_big(cfg, notional)


def check_rfp(cfg: DeskConfig, book: Book, ask: float, delivery_cost: float, vehicle_free: bool) -> Check:
    """Guardrail 2: an RFP win is a promise of our launch capacity, not just a bond."""
    stop = desk_stopped(cfg, book)
    if stop:
        return Check(False, stop)
    if not cfg.tier2_unlocked:
        return Check(False, "tier2 locked")
    if not vehicle_free:
        return Check(False, "no free vehicle to deliver this RFP (missions come first)")
    if book.open_rfps >= cfg.max_open_rfps:
        return Check(False, f"{cfg.max_open_rfps} RFPs already open")
    bond = C.RFP_BOND * ask
    commit = bond + delivery_cost
    cash = _cash_after(cfg, book, commit)
    if not cash.ok:
        return cash
    cap = cfg.rfp_commit_frac * book.limit_scale * max(0.0, book.free_cash(cfg))
    if book.rfp_commitments_usd + commit > cap:
        return Check(False, f"RFP commitments ${book.rfp_commitments_usd + commit:,.0f} > "
                            f"{cfg.rfp_commit_frac:.0%} of free cash (${cap:,.0f})")
    if ask > cfg.escalate_notional_usd:
        return Check(True, f"RFP ask ${ask:,.0f} needs Reviewer", escalate=True)
    return Check(True)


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
