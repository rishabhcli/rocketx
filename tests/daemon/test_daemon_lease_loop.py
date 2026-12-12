"""S1 daemon loop: one lease holder, fencing on takeover, no HTTP with dispatch off (research/13 sections 2, 3.2)."""
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import dispatcher as d
from ground_segment.daemon.loop import Daemon, build


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def test_single_holder_and_takeover_bumps_fencing(engine):
    with engine.begin() as c:
        assert db.acquire_lease(c, "daemon", "a", ttl_ms=5000, at_ms=1000) == 1
        assert db.acquire_lease(c, "daemon", "b", ttl_ms=5000, at_ms=2000) is None      # a still holds it
        assert db.acquire_lease(c, "daemon", "a", ttl_ms=5000, at_ms=3000) == 1         # renew keeps the token
        assert db.acquire_lease(c, "daemon", "b", ttl_ms=5000, at_ms=9000) == 2         # a expired: b takes over


def test_tick_with_dispatch_off_blocks_and_never_builds_http(engine):
    daemon = build(engine, api_url=None, token=None, dispatch_enabled=False)
    assert daemon.dispatcher.http is None
    out = daemon.tick_once()
    assert out["leader"] is True and out["fencing"] == 1
    with engine.begin() as c:
        d.create_batch(c, "m:LM-H-1-0:fuel:1", [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox",
                                                 "delta_tonnes": 1.0}], step="fuel", attempt=1, fencing_token=1)
    out = daemon.tick_once()
    assert out["sent"] == [("m:LM-H-1-0:fuel:1", "blocked")]
    with engine.connect() as c:
        assert c.execute(text("SELECT rule_id FROM policy_blocks")).fetchall() == [("R0-dry",)]


def test_second_daemon_is_not_leader(engine):
    first = build(engine, None, None, False)
    second = build(engine, None, None, False)
    second.holder = first.holder + "-other"
    assert first.tick_once()["leader"] is True
    assert second.tick_once()["leader"] is False


def test_dispatch_enabled_needs_credentials(engine):
    with pytest.raises(RuntimeError):
        build(engine, None, None, True)
