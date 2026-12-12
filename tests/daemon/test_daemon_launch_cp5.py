"""S1 CP5 walk on fixtures: launch_mission FUELED -> UPLOADED -> PROGRAM_BOUND -> AWAITING_WEATHER -> LAUNCHED ->
IN_TRANSIT -> ARRIVED -> COMPLETE (no payload) / DEPLOYED -> OPERATING (kit).

Receipts, playback and telemetry go through the real ingest store and the real correlator; HTTP is a MockTransport;
the twin library is a fake. Nothing reaches the sim.
"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from daemon_cp5_fixtures import (KIT, PAD, SITE_HASH, VEHICLE, FakeTwin, Sim, batch_keys, install_twin, live_catalog, make_engine,
                                 params, polls, q, release_flight, release_site, state, tick, walk_to_awaiting_weather,
                                 walk_to_fueled)
from ground_segment.daemon import go_poll
from ground_segment.daemon.executor import Executor


@pytest.fixture
def engine():
    eng = make_engine()
    yield eng
    eng.dispose()
    go_poll.set_runner(None)


def _launch_and_fly(engine, sim, mid, outcome="success"):
    tick(engine, sim)                                    # entering AWAITING_WEATHER: the live-shear sweep starts
    tick(engine, sim)                                    # sweep 50/50, every station go -> register the flight shots
    _, sent = tick(engine, sim)                          # shots registered -> go row -> launch batch
    assert sent == [(f"m:{mid}:launch:1", "queued")]
    sim.next_tick()
    sim.receipt(True, f"Launched {VEHICLE} -> sso_polar (azimuth 345.0 deg, transit tr-9f)", created_id="tr-9f")
    tick(engine, sim)                                    # -> LAUNCHED
    assert state(engine, mid) == "LAUNCHED"
    tick(engine, sim)                                    # -> IN_TRANSIT
    assert state(engine, mid) == "IN_TRANSIT"
    tick(engine, sim)                                    # no playback yet: stays
    assert state(engine, mid) == "IN_TRANSIT"
    sim.next_tick()
    sim.playback("flt-0001", outcome)
    tick(engine, sim)                                    # -> ARRIVED / FAILED


def test_cp5_walk_no_payload_to_complete(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    _launch_and_fly(engine, sim, mid)
    assert state(engine, mid) == "ARRIVED"
    tick(engine, sim)
    assert state(engine, mid) == "COMPLETE"

    keys = batch_keys(engine)
    print("\nbatch keys:", *keys, sep="\n  ")
    assert keys == [f"m:{mid}:fuel:1", f"m:{mid}:upload:1", f"m:{mid}:bind:1", f"m:{mid}:launch:1"]
    assert [a["kind"] for b in sim.sent for a in b["actions"]][-3:] == [
        "upload_flight_software", "bind_flight_software", "launch_transit"]
    upload, bind, launch = (sim.sent[i]["actions"][0] for i in (1, 2, 3))
    assert upload == {"kind": "upload_flight_software", "name": "ascent-v1", "phase": "ascent",
                      "source": "def step(telem, mem):\n    return {}\n"}
    assert bind == {"kind": "bind_flight_software", "assembly_id": VEHICLE, "phase": "ascent", "program_id": "gnc-a1"}
    assert launch == {"kind": "launch_transit", "assembly_id": VEHICLE, "destination_node": "sso_polar",
                      "launch_azimuth_deg": -15.0}
    assert q(engine, "SELECT program_hash, program_id, upload_kind, phase FROM program_uploads") == [
        ("sha256:asc1", "gnc-a1", "flight", "ascent")]

    ev = q(engine, "SELECT from_state, to_state, trigger_name, evidence_ref FROM mission_events "
                   "WHERE mission_id = :m ORDER BY event_seq", m=mid)
    print("events:", *ev, sep="\n  ")
    assert [e[1] for e in ev] == ["BUILT", "FUELED", "UPLOADED", "PROGRAM_BOUND", "AWAITING_WEATHER", "LAUNCHED",
                                  "IN_TRANSIT", "ARRIVED", "COMPLETE"]
    assert ev[5][3].startswith("receipt:7:") and ev[7][3] == "flight:flt-0001" and ev[8][3] == "flight:flt-0001"
    assert params(engine, mid)["transit_id"] == "tr-9f"

    # the sweep ran once, seeds 1-50 at the live shear on the locked calibration; its shots name the launch batch
    assert len(twin.runs) == 1
    run = twin.runs[0]
    assert run["seeds"] == list(range(1, 51)) and run["wind_shear_ms"] == 7.0 and run["calibration_id"] == "CAL-1"
    assert run["payload_mass_t"] == 0.0 and run["launch_azimuth_deg"] == -15.0 and run["destination_node"] == "sso_polar"
    assert run["program_hash"] == "sha256:asc1" and run["params"] == {"pitch_kick_deg": 3.0}
    assert run["base_source"] == "def step(telem, mem):\n    return {}\n" and run["spaceport_id"] == PAD
    assert twin.registrations == [("TR-41", f"batch:m:{mid}:launch:1")]
    assert twin.calibrations == ["CAL-1"]
    assert [(p[0], p[1], json.loads(p[2])) for p in polls(engine)] == [("GP-1", "go", ["PR-1", "PR-2", "PR-3", "PR-4"])]


def test_cp5_walk_kit_to_operating(engine, monkeypatch):
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    live_catalog(engine, risk=12.0, tick=10**6)      # a survivable orbit, never stale in this walk
    release_flight(engine)
    release_site(engine)
    mid = walk_to_awaiting_weather(engine, sim, kit=True)
    upload = sim.sent[2]["actions"]
    assert [a["kind"] for a in upload] == ["upload_flight_software", "upload_site_autonomy"]
    assert upload[1] == {"kind": "upload_site_autonomy", "name": "fdir-v1",
                         "source": "def step_site(telem, mem):\n    return {}\n"}
    assert q(engine, "SELECT program_id, upload_kind FROM program_uploads ORDER BY program_id") == [
        ("edge-f1", "site"), ("gnc-a1", "flight")]

    _launch_and_fly(engine, sim, mid)
    assert sim.sent[4]["actions"][0]["kits"] == [KIT]
    assert twin.runs[0]["payload_mass_t"] == 10.1             # kit mission: the envelope's qualified payload mass
    assert state(engine, mid) == "ARRIVED"

    _, sent = tick(engine, sim)                          # ARRIVED with a kit: one deploy batch
    assert sent == [(f"m:{mid}:deploy:1", "queued")]
    assert sim.sent[-1]["actions"] == [
        {"kind": "deploy_kit", "kit_id": KIT, "label": KIT},
        {"kind": "bind_site_autonomy", "assembly_id": KIT, "program_id": "edge-f1"},
        {"kind": "set_policy", "assembly_id": KIT, "duty_cycle": 0.6, "enabled": True}]   # envelope duty_cycle_start
    sim.next_tick()
    for s in (f"Deployed {KIT}", f"Bound edge-f1 to {KIT}", f"Policy set on {KIT}"):
        sim.receipt(True, s)
    tick(engine, sim)
    assert state(engine, mid) == "DEPLOYED"

    # revenue: flat, then rising; OPERATING only after 3 consecutive rises
    for rev in (0.0, 0.0, 800.0, 1600.0):
        sim.next_tick(revenue=rev)
        tick(engine, sim)
    assert state(engine, mid) == "DEPLOYED"
    sim.next_tick(revenue=2400.0)
    tick(engine, sim)
    assert state(engine, mid) == "OPERATING"
    ev = q(engine, "SELECT to_state, evidence_ref, detail_json FROM mission_events WHERE mission_id = :m "
                   "ORDER BY event_seq DESC LIMIT 1", m=mid)[0]
    assert ev[1].startswith("packet:7:") and json.loads(ev[2])["flight_ref"] == "flight:flt-0001"

    keys = batch_keys(engine)
    print("\nbatch keys:", *keys, sep="\n  ")
    assert keys == [f"m:{mid}:build:1", f"m:{mid}:fuel:1", f"m:{mid}:upload:1", f"m:{mid}:bind:1",
                    f"m:{mid}:launch:1", f"m:{mid}:deploy:1"]


def test_upload_skips_hashes_already_uploaded(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    release_site(engine)
    with engine.begin() as c:
        c.execute(text("INSERT INTO program_uploads (program_hash, program_id, upload_kind, phase, receipt_ref, "
                       "uploaded_tick) VALUES ('sha256:asc1', 'gnc-old', 'flight', 'ascent', 'receipt:7:5', 10)"))
    mid = walk_to_fueled(engine, sim, kit=True)
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:upload:1", "queued")]
    assert [a["kind"] for a in sim.sent[-1]["actions"]] == ["upload_site_autonomy"]


def test_both_uploaded_goes_straight_to_uploaded_then_binds_old_id(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    with engine.begin() as c:
        c.execute(text("INSERT INTO program_uploads (program_hash, program_id, upload_kind, phase, receipt_ref, "
                       "uploaded_tick) VALUES ('sha256:asc1', 'gnc-old', 'flight', 'ascent', 'receipt:7:5', 10)"))
    mid = walk_to_fueled(engine, sim)
    _, sent = tick(engine, sim)
    assert sent == [] and state(engine, mid) == "UPLOADED"
    assert q(engine, "SELECT trigger_name, evidence_ref FROM mission_events WHERE to_state = 'UPLOADED'") == [
        ("already_uploaded", "receipt:7:5")]
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:bind:1", "queued")] and sim.sent[-1]["actions"][0]["program_id"] == "gnc-old"


def test_upload_compile_error_fails_the_mission(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_fueled(engine, sim)
    tick(engine, sim)
    sim.next_tick()
    sim.receipt(False, "upload_flight_software rejected: compile error at line 3")
    tick(engine, sim)
    assert state(engine, mid) == "FAILED"
    assert q(engine, "SELECT trigger_name FROM mission_events WHERE to_state = 'FAILED'") == [("upload_partial",)]


def test_bind_retries_once_then_fails(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_fueled(engine, sim)
    tick(engine, sim)
    sim.next_tick()
    sim.receipt(True, "Uploaded", created_id="gnc-a1")
    tick(engine, sim)                                    # -> UPLOADED
    for attempt in (1, 2):
        _, sent = tick(engine, sim)
        assert sent == [(f"m:{mid}:bind:{attempt}", "queued")]
        sim.next_tick()
        sim.receipt(False, "bind_flight_software rejected: assembly busy")
        tick(engine, sim)
    assert state(engine, mid) == "FAILED"
    assert batch_keys(engine)[-2:] == [f"m:{mid}:bind:1", f"m:{mid}:bind:2"]


def test_fueled_still_holds_on_r12_without_a_locked_calibration(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine, lock=False)
    mid = walk_to_fueled(engine, sim)
    for _ in range(3):
        tick(engine, sim)
    assert state(engine, mid) == "FUELED"
    assert q(engine, "SELECT rule_id, intent_ref FROM policy_blocks") == [("R12", f"mission:{mid}:upload")]


def test_flight_failure_fails_the_mission_with_flight_evidence(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    _launch_and_fly(engine, sim, mid, outcome="rud")
    assert state(engine, mid) == "FAILED"
    assert q(engine, "SELECT trigger_name, evidence_ref FROM mission_events WHERE to_state = 'FAILED'") == [
        ("flight_rud", "flight:flt-0001")]


def test_an_older_flight_of_the_vehicle_is_not_this_launch(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    sim.playback("flt-old", "rud")                       # before the launch batch was sent
    mid = walk_to_awaiting_weather(engine, sim)
    _launch_and_fly(engine, sim, mid)
    assert state(engine, mid) == "ARRIVED"
    assert params(engine, mid)["flight_ref"] == "flight:flt-0001"


def test_kill_and_restart_in_awaiting_weather_resends_the_same_launch_key(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    tick(engine, sim)
    tick(engine, sim)
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:launch:1", "queued")]

    # kill -9 after 'sent': the restarted daemon has a fresh sweep runner and executor; the batch is pending again
    install_twin(monkeypatch, FakeTwin())
    with engine.begin() as c:
        c.execute(text("UPDATE batches SET status = 'pending' WHERE batch_id = :b"), {"b": f"m:{mid}:launch:1"})
    _, sent = tick(engine, sim, executor=Executor())
    assert sent == [(f"m:{mid}:launch:1", "deduplicated")]
    assert state(engine, mid) == "AWAITING_WEATHER"
    tick(engine, sim, executor=Executor())
    assert [k for k in batch_keys(engine) if ":launch:" in k] == [f"m:{mid}:launch:1"]
    assert [b["idempotency_key"] for b in sim.sent if ":launch:" in b["idempotency_key"]] == [f"m:{mid}:launch:1"] * 2
    assert [p[1] for p in polls(engine)] == ["go"]
    assert q(engine, "SELECT deduplicated FROM batches WHERE batch_id = :b", b=f"m:{mid}:launch:1") == [(1,)]

    # receipts from the first send still correlate to the deduplicated batch
    sim.next_tick()
    sim.receipt(True, "Launched", created_id="tr-1a")
    tick(engine, sim, executor=Executor())
    assert state(engine, mid) == "LAUNCHED"


def test_restart_while_holding_resumes_without_a_second_poll_row(engine, monkeypatch):
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    sim.next_tick(clearance="caution")
    tick(engine, sim)
    tick(engine, sim)
    assert [p[1] for p in polls(engine)] == ["hold"]
    fresh = install_twin(monkeypatch, FakeTwin())        # restart
    tick(engine, sim, executor=Executor())
    assert [p[1] for p in polls(engine)] == ["hold"]
    sim.next_tick(clearance="clear")
    tick(engine, sim, executor=Executor())
    tick(engine, sim, executor=Executor())
    assert [p[1] for p in polls(engine)] == ["hold", "go"]
    assert state(engine, mid) == "AWAITING_WEATHER" and f"m:{mid}:launch:1" in batch_keys(engine)
    assert fresh.runs == [] and len(fresh.registrations) == 1     # the persisted sweep survived the restart


def test_sweep_runs_in_a_thread_and_the_loop_keeps_ticking(engine, monkeypatch):
    gate = threading.Event()

    class SlowTwin(FakeTwin):
        def run_flight(self, program_hash, params, **kw):
            assert gate.wait(10)
            return super().run_flight(program_hash, params, **kw)

    pool = ThreadPoolExecutor(max_workers=1)
    install_twin(monkeypatch, SlowTwin(), executor=pool)
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    tick(engine, sim)                                    # starts the sweep; returns while it runs
    for _ in range(3):
        sim.next_tick()
        _, sent = tick(engine, sim)
        assert sent == []
    assert polls(engine) == [] and state(engine, mid) == "AWAITING_WEATHER"
    gate.set()
    go_poll.runner().wait(mid, "sweep", 5)
    tick(engine, sim)                                    # 50/50 -> register the shots (also off the loop thread)
    go_poll.runner().wait(mid, "shots", 5)
    _, sent = tick(engine, sim)
    pool.shutdown(wait=True)
    assert sent == [(f"m:{mid}:launch:1", "queued")]


def test_restart_while_the_sweep_runs_starts_it_again(engine, monkeypatch):
    gate = threading.Event()

    class StuckTwin(FakeTwin):
        def run_flight(self, program_hash, params, **kw):
            gate.wait(10)
            raise RuntimeError("killed")

    pool = ThreadPoolExecutor(max_workers=1)
    install_twin(monkeypatch, StuckTwin(), executor=pool)
    sim = Sim(engine)
    release_flight(engine)
    mid = walk_to_awaiting_weather(engine, sim)
    tick(engine, sim)                                    # sweep started, then the daemon dies
    fresh = install_twin(monkeypatch, FakeTwin())        # the restarted daemon's runner knows nothing of it
    tick(engine, sim, executor=Executor())               # starts the sweep again
    tick(engine, sim, executor=Executor())               # registers the shots
    _, sent = tick(engine, sim, executor=Executor())
    gate.set()
    pool.shutdown(wait=True)
    assert sent == [(f"m:{mid}:launch:1", "queued")]
    assert fresh.registrations == [("TR-41", f"batch:m:{mid}:launch:1")]


def test_drop_kit_before_upload_launches_without_kits(engine, monkeypatch):
    from ground_segment.daemon.admin import drop_kit
    twin = install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    release_flight(engine)
    release_site(engine)
    mid = walk_to_fueled(engine, sim, kit=True)
    with engine.begin() as c:
        drop_kit(c, mid)
    tick(engine, sim)                                    # drop_kit consumed at FUELED; upload: flight only
    assert [a["kind"] for a in sim.sent[-1]["actions"]] == ["upload_flight_software"]
    sim.next_tick()
    sim.receipt(True, "Uploaded", created_id="gnc-a1")
    for _ in range(3):
        tick(engine, sim)
    sim.next_tick()
    sim.receipt(True, "Bound")
    for _ in range(5):
        tick(engine, sim)
    launch = [b for b in sim.sent if ":launch:" in b["idempotency_key"]]
    assert len(launch) == 1 and "kits" not in launch[0]["actions"][0]
    assert twin.runs[0]["payload_mass_t"] == 0.0
    assert SITE_HASH not in [r[0] for r in q(engine, "SELECT program_hash FROM program_uploads")]
    assert PAD == params(engine, mid)["spaceport_id"]


def test_kit_start_duty_comes_from_the_site_envelope_then_duty_max():
    from ground_segment.daemon.launch_flight import _start_duty
    assert _start_duty({"envelope": {"duty_cycle_start": 0.6}, "params": {"duty_max": 0.8}}) == 0.6
    assert _start_duty({"envelope": {}, "params": {"duty_max": 0.8}}) == 0.8
    assert _start_duty({"envelope": {}, "params": {"duty_max": 1.4}}) == 1.0
    assert _start_duty(None) == 1.0



def test_kit_launch_refused_into_a_lethal_orbit(engine, monkeypatch):
    """The second kit died at sso_polar's 100% risk; the GO poll's orbit station now votes no_go."""
    install_twin(monkeypatch, FakeTwin())
    sim = Sim(engine)
    live_catalog(engine, risk=100.0, tick=10**6)
    release_flight(engine)
    release_site(engine)
    walk_to_awaiting_weather(engine, sim, kit=True)
    for _ in range(4):
        sim.next_tick()
        tick(engine, sim)
    assert not any(a["kind"] == "launch_transit" for b in sim.sent for a in b["actions"])
    assert any(json.loads(v)[7]["station"] == "orbit" and json.loads(v)[7]["vote"] == "no_go"
               for (v,) in q(engine, "SELECT votes_json FROM go_polls"))
