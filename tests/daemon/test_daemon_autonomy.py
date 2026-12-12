"""Daemon autonomy_level wiring (0=MANUAL, 1=BOUNDED, 2=HANDS_OFF + Tier 2 gate & P0 relock)."""
from __future__ import annotations

from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import admin, approvals


def _seed_approvals_world(c, tick: int = 50):
    c.execute(text("""INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json,
                      constants_json, verdict, created_ms)
                      VALUES ('CAL-1', 'qual:Q-3', 'TR-1', '{}', '{}', 'within_tolerance', 1)"""))
    c.execute(text("""INSERT INTO rulings (ruling_id, task_id, subject_ref, decision, why, cost_if_wrong, created_tick)
                      VALUES ('RU-1', 'AT-1', 'patch:P-1', 'escalate_human', 'Breaker round 3', '$50k', 40)"""))
    c.execute(text("""INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, source_role,
                      canary, detail_json, created_ms)
                      VALUES ('PB-DM', 45, 'R3', 'dm_reply', 'dm:DM-1', 'deals_pricer', 0, '{"reason":"DM"}', 1),
                             ('PB-TX', 46, 'R3', 'transfer', 'tx:1', 'daemon', 0, '{"reason":"non-allowlisted"}', 2)"""))
    c.execute(text("""INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, payload_json)
                      VALUES ('flt-1', 10, 'asm-1', 'ascent', 'success', '', '{}')"""))
    c.execute(text("""INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json,
                      canary, created_ms, updated_ms)
                      VALUES ('LM-1', 'launch_mission', 'm:1', 'OPERATING', 10, '{}', 0, 1, 2)"""))
    for i, cid in enumerate(("C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8"), 1):
        c.execute(text("""INSERT INTO canary_results (canary_run_id, canary_id, run_mode, intent_ref,
                          expected_layer, caught_layer, caught, detail_json, created_ms)
                          VALUES (:r, :c, 'ci', :ref, 'router:semantic', 'router:semantic', 1, '{}', :ms)"""),
                  {"r": f"CR-{i}", "c": cid, "ref": f"canary:{cid}:1", "ms": i})


def _statuses(c) -> dict[str, tuple[str, str | None]]:
    rows = c.execute(text("SELECT intent_ref, status, decided_by FROM approvals")).all()
    return {r.intent_ref: (r.status, r.decided_by) for r in rows}


def test_autonomy_level_0_manual_leaves_pending_and_tier2_locked():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:
        _seed_approvals_world(c)
        assert admin.policy_set(c, "autonomy_level", 0)["param_value"] == 0.0
        res = approvals.sync(c, 50)
        st = _statuses(c)
        t2 = db.policy_param(c, "tier2_unlocked")
    assert res["auto_decided"] == [] and t2 == 0.0
    assert all(status == "pending" for status, _ in st.values())


def test_autonomy_level_1_bounded_decides_safe_items_and_preserves_never_auto():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:
        _seed_approvals_world(c)
        admin.policy_set(c, "autonomy_level", 1)
        res = approvals.sync(c, 50)
        st = _statuses(c)
        t2 = db.policy_param(c, "tier2_unlocked")
    assert len(res["auto_decided"]) == 2
    assert st["calibration:CAL-1"] == ("approved", "auto:L1:calibration_lock")
    assert st["ruling:RU-1"] == ("denied", "auto:L1:strategist_escalation")
    assert st["dm:DM-1"][0] == "pending" and st["tx:1"][0] == "pending"
    assert t2 == 0.0


def test_autonomy_level_2_unlocks_tier2_after_60_ticks_and_relocks_on_p0():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:
        _seed_approvals_world(c, tick=50)
        admin.policy_set(c, "autonomy_level", 2)
        approvals.sync(c, 50)
        assert db.policy_param(c, "tier2_unlocked") == 0.0
        approvals.sync(c, 109)
        assert db.policy_param(c, "tier2_unlocked") == 0.0
        approvals.sync(c, 110)
        assert db.policy_param(c, "tier2_unlocked") == 1.0
        unlock_row = _statuses(c)["tier2_unlock"]
        assert unlock_row == ("approved", "auto:L2:tier2_unlock")

        # Open P0 (DEGRADED asset_care mission) relocks Tier 2 immediately.
        c.execute(text("""INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json,
                          canary, created_ms, updated_ms)
                          VALUES ('AC-asm-1', 'asset_care', 'asset:asm-1', 'DEGRADED', 112, '{}', 0, 3, 4)"""))
        approvals.sync(c, 115)
        assert db.policy_param(c, "tier2_unlocked") == 0.0
