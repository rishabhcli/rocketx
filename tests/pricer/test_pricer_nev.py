import json

import pytest

from ground_segment.pricer import nev, shots

WHOAMI = {"company_id": "co_01", "tick": 142, "cash_usd": 4_000_000.0, "net_economic_value": 4_000_000.0}
PULSE = {"cash_usd": 3_421_850.5, "credit_debt_usd": 0.0, "beamed_power_revenue_usd": 12_480.0,
         "orbital_compute_revenue_usd": 0.0}


def test_sample_from_whoami_and_pulse():
    s = nev.build_sample(813, WHOAMI, PULSE)
    assert s["nev_usd"] == 4_000_000 and s["cash_usd"] == 3_421_850.5 and s["debt_usd"] == 0
    assert json.loads(s["lane_breakdown_json"]) == {"b_compute": 0.0, "c_energy": 12_480.0}


def test_sample_needs_nev():
    assert nev.build_sample(1, None, PULSE) is None
    assert nev.build_sample(1, WHOAMI, None)["cash_usd"] == 4_000_000


def test_experiment_2_band_matches_02_example():
    lo, hi, point = nev.EXPERIMENTS[2].band(200_000)        # research/02 §6: [-$24k, -$4k]
    assert (lo, hi, point) == pytest.approx((-24_000, -4_000, -14_000))
    assert nev.EXPERIMENTS[1].band(0) == (0, 0, 0)
    assert [e.n for e in nev.EXPERIMENTS.values() if not e.after_first_flight] == [1, 2]


def test_verdicts():
    assert nev.verdict(-10_000, -24_000, -4_000) == "confirmed"
    assert nev.verdict(-200_000, -24_000, -4_000) == "refuted"
    assert nev.verdict(-30_000, -24_000, -4_000) == "inconclusive"


def test_shots_shapes():
    from ground_segment.pricer import payback as pb
    a = shots.asset_revenue("asm-004", "leo", 1, 0.0, 90.0, pb.LEO_KEY)
    expect = pb.cluster_revenue(1, 1, pb.LEO_DUTY * 0.95, 0.0, 90.0)
    assert a["kind"] == "asset_revenue" and a["unit"] == "usd_per_tick" and a["lo"] < expect < a["hi"]
    p = shots.payback_shot("CX-D-4-0", 274.3, made_tick=500, basis_key="second_pad_dish_n1")
    assert (p["lo"], p["hi"], p["due_tick"]) == (205.7, 342.9, 843)
    n = shots.nev_experiment("NX-2", -24_000, -4_000, -14_000, 812)
    assert n["subject_ref"] == "experiment:NX-2" and n["basis_ref"] == "metric:nev@812"



def test_register_writes_through_the_s2_ledger(tmp_path):
    from sqlalchemy import text
    from ground_segment.common import db
    eng = db.make_engine(f"sqlite:///{tmp_path / 'l.db'}")
    db.bootstrap(eng)
    n = shots.nev_experiment("NX-2", -24_000, -4_000, -14_000, 812)
    assert shots.register(n, eng) is True and shots.register(n, eng) is True      # idempotent
    with eng.begin() as c:
        rows = c.execute(text("SELECT prediction_id, kind, subject_ref, metric, unit, lo_value, hi_value, status "
                              "FROM predictions")).all()
    assert len(rows) == 1 and rows[0][1:] == ("nev_experiment", "experiment:NX-2", "delta_nev_usd", "usd",
                                               -24_000.0, -4_000.0, "open")
    assert rows[0][0].startswith("PR-")


def test_register_keeps_pending_when_ledger_unavailable(monkeypatch):
    def boom():
        raise ImportError("no ledger")
    monkeypatch.setattr(shots, "_ledger_cls", boom)
    assert shots.register(shots.nev_experiment("NX-3", -1, 1, 0, 1)) is False
