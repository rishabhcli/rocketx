"""engineer.calibration's twin_replay tool (research/14 §5.1-§5.3, §3.5) over the twin library's api.twin_replay:
the research/14 §3.5 bounds on changed constants, the 30 s limit, the stored calibration_replay run the router
checks, and twin_diff showing the twin's seven constants so the model can fill the call."""
import json
import time

import pytest
from sqlalchemy import text

from agents_fixtures import make_engine
from ground_segment.agents import tools as T
from ground_segment.common import db
from ground_segment.twin import api, calibrate, qualify
from ground_segment.twin.params import DEFAULT_ASCENT_PARAMS, program_hash, render_source
from ground_segment.twin.store import dispose

SRC = render_source(DEFAULT_ASCENT_PARAMS)
H = program_hash(SRC)
PORT = "test_replay_cape"
LAT, ELEV, AZ, PAYLOAD, TARGET, SHEAR = 28.5, 0.0, 45.0, 13.5, 400000.0, 9.0
TRUTH = {"max_q_limit_pa": 54000.0, "s2_dry_t": 10.5}      # where the "server" differs from the default twin


def _stand_response() -> dict:
    """A flight_playback-shaped stand response, produced by the twin with the TRUTH constants."""
    case = {"source": SRC, "payload_mass_t": PAYLOAD, "lat_deg": LAT, "elevation_m": ELEV, "launch_azimuth_deg": AZ,
            "target_alt_m": TARGET, "wind_shear_ms": SHEAR, "seed": 0, "program_hash": H}
    cal = calibrate.calibration_for(TRUTH, lat_deg=LAT, elevation_m=ELEV)
    res, cfg = calibrate.replay(case, cal)
    consts = {**calibrate.twin_trace(res, cal, cfg)["constants"], "wind_shear_ms": SHEAR}
    ev = res.events
    return {"outcome": "success", "flight_time_s": res.seco_t, "peak_q_pa": res.peak_q_pa,
            "peak_g_load": res.peak_g, "achieved_apoapsis_m": res.apoapsis_m,
            "achieved_periapsis_m": res.periapsis_m,
            "events": [f"T+{ev['stage_sep_t']:.1f}s Stage 1 separation",
                       f"T+{ev['fairing_jettison_t']:.1f}s Fairing jettison",
                       f"T+{ev['seco_t']:.1f}s SECO - Stable orbit achieved!"],
            "telemetry": [{**s, **consts} for s in res.samples if float(s["t"]).is_integer()]}


@pytest.fixture
def eng(tmp_path):
    e = make_engine(tmp_path)
    url = e.url.render_as_string(hide_password=False)
    api.register_spaceport(PORT, lat_deg=LAT, elevation_m=ELEV, min_azimuth_deg=35.0, max_azimuth_deg=120.0)
    body = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "spaceport_id": PORT,
            "launch_azimuth_deg": AZ, "payload_mass_t": PAYLOAD, "wind_shear_ms": SHEAR, "script": SRC}
    with e.begin() as c:
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                          patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', 'base', :s, :p, :env,
                          'human:1', 'qualifying', 1)"""),
                  {"h": H, "s": SRC, "p": db.dumps_json(DEFAULT_ASCENT_PARAMS),
                   "env": db.dumps_json({"destination_node": "leo_return", "spaceport_id": PORT})})
        c.execute(text("""INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, fencing_token,
                          request_json, status, http_status, response_json, cost_usd, created_tick, created_ms,
                          updated_ms) VALUES ('SR-1', 'flight', :h, 'QP-1', 1, :req, 'done', 200, :resp, 2000, 5, 1, 1)"""),
                  {"h": H, "req": db.dumps_json({"label": "nominal", "body": body}),
                   "resp": db.dumps_json(_stand_response())})
    assert qualify.ingest_stand_runs(url) == ["Q-1"]
    assert calibrate.calibrate_stand_run("Q-1", url) == "CAL-1"
    yield e
    dispose(url)
    e.dispose()


def _twin_constants(eng) -> dict:
    with eng.connect() as c:
        k = json.loads(c.execute(text("SELECT constants_json FROM twin_calibrations WHERE calibration_id = 'CAL-1'"))
                       .scalar_one())
    return {name: k[name] for name in calibrate.CAL_CONSTANTS}


def layer(eng) -> T.ToolLayer:
    return T.ToolLayer(eng, task_id="AT-31", role="engineer")


def test_twin_diff_lists_the_twin_constants_the_replay_needs(eng):
    d = layer(eng).impls("engineer.calibration")["twin_diff"]({"calibration_id": "CAL-1"})
    assert d["verdict"] == "out_of_tolerance" and "max_q_limit_pa: twin 52000 != stand 54000" in d["violations"]
    assert d["twin_constants"] == _twin_constants(eng)
    assert list(d["twin_constants"]) == list(calibrate.CAL_CONSTANTS)


def test_twin_replay_with_the_twin_constants_reproduces_the_gap(eng):
    out = layer(eng).impls("engineer.calibration")["twin_replay"](
        {"calibration_id": "CAL-1", "constants": _twin_constants(eng)})
    assert set(out) == {"run_id", "kind", "calibration_id", "verdict", "within_tolerance", "violations", "constants",
                        "seeds", "inputs"}
    assert (out["kind"], out["calibration_id"], out["verdict"], out["within_tolerance"]) == (
        "calibration_replay", "CAL-1", "out_of_tolerance", False)
    assert "max_q_limit_pa: twin 52000 != stand 54000" in out["violations"]
    assert out["constants"] == _twin_constants(eng)
    assert len(json.dumps(out)) <= T.RESULT_MAX_BYTES


def test_twin_replay_green_run_is_stored_for_this_task(eng):
    cand = {**_twin_constants(eng), **TRUTH}
    out = layer(eng).impls("engineer.calibration")["twin_replay"]({"calibration_id": "CAL-1", "constants": cand})
    assert (out["verdict"], out["within_tolerance"], out["violations"]) == ("within_tolerance", True, [])
    assert out["constants"]["max_q_limit_pa"] == 54000.0 and out["constants"]["s2_dry_t"] == 10.5
    with eng.connect() as c:
        run = c.execute(text("SELECT kind, requested_by_task, calibration_id, passed, summary_json FROM twin_runs "
                             "WHERE run_id = :r"), {"r": out["run_id"]}).one()
    assert (run.kind, run.requested_by_task, run.calibration_id, run.passed) == ("calibration_replay", "AT-31",
                                                                                 "CAL-1", 1)
    assert json.loads(run.summary_json)["verdict"] == "within_tolerance"     # what the router's claims check reads


def test_unchanged_constants_may_be_the_rounded_twin_values(eng):
    """twin_diff rounds to 3 decimals; a constant within 0.001 of the twin's value counts as unchanged and is
    replayed at the twin's exact value."""
    base = _twin_constants(eng)
    cand = {**base, "rot_vel_ms": round(base["rot_vel_ms"], 3)}
    out = layer(eng).impls("engineer.calibration")["twin_replay"]({"calibration_id": "CAL-1", "constants": cand})
    assert out["constants"]["rot_vel_ms"] == base["rot_vel_ms"]


@pytest.mark.parametrize("change, code, needle", [
    ({"max_q_limit_pa": 53000.0}, "out_of_bounds", "max_q_limit_pa"),
    ({"body_radius_m": 6375000.0}, "out_of_bounds", "body_radius_m"),
    ({"rot_vel_ms": 400.0}, "out_of_bounds", "rot_vel_ms"),
    ({"fairing_mass_t": 6.0}, "out_of_bounds", "fairing_mass_t"),
    ({"s1_dry_t": 33.0}, "out_of_bounds", "s1_dry_t"),
    ({"s2_dry_t": 11.5}, "out_of_bounds", "s2_dry_t"),
    ({"pad_elevation_m": -10.0}, "out_of_bounds", "pad_elevation_m"),
    ({"s2_dry_t": float("nan")}, "out_of_bounds", "s2_dry_t"),
    ({"s2_dry_t": None}, "invalid_argument", "s2_dry_t"),
])
def test_twin_replay_bounds(eng, change, code, needle):
    cand = {**_twin_constants(eng), **change}
    if change.get("s2_dry_t", 0) is None:
        cand.pop("s2_dry_t")
    with pytest.raises(T.ToolError) as e:
        layer(eng).impls("engineer.calibration")["twin_replay"]({"calibration_id": "CAL-1", "constants": cand})
    assert e.value.code == code and needle in e.value.message
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM twin_runs WHERE kind = 'calibration_replay'")).scalar_one() == 0


def test_twin_replay_allows_the_trace_and_contract_values(eng):
    """max_q_limit_pa and body_radius_m from the allowed sets, the fitted masses inside their ranges."""
    cand = {**_twin_constants(eng), "body_radius_m": 6378000.0, "fairing_mass_t": 2.5, "s1_dry_t": 32.0}
    out = layer(eng).impls("engineer.calibration")["twin_replay"]({"calibration_id": "CAL-1", "constants": cand})
    assert out["constants"]["body_radius_m"] == 6378000.0 and out["verdict"] == "out_of_tolerance"


def test_twin_replay_unknown_calibration_and_timeout(eng, monkeypatch):
    L = layer(eng)
    with pytest.raises(T.ToolError) as e:
        L.twin_replay({"calibration_id": "CAL-9", "constants": _twin_constants(eng)})
    assert e.value.code == "not_found" and "CAL-9" in e.value.message
    monkeypatch.setitem(T.TIMEOUT_S, "twin_replay", 0.05)
    monkeypatch.setattr(api, "twin_replay", lambda *a, **k: time.sleep(0.5) or {})
    with pytest.raises(T.ToolError) as e:
        L.twin_replay({"calibration_id": "CAL-1", "constants": _twin_constants(eng)})
    assert e.value.code == "timeout"


def test_twin_replay_library_errors_become_internal(eng, monkeypatch):
    def boom(*a, **k):
        raise api.TwinInputError("no stand run SR-1")
    monkeypatch.setattr(api, "twin_replay", boom)
    with pytest.raises(T.ToolError) as e:
        layer(eng).twin_replay({"calibration_id": "CAL-1", "constants": _twin_constants(eng)})
    assert e.value.code == "internal" and "SR-1" in e.value.message
