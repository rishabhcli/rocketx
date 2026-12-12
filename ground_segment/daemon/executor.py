"""Workflow executor: one pass over every live mission per daemon tick (research/13 sections 6, 7)."""
from __future__ import annotations

import json
import logging
import os

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db
from ground_segment.daemon import capex, dispatcher, investment, launch_mission, policy, qualify_inputs, qualify_program, stands
from ground_segment.daemon.workflow import (TERMINAL, Batch, Block, Checkpoint, ConsumeSignal, Note, SqlWorkflows,
                                            StandRequest, batch_view, params_of)

log = logging.getLogger("daemon.executor")
from ground_segment.daemon import launch_flight  # noqa: E402  CP5: launch facts and the GO poll's writes

REDUCERS = {"capex": capex.advance, "launch_mission": launch_mission.advance, "qualify_program": qualify_program.advance}


def _programs(conn: Connection) -> list[dict]:
    rows = conn.execute(text("SELECT program_hash, mode, status, envelope_json FROM programs")).mappings().all()
    out = []
    for r in rows:
        try:
            env = json.loads(r["envelope_json"] or "{}")
        except ValueError:
            env = {}
        out.append({"hash": r["program_hash"], "mode": r["mode"], "status": r["status"], "envelope": env})
    return out


def _flight_fits(p: dict, params: dict) -> bool:
    dest = p["envelope"].get("destination_node")
    bp = p["envelope"].get("blueprint_id")
    return p["mode"] == "flight" and (dest in (None, params.get("destination_node"))) and \
        (bp is None or params.get("vehicle_blueprint_id") in (None, bp))


def mission_world(conn: Connection, base: dict, mission: dict, params: dict, programs: list[dict]) -> dict:
    """The policy world plus the facts this mission's reducer needs. DB reads only."""
    from ground_segment.desk.inputs import mission_commitment
    w = dict(base)
    # Cash is net of other commitments. A mission can use its own allocation exactly once.
    own, _ = mission_commitment(params, base.get("per_mission_cap_usd", 1500000))
    w["reserved_usd"] = max(0, base.get("reserved_usd", 0) - own)
    if mission["workflow"] == "capex":
        return capex.facts(conn, w, mission, params)
    auto = investment.automated(mission, params)
    if auto and mission["state"] in ("PLANNED", "BUILT"):
        w["investment_hold"] = investment.hold_reason(conn, mission, params, w["tick"])
    has_kit = params.get("payload_kind") in ("compute_kit", "power_kit") and not params.get("kit_dropped")
    flights = [p for p in programs if _flight_fits(p, params)]
    sites = [p for p in programs if p["mode"] == "site"
             # No kit blueprint yet: any site program may supply the default (kit_blueprint_default below).
             and (params.get("kit_blueprint_id") is None
                  or p["envelope"].get("blueprint_id") in (None, params.get("kit_blueprint_id")))
             and p["envelope"].get("destination_node") in (None, params.get("destination_node"))]
    if auto:
        flights = [p for p in flights if p["hash"] == params.get("flight_program_hash")]
        sites = [p for p in sites if p["hash"] == params.get("site_program_hash")]
    if has_kit and mission["state"] == "PLANNED":
        from ground_segment.pricer.costs import COMPUTE_BLUEPRINT, kit_quote
        if params.get("payload_kind") == "compute_kit" and params.get("kit_blueprint_id") == COMPUTE_BLUEPRINT:
            w["kit_cost_usd"] = kit_quote(conn, params.get("spaceport_id"))
        if params.get("payload_kind") == "power_kit":
            sites = [p for p in sites if p["envelope"].get("blueprint_id") == params.get("kit_blueprint_id")]
    w["flight_program_ok"] = any(p["status"] in ("released", "qualifying") for p in flights)
    w["site_program_ok"] = any(p["status"] in ("released", "qualifying") for p in sites)
    # Kit defaults for a mission whose directive had no kit fields: the site program's envelope names the kit
    # blueprint, and research/13 §7.2 names the label "<Company>-Compute-01" (as admin mission start does).
    kit_bps = [p["envelope"].get("blueprint_id") for p in sorted(sites, key=lambda p: p["status"] != "released")
               if p["status"] in ("released", "qualifying") and p["envelope"].get("blueprint_id")]
    w["kit_blueprint_default"] = kit_bps[0] if kit_bps else None
    company = os.environ.get("COMPANY_NAME") or ""
    w["kit_label_default"] = f"{company}-Compute-01" if company else None
    unreleased = []
    if not any(p["status"] == "released" for p in flights):
        unreleased.append("flight")
    if has_kit and not any(p["status"] == "released" for p in sites):
        unreleased.append("site")
    w["programs_released"] = not unreleased
    w["unreleased_programs"] = unreleased

    vehicle = params.get("vehicle_assembly_id")
    if not auto and not vehicle and params.get("spaceport_id"):
        row = conn.execute(text("""
            SELECT t.assembly_id FROM assembly_telemetry t
            JOIN (SELECT assembly_id, max(tick) AS tick FROM assembly_telemetry GROUP BY assembly_id) m
              ON m.assembly_id = t.assembly_id AND m.tick = t.tick
            WHERE t.node_id = :sp AND (t.in_transit = 0 OR t.in_transit IS NULL)
              AND (t.label IS NULL OR t.label <> :kit) AND (t.alive IS NULL OR t.alive=1)
              AND (t.health IS NULL OR t.health>0.05) AND (t.blueprint_id IS NULL OR t.blueprint_id=:bp)
            ORDER BY CASE WHEN t.blueprint_id=:bp THEN 0 ELSE 1 END, t.assembly_id LIMIT 1"""),
            {"sp": params["spaceport_id"], "kit": params.get("kit_label") or "",
             "bp": params.get("vehicle_blueprint_id") or "bp_starter_lifter_mk1"}).first()
        vehicle = row[0] if row else None
    w["vehicle_assembly_id"] = vehicle
    if mission["state"] == "BUILT" and vehicle:
        from ground_segment.desk.inputs import _inventories
        tick = w["tick"]
        port = params.get("spaceport_id") or w.get("home_spaceport_id")
        inventory = _inventories(conn, tick, int(w.get("stale_data_ticks", 10)))
        w["fuel_on_hand"] = {commodity: amount for (node, commodity), amount in inventory.items()
                             if node == port or (node == "earth" and port == w.get("home_spaceport_id"))}
        tank = conn.execute(text("""SELECT fuel_t FROM assembly_telemetry WHERE assembly_id=:id
            AND tick BETWEEN :lo AND :t ORDER BY tick DESC LIMIT 1"""),
            {"id": vehicle, "lo":tick - 1, "t":tick}).scalar()
        w["tank_total_t"] = tank
    # One non-terminal launch_mission per vehicle: an older live mission owns the pad's vehicle.
    w["vehicle_busy"] = conn.execute(text("""
        SELECT 1 FROM missions WHERE workflow = 'launch_mission' AND canary = 0 AND mission_id <> :m
          AND (created_ms < :c OR (created_ms = :c AND mission_id < :m)) AND state NOT IN ('COMPLETE', 'OPERATING', 'FAILED') LIMIT 1"""),
        {"m": mission["mission_id"], "c": mission["created_ms"]}).first() is not None
    launch_flight.add_world(conn, mission, params, w)          # FUELED onward (CP5)
    return w


def start_qualifications(conn: Connection, wf: SqlWorkflows, tick: int) -> list[str]:
    """Start rule (research/13 section 7.1): one QP-n per 'draft' programs row that has no mission yet."""
    started = []
    rows = conn.execute(text("""
        SELECT p.program_hash, p.mode, p.phase, p.patch_ref FROM programs p
        WHERE p.status = 'draft'
          AND NOT EXISTS (SELECT 1 FROM missions m WHERE m.workflow = 'qualify_program'
                          AND m.subject_ref = 'program:' || p.program_hash)
          AND NOT EXISTS (SELECT 1 FROM patches x WHERE x.patch_id = p.patch_ref AND x.canary = 1)
          AND NOT EXISTS (SELECT 1 FROM site_patches x WHERE x.patch_id = p.patch_ref AND x.canary = 1)
          AND (p.patch_ref IS NULL OR p.patch_ref NOT LIKE 'canary:%')
        ORDER BY p.created_ms, p.program_hash""")).mappings().all()
    for r in rows:
        mid = f"QP-{db.next_counter(conn, 'QP')}"
        wf.start(conn, "qualify_program", mid, f"program:{r['program_hash']}",
                 {"program_hash": r["program_hash"], "mode": r["mode"], "phase": r["phase"], "patch_ref": r["patch_ref"]},
                 start_tick=tick, state="DRAFT")
        started.append(mid)
        log.info("qualify_program_started mission=%s program=%s", mid, r["program_hash"])
    return started


def qualify_world(conn: Connection, base: dict, mission: dict, params: dict) -> dict:
    w = dict(base)
    h = params.get("program_hash")
    p = conn.execute(text("SELECT program_hash, mode, phase, source_text, envelope_json, status FROM programs "
                          "WHERE program_hash = :h"), {"h": h}).mappings().first()
    if p is None:
        w["program"] = None
        return w
    p = dict(p)
    try:
        p["envelope"] = json.loads(p.pop("envelope_json") or "{}")
    except ValueError:
        p["envelope"] = {}
    w["program"] = p
    cal = qualify_inputs.locked_calibration(conn, p["envelope"].get("blueprint_id"))
    w["locked_calibration"] = cal
    w["g3"] = qualify_inputs.g3_by_run(conn, h)
    w["sweep_wind_shear_ms"] = qualify_inputs.sweep_wind_shear_ms(conn, h)
    w["live_wind_shear_ms"] = qualify_inputs.live_wind_shear_ms(conn)
    qual = {}
    for row in conn.execute(text("""SELECT qual_id, gate, passed, created_ms FROM qual_results
                                    WHERE program_hash = :h AND status = 'done' ORDER BY created_ms, qual_id"""),
                            {"h": h}).mappings():
        qual[row["gate"]] = dict(row)
        if cal and cal["locked_ms"] is not None and row["created_ms"] > cal["locked_ms"] and row["gate"] in ("G1", "G2"):
            qual[f"{row['gate']}_after_lock"] = dict(row)
    w["qual"] = qual
    w["stands"] = qualify_program.parse_stand_rows(conn.execute(text(
        "SELECT * FROM stand_runs WHERE mission_id = :m ORDER BY created_ms, stand_run_id"),
        {"m": mission["mission_id"]}).mappings().all())
    return w


class Executor:
    def __init__(self, wf: SqlWorkflows | None = None, dispatch_enabled: bool = False):
        self.wf = wf or SqlWorkflows()
        self.dispatch_enabled = dispatch_enabled
        self.stand_requests: list[dict] = []

    def run(self, conn: Connection, tick: int, fencing_token: int, now_ms: int | None = None) -> list[dict]:
        self.stand_requests = []
        start_qualifications(conn, self.wf, tick)
        qualify_inputs.record_review_signals(conn, self.wf)
        base = policy.build_world(conn, now_ms)
        base["tick"] = tick
        base["dispatch_enabled"] = self.dispatch_enabled
        programs = _programs(conn)
        report = []
        missions = conn.execute(text(
            "SELECT * FROM missions WHERE canary = 0 ORDER BY created_ms, mission_id")).mappings().all()
        for m in missions:
            m = dict(m)
            reducer = REDUCERS.get(m["workflow"])
            if reducer is None or m["state"] in TERMINAL.get(m["workflow"], set()):
                continue
            params = params_of(m)
            if m["workflow"] == "qualify_program":
                world = qualify_world(conn, base, m, params)
            else:
                world = mission_world(conn, base, m, params, programs)
            keys = conn.execute(text("SELECT batch_id FROM batches WHERE batch_id LIKE :p"),
                                {"p": f"m:{m['mission_id']}:%"}).scalars().all()
            batches = {k: batch_view(conn, k) for k in keys}
            signals = [dict(s) for s in conn.execute(text(
                "SELECT * FROM wf_signals WHERE mission_id = :m AND consumed = 0 ORDER BY created_ms"),
                {"m": m["mission_id"]}).mappings()]
            steps = reducer(m, params, world, batches, signals)
            report.append({"mission_id": m["mission_id"], "state": m["state"],
                           "steps": [type(s).__name__ for s in steps]})
            n = len(self.stand_requests)
            self.apply(conn, m, params, world, steps, tick, fencing_token)
            if "cash_usd" in base:
                # Launch and pad spend is already inside its reservation in base. Only charge uncovered spend.
                ordered = sum(s.est_cost_usd for s in steps if isinstance(s, Batch))
                covered = max(0, base.get("reserved_usd", 0) - world.get("reserved_usd", 0))
                base["cash_usd"] -= max(0, ordered - covered)
            for r in self.stand_requests[n:]:      # R4 and R8 see the stand runs requested earlier this tick
                fee = stands.FEE_USD[r["kind"]]
                base["stand_spend_last_hour_usd"] = base.get("stand_spend_last_hour_usd", 0.0) + fee
                if "cash_usd" in base:
                    base["cash_usd"] -= fee
        return report

    def apply(self, conn: Connection, m: dict, params: dict, world: dict, steps: list, tick: int, fencing: int) -> None:
        state = m["state"]
        new_params = dict(params)
        if world.get("vehicle_assembly_id") and not new_params.get("vehicle_assembly_id"):
            new_params["vehicle_assembly_id"] = world["vehicle_assembly_id"]
        for s in steps:
            if isinstance(s, Note):
                new_params.update(s.params)
            elif isinstance(s, ConsumeSignal):
                conn.execute(text("UPDATE wf_signals SET consumed = 1 WHERE signal_id = :s"), {"s": s.signal_id})
            elif isinstance(s, launch_flight.EFFECTS):
                launch_flight.apply_effect(conn, m, s, tick)
            elif isinstance(s, Block):
                policy.record_block(conn, tick, s.decision, "mission_step", s.intent_ref)
                log.info("mission_held mission=%s rule=%s", m["mission_id"], s.decision["rule_id"])
            elif isinstance(s, StandRequest):
                self.stand_requests.append({"mission_id": m["mission_id"], "kind": s.kind, "label": s.label,
                                            "body": s.body, "program_hash": s.program_hash, "tick": tick,
                                            "fencing_token": fencing})
            elif isinstance(s, Batch):
                dispatcher.create_batch(conn, s.key, s.actions, step=s.step, attempt=s.attempt,
                                        fencing_token=fencing, mission_id=m["mission_id"])
            elif isinstance(s, Checkpoint):
                seq = self.wf.checkpoint(conn, m["mission_id"], from_state=state, to_state=s.to_state,
                                         trigger=s.trigger, tick=tick, evidence_ref=s.evidence_ref,
                                         idempotency_key=s.idempotency_key, detail=s.detail)
                if seq is None:
                    log.warning("stale_checkpoint mission=%s expected=%s", m["mission_id"], state)
                    return
                state = s.to_state
        if new_params != params:
            conn.execute(text("UPDATE missions SET params_json = :p, last_error = :e, updated_ms = :t WHERE mission_id = :m"),
                         {"p": db.dumps_json(new_params), "e": new_params.get("last_error"), "t": db.now_ms(),
                          "m": m["mission_id"]})
