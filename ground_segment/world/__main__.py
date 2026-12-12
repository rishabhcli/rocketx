"""python -m ground_segment.world [--free-only]   (supervisor child; env SPACERACE_API_URL, SPACERACE_API_TOKEN, DB_URL)

--free-only: only the $0 reads (catalog, whoami, macro); never a metered compact telemetry pull.
Use it on a watch-only laptop so a second world cache never spends the team's snapshot quota.

Runs the world cache loop (ground_segment/world/cache.py). Exits non-zero on any fatal error so the
supervisor restarts it 1 s later (research/13 section 2). Never logs the token.
"""
from __future__ import annotations

import logging
import sys

from ..common import config, db
from . import cache


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s world %(levelname)s %(message)s")
    url = config.get("SPACERACE_API_URL")
    token = config.get("SPACERACE_API_TOKEN")
    if not url or not token:
        print("world fatal: SPACERACE_API_URL and SPACERACE_API_TOKEN must be set", file=sys.stderr)
        return 2
    client = None
    try:
        engine = db.get_engine("world")
        client = cache.make_client(url, token)
        free_only = "--free-only" in (sys.argv[1:] if argv is None else argv)
        cache.WorldCache(engine, client, allow_metered=not free_only).run()
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # fatal: exit non-zero so the supervisor restarts us
        msg = f"{type(e).__name__}: {e}".replace(token, "<redacted>")
        print(f"world fatal: {msg}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
