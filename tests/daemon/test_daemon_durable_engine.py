"""Durable engine face for launch_mission (research/11 §3.3, research/13 §6).

SQL stays the executor and the source of truth; DurableSync carries every launch_mission run and transition to
Durable. Only the loop thread writes missions (durable_run_id, params_json.durable_acked_seq); the push side only
reads, and an outage never blocks or rolls back the SQL engine.
"""
import json

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import durable_engine
from ground_segment.daemon.durable_engine import DurableSync
from ground_segment.daemon.workflow import SqlWorkflows


@pytest.fixture()
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


class FakeTransport:
    def __init__(self):
        self.runs: dict[str, dict] = {}
        self.steps: list[tuple[str, dict]] = []
        self.down = False

    def start_run(self, *, workflow, workflow_id, input, start_tick):
        if self.down:
            raise ConnectionError("durable down")
        self.runs.setdefault(workflow_id, {"workflow": workflow, "input": input, "start_tick": start_tick})
        return f"run-{workflow_id}"

    def append_step(self, run_id, step):
        if self.down:
            raise ConnectionError("durable down")
        self.steps.append((run_id, step))


def _start(engine, mission_id="LM-1", workflow="launch_mission"):
    with engine.begin() as c:
        SqlWorkflows().start(c, workflow, mission_id, mission_id, {"x": 1}, start_tick=10)


def _move(engine, mission_id, frm, to, tick, ev="receipt:1:5", key="m:LM-1:build:1"):
    with engine.begin() as c:
        return SqlWorkflows().checkpoint(c, mission_id, from_state=frm, to_state=to, trigger="t", tick=tick,
                                         evidence_ref=ev, idempotency_key=key, detail={"k": "v"})


def _cycle(engine, sync):
    sync.push()
    with engine.begin() as c:
        sync.persist(c)


def _mission(engine, mission_id="LM-1"):
    with engine.connect() as c:
        return dict(c.execute(text("SELECT * FROM missions WHERE mission_id = :m"), {"m": mission_id}).mappings().one())


def test_start_creates_one_durable_run_and_stores_its_id(engine):
    t = FakeTransport()
    sync = DurableSync(engine, t)
    _start(engine)
    _cycle(engine, sync)
    _cycle(engine, sync)
    assert list(t.runs) == ["LM-1"]
    assert t.runs["LM-1"]["workflow"] == "launch_mission"
    assert _mission(engine)["durable_run_id"] == "run-LM-1"


def test_every_transition_reaches_durable_once_with_evidence_and_key(engine):
    t = FakeTransport()
    sync = DurableSync(engine, t)
    _start(engine)
    _move(engine, "LM-1", "PLANNED", "BUILDING", 11)
    _cycle(engine, sync)
    _move(engine, "LM-1", "BUILDING", "FUELED", 12, ev="receipt:1:9", key="m:LM-1:fuel:1")
    _cycle(engine, sync)
    _cycle(engine, sync)
    assert [s["event_seq"] for _, s in t.steps] == [1, 2]
    first = t.steps[0][1]
    assert t.steps[0][0] == "run-LM-1"
    assert (first["from_state"], first["to_state"], first["evidence_ref"], first["idempotency_key"]) == \
        ("PLANNED", "BUILDING", "receipt:1:5", "m:LM-1:build:1")
    assert first["dedupe_key"] == "LM-1:1"
    assert json.loads(_mission(engine)["params_json"])["durable_acked_seq"] == 2


def test_only_launch_mission_runs_on_durable(engine):
    t = FakeTransport()
    sync = DurableSync(engine, t)
    _start(engine, "QP-1", workflow="qualify_program")
    _cycle(engine, sync)
    assert t.runs == {} and _mission(engine, "QP-1")["durable_run_id"] is None


def test_outage_never_blocks_sql_and_missed_steps_replay_in_order(engine):
    t = FakeTransport()
    sync = DurableSync(engine, t)
    _start(engine)
    t.down = True
    _cycle(engine, sync)
    assert _move(engine, "LM-1", "PLANNED", "BUILDING", 11) == 1      # SQL keeps advancing
    assert _move(engine, "LM-1", "BUILDING", "FUELED", 12) == 2
    _cycle(engine, sync)
    assert sync.last_error and t.steps == []
    assert _mission(engine)["state"] == "FUELED"
    t.down = False
    _cycle(engine, sync)
    assert [s["event_seq"] for _, s in t.steps] == [1, 2]
    assert sync.last_error is None


def test_restart_resumes_from_the_persisted_cursor(engine):
    t = FakeTransport()
    _start(engine)
    _move(engine, "LM-1", "PLANNED", "BUILDING", 11)
    _cycle(engine, DurableSync(engine, t))
    _move(engine, "LM-1", "BUILDING", "FUELED", 12)
    _cycle(engine, DurableSync(engine, t))                         # a new daemon process (Kill It drill)
    assert [s["event_seq"] for _, s in t.steps] == [1, 2]


def test_env_selects_the_engine_and_falls_back_to_sql_without_a_transport(monkeypatch, engine):
    monkeypatch.setenv("DURABLE_WORKFLOW_MODE", "sql")
    assert durable_engine.from_env(engine) is None
    monkeypatch.setenv("DURABLE_WORKFLOW_MODE", "durable")
    monkeypatch.delenv("DURABLE_ENDPOINT", raising=False)
    monkeypatch.delenv("DURABLE_API_KEY", raising=False)
    assert durable_engine.from_env(engine) is None                  # no key: the SQL engine runs alone
    sync = durable_engine.from_env(engine, transport=FakeTransport())
    assert isinstance(sync, DurableSync)
