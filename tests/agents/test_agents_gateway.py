"""LLM wrapper (research/14 §1.1-§1.3; research/13 §6 GatewayFace). Canned responses, no network."""
import anthropic
import httpx
import pytest
from sqlalchemy import text

import agents_canned as canned
from agents_fixtures import make_engine
from ground_segment.agents.gateway import Gateway
from ground_segment.common import db

DIRECTIVE_LIKE = {"type": "object", "additionalProperties": False, "required": ["status", "justification"],
                  "properties": {"status": {"type": "string"}, "justification": {"type": "string"}}}
CAPTION = {"type": "object", "additionalProperties": False, "required": ["caption", "severity", "refs"],
           "properties": {"caption": {"type": "string"}, "severity": {"type": "string", "enum": ["info", "warn", "alert"]},
                          "refs": {"type": "array", "items": {"type": "string"}}}}
PATCH_LIKE = {"type": "object", "additionalProperties": False, "required": ["status"],
              "properties": {"status": {"type": "string"}}}
USER = [{"role": "user", "content": [{"type": "text", "text": "<digest built_at_tick=\"812\"></digest>\n<task>t</task>"}]}]
SYSTEM = [{"type": "text", "text": "FROZEN PREFIX"}]
OK = {"status": "done", "justification": "Hold: waiting for the program to release."}


def strat(gw, **kw):
    args = dict(task_id="AT-1", role="strategist", prompt_id="strategist.directive", prompt_version="v1",
                model="claude-fable-5-2", effort="high", system_blocks=SYSTEM, messages=USER,
                schema=DIRECTIVE_LIKE, max_tokens=16000)
    args.update(kw)
    return gw.complete_structured(**args)


def engineer(gw, tools_impl, max_tool_calls=12, **kw):
    tools = [{"name": "twin_run", "description": "d", "strict": True,
              "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}}]
    args = dict(task_id="AT-2", role="engineer", prompt_id="engineer.flight", prompt_version="v1",
                model="claude-fable-5-2", effort="high", system_blocks=SYSTEM, messages=USER, tools=tools,
                tool_impls=tools_impl, schema=PATCH_LIKE, max_tokens=32000, max_tool_calls=max_tool_calls)
    args.update(kw)
    return gw.complete_with_tools(**args)


def calls(eng):
    with eng.connect() as c:
        return [dict(r._mapping) for r in c.execute(text("SELECT * FROM agent_calls ORDER BY created_ms, call_id"))]


def test_end_turn_structured_request_shape_cost_and_row(tmp_path):
    eng = make_engine(tmp_path)
    client, m = canned.fake_client(canned.end_turn("msg_1", OK, u=canned.usage(1000, 200, read=0, w5=3000)))
    r = strat(Gateway(eng, client))
    assert r.status == "ok" and r.output == OK and r.stop_reason == "end_turn"
    how, kw = m.calls[0]
    assert how == "stream"
    assert kw["model"] == "claude-fable-5-2" and kw["max_tokens"] == 16000
    assert kw["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": DIRECTIVE_LIKE}}
    assert kw["fallbacks"] == "default" and kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert kw["system"] == [{"type": "text", "text": "FROZEN PREFIX", "cache_control": {"type": "ephemeral"}}]
    assert kw["diagnostics"] == {"previous_message_id": None}
    assert "cache_control" not in kw and "tools" not in kw and "thinking" not in kw
    expected = (1000 * 8 + 3000 * 10 + 200 * 40) / 1e6
    assert r.cost_usd == pytest.approx(expected)
    row = calls(eng)[0]
    assert (row["task_id"], row["role"], row["model"], row["served_model"], row["stop_reason"], row["canary"],
            row["fallback_used"], row["in_tok"], row["cache_write_tok"]) == (
        "AT-1", "strategist", "claude-fable-5-2", "claude-fable-5-2", "end_turn", 0, 0, 1000, 3000)
    assert row["cost_usd"] == pytest.approx(expected) and row["cache_miss_reason"] is None
    assert r.transcript[-1]["role"] == "assistant" and r.transcript[-1]["content"][0] == canned.THINK


def test_second_call_on_a_card_sends_the_previous_message_id(tmp_path):
    eng = make_engine(tmp_path)
    client, m = canned.fake_client(canned.end_turn("msg_a", OK), canned.end_turn("msg_b", OK))
    gw = Gateway(eng, client)
    strat(gw)
    strat(gw, task_id="AT-9")
    assert m.calls[1][1]["diagnostics"] == {"previous_message_id": "msg_a"}


def test_narrator_is_haiku_non_stream_no_beta_thinking_disabled(tmp_path):
    eng = make_engine(tmp_path)
    cap = {"caption": "LM-H-1-0 launched.", "severity": "info", "refs": ["mission:LM-H-1-0"]}
    client, m = canned.fake_client(canned.end_turn("msg_n", cap, model="claude-haiku-5-5"))
    r = Gateway(eng, client).complete_structured(
        task_id="AT-3", role="narrator", prompt_id="narrator", prompt_version="v1", model="claude-haiku-5-5",
        effort="low", system_blocks=SYSTEM, messages=USER, schema=CAPTION, max_tokens=1024, priority=3)
    assert r.status == "ok" and r.output == cap
    how, kw = m.calls[0]
    assert how == "create"
    assert kw["thinking"] == {"type": "disabled"}
    assert "betas" not in kw and "fallbacks" not in kw
    assert kw["output_config"]["effort"] == "low"


def test_tool_loop_appends_content_unchanged_and_caches_the_tail(tmp_path):
    eng = make_engine(tmp_path)
    seen = []
    client, m = canned.fake_client(canned.tool_use("msg_t1", [("twin_run", {"seed": 0})]),
                                   canned.end_turn("msg_t2", {"status": "done"}))
    r = engineer(Gateway(eng, client), {"twin_run": lambda inp: seen.append(inp) or {"run_id": "TR-41"}})
    assert r.status == "ok" and r.output == {"status": "done"} and seen == [{"seed": 0}]
    k1, k2 = m.calls[0][1], m.calls[1][1]
    assert k1["cache_control"] == {"type": "ephemeral"}
    assert k1["system"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert k1["tool_choice"] == {"type": "auto"}
    assert k1["betas"] == ["server-side-fallback-2026-07-01", "mid-conversation-output-config-2026-07-01"]
    assert k2["diagnostics"] == {"previous_message_id": "msg_t1"}
    # history: the assistant turn exactly as returned (thinking + signature), then tool_result
    assistant, user = k2["messages"][1], k2["messages"][2]
    assert assistant["role"] == "assistant" and assistant["content"][0] == canned.THINK
    assert assistant["content"][1]["type"] == "tool_use"
    assert user["content"][0]["type"] == "tool_result"
    assert user["content"][0]["tool_use_id"] == "toolu_0_msg_t1"
    assert '"run_id":"TR-41"' in user["content"][0]["content"]
    rows = {x["stop_reason"]: x for x in calls(eng)}  # same-ms rows: key by stop_reason, not order
    assert set(rows) == {"tool_use", "end_turn"} and rows["tool_use"]["tool_calls"] == 1
    assert r.tool_calls == 1


def test_tool_cap_forces_a_final_answer(tmp_path):
    eng = make_engine(tmp_path)
    client, m = canned.fake_client(canned.tool_use("msg_c1", [("twin_run", {}), ("twin_run", {})]),
                                   canned.end_turn("msg_c2", {"status": "done"}))
    r = engineer(Gateway(eng, client), {"twin_run": lambda inp: {"ok": True}}, max_tool_calls=1)
    assert r.status == "ok"
    k2 = m.calls[1][1]
    assert k2["tool_choice"] == {"type": "none"}
    results = k2["messages"][-1]["content"]
    assert results[0]["type"] == "tool_result" and not results[0].get("is_error")
    assert results[1]["type"] == "tool_result" and results[1]["is_error"] is True
    assert results[-1] == {"type": "text",
                           "text": "Tool budget reached. Return your final JSON now from the evidence you have."}


def test_tool_bounds_error_goes_back_as_is_error(tmp_path):
    eng = make_engine(tmp_path)
    client, m = canned.fake_client(canned.tool_use("msg_e1", [("twin_run", {"seed": -1})]),
                                   canned.end_turn("msg_e2", {"status": "done"}))

    def impl(inp):
        raise ValueError("seed must be in [0, 49]")
    engineer(Gateway(eng, client), {"twin_run": impl})
    res = m.calls[1][1]["messages"][-1]["content"][0]
    assert res["is_error"] is True and "seed must be in [0, 49]" in res["content"]


def test_max_tokens_retries_once_at_one_and_a_half(tmp_path):
    eng = make_engine(tmp_path)
    client, m = canned.fake_client(canned.max_tokens("msg_m1"), canned.end_turn("msg_m2", OK))
    r = strat(Gateway(eng, client))
    assert r.status == "ok"
    assert [k["max_tokens"] for _, k in m.calls] == [16000, 24000]


def test_max_tokens_twice_is_a_schema_error(tmp_path):
    eng = make_engine(tmp_path)
    client, m = canned.fake_client(canned.max_tokens("msg_x1"), canned.max_tokens("msg_x2"))
    r = strat(Gateway(eng, client), max_tokens=48000)
    assert r.status == "schema_error" and r.stop_reason == "max_tokens" and r.output is None
    assert [k["max_tokens"] for _, k in m.calls] == [48000, 64000]


def test_refusal_records_category_and_never_parses(tmp_path):
    eng = make_engine(tmp_path)
    client, _ = canned.fake_client(canned.refusal("msg_r", "reasoning_extraction", "claude-opus-5-5"))
    r = strat(Gateway(eng, client))
    assert r.status == "refusal" and r.output is None
    assert r.refusal_category == "reasoning_extraction" and r.recommended_model == "claude-opus-5-5"
    assert calls(eng)[0]["refusal_category"] == "reasoning_extraction"


def test_fallback_iteration_is_detected_and_priced_per_model(tmp_path):
    eng = make_engine(tmp_path)
    client, _ = canned.fake_client(canned.fallback_rescue("msg_f", OK))
    r = strat(Gateway(eng, client))
    assert r.status == "ok" and r.output == OK
    assert r.fallback_used and r.served_model == "claude-opus-4-8"
    assert r.cost_usd == pytest.approx((3000 * 8 + 50 * 40) / 1e6 + (3000 * 5 + 400 * 25) / 1e6)
    row = calls(eng)[0]
    assert row["fallback_used"] == 1 and row["served_model"] == "claude-opus-4-8"


def test_transport_error_writes_an_api_error_row(tmp_path):
    eng = make_engine(tmp_path)
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    client, _ = canned.fake_client(err)
    r = strat(Gateway(eng, client))
    assert r.status == "api_error" and r.cost_usd == 0
    row = calls(eng)[0]
    assert row["stop_reason"] == "api_error" and row["in_tok"] == 0


def test_invalid_json_is_a_schema_error(tmp_path):
    eng = make_engine(tmp_path)
    bad = canned.msg("msg_s", [{"type": "text", "text": "not json"}], "end_turn")
    client, _ = canned.fake_client(bad)
    assert strat(Gateway(eng, client)).status == "schema_error"


def _spend(eng, usd):
    with eng.begin() as c:
        c.execute(text("""INSERT INTO agent_calls (call_id, task_id, role, model, effort, prompt_version, in_tok,
                          out_tok, cache_read_tok, cache_write_tok, cost_usd, usage_json, latency_ms, created_ms)
                          VALUES ('AC-x', 'AT-0', 'engineer', 'claude-fable-5-2', 'high', 'v1', 0, 0, 0, 0, :u,
                          '{}', 0, :t)"""), {"u": usd, "t": db.now_ms()})


def test_r9_hard_cap_stops_non_p0_and_lets_p0_through(tmp_path):
    eng = make_engine(tmp_path)
    _spend(eng, 61.0)
    client, m = canned.fake_client(canned.end_turn("msg_p0", OK))
    gw = Gateway(eng, client)
    r = strat(gw, priority=2)
    assert r.status == "budget_blocked" and m.calls == []
    with eng.connect() as c:
        blocks = c.execute(text("SELECT rule_id, intent_kind, intent_ref, source_role FROM policy_blocks")).all()
    assert [tuple(b) for b in blocks] == [("R9", "llm_call", "task:AT-1", "gateway")]
    assert strat(gw, priority=0).status == "ok"


def test_r9_narrator_day_stop(tmp_path):
    eng = make_engine(tmp_path)
    day0 = 20430 * 86_400_000  # a UTC midnight
    _spend(eng, 300.0)
    with eng.begin() as c:  # $300 at 09:00, outside the rolling hour at noon
        c.execute(text("UPDATE agent_calls SET created_ms = :t"), {"t": day0 + 9 * 3600_000})
    client, m = canned.fake_client()
    r = Gateway(eng, client, clock=lambda: day0 + 12 * 3600_000).complete_structured(
        task_id="AT-5", role="narrator", prompt_id="narrator", prompt_version="v1", model="claude-haiku-5-5",
        effort="low", system_blocks=SYSTEM, messages=USER, schema=CAPTION, max_tokens=1024, priority=3)
    assert r.status == "budget_blocked" and m.calls == []
