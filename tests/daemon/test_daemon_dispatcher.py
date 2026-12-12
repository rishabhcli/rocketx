"""S1 daemon dispatcher: keys, R0 guards, fencing, HTTP outcomes and retries (research/13 sections 5.1-5.2).

All HTTP is an httpx.MockTransport: these tests never reach the sim.
"""
import json

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import dispatcher as d

FUEL = [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 415.0},
        {"kind": "spot_trade", "node_id": "earth", "commodity": "lch4", "delta_tonnes": 91.0},
        {"kind": "spot_trade", "node_id": "earth", "commodity": "lh2", "delta_tonnes": 16.0},
        {"kind": "refuel_assembly", "assembly_id": "asm_starter_lifter_1", "lox_tonnes": 414.1,
         "lch4_tonnes": 90.2, "lh2_tonnes": 15.8}]


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:
        assert db.acquire_lease(c, "daemon", "me", at_ms=1000, ttl_ms=10**12) == 1
    yield eng
    eng.dispose()


def q(engine, sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).fetchall()


def mock(responses):
    """responses: list of httpx.Response or Exception, consumed in order. Returns (client, sent bodies)."""
    sent = []
    seq = list(responses)

    def handler(req):
        sent.append(json.loads(req.content))
        r = seq.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    return httpx.Client(base_url="https://sim.test", transport=httpx.MockTransport(handler)), sent


def batch(engine, key="m:LM-H-1-0:fuel:1", actions=FUEL, fencing=1, **kw):
    with engine.begin() as c:
        d.create_batch(c, key, actions, step="fuel", attempt=1, fencing_token=fencing, mission_id="LM-H-1-0", **kw)


def disp(engine, client=None, enabled=True):
    return d.Dispatcher(engine, client, dispatch_enabled=enabled, sleep=lambda s: None)


def test_keys():
    assert d.mission_key("LM-H-1-0", "fuel", 1) == "m:LM-H-1-0:fuel:1"
    for bad in ("", "x" * 65, "m:LM H:fuel:1", "m:é:1"):
        with pytest.raises(ValueError):
            d.check_key(bad)


def test_create_batch_writes_actions_with_expected_prefixes(engine):
    actions = [{"kind": "upload_flight_software", "name": "a", "phase": "ascent", "source": "x"},
               {"kind": "build_assembly", "blueprint_id": "bp-1", "node_id": "earth_esrange", "packed": True},
               {"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1", "destination_node": "leo"}]
    batch(engine, "m:LM-H-1-0:mix:1", actions)
    batch(engine, "m:LM-H-1-0:mix:1", actions)          # idempotent
    assert q(engine, "SELECT status, canary, fencing_token FROM batches") == [("pending", 0, 1)]
    assert q(engine, "SELECT action_index, kind, expect_created_prefix FROM batch_actions ORDER BY action_index") == [
        (0, "upload_flight_software", "gnc-"), (1, "build_assembly", "kit-"), (2, "launch_transit", "tr-")]


def test_batch_size_limits(engine):
    with pytest.raises(ValueError):
        batch(engine, actions=[])
    with pytest.raises(ValueError):
        batch(engine, actions=[{"kind": "x"}] * 65)


def test_dispatch_disabled_blocks_without_http(engine):
    client, sent = mock([])
    batch(engine)
    assert disp(engine, client, enabled=False).send("m:LM-H-1-0:fuel:1", tick=10) == "blocked"
    assert sent == []
    assert q(engine, "SELECT status FROM batches") == [("blocked",)]
    assert q(engine, "SELECT rule_id, intent_ref, canary FROM policy_blocks") == [("R0-dry", "m:LM-H-1-0:fuel:1", 0)]


def test_canary_never_reaches_sim_even_when_enabled(engine):
    client, sent = mock([])
    batch(engine, "canary:C2:1")
    assert disp(engine, client).send("canary:C2:1", tick=10) == "blocked"
    assert sent == []
    assert q(engine, "SELECT rule_id, canary FROM policy_blocks") == [("R0", 1)]


def test_200_queued(engine):
    client, sent = mock([httpx.Response(200, json={"ok": True, "queued": 4, "deduplicated": False})])
    batch(engine)
    assert disp(engine, client).send("m:LM-H-1-0:fuel:1", tick=812) == "queued"
    assert sent == [{"idempotency_key": "m:LM-H-1-0:fuel:1", "actions": FUEL}]
    assert q(engine, "SELECT status, sent_tick, http_status, queued_count, queued_sends, deduplicated FROM batches") == [
        ("queued", 812, 200, 4, 1, 0)]


def test_200_deduplicated_is_sticky(engine):
    client, _ = mock([httpx.Response(200, json={"ok": True, "queued": 0, "deduplicated": True})])
    batch(engine)
    assert disp(engine, client).send("m:LM-H-1-0:fuel:1", tick=812) == "deduplicated"
    assert q(engine, "SELECT status, deduplicated, queued_sends FROM batches") == [("deduplicated", 1, 0)]


@pytest.mark.parametrize("code,status", [(400, "rejected"), (401, "failed")])
def test_400_and_401_are_not_retried(engine, code, status):
    client, sent = mock([httpx.Response(code, json={"error": "x"})])
    batch(engine)
    assert disp(engine, client).send("m:LM-H-1-0:fuel:1", tick=1) == status
    assert len(sent) == 1
    assert q(engine, "SELECT status, http_status FROM batches") == [(status, code)]


def test_retry_same_key_on_503_then_reset_then_200(engine):
    client, sent = mock([httpx.Response(503), httpx.ConnectError("reset"),
                         httpx.Response(200, json={"ok": True, "queued": 4, "deduplicated": False})])
    batch(engine)
    waits = []
    dd = d.Dispatcher(engine, client, dispatch_enabled=True, sleep=waits.append)
    assert dd.send("m:LM-H-1-0:fuel:1", tick=1) == "queued"
    assert [b["idempotency_key"] for b in sent] == ["m:LM-H-1-0:fuel:1"] * 3
    assert waits == [0.35, 0.8]


def test_429_honours_retry_after(engine):
    client, _ = mock([httpx.Response(429, json={"error": "rate_limited", "retry_after_seconds": 1}),
                      httpx.Response(200, json={"ok": True, "queued": 4, "deduplicated": False})])
    batch(engine)
    waits = []
    assert d.Dispatcher(engine, client, dispatch_enabled=True, sleep=waits.append).send(
        "m:LM-H-1-0:fuel:1", tick=1) == "queued"
    assert waits == [1.0]


def test_retries_exhausted_leaves_sent(engine):
    client, sent = mock([httpx.Response(502)] * 4)
    batch(engine)
    assert disp(engine, client).send("m:LM-H-1-0:fuel:1", tick=1) == "sent"
    assert len(sent) == 4
    assert q(engine, "SELECT status FROM batches") == [("sent",)]


def test_fencing_change_aborts_before_http(engine):
    client, sent = mock([])
    batch(engine, fencing=1)
    with engine.begin() as c:   # another holder took the lease: token 2
        c.execute(text("UPDATE lease SET fencing_token = 2 WHERE lease_name = 'daemon'"))
    assert disp(engine, client).send("m:LM-H-1-0:fuel:1", tick=1) == "aborted"
    assert sent == []
    assert q(engine, "SELECT status FROM batches") == [("pending",)]


def test_send_pending_only_current_fencing(engine):
    client, sent = mock([httpx.Response(200, json={"ok": True, "queued": 4, "deduplicated": False})])
    batch(engine, "m:LM-H-1-0:fuel:1", fencing=1)
    batch(engine, "m:LM-H-2-0:fuel:1", fencing=0)       # written by an older holder
    assert disp(engine, client).send_pending(tick=5, fencing_token=1) == [("m:LM-H-1-0:fuel:1", "queued")]
    assert len(sent) == 1
