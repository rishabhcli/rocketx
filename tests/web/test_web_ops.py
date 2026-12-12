"""S5 /ops: read-only view of S1's stand_runs, approvals and qualify_program missions (Catherine CP4 note)."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.web import app as web

NOW = 1_800_000_000_000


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


def _stand(c, sid, scenario, status, response, cost=750.0, http=200):
    req = {"label": f"autonomy:{scenario}", "body": {"code": "def step_site(t, m): ...", "scenario": scenario,
                                                     "ticks": 72, "seed": 42}}
    c.execute(text("INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, request_json, status, "
                   "http_status, response_json, cost_usd, created_tick, created_ms, updated_ms) VALUES (:s, 'autonomy', "
                   "'sha256:fdir', 'QP-1', :rq, :st, :h, :rs, :c, 10, :ms, :ms)"),
              {"s": sid, "rq": json.dumps(req), "st": status, "h": http,
               "rs": None if response is None else json.dumps(response), "c": cost, "ms": NOW - int(sid[3:])})


def test_ops_shows_stands_approvals_and_qualify_missions(client, engine):
    with engine.begin() as c:
        _stand(c, "SR-1", "high_heat", "done", {"outcome": "survived", "min_health": 0.97})
        _stand(c, "SR-2", "cme_storm", "done", {"result": {"outcome": "lost", "min_health": 0.2}})
        _stand(c, "SR-3", "kessler_debris", "done", {"verdict": "ok", "health_min": 0.95})     # unknown names
        _stand(c, "SR-4", "orbital_conjunction", "submitted", None, cost=0.0, http=None)
        c.execute(text("INSERT INTO approvals (approval_id, rule_id, intent_ref, summary, requested_tick, deadline_tick, "
                       "status) VALUES ('A-1', 'R3', 'calibration:CAL-1', 'lock calibration CAL-1', 10, 910, 'pending'), "
                       "('A-2', 'R3', 'ruling:RU-1', 'old', 1, 121, 'approved')"))
        c.execute(text("INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json, "
                       "created_ms, updated_ms) VALUES ('QP-1', 'qualify_program', 'program:sha256:fdir', 'REVIEW_OK', "
                       "9, '{}', :n, :n)"), {"n": NOW})
        c.execute(text("INSERT INTO mission_events (mission_id, event_seq, tick, from_state, to_state, trigger_name, "
                       "evidence_ref, detail_json, created_ms) VALUES ('QP-1', 1, 9, 'SWEEP_OK', 'REVIEW_OK', 'g2r', "
                       "'qual:Q-7', '{}', :n)"), {"n": NOW})
    ops = client.get("/ops").json()
    by_id = {s["stand_run_id"]: s for s in ops["stands"]}
    assert by_id["SR-1"]["scenario"] == "high_heat" and by_id["SR-1"]["passed"] is True
    assert by_id["SR-1"]["outcome"] == "survived" and by_id["SR-1"]["min_health"] == 0.97
    assert by_id["SR-2"]["passed"] is False and by_id["SR-2"]["outcome"] == "lost"
    assert by_id["SR-3"]["fields_recognised"] is False and by_id["SR-3"]["response_keys"] == ["health_min", "verdict"]
    assert by_id["SR-4"]["passed"] is None and by_id["SR-4"]["status"] == "submitted"
    assert ops["stand_spend_usd"] == 2250.0
    assert "code" not in json.dumps(ops["stands"])                    # never echo program source
    assert [a["approval_id"] for a in ops["approvals"]] == ["A-1"]
    assert ops["approvals"][0]["command"] == "python -m tools.admin approvals approve A-1"
    assert ops["qualify"][0]["mission_id"] == "QP-1" and ops["qualify"][0]["evidence_ref"] == "qual:Q-7"


def test_ops_empty_db(client):
    assert client.get("/ops").json() == {"stands": [], "stand_spend_usd": 0.0, "approvals": [], "qualify": []}
