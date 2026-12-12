"""Live LM-D-51-0 (ticks 4091-4093): refuel_assembly was rejected three times with "onboard propellant 520.10t exceeds
active tank capacity (520.0t)", and each partial retry bought all propellant again. The load must fit 520.0 t, and a
retry after purchases that all settled only loads."""
from ground_segment.daemon import launch_mission as LM
from test_daemon_launch_mission import Sim, engine, program, q, start, tick  # noqa: F401

STARTER_TANK_T = 520.0     # live receipt: active tank capacity


def test_the_starter_load_fits_the_tanks_and_the_purchase():
    assert sum(LM.STARTER_LOAD_T.values()) <= STARTER_TANK_T
    assert all(LM.STARTER_LOAD_T[c] <= LM.STARTER_BUY_T[c] for c in LM.STARTER_LOAD_T)


def test_a_rejected_refuel_after_settled_buys_retries_the_load_only(engine):
    sim = Sim(engine)
    program(engine, "sha256:asc1", "flight", "released")
    mid = start(engine)
    tick(engine, sim)
    tick(engine, sim)
    sim.tick += 1
    sim.receipt(True, "bought 415.00t lox")
    sim.receipt(True, "bought 91.00t lch4")
    sim.receipt(True, "bought 16.00t lh2")
    sim.receipt(False, "onboard propellant 520.10t exceeds active tank capacity (520.0t)")
    tick(engine, sim)
    _, sent = tick(engine, sim)
    assert sent == [(f"m:{mid}:fuel:2", "queued")]
    assert [a["kind"] for a in sim.sent[-1]["actions"]] == ["refuel_assembly"]
