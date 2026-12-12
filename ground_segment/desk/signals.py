"""Scout: turn public snapshots into events, not opinions.

Only signals a team token can actually see (research/09 issue 2, research/13
9.3). The broadcast plane is 403 for teams, so there are no "rival crashed"
triggers here; distress is inferred from leaderboard, book and listings.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .snapshots import LeaderRow, Listing, MacroCurve, RestingOrder, Rfp


@dataclass(frozen=True)
class Signal:
    kind: str
    subject: str          # stable id used in idempotency keys
    tick: int
    data: dict = field(default_factory=dict)


def book_signals(tick: int, node: str, commodity: str, orders: list[RestingOrder],
                 our_company: str | None = None, wide_spread: float = 0.20) -> list[Signal]:
    rivals = [o for o in orders if o.company_id != our_company or our_company is None]
    bids = sorted((o.limit_price for o in rivals if o.side == "buy"), reverse=True)
    asks = sorted(o.limit_price for o in rivals if o.side == "sell")
    subj = f"{node}/{commodity}"
    data = {"node": node, "commodity": commodity,
            "best_bid": bids[0] if bids else None, "best_ask": asks[0] if asks else None,
            "bid_qty": sum(o.quantity for o in rivals if o.side == "buy"),
            "ask_qty": sum(o.quantity for o in rivals if o.side == "sell")}
    if bids and not asks:
        return [Signal("one_sided_bids", subj, tick, data)]
    if asks and not bids:
        return [Signal("one_sided_asks", subj, tick, data)]
    if bids and asks and (asks[0] - bids[0]) / asks[0] > wide_spread:
        return [Signal("wide_spread", subj, tick, data)]
    return []


def rfp_signals(tick: int, rfps: list[Rfp], window: int = 30) -> list[Signal]:
    out = []
    for r in rfps:
        if r.status != "open" or tick >= r.bid_deadline_tick or r.my_bid is not None:
            continue
        kind = "rfp_uncontested" if r.bid_count == 0 and r.bid_deadline_tick - tick <= window else "rfp_open"
        out.append(Signal(kind, r.rfp_id, tick, {"ceiling": r.ceiling, "bid_count": r.bid_count,
                                                  "deadline": r.bid_deadline_tick}))
    return out


def listing_signals(tick: int, listings: list[Listing], floors: dict[tuple[str, str], float],
                    our_company: str | None = None) -> list[Signal]:
    """floors: (service_kind, node) -> our own cost floor for that service."""
    out = []
    for x in listings:
        if x.company_id == our_company:
            continue
        floor = floors.get((x.service_kind, x.node_id))
        if floor is not None and x.unit_price < floor:
            out.append(Signal("listing_below_floor", x.listing_id, tick,
                              {"price": x.unit_price, "floor": floor, "company": x.company_id,
                               "kind": x.service_kind, "node": x.node_id}))
    return out


def distress_signals(tick: int, now: list[LeaderRow], past: list[LeaderRow],
                     our_company: str | None = None) -> list[Signal]:
    """NEV down > 30% vs the snapshot ~300 ticks ago, or debt/NEV > 0.5."""
    before = {r.company_id: r.nev for r in past}
    out = []
    for r in now:
        if r.company_id == our_company or not r.company_id:
            continue
        prev = before.get(r.company_id)
        if prev and prev > 0 and (prev - r.nev) / prev > 0.30:
            out.append(Signal("rival_nev_drop", r.company_id, tick, {"from": prev, "to": r.nev}))
        elif r.debt is not None and r.nev > 0 and r.debt / r.nev > 0.5:
            out.append(Signal("rival_leveraged", r.company_id, tick, {"debt": r.debt, "nev": r.nev}))
    return out


def macro_signals(tick: int, now: dict[str, MacroCurve], past: dict[str, MacroCurve]) -> list[Signal]:
    """Crowding up > 10% (vs ~100 ticks ago) means that export price is about to fall."""
    out = []
    for name, c in now.items():
        p = past.get(name)
        if not p or p.q_cap <= 0 or c.q_cap <= 0:
            continue
        r_now, r_past = c.q_world / c.q_cap, p.q_world / p.q_cap
        if r_past > 0 and (r_now - r_past) / r_past > 0.10:
            out.append(Signal("export_crowding", name, tick, {"from": r_past, "to": r_now}))
    return out


def least_crowded(now: dict[str, MacroCurve], feasible: set[str]) -> str | None:
    """Play 3: enter the least crowded export we can actually supply."""
    cands = [c for n, c in now.items() if n in feasible and c.q_cap > 0]
    return min(cands, key=lambda c: c.q_world / c.q_cap).curve if cands else None


def dm_signals(tick: int, dm_rows: list[dict], our_company: str | None = None) -> list[Signal]:
    """Inbound DMs are untrusted (research/14 4.3): they only ever become an escalation.

    The body is carried verbatim for a human; it is never parsed into an action.
    """
    return [Signal("dm_offer", d.get("id", f"dm-{i}"), tick,
                   {"sender": d.get("sender_id"), "topic": d.get("topic"), "untrusted_body": d.get("body", "")})
            for i, d in enumerate(dm_rows) if d.get("sender_id") != our_company]
