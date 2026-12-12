"""The market and qualification evidence used to rank the registered first kit."""
import json
from pathlib import Path

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.pricer import opportunities, store


def seed(conn, table, **row):
    keys = ", ".join(row)
    binds = ", ".join(":" + key for key in row)
    conn.execute(text(f"INSERT INTO {table} ({keys}) VALUES ({binds})"), row)


@pytest.fixture
def conn(tmp_path):
    engine = db.make_engine(f"sqlite:///{tmp_path / 'economy.db'}")
    db.bootstrap(engine)
    with engine.begin() as connection:
        yield connection
    engine.dispose()


def test_sso_quote_preserves_cushion_and_cannot_be_used_after_staleness(conn):
    catalog = json.loads((Path(__file__).parent / "fixtures/live/catalog.json").read_text())
    for name in ("modules", "earth_spaceports", "economy", "spot_prices_by_hub"):
        seed(conn, "catalog_cache", section=name, content_sha256="test",
             payload_json=json.dumps(catalog[name]), fetched_ms=1)
    seed(conn, "telemetry", stream_epoch=0, tick=100, seq=100, cash_usd=2_000_000,
         credit_debt_usd=200_000, payload_json="{}")
    seed(conn, "world_snapshots", snapshot_id="w", tick=99, source="whoami", fetched_ms=1,
         payload_json='{"home_spaceport_id":"earth_esrange"}')
    seed(conn, "market_snapshots", snapshot_id="m", tick=99, source="macro", fetched_ms=1,
         payload_json='{"orbital_compute":{"q_world":262,"q_cap":95.2}}')
    for mode, node, blueprint, status, mass in (
        ("flight", "sso_polar", opportunities.STARTER_BLUEPRINT, "released", 10.1),
        ("site", "sso_polar", opportunities.KIT_BLUEPRINT, "released", 10.1),
        ("flight", "geo_ring", opportunities.STARTER_BLUEPRINT, "qualifying", 13.5),
    ):
        env = {"destination_node": node, "blueprint_id": blueprint, "spaceport_id": "earth_esrange",
               "payload_mass_t_max": mass}
        seed(conn, "programs", program_hash=f"{mode}-{node}", mode=mode, phase="ascent" if mode == "flight" else "site",
             name=mode, source_text="test", params_json="{}", envelope_json=json.dumps(env), status=status, created_ms=1)
    [held] = opportunities.compute_options(conn)
    assert held["destination_node"] == "sso_polar" and not held["eligible"]
    assert held["costs"]["fuel_usd"] > 0 and held["costs"]["insured_kit_usd"] == pytest.approx(199_962)
    seed(conn, "receipts", stream_epoch=0, seq=91, tick=91, ok=1, summary="fuel", payload_json="{}")
    store.insert_payback_rows(conn, [{"row_id": "q", "tick": 100, "lane": "a_launch",
        "option_key": "starter_reflight", "capex_usd": 110_000, "revenue_per_tick_usd": 0,
        "payback_ticks": None, "inputs_json": json.dumps({"launch_quote": {
            "source": "receipt:0:91", "destination_node": "sso_polar", "spaceport_id": "earth_esrange",
            "fuel_usd": 100_000, "vehicle_usd": 0, "fees_usd": 10_000}})}])
    [ready] = opportunities.compute_options(conn)
    assert ready["eligible"] and ready["cost_usd"] == pytest.approx(309_962)
    seed(conn, "missions", mission_id="CX-D-1-0", workflow="capex", subject_ref="pad", state="ORDERED",
         state_since_tick=100, params_json='{"max_spend_usd":1000000}', created_ms=1, updated_ms=1)
    [reserved] = opportunities.compute_options(conn)
    assert reserved["free_cash_usd"] == 200_000 and not reserved["eligible"]
    conn.execute(text("INSERT INTO stream_cursor (id, stream_epoch, last_seq, last_tick, updated_ms) VALUES (1, 0, 130, 130, 1)"))
    [stale] = opportunities.compute_options(conn)
    assert not stale["eligible"] and stale["cost_usd"] is None
