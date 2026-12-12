"""Phase 0a gate (research/10 section 0 item 6). Must pass on SQLite and on Postgres.

    pytest -q tests/test_bootstrap.py
    PG_TEST_URL=postgresql+psycopg://postgres:pw@localhost:5433/postgres pytest -q tests/test_bootstrap.py
"""
import os
import threading

import pytest
from sqlalchemy import text

from ground_segment.common import config, db

PG = os.environ.get("PG_TEST_URL")
ENGINES = ["sqlite_mem"] + (["postgres"] if PG else [])
EXPECTED_TABLES = 59


def _fresh(kind, tmp_path):
    if kind == "sqlite_mem":
        return db.make_engine("sqlite://")
    if kind == "sqlite_file":
        return db.make_engine(f"sqlite:///{tmp_path / 't.db'}")
    eng = db.make_engine(PG)
    with eng.begin() as c:   # isolate each test run in its own schema
        c.exec_driver_sql("DROP SCHEMA IF EXISTS gs_test CASCADE")
        c.exec_driver_sql("CREATE SCHEMA gs_test")
    eng.dispose()
    from sqlalchemy import create_engine
    return create_engine(PG, connect_args={"options": "-csearch_path=gs_test"})


@pytest.fixture(params=ENGINES)
def engine(request, tmp_path):
    eng = _fresh(request.param, tmp_path)
    db.bootstrap(eng)
    yield eng
    eng.dispose()


@pytest.fixture(params=["sqlite_file"] + (["postgres"] if PG else []))
def file_engine(request, tmp_path):
    """Concurrency tests need a real file (or server), not the in-RAM DB.

    Yields a factory: each call is a separate engine, like a separate process.
    """
    eng = _fresh(request.param, tmp_path)
    db.bootstrap(eng)
    made = [eng]

    def factory():
        if request.param == "sqlite_file":
            e = db.make_engine(f"sqlite:///{tmp_path / 't.db'}")
        else:
            from sqlalchemy import create_engine
            e = create_engine(PG, connect_args={"options": "-csearch_path=gs_test"})
        made.append(e)
        return e

    yield factory
    for e in made:
        e.dispose()


def _tables(eng):
    from sqlalchemy import inspect
    return set(inspect(eng).get_table_names())


# ---- schema --------------------------------------------------------------------

def test_schema_applies_and_is_idempotent(engine):
    tables = _tables(engine)
    assert len(tables) == EXPECTED_TABLES, sorted(tables)
    db.bootstrap(engine)   # second run is a no-op
    assert len(_tables(engine)) == EXPECTED_TABLES


def test_amendment_tables_and_columns_exist(engine):
    from sqlalchemy import inspect
    insp = inspect(engine)
    assert {"predictions", "go_polls", "chaos_drills"} <= set(insp.get_table_names())
    cols = lambda t: {c["name"] for c in insp.get_columns(t)}  # noqa: E731
    assert {"cache_miss_reason", "canary"} <= cols("agent_calls")
    assert "forecast_json" in cols("directives")
    assert "fencing_token" in cols("batches") and "fencing_token" in cols("stand_runs")


def test_counters_hand_out_one(engine):
    with engine.begin() as c:
        for name in ("PR", "GP", "KD", "R", "RU"):
            assert db.next_counter(c, name) == 1
        assert db.next_counter(c, "PR") == 2


def test_policy_seed(engine):
    with engine.begin() as c:
        assert db.policy_param(c, "r6_caution_go") == 0
        assert db.policy_param(c, "tier2_unlocked") == 0
        assert db.policy_param(c, "halt") == 0
        assert db.policy_param(c, "reserve_floor_usd") == 600000
        assert db.policy_param(c, "autonomy_level") == 0          # proposed; 0 keeps today's contract
        assert c.execute(text("SELECT count(*) FROM policy_params")).scalar_one() == 16


def test_reviews_accepts_program_subject(engine):
    with engine.begin() as c:
        c.execute(text("""
            INSERT INTO reviews (review_id, task_id, subject_kind, subject_id, rules_verdict, evidence_verdict,
                                 reproduced, reproduced_verified, findings_json, cannot_verify_json, decision, created_ms)
            VALUES ('R-1', 't', 'program', 'program:abc', 'pass', 'pass', 1, 1, '[]', '[]', 'approve', 1)"""))
        assert c.execute(text("SELECT subject_kind FROM reviews")).scalar_one() == "program"


# ---- section 3.2 patterns ------------------------------------------------------

def _cursor(c):
    return tuple(c.execute(text("SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1")).one())


def test_cursor_never_regresses_and_resets_on_new_epoch(engine):
    with engine.begin() as c:
        db.advance_cursor(c, 0, 10, 10, at_ms=1)
        db.advance_cursor(c, 0, 5, 5, at_ms=2)
        assert _cursor(c) == (0, 10)
        db.advance_cursor(c, 1, 0, 0, at_ms=3)
        assert _cursor(c) == (1, 0)


def test_lease_and_fencing_token(engine):
    with engine.begin() as c:
        assert db.acquire_lease(c, "daemon", "A", ttl_ms=5000, at_ms=1000) == 1
        assert db.acquire_lease(c, "daemon", "A", ttl_ms=5000, at_ms=2000) == 1      # renew keeps the token
        assert db.acquire_lease(c, "daemon", "B", ttl_ms=5000, at_ms=3000) is None   # blocked while unexpired
        assert db.acquire_lease(c, "daemon", "B", ttl_ms=5000, at_ms=8000) == 2      # after expiry: token + 1


def test_counter_one_then_two(engine):
    with engine.begin() as c:
        assert db.next_counter(c, "D") == 1
        assert db.next_counter(c, "D") == 2


def _queue_task(c, task_id):
    c.execute(text("""
        INSERT INTO agent_tasks (task_id, role, kind, priority, dedupe_key, brief_json, prompt_id, prompt_version,
                                 model, effort, built_at_tick, status, created_ms)
        VALUES (:id, 'strategist', 'directive', 1, :id, '{}', 'strategist.directive', 'v1',
                'claude-fable-5-2', 'low', 0, 'queued', 1)"""), {"id": task_id})


def test_task_lease_single_taker_under_concurrency(file_engine):
    with file_engine().begin() as c:
        _queue_task(c, "T-1")
    engines = [file_engine(), file_engine()]
    barrier = threading.Barrier(2)
    results, errors = [], []

    def worker(name, eng):
        try:
            barrier.wait()
            with eng.begin() as c:
                results.append(db.lease_task(c, "strategist", name, tick=0))
        except Exception as e:   # pragma: no cover - surfaced below
            errors.append(e)

    ts = [threading.Thread(target=worker, args=(f"w{i}", engines[i])) for i in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors, errors
    assert sorted(results, key=lambda r: r is None) == ["T-1", None]


def test_concurrent_counters_are_unique(file_engine):
    got, lock = [], threading.Lock()

    def worker(eng):
        for _ in range(10):
            with eng.begin() as c:
                v = db.next_counter(c, "TR")
            with lock:
                got.append(v)

    ts = [threading.Thread(target=worker, args=(file_engine(),)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(got) == list(range(1, 41))


# ---- config and helpers --------------------------------------------------------

def test_env_allowlist_keeps_secrets_apart():
    src = {"PATH": "/bin", "HOME": "/h", "SPACERACE_API_TOKEN": "sr-x", "ANTHROPIC_API_KEY": "sk-x",
           "DB_URL": "sqlite://", "DISPATCH_ENABLED": "1"}
    agents = config.child_env("agents", src)
    assert "SPACERACE_API_TOKEN" not in agents and agents["ANTHROPIC_API_KEY"] == "sk-x"
    daemon = config.child_env("daemon", src)
    assert "ANTHROPIC_API_KEY" not in daemon and daemon["DISPATCH_ENABLED"] == "1"
    assert config.child_env("twin", src).keys() == {"PATH", "HOME", "DB_URL", "PYTHONUNBUFFERED", "TZ"}
    assert config.child_env("sandbox", src) == {}


def test_dispatch_defaults_off(monkeypatch):
    monkeypatch.delenv("DISPATCH_ENABLED", raising=False)
    assert config.dispatch_enabled() is False


def test_helpers():
    assert db.dumps_json({"b": 1, "a": [1, 2]}) == '{"a":[1,2],"b":1}'
    i = db.new_id("bt", at_ms=1765000000000)
    assert i.startswith("bt-1765000000000") and len(i) == len("bt-") + 13 + 8
