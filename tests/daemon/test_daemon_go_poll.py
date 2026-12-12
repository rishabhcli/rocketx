"""S1 CP5 GO poll (research/13 section 7.2; research/15 section 5): the nine stations, the decision, one go_polls
row per change of decision, the live-shear sweep and its flight shots before the launch batch."""
import json

import pytest
from sqlalchemy import text

from daemon_cp5_fixtures import (PAD, FakeTwin, Sim, batch_keys, install_twin, make_engine, params, polls, q,
                                 release_flight, state, tick, walk_to_awaiting_weather)
from ground_segment.daemon import dispatcher, go_poll
from ground_segment.daemon.admin import halt

# ---- the stations, pure -------------------------------------------------------------------------


def _row(qid, passed=True, scenario=None):
    return {"qual_id": qid, "passed": int(passed), "scenario": scenario, "run_ref": None}


def _facts(**over):
    f = {"program_hash": "sha256:asc1",
         "quals": {"G0": [_row("Q-1")], "G1": [_row("Q-2")], "G2": [_row("Q-3")], "G2R": [_row("Q-4")],
                   "G3": [_row("Q-8"), _row("Q-7"), _row("Q-6"), _row("Q-5")]},
         "calibration": {"calibration_id": "CAL-1"},
         "weather": {"ref": "packet:7:9", "tick": 60, "home_spaceport_id": PAD, "clearance": "clear",
                     "wind_shear_ms": 7.0},
         "r6_caution_go": 0.0, "spaceport_id": PAD, "spaceport": None, "last_poll": None}
    f.update(over)
    return f


LIVE_OK = {"state": "done", "run_id": "TR-9", "passed": 50, "total": 50, "all_ok": True, "wind_shear_ms": 7.0,
           "prediction_ids": ["PR-1", "PR-2", "PR-3", "PR-4"]}
INTENT = {"kind": "batch", "step": "launch", "mission_id": "LM-H-1-0", "idempotency_key": "m:LM-H-1-0:launch:1",
          "actions": [{"kind": "launch_transit", "assembly_id": "asm_1", "destination_node": "sso_polar",
                       "launch_azimuth_deg": -15.0}], "est_cost_usd": 0.0, "committed_usd": 300000.0,
          "max_spend_usd": 1500000.0}
WORLD = {"cash_usd": 3_000_000.0, "reserve_floor_usd": 600000.0, "per_mission_cap_usd": 1500000.0,
         "home_clearance": "clear", "data_age_ticks": 0.0, "programs_released": True, "calibration_locked": True}


def _poll(facts=None, live=LIVE_OK, world=None, intent=None, prm=None):
    votes = go_poll.stations(facts or _facts(), {**WORLD, **(world or {})}, intent or INTENT, live,
                             prm or {"committed_usd": 300000.0, "max_spend_usd": 1500000.0})
    return {v["station"]: v for v in votes}, go_poll.decide(votes), votes


def test_all_go_nine_stations_in_order_with_refs():
    by, decision, votes = _poll()
    assert [v["station"] for v in votes] == list(go_poll.STATIONS)
    assert decision == "go" and {v["vote"] for v in votes} == {"go"}
    assert [v["ref"] for v in votes] == ["qual:Q-1", "qual:Q-2", "twin:TR-9", "qual:Q-4", "qual:Q-8", "CAL-1",
                                         "packet:7:9", None, None, None]   # orbit: no kit aboard -> go, no ref
    assert by["sweep"]["detail"]["g2_ref"] == "qual:Q-3"


@pytest.mark.parametrize("station,gate", [("lint", "G0"), ("twin", "G1"), ("sweep", "G2"), ("reviewer", "G2R")])
def test_gate_stations_vote_no_go_on_a_failed_or_missing_gate(station, gate):
    f = _facts()
    f["quals"][gate] = [_row("Q-99", passed=False), _row("Q-3")]          # the newest row decides
    by, decision, _ = _poll(f)
    assert by[station]["vote"] == "no_go" and by[station]["ref"] == "qual:Q-99" and decision == "no_go"
    f["quals"][gate] = []
    by, decision, _ = _poll(f)
    assert by[station]["vote"] == "no_go" and by[station]["ref"] is None and decision == "no_go"


@pytest.mark.parametrize("live,reason", [
    (None, "live-shear sweep runs when every other station is go"),
    ({"state": "running", "tick": 60}, "live-shear sweep running"),
    ({"state": "error", "error": "TwinInputError('azimuth')", "tick": 60}, "live-shear sweep error"),
    ({**LIVE_OK, "passed": 49, "all_ok": False}, "live-shear sweep 49/50"),
])
def test_sweep_station_holds_until_a_50_of_50_live_sweep(live, reason):
    by, decision, _ = _poll(live=live)
    assert by["sweep"]["vote"] == "hold" and by["sweep"]["detail"]["reason"] == reason and decision == "hold"
    if live and live.get("run_id"):
        assert by["sweep"]["ref"] == "twin:TR-9"


def test_stand_station():
    f = _facts()
    f["quals"]["G3"] = [_row("Q-20", passed=False, scenario="weather_go")] + f["quals"]["G3"]
    by, _, _ = _poll(f)
    assert by["stand"]["vote"] == "go" and by["stand"]["ref"] == "qual:Q-8"       # weather_go rows never gate
    f["quals"]["G3"][2] = _row("Q-7", passed=False)
    by, decision, _ = _poll(f)
    assert (by["stand"]["vote"], by["stand"]["ref"], decision) == ("no_go", "qual:Q-7", "no_go")
    f["quals"]["G3"] = [_row("Q-20", scenario="weather_go")]
    by, _, _ = _poll(f)
    assert by["stand"]["vote"] == "no_go" and by["stand"]["ref"] is None


def test_calibration_station_holds_without_a_lock():
    by, decision, _ = _poll(_facts(calibration=None))
    assert by["calibration"]["vote"] == "hold" and decision == "hold"


@pytest.mark.parametrize("clearance,r6v2", [("caution", 0), ("scrub", 0), ("caution", 1), ("scrub", 1), (None, 0)])
def test_weather_station_r6_v1(clearance, r6v2):
    f = _facts(r6_caution_go=float(r6v2))
    f["weather"] = {**f["weather"], "clearance": clearance}
    by, decision, _ = _poll(f)
    assert by["weather"]["vote"] == "hold" and by["weather"]["ref"] == "packet:7:9" and decision == "hold"
    assert go_poll.clearance_of(f) == (clearance or "unknown")


def test_weather_station_holds_without_a_pulse_or_away_from_the_home_pad():
    by, _, _ = _poll(_facts(weather=None))
    assert by["weather"]["vote"] == "hold" and by["weather"]["detail"]["clearance"] == "unknown"
    by, _, _ = _poll(_facts(spaceport_id="earth_kourou"))
    assert by["weather"]["vote"] == "hold" and "home pad" in by["weather"]["detail"]["reason"]


@pytest.mark.parametrize("world,rule", [({"halt": 1}, "R1"), ({"programs_released": False}, "R13"),
                                        ({"data_age_ticks": 25.0}, "R15")])
def test_policy_station_no_go_names_the_rule(world, rule):
    by, decision, _ = _poll(world=world)
    assert by["policy"]["vote"] == "no_go" and by["policy"]["ref"] == rule and decision == "no_go"
    assert by["policy"]["detail"]["rule_id"] == rule


def test_policy_station_leaves_weather_to_the_weather_station():
    by, _, _ = _poll(world={"home_clearance": "caution"})
    assert by["policy"]["vote"] == "go"


def test_budget_station_r4_r5_headroom(monkeypatch):
    by, _, _ = _poll()
    assert by["budget"]["vote"] == "go" and by["budget"]["detail"]["cash_headroom_usd"] == 2_400_000.0
    by, _, _ = _poll(intent={**INTENT, "est_cost_usd": 50000.0}, world={"cash_usd": 620000.0})
    assert by["budget"]["vote"] == "hold" and by["budget"]["detail"]["rule_id"] == "R4"
    by, decision, _ = _poll(intent={**INTENT, "est_cost_usd": 50000.0}, prm={"committed_usd": 1480000.0})
    assert by["budget"]["vote"] == "hold" and by["budget"]["detail"]["rule_id"] == "R5" and decision == "hold"


def test_no_go_beats_hold():
    f = _facts(calibration=None)
    f["quals"]["G0"] = []
    _, decision, _ = _poll(f)
    assert decision == "no_go"


# ---- the poll on fixtures ---------------------------------------------------------------------------


@pytest.fixture
def engine():
    eng = make_engine()
    yield eng
    eng.dispose()
    go_poll.set_runner(None)


def _votes(engine, poll_id):
    v = json.loads(q(engine, "SELECT votes_json FROM go_polls WHERE poll_id = :p", p=poll_id)[0][0])
    return {x["station"]: x for x in v}


def test_one_row_per_change_of_decision_not_per_tick(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    for _ in range(3):                                   # caution: hold, three ticks -> one row
        sim.next_tick(clearance="caution")
        tick(engine, sim)
    sim.next_tick(clearance="scrub")                     # still hold -> no row
    tick(engine, sim)
    with engine.begin() as c:
        halt(c, True)
    for _ in range(2):                                   # R1 -> no_go -> one row, one policy block
        sim.next_tick(clearance="clear")
        tick(engine, sim)
    with engine.begin() as c:
        halt(c, False)
    sim.next_tick()
    tick(engine, sim)                                    # every other station go: the sweep starts, no row
    assert [p[1] for p in polls(engine)] == ["hold", "no_go"]
    _, sent = tick(engine, sim)                          # 50/50 -> go -> launch
    rows = polls(engine)
    print("\ngo_polls:", *rows, sep="\n  ")
    assert [p[1] for p in rows] == ["hold", "no_go", "go"]
    assert [p[0] for p in rows] == ["GP-1", "GP-2", "GP-3"]
    assert sent == [(f"m:{mid}:launch:1", "queued")]
    assert _votes(engine, "GP-1")["weather"]["vote"] == "hold"
    assert _votes(engine, "GP-2")["policy"]["ref"] == "R1"
    assert q(engine, "SELECT weather_clearance, live_shear_ms FROM go_polls ORDER BY tick") == [
        ("caution", 7.0), ("clear", 7.0), ("clear", 7.0)]
    assert q(engine, "SELECT rule_id FROM policy_blocks WHERE rule_id = 'R1'") == [("R1",)]
    assert len(twin.runs) == 1


def test_prediction_ids_are_written_before_the_launch_batch(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    seen = []
    real = dispatcher.create_batch

    def create_batch(conn, batch_id, actions, **kw):
        if ":launch:" in batch_id:                       # at the moment the launch batch is written...
            seen.append(conn.execute(text("SELECT decision, prediction_ids_json, created_ms FROM go_polls "
                                          "WHERE mission_id = :m"), {"m": mid}).fetchall())
            seen.append(list(twin.registrations))
        return real(conn, batch_id, actions, **kw)

    monkeypatch.setattr(dispatcher, "create_batch", create_batch)
    for _ in range(3):
        tick(engine, sim)
    (go_rows, regs) = seen
    assert [(d, json.loads(p)) for d, p, _ in go_rows] == [("go", ["PR-1", "PR-2", "PR-3", "PR-4"])]
    assert regs == [("TR-41", f"batch:m:{mid}:launch:1")]
    created = q(engine, "SELECT created_ms, sent_tick FROM batches WHERE batch_id = :b", b=f"m:{mid}:launch:1")[0]
    poll = q(engine, "SELECT poll_id, tick, created_ms FROM go_polls WHERE decision = 'go'")[0]
    assert poll[2] <= created[0] and poll[1] <= created[1]
    sweep = _votes(engine, poll[0])["sweep"]
    assert (sweep["vote"], sweep["ref"], sweep["detail"]["passed"]) == ("go", "twin:TR-41", 50)


def test_sweep_under_50_of_50_holds_and_registers_nothing(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin(passed=48))
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    for _ in range(4):
        tick(engine, sim)
    assert [p[1] for p in polls(engine)] == ["hold"]
    sweep = _votes(engine, "GP-1")["sweep"]
    assert (sweep["vote"], sweep["ref"], sweep["detail"]["reason"]) == ("hold", "twin:TR-41", "live-shear sweep 48/50")
    assert not [k for k in batch_keys(engine) if ":launch:" in k]
    assert len(twin.runs) == 1 and twin.registrations == []      # same shear -> no second sweep, no shots

    twin.passed = 50                                     # the shear drops: sweep again, under the same key
    sim.next_tick(shear=4.0)
    tick(engine, sim)                                    # stale -> re-run
    tick(engine, sim)                                    # 50/50 -> shots
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:1", "queued")]
    assert [r["wind_shear_ms"] for r in twin.runs] == [7.0, 4.0]
    assert twin.registrations == [("TR-42", f"batch:m:{mid}:launch:1")]


def test_a_registration_exception_still_launches(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin(register_error=RuntimeError("ledger down")))
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    tick(engine, sim)
    tick(engine, sim)
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:1", "queued")]
    assert [(p[1], json.loads(p[2])) for p in polls(engine)] == [("go", [])]
    assert "ledger down" in _votes(engine, "GP-1")["sweep"]["detail"]["registration_error"]


def test_registration_returning_no_ids_still_launches(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin(predictions=()))
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    tick(engine, sim)
    tick(engine, sim)
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:1", "queued")] and json.loads(polls(engine)[0][2]) == []


def test_a_sweep_that_raises_holds_then_retries_after_ten_ticks(engine, monkeypatch):
    class Broken(FakeTwin):
        fail = True

        def run_flight(self, program_hash, params, **kw):
            if self.fail:
                raise ValueError("twin exploded")
            return super().run_flight(program_hash, params, **kw)

    twin = install_twin(monkeypatch, Broken())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    tick(engine, sim)                                    # starts; the job raises
    tick(engine, sim)
    assert [p[1] for p in polls(engine)] == ["hold"]
    assert "twin exploded" in _votes(engine, "GP-1")["sweep"]["detail"]["error"]
    twin.fail = False
    for _ in range(9):
        sim.next_tick()
        _, sent = tick(engine, sim)
        assert sent == []
    sim.next_tick()
    tick(engine, sim)                                    # 10 ticks later: started again
    tick(engine, sim)                                    # 50/50 -> shots
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:1", "queued")]
    assert [p[1] for p in polls(engine)] == ["hold", "go"]


def test_a_stale_sweep_is_rerun_under_the_same_key_when_no_shots_were_registered(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    sim.next_tick(clearance="caution")
    tick(engine, sim)                                    # the sweep starts at once, even while weather holds
    assert len(twin.runs) == 1 and [p[1] for p in polls(engine)] == ["hold"]
    tick(engine, sim)
    assert params(engine, mid)["live_sweep"]["run_id"] == "TR-41"
    sim.next_tick(clearance="clear", shear=7.6)          # a small move (< 1.0 m/s): still valid
    tick(engine, sim)
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:1", "queued")] and len(twin.runs) == 1


def test_a_stale_sweep_with_shots_moves_to_a_new_launch_key(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    tick(engine, sim)                                    # sweep at 7.0 m/s
    tick(engine, sim)                                    # 50/50 at GO: the shots register on launch:1...
    sim.next_tick(clearance="caution", shear=9.5)
    tick(engine, sim)                                    # ...but the weather turned and the shear moved: no launch
    assert [p[1] for p in polls(engine)] == ["hold"]
    assert params(engine, mid)["launch_attempt"] == 2 and len(twin.runs) == 2
    sim.next_tick(clearance="clear")
    tick(engine, sim)                                    # the new sweep (9.5 m/s) -> shots on launch:2
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:2", "queued")]
    assert twin.registrations == [("TR-41", f"batch:m:{mid}:launch:1"), ("TR-42", f"batch:m:{mid}:launch:2")]
    assert [r["wind_shear_ms"] for r in twin.runs] == [7.0, 9.5]
    assert [k for k in batch_keys(engine) if ":launch:" in k] == [f"m:{mid}:launch:2"]


def test_an_old_sweep_is_rerun(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    sim.next_tick(clearance="scrub")
    tick(engine, sim)
    tick(engine, sim)                                    # done at this tick
    sim.tick += go_poll.STALE_SWEEP_TICKS + 1
    sim.pulse(clearance="clear")
    tick(engine, sim)                                    # older than STALE_SWEEP_TICKS: run it again
    assert len(twin.runs) == 2
    tick(engine, sim)
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:1", "queued")]


def test_long_hold_sets_last_error_once(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    sim.next_tick(clearance="scrub")
    tick(engine, sim)
    start_tick = sim.tick
    sim.tick += 60
    sim.pulse()
    tick(engine, sim)
    assert params(engine, mid).get("last_error") is None
    sim.next_tick()
    tick(engine, sim)
    err = q(engine, "SELECT last_error FROM missions WHERE mission_id = :m", m=mid)[0][0]
    assert err == f"GO poll hold for > 60 ticks (since tick {start_tick}, GP-1)"
    assert len(polls(engine)) == 1 and state(engine, mid) == "AWAITING_WEATHER"


def test_launch_receipt_not_ok_repolls_under_a_new_key(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    for _ in range(3):
        tick(engine, sim)
    sim.next_tick()
    sim.receipt(False, "launch_transit rejected: pad weather scrub")
    tick(engine, sim)                                    # partial -> launch:2: a fresh poll, the same valid sweep
    tick(engine, sim)                                    # new shots on launch:2
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:2", "queued")]
    assert [p[1] for p in polls(engine)] == ["go", "go"]
    assert twin.registrations == [("TR-41", f"batch:m:{mid}:launch:1"), ("TR-41", f"batch:m:{mid}:launch:2")]
    assert len(twin.runs) == 1
    assert params(engine, mid)["launch_failures"] == 1



# ---- orbit station: live collision risk (two kits died at sso_polar's 100%) -------------------

def _kit_facts(risk, catalog_tick=60, pulse_tick=60):
    f = _facts()
    f.update(has_kit=True, pulse_tick=pulse_tick,
             orbit={"dest": "sso_polar", "risk_pct": risk, "debris_t": 1399.9, "catalog_tick": catalog_tick})
    return f


def test_orbit_station_blocks_kit_into_lethal_orbit():
    by, decision, _ = _poll(_kit_facts(100.0))
    assert by["orbit"]["vote"] == "no_go" and decision == "no_go" and "100.0%" in by["orbit"]["detail"]["reason"]


def test_orbit_station_go_when_low_risk_and_hold_when_stale_or_missing():
    by, _, _ = _poll(_kit_facts(12.5))
    assert by["orbit"]["vote"] == "go" and by["orbit"]["ref"] == "metric:catalog@60"
    assert _poll(_kit_facts(12.5, catalog_tick=10, pulse_tick=60))[0]["orbit"]["vote"] == "hold"
    assert _poll(_kit_facts(None))[0]["orbit"]["vote"] == "hold"
