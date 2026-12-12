"""launch_mission FUELED -> UPLOADED -> PROGRAM_BOUND -> AWAITING_WEATHER -> LAUNCHED -> IN_TRANSIT
(research/13 section 7.2), on fixtures. HTTP is a MockTransport; nothing reaches the sim.
"""
import json

from sqlalchemy import text

from test_daemon_launch_mission import Sim, engine, program, q, start, tick  # noqa: F401  (engine is a fixture)

NOW = 10_000_000


def qual(engine, h, gate, passed=1, scenario=None, n=[0]):
    n[0] += 1
    with engine.begin() as c:
        c.execute(text("INSERT INTO qual_results (qual_id, program_hash, gate, mode, scenario, passed, status, run_ref, "
                       "metrics_json, cost_usd, created_tick, created_ms) VALUES (:id, :h, :g, 'flight', :sc, :p, "
                       "'done', NULL, '{}', 0, 1, :ms)"),
                  {"id": f"Q-{n[0]}", "h": h, "g": gate, "sc": scenario, "p": passed, "ms": n[0]})


def lock_calibration(c):
    c.execute(text("INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, constants_json, "
                   "verdict, locked_ms, created_ms) VALUES ('CAL-1', 'qual:Q-0', 'TR-0', '{}', '{}', 'locked', 5, 5)"))


def released_flight(engine, h="sha256:asc1"):
    program(engine, h, "flight", "released")
    with engine.begin() as c:
        c.execute(text("UPDATE programs SET source_text = 'def step(telem, mem):\n    return {}', name = 'ascent-v1' "
                       "WHERE program_hash = :h"), {"h": h})
        lock_calibration(c)
    for g in ("G0", "G1", "G2", "G2R", "G3"):
        qual(engine, h, g)


def to_fueled(engine, sim):
    mid = start(engine)
    tick(engine, sim)                                # PLANNED -> BUILT
    tick(engine, sim)                                # fuel batch sent
    sim.tick += 1
    for s in ("Bought lox", "Bought lch4", "Bought lh2", "Refueled"):
        sim.receipt(True, s)
    sim.pulse()
    tick(engine, sim)
    assert q(engine, "SELECT state FROM missions") == [("FUELED",)]
    return mid


def state(engine):
    return q(engine, "SELECT state FROM missions")[0][0]


def test_walk_fueled_to_in_transit(engine):
    sim = Sim(engine)
    released_flight(engine)
    mid = to_fueled(engine, sim)

    # FUELED: upload the released flight program
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:upload:1", "queued")]
    up = sim.sent[-1]["actions"]
    assert up == [{"kind": "upload_flight_software", "name": "ascent-v1", "phase": "ascent",
                   "source": "def step(telem, mem):\n    return {}"}]
    sim.tick += 1
    sim.receipt(True, "Uploaded ascent-v1", created_id="gnc-42")
    sim.pulse()
    tick(engine, sim)
    assert state(engine) == "UPLOADED"
    assert q(engine, "SELECT program_hash, program_id, upload_kind FROM program_uploads") == \
        [("sha256:asc1", "gnc-42", "flight")]

    # UPLOADED: bind it to the vehicle
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:bind:1", "queued")]
    assert sim.sent[-1]["actions"] == [{"kind": "bind_flight_software", "assembly_id": "asm_starter_lifter_1",
                                        "phase": "ascent", "program_id": "gnc-42"}]
    sim.tick += 1
    sim.receipt(True, "Bound gnc-42")
    sim.pulse()
    tick(engine, sim)                                # -> PROGRAM_BOUND -> AWAITING_WEATHER in one pass
    assert state(engine) == "AWAITING_WEATHER"

    # AWAITING_WEATHER: all nine stations go -> one go_polls row and the launch batch
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:1", "queued")]
    assert sim.sent[-1]["actions"] == [{"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1",
                                        "destination_node": "sso_polar", "launch_azimuth_deg": -15.0}]
    polls = q(engine, "SELECT poll_id, decision, votes_json, weather_clearance FROM go_polls")
    assert [(p[0], p[1], p[3]) for p in polls] == [("GP-1", "go", "clear")]
    votes = json.loads(polls[0][2])
    assert [v["station"] for v in votes] == ["lint", "twin", "sweep", "reviewer", "stand", "calibration", "weather",
                                            "policy", "budget"]
    assert all(v["vote"] == "go" for v in votes)

    sim.tick += 1
    sim.receipt(True, "Launched", created_id="tr-9")
    sim.pulse()
    tick(engine, sim)                                # -> LAUNCHED -> IN_TRANSIT
    assert state(engine) == "IN_TRANSIT"
    trail = [r[0] for r in q(engine, "SELECT to_state FROM mission_events ORDER BY event_seq")]
    assert trail == ["BUILT", "FUELED", "UPLOADED", "PROGRAM_BOUND", "AWAITING_WEATHER", "LAUNCHED", "IN_TRANSIT"]
    for _ in range(3):
        tick(engine, sim)
    assert [b["idempotency_key"] for b in sim.sent] == [f"m:{mid}:{s}:1" for s in ("fuel", "upload", "bind", "launch")]


def test_weather_caution_holds_then_goes_with_one_row_per_change(engine):
    sim = Sim(engine)
    released_flight(engine)
    to_fueled(engine, sim)
    tick(engine, sim)
    sim.tick += 1
    sim.receipt(True, "Uploaded", created_id="gnc-1")
    sim.pulse(clearance="caution")
    tick(engine, sim)
    tick(engine, sim)
    sim.tick += 1
    sim.receipt(True, "Bound")
    sim.pulse(clearance="caution")
    tick(engine, sim)
    assert state(engine) == "AWAITING_WEATHER"
    n_sent = len(sim.sent)
    for _ in range(4):                               # caution: hold, never launch, one row only
        tick(engine, sim)
    assert len(sim.sent) == n_sent
    assert q(engine, "SELECT decision, weather_clearance FROM go_polls") == [("hold", "caution")]
    weather = [v for v in json.loads(q(engine, "SELECT votes_json FROM go_polls")[0][0]) if v["station"] == "weather"]
    assert weather[0]["vote"] == "hold"
    sim.tick += 1
    sim.pulse(clearance="clear")
    _, sent = tick(engine, sim)
    assert sent[0][0].endswith(":launch:1")
    assert [r[0] for r in q(engine, "SELECT decision FROM go_polls ORDER BY tick, created_ms")] == ["hold", "go"]


def test_missing_stand_result_is_no_go_and_never_launches(engine):
    sim = Sim(engine)
    released_flight(engine)
    with engine.begin() as c:
        c.execute(text("DELETE FROM qual_results WHERE gate = 'G3'"))
    to_fueled(engine, sim)
    tick(engine, sim)
    sim.tick += 1
    sim.receipt(True, "Uploaded", created_id="gnc-1")
    sim.pulse()
    tick(engine, sim)
    tick(engine, sim)
    sim.tick += 1
    sim.receipt(True, "Bound")
    sim.pulse()
    tick(engine, sim)
    n_sent = len(sim.sent)
    tick(engine, sim)
    tick(engine, sim)
    assert len(sim.sent) == n_sent
    assert q(engine, "SELECT decision FROM go_polls") == [("no_go",)]
    stand = [v for v in json.loads(q(engine, "SELECT votes_json FROM go_polls")[0][0]) if v["station"] == "stand"]
    assert stand[0]["vote"] == "no_go"


def test_unreleased_program_holds_fueled_on_r13(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "qualifying")
    with engine.begin() as c:
        lock_calibration(c)
    mid = to_fueled(engine, sim)
    tick(engine, sim)
    tick(engine, sim)
    assert state(engine) == "FUELED"
    assert q(engine, "SELECT rule_id, intent_ref FROM policy_blocks") == [("R13", f"mission:{mid}:upload")]


def test_already_uploaded_program_skips_the_upload_batch(engine):
    sim = Sim(engine)
    released_flight(engine)
    with engine.begin() as c:
        c.execute(text("INSERT INTO program_uploads (program_hash, program_id, upload_kind, phase, receipt_ref, "
                       "uploaded_tick) VALUES ('sha256:asc1', 'gnc-old', 'flight', 'ascent', 'receipt:7:1', 1)"))
    mid = to_fueled(engine, sim)
    _, sent = tick(engine, sim)                      # FUELED -> UPLOADED with no batch, then the bind batch
    tick(engine, sim)
    assert [b["idempotency_key"] for b in sim.sent][-1] == f"m:{mid}:bind:1"
    assert sim.sent[-1]["actions"][0]["program_id"] == "gnc-old"
