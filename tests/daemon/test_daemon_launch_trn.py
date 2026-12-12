"""Live receipt 10:5022: launch_transit created_id 'trn-42762' left LM-D-72-0 in AWAITING_WEATHER after orbit."""
from ground_segment.daemon import launch_flight
from ground_segment.daemon.receipts import _pick
from ground_segment.daemon.workflow import Checkpoint

LIVE = "ORBIT ACHIEVED (flt-42761): Orbit achieved at T+521.0s: 181.7 x 337.9 km"


def _batch(created_id):
    return {"status": "confirmed", "evidence_ref": "receipt:10:5022",
            "actions": [{"kind": "launch_transit", "created_id": created_id}]}


def test_live_trn_transit_id_reaches_launched():
    steps = launch_flight._launch_outcome("LM-D-72-0", "m:LM-D-72-0:launch:1", 1, _batch("trn-42762"), {})
    assert any(isinstance(s, Checkpoint) and s.to_state == "LAUNCHED" for s in steps)


def test_fixture_tr_transit_id_still_reaches_launched():
    steps = launch_flight._launch_outcome("LM-1", "m:LM-1:launch:1", 1, _batch("tr-9f"), {})
    assert any(isinstance(s, Checkpoint) and s.to_state == "LAUNCHED" for s in steps)


def test_receipt_matches_launch_by_created_id_not_fifo():
    cands = [{"kind": "build_assembly", "expect_created_prefix": "kit-"},
             {"kind": "launch_transit", "expect_created_prefix": "tr"}]
    c, how = _pick(cands, {"created_id": "trn-42762", "ok": 1, "summary": LIVE})
    assert (c["kind"], how) == ("launch_transit", "created_id")
