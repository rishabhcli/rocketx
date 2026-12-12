"""Live receipt 9:4489: 'onboard propellant 520.10t exceeds active tank capacity (520.0t)'."""
from ground_segment.daemon.launch_mission import STARTER_LOAD_T
from ground_segment.pricer.costs import STARTER_BUY_T

CAPACITY_T = 520.0                       # bp_starter_lifter_mk1 propellant_capacity_t
STAGE_NEED = {"lox": 410 * 0.78 + 110 * 0.857, "lch4": 410 * 0.22, "lh2": 110 * 0.143}


def test_starter_load_fits_the_tanks():
    assert sum(STARTER_LOAD_T.values()) <= CAPACITY_T


def test_starter_load_is_close_to_the_stage_mix_and_bought_in_full():
    for c, need in STAGE_NEED.items():
        assert need - 0.2 <= STARTER_LOAD_T[c] <= need + 1e-9
        assert STARTER_BUY_T[c] >= STARTER_LOAD_T[c]
