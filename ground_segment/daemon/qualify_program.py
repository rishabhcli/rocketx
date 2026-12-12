"""qualify_program reducer (research/13 section 7.1; research/10 section 2.1 step 8; CP4).

The pipeline (twin, S2) writes programs, qual_results and twin_calibrations; this mission mirrors its gates
and runs the paid stand step (REVIEW_OK), which only the daemon may call.

DRAFT -G0-> LINT_OK -G1-> TWIN_OK -G2-> SWEEP_OK -G2R-> REVIEW_OK -stands-> HITL_OK -> RELEASED
                                                                                   \\-> CALIBRATION_PENDING -> RELEASED
Any failing gate -> REJECTED.

SWEEP_OK moves on the review itself (a 'review' wf_signals row, dedupe_key = the review id; a reject of a patch the
router parked -> PARKED) or on the pipeline's G2R mirror of it, whichever comes first. At REVIEW_OK the pipeline's
G3 row for each finished stand run (run_ref = SR-n) is the verdict, the same rows the GO poll's stand station reads;
the daemon's own read of the response only decides whether to spend on the next run before that row exists.
"""
from __future__ import annotations

import json

from ground_segment.daemon import policy
from ground_segment.daemon.stands import FEE_USD, outcome_passed
from ground_segment.daemon.workflow import Block, Checkpoint, ConsumeSignal, Note, StandRequest

GATE_STEPS = (("DRAFT", "G0", "LINT_OK"), ("LINT_OK", "G1", "TWIN_OK"), ("TWIN_OK", "G2", "SWEEP_OK"),
              ("SWEEP_OK", "G2R", "REVIEW_OK"))
FLIGHT_RUNS = ("nominal", "seed1", "seed2", "seed3")
SITE_SCENARIOS = ("high_heat", "cme_storm", "kessler_debris", "orbital_conjunction")
RESUBMIT_503_AFTER = 10
TRANSPORT_RETRY_AFTER = 10


def required_runs(program: dict) -> list[str]:
    if program["mode"] == "flight":
        return list(FLIGHT_RUNS)
    runs = list(SITE_SCENARIOS)
    # [CONFIRM] research/13 7.1 adds cryo_boiloff "if the asset has tanks"; no contract field says so yet, and the
    # Tier 1 compute kit has none, so has_tanks is a placeholder until the envelope carries it.
    if program["envelope"].get("has_tanks"):
        runs.append("cryo_boiloff")
    return runs


def stand_body(program: dict, label: str, wind_shear_ms: float | None = None) -> tuple[str, dict]:
    """(kind, request body) for one stand run (research/13 sections 5.4, 7.1). The nominal run leaves wind_shear_ms to
    the server (live); seeded runs send it explicitly. The program goes inline as `script`: it is not uploaded
    before RELEASED (upload happens in launch_mission). [CONFIRM] the field for an uploaded program_id."""
    env = program["envelope"]
    if program["mode"] == "flight":
        body = {"blueprint_id": env.get("blueprint_id"), "phase": program["phase"],
                "spaceport_id": env.get("spaceport_id"), "launch_azimuth_deg": float(env.get("launch_azimuth_deg")),
                "payload_mass_t": float(env.get("payload_mass_t_max") or 0.0), "script": program["source_text"]}
        if label != "nominal":
            body["dispersion_seed"] = int(label.removeprefix("seed"))
            if wind_shear_ms is not None:
                body["wind_shear_ms"] = float(wind_shear_ms)
        return "flight", body
    return "autonomy", {"code": program["source_text"], "scenario": label, "ticks": 72, "seed": 42}


def _hold(rule: str, reason: str, ref: str, params: dict) -> list:
    if params.get("held_by") == rule and params.get("last_error") == reason:
        return []
    return [Block({"allowed": False, "rule_id": rule, "detail": {"rule_id": rule, "reason": reason}}, ref),
            Note({"held_by": rule, "last_error": reason})]


def _stand_steps(mid: str, program: dict, world: dict, params: dict, tick: int) -> list:
    """Advance REVIEW_OK: request the next stand run, or decide HITL_OK / REJECTED from finished runs."""
    by_label: dict[str, list[dict]] = {}
    for r in world.get("stands", []):
        by_label.setdefault(r["label"], []).append(r)
    runs = required_runs(program)
    for label in runs:
        rows = by_label.get(label, [])
        last = rows[-1] if rows else None
        if last and last["status"] == "done":
            g3 = world.get("g3", {}).get(last["stand_run_id"])
            if g3 is not None and not g3["passed"]:
                return [Note({"last_error": f"stand {label} failed G3 (qual:{g3['qual_id']})"}),
                        Checkpoint("REJECTED", "G3_fail", evidence_ref=f"qual:{g3['qual_id']}",
                                   detail={"label": label, "stand_run_id": last["stand_run_id"]})]
            if g3 is None and not outcome_passed(last["kind"], last):
                return []          # looks failed or unreadable: spend nothing more until the pipeline's G3 row
            continue
        if last and last["status"] == "submitted":
            return []                                     # the call is in flight
        if last and last["status"] == "not_run":
            resp = last.get("response") or {}
            if resp.get("blocked") == "R0-dry" and not world.get("dispatch_enabled"):
                return _hold("R0-dry", "dispatch off: stand runs wait for DISPATCH_ENABLED=1", f"mission:{mid}", params)
            if last.get("http_status") == 402:
                return _hold("stand:402", "cash below the stand fee: a human must look", f"mission:{mid}", params)
            if last.get("http_status") == 429:
                wait = int(resp.get("retry_after_ticks") or 1)
                if tick < last["created_tick"] + wait:
                    return []
            if last.get("http_status") == 503:
                if sum(1 for r in rows if r.get("http_status") == 503) >= 2:
                    return _hold("stand:503", f"{label}: two 503s, a human must look", f"mission:{mid}", params)
                if tick < last["created_tick"] + RESUBMIT_503_AFTER:
                    return []
            if last.get("http_status") not in (None, 429, 503):
                # 401, 404, 409, ...: nothing ran, but the same request would get the same answer every tick
                return _hold("stand:http", f"{label}: stand answered HTTP {last['http_status']}, a human must look",
                             f"mission:{mid}", params)
        if last and last["status"] == "transport_unknown":
            if sum(1 for r in rows if r["status"] == "transport_unknown") >= 2:
                return _hold("stand:transport", f"{label}: second unknown result, a human must look",
                             f"mission:{mid}", params)
            if tick < last["created_tick"] + TRANSPORT_RETRY_AFTER:
                return []
        # request this run (one per tick per mission keeps us under the stand semaphore and quota)
        shear_note = {}
        shear = params.get("seeded_wind_shear_ms")
        if program["mode"] == "flight" and label != "nominal" and shear is None:
            shear, source = world.get("sweep_wind_shear_ms"), "g2_sweep"
            if shear is None:
                shear, source = world.get("live_wind_shear_ms"), "live"
            if shear is None:
                return _hold("guard:wind_shear", "no wind shear known for the seeded stand runs", f"mission:{mid}", params)
            shear_note = {"seeded_wind_shear_ms": shear, "seeded_wind_shear_source": source}
        kind, body = stand_body(program, label, shear)
        intent = {"kind": "stand_run", "step": "stand", "mission_id": mid, "est_cost_usd": FEE_USD[kind],
                  "stand_fee_usd": FEE_USD[kind]}
        decision = policy.evaluate(intent, world)
        if not decision["allowed"]:
            if params.get("held_by") == decision["rule_id"]:
                return []
            return [Block(decision, f"mission:{mid}:stand:{label}"),
                    Note({"held_by": decision["rule_id"], "last_error": f"held by {decision['rule_id']}"})]
        clear = [Note({"held_by": None, "last_error": None})] if params.get("held_by") else []
        note = [Note(shear_note)] if shear_note else []
        return clear + note + [StandRequest(kind=kind, label=label, body=body, program_hash=program["program_hash"])]
    g3s = [world.get("g3", {}).get(by_label[label][-1]["stand_run_id"]) for label in runs]
    if any(g is None for g in g3s):
        return []                  # every run is done; HITL_OK waits for the pipeline's G3 row of each one
    return [Checkpoint("HITL_OK", "G3_pass", evidence_ref=f"qual:{g3s[-1]['qual_id']}",
                       detail={"runs": runs, "g3": [g["qual_id"] for g in g3s]})]


def advance(mission: dict, params: dict, world: dict, batches: dict, signals: list[dict]) -> list:
    mid, state = mission["mission_id"], mission["state"]
    program = world.get("program")
    if program is None:
        return _hold("guard:program", "programs row missing", f"mission:{mid}", params)
    qual = world.get("qual", {})          # gate -> newest 'done' row
    tick = int(world.get("tick", mission.get("state_since_tick") or 0))

    if state == "SWEEP_OK":
        for s in signals:
            if s["signal_name"] != "review":
                continue
            try:
                p = json.loads(s["payload_json"] or "{}")
            except ValueError:
                p = {}
            to = "REVIEW_OK" if p.get("decision") == "approve" else ("PARKED" if p.get("parked") else "REJECTED")
            trigger = "review_approve" if to == "REVIEW_OK" else "review_reject"
            return [Checkpoint(to, trigger, evidence_ref=p.get("review_id"), detail=p), ConsumeSignal(s["signal_id"])]

    for frm, gate, to in GATE_STEPS:
        if state == frm:
            row = qual.get(gate)
            if row is None:
                return []
            ref = f"qual:{row['qual_id']}"
            if row["passed"]:
                return [Checkpoint(to, f"{gate}_pass", evidence_ref=ref)]
            return [Checkpoint("REJECTED", f"{gate}_fail", evidence_ref=ref)]

    if state == "REVIEW_OK":
        return _stand_steps(mid, program, world, params, tick)

    if state == "HITL_OK":
        if program["mode"] == "site":
            return [Checkpoint("RELEASED", "site_stands_passed")]
        cal = world.get("locked_calibration")
        if cal:
            return [Checkpoint("RELEASED", "calibration_locked", evidence_ref=f"cal:{cal['calibration_id']}")]
        return [Checkpoint("CALIBRATION_PENDING", "no_locked_calibration")]

    if state == "CALIBRATION_PENDING":
        cal = world.get("locked_calibration")
        if not cal:
            return []
        after = [qual.get(f"{g}_after_lock") for g in ("G1", "G2")]
        if any(r is None for r in after):
            return []
        if all(r["passed"] for r in after):
            return [Checkpoint("RELEASED", "recalibrated_g1_g2_pass", evidence_ref=f"qual:{after[1]['qual_id']}")]
        bad = next(r for r in after if not r["passed"])
        return [Checkpoint("REJECTED", "recalibrated_fail", evidence_ref=f"qual:{bad['qual_id']}")]
    return []


def parse_stand_rows(rows) -> list[dict]:
    out = []
    for r in rows:
        r = dict(r)
        try:
            r["label"] = json.loads(r["request_json"]).get("label")
        except ValueError:
            r["label"] = None
        try:
            r["response"] = json.loads(r["response_json"]) if r.get("response_json") else {}
        except ValueError:
            r["response"] = {}
        out.append(r)
    return out
