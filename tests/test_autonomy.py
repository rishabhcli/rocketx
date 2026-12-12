import pytest

from ground_segment.common import autonomy as A
from ground_segment.desk import desk, risk
from ground_segment.desk.playbook import Context

GOOD_CONTRACT = {"value_usd": 120_000, "counterparty_allowlisted": True, "price_in_band": True,
                 "guardrails_ok": True, "reviewer_approved": True}
GOOD_CAL = {"verdict": "within_tolerance", "replay_reproduced": True, "reviewer_approved": True}
GOOD_GATE = {"first_orbit": True, "revenue_asset_30_ticks": True, "canaries_8_of_8": True,
             "llm_spend_ok": True, "no_open_p0": True, "held_ticks": 60}


@pytest.mark.parametrize("intent", sorted(A.NEVER_AUTO))
@pytest.mark.parametrize("level", [0, 1, 2])
def test_never_auto_always_waits_for_a_human(intent, level):
    assert A.decide(intent, {"everything": True}, level).outcome == "human"


@pytest.mark.parametrize("intent,facts", [("p2p_contract", GOOD_CONTRACT), ("calibration_lock", GOOD_CAL),
                                          ("credit_draw", {"amount_usd": 1, "payback_ticks": 1, "auto_repay_armed": True})])
def test_level0_is_todays_contract(intent, facts):
    assert A.decide(intent, facts, 0).outcome == "human"


def test_level1_bounded_approvals_and_denials():
    d = A.decide("p2p_contract", GOOD_CONTRACT, 1)
    assert d.outcome == "approve" and d.decided_by == "auto:L1:p2p_contract"
    assert A.decide("p2p_contract", {**GOOD_CONTRACT, "value_usd": 300_000}, 1).outcome == "deny"
    assert A.decide("p2p_contract", {**GOOD_CONTRACT, "counterparty_allowlisted": False}, 1).outcome == "deny"
    assert A.decide("calibration_lock", GOOD_CAL, 1).outcome == "approve"
    assert A.decide("calibration_lock", {**GOOD_CAL, "replay_reproduced": False}, 1).outcome == "deny"
    assert A.decide("calibration_lock", {**GOOD_CAL, "verdict": "out_of_tolerance"}, 1).outcome == "human"
    ok = {"amount_usd": 800_000, "payback_ticks": 400, "auto_repay_armed": True}
    assert A.decide("credit_draw", ok, 1).outcome == "approve"
    assert A.decide("credit_draw", {**ok, "payback_ticks": 900}, 1).outcome == "deny"
    assert A.decide("credit_draw", {**ok, "amount_usd": 1_500_000}, 1).outcome == "deny"
    assert A.decide("second_breaker_trip", {}, 1).outcome == "deny"
    assert A.decide("strategist_escalation", {}, 1).outcome == "deny"
    assert A.decide("unknown_new_intent", {}, 2).outcome == "deny"        # default deny
    # Level 1 still leaves the Tier 2 unlock and the desk restart to a human.
    assert A.decide("tier2_unlock", GOOD_GATE, 1).outcome == "human"
    assert A.decide("desk_resume", {"drawdown_count": 1, "ticks_since_stop": 999}, 1).outcome == "human"


def test_level2_tier2_gate_and_desk_resume():
    assert A.decide("tier2_unlock", GOOD_GATE, 2).outcome == "approve"
    assert A.decide("tier2_unlock", {**GOOD_GATE, "held_ticks": 10}, 2).outcome == "deny"
    assert A.decide("tier2_unlock", {**GOOD_GATE, "canaries_8_of_8": False}, 2).outcome == "deny"
    assert A.decide("desk_resume", {"drawdown_count": 1, "ticks_since_stop": 100}, 2).outcome == "deny"
    assert A.decide("desk_resume", {"drawdown_count": 1, "ticks_since_stop": 300}, 2).outcome == "approve"
    assert A.decide("desk_resume", {"drawdown_count": 2, "ticks_since_stop": 9999}, 2).outcome == "human"


def _stopped_book(**kw):
    return risk.Book(liquid_cash=6e6, revenue_assets=2, desk_pnl_usd=-150_000, drawdown_count=1, **kw)


def test_desk_auto_resumes_once_at_half_limits():
    cfg = risk.DeskConfig(tier2_unlocked=True, autonomy_level=2)
    book = _stopped_book(ticks_since_stop=300)
    res = desk.tick(desk.Snapshots(), Context(tick=1), cfg, book)
    assert res.book_updates == {"pnl_baseline_usd": -150_000}
    assert any(t.get("event") == "desk_resumed" and t["decided_by"] == "auto:L2:desk_resume" for t in res.trace)
    assert book.limit_scale == 0.5
    # Half limits: free cash $5.4M, stage 2 => 20% * 0.5 = 10% = $540k book, 2.5% = $135k per pair.
    assert risk.check_order(cfg, book, "leo_return", "lox", "buy", 1000, 120).ok
    assert not risk.check_order(cfg, book, "leo_return", "lox", "buy", 1000, 140).ok


def test_desk_stays_stopped_while_cooling_or_at_level_below_2():
    for cfg, ticks in [(risk.DeskConfig(tier2_unlocked=True, autonomy_level=2), 50),
                       (risk.DeskConfig(tier2_unlocked=True, autonomy_level=1), 999)]:
        res = desk.tick(desk.Snapshots(), Context(tick=1), cfg, _stopped_book(ticks_since_stop=ticks))
        assert res.book_updates == {} and any(t.get("event") == "stopped" for t in res.trace)


# ---- infra first: mission supply buys ----------------------------------------

from ground_segment.desk.playbook import MissionNeed  # noqa: E402
from ground_segment.desk.pricer import Band  # noqa: E402

DEPOT = ("leo_return", "lox")


def _snap(ask=1500.0, qty=50.0):
    return desk.Snapshots(orderbooks={DEPOT: {"orders": [
        {"side": "sell", "limit_price": ask, "quantity": qty, "company_id": "rival"}]}})


def test_mission_buy_allowed_before_first_revenue_from_mission_budget():
    need = MissionNeed("LM-D-4-0", qty_t=20, max_price=75_000, budget_left_usd=2_000_000)
    ctx = Context(tick=10, link_ok={"leo_return": True}, mission_needs={DEPOT: need})
    book = risk.Book(liquid_cash=4_000_000, committed_usd=2_500_000)      # stage 0, no trading book
    res = desk.tick(_snap(), ctx, risk.DeskConfig(tier2_unlocked=True), book)
    a = res.batches[0]["actions"][0]
    assert a["side"] == "buy" and a["limit_price"] == 1_650 and 18 <= a["quantity"] <= 20   # ask + 10%
    assert res.trace[-1]["mission_id"] == "LM-D-4-0"
    assert book.committed_usd < 2_500_000                               # spent from the mission budget


def test_mission_buy_respects_band_budget_and_kill_switch():
    need = MissionNeed("LM-D-4-0", qty_t=20, max_price=75_000, budget_left_usd=10_000)
    ctx = Context(tick=10, link_ok={"leo_return": True}, mission_needs={DEPOT: need},
                  bands={DEPOT: Band(floor=9e9, ceiling=1_200)})        # pricer says 1,200 max here
    res = desk.tick(_snap(ask=1_500), ctx, risk.DeskConfig(tier2_unlocked=True), risk.Book(liquid_cash=4e6))
    assert res.batches == []                                            # ask above the band ceiling
    need2 = MissionNeed("LM-D-4-0", qty_t=20, max_price=75_000, budget_left_usd=10_000)
    ctx2 = Context(tick=10, link_ok={"leo_return": True}, mission_needs={DEPOT: need2})
    res2 = desk.tick(_snap(ask=1_000), ctx2, risk.DeskConfig(tier2_unlocked=True), risk.Book(liquid_cash=4e6))
    a2 = res2.batches[0]["actions"][0]
    assert a2["limit_price"] == 1_100 and a2["quantity"] * 1_100 * 1.005 <= 10_000 + 1e-6   # sized to budget
    res3 = desk.tick(_snap(ask=1_000), Context(tick=10, link_ok={"leo_return": True}, mission_needs={DEPOT: MissionNeed(
        "m", 5, 75_000, 1e6)}), risk.DeskConfig(tier2_unlocked=True, killed=True), risk.Book(liquid_cash=4e6))
    assert res3.batches == []


def test_drawdown_stops_trading_not_mission_supply():
    need = MissionNeed("LM-D-4-0", qty_t=10, max_price=75_000, budget_left_usd=1_000_000)
    ctx = Context(tick=10, link_ok={"leo_return": True}, mission_needs={DEPOT: need})
    book = risk.Book(liquid_cash=4e6, revenue_assets=2, desk_pnl_usd=-200_000)
    res = desk.tick(_snap(), ctx, risk.DeskConfig(tier2_unlocked=True), book)
    assert [b["actions"][0]["side"] for b in res.batches] == ["buy"] and res.trace[-1]["mission_id"]
