"""A new lease holder adopts the old holder's in-flight batches (research/13 section 2.1 item 6, section 3.2).

After a restart or the laptop -> Azure handover the fencing token goes up by one. Batches the old holder left in
'pending' or 'sent' must be re-sent with the SAME idempotency key (the server dedupes), or the mission waits forever.
The old holder stays fenced out: its token no longer matches the lease.
"""
import json

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import dispatcher as d

FUEL = [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 1.0}]


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def _client(seen: list):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append(body["idempotency_key"])
        return httpx.Response(200, json={"queued": 1, "deduplicated": len(seen) > 1 and seen.count(seen[-1]) > 1})
    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://sim")


def _rows(engine):
    with engine.connect() as c:
        return {r.batch_id: (r.status, r.fencing_token) for r in c.execute(text(
            "SELECT batch_id, status, fencing_token FROM batches ORDER BY batch_id"))}


def test_new_holder_resends_pending_and_sent_batches_with_same_key(engine):
    with engine.begin() as c:
        assert db.acquire_lease(c, "daemon", "laptop", ttl_ms=5000, at_ms=1000) == 1
        d.create_batch(c, "m:LM-H-1-0:fuel:1", FUEL, step="fuel", attempt=1, fencing_token=1, mission_id="LM-H-1-0")
        d.create_batch(c, "m:LM-H-2-0:upload:1", FUEL, step="upload", attempt=1, fencing_token=1,
                       mission_id="LM-H-2-0")
        c.execute(text("UPDATE batches SET status = 'sent', sent_tick = 10 WHERE batch_id = 'm:LM-H-2-0:upload:1'"))
        d.create_batch(c, "canary:C2:1", FUEL, step="launch", attempt=1, fencing_token=1, canary=True)
        # the laptop dies; Azure takes the lease once it expires
        assert db.acquire_lease(c, "daemon", "azure", ttl_ms=5000, at_ms=9000) == 2

    with engine.begin() as c:
        adopted = d.adopt_inflight(c, 2)
    assert sorted(adopted) == ["m:LM-H-1-0:fuel:1", "m:LM-H-2-0:upload:1"]       # never the canary

    seen: list = []
    disp = d.Dispatcher(engine, _client(seen), dispatch_enabled=True, sleep=lambda s: None)
    sent = dict(disp.send_pending(tick=20, fencing_token=2))
    assert sent == {"m:LM-H-1-0:fuel:1": "queued", "m:LM-H-2-0:upload:1": "queued"}
    assert sorted(seen) == ["m:LM-H-1-0:fuel:1", "m:LM-H-2-0:upload:1"]           # same keys, sent once each
    rows = _rows(engine)
    assert rows["m:LM-H-1-0:fuel:1"] == ("queued", 2)
    assert rows["canary:C2:1"] == ("pending", 1)


def test_adopt_is_idempotent_and_leaves_finished_batches_alone(engine):
    with engine.begin() as c:
        db.acquire_lease(c, "daemon", "laptop", ttl_ms=5000, at_ms=1000)
        d.create_batch(c, "m:LM-H-1-0:fuel:1", FUEL, step="fuel", attempt=1, fencing_token=1)
        d.create_batch(c, "m:LM-H-1-0:build:1", FUEL, step="build", attempt=1, fencing_token=1)
        c.execute(text("UPDATE batches SET status = 'confirmed' WHERE batch_id = 'm:LM-H-1-0:build:1'"))
        db.acquire_lease(c, "daemon", "azure", ttl_ms=5000, at_ms=9000)
        assert d.adopt_inflight(c, 2) == ["m:LM-H-1-0:fuel:1"]
        assert d.adopt_inflight(c, 2) == []
    assert _rows(engine)["m:LM-H-1-0:build:1"] == ("confirmed", 1)


def test_old_holder_is_still_fenced_out_after_adoption(engine):
    with engine.begin() as c:
        db.acquire_lease(c, "daemon", "laptop", ttl_ms=5000, at_ms=1000)
        d.create_batch(c, "m:LM-H-1-0:fuel:1", FUEL, step="fuel", attempt=1, fencing_token=1)
        db.acquire_lease(c, "daemon", "azure", ttl_ms=5000, at_ms=9000)
        d.adopt_inflight(c, 2)
    seen: list = []
    stale = d.Dispatcher(engine, _client(seen), dispatch_enabled=True, sleep=lambda s: None)
    assert stale.send_pending(tick=20, fencing_token=1) == []        # nothing carries token 1 any more
    # a holder whose batch token no longer matches the lease aborts on the re-read before any HTTP
    with engine.begin() as c:
        db.acquire_lease(c, "daemon", "third", ttl_ms=5000, at_ms=20000)   # token 3: the batch's 2 is now stale
    assert stale.send("m:LM-H-1-0:fuel:1", tick=21) == "aborted"
    assert seen == []


def test_daemon_tick_adopts_on_takeover(engine):
    from ground_segment.daemon.loop import build
    with engine.begin() as c:
        db.acquire_lease(c, "daemon", "laptop", ttl_ms=5000, at_ms=1)
        d.create_batch(c, "m:LM-H-1-0:fuel:1", FUEL, step="fuel", attempt=1, fencing_token=1)
    daemon = build(engine, api_url=None, token=None, dispatch_enabled=False)   # laptop lease long expired
    out = daemon.tick_once()
    assert out["fencing"] == 2
    assert out["sent"] == [("m:LM-H-1-0:fuel:1", "blocked")]   # adopted, then R0-dry because dispatch is off here
