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
    assert out["samples"] == 1 and out["payback_rows"] == 9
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
        c.execute(text("INSERT INTO receipts (stream_epoch,seq,tick,ok,summary,payload_json) "
                       "VALUES (0,4412,101,1,'fuel','{}')"))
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
        from ground_segment.pricer import payback as pb
        cap, src = c.execute(text("SELECT capex_usd, inputs_json FROM payback_rows WHERE option_key = :k"),
                             {"k": pb.LEO_KEY}).one()
    assert cap == pytest.approx(1_060_000 * 1.08) and json.loads(src)["capex_usd"]["source"] == "catalog"


def test_called_shots_are_due_automatically(engine, monkeypatch):
    """asset_revenue at the first OPERATING, payback at capex start, nev_experiment while open."""
    from ground_segment.pricer import shots as shots_mod
    registered = []
    monkeypatch.setattr(shots_mod, "register", lambda s, engine=None: registered.append(s) or True)
    with engine.begin() as c:
        _whoami(c, 100, 4_000_000, 4_000_000)
        _pulse(c, 100, 4_000_000)
        _macro(c, 99)
    st = process.State()
    process.step(engine, st)                       # payback rows exist now
    process.start_experiment(engine, 2, "receipt:0:1", 200_000, 100)
    with engine.begin() as c:
        for mid, wf, subj, state in (("AC-asm-1", "asset_care", "asm-1", "OPERATING"),
                                     ("CX-D-2-0", "capex", "earth_kourou", "ORDERED")):
            c.execute(text("INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, "
                           "params_json, created_ms, updated_ms) VALUES (:m, :w, :s, :st, 101, '{}', 1, 1)"),
                      {"m": mid, "w": wf, "s": subj, "st": state})
        _pulse(c, 101, 4_000_000)
    out = process.step(engine, st)
    kinds = sorted(s["kind"] for s in registered)
    assert kinds == ["asset_revenue", "nev_experiment", "payback"] and out["shots_registered"] == 3
    pb = next(s for s in registered if s["kind"] == "payback")
    assert pb["subject_ref"] == "mission:CX-D-2-0" and pb["due_tick"] == 101 + round(pb["hi"])
    process.step(engine, st)                       # no duplicates on the next pass
    assert len(registered) == 3


def test_shots_wait_while_ledger_missing(engine, monkeypatch):
    from ground_segment.pricer import shots as shots_mod
    def boom():
        raise ImportError("no ledger")
    monkeypatch.setattr(shots_mod, "_ledger_cls", boom)
    with engine.begin() as c:
        _whoami(c, 100, 4_000_000, 4_000_000)
        _pulse(c, 100, 4_000_000)
    st = process.State()
    process.step(engine, st)
    process.start_experiment(engine, 2, "receipt:0:1", 200_000, 100)
    process.step(engine, st)
    assert [s["kind"] for s in st.pending_shots] == ["nev_experiment"]   # kept, not lost


def test_shots_land_in_predictions_through_the_real_ledger(engine):
    with engine.begin() as c:
        _whoami(c, 100, 4_000_000, 4_000_000)
        _pulse(c, 100, 4_000_000)
    st = process.State()
    process.step(engine, st)
    process.start_experiment(engine, 2, "receipt:0:1", 200_000, 100)
    out = process.step(engine, st)
    assert out["shots_registered"] == 1 and st.pending_shots == []
    with engine.begin() as c:
        assert c.execute(text("SELECT kind, subject_ref FROM predictions")).all() == [("nev_experiment",
                                                                                      "experiment:NX-2")]
