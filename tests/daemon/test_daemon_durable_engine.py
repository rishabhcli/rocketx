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


# ---- the MCP transport (live contract probed 2026-12-12: stateless JSON-RPC, errors as isError, upsert on object_key)

import httpx

from ground_segment.daemon.durable_engine import DurableUnavailable, McpDurableTransport


def _mcp(handler):
    calls = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append((request.headers, body))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": handler(body["params"])})

    t = McpDurableTransport("https://di.example/v1/mcp", "dik_test", "prj_1",
                            client=httpx.Client(transport=httpx.MockTransport(wrapped)))
    return t, calls


def _ok(obj):
    return {"content": [{"type": "text", "text": json.dumps(obj)}]}


def test_start_run_creates_an_undertaking_and_returns_its_id():
    t, calls = _mcp(lambda p: _ok({"type": "undertaking", "id": "und_1"}))
    assert t.start_run(workflow="launch_mission", workflow_id="LM-1", input={"params": {}}, start_tick=10) == "und_1"
    headers, body = calls[0]
    assert headers["authorization"] == "Bearer dik_test" and headers["di-project"] == "prj_1"
    assert body["method"] == "tools/call" and body["params"]["name"] == "di_undertaking_create"
    args = body["params"]["arguments"]
    assert args["kind"] == "run" and args["metadata"]["mission_id"] == "LM-1" and "LM-1" in args["title"]


def test_append_step_upserts_a_checkpoint_keyed_by_the_dedupe_key():
    t, calls = _mcp(lambda p: _ok({"id": "und_1.ckp.LM-1.event.3"}))
    t.append_step("und_1", {"workflow_id": "LM-1", "event_seq": 3, "from_state": "BUILT", "to_state": "FUELED",
                            "trigger": "fuel_receipts", "evidence_ref": "receipt:10:5", "idempotency_key": "m:LM-1:fuel:1",
                            "dedupe_key": "LM-1:3"})
    args = calls[0][1]["params"]["arguments"]
    assert calls[0][1]["params"]["name"] == "di_cache_upsert"
    assert args["undertaking_id"] == "und_1" and args["object_key"] == "LM-1:3" and args["object_type"] == "checkpoint"
    assert args["issuer_class"] == "assistant_commitment"          # verified_receipt needs a connector receipt (live 403)
    assert args["evidence_refs"] == ["receipt:10:5", "m:LM-1:fuel:1"]
    assert args["title"] == "BUILT -> FUELED (fuel_receipts)"
    assert args["status"] == "written"                              # live 400: checkpoint status is written|restored


def test_an_iserror_result_raises_instead_of_passing_silently():
    t, _ = _mcp(lambda p: {"content": [{"type": "text", "text": "Control Plane HTTP 403 authority_denied"}],
                           "isError": True})
    with pytest.raises(DurableUnavailable):
        t.start_run(workflow="launch_mission", workflow_id="LM-1", input={}, start_tick=1)


def test_credentials_come_from_env_else_from_the_space_race_whoami(monkeypatch):
    for k in ("DURABLE_API_KEY", "DURABLE_ENDPOINT", "DURABLE_PROJECT_ID", "DURABLE_MCP_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SPACERACE_API_URL", "https://sr.example")
    monkeypatch.setenv("SPACERACE_API_TOKEN", "sr-x")
    seen = []

    def whoami(request):
        seen.append(request.headers["authorization"])
        return httpx.Response(200, json={"company_id": "co-1", "durable_intelligence": {
            "api_key": "dik_w", "api_url": "https://di.example", "mcp_url": "https://di.example/v1/mcp",
            "project_id": "prj_w", "bound": True}})

    creds = durable_engine.credentials(client=httpx.Client(transport=httpx.MockTransport(whoami)))
    assert creds == {"api_key": "dik_w", "mcp_url": "https://di.example/v1/mcp", "project_id": "prj_w"}
    assert seen == ["Bearer sr-x"]
    monkeypatch.setenv("DURABLE_API_KEY", "dik_env")
    monkeypatch.setenv("DURABLE_ENDPOINT", "https://di.env")
    monkeypatch.setenv("DURABLE_PROJECT_ID", "prj_env")
    assert durable_engine.credentials() == {"api_key": "dik_env", "mcp_url": "https://di.env/v1/mcp",
                                            "project_id": "prj_env"}
