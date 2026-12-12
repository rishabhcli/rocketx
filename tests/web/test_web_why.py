"""S5 /why: an ordered checklist of what stands between us and orbit, read from the DB only."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.web import app as web

NOW = 1_800_000_000_000


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def client(engine, monkeypatch):
    monkeypatch.setattr(web, "now_ms", lambda: NOW)
    app = FastAPI()
    app.include_router(web.router)
    app.dependency_overrides[web.get_engine] = lambda: engine
    return TestClient(app)


def sql(engine, stmt, **kw):
    with engine.begin() as c:
        c.execute(text(stmt), kw)


def live_stream(engine, clearance="clear", cash=3_975_000.0):
    sql(engine, "INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json, received_ms, source) "
                "VALUES (7, 1, 100, 'telemetry_pulse', '{}', :r, 'ws')", r=NOW - 1000)
    sql(engine, "INSERT INTO telemetry (stream_epoch, tick, seq, cash_usd, credit_debt_usd, home_spaceport_id, "
                "home_clearance, home_next_clear_eta_ticks, in_transit_count, payload_json) VALUES "
                "(7, 100, 1, :c, 0, 'earth_esrange', :cl, 3, 0, '{}')", c=cash, cl=clearance)


def daemon(engine):
    with engine.begin() as c:
        db.acquire_lease(c, "daemon", "catherine:1", ttl_ms=5000, at_ms=NOW)


def flight_program(engine, status):
    sql(engine, "INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                "status, created_ms) VALUES ('sha256:asc', 'flight', 'ascent', 'ascent-v1', 'x', '{}', '{}', :st, 1)",
        st=status)


def calibration(engine):
    sql(engine, "INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, constants_json, "
                "verdict, locked_ms, created_ms) VALUES ('CAL-1', 'qual:Q-1', 'TR-1', '{}', '{}', 'locked', 5, 5)")


def mission(engine, state, last_error=None):
    sql(engine, "INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json, "
                "last_error, created_ms, updated_ms) VALUES ('LM-H-1-0', 'launch_mission', 'LM-H-1-0', :st, 90, '{}', "
                ":e, :n, :n)", st=state, e=last_error, n=NOW)


def why(client):
    return client.get("/why").json()


def checks(out):
    return {c["id"]: c["ok"] for c in out["checks"]}


def test_empty_db_blocks_on_the_stream(client):
    out = why(client)
    assert out["in_orbit"] is False
    assert out["blocking"]["id"] == "stream" and out["blocking"]["owner"] == "S1"


def test_order_of_blockers_walks_the_launch_path(client, engine):
    live_stream(engine)
    assert why(client)["blocking"]["id"] == "daemon"
    daemon(engine)
    assert why(client)["blocking"]["id"] == "flight_program"
    flight_program(engine, "qualifying")
    out = why(client)
    assert out["blocking"]["id"] == "flight_program" and "qualifying" in out["blocking"]["detail"]
    sql(engine, "UPDATE programs SET status = 'released'")
    assert why(client)["blocking"]["id"] == "calibration"
    calibration(engine)
    out = why(client)
    assert out["blocking"]["id"] == "mission"
    assert "tools.admin mission start" in out["blocking"]["fix"]


def test_dispatch_off_is_reported_from_dry_run_blocks(client, engine):
    live_stream(engine)
    daemon(engine)
    flight_program(engine, "released")
    calibration(engine)
    mission(engine, "BUILT")
    sql(engine, "INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, detail_json, created_ms) "
                "VALUES ('PB-1', 99, 'R0-dry', 'batch', 'm:LM-H-1-0:fuel:1', '{}', :n)", n=NOW)
    out = why(client)
    assert out["blocking"]["id"] == "dispatch"
    assert "DISPATCH_ENABLED=1" in out["blocking"]["fix"]


def test_held_mission_and_weather_and_go_poll(client, engine):
    live_stream(engine, clearance="caution")
    daemon(engine)
    flight_program(engine, "released")
    calibration(engine)
    mission(engine, "AWAITING_WEATHER")
    votes = [{"station": "lint", "vote": "go"}, {"station": "weather", "vote": "hold"}]
    sql(engine, "INSERT INTO go_polls (poll_id, mission_id, tick, decision, votes_json, prediction_ids_json, "
                "weather_clearance, created_ms) VALUES ('GP-1', 'LM-H-1-0', 99, 'hold', :v, '[]', 'caution', :n)",
        v=json.dumps(votes), n=NOW)
    out = why(client)
    assert out["mission_state"] == "AWAITING_WEATHER"
    assert out["blocking"]["id"] == "weather" and "caution" in out["blocking"]["detail"]   # root cause first
    go = next(x for x in out["checks"] if x["id"] == "go_poll")
    assert go["ok"] is False and "weather=hold" in go["detail"]


def test_policy_hold_names_the_rule(client, engine):
    live_stream(engine)
    daemon(engine)
    flight_program(engine, "released")
    calibration(engine)
    mission(engine, "BUILT", last_error="held by R4")
    out = why(client)
    assert out["blocking"]["id"] == "mission_hold" and "R4" in out["blocking"]["detail"]


def test_in_flight_mission_is_in_orbit_and_nothing_blocks(client, engine):
    live_stream(engine)
    daemon(engine)
    flight_program(engine, "released")
    calibration(engine)
    mission(engine, "IN_TRANSIT")
    out = why(client)
    assert out["in_orbit"] is True and out["blocking"] is None

