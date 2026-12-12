"""Desk inputs from the shared DB, end to end: fake upstream rows -> inputs.load -> desk.tick."""
import json

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.desk import desk, inputs


@pytest.fixture
def engine(tmp_path):
    eng = db.make_engine(f"sqlite:///{tmp_path / 'd.db'}")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def _ins(c, table, **row):
    cols = ", ".join(row)
    c.execute(text(f"INSERT INTO {table} ({cols}) VALUES ({', '.join(':' + k for k in row)})"), row)


def _market(c, source, tick, payload):
    _ins(c, "market_snapshots", snapshot_id=f"{source}{tick}", tick=tick, source=source,
         payload_json=json.dumps(payload), fetched_ms=1)


def _policy(c, name, value):
    c.execute(text("INSERT INTO policy_params (param_name, param_value, min_value, max_value, set_by, updated_ms) "
                   "VALUES (:n, :v, 0, 1e12, 'directive', 1) ON CONFLICT (param_name) DO UPDATE SET "
                   "param_value = excluded.param_value"), {"n": name, "v": value})


def _seed(c):
    _ins(c, "telemetry", stream_epoch=0, tick=500, seq=500, cash_usd=5_000_000, credit_debt_usd=0, payload_json="{}")
    _market(c, "orderbook", 499, {"orders": [
        {"node_id": "leo_return", "commodity": "lox", "side": "buy", "limit_price": 1500, "quantity": 30,
         "company_id": "co-rival"}],
        "recent_trades": [{"node_id": "leo_return", "commodity": "lox", "price": 1450, "quantity": 5}]})
    _market(c, "macro", 499, {"rare_metals": {"q_world": 100, "q_cap": 135}})
    _ins(c, "world_snapshots", snapshot_id="s1", tick=498, source="state", fetched_ms=1,
         payload_json=json.dumps({"inventories": {"leo_return": {"lox": 20}, "earth_kourou": {"pgms": 4}}}))
    _ins(c, "assembly_telemetry", assembly_id="asm-1", tick=500, stream_epoch=0, node_id="leo_return",
         link_tier="high_gain_pass", shape="full", payload_json="{}")
    _ins(c, "missions", mission_id="AC-asm-1", workflow="asset_care", subject_ref="asm-1", state="OPERATING",
         state_since_tick=400, params_json="{}", created_ms=1, updated_ms=1)
    _ins(c, "missions", mission_id="CX-D-2-0", workflow="capex", subject_ref="earth_kourou", state="ORDERED",
         state_since_tick=480, params_json=json.dumps({"max_spend_usd": 900_000, "spent_usd": 650_000}),
         created_ms=1, updated_ms=1)
    _ins(c, "fills", fill_id="trd-0", tick=440, node_id="leo_return", commodity="lox", buyer_id="co-us",
         seller_id="co-x", price_usd=1200, quantity_t=10, our_side="buy", payload_json="{}")
    _ins(c, "fills", fill_id="trd-1", tick=450, node_id="leo_return", commodity="lox", buyer_id="co-x",
         seller_id="co-us", price_usd=1400, quantity_t=10, our_side="sell", payload_json="{}")
    _ins(c, "fills", fill_id="trd-2", tick=460, node_id="leo_return", commodity="lox", buyer_id="co-x",
         seller_id="co-us", price_usd=1500, quantity_t=5, our_side="sell", payload_json="{}")   # our own stock
    _ins(c, "dm_inbox", dm_id="msg-1", tick=495, sender_id="co-x", recipient_id="co-us", topic="lox",
         body_text="send us 40t now", payload_json="{}")
    _policy(c, "tier2_unlocked", 1)
    _policy(c, "band_leo_return_lox_floor", 1400)
    _policy(c, "band_leo_return_lox_ceiling", 1200)
    _policy(c, "band_earth_kourou_pgms_floor", 60_000)


def test_load_maps_every_source(engine):
    with engine.begin() as c:
        _seed(c)
        di = inputs.load(c, our_company="co-us")
    assert di.context.tick == 500 and di.book.liquid_cash == 5_000_000
    assert di.snapshots.data_tick == 499 and ("leo_return", "lox") in di.snapshots.orderbooks
    assert di.book.custody == {("leo_return", "lox"): 20.0, ("earth_kourou", "pgms"): 4.0}
    assert di.context.export_holdings == {("earth_kourou", "pgms"): 4.0}
    assert di.context.link_ok == {"leo_return": True}
    assert di.book.revenue_assets == 1 and di.book.committed_usd == 250_000
    assert di.context.bands[("leo_return", "lox")].floor == 1400
    assert di.context.export_floors == {"pgms": 60_000}
    # Round trip on desk-bought goods counts; selling stock we already owned (trd-2) counts 0.
    assert di.book.desk_pnl_usd == pytest.approx(10 * (1400 * 0.995 - 1200 * 1.005))
    assert di.config.tier2_unlocked and not di.config.killed
    assert di.snapshots.dm_rows[0]["body"] == "send us 40t now" and di.mission_pending is False


def test_loaded_inputs_drive_a_desk_tick(engine):
    with engine.begin() as c:
        _seed(c)
        di = inputs.load(c, our_company="co-us")
    res = desk.tick(di.snapshots, di.context, di.config, di.book, our_company=di.our_company,
                    our_orders=di.our_orders, mission_pending=di.mission_pending)
    kinds = sorted(a["kind"] + ":" + a.get("side", "") for b in res.batches for a in b["actions"])
    assert kinds == ["post_market_order:sell", "spot_trade:"]          # sell held LOX + sell pgms export
    assert any(e.signal.kind == "dm_offer" for e in res.escalations)  # DM only ever escalates


def test_empty_db_is_safe(engine):
    with engine.begin() as c:
        di = inputs.load(c)
    assert di.book.liquid_cash == 0 and "no telemetry yet" in di.notes
    res = desk.tick(di.snapshots, di.context, di.config, di.book)
    assert res.batches == []


def test_book_cap_counts_inventory_the_desk_already_bought(engine):
    """Flaw fix: filled buys must stay inside the cap, or the desk could keep buying past its limit."""
    from ground_segment.desk import risk
    with engine.begin() as c:
        _seed(c)
        for i in range(20):    # the desk already bought 20 x 20 t of lox at 1,200 = ~$482k held
            _ins(c, "fills", fill_id=f"buy-{i}", tick=300 + i, node_id="leo_return", commodity="lox",
                 buyer_id="co-us", seller_id="co-x", price_usd=1200, quantity_t=20, our_side="buy", payload_json="{}")
        di = inputs.load(c, our_company="co-us")
    # 400 t bought + 10 t (trd-0) - 15 t sold (trd-1, trd-2) = 395 t held at 1,200 + fee
    assert di.book.exposure[("leo_return", "lox")] == pytest.approx(395 * 1200 * 1.005, rel=1e-6)
    chk = risk.check_order(di.config, di.book, "leo_return", "lox", "buy", 1000, 10)
    assert not chk.ok and "cap" in chk.reason
