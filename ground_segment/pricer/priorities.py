"""Evidence shared by Mission Control, the Strategist and the daemon. No simulator calls."""
from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..common.db import policy_param
from . import payback as pb, process, store
from .opportunities import compute_options


def pad_case(conn, tick, *, exclude=None):
    """R16 requires a fresh row for the exact operating fleet and a measured upper bound on gains."""
    inp = process.payback_inputs(conn, tick)
    n = inp.our_clusters
    limit = float(policy_param(conn, "capex_max_payback_ticks") or pb.RECOVERY_TICKS)
    key = f"second_pad_dish_n{n}"
    gain = pb.pad_gain(inp, n) if n and pb.valid_market(tick, inp) else None
    recovery = pb.PAD_BUILD_TICKS + pb.PAD_DISH_CAPEX_USD / gain if gain else None
    reasons = []
    existing = conn.execute(text("""SELECT mission_id FROM missions WHERE workflow='capex' AND canary=0
                                   AND state NOT IN ('FAILED','CANCELED')"""))
    if any(mid != exclude for mid, in existing):
        reasons.append("existing pad request or installation")
    if tick + (recovery or limit) > pb.SCHEDULED_END_TICK:
        reasons.append("insufficient time before the scheduled match end")
    if not inp.coverage or not inp.observed_compute_per_tick or inp.coverage >= 1:
        reasons.append("need 30 ticks of healthy compute, missed passes and settled income")
    if not recovery or recovery > limit:
        reasons.append(f"incremental income must exceed ${pb.PAD_DISH_CAPEX_USD / (limit - pb.PAD_BUILD_TICKS):,.2f}"
                       f" per tick including {pb.PAD_BUILD_TICKS} construction ticks")
    row = conn.execute(text("""SELECT payback_ticks, inputs_json, capex_usd FROM payback_rows
        WHERE option_key=:key AND tick BETWEEN :lo AND :t ORDER BY tick DESC LIMIT 1"""),
        {"key": key, "lo": tick - inp.max_age, "t": tick}).first()
    if (not row or not row.payback_ticks or row.payback_ticks > limit or row.capex_usd != pb.PAD_DISH_CAPEX_USD
            or json.loads(row.inputs_json).get("coverage", {}).get("source") != "telemetry"):
        reasons.append("need a fresh qualifying payback row for the operating fleet")
    return {"clusters": n, "coverage": inp.coverage, "observed_usd_per_tick": inp.observed_compute_per_tick,
            "incremental_usd_per_tick": gain, "payback_ticks": recovery, "option_key": key, "hold_reasons": reasons}


def recommend(conn: Connection, compute=None) -> list[dict]:
    option = (compute or compute_options(conn))[0]
    dest = option["destination_node"]
    tick = option["as_of_tick"]
    market = store.latest_market(conn, "macro")
    if option["eligible"]:
        kit = {"action": f"Send the next compute kit to {dest}",
               "why": f"Estimated recovery in {option['payback_ticks']:.0f} ticks. "
                      f"Budget at least ${option['cost_usd'] * 1.10:,.2f} including the 10% cushion. "
                      f"Downside surplus ${option['downside_net_usd']:,.0f}",
               "refs": [option["launch_cost_source"]], "priority": "high"}
    else:
        kit = {"action": f"Hold compute kit for {dest}", "why": ". ".join(option["hold_reasons"]),
               "refs": [], "priority": "info"}
    starter = option.get("starter_scenario")
    if not option["eligible"] and starter and starter["home_downside_net_usd"] is not None:
        kit["why"] += (f". At 80% uptime and recent worst pricing, home coverage leaves "
                       f"${starter['home_downside_net_usd']:,.0f} after the cost buffer. "
                       "External coverage is unverified.")
    pad = pad_case(conn, tick)
    reasons = pad["hold_reasons"]
    if (option["free_cash_usd"] or 0) < pb.PAD_DISH_CAPEX_USD or policy_param(conn, "halt"):
        reasons.append("check available cash and halt status")
    dish = {"action": "Hold second pad and dish" if reasons else "Review a second pad and dish at least 124° from home",
            "why": ". ".join(reasons) if reasons else
                   f"{pad['payback_ticks']:.0f} ticks to recover. Compare verified paid peering coverage first.",
            "priority": "info" if reasons else "high", "refs": [] if reasons else [f"metric:payback:{pad['option_key']}"]}
    out = [kit, dish, {"action": "Fund kits with available cash only",
                       "why": "Credit is disabled. Keep the reserve and all active commitments intact.",
                       "refs": [], "priority": "rule"}]
    for i, entry in enumerate(out, 1):
        entry.update(rank=i, basis=f"macro@{market[0]}" if market else "unavailable")
    return out
