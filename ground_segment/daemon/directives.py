"""Directive -> daemon expansion (research/13 section 8.2; research/10 section 2.1 step 6).

Reads directives with status 'applied' (validated, clamped and, if needed, reviewed by S3's router) and
re-checks every bound itself. missions_to_start[i] becomes launch_mission LM-<directive_id>-<i>; the id is
the primary key, so a replayed directive can't start a mission twice. budget_caps and lane_weights become
policy_params (set_by 'directive'), clamped to [min, max]. capex_requests wait for the capex workflow.
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db
from ground_segment.daemon import policy
from ground_segment.daemon.workflow import SqlWorkflows

log = logging.getLogger("daemon.directives")

CAP_PARAMS = ("reserve_floor_usd", "per_mission_cap_usd", "hitl_usd_per_hour", "credit_max_payback_ticks")
TIER2_KINDS = {"rfp_delivery"}


def _envelope_for(conn: Connection, dest: str) -> dict:
    for (env_json,) in conn.execute(text(
            "SELECT envelope_json FROM programs WHERE mode = 'flight' AND status IN ('released', 'qualifying') "
            "ORDER BY CASE WHEN status = 'released' THEN 0 ELSE 1 END, created_ms DESC")):
        try:
            env = json.loads(env_json or "{}")
        except ValueError:
            continue
        if env.get("destination_node") in (None, dest):
            return env
    return {}


def _set_param(conn: Connection, name: str, value: float, directive_id: str) -> dict | None:
    row = conn.execute(text("SELECT param_value, min_value, max_value FROM policy_params WHERE param_name = :n"),
                       {"n": name}).first()
    if row is None:
        return None
    clamped = min(max(float(value), float(row[1])), float(row[2]))
    if clamped != float(row[0]):
        conn.execute(text("UPDATE policy_params SET param_value = :v, set_by = 'directive', directive_id = :d, "
                          "updated_ms = :t WHERE param_name = :n"),
                     {"v": clamped, "d": directive_id, "t": db.now_ms(), "n": name})
    return {"param": name, "asked": float(value), "set": clamped} if clamped != float(value) else None


def expand(conn: Connection, tick: int, world: dict | None = None, wf: SqlWorkflows | None = None,
           now_ms: int | None = None) -> dict:
    wf = wf or SqlWorkflows()
    world = policy.build_world(conn, now_ms) if world is None else world
    started, blocked, clamps = [], [], []
    rows = conn.execute(text("""
        SELECT directive_id, directive_json FROM directives
        WHERE status = 'applied' AND canary = 0 AND expires_tick >= :t
        ORDER BY tick, directive_id"""), {"t": tick}).mappings().all()
    for r in rows:
        did = r["directive_id"]
        try:
            d = json.loads(r["directive_json"])
        except ValueError:
            log.warning("directive_unparseable id=%s", did)
            continue
        caps = d.get("budget_caps") or {}
        for name in CAP_PARAMS:
            if caps.get(name) is not None:
                c = _set_param(conn, name, caps[name], did)
                if c:
                    clamps.append(c)
        weights = [w for w in d.get("lane_weights") or [] if isinstance(w, dict) and w.get("lane")]
        if weights:
            total = sum(max(0.0, float(w.get("weight") or 0)) for w in weights) or 1.0
            for w in weights:
                _set_param(conn, f"lane_weight_{w['lane']}", max(0.0, float(w.get("weight") or 0)) / total, did)

        for i, m in enumerate(d.get("missions_to_start") or []):
            mission_id = f"LM-{did}-{i}"
            if conn.execute(text("SELECT 1 FROM missions WHERE mission_id = :m"), {"m": mission_id}).first():
                continue
            if m.get("mission_kind") in TIER2_KINDS and not world.get("tier2_unlocked"):
                decision = {"allowed": False, "rule_id": "tier2", "detail": {"reason": f"{m['mission_kind']} before the unlock"}}
            else:
                decision = policy.evaluate({"kind": "directive_mission", "missions_to_start": [m],
                                            "max_spend_usd": m.get("max_spend_usd")}, world)
            if not decision["allowed"]:
                if not conn.execute(text("SELECT 1 FROM policy_blocks WHERE intent_ref = :r AND rule_id = :rid"),
                                    {"r": f"directive:{did}:{i}", "rid": decision["rule_id"]}).first():
                    policy.record_block(conn, tick, decision, "directive_mission", f"directive:{did}:{i}")
                blocked.append((mission_id, decision["rule_id"]))
                continue
            env = _envelope_for(conn, m.get("destination_node"))
            params = {"mission_kind": m.get("mission_kind"), "vehicle_blueprint_id": m.get("vehicle_blueprint_id"),
                      "payload_kind": m.get("payload_kind", "none"), "destination_node": m.get("destination_node"),
                      "max_spend_usd": m.get("max_spend_usd"),
                      "spaceport_id": env.get("spaceport_id") or world.get("home_spaceport_id"),
                      "launch_azimuth_deg": env.get("launch_azimuth_deg"), "requested_by": f"directive:{did}"}
            if params["payload_kind"] == "compute_kit":
                params["kit_blueprint_id"] = m.get("kit_blueprint_id") or env.get("kit_blueprint_id")
                params["kit_label"] = m.get("kit_label") or env.get("kit_label")
            if wf.start(conn, "launch_mission", mission_id, mission_id, params, start_tick=tick, directive_id=did):
                started.append(mission_id)
                log.info("directive_expanded directive=%s mission=%s", did, mission_id)
        if d.get("capex_requests"):
            log.info("capex_requests_pending directive=%s n=%s (capex workflow not built yet)", did,
                     len(d["capex_requests"]))
    return {"started": started, "blocked": blocked, "clamps": clamps}
