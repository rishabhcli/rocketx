"""Live money and resources feed: exact /status shapes, correct arithmetic, no secrets."""
import json
import pathlib
import re

import jsonschema
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.pricer import economy, process

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _status_schema():
    doc = (ROOT / "research" / "13-contracts-and-schemas.md").read_text()
    sec = doc[doc.index("## 11. `/status`"):]
    return json.loads(re.search(r"```json\n(.*?)```", sec, re.S).group(1))


@pytest.fixture
def engine(tmp_path):
    eng = db.make_engine(f"sqlite:///{tmp_path / 'e.db'}")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def _ins(c, table, **row):
    c.execute(text(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(':' + k for k in row)})"), row)


def _run(engine, ticks):
    """Feed ticks of (cash, compute_cum) and let the pricer write nev_samples."""
    with engine.begin() as c:
        for t, cash, comp in ticks:
            _ins(c, "telemetry", stream_epoch=0, tick=t, seq=t, cash_usd=cash, credit_debt_usd=0,
                 orbital_compute_revenue_usd=comp, beamed_power_revenue_usd=0, payload_json="{}")
            _ins(c, "world_snapshots", snapshot_id=f"w{t}", tick=t, source="whoami", fetched_ms=1,
                 payload_json=json.dumps({"net_economic_value": cash + 100_000 * (t > 100), "cash_usd": cash}))
    process.step(engine, process.State())


def test_status_blocks_match_the_contract(engine):
    _run(engine, [(100, 4_000_000, 0), (101, 3_990_000, 800), (102, 3_980_000, 1_600)])
    props = _status_schema()["properties"]
    with engine.begin() as c:
        nev, rev = economy.status_nev(c), economy.status_revenue(c)
    jsonschema.validate(nev, props["nev"])
    jsonschema.validate(rev, props["revenue"])
    assert nev["series"][-1] == [102, 4_080_000.0] and rev["per_tick_by_lane"]["b_compute"] == 800.0


def test_economy_money_burn_and_resources(engine):
    _run(engine, [(t, 4_000_000 - 1_000 * (t - 100), 500.0 * (t - 100)) for t in range(100, 170)])
    with engine.begin() as c:
        _ins(c, "missions", mission_id="LM-H-1-0", workflow="launch_mission", subject_ref="x", state="FUELED",
             state_since_tick=150, params_json=json.dumps({"max_spend_usd": 1_500_000, "spent_usd": 400_000}),
             created_ms=1, updated_ms=1)
        _ins(c, "stand_runs", stand_run_id="SR-1", kind="flight", program_hash="h", mission_id="m", request_json="{}",
             status="done", cost_usd=2_000, created_tick=120, created_ms=1, updated_ms=1)
        _ins(c, "assembly_telemetry", assembly_id="asm-1", tick=169, stream_epoch=0, label="RocketX-Compute-01",
             node_id="leo_return", link_tier="high_gain_pass", shape="full", health=0.98, fuel_t=12.5,
             battery_kwh=80.0, bus_temp_k=301.0, has_fault=0, alive=1, payload_json="{}")
        e = economy.economy(c)
    m = e["money"]
    assert e["tick"] == 169 and m["cash_usd"] == 3_931_000
    assert m["committed_missions_usd"] == 1_100_000
    assert m["free_cash_usd"] == 3_931_000 - 600_000 - 1_100_000
    assert m["net_burn_per_tick_usd"] == 1_000.0                    # cash falling $1k/tick
    assert m["runway_ticks_to_reserve"] == (3_931_000 - 600_000 - 1_100_000) // 1_000
    assert e["revenue"]["avg_30_ticks_by_lane"]["b_compute"] == 500.0
    assert e["spend"]["hitl_usd"] == 2_000
    assert e["resources"]["totals"] == {"assemblies": 1, "alive": 1, "faults": 0, "fuel_t": 12.5, "battery_kwh": 80.0}
    assert e["nev_experiments"][0]["experiment_id"] == "NX-1"
    blob = json.dumps(e)                                               # serializable, no secrets
    assert not re.search(r"sr-[A-Za-z0-9]{6}|sk-ant|password", blob)


def test_economy_on_empty_db(engine):
    with engine.begin() as c:
        e = economy.economy(c)
        assert economy.status_nev(c) == {"nev_usd": 0.0, "cash_usd": 0.0, "debt_usd": 0.0, "series": []}
    assert e["tick"] is None and e["money"]["runway_ticks_to_reserve"] is None
