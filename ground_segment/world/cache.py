"""World cache (S5): read-only GETs against the sim, cached for every other process.

Brief: research/10 section 9 item 2. Contract: research/13 section 2 (env, headers), 3.4.2 (tables),
3.5 (single writer: world owns world_snapshots, catalog_cache, market_snapshots, orders, contracts,
rfps) and 4.2 step 3 (compact snapshot trigger).

Endpoints (resources/official-portal-offline.md, cited P:<line>):
  GET /v1/catalog             public, $0, refresh live sections (P:373-375, P:613, P:1841)
  GET /v1/company/whoami      Bearer, $0 wait-free; response has `tick` (P:304-318, P:623)
  GET /v1/market/macro        public, $0 wait-free (P:377-379, P:614)
  GET /v1/company/telemetry   Bearer, ?compact=1 (default) is the compact pull; 2 compact / 16 ticks
                              free, excess $150-$5,000 (P:341-343, P:627). We take at most 1 / 32 ticks.
Headers: Authorization: Bearer (P:572), Accept-Encoding: gzip (P:587), X-Spacerace-Source: daemon
(P:576 and research/13 section 2). 429 carries Retry-After (P:588); GETs are safe to retry with
0.35 -> 0.8 -> 1.6 s backoff on 429/502/503/504/connection resets (P:590); the wait is
max(Retry-After, step), as in the portal's reference client (P:2099-2101).

The current tick is stream_cursor.last_tick (the ingestor's cursor, as agents/spawner.py and web/app.py
read it). Every time-based decision uses the injected clock; the HTTP client is injected too.

Market reads include order book, listings, RFPs and leaderboard. Each feed has its own timestamp.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..common import db

log = logging.getLogger("ground_segment.world")

WHOAMI_EVERY_TICKS = 10
MACRO_EVERY_TICKS = 5
COMPACT_MIN_TICKS = 32
TRIGGER_POLL_S = 5.0
CATALOG_RETRY_S = 5.0
BACKOFF_S = (0.35, 0.8, 1.6)
RETRY_STATUSES = (429, 502, 503, 504)
FATAL_STATUSES = (401, 403)
GAP_TRIGGER_REASONS = ("epoch_reset", "evicted")


class FatalError(RuntimeError):
    """Unrecoverable (bad token, ...): the process exits non-zero and the supervisor restarts it."""


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def now_ms(self) -> int:
        return db.now_ms()

    def sleep(self, s: float) -> None:
        time.sleep(s)


def make_client(base_url: str, token: str, transport: httpx.BaseTransport | None = None,
                timeout_s: float = 10.0) -> httpx.Client:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept-Encoding": "gzip",
        "X-Spacerace-Source": "daemon",
    }
    return httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout_s, transport=transport)


@dataclass
class _Due:
    last_tick: int | None = None

    def due(self, tick: int, every: int) -> bool:
        return self.last_tick is None or tick - self.last_tick >= every or tick < self.last_tick


class WorldCache:
    def __init__(self, engine: Engine, client: httpx.Client, clock=None, allow_metered: bool = True):
        self.engine = engine
        self.allow_metered = allow_metered   # False: free reads only, never a metered telemetry pull
        self.client = client
        self.clock = clock or SystemClock()
        auth = client.headers.get("Authorization", "")
        self._secret = auth.split(" ", 1)[1] if " " in auth else auth
        self._whoami = _Due()
        self._macro = _Due()
        self._markets = {name: (_Due(), path) for name, path in (
            ("orderbook", "/v1/market/orderbook"), ("rfps", "/v1/rfps"),
            ("p2p_listings", "/v1/p2p/listings"), ("leaderboard", "/v1/leaderboard"))}
        self._catalog_done = False
        self._catalog_tick = None
        self._catalog_retry_at = 0.0
        self._next_trigger_poll = 0.0
        self._compact_tried_tick: int | None = None   # last paid compact attempt, success or not

    def __repr__(self) -> str:
        return "WorldCache()"

    # ---- one loop pass ---------------------------------------------------------

    def step(self) -> dict:
        out = {"catalog": 0, "whoami": 0, "macro": 0, "telemetry_compact": 0}
        tick = self.current_tick()
        out["catalog"] = self.ensure_catalog(tick)
        if self._whoami.due(tick, WHOAMI_EVERY_TICKS):
            self._whoami.last_tick = tick   # set even on failure: a dead endpoint is retried next cadence
            out["whoami"] = self.fetch_whoami(tick)
        if self._macro.due(tick, MACRO_EVERY_TICKS):
            self._macro.last_tick = tick
            out["macro"] = self.fetch_macro(tick)
        now = self.clock.monotonic()
        if self.allow_metered and now >= self._next_trigger_poll:
            self._next_trigger_poll = now + TRIGGER_POLL_S
            out["telemetry_compact"] = self.maybe_compact(tick)
        # One optional public GET per pass. Keep primary telemetry and macro ahead of desk data.
        for source, (due, path) in self._markets.items():
            if due.due(tick, 10):
                due.last_tick = tick
                self.fetch_market(source, path, tick)
                break
        return out

    def run(self, loop_s: float = 0.5) -> None:
        while True:
            self.step()
            self.clock.sleep(loop_s)

    # ---- DB reads ----------------------------------------------------------------

    def current_tick(self) -> int:
        with self.engine.connect() as c:
            row = c.execute(text("SELECT last_tick FROM stream_cursor WHERE id = 1")).first()
        return int(row[0]) if row else 0

    # ---- catalog -----------------------------------------------------------------

    def ensure_catalog(self, tick=None) -> int:
        """Keep static data, refreshing ticked prices and risk as one snapshot."""
        if not self._catalog_done:
            with self.engine.connect() as c:
                self._catalog_done = bool(c.execute(text("SELECT 1 FROM catalog_cache LIMIT 1")).scalar())
                raw = c.execute(text("SELECT payload_json FROM catalog_cache WHERE section='tick'")).scalar()
                if raw:
                    try:
                        self._catalog_tick = json.loads(raw)
                    except ValueError:
                        self._catalog_tick = -1
        if self._catalog_done and (tick is None or self._catalog_tick is None or
                                   type(self._catalog_tick) is int and 0 <= tick - self._catalog_tick < 8):
            return 0
        now = self.clock.monotonic()
        if now < self._catalog_retry_at:
            return 0
        body = self._get("/v1/catalog")
        if body is None:
            self._catalog_retry_at = now + CATALOG_RETRY_S
            return 0
        # Top-level sections per P:613 (earth_spaceports, nodes, modules, processes/recipes, economy,
        # spot_prices_by_hub, macro_economy, space_catalog). We store whatever top-level keys arrive.
        if isinstance(body, dict):
            sections = body
        else:  # [CONFIRM] the docs show an object; keep a non-object body whole rather than drop it
            sections = {"_root": body}
        if self._catalog_done:
            live = ("tick", "nodes", "spot_prices_by_hub")
            if (type(sections.get("tick")) is not int or not sections.get("nodes")
                    or not sections.get("spot_prices_by_hub") or sections["tick"] < tick - 7):
                self._catalog_retry_at = now + CATALOG_RETRY_S
                return 0
            sections = {k: sections[k] for k in live}
        at = self.clock.now_ms()
        with self.engine.begin() as c:
            for name, value in sections.items():
                payload = db.dumps_json(value)
                c.execute(text("""
                    INSERT INTO catalog_cache (section, content_sha256, payload_json, fetched_ms)
                    VALUES (:s, :h, :p, :ms)
                    ON CONFLICT (section) DO UPDATE SET content_sha256 = excluded.content_sha256,
                      payload_json = excluded.payload_json, fetched_ms = excluded.fetched_ms"""),
                    {"s": str(name), "h": hashlib.sha256(payload.encode()).hexdigest(), "p": payload, "ms": at})
        self._catalog_done = True
        self._catalog_tick = sections.get("tick")
        log.info("catalog cached: %d sections", len(sections))
        return len(sections)

    # ---- whoami / macro ------------------------------------------------------------

    def fetch_whoami(self, tick: int) -> int:
        body = self._get("/v1/company/whoami")
        if body is None:
            return 0
        # whoami carries the server `tick` (P:623); fall back to our cursor tick.
        snap_tick = tick
        if isinstance(body, dict):
            try:
                snap_tick = int(body["tick"])
            except (KeyError, TypeError, ValueError):
                pass
        self._insert_world(snap_tick, "whoami", body, cost_usd=0.0)  # $0 (P:623)
        return 1

    def fetch_macro(self, tick: int) -> int:
        return self.fetch_market("macro", "/v1/market/macro", tick)

    def fetch_market(self, source, path, tick):
        body = self._get(path)
        if not isinstance(body, dict):
            return 0
        try:
            tick = int(body.get("tick", tick))
        except (TypeError, ValueError):
            return 0
        at = self.clock.now_ms()
        with self.engine.begin() as c:
            c.execute(text("""INSERT INTO market_snapshots (snapshot_id, tick, source, payload_json, fetched_ms)
                              VALUES (:id, :t, :source, :p, :ms)"""),
                      {"id": db.new_id("MS", at), "source": source, "t": tick, "p": db.dumps_json(body), "ms": at})
        return 1

    # ---- compact snapshot trigger (research/13 section 4.2 step 3) -----------------

    def maybe_compact(self, tick: int) -> int:
        """At most one compact pull per 32 ticks for all triggers together.

        A trigger is a stream_gaps row (epoch_reset | evicted) or a batches row in 'unconfirmed' that
        appeared since the last compact snapshot (detected_ms / updated_ms >= its fetched_ms). Triggers
        that land inside the 32-tick window stay pending and are coalesced into the next pull. State is
        derived from the DB, so a restart neither loses a trigger nor resets the quota window.
        """
        with self.engine.connect() as c:
            last = c.execute(text("""SELECT tick, fetched_ms FROM world_snapshots WHERE source = 'telemetry_compact'
                                     ORDER BY fetched_ms DESC LIMIT 1""")).first()
            since = int(last[1]) if last else -1
            if last is not None:
                last_tick = int(last[0])
                if tick >= last_tick and tick - last_tick < COMPACT_MIN_TICKS:
                    return 0
            gaps = int(c.execute(text("""SELECT count(*) FROM stream_gaps
                                         WHERE reason IN ('epoch_reset', 'evicted') AND detected_ms >= :since"""),
                                 {"since": since}).scalar() or 0)
            unconfirmed = int(c.execute(text("""SELECT count(*) FROM batches
                                                WHERE status = 'unconfirmed' AND updated_ms >= :since"""),
                                        {"since": since}).scalar() or 0)
        if not gaps and not unconfirmed:
            return 0
        # A failed attempt still counts against the window: a timed-out request may have been served
        # and charged, so we never re-send a paid pull within 32 ticks of the last attempt.
        if self._compact_tried_tick is not None and 0 <= tick - self._compact_tried_tick < COMPACT_MIN_TICKS:
            return 0
        self._compact_tried_tick = tick
        started = self.clock.now_ms()   # watermark: triggers detected after the request was sent still count
        body = self._get("/v1/company/telemetry", params={"compact": "1"}, paid=True)  # ?compact=1 (P:343)
        if body is None:
            return 0
        # cost_usd 0: one pull per 32 ticks stays inside the free 2 compact / 16 ticks (P:627).
        # [CONFIRM] whether the response reports a charged fee field; none is documented.
        # [CONFIRM] whether the compact body carries a tick; we use the cursor tick.
        self._insert_world(tick, "telemetry_compact", body, cost_usd=0.0, at=started)
        log.info("compact snapshot at tick %d (gaps=%d unconfirmed=%d)", tick, gaps, unconfirmed)
        return 1

    # ---- helpers -------------------------------------------------------------------

    def _insert_world(self, tick: int, source: str, body, cost_usd: float, at: int | None = None) -> None:
        at = self.clock.now_ms() if at is None else at
        with self.engine.begin() as c:
            c.execute(text("""INSERT INTO world_snapshots (snapshot_id, tick, source, cost_usd, payload_json, fetched_ms)
                              VALUES (:id, :t, :s, :cost, :p, :ms)"""),
                      {"id": db.new_id("WS", at), "t": tick, "s": source, "cost": cost_usd,
                       "p": db.dumps_json(body), "ms": at})

    def _redact(self, s: str) -> str:
        return s.replace(self._secret, "<redacted>") if self._secret else s

    def _get(self, path: str, params: dict | None = None, paid: bool = False):
        """GET with the portal's retry rules. Returns the JSON body, or None after logging a failure.

        Raises FatalError on 401/403 (a bad token will not heal by retrying).
        paid=True (metered pulls): retry only when the request provably never reached the server
        (connect errors) or was refused with 429; a timeout or 5xx may already have been charged.
        """
        for attempt in range(len(BACKOFF_S) + 1):
            last_try = attempt == len(BACKOFF_S)
            try:
                resp = self.client.get(path, params=params)
            except httpx.TransportError as e:
                log.warning("GET %s failed: %s: %s", path, type(e).__name__, self._redact(str(e)))
                if last_try or (paid and not isinstance(e, httpx.ConnectError)):
                    return None
                self.clock.sleep(BACKOFF_S[attempt])
                continue
            status = resp.status_code
            if status in FATAL_STATUSES:
                raise FatalError(f"GET {path} -> HTTP {status}")
            if status in RETRY_STATUSES:
                if last_try or (paid and status != 429):
                    log.warning("GET %s -> HTTP %d, giving up after %d attempts", path, status, attempt + 1)
                    return None
                wait = BACKOFF_S[attempt]
                if status == 429:
                    wait = max(wait, _retry_after(resp))
                log.info("GET %s -> HTTP %d, retrying in %.2f s", path, status, wait)
                self.clock.sleep(wait)
                continue
            if status != 200:
                log.warning("GET %s -> HTTP %d", path, status)
                return None
            try:
                return resp.json()
            except ValueError:
                log.warning("GET %s -> HTTP 200 with a non-JSON body", path)
                return None
        return None


def _retry_after(resp: httpx.Response) -> float:
    """Retry-After header (seconds), else the JSON body's retry_after_seconds (P:588), else 0."""
    try:
        return float(resp.headers.get("Retry-After", ""))
    except ValueError:
        pass
    try:
        return float(resp.json().get("retry_after_seconds", 0))
    except (ValueError, AttributeError, TypeError):
        return 0.0
