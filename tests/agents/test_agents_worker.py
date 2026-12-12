"""Workers and digests (research/10 §5 item 2; research/14 §2.1, §6). Fake client, no network."""
import asyncio
import json

import anthropic
import httpx
from sqlalchemy import text

import agents_canned as canned
from agents_fixtures import T0_MS, add_telemetry, make_engine, release_prompt, set_tick, tasks
from ground_segment.agents import digest
from ground_segment.agents.gateway import Gateway
from ground_segment.agents.router import Router
from ground_segment.agents.spawner import Spawner
from ground_segment.agents.worker import Worker, run

DIRECTIVE = {
    "status": "done", "concerns": [], "needs_context": [], "blocked_reason": "", "missions_to_start": [],
    "capex_requests": [], "lane_weights": [],
    "budget_caps": {"reserve_floor_usd": None, "per_mission_cap_usd": None, "hitl_usd_per_hour": None,
                    "credit_max_payback_ticks": None},
    "price_bands": [], "design_fanout": {"objective": "", "n": 0, "axes": []}, "cadence_s": 0, "lessons": [],
    "forecast": {"metric": "cash_usd", "lo": 800000.0, "hi": 1200000.0, "horizon_ticks": 120,
                 "basis_refs": ["metric:cash_usd"]},
    "justification": "Hold: no released program yet; cash is steady.", "cited_refs": ["metric:cash_usd"],
}


def setup(tmp_path, prompt="strategist.directive", tick=812):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        release_prompt(c, prompt, system_text="ROLE CARD + CONSTITUTION v1")
        set_tick(c, tick)
        add_telemetry(c, tick, cash=1_000_000.0)
    return eng


def worker(eng, *responses):
    client, m = canned.fake_client(*responses)
    sp = Spawner()
    return Worker(eng, Gateway(eng, client), sp, Router(sp), worker_id="w-test"), m


def test_strategist_task_end_to_end(tmp_path):
    eng = setup(tmp_path)
    w, m = worker(eng, canned.end_turn("msg_1", DIRECTIVE, u=canned.usage(5000, 300, read=4000)))
    with eng.begin() as c:
        tid = Spawner().request(c, "strategist.directive", "strat:t9", {"task": "Set the directive."}, tick=812)
    assert w.run_once() == tid
    with eng.connect() as c:
        t = tasks(c)[0]
        d = c.execute(text("SELECT directive_id, status FROM directives")).all()
        call = c.execute(text("SELECT task_id, cache_read_tok FROM agent_calls")).one()
    assert (t["status"], t["result_applied"], t["attempts"], t["lease_holder"]) == ("done", 1, 1, "w-test")
    assert json.loads(t["result_json"]) == DIRECTIVE
    assert t["cost_usd"] > 0 and t["in_tok"] == 5000 and t["cache_read_tok"] == 4000
    assert json.loads(t["transcript_json"])[-1]["role"] == "assistant"
    assert [tuple(x) for x in d] == [("D-1", "applied")]
    assert tuple(call) == (tid, 4000)
    brief = json.loads(t["brief_json"])
    assert brief["inputs"] == {"task": "Set the directive."}
    assert brief["digest"].startswith('<digest built_at_tick="812" task_id="' + tid + '" role="strategist"')
    kw = m.calls[0][1]
    assert kw["system"][0]["text"] == "ROLE CARD + CONSTITUTION v1"
    user = kw["messages"][0]["content"][0]["text"]
    assert "metric:cash_usd" in user and user.endswith("<task>\nSet the directive.\n</task>")


def test_transport_errors_requeue_then_fail_on_the_third_attempt(tmp_path):
    eng = setup(tmp_path)
    err = lambda: anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))  # noqa: E731
    w, _ = worker(eng, err(), err(), err())
    with eng.begin() as c:
        Spawner().request(c, "strategist.directive", "strat:t9", {"task": "x"}, tick=812)
    states = []
    for _ in range(3):
        w.run_once()
        with eng.connect() as c:
            t = tasks(c)[0]
            states.append((t["status"], t["attempts"]))
    assert states == [("queued", 1), ("queued", 2), ("failed", 3)]


def test_r10_blocks_a_second_strategist_lease(tmp_path):
    eng = setup(tmp_path)
    w, _ = worker(eng)
    with eng.begin() as c:
        sp = Spawner()
        a = sp.request(c, "strategist.directive", "strat:t8", {}, tick=812)
        sp.request(c, "strategist.directive", "strat:t9", {}, tick=812)
        c.execute(text("UPDATE agent_tasks SET status='leased', lease_holder='other', lease_expires_ms=:x "
                       "WHERE task_id=:t"), {"x": T0_MS * 2, "t": a})
    assert w.lease_next() is None


def test_narrator_end_to_end(tmp_path):
    eng = setup(tmp_path, prompt="narrator", tick=125)
    cap = {"caption": "Waiting for the first program to qualify.", "severity": "info", "refs": []}
    w, m = worker(eng, canned.end_turn("msg_n", cap, model="claude-haiku-5-5"))
    with eng.begin() as c:
        Spawner().run_rules(c)
    w.run_once()
    with eng.connect() as c:
        log = c.execute(text("SELECT caption, source FROM narrator_log")).all()
    assert [tuple(r) for r in log] == [(cap["caption"], "narrator")]
    assert m.calls[0][0] == "create"


def test_queued_tasks_past_their_deadline_expire(tmp_path):
    eng = setup(tmp_path)
    with eng.begin() as c:
        Spawner().request(c, "strategist.directive", "strat:t9", {}, tick=700)  # deadline 760
        n = Spawner().expire_stale(c, tick=812)
        t = tasks(c)[0]
    assert n == 1 and t["status"] == "expired" and t["finished_ms"] is not None


def test_strategist_digest_sections(tmp_path):
    eng = setup(tmp_path)
    with eng.begin() as c:
        c.execute(text("""INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json,
                          created_ms, updated_ms) VALUES ('LM-H-1-0', 'launch_mission', 'x', 'AWAITING_WEATHER',
                          800, '{}', 1, 1)"""))
        c.execute(text("""INSERT INTO lessons (lesson_id, source_task_id, source_role, lesson_text, evidence_refs_json,
                          applies_to_json, status, confirmed_count, created_ms, expires_ms) VALUES
                          ('L-1', 'AT-0', 'engineer', 'Max-Q margin is thin.', '["qual:Q-1"]', '["strategist"]',
                          'active', 1, 1, 9999999999999)"""))
        Spawner().request(c, "strategist.directive", "strat:t9", {"task": "Go."}, tick=812)
        t = tasks(c)[0]
        txt = digest.build(c, t, tick=812, epoch=1, at_ms=T0_MS)
    assert '<digest built_at_tick="812"' in txt and 'tier2_unlocked="false"' in txt and 'mode=""' in txt
    for section in ("## telemetry (D-S2a)", "## live missions (D-S3)", "## policy params (D-S6)", "## lessons (D-L1)"):
        assert section in txt
    assert "metric:cash_usd 1000000" in txt
    assert "mission:LM-H-1-0 launch_mission AWAITING_WEATHER" in txt
    assert "reserve_floor_usd 600000 [400000, 2000000]" in txt
    assert "lesson:L-1 Max-Q margin is thin." in txt
    assert txt.endswith("</digest>\n<task>\nGo.\n</task>")


def test_run_loop_spawns_and_finishes_a_strategist_task(tmp_path):
    eng = setup(tmp_path)
    client, _ = canned.fake_client(canned.end_turn("msg_l", DIRECTIVE))
    asyncio.run(run(eng, Gateway(eng, client), n_workers=2, max_seconds=3.0, poll_s=0.05,
                    stop_when=lambda: _done(eng)))
    assert _done(eng)


def _done(eng):
    with eng.connect() as c:
        return c.execute(text("SELECT count(*) FROM agent_tasks WHERE status = 'done'")).scalar() == 1


def test_strategist_digest_trend_programs_payback_and_swarm(tmp_path):
    eng = setup(tmp_path)
    with eng.begin() as c:
        for i, t in enumerate(range(212, 813, 50)):  # 13 samples -> 12 kept
            c.execute(text("INSERT INTO nev_samples (tick, nev_usd, cash_usd, debt_usd, lane_breakdown_json) "
                           "VALUES (:t, :n, 1000000, 0, '{}')"), {"t": t, "n": 7_000_000 + 1000 * i})
        c.execute(text("UPDATE telemetry SET orbital_compute_revenue_usd = 168000 WHERE tick = 812"))
        add_telemetry(c, 782)
        c.execute(text("UPDATE telemetry SET orbital_compute_revenue_usd = 0 WHERE tick = 782"))
        c.execute(text("""INSERT INTO payback_rows (row_id, tick, lane, option_key, capex_usd, revenue_per_tick_usd,
                          payback_ticks, inputs_json) VALUES
                          ('p1', 810, 'b_compute', 'second_pad_dish_n2', 900000, 1700, 520, '{}'),
                          ('p2', 810, 'b_compute', 'cluster_leo_duty0.43', 1200000, 5600, 212, '{}'),
                          ('p3', 810, 'c_energy', 'power_leo', 1500000, 0, NULL, '{}'),
                          ('p0', 700, 'b_compute', 'stale_row', 1, 1, 1, '{}')"""))
        c.execute(text("UPDATE payback_rows SET inputs_json=:p WHERE tick=810"),
                  {"p": json.dumps({"market_valid": {"source": "macro@809", "value": True}})})
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                          status, created_ms) VALUES
                          ('sha256:aa', 'flight', 'ascent', 'base', 's', '{}', '{"destination_node":"leo_return"}', 'released', 3),
                          ('sha256:bb', 'flight', 'ascent', 'p9', 's', '{}', '{}', 'qualifying', 2),
                          ('sha256:cc', 'flight', 'ascent', 'draft', 's', '{}', '{}', 'draft', 1),
                          ('sha256:dd', 'site', 'site', 'fdir', 's', '{}', '{}', 'released', 4)"""))
        c.execute(text("""INSERT INTO approvals (approval_id, rule_id, intent_ref, summary, requested_tick, deadline_tick,
                          status) VALUES ('A-1', 'R3', 'calibration:CAL-1', 'Lock CAL-1', 800, 920, 'pending')"""))
        c.execute(text("""INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, detail_json,
                          created_ms) VALUES ('PB-1', 790, 'R4', 'batch', 'm:x', '{}', 1)"""))
        Spawner().request(c, "strategist.directive", "strat:t9", {"task": "Go."}, tick=812)
        txt = digest.build(c, tasks(c)[0], tick=812, epoch=1, at_ms=T0_MS)
    assert txt.count("metric:nev@") == 12 and "metric:nev_usd 7012000" in txt
    assert "metric:compute_revenue_per_tick_usd 5600" in txt
    i1, i2, i3 = (txt.index(k) for k in ("metric:payback:cluster_leo_duty0.43", "metric:payback:second_pad_dish_n2",
                                         "metric:payback:power_leo"))
    assert i1 < i2 < i3 and "stale_row" not in txt
    assert "sha256:aa released" in txt and "sha256:bb qualifying" in txt
    assert "sha256:cc" not in txt
    assert "sha256:dd released site fdir" in txt.split("(D-S4b)")[1]  # site programs have their own section
    assert "A-1 R3 Lock CAL-1 deadline 920" in txt and "R4 1" in txt
    for section in ("(D-S1)", "(D-S4)", "(D-S5)", "(D-S7)", "(D-S9a)", "(D-S9b)", "(D-S10)", "(D-S11)"):
        assert section in txt
