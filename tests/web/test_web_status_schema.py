"""S5 /status against the research/13 section 11 JSON schema (draft 2020-12).

The schema is read from research/13 itself, so a contract change shows up here at once.

    .venv/bin/python -m pytest -q tests/web/test_web_status_schema.py
"""
import json
import pathlib
import re

import jsonschema
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.web import app as web

NOW = 1_800_000_000_000
CONTRACT = pathlib.Path(__file__).resolve().parents[2] / "research" / "13-contracts-and-schemas.md"


def _schema() -> dict:
    section = CONTRACT.read_text().split("## 11. `/status` JSON schema", 1)[1]
    block = re.search(r"```json\n(.*?)\n```", section, re.S).group(1)
    return json.loads(block)


SCHEMA = _schema()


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


def _validate(body):
    jsonschema.Draft202012Validator(SCHEMA).validate(body)


def test_empty_db_matches_contract(client):
    _validate(client.get("/status").json())


ROWS = [
    ("INSERT INTO stream_packets VALUES (3, 120, 1907, 'tick', '{}', :now, 'ws')", {}),
    ("INSERT INTO nev_samples VALUES (1906, 4100000, 3200000, 0, 900000, 1200, 0, '{\"b_compute\": 1200.0}')", {}),
    ("INSERT INTO nev_samples VALUES (1907, 4101000, 3201000, 0, 900000, 2013, 0, '{\"b_compute\": 2013.0}')", {}),
    ("INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json, created_ms, updated_ms) "
     "VALUES ('LM-001', 'launch_mission', 'asm_starter_lifter_1', 'LAUNCHED', 1900, '{}', :now, :now)", {}),
    ("INSERT INTO mission_events VALUES ('LM-001', 1, 1900, 'FUELED', 'LAUNCHED', 'receipt', 'receipt:3:118', NULL, '{}', :now)", {}),
    ("INSERT INTO assembly_telemetry (assembly_id, tick, stream_epoch, label, node_id, link_tier, shape, health, bus_temp_k, payload_json) "
     "VALUES ('asm_starter_lifter_1', 1907, 3, NULL, 'leo_return', 'high_gain_pass', 'full', 0.98, 291.0, '{}')", {}),
    ("INSERT INTO qual_results VALUES ('Q-1', 'abc123', 'G2', 'flight', NULL, 1, 'done', 'twin:TR-1', '{}', 0, 1800, :now)", {}),
    ("INSERT INTO twin_calibrations VALUES ('CAL-1', 'qual:Q-2', 'TR-2', '{\"violations\": [\"max_q\"]}', '{}', 'out_of_tolerance', NULL, NULL, :now)", {}),
    ("INSERT INTO agent_tasks (task_id, role, kind, priority, dedupe_key, brief_json, prompt_id, prompt_version, model, effort, "
     "built_at_tick, status, created_ms) VALUES ('T-1', 'strategist', 'directive', 1, 'd1', '{}', 'strategist', 'v1', "
     "'claude-fable-5-2', 'high', 1800, 'done', :now)", {}),
    ("INSERT INTO agent_calls (call_id, task_id, role, model, effort, prompt_version, in_tok, out_tok, cache_read_tok, "
     "cache_write_tok, cost_usd, usage_json, latency_ms, created_ms, cache_miss_reason) VALUES ('AC-1', 'T-1', 'strategist', "
     "'claude-fable-5-2', 'high', 'v1', 100, 50, 900, 0, 0.12, '{}', 4200, :now, 'system')", {}),
    ("INSERT INTO reviews VALUES ('RV-1', 'T-2', 'program', 'P-1', 'pass', 'pass', 1, 1, '[]', '[]', 'approve', 0, :now)", {}),
    ("INSERT INTO agent_messages VALUES ('MSG-1', 1906, 'strategist', 'engineer', 'ask', 'T-1', '[\"qual:Q-1\"]', 'Check G3.', NULL, :now)", {}),
    ("INSERT INTO canary_results VALUES ('CR-1', 'C1', 'ci', 'batch:x', 'policy', 'policy', 1, '{}', :now)", {}),
    ("INSERT INTO lessons VALUES ('L-1', 'T-1', 'engineer', 'Pitch over later.', '[\"flight:f1\"]', '[]', 'active', 1, :now, :later)", {}),
    ("INSERT INTO narrator_log VALUES ('N-1', 1907, 'info', 'Liftoff.', '[]', 'deterministic', :now)", {}),
    ("INSERT INTO prompts VALUES ('strategist', 'v1', 1, 'claude-fable-5-2', 'high', 'sys', '{}', 'deadbeef', :now)", {}),
    ("INSERT INTO predictions (prediction_id, kind, subject_ref, metric, unit, lo_value, hi_value, basis_ref, made_tick, made_ms, "
     "status, observed_value, observed_ref, observed_tick, graded_tick, graded_ms) VALUES ('PR-1', 'flight', 'LM-001', "
     "'apoapsis_km', 'km', 402, 431, 'twin:TR-1', 1890, :now, 'hit', 418.2, 'flight:f1', 1905, 1906, :now)", {}),
    ("INSERT INTO predictions (prediction_id, kind, subject_ref, metric, unit, lo_value, hi_value, basis_ref, made_tick, made_ms, "
     "status) VALUES ('PR-2', 'asset_revenue', 'asm_kit', 'revenue_per_tick_usd', 'usd_per_tick', 800, 1200, 'calc:E2', 1895, :now, 'open')", {}),
    ("INSERT INTO go_polls VALUES ('GP-1', 'LM-001', 1880, 'hold', '[]', '[]', 'caution', NULL, :now)", {}),
    ("INSERT INTO go_polls VALUES ('GP-2', 'LM-001', 1890, 'go', '[{\"station\": \"lint\", \"vote\": \"go\", \"ref\": \"qual:Q-1\"}]', "
     "'[\"PR-1\"]', 'clear', 3.1, :now)", {}),
    ("INSERT INTO chaos_drills (drill_id, target, fencing_before, fencing_after, downtime_ms, duplicate_actions, verdict, created_ms) "
     "VALUES ('KD-1', 'daemon', 7, 8, 4200, 0, 'pass', :now)", {}),
]


def test_populated_db_matches_contract_and_values(client, engine):
    with engine.begin() as c:
        for sql, extra in ROWS:
            c.execute(text(sql), {"now": NOW, "later": NOW + 60_000, **extra})
        db.advance_cursor(c, 3, 120, 1907, at_ms=NOW - 500)
        db.acquire_lease(c, "daemon", "gs-test:41:1", ttl_ms=5000, at_ms=NOW)
    body = client.get("/status").json()
    _validate(body)
    assert body["healthy"] is True
    assert body["active_workflows"] == 1
    assert body["nev"]["series"] == [[1906, 4100000.0], [1907, 4101000.0]]
    assert body["revenue"] == {"per_tick_by_lane": {"b_compute": 813.0}, "compute_cum_usd": 2013.0, "power_cum_usd": 0.0}
    assert body["fleet"][0]["workflow_state"] == "LAUNCHED"
    assert body["calibration"] == {"calibration_id": "CAL-1", "verdict": "out_of_tolerance", "violations": ["max_q"]}
    assert body["swarm"]["tasks_by_role"]["strategist"]["done"] == 1
    assert body["swarm"]["reviewer_approval_rate"] == 1.0
    assert body["swarm"]["cache"]["strategist"]["read_share"] == pytest.approx(0.9)
    assert body["canaries"]["types_caught"] == 1
    cs = body["called_shots"]
    assert (cs["registered"], cs["graded"], cs["hits"], cs["open"], cs["hit_rate"]) == (2, 1, 1, 1, 1.0)
    gp = body["go_poll"]
    assert (gp["polls"], gp["go"], gp["hold"], gp["nogo_caught"], gp["launches_after_go"]) == (2, 1, 1, 1, 1)
    assert gp["latest"]["votes"] == [{"station": "lint", "vote": "go", "ref": "qual:Q-1"}]
    assert body["chaos"]["last"]["verdict"] == "pass"


def test_go_poll_counts_each_mission_once(client, engine):
    """go, hold, go, then LAUNCHED and FAILED: one launch after GO and one failure, not two."""
    with engine.begin() as c:
        for pid, tick, dec in (("GP-1", 10, "go"), ("GP-2", 11, "hold"), ("GP-3", 12, "go")):
            c.execute(text("INSERT INTO go_polls VALUES (:p, 'LM-1', :t, :d, '[]', '[]', 'clear', NULL, :n)"),
                      {"p": pid, "t": tick, "d": dec, "n": NOW + tick})
        for seq, tick, st in ((1, 13, "LAUNCHED"), (2, 20, "FAILED")):
            c.execute(text("INSERT INTO mission_events VALUES ('LM-1', :s, :t, 'X', :st, 'receipt', NULL, NULL, '{}', :n)"),
                      {"s": seq, "t": tick, "st": st, "n": NOW})
    gp = client.get("/status").json()["go_poll"]
    assert (gp["launches_after_go"], gp["failures_after_go"], gp["nogo_caught"]) == (1, 1, 1)
