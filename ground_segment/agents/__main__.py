"""python -m ground_segment.agents: spawner, workers, router and LLM wrapper (research/10 §5).

Env (allowlist in ground_segment/common/config.py): ANTHROPIC_API_KEY, DB_URL, COMPANY_NAME,
DURABLE_GATEWAY_MODE. The supervisor bootstraps the DB before this starts. Without an API key the
process still runs the spawner rules and the deterministic captions, with no workers.
"""
import asyncio
import json
import os
import sys

from ground_segment.common import config, db

from .gateway import Gateway
from .worker import run


def _log(event: str, **kw) -> None:
    print(json.dumps({"process": "agents", "event": event, **kw}), flush=True)


def main() -> int:
    try:
        engine = db.get_engine("agents")
        mode = config.gateway_mode()
        if mode == "durable":  # no Durable gateway adapter yet: the env flip to direct is the fallback (research/13 §6)
            _log("gateway_fallback", requested="durable", using="direct")
        has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
        n_workers = 8 if has_key else 0
        _log("start", gateway="direct", workers=n_workers, api_key_present=has_key)
        asyncio.run(run(engine, Gateway(engine), n_workers=n_workers))
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # fatal: exit non-zero so the supervisor restarts us
        print(f"agents fatal: {e!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
