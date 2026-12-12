"""The first ascent program's envelope (flight_sw/ascent_param.envelope.json), which S1 passes to
`qualify submit --envelope` against the live DB. It must match the site envelope's flight and qualify G0-G2."""
import json
import tempfile
from pathlib import Path

import pytest

from ground_segment.common.db import bootstrap
from ground_segment.twin import api, qualify
from ground_segment.twin.params import program_hash, read_params, render_source
from ground_segment.twin.store import dispose, engine_for

ROOT = Path(__file__).resolve().parents[2]
ENVELOPE = ROOT / "flight_sw" / "ascent_param.envelope.json"
SITE_ENVELOPE = ROOT / "flight_sw" / "site_fdir.envelope.json"
SOURCE = ROOT / "flight_sw" / "ascent_param.py"
# Vehicle at the pad: asm_starter_lifter_1, blueprint bp_starter_lifter_mk1 (simulator-specs/SKILL.md §4
# starting state, v18.4). The stand body's blueprint_id is the VEHICLE's; the kit's bp-38059 is the payload.
VEHICLE_BLUEPRINT = "bp_starter_lifter_mk1"


def _env(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_envelope_is_the_agreed_flight_with_the_vehicle_blueprint():
    env, site = _env(ENVELOPE), _env(SITE_ENVELOPE)
    assert set(qualify.ENVELOPE_KEYS) <= set(env)
    assert env["destination_node"] == "sso_polar" == site["destination_node"]
    assert env["spaceport_id"] == "earth_esrange" == site["spaceport_id"]
    assert float(env["launch_azimuth_deg"]) == -15.0 == float(site["launch_azimuth_deg"])
    assert env["payload_mass_t_max"] == 10.1 == site["payload_mass_t_max"]   # the stand flies at the envelope max
    assert env["blueprint_id"] == VEHICLE_BLUEPRINT != site["blueprint_id"]


@pytest.fixture()
def db_url():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:   # removed after the test: no leftovers
        url = f"sqlite:///{(Path(d) / 'gs.db').as_posix()}"
        bootstrap(engine_for(url))
        yield url
        dispose(url)


@pytest.fixture()
def esrange():
    try:
        port = api.spaceport("earth_esrange")
    except api.TwinInputError:   # no catalog on this machine (simulator-specs/ is gitignored): the catalog values
        api.register_spaceport("earth_esrange", lat_deg=67.893, elevation_m=330.0, min_azimuth_deg=-15.0,
                               max_azimuth_deg=95.0)
        port = api.spaceport("earth_esrange")
    return port


def test_envelope_azimuth_is_inside_the_esrange_corridor(esrange):
    az = float(_env(ENVELOPE)["launch_azimuth_deg"])
    assert esrange["min_azimuth_deg"] <= az <= esrange["max_azimuth_deg"]


def test_submit_with_the_committed_envelope_passes_g0_g1_g2(db_url, esrange):
    src = SOURCE.read_text(encoding="utf-8")
    res = qualify.submit(mode="flight", phase="ascent", name="ascent-v1", source_text=src,
                         envelope=_env(ENVELOPE), db_url=db_url)
    assert res["status"] == "draft"
    assert [(g["gate"], g["passed"]) for g in res["gates"]] == [("G0", True), ("G1", True), ("G2", True)]
    assert res["program_hash"] == program_hash(render_source(read_params(src), src))
