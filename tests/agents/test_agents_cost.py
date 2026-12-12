"""research/14 §1.3: the cost formula on recorded usage objects, and the §1.1 card settings."""
import pytest

from ground_segment.agents import cards, pricing


def test_fable_top_level_usage_without_iterations():
    usage = {
        "input_tokens": 1000, "output_tokens": 500, "cache_read_input_tokens": 4000,
        "cache_creation_input_tokens": 2000,
        "cache_creation": {"ephemeral_5m_input_tokens": 2000, "ephemeral_1h_input_tokens": 0},
    }
    c = pricing.price_usage(usage, response_model="claude-fable-5-2", requested_model="claude-fable-5-2")
    # 1000*8 + 4000*0.20 + 2000*10 + 0*16 + 500*40 = 8000 + 800 + 20000 + 20000 = 48800 -> $0.0488
    assert c.cost_usd == pytest.approx(0.0488)
    assert (c.in_tok, c.out_tok, c.cache_read_tok, c.cache_write_5m, c.cache_write_1h) == (1000, 500, 4000, 2000, 0)


def test_one_hour_writes_use_the_1h_price():
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
             "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1_000_000}}
    c = pricing.price_usage(usage, response_model="claude-fable-5-2", requested_model="claude-fable-5-2")
    assert c.cost_usd == pytest.approx(16.0)
    assert c.cache_write_1h == 1_000_000


def test_fallback_rescue_prices_each_iteration_by_its_own_model():
    # A declined Fable attempt plus an Opus 4.8 rescue: top-level usage covers only the rescue,
    # so pricing it alone would miss the declined attempt (research/14 §1.3).
    usage = {
        "input_tokens": 3000, "output_tokens": 800, "cache_read_input_tokens": 0,
        "iterations": [
            {"type": "message", "model": "claude-fable-5-2", "input_tokens": 3000, "output_tokens": 100,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
             "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}},
            {"type": "fallback_message", "model": "claude-opus-4-8", "input_tokens": 3000, "output_tokens": 800,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
             "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}},
        ],
    }
    c = pricing.price_usage(usage, response_model="claude-opus-4-8", requested_model="claude-fable-5-2")
    fable = (3000 * 8 + 100 * 40) / 1e6
    opus = (3000 * 5 + 800 * 25) / 1e6
    assert c.cost_usd == pytest.approx(fable + opus)
    assert c.fallback_used is True
    assert c.in_tok == 6000 and c.out_tok == 900


def test_iteration_without_model_takes_requested_then_fallback_block_target():
    usage = {
        "input_tokens": 10, "output_tokens": 10,
        "iterations": [
            {"type": "message", "input_tokens": 1_000_000, "output_tokens": 0},
            {"type": "fallback_message", "input_tokens": 1_000_000, "output_tokens": 0},
        ],
    }
    content = [{"type": "fallback", "from": {"model": "claude-fable-5-2"}, "to": {"model": "claude-opus-5-5"},
                "trigger": {"type": "refusal"}}]
    c = pricing.price_usage(usage, response_model="claude-opus-5-5", requested_model="claude-fable-5-2",
                            content=content)
    assert c.cost_usd == pytest.approx(8.0 + 4.0)


def test_unknown_model_is_priced_at_the_highest_rates():
    usage = {"input_tokens": 1_000_000, "output_tokens": 0}
    c = pricing.price_usage(usage, response_model="claude-mystery-9", requested_model="claude-mystery-9")
    assert c.cost_usd == pytest.approx(10.0)  # Fable 5.1 input rate
    assert c.unknown_models == ["claude-mystery-9"]


def test_haiku_narrator_rates():
    usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000}
    c = pricing.price_usage(usage, response_model="claude-haiku-5-5", requested_model="claude-haiku-5-5")
    assert c.cost_usd == pytest.approx(0.10 + 0.50 + 0.01)


def test_tier1_card_settings_match_research_14_table():
    s = cards.CARDS["strategist.directive"]
    assert (s.role, s.kind, s.model, s.effort, s.max_tokens, s.stream) == (
        "strategist", "directive", "claude-fable-5-2", "high", 16000, True)
    assert s.prefix_ttl == "5m" and not s.looping and s.fallbacks and s.deadline_ticks == 60
    n = cards.CARDS["narrator"]
    assert (n.model, n.effort, n.max_tokens, n.stream, n.thinking_disabled, n.fallbacks) == (
        "claude-haiku-5-5", "low", 1024, False, True, False)
    assert n.betas() == []
    e = cards.CARDS["engineer.flight"]
    assert (e.mode, e.kind, e.max_tokens, e.prefix_ttl, e.looping, e.tool_cap) == (
        "flight", "param_patch", 32000, "1h", True, 12)
    assert e.betas() == ["server-side-fallback-2026-07-01", "mid-conversation-output-config-2026-07-01"]
    r = cards.CARDS["reviewer"]
    assert (r.effort, r.tool_cap, r.deadline_ticks) == ("medium", 6, 120)
    assert r.betas() == ["server-side-fallback-2026-07-01"]
    assert cards.CARDS["engineer.calibration"].tool_cap == 8
    assert cards.CARDS["engineer.site"].default_priority == 0
    assert (cards.CARDS["design_bureau_worker"].mode, cards.CARDS["design_bureau_worker"].kind,
            cards.CARDS["design_bureau_worker"].effort, cards.CARDS["design_bureau_worker"].max_tokens,
            cards.CARDS["design_bureau_worker"].tool_cap, cards.CARDS["design_bureau_worker"].deadline_ticks) == (
        None, "candidate", "low", 4096, 0, 180)
    assert (cards.CARDS["deals_pricer.bid"].mode, cards.CARDS["deals_pricer.bid"].kind,
            cards.CARDS["deals_pricer.bid"].effort, cards.CARDS["deals_pricer.bid"].max_tokens,
            cards.CARDS["deals_pricer.bid"].tool_cap, cards.CARDS["deals_pricer.bid"].deadline_ticks) == (
        "bid", "bid_vote", "low", 2048, 0, 60)
    assert (cards.CARDS["deals_pricer.reply"].mode, cards.CARDS["deals_pricer.reply"].kind,
            cards.CARDS["deals_pricer.reply"].effort, cards.CARDS["deals_pricer.reply"].max_tokens,
            cards.CARDS["deals_pricer.reply"].tool_cap, cards.CARDS["deals_pricer.reply"].deadline_ticks) == (
        "reply", "deal_reply", "low", 2048, 0, 60)
    assert (cards.CARDS["incident_analyst"].mode, cards.CARDS["incident_analyst"].kind,
            cards.CARDS["incident_analyst"].effort, cards.CARDS["incident_analyst"].max_tokens,
            cards.CARDS["incident_analyst"].tool_cap, cards.CARDS["incident_analyst"].deadline_ticks) == (
        None, "postmortem", "medium", 8192, 8, 180)
    assert set(cards.CARDS) == {
        "strategist.directive", "strategist.ruling", "engineer.flight", "engineer.calibration", "engineer.site",
        "reviewer", "narrator", "design_bureau_worker", "deals_pricer.bid", "deals_pricer.reply", "incident_analyst",
    }
