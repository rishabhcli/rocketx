"""launch_mission reducer, PLANNED -> BUILT -> FUELED (research/13 section 7.2; CP3).

advance() reads only its inputs and returns Steps; the executor applies them. FUELED onward (upload, bind,
GO poll, launch, playback, deploy) is launch_flight.py (CP5); FUELED still holds on R12/R13 first, which is
the CP3 acceptance's violations_attempted >= 1.
"""
from __future__ import annotations

from ground_segment.daemon import investment, policy
from ground_segment.pricer.costs import STARTER_BUY_T, fuel_quote, positive
from ground_segment.daemon.workflow import Batch, Block, Checkpoint, ConsumeSignal, Note

MAX_ATTEMPTS = 3
# Starter lifter (research/13 section 5.4 rows 1-3): buy, then load slightly less than bought.
# Stage mix from /v1/flight-computer-spec lox_frac: S1 methalox 410 t (0.78) + S2 hydrolox 110 t (0.857) =
# lox 414.07, lch4 90.2, lh2 15.73. The live sim rejects any load above 520.0 t ("exceeds active tank capacity").
STARTER_LOAD_T = {"lox": 414.0, "lch4": 90.2, "lh2": 15.7}
# Used for R4/R5 only while no mid price is known. Conservative on purpose ([CONFIRM] from the catalog/macro).
FALLBACK_FUEL_USD = 300000.0


def _fuel_cost(buys: dict, world: dict) -> tuple[float, str]:
    prices = world.get("mid_price_usd_per_t") or {}
    quote = fuel_quote(prices, buys, conservative=True)
    if quote is not None:
        return quote, "port_ask_with_impact"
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
    has_kit = params.get("payload_kind") in ("compute_kit", "power_kit") and not params.get("kit_dropped")
    committed = float(params.get("committed_usd") or 0.0)
    cap = params.get("max_spend_usd")

    auto = investment.automated(mission, params)
    if auto and state in ("PLANNED", "BUILT"):
        step = "build" if state == "PLANNED" else "fuel"
        key = f"m:{mid}:{step}:{params.get(step + '_attempt') or 1}"
        if key in batches:
            # Process receipts even if the quote has expired or the approved program was revoked.
            return steps + _batch_step(mid, step, [], None, committed, cap, world, params, batches,
                ok_to="BUILT" if step == "build" else "FUELED", ok_trigger=step + "_receipts",
                on_ok_note={"kit_built": True} if step == "build" else None)
        reason = world.get("investment_hold", "missing investment review")
        if not has_kit or reason:
            return steps + _hold({"rule_id": "R4", "detail": {"reason": reason or "payload dropped"}}, key, params)
        # Include all quoted fees and the remaining delivery cost even on retries.
        remaining = params["fees_usd"] + params["fuel_quote_usd"]
        if step == "build":
            remaining += params["kit_cost_usd"] + params["vehicle_cost_usd"]
        decision = policy.evaluate({"est_cost_usd": remaining, "max_spend_usd": cap,
                                    "committed_usd": committed}, world)
        if not decision["allowed"]:
            return steps + _hold(decision, key, params)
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
        if has_kit and not params.get("kit_built"):
            bp = params.get("kit_blueprint_id") or world.get("kit_blueprint_default")
            label = params.get("kit_label") or world.get("kit_label_default")
            if not bp or not label:
                return steps + _hold({"allowed": False, "rule_id": "guard:kit",
                                      "detail": {"reason": "no kit blueprint or label (directive, site envelope, "
                                                           "COMPANY_NAME)"}}, f"mission:{mid}", params)
            if (bp, label) != (params.get("kit_blueprint_id"), params.get("kit_label")):
                steps.append(Note({"kit_blueprint_id": bp, "kit_label": label}))
                params = {**params, "kit_blueprint_id": bp, "kit_label": label}
        actions = []
        if not world.get("vehicle_assembly_id"):
            if not params.get("vehicle_blueprint_id"):
                return steps + _hold({"allowed": False, "rule_id": "guard:vehicle",
                                      "detail": {"reason": "no unflown vehicle at the pad and no vehicle_blueprint_id"}},
                                     f"mission:{mid}", params)
            actions.append({"kind": "build_assembly", "blueprint_id": params["vehicle_blueprint_id"],
                            "node_id": params.get("spaceport_id")})
        if has_kit and not params.get("kit_built"):
            if not params.get("kit_blueprint_id") or not params.get("kit_label"):
                return _hold({"rule_id": "R4", "detail": {"reason": "missing kit blueprint or label"}},
                             f"mission:{mid}:build", params)
            actions.append({"kind": "build_assembly", "blueprint_id": params["kit_blueprint_id"],
                            "node_id": params.get("spaceport_id"), "packed": True, "insured": True,
                            "label": params["kit_label"]})
        if not actions:
            return steps + _clear_hold(params) + [Checkpoint("BUILT", "nothing_to_build",
                                                             detail={"vehicle_assembly_id": world.get("vehicle_assembly_id")})]
        quotes = []
        for action in actions:
            field = "kit_cost_usd" if action.get("packed") else "vehicle_cost_usd"
            quotes.append(max(positive(params.get(field)) or 0, positive(world.get(field)) or 0))
        # Reconcile an already submitted batch even when its quote has since disappeared.
        cost = sum(quotes) if all(quotes) else None
        if cost and world.get("mid_price_usd_per_t") and not batches:
            # Do not strand a kit by fitting the build but excluding the fuel needed to deliver it.
            fuel, _ = _fuel_cost(params.get("fuel_buy_t") or STARTER_BUY_T, world)
            decision = policy.evaluate({"est_cost_usd": cost + fuel, "max_spend_usd": cap,
                                        "committed_usd": committed}, world)
            if not decision["allowed"]:
                return steps + _hold(decision, f"mission:{mid}:build", params)
        return steps + _batch_step(mid, "build", actions, cost, committed, cap, world, params, batches,
                                   ok_to="BUILT", ok_trigger="build_receipts",
                                   on_ok_note={"kit_built": has_kit} if has_kit else None)

    if state == "BUILT":
        vehicle = world.get("vehicle_assembly_id") or params.get("vehicle_assembly_id")
        attempt = int(params.get("fuel_attempt") or 1)
        buys = dict(params.get("fuel_buy_t") or STARTER_BUY_T)
        if attempt > 1:
            missing = params.get("fuel_missing")
            if not isinstance(missing, list) or any(c not in buys for c in missing):
                return _hold({"rule_id": "R4", "detail": {"reason": "reconcile fuel before another purchase"}},
                             f"mission:{mid}:fuel", params)
            buys = {c: t for c, t in buys.items() if c in missing}
        load = params.get("fuel_load_t") or STARTER_LOAD_T
        pending = batches.get(f"m:{mid}:fuel:{attempt}")
        if not pending:
            if not vehicle or (auto and world.get("tank_total_t") != 0):
                return _hold({"rule_id": "R4", "detail": {"reason": "verify vehicle and empty tanks"}},
                             f"mission:{mid}:fuel", params)
            # An aggregate tank reading cannot identify the mix or the remaining load.
            if positive(world.get("tank_total_t")):
                return _hold({"rule_id": "R4", "detail": {"reason": "reconcile nonempty vehicle tanks before loading"}},
                             f"mission:{mid}:fuel", params)
            stock = world.get("fuel_on_hand") or {}
            buys = {k: round(q - (positive(stock.get(k)) or 0), 6) for k, q in buys.items()}
            buys = {k: q for k, q in buys.items() if q > 0}
        parts = float(params.get("repair_parts_t") or 0.0)
        if parts > 0:   # repair cargo for the kit (bought with the fuel; loaded by launch_transit.cargo)
            have = positive((world.get("fuel_on_hand") or {}).get("structural_parts")) or 0.0
            if parts - have > 0:
                buys["structural_parts"] = round(parts - have, 6)
        actions = [{"kind": "spot_trade", "node_id": "earth", "commodity": c, "delta_tonnes": float(t)}
                   for c, t in buys.items()]
        actions.append({"kind": "refuel_assembly", "assembly_id": vehicle,
                        **{f"{c}_tonnes": float(t) for c, t in load.items()}})
        cost, source = _fuel_cost(buys, world)
        if auto and (source == "fallback" or cost > params["fuel_quote_usd"]):
            return _hold({"rule_id": "R4", "detail": {"reason": "fuel exceeds verified quote"}},
                         f"mission:{mid}:fuel", params)
        return steps + _batch_step(mid, "fuel", actions, cost, committed, cap, world, params, batches,
                                   ok_to="FUELED", ok_trigger="fuel_receipts", attempt=attempt,
                                   cost_source=source)

    from ground_segment.daemon import launch_flight      # FUELED onward (CP5); imported here: it imports us
    if state in launch_flight.STATES:
        return steps + launch_flight.advance(mission, params, world, batches, has_kit)

    return steps


def _batch_step(mid, step, actions, cost, committed, cap, world, params, batches, *, ok_to, ok_trigger,
                attempt=None, cost_source=None, on_ok_note=None) -> list:
    attempt = attempt or int(params.get(f"{step}_attempt") or 1)
    key = f"m:{mid}:{step}:{attempt}"
    b = batches.get(key)
    if b is None:
        intent = {"kind": "batch", "step": step, "mission_id": mid, "idempotency_key": key, "actions": actions,
                  "est_cost_usd": cost, "committed_usd": committed, "max_spend_usd": cap}
        decision = policy.evaluate(intent, world)
        if not decision["allowed"]:
            return _hold(decision, key, params)
        note = {f"{step}_attempt": attempt, "committed_usd": committed + cost, "pending_cost_usd": cost}
        if cost_source:
            note[f"{step}_cost_source"] = cost_source
        return _clear_hold(params) + [Batch(key, step, attempt, actions, cost), Note(note)]

    status = b["status"]
    pending = float(params.get("pending_cost_usd") or 0)
    actual = b.get("settled_cost_usd")
    settlement = {"pending_cost_usd": 0}
    if actual is not None:
        settlement.update(spent_usd=float(params.get("spent_usd") or 0) + actual,
                          committed_usd=max(0, committed - pending) + actual)
    if status == "confirmed":
        if step == "build" and not params.get("vehicle_assembly_id"):
            ids = [a["created_id"] for a in b.get("actions", []) if a.get("kind") == "build_assembly"
                   and a.get("receipt_ok") == 1 and str(a.get("created_id")).startswith("asm")]
            if len(ids) == 1:
                settlement["vehicle_assembly_id"] = ids[0]
        out = [Checkpoint(ok_to, ok_trigger, evidence_ref=b["evidence_ref"], idempotency_key=key)]
        return out + [Note({**settlement, **(on_ok_note or {})})]
    if step == "build" and status == "partial":
        return _hold({"rule_id": "R4", "detail": {"reason": "reconcile partial build before spending again"}},
                     key, params)
    if step == "fuel" and status == "partial":
        if any(a["kind"] == "refuel_assembly" and a["receipt_ok"] == 1 for a in b["actions"]):
            return [Checkpoint(ok_to, ok_trigger, evidence_ref=b.get("evidence_ref"), idempotency_key=key),
                    Note(settlement)]
        if any(a.get("receipt_ok") not in (0, 1) for a in b["actions"]):
            return _hold({"rule_id": "R4", "detail": {"reason": "unresolved fuel receipt"}}, key, params)
    if status == "failed":
        return _hold({"rule_id": "R4", "detail": {"reason": "reconcile failed batch before retry"}}, key, params)
    if status in ("partial", "rejected"):
        if attempt >= MAX_ATTEMPTS:
            return [Note({"last_error": f"{key} {status} after {attempt} attempts"}),
                    Checkpoint("FAILED", f"{step}_{status}", evidence_ref=b["evidence_ref"], idempotency_key=key)]
        note = {**settlement, f"{step}_attempt": attempt + 1, "last_error": f"{key} {status}"}
        if status == "rejected":
            note["committed_usd"] = max(0, committed - pending)
            if step == "fuel":
                if not b.get("actions"):
                    return _hold({"rule_id": "R4", "detail": {"reason": "missing original fuel batch"}}, key, params)
                note["fuel_missing"] = [a["subject_id"] for a in b["actions"] if a["kind"] == "spot_trade"]
        if step == "fuel" and status == "partial":
            missing = [a["subject_id"] for a in b["actions"] if a["kind"] == "spot_trade" and a["receipt_ok"] == 0]
            note["fuel_missing"] = missing     # [] means retry loading only, purchases already settled
        return [Note(note)]
    return []        # pending / blocked / sent / queued / deduplicated / unconfirmed: wait for evidence
