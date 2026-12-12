"""Called Shots grading of the stand kinds (hitl_nominal, hitl_seeded, weather_go) on the formats origin/main writes:
the daemon's StandRunner stores request_json = {"label", "body": {..., "dispersion_seed"}} (daemon/stands.py), and
the qualification pipeline's G3 rows carry run_ref = 'stand:SR-n' (twin/qualify.py). Bare 'SR-n' run_refs and flat
request bodies (research/13's original reading) keep working."""
import json
import tempfile
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon.qualify_program import stand_body
from ground_segment.daemon.stands import StandRunner
from ground_segment.pricer import grader
from ground_segment.twin import qualify
from ground_segment.twin.ledger import PredictionLedger
from ground_segment.twin.store import dispose, engine_for

H = "sha256:" + "cd" * 32
PROGRAM = {"program_hash": H, "mode": "flight", "phase": "ascent", "source_text": "def step(telem, mem):\n    return {}\n",
           "envelope": {"blueprint_id": "bp_starter_lifter_mk1", "spaceport_id": "earth_esrange",
                        "launch_azimuth_deg": -15.0, "payload_mass_t_max": 10.1}}


def _flight(apo_km, peri_km=156.5, q_kpa=44.3, outcome="success"):
    return {"outcome": outcome, "achieved_apoapsis_m": apo_km * 1000, "achieved_periapsis_m": peri_km * 1000,
            "peak_q_pa": q_kpa * 1000, "peak_g_load": 4.1, "flight_time_s": 476.5}


# what the stand answers, by dispersion seed (None = the nominal run); the caution run sends wind_shear_ms
STAND = {None: _flight(231.0), 1: _flight(233.0), 2: _flight(250.0), 3: _flight(229.5)}
CAUTION = _flight(236.0)


@pytest.fixture()
def url():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        u = f"sqlite:///{(Path(d) / 'gs.db').as_posix()}"
        eng = engine_for(u)
        db.bootstrap(eng)
        with eng.begin() as c:
            assert db.acquire_lease(c, "daemon", "me", ttl_ms=10**12) == 1
        yield u
        dispose(u)


def _tick(eng, tick):
    with eng.begin() as c:
        db.advance_cursor(c, 0, tick, tick)


def _runner(eng):
    def handler(req):
        body = json.loads(req.content)
        return httpx.Response(200, json=CAUTION if "wind_shear_ms" in body else STAND[body.get("dispersion_seed")])
    return StandRunner(eng, httpx.Client(base_url="https://sim.test", transport=httpx.MockTransport(handler)),
                       dispatch_enabled=True)


def _register(url):
    led = PredictionLedger(url)
    band = {"apoapsis_km": (228.0, 240.0), "orbit_ok": (1.0, 1.0)}
    for metric, (lo, hi), point in (("apoapsis_km", (229.0, 233.0), 231.0), ("periapsis_km", (154.5, 158.5), 156.5),
                                    ("max_q_kpa", (43.0, 45.6), 44.3), ("orbit_ok", (1.0, 1.0), 1.0)):
        led.register("hitl_nominal", f"program:{H}:seed0", metric, {"orbit_ok": "bool", "max_q_kpa": "kpa"}.get(
            metric, "km"), lo, hi, point, "twin:TR-1")
    for seed in (1, 2, 3):
        for metric, (lo, hi) in band.items():
            led.register("hitl_seeded", f"program:{H}:seed{seed}", metric, "km" if metric != "orbit_ok" else "bool",
                         lo, hi, None, "twin:TR-2")
    led.register("weather_go", "stand:SR-5", "apoapsis_km", "km", 228.0, 240.0, None, "twin:TR-3")


def _graded(eng) -> dict:
    with eng.connect() as c:
        rows = c.execute(text("SELECT kind, subject_ref, metric, status, observed_value, observed_ref, observed_tick "
                              "FROM predictions")).mappings().all()
    return {(r["kind"], r["subject_ref"].replace(f"program:{H}:", ""), r["metric"]):
            (r["status"], r["observed_value"], r["observed_ref"], r["observed_tick"]) for r in rows}


def test_stand_kinds_grade_against_the_pipeline_g3_rows(url):
    eng = engine_for(url)
    _tick(eng, 100)
    _register(url)                                           # made_tick 100, before any stand call
    r = _runner(eng)
    for label in ("nominal", "seed1", "seed2", "seed3"):     # qualify_program's four flight runs
        kind, body = stand_body(PROGRAM, label)
        assert r.run(mission_id="QP-1", kind=kind, program_hash=H, body=body, label=label, tick=105,
                     fencing_token=1)["status"] == "done"
    _, body = stand_body(PROGRAM, "nominal")                 # the R6 caution check at W = max(1.25 x live, live + 5)
    assert r.run(mission_id="LM-D-4-0", kind="flight", program_hash=H, body={**body, "wind_shear_ms": 20.0},
                 label="weather_go", tick=106, fencing_token=1)["stand_run_id"] == "SR-5"
    _tick(eng, 110)
    assert qualify.ingest_stand_runs(url) == ["Q-1", "Q-2", "Q-3", "Q-4", "Q-5"]
    with eng.connect() as c:
        assert c.execute(text("SELECT run_ref, scenario FROM qual_results ORDER BY qual_id")).all() == [
            ("stand:SR-1", "nominal"), ("stand:SR-2", "seed1"), ("stand:SR-3", "seed2"), ("stand:SR-4", "seed3"),
            ("stand:SR-5", "weather_go")]

    assert grader.grade_once(eng, now_tick=120) == 4 + 3 * 2 + 1
    g = _graded(eng)
    assert g[("hitl_nominal", "seed0", "apoapsis_km")] == ("hit", 231.0, "qual:Q-1", 110)
    assert g[("hitl_nominal", "seed0", "max_q_kpa")] == ("hit", 44.3, "qual:Q-1", 110)
    assert g[("hitl_nominal", "seed0", "orbit_ok")] == ("hit", 1.0, "qual:Q-1", 110)
    assert g[("hitl_seeded", "seed1", "apoapsis_km")] == ("hit", 233.0, "qual:Q-2", 110)
    assert g[("hitl_seeded", "seed2", "apoapsis_km")] == ("miss", 250.0, "qual:Q-3", 110)
    assert g[("hitl_seeded", "seed3", "apoapsis_km")] == ("hit", 229.5, "qual:Q-4", 110)
    assert {g[("hitl_seeded", f"seed{k}", "orbit_ok")][:3] for k in (1, 2, 3)} == {
        ("hit", 1.0, "qual:Q-2"), ("hit", 1.0, "qual:Q-3"), ("hit", 1.0, "qual:Q-4")}
    assert g[("weather_go", "stand:SR-5", "apoapsis_km")] == ("hit", 236.0, "qual:Q-5", 110)


def test_bare_run_refs_flat_requests_and_result_wrapper_still_grade(url):
    eng = engine_for(url)
    _tick(eng, 100)
    _register(url)
    with eng.begin() as c:
        for sr, req, resp in (("SR-5", {"wind_shear_ms": 20.0}, {"result": CAUTION}),
                              ("SR-7", {"dispersion_seed": 2}, {"data": STAND[2]}),
                              ("SR-8", {"label": "seed3", "body": {"seed": 3}, "dispersion_seed": 9}, STAND[3])):
            c.execute(text("""INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, request_json, status,
                              http_status, response_json, cost_usd, created_tick, created_ms, updated_ms)
                              VALUES (:s, 'flight', :h, 'QP-1', :req, 'done', 200, :resp, 2000, 105, 1, 1)"""),
                      {"s": sr, "h": H, "req": json.dumps(req), "resp": json.dumps(resp)})
        for q, sr, scen in (("Q-7", "SR-5", "weather_go"), ("Q-8", "SR-7", None), ("Q-9", "SR-8", None)):
            c.execute(text("""INSERT INTO qual_results (qual_id, program_hash, gate, mode, scenario, passed, status,
                              run_ref, metrics_json, created_tick, created_ms) VALUES (:q, :h, 'G3', 'flight', :scen,
                              1, 'done', :sr, '{}', 110, 1)"""), {"q": q, "h": H, "scen": scen, "sr": sr})
    grader.grade_once(eng, now_tick=120)
    g = _graded(eng)
    assert g[("weather_go", "stand:SR-5", "apoapsis_km")] == ("hit", 236.0, "qual:Q-7", 110)   # bare SR-n, "result"
    assert g[("hitl_seeded", "seed2", "apoapsis_km")] == ("miss", 250.0, "qual:Q-8", 110)      # flat request
    assert g[("hitl_seeded", "seed3", "apoapsis_km")] == ("hit", 229.5, "qual:Q-9", 110)       # body's seed wins
    assert g[("hitl_seeded", "seed1", "apoapsis_km")][0] == "open"                             # no seed-1 run yet
