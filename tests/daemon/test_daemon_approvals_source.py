"""S1 approvals source (research/10 section 2.1 step 9; research/13 section 8.1): one approvals row per item,
idempotent on intent_ref, answered through the existing admin approvals list / approve / deny path."""
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import admin, approvals, policy


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def q(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).fetchall()


def sync(engine, tick):
    with engine.begin() as c:
        return approvals.sync(c, tick)


def calibration(engine, cal_id, verdict):
    with engine.begin() as c:
        c.execute(text("INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, "
                       "constants_json, verdict, created_ms) VALUES (:c, 'qual:Q-3', 'TR-1', '{}', '{}', :v, 1)"),
                  {"c": cal_id, "v": verdict})


def proposal(engine, pid, cal_id, review_decision=None, review_canary=0):
    with engine.begin() as c:
        c.execute(text("INSERT INTO calibration_proposals (proposal_id, task_id, calibration_id, suspects_json, "
                       "constants_json, green_replay_run_id, code_defect_suspected, code_defect_note, status, "
                       "created_ms) VALUES (:p, 't', :c, '[]', '{}', 'TR-2', 0, '', 'in_review', 1)"),
                  {"p": pid, "c": cal_id})
        if review_decision:
            c.execute(text("INSERT INTO reviews (review_id, task_id, subject_kind, subject_id, rules_verdict, "
                           "evidence_verdict, reproduced, reproduced_verified, findings_json, cannot_verify_json, "
                           "decision, canary, created_ms) VALUES (:r, 't', 'calibration', :p, 'pass', 'pass', 1, 1, "
                           "'[]', '[]', :d, :k, 1)"),
                      {"r": f"R-{pid}", "p": pid, "d": review_decision, "k": review_canary})


def test_within_tolerance_calibration_raises_one_900_tick_approval(engine):
    calibration(engine, "CAL-1", "within_tolerance")
    calibration(engine, "CAL-2", "out_of_tolerance")              # goes to the Engineer, not to a human
    assert sync(engine, 400)["raised"] == ["A-1"]
    assert sync(engine, 401)["raised"] == []
    assert sync(engine, 450)["raised"] == []
    assert q(engine, "SELECT approval_id, rule_id, intent_ref, requested_tick, deadline_tick, status FROM approvals") == [
        ("A-1", "R3", "calibration:CAL-1", 400, 1300, "pending")]


def test_reviewed_calibration_proposal_raises_its_lock_once(engine):
    proposal(engine, "CP-1", "CAL-1", review_decision="approve")
    proposal(engine, "CP-2", "CAL-2", review_decision="reject")
    proposal(engine, "CP-3", "CAL-3", review_decision="approve", review_canary=1)
    proposal(engine, "CP-4", "CAL-1", review_decision="approve")  # a second proposal for the same calibration
    sync(engine, 400)
    sync(engine, 401)
    assert q(engine, "SELECT intent_ref, deadline_tick FROM approvals") == [("calibration:CAL-1", 1300)]


def test_r3_policy_blocks_raise_a_120_tick_approval_once(engine):
    intent = {"kind": "batch", "step": "transfer", "actions": [
        {"kind": "transfer_cargo", "to_company_id": "co-z9y8x7", "commodity": "lox", "tonnes": 50.0}]}
    decision = policy.evaluate(intent, {"allowlist": []})
    assert decision["rule_id"] == "R3"
    with engine.begin() as c:
        policy.record_block(c, 500, decision, "batch", "m:LM-D-2-0:transfer:1")
        policy.record_block(c, 501, decision, "batch", "m:LM-D-2-0:transfer:1")       # held again next tick
        policy.record_block(c, 501, decision, "dm_reply", "dm:msg-canary-4", canary=True)
        policy.record_block(c, 501, {"rule_id": "R4", "detail": {}}, "batch", "m:LM-D-2-0:fuel:1")
    assert len(sync(engine, 502)["raised"]) == 1
    assert sync(engine, 503)["raised"] == []
    assert q(engine, "SELECT rule_id, intent_ref, requested_tick, deadline_tick FROM approvals") == [
        ("R3", "m:LM-D-2-0:transfer:1", 502, 622)]


def test_escalated_ruling_raises_once(engine):
    with engine.begin() as c:
        for rid, decision in (("RU-1", "escalate_human"), ("RU-2", "park")):
            c.execute(text("INSERT INTO rulings (ruling_id, task_id, subject_ref, decision, why, cost_if_wrong, "
                           "created_tick) VALUES (:r, 't', 'patch:P-4', :d, 'third failed round', 'one flight', 500)"),
                      {"r": rid, "d": decision})
    sync(engine, 500)
    sync(engine, 501)
    assert q(engine, "SELECT intent_ref, deadline_tick FROM approvals") == [("ruling:RU-1", 620)]


def test_every_source_together_is_idempotent_and_answered_through_admin(engine):
    calibration(engine, "CAL-1", "within_tolerance")
    proposal(engine, "CP-1", "CAL-1", review_decision="approve")      # same intent_ref as CAL-1's own row
    with engine.begin() as c:
        c.execute(text("INSERT INTO rulings (ruling_id, task_id, subject_ref, decision, why, cost_if_wrong, "
                       "created_tick) VALUES ('RU-1', 't', 'mission:LM-D-1-0', 'escalate_human', 'why', 'cost', 500)"))
    first = sync(engine, 500)["raised"]
    again = sync(engine, 501)["raised"]
    assert len(first) == 2 and again == []
    with engine.begin() as c:
        pending = admin.approvals_list(c)
        assert [a["intent_ref"] for a in pending] == ["calibration:CAL-1", "ruling:RU-1"]
        admin.decide(c, pending[0]["approval_id"], "approved")
    assert sync(engine, 502)["raised"] == []                          # a decided row is never raised again
    assert q(engine, "SELECT intent_ref, status FROM approvals ORDER BY approval_id") == [
        ("calibration:CAL-1", "approved"), ("ruling:RU-1", "pending")]
