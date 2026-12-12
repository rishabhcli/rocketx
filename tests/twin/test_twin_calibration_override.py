"""A human-approved calibration:CAL-n row locks that calibration even when its verdict is out_of_tolerance.

Live, CAL-1 (tick 3505) was out of tolerance on SECO time and periapsis, conservative on every safety metric, and its
proposal CP-1 flagged a twin code defect, so no reviewed proposal could ever raise its approval. The automatic paths
(daemon/approvals.py) only raise rows for within_tolerance calibrations or reviewed proposals, so an approved row for
an out_of_tolerance calibration is a deliberate operator override."""
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import text

from ground_segment.common.db import now_ms
from ground_segment.twin import calibrate
from ground_segment.twin.store import dispose, engine_for
from ground_segment.common.db import bootstrap


@pytest.fixture()
def db_url():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        url = f"sqlite:///{(Path(d) / 'gs.db').as_posix()}"
        bootstrap(engine_for(url))
        yield url
        dispose(url)


def _cal(c, cid, verdict, created):
    c.execute(text("INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, constants_json, "
                   "verdict, created_ms) VALUES (:c, 'qual:Q-1', 'TR-1', '{}', '{\"max_q_limit_pa\": 52000.0}', :v, :t)"),
              {"c": cid, "v": verdict, "t": created})


def _approval(c, aid, cid, status):
    c.execute(text("INSERT INTO approvals (approval_id, rule_id, intent_ref, summary, requested_tick, deadline_tick, "
                   "status, decided_by, decided_ms) VALUES (:a, 'R3', :r, 'override', 1, 901, :s, 'human', :ms)"),
              {"a": aid, "r": f"calibration:{cid}", "s": status, "ms": now_ms()})


def test_human_approved_out_of_tolerance_calibration_locks(db_url):
    with engine_for(db_url).begin() as c:
        _cal(c, "CAL-1", "out_of_tolerance", 1)
        _cal(c, "CAL-2", "out_of_tolerance", 2)
        _cal(c, "CAL-3", "rejected", 3)
        _approval(c, "A-1", "CAL-1", "approved")
        _approval(c, "A-2", "CAL-2", "pending")
        _approval(c, "A-3", "CAL-3", "approved")
    assert calibrate.lock_approved(db_url) == ["CAL-1"]
    assert calibrate.latest_locked(db_url).calibration_id == "CAL-1"
    assert calibrate.lock_approved(db_url) == []
