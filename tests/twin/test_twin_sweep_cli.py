"""Sweep CLI reads the launch site from the catalog (home spaceport by default) instead of Cape literals."""
import pytest

from ground_segment.twin import api, sweep
from ground_segment.twin.physics import DEFAULT_CAL


@pytest.fixture(autouse=True)
def polar_port():
    api.register_spaceport("test_polar", lat_deg=67.893, elevation_m=330.0, min_azimuth_deg=-15.0, max_azimuth_deg=95.0)


def test_twin_sweep_cli_uses_spaceport_site(capsys):
    sweep.main(["--spaceport", "test_polar", "--seeds", "1"])
    out = capsys.readouterr().out
    assert "site test_polar lat 67.893 elev 330.0" in out
    assert "az 90.0" in out                      # 90 lies inside [-15, 95]
    assert "G2 sweep: 1/1" in out


def test_twin_sweep_cli_default_az_clamps_into_corridor(capsys):
    api.register_spaceport("test_west", lat_deg=34.6, elevation_m=100.0, min_azimuth_deg=147.0, max_azimuth_deg=210.0)
    sweep.main(["--spaceport", "test_west", "--seeds", "1"])
    assert "az 147.0" in capsys.readouterr().out   # stand rule: omitted azimuth = 90 clamped into the corridor


def test_twin_sweep_cli_rejects_az_outside_corridor():
    with pytest.raises(SystemExit):
        sweep.main(["--spaceport", "test_polar", "--az", "-20", "--seeds", "1"])


def test_twin_default_max_q_is_spec_default():
    assert DEFAULT_CAL.max_q_limit_pa == 52_000.0    # PHYSICS_SPEC v18.4 §4.3 and FairingSpec default
