"""launch_mission from FUELED onward (research/13 section 7.2; research/10 section 2.1 steps 11-13; CP5).

    FUELED -> UPLOADED -> PROGRAM_BOUND -> AWAITING_WEATHER -> LAUNCHED -> IN_TRANSIT -> ARRIVED -> COMPLETE
                                                                                          `-> DEPLOYED -> OPERATING

launch_mission.advance delegates these states here. advance() is pure: it reads its inputs and returns Steps,
and the executor applies them. add_world() is the DB read side (called from executor.mission_world), and
apply_effect() the write side for the three CP5 steps (program_uploads, go_polls, the sweep thread).
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.daemon import go_poll, policy
from ground_segment.daemon.launch_mission import _clear_hold, _hold
from ground_segment.daemon.workflow import (Batch, Checkpoint, GoPollRow, Note, RecordUpload, RegisterShots,
                                            StartSweep)

log = logging.getLogger("daemon.launch_flight")

STATES = ("FUELED", "UPLOADED", "PROGRAM_BOUND", "AWAITING_WEATHER", "LAUNCHED", "IN_TRANSIT", "ARRIVED", "DEPLOYED")
EFFECTS = (RecordUpload, GoPollRow, StartSweep, RegisterShots)
FAILED_STATUSES = ("partial", "rejected", "failed")

UPLOAD_MAX_ATTEMPTS = 1      # compile error -> FAILED (should be impossible after G0)
BIND_MAX_ATTEMPTS = 2        # retry once -> FAILED
DEPLOY_MAX_ATTEMPTS = 2      # receipt not ok -> retry once -> FAILED
LAUNCH_MAX_FAILURES = 3      # a not-ok launch receipt re-polls under a new key, at most this many times
OPERATING_RISES = 3          # DEPLOYED -> OPERATING after the revenue counter rises on 3 consecutive pulses
REVENUE_COUNTER = {"compute_kit": "orbital_compute_revenue_usd"}     # any other payload: beamed_power_revenue_usd

# [CONFIRM] research/13 section 7.2 (ARRIVED): can deploy_kit, bind_site_autonomy and set_policy share one batch?
# If not, set this False: the same actions go as three ordered batches m:<id>:deploy:<n>, m:<id>:sitebind:<n>,
# m:<id>:enable:<n>, each sent after the previous one is confirmed.
DEPLOY_IN_ONE_BATCH = True


def _has_kit(params: dict) -> bool:
    return params.get("payload_kind") in ("compute_kit", "power_kit") and not params.get("kit_dropped")


# ---- reducer ---------------------------------------------------------------------------------

def advance(mission: dict, params: dict, world: dict, batches: dict, has_kit: bool) -> list:
    mid, state = mission["mission_id"], mission["state"]
    if state == "FUELED":
        return _fueled(mid, params, world, batches, has_kit)
    if state == "UPLOADED":
        return _uploaded(mid, params, world, batches)
    if state == "PROGRAM_BOUND":
        return [Checkpoint("AWAITING_WEATHER", "program_bound")]
    if state == "AWAITING_WEATHER":
        return _awaiting_weather(mid, params, world, batches, has_kit)
    if state == "LAUNCHED":
        return [Checkpoint("IN_TRANSIT", "launched", detail={"transit_id": params.get("transit_id")})]
    if state == "IN_TRANSIT":
        return _in_transit(params, world)
    if state == "ARRIVED":
        return _arrived(mid, params, world, batches, has_kit)
    if state == "DEPLOYED":
        return _deployed(params, world)
    return []


def _new_batch(mid: str, step: str, attempt: int, actions: list[dict], params: dict, world: dict,
               note: dict | None = None) -> list:
    """Evaluate the step against the policy engine, then write its batch (CP5 steps carry no spend of their own)."""
    key = f"m:{mid}:{step}:{attempt}"
    intent = {"kind": "batch", "step": step, "mission_id": mid, "idempotency_key": key, "actions": actions,
              "est_cost_usd": 0.0, "committed_usd": float(params.get("committed_usd") or 0.0),
              "max_spend_usd": params.get("max_spend_usd")}
    decision = policy.evaluate(intent, world)
    if not decision["allowed"]:
        return _hold(decision, key, params)
    return _clear_hold(params) + [Batch(key, step, attempt, actions, 0.0), Note({f"{step}_attempt": attempt, **(note or {})})]


def _batch_flow(mid: str, step: str, params: dict, world: dict, batches: dict, make_actions, *, max_attempts: int,
                ok_to: str | None, ok_trigger: str) -> list:
    """One mission step's batch: write it, then wait for its receipts; retry up to max_attempts, then FAILED."""
    attempt = int(params.get(f"{step}_attempt") or 1)
    key = f"m:{mid}:{step}:{attempt}"
    b = batches.get(key)
    if b is None:
        return _new_batch(mid, step, attempt, make_actions(), params, world)
    status = b["status"]
    if status == "confirmed":
        return [Checkpoint(ok_to, ok_trigger, evidence_ref=b["evidence_ref"], idempotency_key=key)] if ok_to else []
    if status in FAILED_STATUSES:
        if attempt >= max_attempts:
            return [Note({"last_error": f"{key} {status} after {attempt} attempt(s)"}),
                    Checkpoint("FAILED", f"{step}_{status}", evidence_ref=b["evidence_ref"], idempotency_key=key)]
        return [Note({f"{step}_attempt": attempt + 1, "last_error": f"{key} {status}"})]
    return []        # pending / blocked / sent / queued / deduplicated / unconfirmed: wait for evidence


def _vehicle(params: dict, world: dict) -> str | None:
    return params.get("vehicle_assembly_id") or world.get("vehicle_assembly_id")


# FUELED: upload the flight program (and the kit's site program), skipping hashes already in program_uploads

def _fueled(mid, params, world, batches, has_kit) -> list:
    attempt = int(params.get("upload_attempt") or 1)
    key = f"m:{mid}:upload:{attempt}"
    if key in batches:
        return _upload_outcome(key, attempt, batches[key], params)
    # FUELED guard: R12 calibration locked; R13 programs released (flight, and the kit's site program)
    decision = policy.evaluate({"kind": "batch", "step": "upload", "mission_id": mid, "actions": []}, world)
    if not decision["allowed"]:
        return _hold(decision, f"mission:{mid}:upload", params)
    flight, site = world.get("flight_program"), world.get("site_program") if has_kit else None
    if flight is None:
        return _hold({"allowed": False, "rule_id": "guard:program",
                      "detail": {"reason": "no released flight program for this destination"}},
                     f"mission:{mid}:upload", params)
    if has_kit and site is None:
        return _hold({"allowed": False, "rule_id": "guard:site_program",
                      "detail": {"reason": "no released site program for the kit"}}, f"mission:{mid}:upload", params)
    uploads = world.get("uploads") or {}
    choice = {"flight_program_hash": flight["program_hash"], "flight_phase": flight["phase"] or "ascent",
              "site_program_hash": site["program_hash"] if site else None}
    actions = []
    if flight["program_hash"] not in uploads:
        actions.append({"kind": "upload_flight_software", "name": flight["name"], "phase": choice["flight_phase"],
                        "source": flight["source_text"]})
    if site is not None and site["program_hash"] not in uploads:
        actions.append({"kind": "upload_site_autonomy", "name": site["name"], "source": site["source_text"]})
    if not actions:
        prev = uploads[flight["program_hash"]]
        return _clear_hold(params) + [Note(choice), Checkpoint(
            "UPLOADED", "already_uploaded", evidence_ref=prev["receipt_ref"],
            detail={"program_ids": {h: u["program_id"] for h, u in uploads.items()}})]
    return _new_batch(mid, "upload", attempt, actions, params, world, note=choice)


def _upload_outcome(key: str, attempt: int, b: dict, params: dict) -> list:
    status = b["status"]
    if status in FAILED_STATUSES:
        return [Note({"last_error": f"{key} {status}: upload failed (compile error?)"}),
                Checkpoint("FAILED", f"upload_{status}", evidence_ref=b["evidence_ref"], idempotency_key=key)]
    if status != "confirmed":
        return []
    records, ids = [], {}
    for a in b["actions"]:
        if a["kind"] == "upload_flight_software":
            h, kind, phase = params.get("flight_program_hash"), "flight", params.get("flight_phase") or "ascent"
        elif a["kind"] == "upload_site_autonomy":
            h, kind, phase = params.get("site_program_hash"), "site", None
        else:
            continue
        if not h or not a["created_id"]:
            return [Note({"last_error": f"{key} confirmed without a program id for {a['kind']}"}),
                    Checkpoint("FAILED", "upload_no_program_id", evidence_ref=b["evidence_ref"], idempotency_key=key)]
        records.append(RecordUpload(h, a["created_id"], kind, phase,
                                    f"receipt:{a['receipt_epoch']}:{a['receipt_seq']}"))
        ids[h] = a["created_id"]
    return records + [Checkpoint("UPLOADED", "upload_receipts", evidence_ref=b["evidence_ref"], idempotency_key=key,
                                 detail={"program_ids": ids})]


# UPLOADED: bind the flight program to the vehicle

def _uploaded(mid, params, world, batches) -> list:
    up = (world.get("uploads") or {}).get(params.get("flight_program_hash"))
    vehicle = _vehicle(params, world)
    attempt = int(params.get("bind_attempt") or 1)
    if f"m:{mid}:bind:{attempt}" not in batches:
        if up is None:
            return _hold({"allowed": False, "rule_id": "guard:upload",
                          "detail": {"reason": "no program_uploads row for the flight program"}},
                         f"mission:{mid}:bind", params)
        if not vehicle:
            return _hold({"allowed": False, "rule_id": "guard:vehicle", "detail": {"reason": "no vehicle to bind"}},
                         f"mission:{mid}:bind", params)
    return _batch_flow(mid, "bind", params, world, batches,
                       lambda: [{"kind": "bind_flight_software", "assembly_id": vehicle,
                                 "phase": up["phase"] or "ascent", "program_id": up["program_id"]}],
                       max_attempts=BIND_MAX_ATTEMPTS, ok_to="PROGRAM_BOUND", ok_trigger="bind_receipt")


# AWAITING_WEATHER: the GO poll, the live-shear sweep, then the launch batch

def _launch_action(params, world, flight, has_kit) -> dict:
    env = (flight or {}).get("envelope") or {}
    az = env.get("launch_azimuth_deg", params.get("launch_azimuth_deg"))
    a = {"kind": "launch_transit", "assembly_id": _vehicle(params, world),
         "destination_node": params.get("destination_node"), "launch_azimuth_deg": float(az)}
    if has_kit:
        a["kits"] = [params["kit_label"]]
        if float(params.get("repair_parts_t") or 0.0) > 0:
            a["cargo"] = {"structural_parts": float(params["repair_parts_t"])}
    return a


def _payload_mass_t(params, flight, has_kit) -> float:
    if not has_kit:
        return 0.0
    parts = float(params.get("repair_parts_t") or 0.0)
    if params.get("payload_mass_t") is not None:
        return float(params["payload_mass_t"]) + parts
    # [CONFIRM] the kit's mass: the flight program is qualified at the envelope maximum, which the kit
    # readiness decision sets to the kit mass (research/15 section 6.1: run the first G3 stand at kit mass).
    return float(((flight or {}).get("envelope") or {}).get("payload_mass_t_max") or 0.0) + parts


def _sweep_kwargs(params, flight, go, action, has_kit) -> dict:
    return {"program_hash": flight["program_hash"], "params": flight.get("params") or {},
            "source_text": flight.get("source_text"), "destination_node": action["destination_node"],
            "spaceport_id": params.get("spaceport_id"), "launch_azimuth_deg": action["launch_azimuth_deg"],
            "payload_mass_t": _payload_mass_t(params, flight, has_kit),
            "wind_shear_ms": (go.get("weather") or {}).get("wind_shear_ms"), "spaceport": go.get("spaceport"),
            "db_url": None}


def _awaiting_weather(mid, params, world, batches, has_kit) -> list:
    n = int(params.get("launch_attempt") or 1)
    key = f"m:{mid}:launch:{n}"
    if key in batches:            # the launch is committed: wait for its receipt, never re-poll
        return _launch_outcome(mid, key, n, batches[key], params)

    go = world.get("go") or {}
    flight = world.get("flight_program")
    tick = world.get("tick")
    shear = (go.get("weather") or {}).get("wind_shear_ms")
    live, shots = go.get("live"), go.get("shots")
    steps: list = []

    # Registered shots are kept the moment they exist (they name this launch key; a restart must not lose them).
    if shots and shots.get("state") in ("done", "error") and params.get("live_shots") != shots:
        steps.append(Note({"live_shots": shots}))
    # A finished sweep is kept while it stands for this launch, and re-run once it is stale.
    if live and live.get("state") == "done":
        if live.get("done_tick") is None:
            live = {**live, "done_tick": tick}
        stale = go_poll.sweep_stale(live, shear, tick, (go.get("calibration") or {}).get("calibration_id"))
        if stale:
            if (shots or {}).get("prediction_ids"):
                # its shots are registered against this key: the next sweep's shots need a new launch key
                # (the unused ones void, research/13 section 10.4)
                n += 1
                key = f"m:{mid}:launch:{n}"
            log.info("go_sweep_stale mission=%s run=%s reason=%s", mid, live.get("run_id"), stale)
            steps.append(Note({"launch_attempt": n, "live_sweep": None, "live_shots": None}))
            live = shots = None
        elif params.get("live_sweep") != live:
            steps.append(Note({"live_sweep": live}))
    subject = f"batch:{key}"
    if shots and shots.get("subject_ref") != subject:
        shots = None

    action = _launch_action(params, world, flight, has_kit)
    # The sweep starts as soon as the mission waits for weather (research/10 section 2.1 step 12), off the loop thread
    state = (live or {}).get("state")
    retry = state == "error" and tick is not None and tick - int(live.get("tick") or 0) >= go_poll.SWEEP_RETRY_TICKS
    if (state is None or retry) and go_poll.g2_passed(go) and flight is not None and shear is not None \
            and action["assembly_id"]:
        steps.append(StartSweep(_sweep_kwargs(params, flight, go, action, has_kit)))
        live, state = {"state": "running", "tick": tick, "wind_shear_ms": shear}, "running"

    intent = {"kind": "batch", "step": "launch", "mission_id": mid, "idempotency_key": key, "actions": [action],
              "est_cost_usd": go_poll.LAUNCH_EST_COST_USD, "committed_usd": float(params.get("committed_usd") or 0.0),
              "max_spend_usd": params.get("max_spend_usd")}
    votes = go_poll.stations(go, world, intent, live, params)
    others_go = all(v["vote"] == "go" for v in votes if v["station"] != "sweep")
    policy_vote = next(v for v in votes if v["station"] == "policy")
    if policy_vote["vote"] == "no_go":
        steps += _hold({"allowed": False, "rule_id": policy_vote["ref"], "detail": policy_vote["detail"]}, key, params)
    else:
        steps += _clear_hold(params)

    if others_go and state == "running":
        return steps              # only the sweep is outstanding: the decision is pending, so no go_polls row yet
    if others_go and go_poll.sweep_passed(live):
        # GO: (2) register the flight shots off the loop thread, then (3) the go_polls row with their ids,
        # then (4) the launch batch, in that order and in one transaction.
        sstate = (shots or {}).get("state")
        if sstate is None:
            return steps + [RegisterShots(subject, live["run_id"])]
        if sstate == "running":
            return steps
        preds = list(shots.get("prediction_ids") or [])
        err = shots.get("registration_error") or shots.get("error")
        if err:
            next(v for v in votes if v["station"] == "sweep")["detail"]["registration_error"] = err
        return steps + [GoPollRow("go", votes, preds, go_poll.clearance_of(go), shear),
                        Batch(key, "launch", n, [action], 0.0), Note({"launch_attempt": n})]

    decision = go_poll.decide(votes)
    last = go.get("last_poll")
    if last is None or last["decision"] != decision:
        steps.append(GoPollRow(decision, votes, [], go_poll.clearance_of(go), shear))
    elif tick is not None and tick - int(last["tick"]) > go_poll.LONG_HOLD_TICKS:
        # TODO(S1/S3): the Strategist event for a hold or scrub > 60 ticks is a spawner rule (the daemon never inserts
        # agent_tasks): agents/spawner.py already fires strat:ev:scrub:<tick//60> from telemetry. For other holds the
        # daemon's signal is this mission's last_error plus the unchanged go_polls row; a strat:ev:blocked:<mission_id>
        # spawner rule can key off either.
        msg = f"GO poll {decision} for > {go_poll.LONG_HOLD_TICKS} ticks (since tick {last['tick']}, {last['poll_id']})"
        if params.get("last_error") != msg:
            steps.append(Note({"last_error": msg}))
    return steps


# Live receipt 10:5022 (tick 4492): created_id "trn-42762" for an orbit-achieved launch; the fixtures used "tr-".
TRANSIT_PREFIXES = ("tr-", "trn-")


def _launch_outcome(mid, key, n, b, params) -> list:
    status = b["status"]
    if status == "confirmed":
        act = next((a for a in b["actions"] if a["kind"] == "launch_transit"), None)
        transit = (act or {}).get("created_id") or ""
        if transit.startswith(TRANSIT_PREFIXES):
            return [Note({"transit_id": transit}),
                    Checkpoint("LAUNCHED", "launch_receipt", evidence_ref=b["evidence_ref"], idempotency_key=key,
                               detail={"transit_id": transit})]
        msg = f"{key} confirmed without a transit created_id (tr-/trn-)"
        return [Note({"last_error": msg})] if params.get("last_error") != msg else []
    if status == "partial":           # the server refused the launch (receipt not ok): re-poll under a new key
        failures = int(params.get("launch_failures") or 0) + 1
        if failures >= LAUNCH_MAX_FAILURES:
            return [Note({"launch_failures": failures, "last_error": f"{key} not ok ({failures} launch failures)"}),
                    Checkpoint("FAILED", "launch_partial", evidence_ref=b["evidence_ref"], idempotency_key=key)]
        return [Note({"launch_failures": failures, "launch_attempt": n + 1, "live_shots": None,
                      "last_error": f"{key} not ok: re-polling"})]
    if status in ("rejected", "failed"):  # 400 / 401: a payload or auth bug, never resent verbatim
        return [Note({"last_error": f"{key} {status}"}),
                Checkpoint("FAILED", f"launch_{status}", evidence_ref=b["evidence_ref"], idempotency_key=key)]
    return []


# IN_TRANSIT -> ARRIVED / FAILED on this launch's flight_playback

def _in_transit(params, world) -> list:
    f = world.get("flight_log")
    if f is None:
        return []
    ref = f"flight:{f['flight_id']}"
    detail = {"outcome": f["outcome"], "diagnostic": (f.get("diagnostic") or "")[:200],
              "apoapsis_m": f.get("achieved_apoapsis_m"), "periapsis_m": f.get("achieved_periapsis_m")}
    if f["outcome"] == "success":
        return [Note({"flight_ref": ref}), Checkpoint("ARRIVED", "flight_playback", evidence_ref=ref, detail=detail)]
    # FAILED: the spawner's fe:flight:<flight_id> rule picks it up; R13 blocks a relaunch until a newer program releases
    return [Note({"flight_ref": ref, "last_error": f"flight {f['flight_id']} {f['outcome']}: {detail['diagnostic']}"}),
            Checkpoint("FAILED", f"flight_{f['outcome']}", evidence_ref=ref, detail=detail)]


# ARRIVED -> COMPLETE (no payload) / DEPLOYED (kit)

def deploy_stages(label: str, program_id: str, duty_cycle: float) -> list[tuple[str, list[dict]]]:
    deploy = {"kind": "deploy_kit", "kit_id": label, "label": label}
    bind = {"kind": "bind_site_autonomy", "assembly_id": label, "program_id": program_id}
    enable = {"kind": "set_policy", "assembly_id": label, "duty_cycle": duty_cycle, "enabled": True}
    if DEPLOY_IN_ONE_BATCH:
        return [("deploy", [deploy, bind, enable])]
    return [("deploy", [deploy]), ("sitebind", [bind]), ("enable", [enable])]


def _start_duty(site: dict | None) -> float:
    """set_policy's duty_cycle on arrival: "the site program's start value" (research/13 section 7.2), which S5 puts in
    the site envelope as duty_cycle_start (flight_sw/site_fdir.envelope.json); else the official FDIR governor's own
    start, min(1.0, duty_max) (flight_sw/site_fdir.py SITE_PARAMS); else 1.0."""
    env, p = (site or {}).get("envelope") or {}, (site or {}).get("params") or {}
    v = env.get("duty_cycle_start", p.get("duty_max", 1.0))
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return 1.0


def _arrived(mid, params, world, batches, has_kit) -> list:
    if not has_kit:
        return [Checkpoint("COMPLETE", "no_payload", evidence_ref=params.get("flight_ref"))]
    label = params["kit_label"]
    up = (world.get("uploads") or {}).get(params.get("site_program_hash"))
    if up is None:
        return _hold({"allowed": False, "rule_id": "guard:upload",
                      "detail": {"reason": "no edge-* program id for the kit's site program"}},
                     f"mission:{mid}:deploy", params)
    last = None
    for step, actions in deploy_stages(label, up["program_id"], _start_duty(world.get("site_program"))):
        attempt = int(params.get(f"{step}_attempt") or 1)
        key = f"m:{mid}:{step}:{attempt}"
        b = batches.get(key)
        if b is not None and b["status"] == "confirmed":
            last = (key, b)
            continue
        return _batch_flow(mid, step, params, world, batches, lambda a=actions: a, max_attempts=DEPLOY_MAX_ATTEMPTS,
                           ok_to=None, ok_trigger="deploy_receipts")
    key, b = last
    # TODO(S1, after first-flight integration): start asset_care AC-<assembly_id> here (research/13 section 7.3);
    # its reducer, and "no rise in 30 ticks -> DEGRADED", are not built yet.
    return [Checkpoint("DEPLOYED", "deploy_receipts", evidence_ref=b["evidence_ref"], idempotency_key=key,
                       detail={"assembly_id": label})]


def _deployed(params, world) -> list:
    # A kit that dies before OPERATING (health <= 0.05 or not alive, research/13 section 7.3's loss rule) ends the
    # launch; otherwise the mission stays DEPLOYED forever and holds every later launch as vehicle_busy.
    lost = world.get("kit_lost")
    if lost:
        ref = params.get("flight_ref")
        return [Note({"last_error": f"kit {lost.get('assembly_id')} lost at tick {lost.get('tick')} "
                                    f"(health {lost.get('health')}, bus {lost.get('bus_temp_k')} K)"}),
                Checkpoint("FAILED", "kit_lost", evidence_ref=ref, detail=dict(lost))]
    rows = [r for r in (world.get("revenue") or []) if r["value"] is not None][-(OPERATING_RISES + 1):]
    if world.get("kit_unverified"):
        return []
    if len(rows) == OPERATING_RISES + 1 and all(
            b["tick"] == a["tick"] + 1 and b["value"] > a["value"] for a, b in zip(rows, rows[1:])):
        return [Checkpoint("OPERATING", "revenue_rising", evidence_ref=rows[-1]["ref"],
                           detail={"counter": world.get("revenue_counter"), "values": [r["value"] for r in rows],
                                   "flight_ref": params.get("flight_ref"), "assembly_id": params.get("kit_label")})]
    return []


# ---- reads (executor.mission_world calls this) ------------------------------------------------

def _program_row(r) -> dict:
    d = dict(r)
    for k, default in (("params_json", {}), ("envelope_json", {})):
        try:
            d[k[:-5]] = json.loads(d.pop(k) or "{}")
        except ValueError:
            d[k[:-5]] = default
    return d


_PROGRAM_COLS = "program_hash, mode, phase, name, source_text, params_json, envelope_json, status, created_ms"


def _program(conn: Connection, h: str | None) -> dict | None:
    if not h:
        return None
    r = conn.execute(text(f"SELECT {_PROGRAM_COLS} FROM programs WHERE program_hash = :h"), {"h": h}).mappings().first()
    return _program_row(r) if r else None


def _released(conn: Connection, mode: str, params: dict) -> dict | None:
    """The newest released program that fits the mission (the same fit as executor.mission_world)."""
    rows = conn.execute(text(f"""SELECT {_PROGRAM_COLS} FROM programs WHERE mode = :m AND status = 'released'
                                 ORDER BY created_ms DESC, program_hash"""), {"m": mode}).mappings().all()
    for r in rows:
        p = _program_row(r)
        env = p["envelope"]
        if mode == "flight":
            dest, bp = env.get("destination_node"), env.get("blueprint_id")
            if dest in (None, params.get("destination_node")) and \
                    (bp is None or params.get("vehicle_blueprint_id") in (None, bp)):
                return p
        elif (env.get("destination_node") in (None, params.get("destination_node"))
              and (env.get("blueprint_id") == params.get("kit_blueprint_id")
                   or (not env.get("blueprint_id") and params.get("payload_kind") != "power_kit"))):
            return p
    return None


def _uploads(conn: Connection, hashes: list[str]) -> dict:
    out = {}
    for h in hashes:
        r = conn.execute(text("SELECT program_hash, program_id, upload_kind, phase, receipt_ref FROM program_uploads "
                              "WHERE program_hash = :h"), {"h": h}).mappings().first()
        if r:
            out[h] = dict(r)
    return out


def add_world(conn: Connection, mission: dict, params: dict, w: dict) -> None:
    """The facts the CP5 states read. DB reads only (plus the sweep runner's in-memory status)."""
    state = mission.get("state")
    if mission.get("workflow") != "launch_mission" or state not in STATES:
        return
    mid = mission["mission_id"]
    has_kit = _has_kit(params)
    flight = None
    if state in ("FUELED", "UPLOADED", "AWAITING_WEATHER", "ARRIVED"):
        flight = _program(conn, params.get("flight_program_hash")) or _released(conn, "flight", params)
        site = (_program(conn, params.get("site_program_hash")) or _released(conn, "site", params)) if has_kit else None
        w["flight_program"], w["site_program"] = flight, site
        w["uploads"] = _uploads(conn, [p["program_hash"] for p in (flight, site) if p])
    if state == "AWAITING_WEATHER":
        subject = f"batch:m:{mid}:launch:{int(params.get('launch_attempt') or 1)}"
        go = go_poll.load_facts(conn, mission, params, flight)
        go["live"] = params.get("live_sweep") or go_poll.runner().status(mid, "sweep")
        kept = params.get("live_shots")
        go["shots"] = kept if kept and kept.get("subject_ref") == subject else \
            go_poll.runner().status(mid, "shots", subject)
        w["go"] = go
    if state == "IN_TRANSIT":
        key = f"m:{mid}:launch:{int(params.get('launch_attempt') or 1)}"
        sent = conn.execute(text("SELECT sent_tick FROM batches WHERE batch_id = :b"), {"b": key}).scalar()
        vehicle = params.get("vehicle_assembly_id")
        w["flight_log"] = None
        if sent is not None and vehicle:
            # the first playback of this vehicle at or after the launch batch was sent (the grader uses the same)
            f = conn.execute(text("""SELECT * FROM flight_logs WHERE assembly_id = :a AND tick >= :t
                                     ORDER BY tick, flight_id LIMIT 1"""), {"a": vehicle, "t": int(sent)}).mappings().first()
            w["flight_log"] = dict(f) if f else None
    if state == "DEPLOYED":
        col = REVENUE_COUNTER.get(params.get("payload_kind"), "beamed_power_revenue_usd")
        rows = conn.execute(text(f"""SELECT stream_epoch, seq, tick, {col} AS value FROM telemetry WHERE tick > :t
                                     ORDER BY stream_epoch DESC, tick DESC LIMIT :n"""),
                            {"t": int(mission["state_since_tick"]), "n": OPERATING_RISES + 1}).mappings().all()
        # A company-wide rise alone cannot identify which asset earned it.
        asset = conn.execute(text("""SELECT tick, alive, node_id, has_fault, health, bus_temp_k, assembly_id
            FROM assembly_telemetry
            WHERE (label=:label OR assembly_id=:label) AND tick > :start ORDER BY tick DESC LIMIT 1"""),
            {"label": params.get("kit_label"), "start": mission["state_since_tick"]}).first()
        w["kit_unverified"] = (not asset or asset.alive == 0 or asset.has_fault or
                               asset.node_id != params.get("destination_node") or
                               asset.health is not None and asset.health <= 0.05 or
                               w["tick"] - asset.tick > 1)
        w["kit_lost"] = ({"tick": int(asset.tick), "health": asset.health, "bus_temp_k": asset.bus_temp_k,
                          "assembly_id": asset.assembly_id}
                         if asset and (asset.alive == 0 or asset.health is not None and asset.health <= 0.05) else None)
        w["revenue_counter"] = col
        w["revenue"] = [{"tick": int(r["tick"]), "value": None if r["value"] is None else float(r["value"]),
                         "ref": f"packet:{r['stream_epoch']}:{r['seq']}"} for r in reversed(rows)]


# ---- writes (executor.apply calls this for the three CP5 steps) --------------------------------

def apply_effect(conn: Connection, mission: dict, step, tick: int) -> None:
    mid = mission["mission_id"]
    if isinstance(step, RecordUpload):
        conn.execute(text("""
            INSERT INTO program_uploads (program_hash, program_id, upload_kind, phase, receipt_ref, uploaded_tick)
            VALUES (:h, :p, :k, :ph, :r, :t) ON CONFLICT (program_hash) DO NOTHING"""),
            {"h": step.program_hash, "p": step.program_id, "k": step.upload_kind, "ph": step.phase,
             "r": step.receipt_ref, "t": tick})
        log.info("program_uploaded mission=%s hash=%s id=%s", mid, step.program_hash, step.program_id)
    elif isinstance(step, GoPollRow):
        go_poll.insert_poll(conn, mid, tick, step)
    elif isinstance(step, StartSweep):
        go_poll.runner().submit(mid, "sweep", tick, go_poll.run_sweep_job, step.kwargs)
    elif isinstance(step, RegisterShots):
        go_poll.runner().submit(mid, "shots", tick, go_poll.register_shots_job,
                                {"run_id": step.run_id, "subject_ref": step.subject_ref, "db_url": None})
