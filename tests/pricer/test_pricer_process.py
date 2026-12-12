"""The pricer process end to end on a real SQLite file, with fake ingest/world rows."""
import json

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.pricer import process


@pytest.fixture
def engine(tmp_path):
    eng = db.make_engine(f"sqlite:///{tmp_path / 'p.db'}")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def _pulse(c, tick, cash, compute=0.0):
    c.execute(text("""INSERT INTO telemetry (stream_epoch, tick, seq, cash_usd, credit_debt_usd,
                      orbital_compute_revenue_usd, beamed_power_revenue_usd, payload_json)
                      VALUES (0, :t, :t, :cash, 0, :comp, 0, '{}')"""), {"t": tick, "cash": cash, "comp": compute})


def _whoami(c, tick, nev, cash):
    c.execute(text("""INSERT INTO world_snapshots (snapshot_id, tick, source, payload_json, fetched_ms)
                      VALUES (:id, :t, 'whoami', :p, 1)"""),
              {"id": f"w{tick}", "t": tick, "p": json.dumps({"net_economic_value": nev, "cash_usd": cash})})


def _macro(c, tick):
    c.execute(text("""INSERT INTO market_snapshots (snapshot_id, tick, source, payload_json, fetched_ms)
                      VALUES (:id, :t, 'macro', :p, 1)"""),
              {"id": f"m{tick}", "t": tick, "p": json.dumps({"orbital_compute": {"q_world": 9.0, "q_cap": 90}})})


def test_idle_with_no_data(engine):
    assert process.step(engine, process.State()) == {"samples": 0, "payback_rows": 0,
                                                      "experiments_finished": 0, "shots_registered": 0}


def test_samples_payback_and_experiment_1(engine):
    with engine.begin() as c:
        _whoami(c, 100, 4_000_000, 4_000_000)
        _pulse(c, 100, 4_000_000)
        _macro(c, 99)
    st = process.State()
    out = process.step(engine, st)
    assert out["samples"] == 1 and out["payback_rows"] == 6
    with engine.begin() as c:
        rows = c.execute(text("SELECT option_key, payback_ticks FROM payback_rows ORDER BY tick DESC LIMIT 5")).all()
        assert len(rows) == 5
        src = json.loads(c.execute(text("SELECT inputs_json FROM payback_rows WHERE option_key = "
                                        "'second_pad_dish_n1'")).scalar_one())
        assert src["q_world_compute"]["source"] == "macro@99"
        e1 = c.execute(text("SELECT verdict, delta_usd FROM nev_experiments WHERE experiment_id = 'NX-1'")).one()
        assert e1 == ("confirmed", 0.0)
    # New ticks: one sample each; payback waits 10 ticks.
    with engine.begin() as c:
        for t in range(101, 104):
            _pulse(c, t, 4_000_000)
    out = process.step(engine, st)
    assert out["samples"] == 3 and out["payback_rows"] == 0


def test_experiment_2_fuel_buy(engine):
    with engine.begin() as c:
        _whoami(c, 100, 4_000_000, 4_000_000)
        _pulse(c, 100, 4_000_000)
    st = process.State()
    process.step(engine, st)
    shot = process.start_experiment(engine, 2, "receipt:0:4412", 200_000, 100)
    assert (shot["lo"], shot["hi"]) == (-24_000, -4_000) and shot["subject_ref"] == "experiment:NX-2"
    with engine.begin() as c:   # the buy lands: NEV down $14k
        for t in range(101, 107):
            _whoami(c, t, 3_986_000, 3_800_000)
            _pulse(c, t, 3_800_000)
    out = process.step(engine, st)
    assert out["experiments_finished"] == 1
    with engine.begin() as c:
        assert c.execute(text("SELECT verdict, delta_usd FROM nev_experiments WHERE experiment_id = 'NX-2'")
                         ).one() == ("confirmed", -14_000.0)


def test_cli_once(engine, monkeypatch, capsys, tmp_path):
    from ground_segment.pricer.__main__ import main
    monkeypatch.setattr(db, "_engines", {"pricer": engine})
    assert main(["once"]) == 0
    assert json.loads(capsys.readouterr().out)["samples"] == 0


def test_payback_uses_kit_cost_from_cached_catalog(engine):
    from tests.pricer.test_pricer_kit import CATALOG
    with engine.begin() as c:
        c.execute(text("INSERT INTO catalog_cache (section, content_sha256, payload_json, fetched_ms) "
                       "VALUES ('modules', 'x', :p, 1)"), {"p": json.dumps(CATALOG["modules"])})
        _whoami(c, 100, 4_000_000, 4_000_000)
        _pulse(c, 100, 4_000_000)
    process.step(engine, process.State())
    with engine.begin() as c:
        cap, src = c.execute(text("SELECT capex_usd, inputs_json FROM payback_rows "
                                  "WHERE option_key = 'cluster_leo_duty0.43'")).one()
    assert cap == pytest.approx(1_060_000 * 1.08) and json.loads(src)["capex_usd"]["source"] == "catalog"
