"""A kit that dies while DEPLOYED ends its launch_mission (live LM-H-1-0: asm-45421 at health 0.0 stayed DEPLOYED,
and a non-terminal mission holds every later launch as vehicle_busy)."""
from ground_segment.daemon import launch_flight
from ground_segment.daemon.workflow import Checkpoint

MISSION = {"mission_id": "LM-H-1-0", "state": "DEPLOYED"}
PARAMS = {"kit_label": "RocketX-Compute-01", "flight_ref": "flight:flt-45410"}


def _world(**kw):
    return {"tick": 5431, "revenue": [], "kit_unverified": True, **kw}


def test_dead_kit_fails_the_mission_with_its_telemetry_as_evidence():
    steps = launch_flight.advance(MISSION, PARAMS, _world(kit_lost={"tick": 5430, "health": 0.0, "bus_temp_k": 478.3,
                                                                   "assembly_id": "asm-45421"}), {}, True)
    [cp] = [s for s in steps if isinstance(s, Checkpoint)]
    assert cp.to_state == "FAILED" and cp.trigger == "kit_lost"
    assert cp.detail["assembly_id"] == "asm-45421" and cp.detail["health"] == 0.0


def test_a_live_or_unseen_kit_keeps_waiting():
    assert launch_flight.advance(MISSION, PARAMS, _world(kit_lost=None), {}, True) == []
    assert launch_flight.advance(MISSION, PARAMS, _world(), {}, True) == []
