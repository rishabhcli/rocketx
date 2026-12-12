"""A kit mission whose directive carried no kit_blueprint_id / kit_label (live LM-D-51-0: the Strategist's schema has
neither field) takes the blueprint from the site program's envelope and the research/13 §7.2 label
"<Company>-Compute-01", and persists both; with no blueprint anywhere it holds instead of building a null blueprint.
The missions here are operator-started: a directive compute mission is now automated and carries the kit blueprint
pinned by its investment review (daemon/investment.py), so it never reaches these defaults."""
import json

from ground_segment.daemon.workflow import SqlWorkflows
from test_daemon_launch_mission import Sim, engine, q, tick  # noqa: F401  (engine is a fixture)

PARAMS = {"build_attempt": 1, "committed_usd": 0.0, "destination_node": "sso_polar", "kit_blueprint_id": None,
          "kit_label": None, "launch_azimuth_deg": -15.0, "max_spend_usd": 900000, "mission_kind": "compute_sat",
          "payload_kind": "compute_kit", "requested_by": "operator", "spaceport_id": "earth_esrange",
          "vehicle_assembly_id": "asm_starter_lifter_1", "vehicle_blueprint_id": "bp_starter_lifter_mk1",
          "kit_cost_usd": 100000.0}  # a build needs a positive quote (policy R4)


def _program(engine, h, mode, status, env):
    from sqlalchemy import text
    with engine.begin() as c:
        c.execute(text("INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                       "status, created_ms) VALUES (:h, :m, :ph, :h, 'x', '{}', :e, :s, 1)"),
                  {"h": h, "m": mode, "ph": "ascent" if mode == "flight" else "site", "e": json.dumps(env), "s": status})


def _start(engine):
    with engine.begin() as c:
        SqlWorkflows().start(c, "launch_mission", "LM-D-51-0", "LM-D-51-0", dict(PARAMS), start_tick=50)


def test_null_kit_fields_come_from_the_site_envelope_and_the_contract_label(engine, monkeypatch):
    monkeypatch.setenv("COMPANY_NAME", "RocketX")
    sim = Sim(engine)
    _program(engine, "sha256:asc", "flight", "released",
             {"destination_node": "sso_polar", "spaceport_id": "earth_esrange", "launch_azimuth_deg": -15.0})
    _program(engine, "sha256:fdir", "site", "qualifying",
             {"blueprint_id": "bp-38059", "destination_node": "sso_polar", "payload_mass_t_max": 10.1})
    _start(engine)
    _, sent = tick(engine, sim)
    assert sent == [("m:LM-D-51-0:build:1", "queued")]
    assert sim.sent[0]["actions"] == [{"kind": "build_assembly", "blueprint_id": "bp-38059", "node_id": "earth_esrange",
                                       "packed": True, "insured": True, "label": "RocketX-Compute-01"}]
    params = json.loads(q(engine, "SELECT params_json FROM missions")[0][0])
    assert params["kit_blueprint_id"] == "bp-38059" and params["kit_label"] == "RocketX-Compute-01"


def test_no_kit_blueprint_anywhere_holds(engine, monkeypatch):
    monkeypatch.setenv("COMPANY_NAME", "RocketX")
    sim = Sim(engine)
    _program(engine, "sha256:asc", "flight", "released",
             {"destination_node": "sso_polar", "spaceport_id": "earth_esrange", "launch_azimuth_deg": -15.0})
    _program(engine, "sha256:fdir", "site", "qualifying", {"destination_node": "sso_polar"})
    _start(engine)
    _, sent = tick(engine, sim)
    assert sent == [] and sim.sent == []
    params = json.loads(q(engine, "SELECT params_json FROM missions")[0][0])
    assert params["held_by"] == "guard:kit"
