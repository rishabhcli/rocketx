import json
from pathlib import Path

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.pricer import costs, payback as pb, process, store
from ground_segment.desk import snapshots


@pytest.fixture
def engine(tmp_path):
    eng = db.make_engine(f"sqlite:///{tmp_path / 'checks.db'}")
    db.bootstrap(eng)
    path = Path(__file__).parent / "fixtures/live"
    cat = json.loads((path / "catalog.json").read_text())
    macro = json.loads((path / "macro.0.json").read_text())
    with eng.begin() as c:
        for name in ("modules", "earth_spaceports", "economy", "spot_prices_by_hub"):
            c.execute(text("INSERT INTO catalog_cache VALUES (:n,'test',:p,1)"),
                      {"n": name, "p": json.dumps(cat[name])})
        c.execute(text("INSERT INTO market_snapshots VALUES ('m',99,'macro',:m,1)"), {"m": json.dumps(macro)})
        c.execute(text("INSERT INTO world_snapshots (snapshot_id,tick,source,payload_json,fetched_ms) "
                       "VALUES ('w',100,'whoami',:p,1)"),
                  {"p": json.dumps({"home_spaceport_id":"earth_esrange", "net_economic_value":4100000})})
    yield eng
    eng.dispose()


def test_cash_recovery_and_power_scenario(engine):
    with engine.begin() as c:
        inp = process.payback_inputs(c, 100)
        rows = {r["option_key"]: r for r in pb.build_rows(100, inp)}
        assert costs.kit_quote(c, "earth_esrange") == 199962
        assert rows[pb.LEO_KEY]["capex_usd"] == pytest.approx(301361.91, abs=0.02)
        assert pb.GEO_DUTY <= 1
        assert rows[pb.SSO_KEY]["payback_ticks"] > 0
        assert 780 < rows[pb.POWER_KEY]["revenue_per_tick_usd"] < 830
        assert json.loads(rows[pb.POWER_KEY]["inputs_json"])["delivered_mwh"]["source"] == "assumed"
        assert pb.energy_crossover(inp, 0) == 0


def test_missing_old_or_invalid_supply_never_means_zero_competition(engine):
    for market_tick in (None, 80, 110):
        assert all(r["payback_ticks"] is None for r in pb.build_rows(
            100, pb.Inputs(macro_tick=market_tick, q_world_compute=0, q_cap_compute=90)))
    with engine.begin() as c:
        c.execute(text("""UPDATE market_snapshots SET payload_json='{"orbital_compute":{"q_cap": 90}}'"""))
        assert all(r["payback_ticks"] is None for r in pb.build_rows(100, process.payback_inputs(c, 100)))


def test_remaining_quantity_not_original():
    orders, _ = snapshots.orderbook({"orders":[{"side":"sell","quantity":40,"remaining_qty":3,"limit_price":10}]})
    assert orders[0].quantity == 3


def test_nev_needs_real_receipt_and_new_observation(engine):
    with engine.begin() as c:
        for t in (100, 106, 110):
            c.execute(text("INSERT INTO telemetry (stream_epoch, tick, seq, cash_usd, credit_debt_usd, "
                           "orbital_compute_revenue_usd, beamed_power_revenue_usd, payload_json) "
                           "VALUES (0,:t,:t,4000000,0,:r,0,'{}')"), {"t": t, "r": 100 * (t - 100)})
    state = process.State()
    process.step(engine, state)
    process.start_experiment(engine, 2, "receipt:0:44", 200000, 100)
    assert process.step(engine, state)["experiments_finished"] == 0
    with engine.begin() as c:
        c.execute(text("INSERT INTO receipts (stream_epoch,seq,tick,ok,summary,payload_json) "
                       "VALUES (0,44,102,1,'purchase','{}')"))
    assert process.step(engine, state)["experiments_finished"] == 0
    with engine.begin() as c:
        c.execute(text("INSERT INTO world_snapshots (snapshot_id,tick,source,payload_json,fetched_ms) "
                       "VALUES ('w2',110,'whoami',:p,2)"), {"p": json.dumps({"net_economic_value":4087000})})
    assert process.step(engine, state)["experiments_finished"] == 1
    with engine.begin() as c:
        assert c.execute(text("SELECT delta_usd FROM nev_experiments WHERE experiment_id='NX-2'")).scalar() == -14000


def test_pad_review_operating_evidence_and_receipt(engine):
    from ground_segment.daemon import directives, executor, policy
    from ground_segment.pricer import priorities
    with engine.begin() as c:
        for t in range(70, 101):
            c.execute(text("""INSERT INTO telemetry (stream_epoch,tick,seq,cash_usd,credit_debt_usd,home_spaceport_id,
                orbital_compute_revenue_usd,beamed_power_revenue_usd,payload_json)
                VALUES (1,:t,:t,2000000,0,'earth_esrange',:earned,0,'{}')"""), {"t":t,"earned":3000*(t-70)})
        for i in range(6):
            ref = f"asm-{i}"
            c.execute(text("""INSERT INTO missions (mission_id,workflow,subject_ref,state,state_since_tick,params_json,
                created_ms,updated_ms) VALUES (:id,'launch_mission','vehicle','OPERATING',70,:p,1,1)"""),
                {"id":f"m{i}", "p":json.dumps({"payload_kind":"compute_kit", "kit_label":ref})})
            for t in range(71,101):
                c.execute(text("""INSERT INTO assembly_telemetry (assembly_id,tick,stream_epoch,node_id,link_tier,
                    shape,blueprint_id,alive,health,payload_json)
                    VALUES (:id,:t,1,'sso_polar',:tier,'full','bp-38059',1,1,'{}')"""),
                    {"id":ref, "t":t, "tier":"high_gain_pass" if t % 2 else "low_rate_beacon"})
        c.execute(text("""INSERT INTO missions (mission_id,workflow,subject_ref,state,state_since_tick,params_json,
            created_ms,updated_ms) VALUES ('copy','asset_care','asm-1','OPERATING',70,'{}',2,2),
            ('power','launch_mission','v','OPERATING',70,:p,2,2)"""),
            {"p":json.dumps({"payload_kind":"power_kit", "kit_label":"solar"})})
        inp = process.payback_inputs(c,100)
        assert inp.our_clusters == 6 and inp.coverage == 0.5 and inp.observed_compute_per_tick == 3000
        store.insert_payback_rows(c, pb.build_rows(100,inp))
        assert priorities.pad_case(c,100)["hold_reasons"] == []
        ports = store.catalog_section(c, "earth_spaceports")
        home = next(p["lon_deg"] for p in ports if p["id"]=="earth_esrange")
        target = next(p["id"] for p in ports if abs((p["lon_deg"]-home+180)%360-180)>=124)
        c.execute(text("""INSERT INTO directives (directive_id,task_id,tick,status,directive_json,forecast_json,
             clamp_notes_json,expires_tick) VALUES ('D','t',100,'applied',:p,'{}','{}',200)"""),
             {"p":json.dumps({"capex_requests":[{"spaceport_id":target, "capex_kind":"earth_pad_with_dish"}]})})
        c.execute(text("""INSERT INTO stream_packets (stream_epoch,seq,tick,kind,payload_json,received_ms,source)
                       VALUES (1,100,100,'telemetry_pulse','{}',1000,'ws')"""))
        assert directives.expand(c,100,now_ms=1000)["blocked"] == [("CX-D-0","R16")]
        c.execute(text("""INSERT INTO reviews VALUES ('rv','t','directive','D','pass','pass',1,1,'[]','[]','approve',0,1)"""))
        assert directives.expand(c,100,now_ms=1000)["started"] == ["CX-D-0"]
        assert directives.expand(c,100,now_ms=1000)["started"] == []
        assert policy.build_world(c,1000)["reserved_usd"] == 900000
        ex = executor.Executor()
        ex.run(c,100,1,now_ms=1000)
        ex.run(c,100,1,now_ms=1000)
        row = c.execute(text("SELECT batch_id, actions_json FROM batches")).one()
        assert json.loads(row.actions_json)[0] == {"kind":"build_earth_pad","spaceport_id":target,"with_ground_dish":True}
        c.execute(text("UPDATE batches SET status='confirmed'"))
        c.execute(text("UPDATE batch_actions SET receipt_epoch=1,receipt_seq=112,receipt_ok=1"))
        ex.run(c,101,1,now_ms=1000)
        assert process.payback_inputs(c,101).n_dishes == 1
        c.execute(text("""INSERT INTO world_snapshots (snapshot_id,tick,source,payload_json,fetched_ms)
                    VALUES ('paid',113,'whoami',:p,1)"""),
                  {"p":json.dumps({"earth_pads":[{"spaceport_id":target,"with_ground_dish":True,"operational":True}]})})
        ex.run(c,113,1,now_ms=1000)
        assert process.payback_inputs(c,113).n_dishes == 2


def test_directive_reserves_approved_spend_once(engine):
    from ground_segment.daemon import directives
    with engine.begin() as c:
        item = {"payload_kind":"none","mission_kind":"orbit_demo","max_spend_usd":400000,"destination_node":"sso_polar"}
        c.execute(text("""INSERT INTO directives (directive_id,task_id,tick,status,directive_json,forecast_json,
             clamp_notes_json,expires_tick) VALUES ('D','t',100,'applied',:p,'{}','{}',200)"""),
             {"p":json.dumps({"missions_to_start":[item,item]})})
        result = directives.expand(c,100,world={"cash_usd":1450000,"debt_usd":100000,"reserve_floor_usd":600000})
        assert result["started"] == ["LM-D-0"] and result["blocked"] == [("LM-D-1","R4")]


def test_quotes_expire_on_input_age_and_old_generations_disappear(engine):
    with engine.begin() as c:
        store.insert_payback_rows(c, pb.build_rows(100,process.payback_inputs(c,100)))
        assert store.current_paybacks(c,109)
        assert not store.current_paybacks(c,110)  # macro tick 99
        store.insert_payback_rows(c, pb.build_rows(101,pb.Inputs()))
        assert not store.current_paybacks(c,101)


def test_cash_ledger_excludes_opening_income_and_loan_proceeds(engine):
    from ground_segment.pricer.economy import economy
    with engine.begin() as c:
        c.execute(text("""INSERT INTO telemetry (stream_epoch,tick,seq,cash_usd,credit_debt_usd,
              orbital_compute_revenue_usd,beamed_power_revenue_usd,payload_json) VALUES
              (1,100,100,4000000,0,50000,4000,'{}'), (1,101,101,4091000,100000,51000,4000,'{}')"""))
    process.step(engine, process.State())
    with engine.begin() as c:
        data = economy(c)
        assert data["spend"]["unreconciled_usd"] == 10000
        assert data["money"]["nev_as_of_tick"] == 100
        assert data["nev_experiments"][0]["delta_usd"] is None
