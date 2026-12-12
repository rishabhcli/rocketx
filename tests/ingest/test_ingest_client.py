"""S1 ingest client: backfill paging, epoch change mid-backfill, lagged frames (research/13 section 4.2)."""
import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.ingest.client import Ingestor


def pulse(seq, tick=None):
    return {"seq": seq, "tick": tick or seq, "kind": "telemetry_pulse",
            "data": {"cash": 4000000.0, "credit_debt": 0.0, "assemblies": []}}


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def q(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).fetchall()


def make(engine, pages):
    """pages: callable(after_seq) -> page dict. Records every request."""
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.url.path, dict(req.url.params)))
        if req.url.path == "/v1/company/stream":
            return httpx.Response(200, json=pages(int(req.url.params["after_seq"])))
        return httpx.Response(404)

    http = httpx.Client(base_url="https://sim.test", transport=httpx.MockTransport(handler))
    return Ingestor(engine, "https://sim.test", "sr-test", http=http), calls


def test_backfill_pages_while_has_more(engine):
    def pages(after):
        if after < 1:
            return {"stream_epoch": 0, "has_more": True, "packets": [pulse(1), pulse(2)]}
        if after < 3:
            return {"stream_epoch": 0, "has_more": True, "packets": [pulse(3)]}
        return {"stream_epoch": 0, "has_more": False, "packets": []}

    ing, calls = make(engine, pages)
    assert ing.backfill() == 3
    assert [c[1]["after_seq"] for c in calls] == ["0", "2", "3"]
    assert all(c[1]["limit"] == "1000" for c in calls)
    assert q(engine, "SELECT seq, source FROM stream_packets ORDER BY seq") == [
        (1, "http_backfill"), (2, "http_backfill"), (3, "http_backfill")]


def test_backfill_duplicates_are_free(engine):
    ing, _ = make(engine, lambda after: {"stream_epoch": 0, "has_more": False, "packets": [pulse(1), pulse(2)]})
    ing.on_data(pulse(1))
    assert ing.backfill() == 1
    assert q(engine, "SELECT count(*) FROM stream_packets")[0][0] == 2


def test_backfill_epoch_change_takes_reset_path(engine):
    ing, _ = make(engine, None)
    ing.on_data(pulse(50))                         # cursor (0, 50)

    def pages(after):
        return {"stream_epoch": 3, "latest_seq": 2, "has_more": False,
                "packets": [pulse(1), pulse(2)] if after == 0 else []}

    ing.http._transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json=pages(int(req.url.params["after_seq"]))))
    ing.backfill()
    assert ing.epoch == 3
    assert q(engine, "SELECT stream_epoch, last_seq FROM stream_cursor") == [(3, 2)]
    assert q(engine, "SELECT reason FROM stream_gaps") == [("epoch_reset",)]
    assert q(engine, "SELECT stream_epoch, seq FROM stream_packets ORDER BY stream_epoch, seq") == [
        (0, 50), (3, 1), (3, 2)]


def test_lagged_frame_writes_gap_then_backfill_fills_it(engine):
    ing, calls = make(engine, lambda after: {"stream_epoch": 0, "has_more": False,
                                             "packets": [pulse(s) for s in range(after + 1, 8)]})
    ing.on_data(pulse(1))
    ing.on_lagged({"kind": "stream_lagged", "skipped": 6, "latest_seq": 7, "min_available_seq": 1})
    ing.backfill()
    assert q(engine, "SELECT reason, after_seq FROM stream_gaps") == [("lagged", 1)]
    assert q(engine, "SELECT (max(seq) - min(seq) + 1) - count(*) FROM stream_packets")[0][0] == 0
    assert q(engine, "SELECT last_seq FROM stream_cursor") == [(7,)]
