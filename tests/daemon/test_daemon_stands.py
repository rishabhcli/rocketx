"""S1 test-stand runner: write-ahead rows, the research/13 section 5.1 billing table, R0 and fencing.
Every stand call is an httpx.MockTransport: nothing reaches the sim and nothing is billed."""
import json

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import stands
from ground_segment.daemon.stands import StandRunner

BODY = {"code": "def step_site(telem, mem):\n    return {}\n", "scenario": "high_heat", "ticks": 72, "seed": 42}


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:
        assert db.acquire_lease(c, "daemon", "me", ttl_ms=10**12, at_ms=1000) == 1
    yield eng
    eng.dispose()


def q(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).fetchall()


def runner(engine, response, enabled=True, seen=None):
    def handler(req):
        if seen is not None:
            seen.append((req.url.path, json.loads(req.content)))
        if isinstance(response, Exception):
            raise response
        return response
    http = httpx.Client(base_url="https://sim.test", transport=httpx.MockTransport(handler))
    return StandRunner(engine, http, dispatch_enabled=enabled)


def go(r, kind="autonomy", fencing=1):
    return r.run(mission_id="QP-1", kind=kind, program_hash="sha256:fdir", body=BODY, label="high_heat",
                 tick=100, fencing_token=fencing)


def test_200_done_and_billed(engine):
    seen = []
    out = go(runner(engine, httpx.Response(200, json={"outcome": "survived", "min_health": 0.97}), seen=seen))
    assert out["status"] == "done" and out["stand_run_id"] == "SR-1"
    assert seen == [("/v1/company/test-stand/autonomy", BODY)]
    assert q(engine, "SELECT status, http_status, cost_usd, fencing_token, created_tick FROM stand_runs") == [
        ("done", 200, 750.0, 1, 100)]
    req = json.loads(q(engine, "SELECT request_json FROM stand_runs")[0][0])
    assert req == {"label": "high_heat", "body": BODY}


def test_flight_fee(engine):
    go(runner(engine, httpx.Response(200, json={"outcome": "success"})), kind="flight")
    assert q(engine, "SELECT kind, cost_usd FROM stand_runs") == [("flight", 2000.0)]


@pytest.mark.parametrize("code,status,cost", [(400, "done", 0.0), (402, "not_run", 0.0), (429, "not_run", 0.0),
                                              (503, "not_run", 0.0)])
def test_billing_table(engine, code, status, cost):
    go(runner(engine, httpx.Response(code, json={"error": "x", "retry_after_ticks": 3})))
    assert q(engine, "SELECT status, http_status, cost_usd FROM stand_runs") == [(status, code, cost)]


def test_transport_error_is_unknown_not_retried(engine):
    seen = []
    out = go(runner(engine, httpx.ConnectError("reset"), seen=None))
    assert out["status"] == "transport_unknown"
    assert q(engine, "SELECT count(*), status FROM stand_runs") == [(1, "transport_unknown")]


def test_dispatch_off_writes_row_and_never_calls(engine):
    seen = []
    out = go(runner(engine, httpx.Response(200, json={}), enabled=False, seen=seen))
    assert out["status"] == "not_run" and seen == []
    assert q(engine, "SELECT rule_id, intent_ref FROM policy_blocks") == [("R0-dry", "stand:SR-1")]


def test_fencing_change_aborts_before_call(engine):
    seen = []
    out = go(runner(engine, httpx.Response(200, json={}), seen=seen), fencing=99)
    assert out["status"] == "not_run" and seen == []


def test_canary_never_reaches_stand(engine):
    with pytest.raises(RuntimeError):
        runner(engine, httpx.Response(200, json={})).run(mission_id="QP-1", kind="autonomy", program_hash="h", body=BODY,
                                                         label="x", tick=1, fencing_token=1, canary=True)


def test_stale_submitted_becomes_unknown_and_r8_counts_it(engine):
    with engine.begin() as c:
        c.execute(text("INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, request_json, status, "
                       "cost_usd, created_tick, created_ms, updated_ms) VALUES ('SR-9', 'flight', 'h', 'QP-1', '{}', "
                       "'submitted', 0, 100, :t, :t)"), {"t": db.now_ms()})
        assert stands.mark_stale_submitted(c, 105) == 0
        assert stands.mark_stale_submitted(c, 110) == 1
        assert stands.stand_spend_last_hour(c, db.now_ms()) == 2000.0


def test_outcome_rules():
    done = {"status": "done", "http_status": 200}
    assert stands.outcome_passed("flight", {**done, "response_json": '{"outcome": "success"}'}) is True
    assert stands.outcome_passed("flight", {**done, "response_json": '{"outcome": "rud"}'}) is False
    assert stands.outcome_passed("autonomy", {**done, "response_json": '{"result": {"outcome": "survived", "min_health": 0.95}}'})
    assert not stands.outcome_passed("autonomy", {**done, "response_json": '{"outcome": "survived", "min_health": 0.85}'})
    assert stands.outcome_passed("flight", {"status": "done", "http_status": 400, "response_json": "{}"}) is False
    assert stands.outcome_passed("flight", {"status": "not_run", "response_json": "{}"}) is None
