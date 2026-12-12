"""No HTTP. Exercise the same reducer and policy as the dispatching daemon."""
from ground_segment.daemon import launch_mission as lm, policy
from ground_segment.daemon.workflow import Batch, Block, Checkpoint, Note

M = {"state": "PLANNED", "mission_id": "test"}
P = {"payload_kind": "compute_kit", "kit_blueprint_id": "bp", "kit_label": "demo",
     "kit_cost_usd": 199962, "max_spend_usd": 500000}
W = {"cash_usd": 750000, "reserve_floor_usd": 600000, "vehicle_assembly_id": "starter"}


def check(steps):
    return next(s.decision["rule_id"] for s in steps if isinstance(s, Block))


def test_insured_kit_respects_cash_and_cap():
    assert check(lm.advance(M, P, W, {}, [])) == "R4"
    w = dict(W, cash_usd=1000000)
    assert check(lm.advance(M, dict(P, max_spend_usd=125000), w, {}, [])) == "R5"
    assert lm.advance(M, P, w, {}, [])[0].est_cost_usd == 199962
    assert check(lm.advance(M, dict(P, kit_cost_usd=None), w, {}, [])) == "R4"
    assert not policy.evaluate({"actions": [{"kind": "build_assembly"}], "est_cost_usd": 0}, w)["allowed"]


def test_power_kit_cannot_be_silently_dropped():
    p = dict(P, payload_kind="power_kit")
    step = lm.advance(M, p, dict(W, cash_usd=1200000), {}, [])[0]
    assert isinstance(step, Batch) and step.actions[0]["packed"]


def test_loading_failure_does_not_repeat_successful_spot_purchases():
    m = dict(M, state="BUILT")
    actions = [{"kind": "spot_trade", "subject_id": k, "receipt_ok": 1} for k in lm.STARTER_BUY_T]
    actions.append({"kind": "refuel_assembly", "receipt_ok": 0})
    batches = {"m:test:fuel:1": {"status": "partial", "actions": actions}}
    step = lm.advance(m, P, W, batches, [])[0]
    assert isinstance(step, Note)
    retry = lm.advance(m, P | step.params, W, batches, [])[0]
    assert isinstance(retry, Batch) and retry.est_cost_usd == 0
    assert [a["kind"] for a in retry.actions] == ["refuel_assembly"]
    actions[0]["receipt_ok"] = 0
    actions[-1]["receipt_ok"] = 1
    assert any(isinstance(s, Checkpoint) and s.to_state == "FUELED"
               for s in lm.advance(m, P, W, batches, []))


def test_legacy_ambiguous_retry_and_partial_build_hold():
    w = dict(W, cash_usd=4000000)
    assert check(lm.advance(dict(M, state="BUILT"), dict(P, fuel_attempt=2, fuel_missing=None), w, {}, []))
    assert check(lm.advance(M, P, w, {"m:test:build:1": {"status": "partial"}}, []))


def test_buy_only_unmet_fuel_and_hold_if_tank_mix_unknown():
    m = dict(M, state="BUILT")
    w = dict(W, cash_usd=1500000, fuel_on_hand={"lox":400, "lch4":91, "lh2":18})
    batch = lm.advance(m,P,w,{},[])[0]
    assert [a["delta_tonnes"] for a in batch.actions if a["kind"]=="spot_trade"] == [15]
    assert check(lm.advance(m,P,dict(w,tank_total_t=50),{},[])) == "R4"


def test_reconcile_only_measured_costs_and_reserve_delivery():
    w = dict(W, cash_usd=1500000, mid_price_usd_per_t={"lox":120, "lch4":275, "lh2":510})
    assert check(lm.advance(M,dict(P,max_spend_usd=210000),w,{},[])) == "R5"
    params = P | lm.advance(M,P,w,{},[])[1].params
    b = {"status":"confirmed","evidence_ref":"receipt:1:4","settled_cost_usd":199500}
    settled = lm.advance(M,params,w,{"m:test:build:1":b},[])[1].params
    assert settled["spent_usd"] == settled["committed_usd"] == 199500
