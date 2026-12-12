"""pipeline_once mirrors flight_logs into G4 qual_results rows (research/10 §4 item 1; research/13 §10.2 G4:
live flight_playback outcome = success), run_ref = the flight id. The program that flew is the one the daemon
bound to the flight's assembly: the latest bind_flight_software batch (research/13 §5.4 row 5) sent at or before
the flight's tick, whose program_id maps to program_uploads.program_hash."""
import json
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import text

from ground_segment.common.db import bootstrap, dumps_json, now_ms
from ground_segment.twin import api, qualify
from ground_segment.twin.params import BASE_ASCENT, read_params, render_source
from ground_segment.twin.store import dispose, engine_for

ENV = {"destination_node": "leo_return", "payload_mass_t_max": 13.5, "spaceport_id": "test_cape",
       "launch_azimuth_deg": 45.0, "blueprint_id": "bp_starter_lifter_mk1"}


@pytest.fixture()
def db_url():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        url = f"sqlite:///{(Path(d) / 'gs.db').as_posix()}"
        bootstrap(engine_for(url))
        yield url
        dispose(url)


@pytest.fixture(autouse=True)
def cape():
    api.register_spaceport("test_cape", lat_deg=28.57, elevation_m=3.0, min_azimuth_deg=35.0, max_azimuth_deg=120.0)


def _exec(db_url, sql, **kw):
    with engine_for(db_url).begin() as c:
        c.execute(text(sql), kw)


def _g4(db_url):
    with engine_for(db_url).connect() as c:
        return [dict(r) for r in c.execute(text(
            "SELECT program_hash, mode, passed, run_ref, metrics_json FROM qual_results WHERE gate = 'G4' "
            "ORDER BY run_ref")).mappings()]


def _program(db_url, s2_target_alt) -> str:
    base = BASE_ASCENT.read_text(encoding="utf-8")
    src = render_source({**read_params(base), "s2_target_alt": s2_target_alt}, base)
    return qualify.submit(mode="flight", phase="ascent", name=f"ascent-{int(s2_target_alt)}", source_text=src,
                          envelope=ENV, db_url=db_url)["program_hash"]


def _upload(db_url, h, program_id):
    _exec(db_url, """INSERT INTO program_uploads (program_hash, program_id, upload_kind, phase, receipt_ref,
                     uploaded_tick) VALUES (:h, :p, 'flight', 'ascent', 'receipt:1:5', 90)""", h=h, p=program_id)


def _bind(db_url, batch_id, assembly_id, program_id, sent_tick, *, status="confirmed", canary=0):
    actions = [{"kind": "bind_flight_software", "assembly_id": assembly_id, "phase": "ascent",
                "program_id": program_id}]
    _exec(db_url, """INSERT INTO batches (batch_id, mission_id, step, attempt, fencing_token, deduplicated,
                     queued_sends, canary, actions_json, status, sent_tick, created_ms, updated_ms)
                     VALUES (:b, 'LM-H-1-1', 'bind', 1, 1, 0, 1, :canary, :a, :s, :t, :ms, :ms)""",
          b=batch_id, canary=canary, a=dumps_json(actions), s=status, t=sent_tick, ms=now_ms())


def _flight(db_url, flight_id, tick, assembly_id, outcome):
    _exec(db_url, """INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic,
                     achieved_apoapsis_m, achieved_periapsis_m, peak_q_pa, peak_g_load, flight_time_s, payload_json)
                     VALUES (:f, :t, :a, 'ascent', :o, 'diag', 224800.0, 162400.0, 31200.0, 4.1, 476.5, '{}')""",
          f=flight_id, t=tick, a=assembly_id, o=outcome)


def test_flight_logs_become_g4_rows_for_the_bound_program(db_url):
    a, b = _program(db_url, 220000.0), _program(db_url, 230000.0)
    _upload(db_url, a, "gnc-1")
    _upload(db_url, b, "gnc-2")
    _bind(db_url, "m:LM-H-1-1:bind:1", "asm_1", "gnc-1", 100)
    _bind(db_url, "m:LM-H-2-1:bind:1", "asm_1", "gnc-2", 200)                # the vehicle is re-bound later
    _bind(db_url, "canary:C9:1", "asm_2", "gnc-2", 100, canary=1)              # canary batches never count
    _bind(db_url, "m:LM-H-3-1:bind:1", "asm_3", "gnc-2", 100, status="blocked")   # dry run: never sent
    _flight(db_url, "flt-1", 120, "asm_1", "success")
    _flight(db_url, "flt-2", 220, "asm_1", "rud")
    _flight(db_url, "flt-3", 130, "asm_2", "success")
    _flight(db_url, "flt-4", 140, "asm_3", "success")

    out = qualify.pipeline_once(db_url)

    rows = _g4(db_url)
    assert [(r["run_ref"], r["program_hash"], r["passed"], r["mode"]) for r in rows] == [
        ("flt-1", a, 1, "flight"), ("flt-2", b, 0, "flight")]
    assert len(out["g4"]) == 2
    m = json.loads(rows[0]["metrics_json"])
    assert m["outcome"] == "success" and m["achieved_periapsis_m"] == 162400.0 and m["assembly_id"] == "asm_1"
    assert "payload_json" not in m

    assert qualify.pipeline_once(db_url)["g4"] == []                          # idempotent
    assert len(_g4(db_url)) == 2


def test_a_flight_mirrors_once_its_bind_and_upload_rows_exist(db_url):
    a = _program(db_url, 220000.0)
    _flight(db_url, "flt-1", 120, "asm_1", "success")
    assert qualify.pipeline_once(db_url)["g4"] == [] and _g4(db_url) == []
    _upload(db_url, a, "gnc-1")
    _bind(db_url, "m:LM-H-1-1:bind:1", "asm_1", "gnc-1", 100)
    qualify.pipeline_once(db_url)
    assert [(r["run_ref"], r["program_hash"]) for r in _g4(db_url)] == [("flt-1", a)]
