"""Cache-economics meter (research/10 §6 step 8; research/14 §1.1.1, §1.3; research/13 §3.4.6, §11 swarm.cache).

The gateway stores diagnostics.cache_miss_reason.type verbatim in agent_calls.cache_miss_reason, NULL when
diagnostics or the reason is null. cache_meter.status_cache() builds /status swarm.cache from the rows.
Recorded responses only; no network.
"""
import jsonschema
import pytest
from sqlalchemy import text

import agents_canned as canned
from agents_fixtures import T0_MS, make_engine
from ground_segment.agents import cache_meter
from ground_segment.agents.gateway import Gateway
from ground_segment.common import db

DIRECTIVE_LIKE = {"type": "object", "additionalProperties": False, "required": ["status", "justification"],
                  "properties": {"status": {"type": "string"}, "justification": {"type": "string"}}}
OK = {"status": "done", "justification": "Hold."}
SYSTEM = [{"type": "text", "text": "FROZEN PREFIX"}]
USER = [{"role": "user", "content": [{"type": "text", "text": "<digest built_at_tick=\"812\"></digest>"}]}]

# research/13 §11: the swarm.cache object, verbatim
CACHE_SCHEMA = {"type": "object", "additionalProperties": {
    "type": "object", "additionalProperties": False,
    "required": ["read_share", "saved_usd", "last_miss_reason", "last_miss_tick"],
    "properties": {"read_share": {"type": ["number", "null"]}, "saved_usd": {"type": "number"},
                   "last_miss_reason": {"type": ["string", "null"]},
                   "last_miss_tick": {"type": ["integer", "null"]}}}}


def miss(kind, tokens=4100):
    reason = {"type": kind} if kind in ("previous_message_not_found", "unavailable") else \
        {"type": kind, "cache_missed_input_tokens": tokens}
    return {"cache_miss_reason": reason}


def diag_msg(mid, diagnostics, u=None, model="claude-fable-5-2"):
    m = canned.end_turn(mid, OK, model=model, u=u)
    m["diagnostics"] = diagnostics
    return m


class Clock:
    def __init__(self, t=T0_MS):
        self.t = t

    def __call__(self):
        self.t += 1000
        return self.t


def strat(gw, task_id):
    return gw.complete_structured(task_id=task_id, role="strategist", prompt_id="strategist.directive",
                                  prompt_version="v1", model="claude-fable-5-2", effort="high", system_blocks=SYSTEM,
                                  messages=USER, schema=DIRECTIVE_LIKE, max_tokens=16000)


def calls(eng):
    with eng.connect() as c:
        return [dict(r._mapping) for r in c.execute(text("SELECT * FROM agent_calls ORDER BY created_ms"))]


@pytest.mark.parametrize("diagnostics,stored", [
    (None, None),                                         # nothing diverged before the last breakpoint
    ({"cache_miss_reason": None}, None),                  # comparison not ready
    (miss("model_changed"), "model_changed"),
    (miss("system_changed"), "system_changed"),
    (miss("tools_changed"), "tools_changed"),
    (miss("messages_changed"), "messages_changed"),
    (miss("previous_message_not_found"), "previous_message_not_found"),
    (miss("unavailable"), "unavailable"),
])
def test_gateway_stores_the_cache_miss_reason_verbatim(tmp_path, diagnostics, stored):
    eng = make_engine(tmp_path)
    client, _ = canned.fake_client(diag_msg("msg_1", diagnostics))
    assert strat(Gateway(eng, client), "AT-1").status == "ok"
    assert calls(eng)[0]["cache_miss_reason"] == stored


def test_an_unknown_reason_type_is_stored_as_given():
    from anthropic.types.beta import BetaMessage
    m = BetaMessage.construct(**diag_msg("msg_9", {"cache_miss_reason": {"type": "brand_new_reason"}}))
    assert Gateway.cache_miss_reason(m) == "brand_new_reason"
    assert Gateway.cache_miss_reason(BetaMessage.construct(**diag_msg("msg_10", None))) is None


def test_a_refusal_records_its_reason_too(tmp_path):
    eng = make_engine(tmp_path)
    ref = canned.refusal("msg_r")
    ref["diagnostics"] = miss("tools_changed")
    client, _ = canned.fake_client(ref)
    assert strat(Gateway(eng, client), "AT-1").status == "refusal"
    assert calls(eng)[0]["cache_miss_reason"] == "tools_changed"


def _task(c, task_id, prompt_id, role, built_at_tick, canary=0):
    c.execute(text("""INSERT INTO agent_tasks (task_id, role, kind, priority, dedupe_key, brief_json, prompt_id,
                      prompt_version, model, effort, built_at_tick, status, canary, created_ms)
                      VALUES (:t, :r, 'directive', 2, :t, '{}', :p, 'v1', 'claude-fable-5-2', 'high', :b, 'done',
                      :canary, 1)"""),
              {"t": task_id, "r": role, "p": prompt_id, "b": built_at_tick, "canary": canary})


def test_status_cache_per_card_from_recorded_responses(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        _task(c, "AT-1", "strategist.directive", "strategist", 800)
        _task(c, "AT-2", "strategist.directive", "strategist", 890)
        _task(c, "AT-3", "strategist.directive", "strategist", 980)
        _task(c, "AT-9", "strategist.directive", "strategist", 990, canary=1)
    client, _ = canned.fake_client(
        diag_msg("msg_1", None, u=canned.usage(1000, 200, read=0, w5=9000)),                 # first write
        diag_msg("msg_2", miss("messages_changed"), u=canned.usage(1000, 200, read=9000)),     # expected divergence
        diag_msg("msg_3", miss("system_changed"), u=canned.usage(1000, 200, read=0, w5=9000)),  # alarm: prefix changed
        diag_msg("msg_9", miss("model_changed"), u=canned.usage(1000, 200, read=9000)),       # canary: excluded
    )
    gw = Gateway(eng, client, clock=Clock())
    for t in ("AT-1", "AT-2", "AT-3"):
        strat(gw, t)
    gw.complete_structured(task_id="AT-9", role="strategist", prompt_id="strategist.directive", prompt_version="v1",
                           model="claude-fable-5-2", effort="high", system_blocks=SYSTEM, messages=USER,
                           schema=DIRECTIVE_LIKE, max_tokens=16000, canary=1)
    with eng.connect() as c:
        cache = cache_meter.status_cache(c)
    jsonschema.validate(cache, CACHE_SCHEMA)
    s = cache["strategist.directive"]
    # read share = cache reads / all input tokens (uncached + reads + writes): 9000 / (3000 + 9000 + 18000)
    assert s["read_share"] == pytest.approx(9000 / 30000)
    # saved = reads x (p_in - p_read) - 5-min writes x (p_w5 - p_in), Fable 5.2 rates
    assert s["saved_usd"] == pytest.approx((9000 * (8.00 - 0.20) - 18000 * (10.00 - 8.00)) / 1e6)
    assert (s["last_miss_reason"], s["last_miss_tick"]) == ("system_changed", 980)
    assert set(cache) == {"strategist.directive"}


def test_status_cache_prices_each_iteration_at_its_own_model_and_1h_writes(tmp_path):
    eng = make_engine(tmp_path)
    it = [{"type": "message", "model": "claude-fable-5-2", "input_tokens": 100, "output_tokens": 10,
           "cache_read_input_tokens": 5000, "cache_creation_input_tokens": 2000,
           "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 2000}},
          {"type": "fallback_message", "model": "claude-opus-4-8", "input_tokens": 100, "output_tokens": 10,
           "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 0}]
    with eng.begin() as c:
        _task(c, "AT-5", "reviewer", "reviewer", 700)
        c.execute(text("""INSERT INTO agent_calls (call_id, task_id, role, model, served_model, effort, prompt_version,
                          cache_miss_reason, in_tok, out_tok, cache_read_tok, cache_write_tok, cost_usd, usage_json,
                          latency_ms, created_ms) VALUES ('AC-1', 'AT-5', 'reviewer', 'claude-fable-5-2',
                          'claude-opus-4-8', 'medium', 'v1', NULL, 200, 20, 8000, 2000, 0.1, :u, 10, :ms)"""),
                  {"u": db.dumps_json(canned.usage(100, 10, read=3000, iterations=it)), "ms": T0_MS})
        cache = cache_meter.status_cache(c)
    s = cache["reviewer"]
    assert s["read_share"] == pytest.approx(8000 / 10200)
    want = (5000 * (8.00 - 0.20) - 2000 * (16.00 - 8.00) + 3000 * (5.00 - 0.50)) / 1e6
    assert s["saved_usd"] == pytest.approx(want)
    assert (s["last_miss_reason"], s["last_miss_tick"]) == (None, None)


def test_a_call_without_its_task_row_is_keyed_by_role(tmp_path):
    eng = make_engine(tmp_path)
    client, _ = canned.fake_client(diag_msg("msg_1", miss("unavailable"), u=canned.usage(1000, 10, read=500)))
    strat(Gateway(eng, client), "AT-gone")
    with eng.connect() as c:
        cache = cache_meter.status_cache(c)
    assert cache == {"strategist": {"read_share": pytest.approx(500 / 1500), "saved_usd": pytest.approx(500 * 7.8 / 1e6),
                                    "last_miss_reason": "unavailable", "last_miss_tick": None}}


def test_alarm_reasons_are_the_prefix_ones():
    assert cache_meter.ALARM_REASONS == {"model_changed", "system_changed", "tools_changed"}
    assert cache_meter.is_alarm("system_changed") and not cache_meter.is_alarm("messages_changed")
    assert not cache_meter.is_alarm(None)
