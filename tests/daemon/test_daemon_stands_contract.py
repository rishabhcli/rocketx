"""S1 test-stand runner against the research/13 section 5.1 stand table, beyond the basics in test_daemon_stands.py:
the write-ahead row is visible to the sim before the request lands, gateway errors count as an unknown charge,
every not-run outcome raises an alert, and R8 counts unknown charges at the full fee. All HTTP is a MockTransport."""
import json
import logging

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import policy, stands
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


def runner(engine, handler, enabled=True):
    http = httpx.Client(base_url="https://sim.test", transport=httpx.MockTransport(handler))
    return StandRunner(engine, http, dispatch_enabled=enabled)


def go(r, kind="autonomy", fencing=1):
    return r.run(mission_id="QP-1", kind=kind, program_hash="sha256:fdir", body=BODY, label="high_heat",
                 tick=100, fencing_token=fencing)


def test_write_ahead_row_exists_before_the_request_is_observed(engine):
    seen_rows = []

    def handler(req):
        seen_rows.extend(q(engine, "SELECT stand_run_id, status, fencing_token, http_status FROM stand_runs"))
        return httpx.Response(200, json={"outcome": "survived", "min_health": 0.97})

    go(runner(engine, handler))
    assert seen_rows == [("SR-1", "submitted", 1, None)]          # committed before the call, with the lease token
    assert q(engine, "SELECT status FROM stand_runs") == [("done",)]


def test_lease_moved_after_write_ahead_aborts_the_send(engine):
    calls = []
    r = runner(engine, lambda req: calls.append(req) or httpx.Response(200, json={}))
    with engine.begin() as c:                                      # another holder took over (token 2)
        c.execute(text("UPDATE lease SET holder = 'other', fencing_token = 2"))
    out = go(r, fencing=1)
    assert calls == [] and out["status"] == "not_run"
    assert q(engine, "SELECT fencing_token, http_status, cost_usd FROM stand_runs") == [(1, None, 0.0)]


@pytest.mark.parametrize("code", [500, 502, 504])
def test_gateway_errors_are_an_unknown_charge(engine, code):
    out = go(runner(engine, lambda req: httpx.Response(code, text="upstream timeout")), kind="flight")
    assert out["status"] == "transport_unknown"
    assert q(engine, "SELECT status, http_status, cost_usd FROM stand_runs") == [("transport_unknown", code, 0.0)]
    with engine.connect() as c:                                    # R8 counts it at the full flight fee
        assert stands.stand_spend_last_hour(c, db.now_ms()) == 2000.0


@pytest.mark.parametrize("code", [401, 404, 409])
def test_other_client_errors_are_not_run(engine, code):
    out = go(runner(engine, lambda req: httpx.Response(code, json={"error": "x"})))
    assert out["status"] == "not_run"
    assert q(engine, "SELECT status, cost_usd FROM stand_runs") == [("not_run", 0.0)]


@pytest.mark.parametrize("response", [httpx.Response(402, json={"error": "insufficient_cash"}),
                                      httpx.Response(503, json={"error": "worker_timeout"}),
                                      httpx.Response(502, text="bad gateway"),
                                      httpx.Response(401, json={"error": "unauthorized"}),
                                      httpx.ConnectError("reset")])
def test_every_not_run_or_unknown_outcome_raises_an_alert(engine, caplog, response):
    def handler(req):
        if isinstance(response, Exception):
            raise response
        return response

    with caplog.at_level(logging.ERROR, logger="daemon.stands"):
        go(runner(engine, handler))
    alerts = [r for r in caplog.records if r.levelno >= logging.ERROR and "stand_alert" in r.getMessage()]
    assert len(alerts) == 1 and "SR-1" in alerts[0].getMessage()


def test_200_and_400_raise_no_alert(engine, caplog):
    with caplog.at_level(logging.ERROR, logger="daemon.stands"):
        go(runner(engine, lambda req: httpx.Response(200, json={"outcome": "survived", "min_health": 0.95})))
        go(runner(engine, lambda req: httpx.Response(400, json={"error": "compile_error"})))
    assert not [r for r in caplog.records if "stand_alert" in r.getMessage()]


def test_r8_world_counts_billed_and_unknown_runs_in_the_rolling_hour(engine):
    t = db.now_ms()
    rows = [("SR-1", "flight", "done", 2000.0, t), ("SR-2", "autonomy", "done", 750.0, t),
            ("SR-3", "flight", "transport_unknown", 0.0, t), ("SR-4", "flight", "not_run", 0.0, t),
            ("SR-5", "flight", "done", 2000.0, t - 3_700_000)]                # older than an hour
    with engine.begin() as c:
        for sid, kind, status, cost, at in rows:
            c.execute(text("INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, request_json, status, "
                           "cost_usd, created_tick, created_ms, updated_ms) VALUES (:s, :k, 'h', 'QP-1', '{}', :st, :c, "
                           "1, :t, :t)"), {"s": sid, "k": kind, "st": status, "c": cost, "t": at})
        world = policy.build_world(c, t)
    assert world["stand_spend_last_hour_usd"] == 4750.0 and world["hitl_usd_per_hour"] == 40000.0
    assert policy.evaluate({"kind": "stand_run", "stand_fee_usd": 2000.0}, {**world, "data_age_ticks": 0})["allowed"]
    world["stand_spend_last_hour_usd"] = 38500.0
    out = policy.evaluate({"kind": "stand_run", "stand_fee_usd": 2000.0}, {**world, "data_age_ticks": 0})
    assert out["rule_id"] == "R8" and out["detail"]["cap_usd"] == 40000.0
