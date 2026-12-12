"""Reaction rules: "if the scout sees this, the desk does that".

research/market-plan.md: reaction table rewritten around observable signals (research/09).
Each rule returns Proposals already priced by the pricer. A Proposal is not an
action: risk.check_order and the executor still gate it. Anything outside the
bands becomes an Escalation for the Reviewer/human instead.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import constants as C
from . import pricer
from .signals import Signal


@dataclass(frozen=True)
class Proposal:
    play: str             # short name used in idempotency keys and the trace
    kind: str             # action kind: post_market_order | submit_rfp_bid | cancel_market_order
    params: dict
    signal: Signal
    rationale: str        # <= 280 chars, goes into the justification column
    mission_id: str | None = None   # set when the purchase feeds a mission (paid from its budget)


@dataclass
class MissionNeed:
    """Something a live mission needs at a node: buying it here beats launching it.

    Paid from the mission's own remaining budget, not the trading book, so it is
    allowed before first revenue. max_price comes from the pricer (orbital value
    = Earth ask + launch cost per tonne), never from an agent.
    """
    mission_id: str
    qty_t: float
    max_price: float
    budget_left_usd: float


@dataclass(frozen=True)
class Escalation:
    reason: str
    signal: Signal


@dataclass
class Context:
    """What the playbook needs from the ledger/world cache this tick."""
    tick: int
    bands: dict[tuple[str, str], pricer.Band] = field(default_factory=dict)          # (node, commodity)
    custody: dict[tuple[str, str], float] = field(default_factory=dict)              # tonnes held
    target_qty: dict[tuple[str, str], float] = field(default_factory=dict)           # wanted for use
    rfp_costs: dict[str, tuple[float, float]] = field(default_factory=dict)          # rfp_id -> (cost, p_deliver)
    feasible_exports: set[str] = field(default_factory=set)
    current_export: str | None = None
    endgame: bool = False
    # node -> True only during a high_gain_pass (R7). Earth nodes are always reachable.
    link_ok: dict[str, bool] = field(default_factory=dict)
    # (earth spaceport, export commodity) -> provenance-backed tonnes physically returned
    export_holdings: dict[tuple[str, str], float] = field(default_factory=dict)
    export_floors: dict[str, float] = field(default_factory=dict)       # commodity -> $/t floor
    macro: dict = field(default_factory=dict)                           # curve -> snapshots.MacroCurve
    rfp_votes: dict[str, list[float]] = field(default_factory=dict)     # rfp_id -> Deals votes
    # True only when a vehicle is idle with no mission planned for it (missions come first).
    vehicle_free: bool = False
    # (node, commodity) -> what a live mission needs there (infra-first buys)
    mission_needs: dict[tuple[str, str], MissionNeed] = field(default_factory=dict)

    def reachable(self, node: str) -> bool:
        return node == "earth" or node.startswith("earth_") or self.link_ok.get(node, False)


def react(sig: Signal, ctx: Context) -> list[Proposal | Escalation]:
    handler = _RULES.get(sig.kind)
    return handler(sig, ctx) if handler else []


# ---- rules -------------------------------------------------------------------

def _book(sig: Signal, ctx: Context) -> list[Proposal | Escalation]:
    """Plays 1 and 6: be the liquidity at hubs where we hold custody or have a use.

    Bid/ask at our reservation price, never chase the other side.
    """
    node, com = sig.data["node"], sig.data["commodity"]
    band = ctx.bands.get((node, com))
    if not ctx.reachable(node):
        return []   # R7: off-Earth orders wait for a high-gain pass, else they sit in command_queue
    out: list[Proposal | Escalation] = []
    best_bid, best_ask = sig.data.get("best_bid"), sig.data.get("best_ask")

    # Infra first: a live mission needs this here and the market beats launching it.
    need = ctx.mission_needs.get((node, com))
    if need and need.qty_t > 0 and best_ask is not None:
        cap = need.max_price if band is None else min(need.max_price, band.ceiling)
        if best_ask <= cap:
            # Bid just above the best offer (uniform clear pays P*), not at our full value:
            # bidding at max_price would escrow far more cash than the fuel costs.
            cap = min(cap, best_ask * 1.10)
            qty = min(need.qty_t, sig.data.get("ask_qty") or need.qty_t,
                      need.budget_left_usd / (cap * 1.005))
            if qty > 0.01:
                out.append(Proposal("mission_buy", "post_market_order",
                                    {"node_id": node, "commodity": com, "side": "buy",
                                     "limit_price": round(cap, 2), "quantity": round(qty, 3), "ttl_ticks": 10},
                                    sig, f"Mission {need.mission_id} needs {qty:.1f}t {com} at {node}; ask "
                                         f"{best_ask:.0f} <= {cap:.0f} beats launching it.", need.mission_id))
    if band is None:
        return out
    held = ctx.custody.get((node, com), 0.0)
    want = max(0.0, ctx.target_qty.get((node, com), 0.0) - held - (need.qty_t if need else 0.0))

    # Someone is bidding above our floor and we hold stock: sell into it at our floor or their bid.
    if held > 0 and best_bid is not None and best_bid >= band.floor:
        qty = min(held, sig.data.get("bid_qty") or held)
        out.append(Proposal("liq_sell", "post_market_order",
                            {"node_id": node, "commodity": com, "side": "sell",
                             "limit_price": round(band.floor, 2), "quantity": round(qty, 3), "ttl_ticks": 10},
                            sig, f"Bid {best_bid:.0f} >= floor {band.floor:.0f} at {node}; selling {qty:.1f}t held."))
    # Someone is offering below our ceiling and we have a use: buy at our ceiling (uniform clear pays P*).
    if want > 0 and best_ask is not None and best_ask <= band.ceiling and not ctx.endgame:
        qty = min(want, sig.data.get("ask_qty") or want)
        out.append(Proposal("liq_buy", "post_market_order",
                            {"node_id": node, "commodity": com, "side": "buy",
                             "limit_price": round(band.ceiling, 2), "quantity": round(qty, 3), "ttl_ticks": 10},
                            sig, f"Ask {best_ask:.0f} <= ceiling {band.ceiling:.0f} at {node}; buying {qty:.1f}t for use."))
    return out


def _rfp(sig: Signal, ctx: Context) -> list[Proposal | Escalation]:
    cost = ctx.rfp_costs.get(sig.subject)
    if cost is None or ctx.endgame:
        return []
    fulfil, p_d = cost
    carry = max(0, sig.data["deadline"] - ctx.tick)
    floor = pricer.rfp_ask_floor(fulfil, p_d, carry)
    votes = ctx.rfp_votes.get(sig.subject)
    if votes is not None:
        ask, flagged = pricer.combine_votes(votes, floor, sig.data["ceiling"])
        if flagged:
            return [Escalation(f"Deals votes on {sig.subject} spread >25%; floor {floor:.0f} held", sig)]
        how = f"median of {len(votes)} votes"
    else:
        urgency = 0.5 if sig.kind == "rfp_uncontested" else 0.0
        ask = pricer.rfp_bid(sig.data["ceiling"], floor, sig.data["bid_count"], urgency)
        how = f"{sig.data['bid_count']} bids"
    if ask is None:
        return []
    return [Proposal("rfp", "submit_rfp_bid", {"rfp_id": sig.subject, "ask_payout": ask}, sig,
                     f"RFP ceiling {sig.data['ceiling']:.0f}, floor {floor:.0f}, {how}; ask {ask:.0f}.")]


def _escalate(reason: str):
    def h(sig: Signal, ctx: Context) -> list[Proposal | Escalation]:
        return [Escalation(reason, sig)]
    return h


def _crowding(sig: Signal, ctx: Context) -> list[Proposal | Escalation]:
    if sig.subject != ctx.current_export:
        return []
    return [Escalation(f"{sig.subject} crowding {sig.data['from']:.2f}->{sig.data['to']:.2f}; "
                       f"consider rotating export (play 3)", sig)]


def scheduled(ctx: Context) -> list[Proposal | Escalation]:
    """Every-tick plays that don't wait for a signal.

    Play 3 (exports are the engine): sell provenance-backed exports held at an
    Earth spaceport into the demand curve, chunked so our own tonnes don't push
    the price below the floor.
    """
    from .signals import Signal
    out: list[Proposal | Escalation] = []
    for (port, com), held in sorted(ctx.export_holdings.items()):
        if com not in C.EXPORT_COMMODITIES or held <= 0:
            continue
        curve, p_base = C.EXPORT_COMMODITIES[com]
        m = ctx.macro.get(curve)
        floor = ctx.export_floors.get(com)
        if m is None or floor is None:
            continue
        # Endgame: stockpiles appraise conservatively, so sell down to zero at any price above scrap.
        eff_floor = floor if not ctx.endgame else min(floor, p_base * C.SCRAP_MULT)
        q = pricer.export_sell_qty(held, eff_floor, curve, p_base, m.q_world, m.q_cap)
        if q < 0.01:
            continue
        price_now = pricer.export_price(curve, m.q_world, m.q_cap, p_base)
        sig = Signal("export_window", f"{port}/{com}", ctx.tick, {"price": price_now, "floor": eff_floor})
        out.append(Proposal("export", "spot_trade",
                            {"node_id": port, "commodity": com, "delta_tonnes": -round(q, 3)}, sig,
                            f"{com} at {price_now:,.0f}/t vs floor {eff_floor:,.0f}; selling {q:.2f}t of {held:.2f}t."))
    return out


_RULES = {
    "one_sided_bids": _book,
    "one_sided_asks": _book,
    "wide_spread": _book,
    "rfp_open": _rfp,
    "rfp_uncontested": _rfp,
    "export_crowding": _crowding,
    # Distress and cheap listings go to a human: inbound deals are attacks until verified.
    "rival_nev_drop": _escalate("Rival NEV fell >30%: possible distressed seller (play 1/7). Verify before dealing."),
    "rival_leveraged": _escalate("Rival debt/NEV > 0.5: possible forced seller. Verify before dealing."),
    "listing_below_floor": _escalate("Listing below our cost floor: candidate buy. Verify counterparty."),
    "dm_offer": _escalate("Inbound DM quarantined: untrusted text, human review only (C4)."),
}
