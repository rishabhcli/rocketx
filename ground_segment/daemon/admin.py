"""Daemon admin route and the operations behind it (research/13 sections 3.5, 7.2, 8.1; research/10 section 2.1 step 3).

Humans never write tables directly: tools/admin.py calls this localhost-only route, and the daemon
(the single writer of approvals, policy_params human values, missions and wf_signals) applies the change.
"""
from __future__ import annotations

import logging
import math
import os

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from ground_segment.common import db

log = logging.getLogger("daemon.admin")

MISSION_KINDS = ("orbit_demo", "compute_sat", "power_sat")
PAYLOADS = ("none", "compute_kit", "power_kit")
TERMINAL = ("COMPLETE", "FAILED", "OPERATING", "CANCELLED")
DROP_KIT_STATES = ("PLANNED", "BUILT", "FUELED")   # the reducer drops kits before UPLOADED


class AdminError(ValueError):
    pass


def current_tick(conn: Connection) -> int:
    t = conn.execute(text("SELECT last_tick FROM stream_cursor WHERE id = 1")).scalar_one_or_none()
    return int(t or 0)


# ---- approvals --------------------------------------------------------------------

def approvals_list(conn: Connection, status: str | None = "pending") -> list[dict]:
    sql = "SELECT * FROM approvals"
    params = {}
    if status:
        sql += " WHERE status = :s"
        params["s"] = status
    return [dict(r) for r in conn.execute(text(sql + " ORDER BY requested_tick, approval_id"), params).mappings()]


def decide(conn: Connection, approval_id: str, decision: str, who: str = "human") -> dict:
    if decision not in ("approved", "denied"):
        raise AdminError("decision must be approved or denied")
    res = conn.execute(text("UPDATE approvals SET status = :d, decided_by = :w, decided_ms = :t "
                            "WHERE approval_id = :a AND status = 'pending'"),
                       {"d": decision, "w": who, "t": db.now_ms(), "a": approval_id})
    if res.rowcount != 1:
        row = conn.execute(text("SELECT status FROM approvals WHERE approval_id = :a"), {"a": approval_id}).first()
        raise AdminError(f"{approval_id} not found" if row is None else f"{approval_id} is already {row[0]}")
    log.info("approval_decided id=%s decision=%s", approval_id, decision)
    return {"approval_id": approval_id, "status": decision}


# ---- policy -----------------------------------------------------------------------

def policy_set(conn: Connection, name: str, value: float) -> dict:
    row = conn.execute(text("SELECT min_value, max_value FROM policy_params WHERE param_name = :n"),
                       {"n": name}).first()
    if row is None:
        if name == "autonomy_level":
            value = float(value)
            if not 0.0 <= value <= 2.0:
                raise AdminError(f"{name} must be in [0.0, 2.0], got {value}")
            conn.execute(text("""INSERT INTO policy_params (param_name, param_value, min_value, max_value, set_by,
                                 directive_id, updated_ms) VALUES ('autonomy_level', :v, 0, 2, 'human', NULL, :t)"""),
                         {"v": value, "t": db.now_ms()})
            log.info("policy_set name=%s value=%s", name, value)
            return {"param_name": name, "param_value": value}
        raise AdminError(f"unknown policy param {name!r}")
    lo, hi = float(row[0]), float(row[1])
    value = float(value)
    if not lo <= value <= hi:
        raise AdminError(f"{name} must be in [{lo}, {hi}], got {value}")
    conn.execute(text("UPDATE policy_params SET param_value = :v, set_by = 'human', directive_id = NULL, "
                      "updated_ms = :t WHERE param_name = :n"), {"v": value, "t": db.now_ms(), "n": name})
    log.info("policy_set name=%s value=%s", name, value)
    return {"param_name": name, "param_value": value}


def halt(conn: Connection, on: bool) -> dict:
    return policy_set(conn, "halt", 1.0 if on else 0.0)


# ---- missions -----------------------------------------------------------------------

def mission_start(conn: Connection, *, kind: str, dest: str, az: float, payload: str = "none",
                  kit_blueprint: str | None = None, kit_label: str | None = None,
                  vehicle_blueprint: str | None = None, spaceport: str | None = None,
                  kit_cost_usd: float | None = None, vehicle_cost_usd: float | None = None,
                  company_name: str | None = None, repair_parts_t: float = 0.0) -> dict:
    """A human launch request: missions row LM-H-<n>-0 in PLANNED (research/13 sections 1, 7.2, 8.2)."""
    if kind not in MISSION_KINDS:
        raise AdminError(f"--kind must be one of {MISSION_KINDS}")
    if payload not in PAYLOADS:
        raise AdminError(f"--payload must be one of {PAYLOADS}")
    if not dest:
        raise AdminError("--dest is required")
    az = float(az)
    if not -360.0 <= az <= 360.0:
        raise AdminError("--az must be degrees")
    if payload in ("compute_kit", "power_kit"):
        if not kit_blueprint:
            raise AdminError(f"--kit-blueprint is required with --payload {payload}")
        company = company_name or os.environ.get("COMPANY_NAME") or ""
        lane = "Power" if payload == "power_kit" else "Compute"
        kit_label = kit_label or (f"{company}-{lane}-01" if company else None)
        if not kit_label:
            raise AdminError("--kit-label is required when COMPANY_NAME is not set")
        if len(kit_label) > 64:
            raise AdminError("--kit-label must be <= 64 chars")
    if spaceport is None:
        spaceport = conn.execute(text(
            "SELECT home_spaceport_id FROM telemetry WHERE home_spaceport_id IS NOT NULL "
            "ORDER BY stream_epoch DESC, tick DESC LIMIT 1")).scalar_one_or_none()
    cap = db.policy_param(conn, "per_mission_cap_usd")
    tick = current_tick(conn)
    n = db.next_counter(conn, "H")
    mission_id = f"LM-H-{n}-0"
    for value in (vehicle_cost_usd, kit_cost_usd):
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise AdminError("build estimates must be finite positive numbers")
    params = {"mission_kind": kind, "payload_kind": payload, "destination_node": dest, "launch_azimuth_deg": az,
              "spaceport_id": spaceport, "vehicle_blueprint_id": vehicle_blueprint,
              "kit_cost_usd": kit_cost_usd, "vehicle_cost_usd": vehicle_cost_usd,
              "max_spend_usd": float(cap) if cap is not None else None, "requested_by": "human"}
    if payload in ("compute_kit", "power_kit"):
        params.update(kit_blueprint_id=kit_blueprint, kit_label=kit_label)
    repair_parts_t = float(repair_parts_t or 0.0)
    if repair_parts_t:
        # LM-H-1-0's kit died at sso_polar from debris wear because auto_repair had no structural_parts.
        if payload not in ("compute_kit", "power_kit"):
            raise AdminError("--repair-parts-t needs a kit payload")
        if not (0.0 < repair_parts_t <= MAX_REPAIR_PARTS_T) or not math.isfinite(repair_parts_t):
            raise AdminError(f"--repair-parts-t must be in (0, {MAX_REPAIR_PARTS_T}] t (kit 10.1 t + parts <= 13.5 t)")
        params["repair_parts_t"] = repair_parts_t
    t = db.now_ms()
    conn.execute(text("""
        INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, attempt, params_json,
          directive_id, canary, created_ms, updated_ms)
        VALUES (:m, 'launch_mission', :m, 'PLANNED', :tick, 1, :p, NULL, 0, :t, :t)"""),
        {"m": mission_id, "tick": tick, "p": db.dumps_json(params), "t": t})
    log.info("mission_start id=%s params=%s", mission_id, params)
    return {"mission_id": mission_id, "state": "PLANNED", "params": params}


def drop_kit(conn: Connection, mission_id: str) -> dict:
    """Kit NO-GO: a wf_signals row; the launch_mission reducer removes the kit before UPLOADED (research/13 section 7.1)."""
    row = conn.execute(text("SELECT workflow, state, params_json FROM missions WHERE mission_id = :m"),
                       {"m": mission_id}).mappings().first()
    if row is None:
        raise AdminError(f"{mission_id} not found")
    if row["workflow"] != "launch_mission":
        raise AdminError(f"{mission_id} is a {row['workflow']} mission")
    if not any(f'"payload_kind":"{kind}"' in row["params_json"] for kind in ("compute_kit", "power_kit")):
        raise AdminError(f"{mission_id} carries no kit")
    if row["state"] not in DROP_KIT_STATES:
        raise AdminError(f"{mission_id} is {row['state']}: the kit can only be dropped before UPLOADED")
    t = db.now_ms()
    res = conn.execute(text("""
        INSERT INTO wf_signals (signal_id, mission_id, signal_name, dedupe_key, payload_json, consumed, created_ms)
        VALUES (:id, :m, 'drop_kit', :k, :p, 0, :t) ON CONFLICT (dedupe_key) DO NOTHING"""),
        {"id": db.new_id("SIG", t), "m": mission_id, "k": f"drop_kit:{mission_id}",
         "p": db.dumps_json({"requested_by": "human"}), "t": t})
    log.info("drop_kit mission=%s new=%s", mission_id, res.rowcount == 1)
    return {"mission_id": mission_id, "signal": "drop_kit", "new": res.rowcount == 1}


# ---- HTTP route (localhost only) ------------------------------------------------------

class Decision(BaseModel):
    decided_by: str = "human"


class PolicyBody(BaseModel):
    name: str
    value: float


MAX_REPAIR_PARTS_T = 3.3          # 13.5 t payload limit - 10.1 t kit (live catalog), rounded down


class MissionBody(BaseModel):
    kind: str
    dest: str
    az: float
    payload: str = "none"
    kit_blueprint: str | None = None
    kit_label: str | None = None
    vehicle_blueprint: str | None = None
    kit_cost_usd: float | None = None
    vehicle_cost_usd: float | None = None
    spaceport: str | None = None
    repair_parts_t: float = 0.0


def make_router(engine: Engine) -> APIRouter:
    r = APIRouter(prefix="/admin")

    def run(fn, *a, **kw):
        try:
            with engine.begin() as c:
                return fn(c, *a, **kw)
        except AdminError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @r.get("/approvals")
    def _list(status: str | None = "pending"):
        return {"approvals": run(approvals_list, status or None)}

    @r.post("/approvals/{approval_id}/approve")
    def _approve(approval_id: str, body: Decision | None = None):
        return run(decide, approval_id, "approved", (body or Decision()).decided_by)

    @r.post("/approvals/{approval_id}/deny")
    def _deny(approval_id: str, body: Decision | None = None):
        return run(decide, approval_id, "denied", (body or Decision()).decided_by)

    @r.post("/halt/{state}")
    def _halt(state: str):
        if state not in ("on", "off"):
            raise HTTPException(status_code=400, detail="halt on|off")
        return run(halt, state == "on")

    @r.post("/policy")
    def _policy(body: PolicyBody):
        return run(policy_set, body.name, body.value)

    @r.post("/missions")
    def _mission(body: MissionBody):
        return run(mission_start, **body.model_dump())

    @r.post("/missions/{mission_id}/drop-kit")
    def _drop(mission_id: str):
        return run(drop_kit, mission_id)

    return r


def make_app(engine: Engine) -> FastAPI:
    app = FastAPI(title="daemon admin (localhost only)")
    app.include_router(make_router(engine))
    return app
