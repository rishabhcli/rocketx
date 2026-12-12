"""Capture real Space Race payloads as test fixtures (read-only, public endpoints, no token).

    set -a; source .env; set +a
    python -m ground_segment.pricer.capture            # writes tests/pricer/fixtures/live/*.json
    python -m ground_segment.pricer.capture --rounds 3 --every 5   # several snapshots, 5 s apart

Only public GETs (portal §3.1: $0, no Bearer). No token is sent, so the fixtures can't hold our
cash, debt or private data (the leaderboard comes back redacted for everyone). Over-quota state
pulls are never called. Fixtures feed tests/pricer/test_pricer_live_fixtures.py and the simulator's
calibrate() so tests run on real prices and real field names.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time

import httpx

FIXTURES = pathlib.Path(__file__).resolve().parents[2] / "tests" / "pricer" / "fixtures" / "live"
ENDPOINTS = {               # name -> path; all public, all $0
    "health": "/v1/health",
    "event": "/v1/event",
    "catalog": "/v1/catalog",
    "macro": "/v1/market/macro",
    "orderbook": "/v1/market/orderbook",
    "rfps": "/v1/rfps",
    "listings": "/v1/p2p/listings",
    "leaderboard": "/v1/leaderboard",
    "comms": "/v1/comms",
    "schema": "/v1/schema",
    "openapi": "/v1/openapi.json",
}
SECRET_MARKERS = ("sr-", "wst-", "sk-ant", "Bearer ")


def fetch(base: str, path: str, client: httpx.Client) -> tuple[int, object]:
    for delay in (0.35, 0.8, 1.6, None):          # portal retry rule for GETs on 429/5xx
        r = client.get(base.rstrip("/") + path, headers={"Accept-Encoding": "gzip",
                                                         "X-Spacerace-Source": "custom"})
        if r.status_code in (429, 502, 503, 504) and delay is not None:
            time.sleep(delay)
            continue
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"_non_json": r.text[:2000]}
    return 0, None


def scrub_check(name: str, payload) -> None:
    blob = json.dumps(payload)
    for m in SECRET_MARKERS:
        if m in blob and name not in ("schema", "openapi"):   # the specs legitimately mention "sr-..."
            raise RuntimeError(f"{name}: payload contains {m!r}; refusing to write a fixture")


def capture(base: str, rounds: int = 1, every: float = 5.0, out: pathlib.Path = FIXTURES,
            client: httpx.Client | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    summary = {}
    with (client or httpx.Client(timeout=30)) as client:
        for i in range(rounds):
            for name, path in ENDPOINTS.items():
                if i > 0 and name in ("catalog", "schema", "openapi", "event"):
                    continue                        # static: once is enough
                code, payload = fetch(base, path, client)
                summary[f"{name}#{i}"] = code
                if code != 200 or payload is None:
                    continue
                scrub_check(name, payload)
                suffix = "" if rounds == 1 or name in ("catalog", "schema", "openapi", "event") else f".{i}"
                (out / f"{name}{suffix}.json").write_text(json.dumps(payload, indent=1, sort_keys=True))
            if i + 1 < rounds:
                time.sleep(every)
    (out / "_capture.json").write_text(json.dumps({"captured_ms": int(time.time() * 1000), "status": summary,
                                                   "rounds": rounds}, indent=1))
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ground_segment.pricer.capture")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--every", type=float, default=5.0)
    a = ap.parse_args(argv)
    base = os.environ.get("SPACERACE_API_URL")
    if not base:
        print("SPACERACE_API_URL is not set (put the match server URL in .env, then: set -a; source .env; set +a)",
              file=sys.stderr)
        return 2
    s = capture(base, a.rounds, a.every)
    print(json.dumps(s, indent=1))
    return 0 if any(v == 200 for v in s.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
