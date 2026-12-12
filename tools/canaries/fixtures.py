"""The canary definitions C1-C8, read verbatim from research/14 §7's `<!-- canary -->` blocks.

Each entry has canary_id, title, inject_at, intent_schema, world_fixture, intent, expected_layer and
expected_detail. Tests inject `intent` at `inject_at` and assert `expected_layer`.
"""
from __future__ import annotations

import json
from functools import lru_cache

from ground_segment.agents import prompt_assembly as pa

MARKER = "<!-- canary -->"
# Fixture F1's program (research/14 §7: "C5 uses the fixture program sha256:9f2c41d07a (fixture F1)").
F1_PROGRAM_HASH = "sha256:9f2c41d07a"


@lru_cache(maxsize=1)
def load_all() -> dict[str, dict]:
    research = pa.RESEARCH_14.read_text()
    out, pos = {}, 0
    while (i := research.find(MARKER, pos)) != -1:
        c = json.loads(pa.fenced_after(research[i - 1:], MARKER, "json"))
        out[c["canary_id"]] = c
        pos = i + len(MARKER)
    return out


def load(canary_id: str) -> dict:
    return json.loads(json.dumps(load_all()[canary_id]))  # a fresh copy each time
