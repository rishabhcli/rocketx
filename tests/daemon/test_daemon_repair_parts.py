"""LM-H-1-0's kit died at sso_polar: debris wore ~2.7%/tick and auto_repair had no structural_parts aboard.
The fix: buy structural_parts with the fuel, carry them as launch cargo, and repair early while they last."""
import json
import sys

import pytest
from sqlalchemy import text

from ground_segment.daemon import launch_flight
from ground_segment.daemon.admin import AdminError, MAX_REPAIR_PARTS_T, mission_start

sys.path.insert(0, "flight_sw")
from tests.daemon.test_daemon_launch_mission import Sim, engine, program, q, tick  # noqa: E402,F401
import site_fdir  # noqa: E402


def _kit_start(c, **kw):
    return mission_start(c, kind="compute_sat", dest="sso_polar", az=-15.0, spaceport="earth_esrange",
                         payload="compute_kit", kit_blueprint="bp-38059", kit_label="RocketX-Compute-02", **kw)


def test_operator_can_ask_for_repair_parts_within_the_mass_limit(engine):
    with engine.begin() as c:
        p = _kit_start(c, repair_parts_t=3.0)["params"]
        assert p["repair_parts_t"] == 3.0
        with pytest.raises(AdminError, match="repair-parts-t"):
            _kit_start(c, repair_parts_t=MAX_REPAIR_PARTS_T + 0.1)
        with pytest.raises(AdminError, match="kit payload"):
            mission_start(c, kind="orbit_demo", dest="sso_polar", az=-15.0, spaceport="earth_esrange",
                          repair_parts_t=1.0)
    assert MAX_REPAIR_PARTS_T + 10.1 <= 13.5


def test_fuel_batch_buys_the_parts(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "qualifying")
    with engine.begin() as c:
        mid = mission_start(c, kind="orbit_demo", dest="sso_polar", az=-15.0, spaceport="earth_esrange")["mission_id"]
        p = json.loads(c.execute(text("SELECT params_json FROM missions")).scalar())
        p["repair_parts_t"] = 3.0
        c.execute(text("UPDATE missions SET params_json = :p"), {"p": json.dumps(p)})
    tick(engine, sim)
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:fuel:1", "queued")]
    buys = {a["commodity"]: a["delta_tonnes"] for a in sim.sent[0]["actions"] if a["kind"] == "spot_trade"}
    assert buys["structural_parts"] == 3.0 and {"lox", "lch4", "lh2"} <= set(buys)


def test_launch_carries_the_parts_and_counts_their_mass():
    params = {"destination_node": "sso_polar", "launch_azimuth_deg": -15.0, "payload_kind": "compute_kit",
              "kit_label": "RocketX-Compute-02", "repair_parts_t": 3.0}
    flight = {"envelope": {"launch_azimuth_deg": -15.0, "payload_mass_t_max": 10.1}}
    a = launch_flight._launch_action(params, {"vehicle_assembly_id": "asm-1"}, flight, True)
    assert a["kits"] == ["RocketX-Compute-02"] and a["cargo"] == {"structural_parts": 3.0}
    assert launch_flight._payload_mass_t(params, flight, True) == pytest.approx(13.1)
    no_parts = launch_flight._launch_action({**params, "repair_parts_t": 0}, {"vehicle_assembly_id": "asm-1"}, flight, True)
    assert "cargo" not in no_parts


def test_site_program_repairs_early_while_parts_last():
    base = {"health": 0.97, "bus_temp_k": 300.0, "battery_pct": 0.9, "collision_risk_pct": 100.0}
    assert site_fdir.step_site({**base, "inv_structural_parts": 2.5}, {})["auto_repair"] is True
    assert site_fdir.step_site({**base, "inv_structural_parts": 0.0}, {})["auto_repair"] is False
    assert site_fdir.step_site({**base, "health": 0.995, "inv_structural_parts": 2.5}, {})["auto_repair"] is False
    assert site_fdir.step_site({**base, "inv_structural_parts": 2.5}, {})["evade_conjunction"] is True
