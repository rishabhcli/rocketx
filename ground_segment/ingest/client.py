"""Ingest network loop: WebSocket stream, HTTP backfill, reconnect backoff (research/13 section 4.2).

The socket loop and the DB writes share one engine. Backfill runs in a worker thread so the
socket keeps reading while a lagged gap is refilled.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx
import websockets
from sqlalchemy.engine import Engine

from ground_segment.common import db
from ground_segment.ingest import store

log = logging.getLogger("ingest")

BACKOFF_S = (0.5, 1.0, 2.0, 5.0)
BACKFILL_LIMIT = 1000


def headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip", "X-Spacerace-Source": "daemon"}


class Ingestor:
    def __init__(self, engine: Engine, api_url: str, token: str, http: httpx.Client | None = None):
        self.engine = engine
        self.api_url = api_url.rstrip("/")
        self.http = http or httpx.Client(base_url=self.api_url, headers=headers(token), timeout=20.0)
        self.epoch, _ = self._cursor()
        self.company_id: str | None = None
        self.packets_in = 0
        self._backfill_lock = asyncio.Lock()

    def _cursor(self) -> tuple[int, int]:
        with self.engine.connect() as c:
            return store.read_cursor(c)

    # ---- frames ----------------------------------------------------------------

    def on_hello(self, hello: dict) -> dict:
        self.company_id = hello.get("company_id") or self.company_id
        with self.engine.begin() as c:
            action = store.handle_hello(c, hello)
        self.epoch = action["epoch"]
        log.info("hello epoch=%s latest_seq=%s resume_after=%s backfill=%s", hello.get("stream_epoch"),
                 hello.get("latest_seq"), action["after_seq"], action["backfill"])
        return action

    def on_data(self, pkt: dict, source: str = "ws") -> bool:
        with self.engine.begin() as c:
            new = store.ingest_packet(c, self.epoch, pkt, source=source, company_id=self.company_id)
        self.packets_in += int(new)
        return new

    def on_lagged(self, frame: dict) -> None:
        _, last_seq = self._cursor()
        with self.engine.begin() as c:
            store.record_gap(c, self.epoch, last_seq, "lagged", frame)

    # ---- backfill (step 6) -------------------------------------------------------

    def backfill(self) -> int:
        """Pull GET /v1/company/stream from the cursor while has_more. Returns packets stored."""
        stored = 0
        while True:
            _, after = self._cursor()
            r = self.http.get("/v1/company/stream", params={"after_seq": after, "limit": BACKFILL_LIMIT})
            r.raise_for_status()
            page = r.json()
            page_epoch = page.get("stream_epoch")
            if page_epoch is not None and int(page_epoch) != self.epoch:
                # the server restarted its stream between hello and now: step 3's reset path
                self.on_hello({"kind": "hello", **{k: v for k, v in page.items() if k != "packets"}})
                continue
            packets = page.get("packets") or []
            for p in packets:
                stored += int(self.on_data(p, source="http_backfill"))
            if not page.get("has_more") or not packets:
                break
        log.info("backfill stored=%s", stored)
        return stored

    async def backfill_async(self) -> None:
        async with self._backfill_lock:
            try:
                await asyncio.to_thread(self.backfill)
            except Exception as e:  # a failed backfill is retried on the next hello or lag
                log.warning("backfill_failed error=%r", e)

    # ---- socket (steps 2, 7) ------------------------------------------------------

    def ws_url(self) -> str:
        r = self.http.post("/v1/company/ws-ticket")
        r.raise_for_status()
        ticket = r.json()["ticket"]
        _, after = self._cursor()
        base = self.api_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        return f"{base}/ws/company/stream?ticket={ticket}&after_seq={after}"

    async def run_once(self) -> bool:
        """One connection. Returns True if at least one data frame arrived (resets the backoff)."""
        got_data = False
        url = await asyncio.to_thread(self.ws_url)
        async with websockets.connect(url, max_size=None, ping_interval=20, ping_timeout=20) as ws:
            async for raw in ws:
                frame = json.loads(raw)
                kind = frame.get("kind")
                if "seq" not in frame:
                    if kind == "hello":
                        if self.on_hello(frame)["backfill"]:
                            asyncio.create_task(self.backfill_async())
                    elif kind == "stream_lagged":
                        self.on_lagged(frame)
                        asyncio.create_task(self.backfill_async())
                    else:
                        log.info("control_frame kind=%s", kind)
                    continue
                try:
                    self.on_data(frame)
                except Exception as e:  # a bad envelope is logged; the loop never stops
                    log.warning("packet_failed seq=%s error=%r", frame.get("seq"), e)
                got_data = True
        return got_data

    async def run_forever(self) -> None:
        attempt = 0
        while True:
            try:
                if await self.run_once():
                    attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("ws_disconnected error=%r", e)
            delay = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            attempt += 1
            log.info("reconnect_in_s=%s", delay)
            await asyncio.sleep(delay)


def run(engine: Engine, api_url: str, token: str) -> None:
    ing = Ingestor(engine, api_url, token)
    log.info("ingest start epoch=%s cursor=%s t=%s", ing.epoch, ing._cursor(), int(time.time()))
    asyncio.run(ing.run_forever())
