"""One desk tick: snapshots -> signals -> playbook -> risk gate -> batches.

Pure function of its inputs, so it is replay-safe: the same tick and inputs
give the same idempotency keys, and the server dedupes a resend.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from . import constants as C
from . import executor, pricer, risk, signals, snapshots
from .playbook import Context, Escalation, Proposal, react, scheduled


@dataclass
class Snapshots:
    """Raw public payloads for this tick (and a past one for trend signals)."""
    orderbooks: dict[tuple[str, str], dict] = field(default_factory=dict)
    rfps: dict | None = None
    listings: dict | None = None
    macro: dict | None = None
    macro_past: dict | None = None
    leaderboard: dict | None = None
    leaderboard_past: dict | None = None
    dm_rows: list[dict] = field(default_factory=list)   # dm_inbox rows (quarantined)
    data_tick: int | None = None                        # tick of the newest packet/snapshot (R15)


@dataclass
class TickResult:
    batches: list[dict] = field(default_factory=list)
    escalations: list[Escalation] = field(default_factory=list)
    blocked: list[tuple[Proposal, str]] = field(default_factory=list)
    signals: list[signals.Signal] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    # Called Shots (research/15): PredictionLedger.register(**shot) for each, insert-only.
    shots: list[dict] = field(default_factory=list)
    # State the daemon must persist (the desk itself writes no tables), e.g. a new pnl baseline.
    book_updates: dict = field(default_factory=dict)


def tick(snap: Snapshots, ctx: Context, cfg: risk.DeskConfig, book: risk.Book,
         our_company: str | None = None, our_orders: list[dict] | None = None,
         service_floors: dict | None = None, seed: int | None = None,
         match_end_tick: int | None = None, mission_pending: bool = False) -> TickResult:
    """mission_pending: the daemon has a mission batch waiting; the desk yields this tick."""
    res = TickResult()
    rng = random.Random(ctx.tick if seed is None else seed)
    ctx.endgame = ctx.endgame or risk.in_endgame(cfg, ctx.tick, match_end_tick)
    if snap.macro and not ctx.macro:
        ctx.macro = snapshots.macro(snap.macro)
    best = {}   # (node, commodity) -> (best_bid, best_ask) for fill shots

    # Scout
    for (node, com), payload in snap.orderbooks.items():
        orders, _ = snapshots.orderbook(payload)
        new = signals.book_signals(ctx.tick, node, com, orders, our_company)
        for sg in new:
            best[(node, com)] = (sg.data.get("best_bid"), sg.data.get("best_ask"))
        res.signals += new
    if snap.rfps:
        res.signals += signals.rfp_signals(ctx.tick, snapshots.rfps(snap.rfps))
    if snap.listings and service_floors:
        res.signals += signals.listing_signals(ctx.tick, snapshots.listings(snap.listings),
                                               service_floors, our_company)
    if snap.macro and snap.macro_past:
        res.signals += signals.macro_signals(ctx.tick, snapshots.macro(snap.macro),
                                             snapshots.macro(snap.macro_past))
    if snap.leaderboard and snap.leaderboard_past:
        res.signals += signals.distress_signals(ctx.tick, snapshots.leaderboard(snap.leaderboard),
                                                snapshots.leaderboard(snap.leaderboard_past), our_company)
    res.signals += signals.dm_signals(ctx.tick, snap.dm_rows, our_company)

    # Housekeeping first. Halt, drawdown stop and endgame pull everything so escrow
    # returns to cash (R1 safe-hold, research/02 7); those cancels always go out.
    stop = risk.desk_stopped(cfg, book)
    if stop and stop.startswith("drawdown"):
        # Hands-off (autonomy level 2): one automatic restart after a cool-off, at half limits.
        from . import autonomy
        dec = autonomy.decide("desk_resume", {"drawdown_count": book.drawdown_count,
                                              "ticks_since_stop": book.ticks_since_stop}, cfg.autonomy_level)
        if dec.outcome == "approve":
            book.pnl_baseline_usd = book.desk_pnl_usd
            res.book_updates["pnl_baseline_usd"] = book.desk_pnl_usd
            res.trace.append({"tick": ctx.tick, "event": "desk_resumed", "decided_by": dec.decided_by,
                              "why": dec.reason})
            stop = None
        else:
            res.trace.append({"tick": ctx.tick, "event": "desk_resume_refused", "why": dec.reason})
    if stop or ctx.endgame:
        cancels = executor.cancel_all(our_orders or [])
    elif mission_pending:
        cancels = []   # guardrail 4: a waiting mission batch gets the company's action slots
    else:
        cancels = executor.stale_cancels(our_orders or [], ctx.bands, ctx.tick)[:cfg.max_actions_per_tick]
    for i in range(0, len(cancels), executor.MAX_ACTIONS_PER_BATCH):
        res.batches.append(executor.build_batch("cancel", f"stale{i}", ctx.tick,
                                                cancels[i:i + executor.MAX_ACTIONS_PER_BATCH]))

    if stop:
        if stop.startswith("drawdown"):
            from .signals import Signal
            res.escalations.append(Escalation(stop + "; human reset required",
                                              Signal("desk_drawdown", "desk", ctx.tick, {"pnl": book.desk_pnl_usd})))
        res.trace.append({"tick": ctx.tick, "event": "stopped", "reason": stop, "signals": len(res.signals)})
        if cfg.killed:
            return res
        # Drawdown stops trading, not revenue: export sales below still run.
    if mission_pending:
        res.escalations += [it for sig in res.signals for it in react(sig, ctx) if isinstance(it, Escalation)]
        res.trace.append({"tick": ctx.tick, "event": "yield_to_mission"})
        return res
    stale = snap.data_tick is not None and ctx.tick - snap.data_tick > cfg.stale_data_ticks
    if stale:   # R15: act blind on nothing; escalations still surface
        res.trace.append({"tick": ctx.tick, "event": "stale_data", "data_tick": snap.data_tick})

    # Playbook -> risk gate -> executor
    queued = 0
    reacted = [(sig, it) for sig in res.signals for it in react(sig, ctx)]
    # A drawdown stops trading, never mission supply or export revenue.
    items = [(sg, it) for sg, it in reacted if not stop or getattr(it, "mission_id", None)]
    items += [(it.signal, it) for it in scheduled(ctx)]
    for sig, item in items:
            if isinstance(item, Escalation):
                res.escalations.append(item)
                continue
            if stale:
                res.blocked.append((item, "R15 stale market data"))
                continue
            if queued + len(cancels) >= min(cfg.max_actions_per_tick, executor.MAX_ACTIONS_PER_BATCH):
                res.blocked.append((item, f"desk action budget {cfg.max_actions_per_tick}/tick"))
                continue
            if queued + (1 if cancels else 0) >= cfg.max_batches_per_tick:
                res.blocked.append((item, f"desk batch budget {cfg.max_batches_per_tick}/tick (shared rate limit)"))
                continue
            action = {"kind": item.kind, **item.params}
            if item.kind == "post_market_order":
                if ctx.endgame and action["side"] == "buy":
                    res.blocked.append((item, "endgame: no new buys"))
                    continue
                action["quantity"] = executor.jitter_qty(action["quantity"], rng)
                if item.mission_id:
                    need = ctx.mission_needs[(action["node_id"], action["commodity"])]
                    notional = action["limit_price"] * action["quantity"] * (1 + C.P2P_FEE)
                    chk = risk.check_mission_buy(cfg, book, notional, need.budget_left_usd)
                else:
                    chk = risk.check_order(cfg, book, action["node_id"], action["commodity"],
                                           action["side"], action["limit_price"], action["quantity"])
            elif item.kind == "submit_rfp_bid":
                cost = ctx.rfp_costs.get(action["rfp_id"], (0.0, 1.0))[0]
                chk = risk.check_rfp(cfg, book, action["ask_payout"], cost, ctx.vehicle_free)
            elif item.kind == "spot_trade":
                chk = _check_export(cfg, ctx, action)
            elif item.kind == "publish_service_listing":
                chk = risk.check_listing(cfg, action["service_kind"], action["unit_price"])
            else:
                chk = risk.Check(False, "unsupported desk action")
            if not chk.ok:
                res.blocked.append((item, chk.reason))
                continue
            if chk.escalate:
                res.escalations.append(Escalation(chk.reason, sig))
                continue
            batch = executor.build_batch(item.play, sig.subject, ctx.tick, [action])
            res.batches.append(batch)
            queued += 1
            if item.mission_id:
                need = ctx.mission_needs[(action["node_id"], action["commodity"])]
                n = action["limit_price"] * action["quantity"] * (1 + C.P2P_FEE)
                need.qty_t -= action["quantity"]
                need.budget_left_usd -= n
                book.liquid_cash -= n
                book.committed_usd -= n          # spent from the mission's own budget
                book.resting_orders += 1
            else:
                _book_it(book, action, ctx)
            shot = _shot(action, ctx, best, batch["idempotency_key"])
            if shot:
                res.shots.append(shot)
            res.trace.append({"tick": ctx.tick, "signal": sig.kind, "subject": sig.subject,
                              "play": item.play, "action": action, "why": item.rationale[:280],
                              "key": batch["idempotency_key"], "mission_id": item.mission_id})
    return res


def _check_export(cfg: risk.DeskConfig, ctx: Context, action: dict) -> risk.Check:
    if not cfg.tier2_unlocked:
        return risk.Check(False, "tier2 locked")
    held = ctx.export_holdings.get((action["node_id"], action["commodity"]), 0.0)
    if -action["delta_tonnes"] > held + 1e-9:
        return risk.Check(False, "selling more than we hold")
    return risk.Check(True)


def _shot(action: dict, ctx: Context, best: dict, key: str) -> dict | None:
    """A prediction row for the Called Shots ledger (13 10.4 register signature)."""
    k = action["kind"]
    if k == "post_market_order":
        bid, ask = best.get((action["node_id"], action["commodity"]), (None, None))
        other = bid if action["side"] == "sell" else ask
        band = ctx.bands.get((action["node_id"], action["commodity"]))
        res_px = (band.floor if action["side"] == "sell" else band.ceiling) if band else action["limit_price"]
        lo, hi, pt = pricer.fill_shot(action["side"], action["limit_price"], res_px, other)
        return {"kind": "desk_fill", "subject_ref": f"batch:{key}", "metric": "clearing_price",
                "unit": "usd_per_t", "lo": round(lo, 2), "hi": round(hi, 2), "point": round(pt, 2),
                "basis_ref": f"metric:orderbook:{action['node_id']}/{action['commodity']}@{ctx.tick}",
                "due_tick": ctx.tick + action.get("ttl_ticks", 240)}
    if k == "spot_trade":
        curve, p_base = C.EXPORT_COMMODITIES[action["commodity"]]
        m = ctx.macro[curve]
        q = -action["delta_tonnes"]
        hi = pricer.export_price(curve, m.q_world, m.q_cap, p_base)
        lo = pricer.export_price(curve, m.q_world + q, m.q_cap, p_base)
        return {"kind": "desk_export", "subject_ref": f"batch:{key}", "metric": "realized_price",
                "unit": "usd_per_t", "lo": round(lo, 2), "hi": round(hi, 2), "point": round((lo + hi) / 2, 2),
                "basis_ref": f"macro@{ctx.tick}", "due_tick": ctx.tick + 2}
    return None


def _book_it(book: risk.Book, action: dict, ctx: Context | None = None) -> None:
    """Reserve exposure in-tick so two proposals can't both use the same headroom."""
    if action["kind"] == "post_market_order":
        pair = (action["node_id"], action["commodity"])
        book.resting_orders += 1
        if action["side"] == "buy":
            n = action["limit_price"] * action["quantity"] * (1 + C.P2P_FEE)
            book.exposure[pair] = book.exposure.get(pair, 0.0) + n
            book.liquid_cash -= n
        else:
            book.custody[pair] = book.custody.get(pair, 0.0) - action["quantity"]
    elif action["kind"] == "submit_rfp_bid":
        bond = 0.10 * action["ask_payout"]
        book.liquid_cash -= bond
        book.open_rfps += 1
        cost = ctx.rfp_costs.get(action["rfp_id"], (0.0, 1.0))[0] if ctx else 0.0
        book.rfp_commitments_usd += bond + cost
        book.rfp_delivery_reserved_usd += cost
    elif action["kind"] == "spot_trade" and ctx is not None:
        pair = (action["node_id"], action["commodity"])
        ctx.export_holdings[pair] = ctx.export_holdings.get(pair, 0.0) + action["delta_tonnes"]
