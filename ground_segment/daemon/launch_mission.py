"""launch_mission reducer (research/13 section 7.2).

PLANNED -> BUILT -> FUELED -> UPLOADED -> PROGRAM_BOUND -> AWAITING_WEATHER -> LAUNCHED -> IN_TRANSIT.
advance() reads only its inputs and returns Steps; the executor applies them. FUELED holds on R12/R13
until the calibration is locked and the programs are released. IN_TRANSIT onward (flight_playback,
deploy, asset_care) is not here yet.
"""
from __future__ import annotations

from ground_segment.daemon import policy
from ground_segment.daemon.workflow import Batch, Block, Checkpoint, ConsumeSignal, GoPoll, Note, RecordUpload

MAX_ATTEMPTS = 3
BIND_MAX_ATTEMPTS = 2          # "retry once" (section 7.2)
STATIONS = ("lint", "twin", "sweep", "reviewer", "stand", "calibration", "weather", "policy", "budget")
# Starter lifter (research/13 section 5.4 rows 1-3): buy, then load slightly less than bought.
STARTER_BUY_T = {"lox": 415.0, "lch4": 91.0, "lh2": 16.0}
STARTER_LOAD_T = {"lox": 414.1, "lch4": 90.2, "lh2": 15.8}
# Used for R4/R5 only while no mid price is known. Conservative on purpose ([CONFIRM] from the catalog/macro).
FALLBACK_FUEL_USD = 300000.0


def _fuel_cost(buys: dict, world: dict) -> tuple[float, str]:
    prices = world.get("mid_price_usd_per_t") or {}
    if all(c in prices for c in buys):
        return sum(t * float(prices[c]) * policy.BUY_SPREAD for c, t in buys.items()), "mid_price"
    return FALLBACK_FUEL_USD, "fallback"


def _hold(decision: dict, ref: str, params: dict) -> list:
    """Record a policy hold once per change of rule (not every tick)."""
    if params.get("held_by") == decision["rule_id"]:
        return []
    return [Block(decision, ref), Note({"held_by": decision["rule_id"], "last_error": f"held by {decision['rule_id']}"})]


def _clear_hold(params: dict) -> list:
    return [Note({"held_by": None, "last_error": None})] if params.get("held_by") else []


def advance(mission: dict, params: dict, world: dict, batches: dict, signals: list[dict]) -> list:
    """mission: the missions row; params: its params_json; world: policy world plus vehicle facts;
    batches: batch_id -> batch_view for this mission's keys; signals: unconsumed wf_signals rows."""
    mid, state = mission["mission_id"], mission["state"]
    steps: list = []

    # Kit NO-GO (admin mission drop-kit): honoured before UPLOADED
    for s in signals:
        if s["signal_name"] == "drop_kit" and state in ("PLANNED", "BUILT", "FUELED"):
            steps += [Note({"kit_dropped": True}), ConsumeSignal(s["signal_id"]),
                      Checkpoint(state, "drop_kit", detail={"note": "kit stays stowed for flight 2"})]
            params = {**params, "kit_dropped": True}
    has_kit = params.get("payload_kind") == "compute_kit" and not params.get("kit_dropped")
    committed = float(params.get("committed_usd") or 0.0)
    cap = params.get("max_spend_usd")

    if state == "PLANNED":
        # PLANNED guard: R1, R4, R5 and the program guard
        if not world.get("flight_program_ok", True):
            return steps + _hold({"allowed": False, "rule_id": "guard:program",
                                  "detail": {"reason": "no released or qualifying flight program for this destination"}},
                                 f"mission:{mid}", params)
        if has_kit and not world.get("site_program_ok", True):
            return steps + _hold({"allowed": False, "rule_id": "guard:site_program",
                                  "detail": {"reason": "no released or qualifying site program for the kit"}},
                                 f"mission:{mid}", params)
        if world.get("vehicle_busy"):
            return steps + _hold({"allowed": False, "rule_id": "guard:vehicle",
                                  "detail": {"reason": "another non-terminal launch_mission uses this vehicle"}},
                                 f"mission:{mid}", params)
        actions = []
        if not world.get("vehicle_assembly_id"):
            if not params.get("vehicle_blueprint_id"):
                return steps + _hold({"allowed": False, "rule_id": "guard:vehicle",
                                      "detail": {"reason": "no unflown vehicle at the pad and no vehicle_blueprint_id"}},
                                     f"mission:{mid}", params)
            actions.append({"kind": "build_assembly", "blueprint_id": params["vehicle_blueprint_id"],
                            "node_id": params.get("spaceport_id")})
        if has_kit and not params.get("kit_built"):
            actions.append({"kind": "build_assembly", "blueprint_id": params["kit_blueprint_id"],
                            "node_id": params.get("spaceport_id"), "packed": True, "insured": True,
                            "label": params["kit_label"]})
        if not actions:
            return steps + _clear_hold(params) + [Checkpoint("BUILT", "nothing_to_build",
                                                             detail={"vehicle_assembly_id": world.get("vehicle_assembly_id")})]
        return steps + _batch_step(mid, "build", actions, 0.0, committed, cap, world, params, batches,
                                   ok_to="BUILT", ok_trigger="build_receipts",
                                   on_ok_note={"kit_built": has_kit} if has_kit else None)

    if state == "BUILT":
        vehicle = world.get("vehicle_assembly_id") or params.get("vehicle_assembly_id")
        attempt = int(params.get("fuel_attempt") or 1)
        buys = dict(params.get("fuel_buy_t") or STARTER_BUY_T)
        if attempt > 1:
            buys = {c: t for c, t in buys.items() if c in (params.get("fuel_missing") or buys)}
        load = params.get("fuel_load_t") or STARTER_LOAD_T
        actions = [{"kind": "spot_trade", "node_id": "earth", "commodity": c, "delta_tonnes": float(t)}
                   for c, t in buys.items()]
        actions.append({"kind": "refuel_assembly", "assembly_id": vehicle,
                        **{f"{c}_tonnes": float(t) for c, t in load.items()}})
        cost, source = _fuel_cost(buys, world)
        return steps + _batch_step(mid, "fuel", actions, cost, committed, cap, world, params, batches,
                                   ok_to="FUELED", ok_trigger="fuel_receipts", attempt=attempt,
                                   cost_source=source)

    if state == "FUELED":
        # R12 / R13 hold, recorded once, until calibration is locked and the programs are released
        intent = {"kind": "batch", "step": "upload", "mission_id": mid, "actions": []}
        decision = policy.evaluate(intent, world)
        if not decision["allowed"]:
            return steps + _hold(decision, f"mission:{mid}:upload", params)
        return steps + _clear_hold(params) + _upload(mid, params, world, batches, has_kit, committed, cap)

    if state == "UPLOADED":
        vehicle = world.get("vehicle_assembly_id") or params.get("vehicle_assembly_id")
        actions = [{"kind": "bind_flight_software", "assembly_id": vehicle,
                    "phase": params.get("flight_phase") or "ascent", "program_id": params.get("flight_program_id")}]
        return steps + _batch_step(mid, "bind", actions, 0.0, committed, cap, world, params, batches,
                                   ok_to="PROGRAM_BOUND", ok_trigger="bind_receipt", max_attempts=BIND_MAX_ATTEMPTS,
                                   then=[Checkpoint("AWAITING_WEATHER", "program_bound")])

    if state == "PROGRAM_BOUND":     # only reached if a pass stopped between the two checkpoints
        return steps + [Checkpoint("AWAITING_WEATHER", "program_bound")]

    if state == "AWAITING_WEATHER":
        attempt = int(params.get("launch_attempt") or 1)
        if f"m:{mid}:launch:{attempt}" in batches:      # sent: follow its evidence whatever the weather does now
            return steps + _launch_batch(mid, params, world, batches, has_kit, committed, cap)
        votes = go_votes(mid, params, world, committed, cap)
        decision = go_decision(votes)
        if decision != params.get("go_decision"):
            steps += [GoPoll(decision, votes, world.get("home_clearance") or "unknown", world.get("live_shear_ms")),
                      Note({"go_decision": decision})]
        if decision != "go":
            return steps
        return steps + _launch_batch(mid, params, world, batches, has_kit, committed, cap)

    if state == "LAUNCHED":          # only reached if a pass stopped between the two checkpoints
        return steps + [Checkpoint("IN_TRANSIT", "launched")]

    return steps


def _upload(mid, params, world, batches, has_kit, committed, cap) -> list:
    """FUELED: upload_flight_software (+ upload_site_autonomy for a kit) in one batch; skip what is uploaded."""
    progs = [("flight", world.get("flight_program"))]
    if has_kit:
        progs.append(("site", world.get("site_program")))
    if any(p is None for _, p in progs):     # R13 should have held; never upload a guess
        return _hold({"allowed": False, "rule_id": "R13", "detail": {"reason": "no released program to upload"}},
                     f"mission:{mid}:upload", params)
    uploads = world.get("uploads") or {}
    ids = {kind: uploads.get(p["hash"]) for kind, p in progs}
    flight = progs[0][1]
    note = {"flight_program_hash": flight["hash"], "flight_phase": flight.get("phase") or "ascent"}
    if all(ids.values()):
        note.update(flight_program_id=ids["flight"], site_program_id=ids.get("site"))
        return [Note(note), Checkpoint("UPLOADED", "already_uploaded",
                                       detail={k: v for k, v in ids.items() if v})]
    todo = [(kind, p) for kind, p in progs if not ids[kind]]
    actions = []
    for kind, p in todo:
        if kind == "flight":
            actions.append({"kind": "upload_flight_software", "name": p["name"], "phase": p.get("phase") or "ascent",
                            "source": p["source"]})
        else:
            actions.append({"kind": "upload_site_autonomy", "name": p["name"], "source": p["source"]})
    attempt = int(params.get("upload_attempt") or 1)
    b = batches.get(f"m:{mid}:upload:{attempt}")
    if b is not None and b["status"] == "confirmed":
        by_kind = {a["kind"]: a for a in b["actions"]}
        out = []
        for kind, p in todo:
            act = by_kind.get("upload_flight_software" if kind == "flight" else "upload_site_autonomy") or {}
            cid = act.get("created_id")
            if not cid or not cid.startswith("gnc-" if kind == "flight" else "edge-"):
                return [Note({"last_error": f"upload receipt for {kind} has no program id"})]
            ids[kind] = cid
            ref = f"receipt:{act['receipt_epoch']}:{act['receipt_seq']}"
            out.append(RecordUpload(p["hash"], cid, kind, p.get("phase"), ref))
        note.update(flight_program_id=ids["flight"], site_program_id=ids.get("site"))
        return out + [Note(note), Checkpoint("UPLOADED", "upload_receipts", evidence_ref=b["evidence_ref"],
                                             idempotency_key=f"m:{mid}:upload:{attempt}")]
    return [Note(note)] + _batch_step(mid, "upload", actions, 0.0, committed, cap, world, params, batches,
                                      ok_to="UPLOADED", ok_trigger="upload_receipts")


def _launch_batch(mid, params, world, batches, has_kit, committed, cap) -> list:
    vehicle = world.get("vehicle_assembly_id") or params.get("vehicle_assembly_id")
    act = {"kind": "launch_transit", "assembly_id": vehicle, "destination_node": params.get("destination_node"),
           "launch_azimuth_deg": float(params.get("launch_azimuth_deg"))}
    if has_kit:
        act["kits"] = [params["kit_label"]]
    return _batch_step(mid, "launch", [act], 0.0, committed, cap, world, params, batches,
                       ok_to="LAUNCHED", ok_trigger="launch_receipt", then=[Checkpoint("IN_TRANSIT", "launched")])


def go_votes(mid: str, params: dict, world: dict, committed: float, cap) -> list[dict]:
    """Nine station votes in the fixed order (research/13 section 7.2 GO poll). DB facts come from world."""
    gates = world.get("gates") or {}

    def gate(g, fail="no_go"):
        r = gates.get(g)
        return ("go" if r and r["passed"] else fail), (r or {}).get("ref")

    votes = []
    for station, g in (("lint", "G0"), ("twin", "G1"), ("sweep", "G2"), ("reviewer", "G2R"), ("stand", "G3")):
        v, ref = gate(g)
        votes.append({"station": station, "vote": v, "ref": ref, "detail": {"gate": g}})
    cal = world.get("locked_calibration_id")
    votes.append({"station": "calibration", "vote": "go" if cal else "hold", "ref": cal, "detail": {}})
    clearance = world.get("home_clearance") or "unknown"
    votes.append({"station": "weather", "vote": "go" if clearance == "clear" else "hold", "ref": None,
                  "detail": {"clearance": clearance, "live_shear_ms": world.get("live_shear_ms")}})
    intent = {"kind": "batch", "step": "launch", "mission_id": mid, "actions": [], "est_cost_usd": 0.0,
              "committed_usd": committed, "max_spend_usd": cap}
    pol = policy.evaluate(intent, {**world, "home_clearance": "clear"})      # R6 is the weather station's vote
    votes.append({"station": "policy", "vote": "go" if pol["allowed"] else "no_go",
                  "ref": None if pol["allowed"] else pol["rule_id"], "detail": pol.get("detail") or {}})
    cash, floor = world.get("cash_usd"), float(world.get("reserve_floor_usd", 600000.0))
    budget_ok = cash is None or float(cash) >= floor
    votes.append({"station": "budget", "vote": "go" if budget_ok else "hold", "ref": None,
                  "detail": {"cash_usd": cash, "reserve_floor_usd": floor}})
    return votes


def go_decision(votes: list[dict]) -> str:
    vs = {v["vote"] for v in votes}
    return "no_go" if "no_go" in vs else "hold" if "hold" in vs else "go"


def _batch_step(mid, step, actions, cost, committed, cap, world, params, batches, *, ok_to, ok_trigger,
                attempt=None, cost_source=None, on_ok_note=None, max_attempts=MAX_ATTEMPTS, then=None) -> list:
    attempt = attempt or int(params.get(f"{step}_attempt") or 1)
    key = f"m:{mid}:{step}:{attempt}"
    b = batches.get(key)
    if b is None:
        intent = {"kind": "batch", "step": step, "mission_id": mid, "idempotency_key": key, "actions": actions,
                  "est_cost_usd": cost, "committed_usd": committed, "max_spend_usd": cap}
        decision = policy.evaluate(intent, world)
        if not decision["allowed"]:
            return _hold(decision, key, params)
        note = {f"{step}_attempt": attempt, "committed_usd": committed + cost}
        if cost_source:
            note[f"{step}_cost_source"] = cost_source
        return _clear_hold(params) + [Batch(key, step, attempt, actions, cost), Note(note)]

    status = b["status"]
    if status == "confirmed":
        out = [Checkpoint(ok_to, ok_trigger, evidence_ref=b["evidence_ref"], idempotency_key=key)] + list(then or [])
        return out + ([Note(on_ok_note)] if on_ok_note else [])
    if status in ("partial", "rejected", "failed"):
        if attempt >= max_attempts:
            return [Note({"last_error": f"{key} {status} after {attempt} attempts"}),
                    Checkpoint("FAILED", f"{step}_{status}", evidence_ref=b["evidence_ref"], idempotency_key=key)]
        note = {f"{step}_attempt": attempt + 1, "last_error": f"{key} {status}"}
        if step == "fuel" and status == "partial":
            missing = [a["subject_id"] for a in b["actions"] if a["kind"] == "spot_trade" and a["receipt_ok"] == 0]
            note["fuel_missing"] = missing or None     # None -> buy everything again
        return [Note(note)]
    return []        # pending / blocked / sent / queued / deduplicated / unconfirmed: wait for evidence
