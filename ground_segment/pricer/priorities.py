"""What the company should build next, ranked by code from the payback math (read-only, no LLM).

The Strategist digest and Mission Control read this so the agents act on the same priorities:
  1. Every new compute kit goes to GEO when a flight program can reach it (GEO duty 0.61 vs LEO 0.43).
  2. The second pad + ground dish is ordered as soon as it clears the 600-tick rule (R16), counting
     kits already in flight, so the 12-tick pad build finishes as the tipping cluster comes online.
  3. Satellites are paid in cash, never credit (their payback is longer than the 600-tick credit rule).

    from ground_segment.pricer.priorities import recommend
    with engine.begin() as conn:
        for r in recommend(conn): print(r["rank"], r["action"], r["why"])
"""
from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.engine import Connection

from . import payback as pb
from . import store
from .prices import _curve

PAD_BUILD_TICKS = 12
TERMINAL = ("COMPLETE", "FAILED", "PARKED", "CANCELED", "OPERATING", "DEPLOYED")


def _j(s):
    try:
        return json.loads(s) if s else {}
    except ValueError:
        return {}


def _geo_node(conn) -> str | None:
    """A GEO node id from the cached catalog ('nodes' section) [CONFIRM name]."""
    nodes = store.catalog_section(conn, "nodes")
    ids = list(nodes) if isinstance(nodes, dict) else [n.get("id") or n.get("node_id") for n in (nodes or [])
                                                        if isinstance(n, dict)]
    geo = sorted(i for i in ids if i and "geo" in str(i).lower())
    return geo[0] if geo else None


def _geo_reachable(conn, geo: str | None) -> tuple[bool, str]:
    """True if a released or qualifying flight program's envelope mentions a GEO destination."""
    for status, env in conn.execute(text("SELECT status, envelope_json FROM programs WHERE mode = 'flight' "
                                         "AND status IN ('released', 'qualifying')")):
        blob = (env or "").lower()
        if (geo and geo.lower() in blob) or "geo" in blob:
            return True, f"{status} flight program covers GEO"
    return False, "no released or qualifying flight program covers GEO yet"


def recommend(conn: Connection) -> list[dict]:
    m = store.latest_market(conn, "macro")
    q_world, q_cap, macro_ref = 0.0, 90.0, "assumed"
    if m:
        c = _curve(m[1], "orbital_compute")
        if c and c["q_cap"]:
            q_world, q_cap, macro_ref = float(c["q_world"] or 0), float(c["q_cap"]), f"macro@{m[0]}"

    duties = []
    for (subj,) in conn.execute(text("SELECT subject_ref FROM missions WHERE workflow = 'asset_care' "
                                     "AND state = 'OPERATING' AND canary = 0")):
        node = conn.execute(text("SELECT node_id FROM assembly_telemetry WHERE assembly_id = :a "
                                 "ORDER BY tick DESC LIMIT 1"), {"a": subj}).scalar() or ""
        duties.append(pb.GEO_DUTY if "geo" in node else pb.LEO_DUTY)
    in_flight = []
    for mid, state, params in conn.execute(text("SELECT mission_id, state, params_json FROM missions "
                                                "WHERE workflow = 'launch_mission' AND canary = 0")):
        p = _j(params)
        if state not in TERMINAL and "kit" in str(p.get("payload_kind", "")).lower():
            in_flight.append((mid, p.get("destination_node", "")))
    capex_open = conn.execute(text("SELECT count(*) FROM missions WHERE workflow = 'capex' "
                                   "AND state NOT IN ('FAILED', 'CANCELED')")).scalar() or 0
    n_now = len(duties)
    n_soon = n_now + len(in_flight)
    own = n_now * pb.CLUSTER_PFLOPS * pb.pass_fraction(2 if capex_open else 1)
    q_rival = max(0.0, q_world - own)
    dishes = 2 if capex_open else 1
    geo, leo = pb.GEO_DUTY, pb.LEO_DUTY
    geo_rev = pb.cluster_revenue(n_now + 1, dishes, geo, q_rival, q_cap) - pb.cluster_revenue(n_now, dishes, geo, q_rival, q_cap)
    leo_rev = pb.cluster_revenue(n_now + 1, dishes, leo, q_rival, q_cap) - pb.cluster_revenue(n_now, dishes, leo, q_rival, q_cap)
    geo_node = _geo_node(conn)
    reach, reach_why = _geo_reachable(conn, geo_node)
    out = []

    # 1. Next kit destination
    if reach:
        out.append({"action": f"Send the next compute kit to GEO ({geo_node or 'GEO node [CONFIRM]'})",
                    "why": f"GEO earns ${geo_rev:,.0f}/tick vs LEO ${leo_rev:,.0f}/tick (+{geo_rev / leo_rev - 1:.0%}); "
                           f"{reach_why}", "refs": ["metric:payback:cluster_geo_duty0.61",
                                                    "metric:payback:cluster_leo_duty0.43"], "priority": "high"})
    else:
        out.append({"action": "Qualify a GEO-capable flight program (S2); fly the next kit to LEO only if GEO "
                              "would delay it",
                    "why": f"GEO earns ${geo_rev:,.0f}/tick vs LEO ${leo_rev:,.0f}/tick (+{geo_rev / leo_rev - 1:.0%}); "
                           f"{reach_why}", "refs": ["metric:payback:cluster_geo_duty0.61"], "priority": "high"})

    # 2. Second pad + dish
    fleet = duties + [geo if (reach and (not d or "geo" in d.lower())) else leo for _, d in in_flight]
    duty = sum(fleet) / len(fleet) if fleet else (geo if reach else leo)
    need = pb.clusters_for_dish(duty, q_rival=q_rival, q_cap=q_cap)
    if capex_open:
        out.append({"action": "Second pad + dish already ordered: no new capex request",
                    "why": "one capex mission is open", "refs": [], "priority": "info"})
    elif need is not None and n_soon >= need:
        k = min(max(need, n_now), 6)
        out.append({"action": "Request the second pad with ground dish now (capex earth_pad_with_dish, a spaceport "
                              ">= 124 deg from home)",
                    "why": f"{n_now} clusters operating + {len(in_flight)} in flight >= {need} needed at duty "
                           f"{duty:.2f}; the pad takes {PAD_BUILD_TICKS} ticks, so order before the tipping cluster "
                           f"goes live; R16 row second_pad_dish_n{k}",
                    "refs": [f"metric:payback:second_pad_dish_n{k}"], "priority": "high"})
    else:
        out.append({"action": f"Second pad + dish after cluster {need or '>12'}",
                    "why": f"at duty {duty:.2f} it clears the 600-tick rule at {need} clusters "
                           f"(now {n_now}, in flight {len(in_flight)}); GEO kits get there sooner",
                    "refs": [f"metric:payback:second_pad_dish_n{min(need or 6, 6)}"], "priority": "next"})

    # 3. Funding rule
    kit_pb = conn.execute(text("SELECT payback_ticks FROM payback_rows WHERE option_key = 'cluster_geo_duty0.61' "
                               "ORDER BY tick DESC LIMIT 1")).scalar()
    out.append({"action": "Pay for kits in cash; do not draw credit for them",
                "why": f"kit payback {kit_pb:,.0f} ticks > 600-tick credit rule" if kit_pb else
                       "kit payback is above the 600-tick credit rule at Earth-buildable duty",
                "refs": ["metric:payback:cluster_geo_duty0.61"], "priority": "rule"})
    for i, r in enumerate(out, 1):
        r["rank"] = i
        r["basis"] = macro_ref
    return out
