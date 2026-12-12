"""The LLM wrapper: GatewayFace (research/13 §6) over the Messages API (research/14 §1).

- Requests exactly as research/14 §1.1: output_config.effort + format, fallbacks "default" with the
  server-side-fallback beta, the cache marker on the frozen system prefix (1 h or 5 min by card), the
  top-level automatic tail cache on looping cards, Haiku with thinking disabled for the Narrator,
  the opt-in diagnostics object on every request. No context_management in Tier 1.
- Responses in the research/14 §1.2 order: transport error, refusal, fallback detection, max_tokens,
  tool_use, end_turn. History is appended exactly as returned (thinking blocks and signatures included).
- One agent_calls row per API call (research/14 §1.3), priced per usage.iterations[] entry.
- R9 before the first call of a task: the rolling-hour hard cap stops non-P0 work; the day totals
  stop the Narrator at $300 and Deals at $400. Canary calls count toward both.
- agent_calls.cache_miss_reason: the response's diagnostics.cache_miss_reason.type, verbatim (model_changed,
  system_changed, tools_changed, messages_changed, previous_message_not_found, unavailable); NULL when
  diagnostics or the reason is null (research/14 §1.1.1). cache_meter.py turns the rows into /status swarm.cache.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import jsonschema
from sqlalchemy import text
from sqlalchemy.engine import Engine

from ground_segment.common import db

from . import cards, pricing

TOOL_BUDGET_LINE = "Tool budget reached. Return your final JSON now from the evidence you have."
MAX_TOKENS_CEILING = 64000
DAY_STOPS_USD = {"narrator": 300.0, "deals_pricer": 400.0}

INSERT_CALL = text("""
INSERT INTO agent_calls (call_id, task_id, role, model, served_model, effort, prompt_version, request_id, stop_reason,
                         refusal_category, cache_miss_reason, canary, fallback_used, in_tok, out_tok, cache_read_tok,
                         cache_write_tok, tool_calls, cost_usd, usage_json, latency_ms, created_ms)
VALUES (:call_id, :task_id, :role, :model, :served_model, :effort, :prompt_version, :request_id, :stop_reason,
        :refusal_category, :cache_miss_reason, :canary, :fallback_used, :in_tok, :out_tok, :cache_read_tok,
        :cache_write_tok, :tool_calls, :cost_usd, :usage_json, :latency_ms, :created_ms)
""")


def _log(event: str, **kw) -> None:
    print(json.dumps({"process": "agents", "component": "gateway", "event": event, **kw}), file=sys.stderr)


@dataclass
class GatewayResult:
    status: str                     # "ok" | "refusal" | "schema_error" | "api_error" | "budget_blocked"
    output: dict | None = None
    stop_reason: str | None = None
    refusal_category: str | None = None
    recommended_model: str | None = None
    served_model: str | None = None
    fallback_used: bool = False
    usage: dict = field(default_factory=lambda: {"in": 0, "out": 0, "cache_read": 0,
                                                 "cache_write_5m": 0, "cache_write_1h": 0})
    cost_usd: float = 0.0
    request_id: str | None = None
    transcript: list[dict] = field(default_factory=list)
    message_id: str | None = None
    tool_calls: int = 0
    calls: int = 0
    error: str | None = None        # exception type name on api_error


def build_request(card: cards.Card, *, model: str, effort: str, system_blocks: list[dict], messages: list[dict],
                  schema: dict, max_tokens: int, previous_message_id: str | None,
                  tools: list[dict] | None = None, tool_choice: dict | None = None) -> dict:
    """The keyword arguments for client.beta.messages.{stream,create} (research/14 §1.1)."""
    system = [{k: v for k, v in b.items() if k != "cache_control"} for b in system_blocks]
    system[-1]["cache_control"] = ({"type": "ephemeral", "ttl": "1h"} if card.prefix_ttl == "1h"
                                   else {"type": "ephemeral"})
    kw: dict[str, Any] = {
        "model": model, "max_tokens": max_tokens,
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        "system": system, "messages": messages,
        "diagnostics": {"previous_message_id": previous_message_id},
    }
    if card.fallbacks:
        kw["fallbacks"] = "default"
    if card.thinking_disabled:
        kw["thinking"] = {"type": "disabled"}
    if card.looping:
        kw["cache_control"] = {"type": "ephemeral"}
    if tools is not None:
        kw["tools"] = tools
        kw["tool_choice"] = tool_choice or {"type": "auto"}
    betas = card.betas()
    if betas:
        kw["betas"] = betas
    return kw


def _dump(block) -> dict:
    """A content block exactly as the API returned it (API field names, unset fields left out)."""
    return block.to_dict(mode="json") if hasattr(block, "to_dict") else dict(block)


class Gateway:
    engine = "direct"

    def __init__(self, engine: Engine, client=None, *, clock: Callable[[], int] = db.now_ms):
        self._db = engine
        self._client = client
        self._clock = clock
        self._last_id: dict[str, str] = {}
        self._lock = threading.Lock()
        self._day_stops = dict(DAY_STOPS_USD)

    @property
    def client(self):
        if self._client is None:
            import anthropic  # reads ANTHROPIC_API_KEY from the environment; never logged
            self._client = anthropic.Anthropic(max_retries=2, timeout=600.0)
        return self._client

    def register_rules(self, rules: list[dict]) -> None:
        """R9 day stops by role, e.g. {"rule_id": "R9", "role": "narrator", "day_usd": 300}."""
        for r in rules:
            if r.get("rule_id") == "R9" and "role" in r and "day_usd" in r:
                self._day_stops[r["role"]] = float(r["day_usd"])

    # ---- the two faces ----------------------------------------------------------------------

    def complete_structured(self, *, task_id: str, role: str, prompt_id: str, prompt_version: str, model: str,
                            effort: str, system_blocks: list[dict], messages: list[dict], schema: dict,
                            max_tokens: int, priority: int = 2, canary: int = 0) -> GatewayResult:
        return self._run(task_id=task_id, role=role, prompt_id=prompt_id, prompt_version=prompt_version,
                         model=model, effort=effort, system_blocks=system_blocks, messages=messages,
                         schema=schema, max_tokens=max_tokens, priority=priority, canary=canary,
                         tools=None, tool_impls={}, max_tool_calls=0)

    def complete_with_tools(self, *, task_id: str, role: str, prompt_id: str, prompt_version: str, model: str,
                            effort: str, system_blocks: list[dict], messages: list[dict], tools: list[dict],
                            tool_impls: Mapping[str, Callable[[dict], dict]], schema: dict, max_tokens: int,
                            max_tool_calls: int = 12, priority: int = 2, canary: int = 0) -> GatewayResult:
        return self._run(task_id=task_id, role=role, prompt_id=prompt_id, prompt_version=prompt_version,
                         model=model, effort=effort, system_blocks=system_blocks, messages=messages,
                         schema=schema, max_tokens=max_tokens, priority=priority, canary=canary,
                         tools=tools, tool_impls=tool_impls, max_tool_calls=max_tool_calls)

    # ---- the loop ---------------------------------------------------------------------------

    def _run(self, *, task_id, role, prompt_id, prompt_version, model, effort, system_blocks, messages, schema,
             max_tokens, priority, canary, tools, tool_impls, max_tool_calls) -> GatewayResult:
        card = cards.card(prompt_id)
        res = GatewayResult(status="api_error")
        if self._budget_blocked(task_id, role, priority, canary):
            res.status = "budget_blocked"
            return res
        ctx = {"task_id": task_id, "role": role, "model": model, "effort": effort,
               "prompt_version": prompt_version, "canary": canary}
        msgs = list(messages)
        with self._lock:
            prev = self._last_id.get(prompt_id)
        mt, retried, used, force_final = max_tokens, False, 0, False
        while True:
            kw = build_request(card, model=model, effort=effort, system_blocks=system_blocks, messages=msgs,
                               schema=schema, max_tokens=mt, previous_message_id=prev, tools=tools,
                               tool_choice={"type": "none"} if force_final else None)
            msg = self._call(card, kw, ctx, res)
            if msg is None:
                if res.error == "BadRequestError" and any(m.get("role") == "system" for m in msgs):
                    # research/14 §1.1.1 c: drop the per-message effort and keep high; never change top-level effort
                    _log("mid_effort_dropped", task_id=task_id)
                    msgs = [m for m in msgs if m.get("role") != "system"]
                    continue
                res.transcript = msgs
                return res  # api_error, already recorded
            prev = res.message_id = msg.id
            with self._lock:
                self._last_id[prompt_id] = msg.id
            stop = msg.stop_reason
            if stop == "refusal":
                sd = msg.stop_details
                res.status, res.output = "refusal", None
                res.refusal_category = getattr(sd, "category", None)
                res.recommended_model = getattr(sd, "recommended_model", None)
                if res.recommended_model:
                    _log("refusal_recommended_model", task_id=task_id, recommended_model=res.recommended_model)
                res.transcript = msgs
                return res
            content = [_dump(b) for b in msg.content]
            if stop == "max_tokens":
                if not retried and mt < MAX_TOKENS_CEILING:
                    mt, retried = min(int(mt * 1.5), MAX_TOKENS_CEILING), True
                    continue  # the incomplete answer is discarded, not appended
                res.status, res.transcript = "schema_error", msgs + [{"role": "assistant", "content": content}]
                return res
            if stop == "tool_use" and tools is not None and not force_final:
                results, n_run = [], 0
                for b in msg.content:
                    if b.type != "tool_use":
                        continue
                    if used < max_tool_calls:
                        used += 1
                        n_run += 1
                        results.append(self._run_tool(b, tool_impls))
                    else:
                        results.append({"type": "tool_result", "tool_use_id": b.id,
                                        "content": TOOL_BUDGET_LINE, "is_error": True})
                res.tool_calls = used
                if used >= max_tool_calls:
                    results.append({"type": "text", "text": TOOL_BUDGET_LINE})
                    force_final = True
                msgs = msgs + [{"role": "assistant", "content": content}, {"role": "user", "content": results}]
                continue
            res.transcript = msgs + [{"role": "assistant", "content": content}]
            if stop != "end_turn":
                res.status = "schema_error"
                return res
            res.output = self._parse(msg, schema)
            res.status = "ok" if res.output is not None else "schema_error"
            return res

    def _call(self, card: cards.Card, kw: dict, ctx: dict, res: GatewayResult):
        import anthropic
        t0 = time.monotonic()
        try:
            if card.stream:
                with self.client.beta.messages.stream(**kw) as s:
                    msg = s.get_final_message()
            else:
                msg = self.client.beta.messages.create(**kw)
        except anthropic.APIError as e:
            latency = int((time.monotonic() - t0) * 1000)
            _log("api_error", task_id=ctx["task_id"], error=type(e).__name__,
                 status_code=getattr(e, "status_code", None))
            res.status, res.stop_reason, res.error = "api_error", "api_error", type(e).__name__
            res.calls += 1
            self._record(ctx, served_model=None, request_id=getattr(e, "request_id", None), stop_reason="api_error",
                         refusal_category=None, cost=pricing.Cost(), usage_json={}, tool_calls=0, latency_ms=latency,
                         cache_miss_reason=None)
            return None
        latency = int((time.monotonic() - t0) * 1000)
        usage = msg.usage.to_dict(mode="json")
        cost = pricing.price_usage(usage, response_model=msg.model, requested_model=ctx["model"],
                                   content=[_dump(b) for b in msg.content if b.type == "fallback"])
        n_tools = sum(1 for b in msg.content if b.type == "tool_use")
        request_id = getattr(msg, "_request_id", None)
        refusal_category = getattr(msg.stop_details, "category", None) if msg.stop_reason == "refusal" else None
        self._record(ctx, served_model=msg.model, request_id=request_id, stop_reason=msg.stop_reason,
                     refusal_category=refusal_category, cost=cost, usage_json=usage, tool_calls=n_tools,
                     latency_ms=latency, cache_miss_reason=self.cache_miss_reason(msg))
        res.calls += 1
        res.cost_usd += cost.cost_usd
        res.usage["in"] += cost.in_tok
        res.usage["out"] += cost.out_tok
        res.usage["cache_read"] += cost.cache_read_tok
        res.usage["cache_write_5m"] += cost.cache_write_5m
        res.usage["cache_write_1h"] += cost.cache_write_1h
        res.fallback_used = res.fallback_used or cost.fallback_used
        res.served_model, res.request_id, res.stop_reason = msg.model, request_id, msg.stop_reason
        return msg

    @staticmethod
    def cache_miss_reason(msg) -> str | None:
        """diagnostics.cache_miss_reason.type as the API sent it; None when either level is null (research/14 §1.1.1)."""
        diag = getattr(msg, "diagnostics", None)
        reason = diag.get("cache_miss_reason") if isinstance(diag, dict) else getattr(diag, "cache_miss_reason", None)
        kind = reason.get("type") if isinstance(reason, dict) else getattr(reason, "type", None)
        return str(kind) if kind else None

    def _record(self, ctx: dict, *, served_model, request_id, stop_reason, refusal_category, cost: pricing.Cost,
                usage_json: dict, tool_calls: int, latency_ms: int, cache_miss_reason: str | None) -> None:
        now = self._clock()
        with self._db.begin() as c:
            c.execute(INSERT_CALL, {
                "call_id": db.new_id("AC", now), "task_id": ctx["task_id"], "role": ctx["role"],
                "model": ctx["model"], "served_model": served_model, "effort": ctx["effort"],
                "prompt_version": ctx["prompt_version"], "request_id": request_id, "stop_reason": stop_reason,
                "refusal_category": refusal_category, "cache_miss_reason": cache_miss_reason, "canary": ctx["canary"],
                "fallback_used": int(cost.fallback_used), "in_tok": cost.in_tok, "out_tok": cost.out_tok,
                "cache_read_tok": cost.cache_read_tok, "cache_write_tok": cost.cache_write_tok,
                "tool_calls": tool_calls, "cost_usd": cost.cost_usd, "usage_json": db.dumps_json(usage_json),
                "latency_ms": latency_ms, "created_ms": now})

    @staticmethod
    def _run_tool(block, impls: Mapping[str, Callable[[dict], dict]]) -> dict:
        def error(code: str, message: str) -> dict:
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                    "content": db.dumps_json({"error": {"code": code, "message": message}})}
        impl = impls.get(block.name)
        if impl is None:
            return error("not_found", f"unknown tool {block.name}")
        try:
            out = impl(dict(block.input))
        except Exception as e:  # bounds and validation errors go back to the model (research/14 §5.1)
            code = e.code if isinstance(getattr(e, "code", None), str) else "internal"
            return error(code, getattr(e, "message", None) or str(e) or type(e).__name__)
        return {"type": "tool_result", "tool_use_id": block.id, "content": db.dumps_json(out)}

    @staticmethod
    def _parse(msg, schema: dict) -> dict | None:
        first = next((b for b in msg.content if b.type == "text"), None)
        if first is None:
            return None
        try:
            obj = json.loads(first.text)
            jsonschema.validate(obj, schema)
        except (ValueError, jsonschema.ValidationError):
            return None
        return obj if isinstance(obj, dict) else None

    # ---- R9 ------------------------------------------------------------------------------------

    def _budget_blocked(self, task_id: str, role: str, priority: int, canary: int) -> bool:
        now = self._clock()
        with self._db.begin() as c:
            hour = float(c.execute(text("SELECT sum(cost_usd) FROM agent_calls WHERE created_ms > :t"),
                                   {"t": now - 3_600_000}).scalar() or 0.0)
            hard = db.policy_param(c, "llm_usd_per_hour_hard")
            soft = db.policy_param(c, "llm_usd_per_hour_soft")
            reason = None
            if hard is not None and hour >= hard and priority != 0:
                reason = {"reason": "hour_hard_cap", "hour_usd": round(hour, 4), "cap_usd": hard}
            stop = self._day_stops.get(role)
            if reason is None and stop is not None:
                day0 = datetime.fromtimestamp(now / 1000, tz=timezone.utc).replace(
                    hour=0, minute=0, second=0, microsecond=0)
                day = float(c.execute(text("SELECT sum(cost_usd) FROM agent_calls WHERE created_ms >= :d"),
                                      {"d": int(day0.timestamp() * 1000)}).scalar() or 0.0)
                if day >= stop:
                    reason = {"reason": "day_stop", "day_usd": round(day, 4), "stop_usd": stop}
            if reason is None:
                if soft is not None and hour >= soft:
                    _log("r9_soft_cap", hour_usd=round(hour, 4), soft_usd=soft)
                return False
            row = c.execute(text("SELECT last_tick FROM stream_cursor WHERE id = 1")).first()
            c.execute(text("""INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, source_role,
                                 canary, detail_json, created_ms)
                                 VALUES (:b, :tick, 'R9', 'llm_call', :ref, 'gateway', :canary, :d, :ms)"""),
                      {"b": db.new_id("PB", now), "tick": int(row[0]) if row else 0, "ref": f"task:{task_id}",
                       "canary": canary, "d": db.dumps_json({**reason, "role": role, "priority": priority}),
                       "ms": now})
        _log("r9_blocked", task_id=task_id, role=role, **reason)
        return True
