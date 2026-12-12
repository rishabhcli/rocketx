"""Twin library: params contract, G2 sweep through sandbox children, twin_runs rows and the TR counter."""
import json
import sqlite3
import tempfile
from pathlib import Path

import pytest

from ground_segment.common.db import bootstrap
from ground_segment.twin import api
from ground_segment.twin.store import dispose, engine_for
from ground_segment.twin.params import (DEFAULT_ASCENT_PARAMS, ParamError, program_hash, read_params,
                                        render_source, validate_params, BASE_ASCENT)
from ground_segment.twin.sweep import dispersion


@pytest.fixture()
def db_url():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:   # removed after the test: no leftovers
        url = f"sqlite:///{(Path(d) / 'gs.db').as_posix()}"
        bootstrap(engine_for(url))
        yield url
        dispose(url)


@pytest.fixture(autouse=True)
def cape():
    api.register_spaceport("test_cape", lat_deg=28.57, elevation_m=3.0, min_azimuth_deg=35.0, max_azimuth_deg=120.0)


def test_base_program_params_match_the_contract():
    assert read_params(BASE_ASCENT.read_text(encoding="utf-8")) == DEFAULT_ASCENT_PARAMS


def test_render_changes_only_params_and_bounds_are_enforced():
    src = render_source({"kick_alt": 1500.0})
    assert read_params(src)["kick_alt"] == 1500.0
    assert render_source({}) .split("PARAMS = {")[0] == BASE_ASCENT.read_text(encoding="utf-8").split("PARAMS = {")[0]
    with pytest.raises(ParamError):
        validate_params({"kick_alt": 100.0})
    with pytest.raises(ParamError):
        validate_params({"not_a_key": 1.0})


def test_dispersion_seed_zero_is_nominal_and_ranges_hold():
    assert dispersion(0) == (1.0, 1.0, 0.0)
    for s in range(1, 200):
        a, t, w = dispersion(s)
        assert 0.985 <= a <= 1.015 and 0.990 <= t <= 1.010 and -1.0 <= w <= 1.0
    assert dispersion(7) == dispersion(7)


def test_run_flight_g2_sweep_writes_twin_runs(db_url):
    h = program_hash(render_source({}))
    run_id = api.run_flight(h, {}, seeds=list(range(0, 51)), destination_node="leo_freeflyer",
                            spaceport_id="test_cape", launch_azimuth_deg=90.0, payload_mass_t=13.5,
                            wind_shear_ms=15.0, db_url=db_url, requested_by_task="T-test")
    assert run_id == "TR-1"
    s = api.summary(run_id, db_url)
    assert s["run_id"] == "TR-1" and s["kind"] == "flight_sweep"
    assert s["pass_count"] == s["run_count"] == 51, [r for r in s["seeds"] if not r["g1_pass"]]
    assert s["summary"]["seeds_passed"] == 51
    assert s["summary"]["periapsis_m"] == s["seeds"][0]["periapsis_m"]
    con = sqlite3.connect(db_url[len("sqlite:///"):])
    row = con.execute("SELECT passed, pass_count, run_count, requested_by_task, summary_json FROM twin_runs").fetchone()
    con.close()
    assert row[:4] == (1, 51, 51, "T-test")
    assert json.loads(row[4])["summary"] == s["summary"]


def test_tr_counter_increments_and_inputs_are_validated(db_url):
    h = program_hash(render_source({}))
    a = api.run_flight(h, {}, seeds=[0], destination_node="leo_return", spaceport_id="test_cape",
                       launch_azimuth_deg=45.0, payload_mass_t=0.0, db_url=db_url)
    b = api.run_flight("", {"s2_target_alt": 250000.0}, seeds=[0], destination_node="leo_return",
                       spaceport_id="test_cape", launch_azimuth_deg=45.0, payload_mass_t=0.0, db_url=db_url)
    assert (a, b) == ("TR-1", "TR-2")
    assert api.summary(a, db_url)["kind"] == "flight_nominal"
    with pytest.raises(api.TwinInputError):
        api.run_flight(h, {}, seeds=[0], destination_node="leo_return", spaceport_id="test_cape",
                       launch_azimuth_deg=10.0, payload_mass_t=0.0, db_url=db_url)
    with pytest.raises(api.TwinInputError):
        api.run_flight("sha256:wrong", {}, seeds=[0], destination_node="leo_return", spaceport_id="test_cape",
                       launch_azimuth_deg=45.0, payload_mass_t=0.0, db_url=db_url)


def test_qualify_submit_runs_g0_g1_g2(db_url):
    from ground_segment.twin import qualify
    env = {"destination_node": "leo_return", "payload_mass_t_max": 13.5, "spaceport_id": "test_cape",
           "launch_azimuth_deg": 45.0, "blueprint_id": "bp_starter_lifter_mk1"}
    res = qualify.submit(mode="flight", phase="ascent", name="ascent-v1",
                         source_text=BASE_ASCENT.read_text(encoding="utf-8"), envelope=env, db_url=db_url)
    assert res["status"] == "draft" and res["patch_ref"] == "human:1"
    con = sqlite3.connect(db_url[len("sqlite:///"):])
    gates = con.execute("SELECT gate, passed FROM qual_results WHERE program_hash = ? ORDER BY created_ms, qual_id",
                        (res["program_hash"],)).fetchall()
    status = con.execute("SELECT status, patch_ref, parent_hash FROM programs").fetchone()
    con.close()
    assert gates == [("G0", 1), ("G1", 1), ("G2", 1)]
    assert status == ("draft", "human:1", None)
    with pytest.raises(ValueError):
        qualify.submit(mode="flight", phase="ascent", name="dup", source_text=BASE_ASCENT.read_text(encoding="utf-8"),
                       envelope=env, db_url=db_url)


def test_qualify_rejects_a_program_that_fails_g0(db_url):
    from ground_segment.twin import qualify
    bad = BASE_ASCENT.read_text(encoding="utf-8").replace("import math", "import os\nimport math")
    env = {"destination_node": "leo_return", "payload_mass_t_max": 0.0, "spaceport_id": "test_cape",
           "launch_azimuth_deg": 45.0, "blueprint_id": "bp_starter_lifter_mk1"}
    res = qualify.submit(mode="flight", phase="ascent", name="bad", source_text=bad, envelope=env, db_url=db_url)
    assert res["status"] == "rejected"
    assert [g["gate"] for g in res["gates"]] == ["G0"] and not res["gates"][0]["passed"]
