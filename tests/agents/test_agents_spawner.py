"""Spawner (research/10 §5 item 1; research/14 §3.0; research/13 §3.2)."""
from sqlalchemy import text

from agents_fixtures import T0_MS, add_telemetry, make_engine, release_prompt, set_tick, tasks
from ground_segment.agents.spawner import Spawner


def test_request_dedupes_on_key(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        release_prompt(c, "strategist.directive")
        first = sp.request(c, "strategist.directive", "strat:t9", {"task": "x"}, tick=812, at_ms=T0_MS)
        second = sp.request(c, "strategist.directive", "strat:t9", {"task": "x"}, tick=812, at_ms=T0_MS)
        rows = tasks(c)
    assert first is not None and second is None
    assert len(rows) == 1
    r = rows[0]
    assert (r["role"], r["kind"], r["status"], r["prompt_version"], r["model"], r["effort"]) == (
        "strategist", "directive", "queued", "v1", "claude-fable-5-2", "high")
    assert (r["built_at_tick"], r["deadline_tick"], r["priority"]) == (812, 872, 2)


def test_request_needs_an_active_prompt(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        assert Spawner().request(c, "narrator", "nar:1", {}, tick=60, at_ms=T0_MS) is None
        assert tasks(c) == []


def test_tier2_request_before_unlock_is_blocked_by_r10(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        assert Spawner().request(c, "design_bureau_worker", "db:1", {}, tick=5, at_ms=T0_MS) is None
        rows = c.execute(text("SELECT rule_id, intent_ref, source_role FROM policy_blocks")).all()
    assert [tuple(r) for r in rows] == [("R10", "spawn:db:1", "spawner")]


def _lease(c, task_id, attempts, expires_ms):
    c.execute(text("UPDATE agent_tasks SET status='leased', lease_holder='w1', lease_expires_ms=:x, attempts=:a "
                   "WHERE task_id=:t"), {"x": expires_ms, "a": attempts, "t": task_id})


def test_lease_expiry_requeues_then_fails_on_third_attempt(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        release_prompt(c, "strategist.directive")
        a = sp.request(c, "strategist.directive", "strat:t1", {}, tick=90, at_ms=T0_MS)
        b = sp.request(c, "strategist.directive", "strat:t2", {}, tick=180, at_ms=T0_MS + 1)
        _lease(c, a, 1, T0_MS + 10)
        _lease(c, b, 3, T0_MS + 10)
        requeued, failed = sp.sweep_expired(c, at_ms=T0_MS + 11)
        st = {r["task_id"]: (r["status"], r["lease_holder"]) for r in tasks(c)}
    assert (requeued, failed) == (1, 1)
    assert st[a] == ("queued", None)
    assert st[b][0] == "failed"


def test_r10_free_slots(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        release_prompt(c, "strategist.directive")
        release_prompt(c, "reviewer")
        t = sp.request(c, "strategist.directive", "strat:t1", {}, tick=90, at_ms=T0_MS)
        _lease(c, t, 1, T0_MS + 120_000)
        slots = sp.free_slots(c)
        assert slots["strategist"] == 0 and slots["engineer"] == 3 and slots["reviewer"] == 2
        for i in range(7):
            r = sp.request(c, "reviewer", f"rv:x:{i}:1", {}, tick=90, at_ms=T0_MS + i)
            _lease(c, r, 1, T0_MS + 120_000)
        slots = sp.free_slots(c)
    assert all(v == 0 for v in slots.values())  # 8 leased = global cap


def _keys(c):
    return {r["dedupe_key"]: r for r in tasks(c)}


def test_rules_strategist_cadence_and_cash(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        release_prompt(c, "strategist.directive")
        set_tick(c, 812)
        add_telemetry(c, 812, cash=500_000.0)
        sp.run_rules(c, at_ms=T0_MS)
        sp.run_rules(c, at_ms=T0_MS + 1000)
        k = _keys(c)
    assert set(k) == {"strat:t9", "strat:ev:cash:13"}
    assert k["strat:ev:cash:13"]["priority"] == 1
    assert k["strat:t9"]["priority"] == 2


def test_rules_scrub_longer_than_60_ticks(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        release_prompt(c, "strategist.directive")
        add_telemetry(c, 100, clearance="clear")
        for t in range(101, 200, 10):
            add_telemetry(c, t, clearance="scrub")
        set_tick(c, 155)
        sp.run_rules(c, at_ms=T0_MS)
        assert not any(k.startswith("strat:ev:scrub") for k in _keys(c))  # 54 ticks of scrub
        set_tick(c, 191)
        sp.run_rules(c, at_ms=T0_MS + 1)
        assert "strat:ev:scrub:3" in _keys(c)


def test_rules_engineer_triggers(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        for p in ("engineer.flight", "engineer.calibration", "engineer.site"):
            release_prompt(c, p)
        set_tick(c, 500)
        c.execute(text("""INSERT INTO qual_results (qual_id, program_hash, gate, mode, scenario, passed, status,
                          metrics_json, created_tick, created_ms) VALUES
                          ('Q-3', 'sha256:aa', 'G2', 'flight', NULL, 0, 'done', '{}', 450, 1),
                          ('Q-4', 'sha256:bb', 'G2', 'flight', NULL, 1, 'done', '{}', 450, 1),
                          ('Q-5', 'sha256:cc', 'G3', 'site', 'high_heat', 0, 'done', '{}', 490, 1),
                          ('Q-1', 'sha256:old', 'G1', 'flight', NULL, 0, 'done', '{}', 10, 1)"""))
        c.execute(text("""INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, payload_json)
                          VALUES ('flt-0007', 480, 'asm-1', 'ascent', 'rud', 'max-q', '{}'),
                                 ('flt-0008', 490, 'asm-2', 'ascent', 'success', '', '{}')"""))
        c.execute(text("""INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json,
                          constants_json, verdict, created_ms) VALUES ('CAL-1', 'qual:Q-9', 'TR-4', '{}', '{}',
                          'out_of_tolerance', 1)"""))
        c.execute(text("""INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json,
                          created_ms, updated_ms) VALUES ('AC-asm-9', 'asset_care', 'assembly:asm-9', 'DEGRADED',
                          495, '{}', 1, 1)"""))
        sp.run_rules(c, at_ms=T0_MS)
        k = _keys(c)
    assert "fe:sha256:aa:G2" in k and k["fe:sha256:aa:G2"]["kind"] == "param_patch"
    assert "fe:sha256:bb:G2" not in k
    assert "fe:sha256:old:G1" not in k  # older than the card's 300-tick deadline
    assert "fe:flight:flt-0007" in k and "fe:flight:flt-0008" not in k
    assert k["fe:flight:flt-0007"]["priority"] == 1 and k["fe:sha256:aa:G2"]["priority"] == 2
    assert k["cal:CAL-1"]["kind"] == "calibration_diagnosis" and k["cal:CAL-1"]["priority"] == 1
    assert k["se:q:sha256:cc:high_heat"]["mode"] == "site"
    assert k["se:asm-9:8"]["priority"] == 0


def test_rules_reviewer_for_human_program_at_sweep_ok(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        release_prompt(c, "reviewer")
        set_tick(c, 300)
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json,
                          envelope_json, patch_ref, status, created_ms) VALUES
                          ('sha256:9f', 'flight', 'ascent', 'base', 'src', '{}', '{}', 'human:1', 'qualifying', 1)"""))
        c.execute(text("""INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json,
                          created_ms, updated_ms) VALUES ('QP-1', 'qualify_program', 'program:sha256:9f', 'SWEEP_OK',
                          290, '{}', 1, 1)"""))
        sp.run_rules(c, at_ms=T0_MS)
        k = _keys(c)
    assert set(k) == {"rv:program:sha256:9f:1"}
    assert k["rv:program:sha256:9f:1"]["kind"] == "review"


def test_rules_narrator_only_when_released(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        set_tick(c, 125)
        sp.run_rules(c, at_ms=T0_MS)
        assert _keys(c) == {}
        release_prompt(c, "narrator")
        sp.run_rules(c, at_ms=T0_MS + 1)
        k = _keys(c)
    assert set(k) == {"nar:2"} and k["nar:2"]["priority"] == 3


def test_rules_wait_for_the_stream(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        release_prompt(c, "strategist.directive")
        Spawner().run_rules(c, at_ms=T0_MS)  # no stream_cursor row yet
        assert tasks(c) == []


def _poll(clock_or_spawner, seconds, *, tick0=100, t0_ms=T0_MS, catch_up=0, conn=None):
    """1-second polls of a server that ticks every 2.5 s; `catch_up` ticks arrive at once after the first poll."""
    for s in range(seconds + 1):
        tick = tick0 + (catch_up if s >= 1 else 0) + int(s / 2.5)
        if conn is None:
            clock_or_spawner.observe(t0_ms + s * 1000, tick)
        else:
            set_tick(conn, tick)
            clock_or_spawner.run_rules(conn, at_ms=t0_ms + s * 1000)


def test_tick_clock_measures_the_server_rate():
    from ground_segment.agents.spawner import TickClock
    clk = TickClock()
    _poll(clk, 50)
    assert clk.tick_ms() == 1000  # under 60 s of normal steps: research/14's 1 tick/s
    clk = TickClock()
    _poll(clk, 90, catch_up=60)  # a restart: stale cursor, then 60 ticks of catch-up in one poll
    assert clk.tick_ms() == 2500
    assert clk.ticks_for_seconds(90) == 36 and clk.ticks_for_seconds(60) == 24


def test_tick_clock_ignores_a_pause():
    from ground_segment.agents.spawner import TickClock
    clk = TickClock()
    _poll(clk, 70)
    clk.observe(T0_MS + 100_000, 130)  # 30 s with no tick (server paused), then one tick
    _poll(clk, 30, tick0=130, t0_ms=T0_MS + 100_000)
    assert clk.tick_ms() == 2500


def test_cadence_keys_follow_the_measured_tick_rate(tmp_path):
    eng = make_engine(tmp_path)
    sp = Spawner()
    with eng.begin() as c:
        release_prompt(c, "strategist.directive")
        release_prompt(c, "narrator")
        _poll(sp, 75, conn=c)
        keys = set(_keys(c))
    # at the 1 tick/s default: strat:t1 (100 // 90); once 2.5 s ticks are measured (60 s in, tick 124):
    # strat:t3 (124 // 36) and nar:5 (124 // 24). Nothing in between: the estimate does not drift.
    assert {k for k in keys if k.startswith("strat:")} == {"strat:t1", "strat:t3"}
    assert "nar:5" in keys


def test_tick_clock_survives_a_paced_backfill_and_stays_latched():
    from ground_segment.agents.spawner import TickClock
    clk = TickClock()
    for s in range(20):  # after a restart ingest backfills old ticks, 2 per poll, for 20 s
        clk.observe(T0_MS + s * 1000, 1000 + 2 * s)
    seen = set()
    for s in range(240):  # then 4 minutes of live 2.5 s ticks
        clk.observe(T0_MS + 20_000 + s * 1000, 1040 + int(s / 2.5))
        if s >= 70:
            seen.add(clk.tick_ms())
    assert seen == {2500}  # one value once measured: the cadence buckets never move
    for s in range(240, 600):  # the server slows to 5 s ticks: a real change re-latches
        clk.observe(T0_MS + 20_000 + s * 1000, 1136 + int((s - 240) / 5))
    assert clk.tick_ms() == 5000
