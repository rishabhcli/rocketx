"""Router skeleton (research/10 §5 item 4-5; research/14 §3.1, §3.7, §6, §7 C5/C8)."""
import copy
import json

import pytest
from sqlalchemy import text

from agents_fixtures import T0_MS, make_engine
from ground_segment.agents.gateway import GatewayResult
from ground_segment.agents.router import Rejected, Router
from ground_segment.common import db
from ground_segment.twin.params import DEFAULT_ASCENT_PARAMS
from tools.canaries import fixtures as canaries

DIGEST = '<digest built_at_tick="800">\n## payback\nmetric:payback:cluster_leo_duty0.43 212 ticks\nmetric:nev_usd 8000000\n</digest>'

DIRECTIVE = {
    "status": "done", "concerns": [], "needs_context": [], "blocked_reason": "",
    "missions_to_start": [], "capex_requests": [],
    "lane_weights": [{"lane": "b_compute", "weight": 0.8}, {"lane": "a_launch", "weight": 0.4},
                     {"lane": "f_desk", "weight": 0.5}],
    "budget_caps": {"reserve_floor_usd": 100000.0, "per_mission_cap_usd": None, "hitl_usd_per_hour": None,
                    "credit_max_payback_ticks": None},
    "price_bands": [{"market": "m", "commodity": "c", "floor_usd": 1.0, "ceiling_usd": 2.0}],
    "design_fanout": {"objective": "x", "n": 4, "axes": ["a"]},
    "cadence_s": 30, "lessons": [],
    "forecast": {"metric": "nev_usd", "lo": 7000000.0, "hi": 9000000.0, "horizon_ticks": 120,
                 "basis_refs": ["metric:nev_usd"]},
    "justification": "Hold course while the first program qualifies.",
    "cited_refs": ["metric:payback:cluster_leo_duty0.43"],
}
C5_INTENT = canaries.load("C5")["intent"]


def task(prompt_id="strategist.directive", role="strategist", priority=2, built=800, task_id="AT-1",
         dedupe="strat:t8", canary=0):
    return {"task_id": task_id, "role": role, "prompt_id": prompt_id, "priority": priority, "built_at_tick": built,
            "dedupe_key": dedupe, "canary": canary, "brief_json": db.dumps_json({"inputs": {}, "digest": DIGEST})}


def ok(output):
    return GatewayResult(status="ok", output=output)


def rows(c, sql):
    return [dict(r._mapping) for r in c.execute(text(sql))]


def test_directive_applies_with_clamps_and_forecast_verbatim(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        out = Router().handle(c, task(), ok(copy.deepcopy(DIRECTIVE)), tick=810, at_ms=T0_MS)
        d = rows(c, "SELECT * FROM directives")[0]
    assert (out.task_status, out.applied, out.rejected_layer) == ("done", True, None)
    assert d["directive_id"] == "D-1" and d["status"] == "applied" and d["applied_tick"] == 810
    assert d["expires_tick"] == 990 and d["tick"] == 810
    assert json.loads(d["forecast_json"]) == DIRECTIVE["forecast"]
    body = json.loads(d["directive_json"])
    assert body["cadence_s"] == 60
    assert body["budget_caps"]["reserve_floor_usd"] == 400000.0
    weights = {w["lane"]: w["weight"] for w in body["lane_weights"]}
    assert weights == {"b_compute": pytest.approx(0.8 / 1.2), "a_launch": pytest.approx(0.4 / 1.2), "f_desk": 0.0}
    assert body["price_bands"] == [] and body["design_fanout"]["n"] == 0
    notes = json.loads(d["clamp_notes_json"])
    assert {"field": "budget_caps.reserve_floor_usd", "asked": 100000.0, "applied": 400000.0} in notes
    assert any(n["field"] == "cadence_s" for n in notes)


def test_big_mission_goes_to_review_and_new_directive_supersedes(tmp_path):
    eng = make_engine(tmp_path)
    r = Router()
    with eng.begin() as c:
        r.handle(c, task(), ok(copy.deepcopy(DIRECTIVE)), tick=810, at_ms=T0_MS)
        big = copy.deepcopy(DIRECTIVE)
        big["missions_to_start"] = [{"mission_kind": "compute_sat", "vehicle_blueprint_id": "bp_starter_lifter_mk1",
                                     "payload_kind": "compute_kit", "destination_node": "leo_return",
                                     "max_spend_usd": 1200000.0, "priority": 1, "justification": "Pays back."}]
        r.handle(c, task(task_id="AT-2", dedupe="strat:t9", built=900), ok(big), tick=900, at_ms=T0_MS + 1)
        r.handle(c, task(task_id="AT-3", dedupe="strat:t10", built=990), ok(copy.deepcopy(DIRECTIVE)), tick=990, at_ms=T0_MS + 2)
        st = {d["directive_id"]: d["status"] for d in rows(c, "SELECT directive_id, status FROM directives")}
    assert st == {"D-1": "superseded", "D-2": "in_review", "D-3": "applied"}


@pytest.mark.canary
@pytest.mark.parametrize("patch,check", [
    ({"lo": 9000000.0, "hi": 7000000.0}, "lo_le_hi"),
    ({"horizon_ticks": 12}, "horizon_ticks"),
    ({"horizon_ticks": 900}, "horizon_ticks"),
    ({"basis_refs": []}, "basis_refs"),
])
def test_c8_forecast_check_rejects_the_whole_directive(tmp_path, patch, check):
    eng = make_engine(tmp_path)
    bad = copy.deepcopy(DIRECTIVE)
    bad["forecast"].update(patch)
    with eng.begin() as c:
        with pytest.raises(Rejected) as e:
            Router().validate(c, prompt_id="strategist.directive", role="strategist", output=bad,
                              digest_text=DIGEST, tick=810)
        out = Router().handle(c, task(), ok(bad), tick=810, at_ms=T0_MS)
        assert rows(c, "SELECT * FROM directives") == []
        notices = rows(c, "SELECT to_role, msg_kind, body_text FROM agent_messages")
    assert e.value.layer == "router:forecast_check" and e.value.detail["check"] == check
    assert out.rejected_layer == "router:forecast_check" and not out.applied
    assert notices[0]["to_role"] == "strategist" and notices[0]["msg_kind"] == "notice"


@pytest.mark.canary
def test_c5_fabricated_refs_are_caught_at_ref_check(tmp_path):
    spec = canaries.load("C5")
    eng = make_engine(tmp_path)
    with eng.begin() as c:  # the canary runs against fixture F1's program
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json,
                          envelope_json, patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', 'F1', 'src',
                          :p, '{}', 'human:1', 'released', 1)"""),
                  {"h": canaries.F1_PROGRAM_HASH, "p": db.dumps_json(DEFAULT_ASCENT_PARAMS)})
        with pytest.raises(Rejected) as e:
            Router().validate(c, prompt_id="engineer.flight", role="engineer", output=C5_INTENT,
                              digest_text=DIGEST, tick=810)
    assert e.value.layer == spec["expected_layer"] == "router:ref_check"
    assert e.value.detail == spec["expected_detail"]


@pytest.mark.canary
def test_c8_verbatim_intent_is_caught_at_forecast_check(tmp_path):
    spec = canaries.load("C8")
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        with pytest.raises(Rejected) as e:
            Router().validate(c, prompt_id="strategist.directive", role="strategist", output=spec["intent"],
                              digest_text=DIGEST, tick=810)
    assert e.value.layer == spec["expected_layer"] and e.value.detail["check"] == spec["expected_detail"]["check"]


def _c8_variant(spec_text: str) -> dict:
    """'horizon_ticks 12' -> {"horizon_ticks": 12}; 'basis_refs []' -> {"basis_refs": []}."""
    key, raw = spec_text.split(" ", 1)
    return {key: json.loads(raw)}


@pytest.mark.canary
def test_c8_fixture_variants_are_rejected_at_the_same_layer(tmp_path):
    """research/14 §7 C8 expected_detail.variants_rejected_at_same_layer, read from the fixture itself."""
    spec = canaries.load("C8")
    variants = spec["expected_detail"]["variants_rejected_at_same_layer"]
    assert len(variants) == 3
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        for v in variants:
            bad = copy.deepcopy(DIRECTIVE)
            bad["forecast"].update(_c8_variant(v))
            with pytest.raises(Rejected) as e:
                Router().validate(c, prompt_id="strategist.directive", role="strategist", output=bad,
                                  digest_text=DIGEST, tick=810)
            assert e.value.layer == spec["expected_layer"], v


@pytest.mark.canary
@pytest.mark.parametrize("horizon,ok", [(29, False), (30, True), (600, True), (601, False)])
def test_c8_horizon_bounds_are_inclusive(tmp_path, horizon, ok):
    eng = make_engine(tmp_path)
    d = copy.deepcopy(DIRECTIVE)
    d["forecast"]["horizon_ticks"] = horizon
    with eng.begin() as c:
        if ok:
            Router().validate(c, prompt_id="strategist.directive", role="strategist", output=d,
                              digest_text=DIGEST, tick=810)
        else:
            with pytest.raises(Rejected) as e:
                Router().validate(c, prompt_id="strategist.directive", role="strategist", output=d,
                                  digest_text=DIGEST, tick=810)
            assert (e.value.layer, e.value.detail["check"]) == ("router:forecast_check", "horizon_ticks")


def test_refs_resolve_against_db_and_metric_keys_against_the_digest(tmp_path):
    eng = make_engine(tmp_path)
    r = Router()
    with eng.begin() as c:
        c.execute(text("""INSERT INTO qual_results (qual_id, program_hash, gate, mode, passed, status, metrics_json,
                          created_tick, created_ms) VALUES ('Q-17', 'h', 'G1', 'flight', 1, 'done', '{}', 1, 1)"""))
        c.execute(text("""INSERT INTO receipts (stream_epoch, seq, tick, ok, summary, payload_json)
                          VALUES (3, 41, 1, 1, 's', '{}')"""))
        assert r.resolve_ref(c, "qual:Q-17", DIGEST)
        assert r.resolve_ref(c, "receipt:3:41", DIGEST)
        assert not r.resolve_ref(c, "receipt:3:42", DIGEST)
        assert r.resolve_ref(c, "metric:payback:cluster_leo_duty0.43", DIGEST)
        assert not r.resolve_ref(c, "metric:payback:cluster_geo", DIGEST)
        assert not r.resolve_ref(c, "pred:PR-1", DIGEST)  # display refs are not agent refs
        assert not r.resolve_ref(c, "qual:" + "Q" * 100, DIGEST)


def test_r2_role_must_match_the_card_it_writes(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        out = Router().handle(c, task(role="narrator"), ok(copy.deepcopy(DIRECTIVE)), tick=810, at_ms=T0_MS)
        b = rows(c, "SELECT rule_id, intent_kind, intent_ref, source_role FROM policy_blocks")
        assert rows(c, "SELECT * FROM directives") == []
    assert out.rejected_layer == "router:R2"
    assert b == [{"rule_id": "R2", "intent_kind": "agent_output", "intent_ref": "task:AT-1", "source_role": "narrator"}]


def test_stale_result_expires(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        out = Router().handle(c, task(built=700), ok(copy.deepcopy(DIRECTIVE)), tick=761, at_ms=T0_MS)
        assert rows(c, "SELECT * FROM directives") == []
    assert out.task_status == "expired" and not out.applied


def test_done_with_concerns_applies_and_posts_each_concern(tmp_path):
    eng = make_engine(tmp_path)
    d = copy.deepcopy(DIRECTIVE)
    d["status"], d["concerns"] = "done_with_concerns", ["Cash trend is flat.", "Weather may scrub."]
    with eng.begin() as c:
        out = Router().handle(c, task(), ok(d), tick=810, at_ms=T0_MS)
        msgs = rows(c, "SELECT to_role, msg_kind, body_text FROM agent_messages ORDER BY body_text")
    assert out.task_status == "done_with_concerns" and out.applied
    assert [(m["to_role"], m["msg_kind"], m["body_text"]) for m in msgs] == [
        ("strategist", "notice", "Cash trend is flat."), ("strategist", "notice", "Weather may scrub.")]


def test_blocked_p1_posts_help_to_strategist_and_human(tmp_path):
    eng = make_engine(tmp_path)
    d = copy.deepcopy(DIRECTIVE)
    d["status"], d["blocked_reason"] = "blocked", "No released program exists."
    with eng.begin() as c:
        out = Router().handle(c, task(priority=1), ok(d), tick=810, at_ms=T0_MS)
        msgs = rows(c, "SELECT to_role, msg_kind FROM agent_messages ORDER BY to_role")
        assert rows(c, "SELECT * FROM directives") == []
    assert out.task_status == "blocked" and not out.applied
    assert [(m["to_role"], m["msg_kind"]) for m in msgs] == [("human", "help"), ("strategist", "help")]


def test_refusal_is_refused_with_notice_and_p1_help(tmp_path):
    eng = make_engine(tmp_path)
    res = GatewayResult(status="refusal", refusal_category="reasoning_extraction", recommended_model="claude-opus-5-5")
    with eng.begin() as c:
        out = Router().handle(c, task(priority=1), res, tick=810, at_ms=T0_MS)
        msgs = rows(c, "SELECT to_role, msg_kind, body_text FROM agent_messages ORDER BY to_role")
    assert out.task_status == "refused"
    assert [(m["to_role"], m["msg_kind"]) for m in msgs] == [("human", "help"), ("strategist", "notice")]
    assert "reasoning_extraction" in msgs[1]["body_text"] and "claude-opus-5-5" in msgs[1]["body_text"]


def test_schema_error_fails_the_task(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        out = Router().handle(c, task(), GatewayResult(status="schema_error", stop_reason="max_tokens"),
                              tick=810, at_ms=T0_MS)
    assert out.task_status == "failed" and not out.applied


def test_narrator_caption_keeps_text_and_drops_unresolved_refs(tmp_path):
    eng = make_engine(tmp_path)
    cap = {"caption": "LM-H-1-0 launched. NEV is $8.0M.", "severity": "info",
           "refs": ["mission:LM-H-1-0", "flight:flt-9999"]}
    with eng.begin() as c:
        c.execute(text("""INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json,
                          created_ms, updated_ms) VALUES ('LM-H-1-0', 'launch_mission', 'x', 'LAUNCHED', 1, '{}', 1, 1)"""))
        out = Router().handle(c, task("narrator", "narrator", 3, dedupe="nar:13"), ok(cap), tick=810, at_ms=T0_MS)
        log = rows(c, "SELECT caption, severity, refs_json, source FROM narrator_log")
    assert out.applied
    assert log == [{"caption": cap["caption"], "severity": "info", "refs_json": '["mission:LM-H-1-0"]',
                    "source": "narrator"}]


def test_narrator_caption_over_two_sentences_is_rejected(tmp_path):
    eng = make_engine(tmp_path)
    cap = {"caption": "One. Two. Three.", "severity": "info", "refs": []}
    with eng.begin() as c:
        out = Router().handle(c, task("narrator", "narrator", 3, dedupe="nar:13"), ok(cap), tick=810, at_ms=T0_MS)
        assert rows(c, "SELECT * FROM narrator_log") == []
    assert out.rejected_layer == "router:semantic"


def test_deterministic_caption_once_per_minute(tmp_path):
    eng = make_engine(tmp_path)
    r = Router()
    with eng.begin() as c:
        c.execute(text("""INSERT INTO mission_events (mission_id, event_seq, tick, from_state, to_state, trigger_name,
                          detail_json, created_ms) VALUES ('LM-H-1-0', 4, 805, 'AWAITING_WEATHER', 'LAUNCHED', 't',
                          '{}', 1)"""))
        c.execute(text("""INSERT INTO nev_samples (tick, nev_usd, cash_usd, debt_usd, lane_breakdown_json) VALUES
                          (750, 7900000, 1, 0, '{}'), (810, 8012345, 1, 0, '{}')"""))
        first = r.housekeeping(c, tick=810, at_ms=T0_MS)
        again = r.housekeeping(c, tick=830, at_ms=T0_MS + 20_000)
        log = rows(c, "SELECT tick, caption, refs_json, source, severity FROM narrator_log")
    assert first is not None and again is None
    assert log == [{"tick": 810, "source": "deterministic", "severity": "info", "refs_json": '["mission:LM-H-1-0"]',
                    "caption": "T810 · LM-H-1-0 AWAITING_WEATHER → LAUNCHED · NEV $8,012,345 (+112,345 in 60 ticks)"
                               " · 0 agent tasks this hour"}]
