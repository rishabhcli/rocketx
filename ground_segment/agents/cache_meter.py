"""The cache-economics meter (research/10 §6 step 8; research/14 §1.1.1; research/13 §11 swarm.cache).

status_cache(conn) builds the /status `swarm.cache` object from agent_calls, keyed by prompt card (the call's
agent_tasks.prompt_id; the call's role when its task row is gone):
- read_share: cache-read tokens / all input tokens (uncached + cache reads + cache writes); null with no input.
- saved_usd: net dollars saved against sending every input token uncached, priced per usage entry and model
  (pricing.cache_saved_usd: read savings minus the write premium; negative while a cache is only being written).
- last_miss_reason: the newest non-null agent_calls.cache_miss_reason, verbatim from the API's diagnostics.
- last_miss_tick: that call's task built_at_tick (agent_calls has no tick column); null without a task row.
Canary and eval calls (agent_calls.canary = 1) are left out, as /status usd_last_hour leaves them out.

Read-only; S5's /status (ground_segment/web/app.py) can call it like the pricer's economy helpers.
Strategist digests always diverge in message history (messages_changed is expected). The meter alarms only
on a changed prefix: model, system or tools (is_alarm).
"""
from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.engine import Connection

from . import pricing

ALARM_REASONS = frozenset({"model_changed", "system_changed", "tools_changed"})

CALLS = text("""
SELECT c.role, c.model, c.served_model, c.in_tok, c.cache_read_tok, c.cache_write_tok, c.cache_miss_reason,
       c.usage_json, c.created_ms, t.prompt_id, t.built_at_tick
FROM agent_calls c LEFT JOIN agent_tasks t ON t.task_id = c.task_id
WHERE c.canary = 0
ORDER BY c.created_ms, c.call_id
""")


def is_alarm(reason: str | None) -> bool:
    return reason in ALARM_REASONS


def status_cache(conn: Connection) -> dict[str, dict]:
    acc: dict[str, dict] = {}
    for r in conn.execute(CALLS):
        key = r.prompt_id or r.role
        s = acc.setdefault(key, {"input": 0, "read": 0, "saved": 0.0, "miss": None, "miss_tick": None})
        s["input"] += int(r.in_tok) + int(r.cache_read_tok) + int(r.cache_write_tok)
        s["read"] += int(r.cache_read_tok)
        try:
            usage = json.loads(r.usage_json or "{}")
        except ValueError:
            usage = {}
        if usage:
            s["saved"] += pricing.cache_saved_usd(usage, response_model=r.served_model or r.model,
                                                  requested_model=r.model)
        if r.cache_miss_reason:  # rows come oldest first, so the last one seen is the newest
            s["miss"] = r.cache_miss_reason
            s["miss_tick"] = None if r.built_at_tick is None else int(r.built_at_tick)
    return {key: {"read_share": (s["read"] / s["input"]) if s["input"] else None,
                  "saved_usd": round(s["saved"], 6),
                  "last_miss_reason": s["miss"], "last_miss_tick": s["miss_tick"]}
            for key, s in acc.items()}
