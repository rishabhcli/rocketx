"""Second pad with dish. Require review, paid performance and exact fleet payback (R16)."""
from __future__ import annotations

import json

from sqlalchemy import text

from ground_segment.pricer import payback, priorities, store
from . import policy
from .workflow import Batch, Block, Checkpoint, Note

KIND = "earth_pad_with_dish"
COST = payback.PAD_DISH_CAPEX_USD


def decision(conn, world, tick, did, target, exclude=None):
    base = policy.evaluate({"kind": "capex", "est_cost_usd": COST}, world)
    if not base["allowed"]:
        return base

    def hold(reason):
        return {"allowed": False, "rule_id": "R16", "detail": {"reason": reason}}

    approval = conn.execute(text("""
        SELECT r.decision FROM reviews r JOIN directives d ON d.directive_id=r.subject_id
        WHERE r.subject_kind='directive' AND r.subject_id=:d AND r.canary=0 AND d.canary=0
          AND d.status='applied' AND d.expires_tick>=:t ORDER BY r.created_ms DESC LIMIT 1"""),
        {"d": did, "t": tick}).scalar()
    if approval != "approve":
        return hold("need approval for this active directive")
    ports = store.catalog_section(conn, "earth_spaceports") or []
    longitude = {p["id"]: p["lon_deg"] for p in (ports.values() if isinstance(ports, dict) else ports)
                 if isinstance(p, dict) and p.get("id") and type(p.get("lon_deg")) in (int, float)}
    home = world.get("home_spaceport_id")
    if home not in longitude or target not in longitude or not (
            abs((longitude[home] - longitude[target] + 180) % 360 - 180) >= 124):
        return hold("need a verified spaceport at least 124 degrees from home")
    case = priorities.pad_case(conn, tick, exclude=exclude)
    if case["hold_reasons"]:
        return hold(". ".join(case["hold_reasons"]))
    reviewed = policy.evaluate({"kind": "batch", "actions": [{"kind": "build_earth_pad"}],
                                "est_cost_usd": COST}, {**world, "pad_review_verified": True})
    return {**reviewed, "case": case}


def facts(conn, base, mission, params):
    w = dict(base)
    if mission["state"] == "PLANNED":
        w["decision"] = decision(conn, w, w["tick"], mission["directive_id"], mission["subject_ref"],
                                 exclude=mission["mission_id"])
    if mission["state"] == "ORDERED":
        # Accept only an explicit, current, company-owned pad with an operational dish.
        for row in conn.execute(text("""SELECT snapshot_id, tick, payload_json FROM world_snapshots
                WHERE source IN ('whoami','state') AND tick BETWEEN :lo AND :hi ORDER BY tick DESC LIMIT 1"""),
                {"lo": max(mission["state_since_tick"] + payback.PAD_BUILD_TICKS, w["tick"] - 10), "hi": w["tick"]}):
            pads = json.loads(row.payload_json).get("earth_pads") or []
            for pad in pads:
                if (isinstance(pad, dict) and pad.get("spaceport_id") == mission["subject_ref"]
                        and pad.get("with_ground_dish") is True and pad.get("operational") is True):
                    w["pad_evidence"] = f"snapshot:{row.snapshot_id}"
    return w


def advance(mission, params, world, batches, signals):
    key = f"m:{mission['mission_id']}:build:1"
    if mission["state"] == "ORDERED":
        if world.get("pad_evidence"):
            return [Checkpoint("OPERATIONAL", "pad_visible", evidence_ref=world["pad_evidence"])]
        if world["tick"] - mission["state_since_tick"] > 20 and not params.get("visibility_alert"):
            return [Note({"visibility_alert": True, "last_error": "Verify pad ownership and dish status"}),
                    Block({"rule_id": "R16", "detail": {"reason": "ordered pad still unverified after 20 ticks"}}, key)]
        return []
    batch = batches.get(key)
    if batch:
        if batch["status"] == "confirmed" and batch.get("evidence_ref"):
            return [Checkpoint("ORDERED", "pad_receipt", evidence_ref=batch["evidence_ref"], idempotency_key=key),
                    Note({"spent_usd": COST})]
        if batch["status"] in ("rejected", "partial", "failed"):
            return [Checkpoint("FAILED", "pad_rejected", evidence_ref=batch.get("evidence_ref"), idempotency_key=key)]
        return []
    check = world["decision"]
    if not check["allowed"]:
        return [Block(check, key), Checkpoint("FAILED", "capex_guard_changed")]
    return [Batch(key, "build", 1, [{"kind": "build_earth_pad", "spaceport_id": mission["subject_ref"],
                                    "with_ground_dish": True}], COST),
            Note({"baseline_usd_per_tick": check["case"]["observed_usd_per_tick"],
                  "fleet_size": check["case"]["clusters"]})]
