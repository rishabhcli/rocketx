"""Canned Messages API responses (the shapes SDK 1.17 returns) and a fake client. No network."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

from anthropic.types.beta import BetaMessage


def usage(inp=1000, out=200, read=0, w5=0, w1h=0, iterations=None):
    u = {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read,
         "cache_creation_input_tokens": w5 + w1h,
         "cache_creation": {"ephemeral_5m_input_tokens": w5, "ephemeral_1h_input_tokens": w1h}}
    if iterations is not None:
        u["iterations"] = iterations
    return u


def msg(mid, content, stop_reason, model="claude-fable-5-2", u=None, stop_details=None, diagnostics=None):
    return {"id": mid, "type": "message", "role": "assistant", "model": model, "content": content,
            "stop_reason": stop_reason, "stop_sequence": None, "usage": u or usage(),
            "stop_details": stop_details, "diagnostics": diagnostics}


THINK = {"type": "thinking", "thinking": "weighing the payback rows", "signature": "c2lnbmF0dXJl"}


def end_turn(mid, obj, model="claude-fable-5-2", u=None):
    return msg(mid, [THINK, {"type": "text", "text": json.dumps(obj)}], "end_turn", model, u)


def tool_use(mid, calls):
    blocks = [THINK] + [{"type": "tool_use", "id": f"toolu_{i}_{mid}", "name": n, "input": inp}
                        for i, (n, inp) in enumerate(calls)]
    return msg(mid, blocks, "tool_use")


def max_tokens(mid):
    return msg(mid, [THINK, {"type": "text", "text": '{"caption": "cut of'}], "max_tokens")


def refusal(mid, category="reasoning_extraction", recommended_model=None):
    return msg(mid, [{"type": "text", "text": "partial"}], "refusal",
               stop_details={"type": "refusal", "category": category, "explanation": None,
                             "recommended_model": recommended_model})


def fallback_rescue(mid, obj):
    it = [
        {"type": "message", "model": "claude-fable-5-2", "input_tokens": 3000, "output_tokens": 50,
         "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
        {"type": "fallback_message", "model": "claude-opus-4-8", "input_tokens": 3000, "output_tokens": 400,
         "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
    ]
    content = [{"type": "fallback", "from": {"model": "claude-fable-5-2"}, "to": {"model": "claude-opus-4-8"},
                "trigger": {"type": "refusal"}},
               {"type": "text", "text": json.dumps(obj)}]
    return msg(mid, content, "end_turn", model="claude-opus-4-8", u=usage(3000, 400, iterations=it))


class _Stream:
    def __init__(self, m):
        self._m = m

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self._m


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def _next(self, kw):
        r = self.responses.pop(0)
        if callable(r):  # a scripted model: builds its reply from the request (e.g. copies tool results)
            r = r(kw)
        if isinstance(r, Exception):
            raise r
        return BetaMessage.model_validate(r)

    def create(self, **kw):
        self.calls.append(("create", copy.deepcopy(kw)))
        return self._next(kw)

    def stream(self, **kw):
        self.calls.append(("stream", copy.deepcopy(kw)))
        return _Stream(self._next(kw))


def fake_client(*responses):
    m = FakeMessages(responses)
    return SimpleNamespace(beta=SimpleNamespace(messages=m)), m


def tool_results(kw) -> list[dict]:
    """The tool_result payloads in the request's last user turn, parsed."""
    last = kw["messages"][-1]
    return [json.loads(b["content"]) for b in last["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
