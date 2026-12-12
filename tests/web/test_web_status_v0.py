"""S5 /status v0 (research/10 section 9 item 1, research/13 section 11).

    .venv/bin/python -m pytest -q tests/web/test_web_status_v0.py
"""
import os
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.web import app as web

NOW = 1_800_000_000_000          # fixed clock for the tests (ms)
V0_KEYS = {"healthy", "stream_epoch", "last_seq", "last_tick", "last_packet_age_s",
           "missions", "policy", "lease"}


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


def _packets(engine, epoch, seq, tick, age_ms):
    with engine.begin() as c:
        c.execute(text("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json, received_ms, source) "
                       "VALUES (:e, :s, :t, 'tick', '{}', :r, 'ws')"),
                  {"e": epoch, "s": seq, "t": tick, "r": NOW - age_ms})
        db.advance_cursor(c, epoch, seq, tick, at_ms=NOW - age_ms)


def _lease(engine, holder="gs-test:41:1", ttl_ms=5000):
    with engine.begin() as c:
        return db.acquire_lease(c, "daemon", holder, ttl_ms=ttl_ms, at_ms=NOW)


def _mission(engine, mid, state, since):
    with engine.begin() as c:
        c.execute(text("INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, "
                       "params_json, created_ms, updated_ms) VALUES (:m, 'launch_mission', 'asm_starter_lifter_1', "
                       ":st, :since, '{}', :now, :now)"), {"m": mid, "st": state, "since": since, "now": NOW})
        c.execute(text("INSERT INTO mission_events (mission_id, event_seq, tick, from_state, to_state, trigger_name, "
                       "evidence_ref, detail_json, created_ms) VALUES (:m, 1, :since, 'PLANNED', :st, 'receipt', "
                       "'receipt:3:120', '{}', :now)"), {"m": mid, "st": state, "since": since, "now": NOW})


def test_empty_db_is_not_healthy(client):
    body = client.get("/status").json()
    assert V0_KEYS <= set(body)
    assert body["healthy"] is False
    assert body["missions"] == []
    assert body["lease"] == {"holder": "", "fencing_token": 0, "expires_in_s": 0.0}


def test_fresh_packets_and_held_lease_is_healthy(client, engine):
    _packets(engine, 3, 120, 1907, age_ms=800)
    token = _lease(engine)
    _mission(engine, "LM-001", "FUELED", 1900)
    body = client.get("/status").json()
    assert body["healthy"] is True
    assert (body["stream_epoch"], body["last_seq"], body["last_tick"]) == (3, 120, 1907)
    assert body["last_packet_age_s"] == pytest.approx(0.8)
    assert body["lease"] == {"holder": "gs-test:41:1", "fencing_token": token, "expires_in_s": 5.0}
    assert body["missions"] == [{"mission_id": "LM-001", "workflow": "launch_mission", "state": "FUELED",
                                 "state_since_tick": 1900, "last_evidence_ref": "receipt:3:120"}]
    assert body["policy"] == {"violations_attempted": 0, "violations_executed": 0,
                              "pending_approvals": 0, "halt": False}


def test_stale_packets_are_not_healthy(client, engine):
    _packets(engine, 3, 120, 1907, age_ms=12_000)
    _lease(engine)
    assert client.get("/status").json()["healthy"] is False


def test_expired_lease_is_not_healthy(client, engine):
    _packets(engine, 3, 120, 1907, age_ms=500)
    with engine.begin() as c:
        db.acquire_lease(c, "daemon", "gs-old:1:1", ttl_ms=1000, at_ms=NOW - 5000)
    body = client.get("/status").json()
    assert body["healthy"] is False
    assert body["lease"]["expires_in_s"] == 0.0


def test_violation_executed_is_counted(client, engine):
    with engine.begin() as c:
        c.execute(text("INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, detail_json, "
                       "created_ms) VALUES ('PB-1', 10, 'R3', 'batch', 'B-1', '{}', :n)"), {"n": NOW})
        c.execute(text("INSERT INTO batches (batch_id, step, attempt, actions_json, status, created_ms, updated_ms) "
                       "VALUES ('B-1', 'fuel', 1, '[]', 'queued', :n, :n)"), {"n": NOW})
        c.execute(text("UPDATE policy_params SET param_value = 1 WHERE param_name = 'halt'"))
    pol = client.get("/status").json()["policy"]
    assert pol["violations_attempted"] == 1
    assert pol["violations_executed"] == 1
    assert pol["halt"] is True


SECRET = re.compile(r"sr-|sk-ant|postgresql|password|[\w.+-]+@[\w-]+\.[\w.]+", re.I)


def test_status_never_contains_secrets(client, engine):
    _packets(engine, 3, 120, 1907, age_ms=800)
    _lease(engine)
    _mission(engine, "LM-001", "FUELED", 1900)
    assert not SECRET.search(client.get("/status").text)


def test_mission_control_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "Mission Control" in r.text and "fetch('status'" in r.text
    assert "fetch('economy'" in r.text and "fetch('ops'" in r.text
    assert "<!-- mission_control" not in r.text and "<!-- details.js" not in r.text
    artwork = client.get("/orbit.webp")
    assert artwork.headers["content-type"] == "image/webp" and artwork.content[8:12] == b"WEBP"
    assert not SECRET.search(r.text)


def test_dashboard_live_updates_and_viewport(client, engine):
    """Optional browser check. Install playwright and run playwright install chromium."""
    pw = pytest.importorskip("playwright.sync_api")
    # Route browser requests through real FastAPI responses without starting the supervisor.
    responses = {path: client.get(path) for path in ("/", "/status", "/ops", "/economy", "/orbit.webp")}
    errors = []

    def respond(route):
        response = responses[route.request.url.removeprefix("http://testserver")]
        if response is None:
            route.fulfill(status=503)
        else:
            route.fulfill(body=response.content, content_type=response.headers["content-type"])

    with pw.sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
        page = browser.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("http://testserver/**", respond)
        page.goto("http://testserver/")
        pw.expect(page.locator("#health")).to_have_text("Standby")
        _packets(engine, 3, 120, 1907, age_ms=800)
        for n in range(20):
            _mission(engine, f"LM-{n:03}", "AWAITING_WEATHER", 1900)
        responses["/status"] = client.get("/status")
        pw.expect(page.locator("#health")).to_have_text("Live")
        for width, height in [(1440, 900), (1366, 768), (390, 844), (320, 568), (812, 375)]:
            page.set_viewport_size({"width": width, "height": height})
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            overflow = page.evaluate("""() => Array.from(document.querySelectorAll(
                'html, body, header, main, section, .list, .ledger, button, footer'
            )).filter(el => el.clientHeight && (el.scrollHeight > el.clientHeight + 1 ||
                el.scrollWidth > el.clientWidth + 1)).map(el => el.id || el.outerHTML.slice(0, 80))""")
            assert not overflow, (width, height, overflow)
        page.get_by_label("Next ops page").click()
        entry = page.locator("#records button").first
        assert entry.get_attribute("data-id") != "LM-000"
        entry.click()
        pw.expect(page.locator("#item")).to_have_value(entry.get_attribute("data-id"))
        page.keyboard.press("Escape")
        good = responses["/economy"]
        responses["/economy"] = None
        pw.expect(page.locator("#finance")).to_have_attribute("data-stale", "true")
        responses["/economy"] = good
        pw.expect(page.locator("#finance")).to_have_attribute("data-stale", "false")
        assert not errors
        browser.close()


def test_economy_route_is_served_without_secrets(client, engine):
    _packets(engine, 3, 120, 1907, age_ms=800)
    r = client.get("/economy")
    assert r.status_code == 200 and isinstance(r.json(), dict)
    assert not SECRET.search(r.text)


# ---- Catherine's CP1 handoff (S1 -> S5) -----------------------------------------

def test_no_daemon_yet_fresh_packets_are_healthy(client, engine):
    """Until the daemon first writes its lease row (CP3), healthy = fresh packets only."""
    _packets(engine, 6, 525, 480, age_ms=900)
    body = client.get("/status").json()
    assert body["healthy"] is True
    assert body["lease"] == {"holder": "", "fencing_token": 0, "expires_in_s": 0.0}


def test_no_daemon_yet_stale_packets_are_not_healthy(client, engine):
    _packets(engine, 6, 525, 480, age_ms=11_000)
    assert client.get("/status").json()["healthy"] is False


def test_packet_age_uses_newest_received_ms_in_current_epoch(client, engine):
    """Age comes from stream_packets.received_ms (ticks are 2.5 s live), not the cursor's updated_ms."""
    with engine.begin() as c:
        db.advance_cursor(c, 6, 525, 480, at_ms=NOW - 30_000)          # cursor row written long ago
        for seq, age in ((524, 4000), (525, 1500)):
            c.execute(text("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json, received_ms, source) "
                           "VALUES (6, :s, 480, 'telemetry_pulse', '{}', :r, 'ws')"), {"s": seq, "r": NOW - age})
        c.execute(text("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json, received_ms, source) "
                       "VALUES (5, 999, 470, 'telemetry_pulse', '{}', :r, 'ws')"), {"r": NOW - 100})   # older epoch
    assert client.get("/status").json()["last_packet_age_s"] == pytest.approx(1.5)


def test_fleet_workflow_state_finds_the_launch_mission_by_vehicle(client, engine):
    """S1's launch missions keep subject_ref = mission_id and the vehicle in params_json.vehicle_assembly_id."""
    with engine.begin() as c:
        for a in ("asm_starter_lifter_1", "asm_idle_2"):
            c.execute(text("INSERT INTO assembly_telemetry (assembly_id, tick, stream_epoch, link_tier, shape, node_id, "
                           "payload_json) "
                           "VALUES (:a, 10, 7, 'high_gain_pass', 'full', 'earth_esrange', '{}')"), {"a": a})
        c.execute(text("INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json, "
                       "created_ms, updated_ms) VALUES ('LM-H-1-0', 'launch_mission', 'LM-H-1-0', 'AWAITING_WEATHER', "
                       "9, :p, :now, :now)"), {"p": '{"vehicle_assembly_id": "asm_starter_lifter_1"}', "now": NOW})
    fleet = {f["assembly_id"]: f["workflow_state"] for f in client.get("/status").json()["fleet"]}
    assert fleet == {"asm_starter_lifter_1": "AWAITING_WEATHER", "asm_idle_2": None}
