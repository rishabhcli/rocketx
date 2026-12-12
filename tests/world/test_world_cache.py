"""World cache (research/10 section 9 item 2; research/13 section 4.2 step 3). No real network: httpx.MockTransport."""
import hashlib
import json
import logging

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.world import cache as wc

TOKEN = "sr-TEST-SECRET-TOKEN-123"
BASE = "https://sim.invalid"
CATALOG = {
    "earth_spaceports": [{"id": "earth_kourou", "lat_deg": 5.2}],
    "nodes": [{"id": "leo", "orbital_elements": {"a": 6771.0}}],
    "modules": [{"id": "solar_array"}],
    "economy": {"p2p_fee_bps": 50},
}
WHOAMI = {"company_id": "co_01", "name": "X", "tick": 0, "cash_usd": 4000000.0,
          "net_economic_value": 4000000.0, "stream_latest_seq": 1}
MACRO = {"orbital_compute": {"q_world": 9.0}, "batch_clearing_interval_ticks": 1}
COMPACT = {"assemblies": [], "inventories": {}}


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def now_ms(self) -> int:
        return int(self.t * 1000)

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


class Server:
    """Records every request; route handlers can be overridden per test."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.tick = 0
        self.overrides: dict[str, list[httpx.Response]] = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        path = req.url.path
        if self.overrides.get(path):
            return self.overrides[path].pop(0)
        if path == "/v1/catalog":
            return httpx.Response(200, json=CATALOG)
        if path == "/v1/company/whoami":
            return httpx.Response(200, json=dict(WHOAMI, tick=self.tick))
        if path == "/v1/market/macro":
            return httpx.Response(200, json=MACRO)
        if path == "/v1/company/telemetry":
            return httpx.Response(200, json=COMPACT)
        return httpx.Response(404, json={"error": "not_found"})

    def count(self, path: str) -> int:
        return sum(1 for r in self.calls if r.url.path == path)


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def env(engine):
    server = Server()
    clock = FakeClock()
    client = wc.make_client(BASE, TOKEN, transport=httpx.MockTransport(server))
    world = wc.WorldCache(engine, client, clock=clock)
    yield engine, server, clock, world
    client.close()


def set_tick(engine, server, tick):
    server.tick = tick
    with engine.begin() as c:
        db.advance_cursor(c, 0, tick, tick, at_ms=1)


def rows(engine, sql, **kw):
    with engine.connect() as c:
        return [dict(r) for r in c.execute(text(sql), kw).mappings()]


# ---- catalog -------------------------------------------------------------------

def test_catalog_one_row_per_section_with_sha256_and_not_refetched(env):
    engine, server, clock, world = env
    set_tick(engine, server, 1)
    world.step()
    got = {r["section"]: r for r in rows(engine, "SELECT * FROM catalog_cache")}
    assert set(got) == set(CATALOG)
    for sec, val in CATALOG.items():
        payload = got[sec]["payload_json"]
        assert json.loads(payload) == val
        assert got[sec]["content_sha256"] == hashlib.sha256(payload.encode()).hexdigest()
    for t in range(2, 50):
        set_tick(engine, server, t)
        world.step()
    assert server.count("/v1/catalog") == 1


def test_catalog_not_refetched_by_a_new_process_instance(env):
    engine, server, clock, world = env
    world.step()
    world2 = wc.WorldCache(engine, world.client, clock=clock)
    world2.step()
    assert server.count("/v1/catalog") == 1


# ---- whoami / macro cadence ----------------------------------------------------

def test_whoami_every_10_ticks_and_macro_every_5(env):
    engine, server, clock, world = env
    for t in range(0, 31):
        set_tick(engine, server, t)
        world.step()
        world.step()  # a second loop pass in the same tick fetches nothing new
        clock.t += 0.5
    assert server.count("/v1/company/whoami") == 4   # ticks 0, 10, 20, 30
    assert server.count("/v1/market/macro") == 7     # ticks 0, 5, ..., 30
    who = rows(engine, "SELECT tick, cost_usd, payload_json FROM world_snapshots WHERE source = 'whoami' ORDER BY tick")
    assert [r["tick"] for r in who] == [0, 10, 20, 30]
    assert all(r["cost_usd"] == 0 for r in who)
    assert json.loads(who[-1]["payload_json"])["net_economic_value"] == 4000000.0
    mac = rows(engine, "SELECT tick FROM market_snapshots WHERE source = 'macro' ORDER BY tick")
    assert [r["tick"] for r in mac] == [0, 5, 10, 15, 20, 25, 30]


def test_no_compact_snapshot_without_a_trigger(env):
    engine, server, clock, world = env
    for t in range(0, 100):
        set_tick(engine, server, t)
        world.step()
        clock.t += 5
    assert server.count("/v1/company/telemetry") == 0


# ---- compact snapshot trigger --------------------------------------------------

def _gap(engine, gap_id, reason, at_ms):
    with engine.begin() as c:
        c.execute(text("""INSERT INTO stream_gaps (gap_id, stream_epoch, after_seq, reason, detail_json, detected_ms)
                          VALUES (:g, 0, 0, :r, '{}', :ms)"""), {"g": gap_id, "r": reason, "ms": at_ms})


def _unconfirmed(engine, batch_id, at_ms):
    with engine.begin() as c:
        c.execute(text("""INSERT INTO batches (batch_id, step, attempt, actions_json, status, created_ms, updated_ms)
                          VALUES (:b, 'launch', 1, '[]', 'unconfirmed', :ms, :ms)"""), {"b": batch_id, "ms": at_ms})


def test_gap_and_unconfirmed_triggers_take_at_most_one_compact_per_32_ticks(env):
    engine, server, clock, world = env
    set_tick(engine, server, 100)
    world.step()
    _gap(engine, "g1", "epoch_reset", clock.now_ms())
    _gap(engine, "g2", "evicted", clock.now_ms())
    _unconfirmed(engine, "b1", clock.now_ms())
    clock.t += 5
    world.step()
    assert server.count("/v1/company/telemetry") == 1
    req = [r for r in server.calls if r.url.path == "/v1/company/telemetry"][0]
    assert req.url.params.get("compact") == "1"
    snaps = rows(engine, "SELECT tick, source, payload_json FROM world_snapshots WHERE source = 'telemetry_compact'")
    assert len(snaps) == 1 and snaps[0]["tick"] == 100 and json.loads(snaps[0]["payload_json"]) == COMPACT

    # New triggers inside the 32-tick window wait; they are coalesced into one pull when it opens.
    for t in range(101, 132):
        set_tick(engine, server, t)
        _gap(engine, f"ge{t}", "evicted", clock.now_ms() + 1)
        _unconfirmed(engine, f"bu{t}", clock.now_ms() + 1)
        clock.t += 5
        world.step()
    assert server.count("/v1/company/telemetry") == 1
    set_tick(engine, server, 132)
    clock.t += 5
    world.step()
    assert server.count("/v1/company/telemetry") == 2
    # Nothing new since the last pull: no further pulls even after the window opens again.
    for t in range(133, 200):
        set_tick(engine, server, t)
        clock.t += 5
        world.step()
    assert server.count("/v1/company/telemetry") == 2


def test_lagged_and_reconnect_gaps_do_not_trigger(env):
    engine, server, clock, world = env
    set_tick(engine, server, 10)
    _gap(engine, "g1", "lagged", clock.now_ms())
    _gap(engine, "g2", "reconnect", clock.now_ms())
    clock.t += 5
    world.step()
    assert server.count("/v1/company/telemetry") == 0


def test_trigger_poll_runs_every_5_seconds(env):
    engine, server, clock, world = env
    set_tick(engine, server, 10)
    world.step()                      # first poll at t0 (no trigger yet)
    _gap(engine, "g1", "epoch_reset", clock.now_ms())
    clock.t += 2
    world.step()                      # 2 s later: not polled yet
    assert server.count("/v1/company/telemetry") == 0
    clock.t += 3
    world.step()                      # 5 s after the first poll
    assert server.count("/v1/company/telemetry") == 1


# ---- 429 / backoff -------------------------------------------------------------

def test_429_retry_after_is_respected_then_succeeds(env):
    engine, server, clock, world = env
    set_tick(engine, server, 0)
    server.overrides["/v1/catalog"] = [
        httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "rate_limited", "retry_after_seconds": 1}),
        httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "rate_limited", "retry_after_seconds": 1}),
    ]
    world.step()
    assert server.count("/v1/catalog") == 3
    assert clock.sleeps[:2] == [1.0, 1.0]           # max(Retry-After, 0.35) and max(Retry-After, 0.8)
    assert len(rows(engine, "SELECT * FROM catalog_cache")) == len(CATALOG)


def test_backoff_schedule_without_retry_after_then_gives_up(env):
    engine, server, clock, world = env
    set_tick(engine, server, 0)
    server.overrides["/v1/market/macro"] = [httpx.Response(503) for _ in range(4)]
    world.step()
    assert server.count("/v1/market/macro") == 4
    assert clock.sleeps == [0.35, 0.8, 1.6]
    assert rows(engine, "SELECT * FROM market_snapshots") == []
    # Not fatal: the next due tick tries again.
    set_tick(engine, server, 5)
    world.step()
    assert len(rows(engine, "SELECT * FROM market_snapshots WHERE source = 'macro'")) == 1


def test_401_is_fatal(env):
    engine, server, clock, world = env
    server.overrides["/v1/catalog"] = [httpx.Response(401, json={"error": "unauthorized"})]
    with pytest.raises(wc.FatalError):
        world.step()


# ---- headers and secrets -------------------------------------------------------

def test_headers_sent(env):
    engine, server, clock, world = env
    world.step()
    r = server.calls[0]
    assert r.headers["Authorization"] == f"Bearer {TOKEN}"
    assert r.headers["X-Spacerace-Source"] == "daemon"
    assert "gzip" in r.headers["Accept-Encoding"]


def test_token_never_in_logs_or_rows(env, caplog):
    engine, server, clock, world = env
    caplog.set_level(logging.DEBUG)
    server.overrides["/v1/catalog"] = [httpx.Response(503), httpx.Response(429, headers={"Retry-After": "1"})]
    server.overrides["/v1/market/macro"] = [httpx.Response(500, text="boom")]

    def explode(req):
        raise httpx.ConnectError(f"reset while sending to {req.url}", request=req)
    for t in range(0, 40):
        set_tick(engine, server, t)
        _gap(engine, f"g{t}", "evicted", clock.now_ms())
        world.step()
        clock.t += 5
    bad = wc.WorldCache(engine, wc.make_client(BASE, TOKEN, transport=httpx.MockTransport(explode)), clock=clock)
    set_tick(engine, server, 80)
    bad.step()
    assert caplog.records, "expected some log output"
    assert TOKEN not in caplog.text
    assert "sr-TEST" not in caplog.text
    with engine.connect() as c:
        for table in ("catalog_cache", "world_snapshots", "market_snapshots"):
            for row in c.execute(text(f"SELECT * FROM {table}")):
                assert TOKEN not in json.dumps([str(v) for v in row])
    assert TOKEN not in repr(world) and TOKEN not in repr(world.client)


def test_main_exits_nonzero_without_config(monkeypatch):
    from ground_segment.world import __main__ as m
    monkeypatch.delenv("SPACERACE_API_TOKEN", raising=False)
    monkeypatch.delenv("SPACERACE_API_URL", raising=False)
    assert m.main([]) != 0


def test_boot_with_existing_epoch_reset_and_evicted_rows_takes_exactly_one_compact(env):
    """Catherine's live first boot: epoch 6, after_seq 0, one epoch_reset + one evicted row already present."""
    engine, server, clock, world = env
    for gid, reason in (("gap-1", "epoch_reset"), ("gap-2", "evicted")):
        with engine.begin() as c:
            c.execute(text("""INSERT INTO stream_gaps (gap_id, stream_epoch, after_seq, reason, detail_json, detected_ms)
                              VALUES (:g, 6, 0, :r, '{}', 1)"""), {"g": gid, "r": reason})
    for t in range(480, 600):
        set_tick(engine, server, t)
        clock.t += 5
        world.step()
    assert server.count("/v1/company/telemetry") == 1


def test_paid_compact_timeout_is_not_retried_and_counts_against_the_window(engine):
    """A timed-out paid pull may have been charged: send it once, then wait out the 32-tick window."""
    calls = []

    def handler(req):
        if req.url.path == "/v1/company/telemetry":
            calls.append(req)
            raise httpx.ReadTimeout("slow", request=req)
        return httpx.Response(200, json={"tick": 0})

    clock = FakeClock()
    client = wc.make_client(BASE, TOKEN, transport=httpx.MockTransport(handler))
    world = wc.WorldCache(engine, client, clock=clock)
    _gap(engine, "g1", "evicted", 1)
    for t in range(100, 131):
        with engine.begin() as c:
            db.advance_cursor(c, 0, t, t, at_ms=1)
        clock.t += 5
        world.step()
    assert len(calls) == 1
    client.close()


def test_free_only_mode_never_pulls_metered_telemetry_but_keeps_free_reads(engine):
    """--free-only: whoami/macro/catalog keep flowing (NEV needs whoami); compact telemetry is never sent."""
    server = Server()
    clock = FakeClock()
    client = wc.make_client(BASE, TOKEN, transport=httpx.MockTransport(server))
    world = wc.WorldCache(engine, client, clock=clock, allow_metered=False)
    _gap(engine, "g1", "evicted", 1)
    _unconfirmed(engine, "b1", 1)
    for t in range(100, 200):
        set_tick(engine, server, t)
        clock.t += 5
        world.step()
    assert server.count("/v1/company/telemetry") == 0
    assert server.count("/v1/company/whoami") >= 9
    assert rows(engine, "SELECT count(*) AS n FROM world_snapshots WHERE source = 'whoami'")[0]["n"] >= 9
    client.close()


def test_optional_markets_preserve_each_servers_observation_tick(env):
    engine, server, clock, world = env
    set_tick(engine, server, 100)
    for i, path in enumerate(("/v1/market/orderbook", "/v1/rfps", "/v1/p2p/listings", "/v1/leaderboard")):
        server.overrides[path] = [httpx.Response(200, json={"tick": 90 + i})]
        world.step()
    assert {r["source"]: r["tick"] for r in rows(engine, "SELECT source,tick FROM market_snapshots WHERE source <> 'macro'")} == {
        "orderbook": 90, "rfps": 91, "p2p_listings": 92, "leaderboard": 93}


def test_ticked_catalog_refreshes_prices_and_risk_atomically(env):
    engine, server, clock, world = env
    base = {"tick": 100, "nodes": [{"id": "sso_polar", "collision_risk_pct": 1}],
            "spot_prices_by_hub": {"earth": {"lox": 10}}, "modules": ["original"]}
    updated = dict(base, tick=110, nodes=[{"id": "sso_polar", "collision_risk_pct": 100}],
                   modules=["changed"], spot_prices_by_hub={"earth": {"lox": 20}})
    server.overrides["/v1/catalog"] = [httpx.Response(200, json=x) for x in (base, {"tick": 108}, updated)]
    def cache():
        return {r["section"]: json.loads(r["payload_json"]) for r in rows(engine, "SELECT * FROM catalog_cache")}
    assert world.ensure_catalog(100) == 4
    assert world.ensure_catalog(107) == 0
    assert world.ensure_catalog(108) == 0 and cache() == base
    clock.sleep(6)
    assert world.ensure_catalog(110) == 3
    assert cache() == dict(updated, modules=["original"])
