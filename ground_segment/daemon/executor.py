"""Workflow executor: one pass over every live mission per daemon tick (research/13 sections 6, 7)."""
from __future__ import annotations

import json
import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db
from ground_segment.daemon import dispatcher, launch_mission, policy, qualify_program
from ground_segment.daemon.workflow import (TERMINAL, Batch, Block, Checkpoint, ConsumeSignal, GoPoll, Note,
                                            RecordUpload, SqlWorkflows, StandRequest, batch_view, params_of)

log = logging.getLogger("daemon.executor")

REDUCERS = {"launch_mission": launch_mission.advance, "qualify_program": qualify_program.advance}


def _programs(conn: Connection) -> list[dict]:
    rows = conn.execute(text("SELECT program_hash, mode, phase, name, source_text, status, envelope_json, created_ms "
                             "FROM programs ORDER BY created_ms, program_hash")).mappings().all()
    out = []
    for r in rows:
        try:
            env = json.loads(r["envelope_json"] or "{}")
        except ValueError:
            env = {}
        out.append({"hash": r["program_hash"], "mode": r["mode"], "status": r["status"], "envelope": env,
                    "phase": r["phase"], "name": r["name"], "source": r["source_text"]})
    return out


def _flight_fits(p: dict, params: dict) -> bool:
    dest = p["envelope"].get("destination_node")
    bp = p["envelope"].get("blueprint_id")
    return p["mode"] == "flight" and (dest in (None, params.get("destination_node"))) and \
        (bp is None or params.get("vehicle_blueprint_id") in (None, bp))


def mission_world(conn: Connection, base: dict, mission: dict, params: dict, programs: list[dict]) -> dict:
    """The policy world plus the facts this mission's reducer needs. DB reads only."""
    w = dict(base)
    has_kit = params.get("payload_kind") == "compute_kit" and not params.get("kit_dropped")
    flights = [p for p in programs if _flight_fits(p, params)]
    sites = [p for p in programs if p["mode"] == "site"]
    w["flight_program_ok"] = any(p["status"] in ("released", "qualifying") for p in flights)
    w["site_program_ok"] = any(p["status"] in ("released", "qualifying") for p in sites)
    unreleased = []
    if not any(p["status"] == "released" for p in flights):
        unreleased.append("flight")
    if has_kit and not any(p["status"] == "released" for p in sites):
        unreleased.append("site")
    w["programs_released"] = not unreleased
    w["unreleased_programs"] = unreleased
    # The newest released programs are what FUELED uploads (research/13 section 7.2)
    rel_flights = [p for p in flights if p["status"] == "released"]
    rel_sites = [p for p in sites if p["status"] == "released"]
    w["flight_program"] = rel_flights[-1] if rel_flights else None
    w["site_program"] = rel_sites[-1] if rel_sites else None
    w["uploads"] = {r[0]: r[1] for r in conn.execute(text("SELECT program_hash, program_id FROM program_uploads"))}
    if mission["state"] == "AWAITING_WEATHER":
        w.update(go_facts(conn, params.get("flight_program_hash")))

    vehicle = params.get("vehicle_assembly_id")
    if not vehicle and params.get("spaceport_id"):
        row = conn.execute(text("""
            SELECT t.assembly_id FROM assembly_telemetry t
            JOIN (SELECT assembly_id, max(tick) AS tick FROM assembly_telemetry GROUP BY assembly_id) m
              ON m.assembly_id = t.assembly_id AND m.tick = t.tick
            WHERE t.node_id = :sp AND (t.in_transit = 0 OR t.in_transit IS NULL)
              AND (t.label IS NULL OR t.label <> :kit)
            ORDER BY t.assembly_id LIMIT 1"""), {"sp": params["spaceport_id"], "kit": params.get("kit_label") or ""}).first()
        vehicle = row[0] if row else None
    w["vehicle_assembly_id"] = vehicle
    # One non-terminal launch_mission per vehicle: an older live mission owns the pad's vehicle.
    w["vehicle_busy"] = conn.execute(text("""
        SELECT 1 FROM missions WHERE workflow = 'launch_mission' AND canary = 0 AND mission_id <> :m
          AND created_ms < :c AND state NOT IN ('COMPLETE', 'OPERATING', 'FAILED') LIMIT 1"""),
        {"m": mission["mission_id"], "c": mission["created_ms"]}).first() is not None
    return w


def go_facts(conn: Connection, program_hash: str | None) -> dict:
    """DB facts the GO poll stations vote on: qual gates of the bound flight program, live shear."""
    gates: dict = {}
    for r in conn.execute(text("""SELECT qual_id, gate, scenario, passed FROM qual_results
                                  WHERE program_hash = :h AND status = 'done' ORDER BY created_ms, qual_id"""),
                          {"h": program_hash}).mappings():
        if r["gate"] == "G3":
            if r["scenario"] == "weather_go":
                continue
            g = gates.setdefault("G3", {"passed": True, "ref": None})
            g["passed"] = g["passed"] and bool(r["passed"])
            g["ref"] = f"qual:{r['qual_id']}"
        else:
            gates[r["gate"]] = {"passed": bool(r["passed"]), "ref": f"qual:{r['qual_id']}"}
    shear = conn.execute(text("SELECT home_wind_shear_ms FROM telemetry ORDER BY stream_epoch DESC, tick DESC "
                              "LIMIT 1")).scalar()
    cal = conn.execute(text("SELECT calibration_id FROM twin_calibrations WHERE verdict = 'locked' "
                            "ORDER BY locked_ms DESC LIMIT 1")).scalar()
    return {"gates": gates, "live_shear_ms": None if shear is None else float(shear), "locked_calibration_id": cal}


def start_qualifications(conn: Connection, wf: SqlWorkflows, tick: int) -> list[str]:
    """Start rule (research/13 section 7.1): one QP-n per 'draft' programs row that has no mission yet."""
    started = []
    rows = conn.execute(text("""
        SELECT p.program_hash, p.mode, p.phase, p.patch_ref FROM programs p
        WHERE p.status = 'draft'
          AND NOT EXISTS (SELECT 1 FROM missions m WHERE m.workflow = 'qualify_program'
                          AND m.subject_ref = 'program:' || p.program_hash)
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
    cal = conn.execute(text("SELECT calibration_id, locked_ms FROM twin_calibrations WHERE verdict = 'locked' "
                            "ORDER BY locked_ms DESC LIMIT 1")).mappings().first()
    w["locked_calibration"] = dict(cal) if cal else None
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
            self.apply(conn, m, params, world, steps, tick, fencing_token)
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
            elif isinstance(s, Block):
                policy.record_block(conn, tick, s.decision, "mission_step", s.intent_ref)
                log.info("mission_held mission=%s rule=%s", m["mission_id"], s.decision["rule_id"])
            elif isinstance(s, StandRequest):
                self.stand_requests.append({"mission_id": m["mission_id"], "kind": s.kind, "label": s.label,
                                            "body": s.body, "program_hash": s.program_hash, "tick": tick,
                                            "fencing_token": fencing})
            elif isinstance(s, RecordUpload):
                conn.execute(text("""
                    INSERT INTO program_uploads (program_hash, program_id, upload_kind, phase, receipt_ref, uploaded_tick)
                    VALUES (:h, :id, :k, :ph, :r, :tick) ON CONFLICT (program_hash) DO NOTHING"""),
                    {"h": s.program_hash, "id": s.program_id, "k": s.upload_kind, "ph": s.phase, "r": s.receipt_ref,
                     "tick": tick})
            elif isinstance(s, GoPoll):
                poll_id = f"GP-{db.next_counter(conn, 'GP')}"
                conn.execute(text("""
                    INSERT INTO go_polls (poll_id, mission_id, tick, decision, votes_json, prediction_ids_json,
                      weather_clearance, live_shear_ms, created_ms)
                    VALUES (:p, :m, :tick, :d, :v, '[]', :wc, :sh, :t)"""),
                    {"p": poll_id, "m": m["mission_id"], "tick": tick, "d": s.decision, "v": db.dumps_json(s.votes),
                     "wc": s.weather_clearance, "sh": s.live_shear_ms, "t": db.now_ms()})
                log.info("go_poll mission=%s poll=%s decision=%s", m["mission_id"], poll_id, s.decision)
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
