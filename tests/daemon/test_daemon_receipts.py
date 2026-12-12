"""S1 daemon receipt correlation on fixture F6 (research/13 section 5.3, research/14 section 8)."""
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import dispatcher as d
from ground_segment.daemon import receipts
from ground_segment.ingest import store

F6 = [
    {"seq": 4411, "tick": 813, "kind": "action_receipt", "data": {"company_id": "co-a1b2c3", "ok": True, "summary": "Launched asm_starter_lifter_1 -> leo_return (azimuth 51.6 deg, transit tr-9f2a)", "created_id": "tr-9f2a", "tick": 813}},
    {"seq": 4412, "tick": 813, "kind": "command_queued", "data": {"command_id": "cmd-0041", "target_node": "shackleton_rim", "queued_tick": 813, "queued_for_pass_tick": 815, "execute_tick": 816}},
    {"seq": 4420, "tick": 814, "kind": "action_receipt", "data": {"company_id": "co-a1b2c3", "ok": False, "summary": "spot_trade rejected: insufficient cash", "tick": 814}},
]


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def q(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).fetchall()


def sent_batch(engine, key, actions, sent_tick, created_ms):
    with engine.begin() as c:
        d.create_batch(c, key, actions, step=key.split(":")[2], attempt=1, fencing_token=1, at_ms=created_ms)
        c.execute(text("UPDATE batches SET status = 'queued', sent_tick = :t WHERE batch_id = :b"),
                  {"t": sent_tick, "b": key})


def feed(engine, packets):
    with engine.begin() as c:
        for p in packets:
            store.ingest_packet(c, 0, p, source="ws")


def correlate(engine, tick):
    with engine.begin() as c:
        return receipts.correlate(c, tick)


def test_f6_golden(engine):
    sent_batch(engine, "m:LM-H-1-0:launch:1",
               [{"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1", "destination_node": "leo_return"}],
               sent_tick=812, created_ms=1)
    sent_batch(engine, "m:CX-D-1-0:fuel:1",
               [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 50.0}],
               sent_tick=813, created_ms=2)
    feed(engine, F6)
    out = correlate(engine, 814)
    assert out["matched"] == 2 and out["unmatched"] == []
    assert q(engine, "SELECT batch_id, receipt_seq, receipt_ok, created_id, matched_by FROM batch_actions ORDER BY batch_id") == [
        ("m:CX-D-1-0:fuel:1", 4420, 0, None, "fifo"),
        ("m:LM-H-1-0:launch:1", 4411, 1, "tr-9f2a", "created_id")]
    assert dict(q(engine, "SELECT batch_id, status FROM batches")) == {
        "m:LM-H-1-0:launch:1": "confirmed", "m:CX-D-1-0:fuel:1": "partial"}
    assert q(engine, "SELECT command_id FROM queued_commands") == [("cmd-0041",)]


def test_ok_receipt_without_created_id_skips_actions_that_expect_one(engine):
    sent_batch(engine, "m:LM-H-1-0:mix:1",
               [{"kind": "upload_flight_software", "name": "a", "phase": "ascent", "source": "x"},
                {"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 1.0}],
               sent_tick=10, created_ms=1)
    feed(engine, [{"seq": 1, "tick": 10, "kind": "action_receipt", "data": {"ok": True, "summary": "Bought 1 t lox"}}])
    correlate(engine, 10)
    assert q(engine, "SELECT action_index, receipt_seq FROM batch_actions ORDER BY action_index") == [(0, None), (1, 1)]
    assert q(engine, "SELECT status FROM batches") == [("queued",)]


def test_receipt_before_send_tick_does_not_match(engine):
    sent_batch(engine, "m:LM-H-1-0:fuel:1",
               [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 1.0}],
               sent_tick=20, created_ms=1)
    feed(engine, [{"seq": 1, "tick": 15, "kind": "action_receipt", "data": {"ok": True, "summary": "manual"}}])
    out = correlate(engine, 20)
    assert out["unmatched"] == ["receipt:0:1"]


def test_unconfirmed_after_five_ticks(engine):
    sent_batch(engine, "m:LM-H-1-0:fuel:1",
               [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 1.0}],
               sent_tick=100, created_ms=1)
    assert correlate(engine, 104)["unconfirmed"] == 0
    assert correlate(engine, 105)["unconfirmed"] == 1
    assert q(engine, "SELECT status FROM batches") == [("unconfirmed",)]


def test_correlation_is_idempotent(engine):
    sent_batch(engine, "m:LM-H-1-0:launch:1",
               [{"kind": "launch_transit", "assembly_id": "a", "destination_node": "leo_return"}],
               sent_tick=812, created_ms=1)
    feed(engine, F6[:1])
    correlate(engine, 813)
    assert correlate(engine, 813)["matched"] == 0
    assert q(engine, "SELECT count(*) FROM batch_actions WHERE receipt_seq IS NOT NULL") == [(1,)]
