"""pipeline_once builds programs from router-written patches and site patches (research/13 §7.1 DRAFT; research/10
§4 item 1): base source + the new PARAMS block, fresh hash, envelope from the base, patch_ref = patch id, status
'draft', then G0 -> G1 -> G2 on the fresh hash. The router (S3) and the daemon (S1) read the result back."""
import hashlib
import json
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import text

from ground_segment.agents.router import Router
from ground_segment.common.db import bootstrap, dumps_json, now_ms
from ground_segment.daemon.executor import start_qualifications
from ground_segment.daemon.workflow import SqlWorkflows
from ground_segment.twin import api, qualify
from ground_segment.twin.params import BASE_ASCENT, read_params
from ground_segment.twin.store import dispose, engine_for

ROOT = Path(__file__).resolve().parents[2]
SITE_FDIR = (ROOT / "flight_sw" / "site_fdir.py").read_text(encoding="utf-8")
ENV = {"destination_node": "leo_return", "payload_mass_t_max": 13.5, "spaceport_id": "test_cape",
       "launch_azimuth_deg": 45.0, "blueprint_id": "bp_starter_lifter_mk1"}
SITE_PARAMS = {"duty_max": 0.9, "t_bus_target_k": 320.0, "t_bus_shed_k": 333.0, "t_bus_heater_k": 250.0,
               "battery_min_frac": 0.35, "heater_kw": 20.0, "cryo_ullage_kpa": 225.0, "evade_risk_pct": 1.2,
               "duty_step": 0.05}


@pytest.fixture()
def db_url():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        url = f"sqlite:///{(Path(d) / 'gs.db').as_posix()}"
        bootstrap(engine_for(url))
        qualify._patch_retry_at.clear()
        yield url
        dispose(url)


@pytest.fixture(autouse=True)
def cape():
    api.register_spaceport("test_cape", lat_deg=28.57, elevation_m=3.0, min_azimuth_deg=35.0, max_azimuth_deg=120.0)


def _rows(db_url, sql, **kw):
    with engine_for(db_url).connect() as c:
        return [dict(r) for r in c.execute(text(sql), kw).mappings()]


def _exec(db_url, sql, **kw):
    with engine_for(db_url).begin() as c:
        c.execute(text(sql), kw)


def _base(db_url) -> str:
    res = qualify.submit(mode="flight", phase="ascent", name="ascent-v1",
                         source_text=BASE_ASCENT.read_text(encoding="utf-8"), envelope=ENV, db_url=db_url)
    assert res["status"] == "draft"
    return res["program_hash"]


def _params(**kw) -> dict:
    return {**read_params(BASE_ASCENT.read_text(encoding="utf-8")), **kw}


def _patch(db_url, patch_id, base, params, *, status="proposed", canary=0):
    _exec(db_url, """INSERT INTO patches (patch_id, task_id, base_program_hash, new_program_hash, params_json,
                     hypothesis, expected_effect, red_run_id, green_run_id, green_claims_json, fix_round, status,
                     canary, created_ms) VALUES (:p, 'T-1', :b, NULL, :params, 'h', 'e', 'TR-90', 'TR-91', '{}', 1,
                     :s, :canary, :ms)""",
          p=patch_id, b=base, params=dumps_json(params), s=status, canary=canary, ms=now_ms())


def _site_patch(db_url, patch_id, base, params, *, change_kind="params", sha=None, task_id="T-2"):
    _exec(db_url, """INSERT INTO site_patches (patch_id, task_id, assembly_id, base_program_hash, new_program_hash,
                     change_kind, params_json, source_sha256, hypothesis, red_run_id, green_run_id, scenarios_json,
                     green_claims_json, fix_round, status, canary, created_ms)
                     VALUES (:p, :t, 'asm_kit_1', :b, NULL, :k, :params, :sha, 'h', 'TR-1', 'TR-2', '["high_heat"]',
                     '{}', 1, 'proposed', 0, :ms)""",
          p=patch_id, t=task_id, b=base, k=change_kind, params=dumps_json(params), sha=sha, ms=now_ms())


def _gates(db_url, h):
    return [(q["gate"], q["passed"]) for q in
            _rows(db_url, "SELECT gate, passed FROM qual_results WHERE program_hash = :h ORDER BY created_ms, qual_id",
                  h=h)]


def _program_of(db_url, patch_id):
    rows = _rows(db_url, "SELECT * FROM programs WHERE patch_ref = :p", p=patch_id)
    return rows[0] if rows else None


def test_a_proposed_patch_becomes_a_draft_program_with_g0_g1_g2(db_url):
    base = _base(db_url)
    _patch(db_url, "P-1", base, _params(s2_target_alt=230000.0))
    _patch(db_url, "P-2", base, _params(s2_target_alt=240000.0), canary=1)        # canaries never qualify
    _patch(db_url, "P-3", base, _params(s2_target_alt=250000.0), status="rejected")

    out = qualify.pipeline_once(db_url)

    p = _program_of(db_url, "P-1")
    assert out["programs"] == [p["program_hash"]] and out["errors"] == []
    assert (p["status"], p["mode"], p["phase"], p["parent_hash"]) == ("draft", "flight", "ascent", base)
    assert json.loads(p["envelope_json"]) == ENV
    assert json.loads(p["params_json"]) == _params(s2_target_alt=230000.0)
    assert p["program_hash"] != base and '"s2_target_alt": 230000.0,' in p["source_text"]
    assert _gates(db_url, p["program_hash"]) == [("G0", 1), ("G1", 1), ("G2", 1)]
    assert _program_of(db_url, "P-2") is None and _program_of(db_url, "P-3") is None
    # G2 passed: the hitl Called Shots are registered before any stand call (research/13 §10.4)
    shots = _rows(db_url, "SELECT kind, subject_ref FROM predictions WHERE subject_ref LIKE :s",
                  s=f"program:{p['program_hash']}%")
    assert {s["kind"] for s in shots} == {"hitl_nominal", "hitl_seeded"}

    again = qualify.pipeline_once(db_url)                       # idempotent
    assert again["programs"] == [] and len(_gates(db_url, p["program_hash"])) == 3
    assert len(_rows(db_url, "SELECT 1 FROM programs")) == 2


def test_router_and_daemon_pick_up_the_patch_program(db_url):
    base = _base(db_url)
    _patch(db_url, "P-1", base, _params(s2_target_alt=230000.0))
    qualify.pipeline_once(db_url)
    h = _program_of(db_url, "P-1")["program_hash"]
    with engine_for(db_url).begin() as c:
        Router().housekeeping_5s(c, tick=10)                           # router: patches.new_program_hash
        started = start_qualifications(c, SqlWorkflows(), 10)          # daemon start rule: QP-n per draft program
    assert _rows(db_url, "SELECT new_program_hash FROM patches WHERE patch_id = 'P-1'")[0]["new_program_hash"] == h
    subjects = {r["subject_ref"] for r in _rows(db_url, "SELECT subject_ref FROM missions")}
    assert f"program:{h}" in subjects and len(started) == 2


def test_a_crash_between_gates_resumes_without_duplicates(db_url, monkeypatch):
    base = _base(db_url)
    _patch(db_url, "P-1", base, _params(s2_target_alt=230000.0))
    real = api.run_flight

    def killed(*a, **kw):
        raise RuntimeError("process killed")
    monkeypatch.setattr(api, "run_flight", killed)
    out = qualify.pipeline_once(db_url)
    h = _program_of(db_url, "P-1")["program_hash"]
    assert _gates(db_url, h) == [("G0", 1)] and out["errors"]

    monkeypatch.setattr(api, "run_flight", real)
    qualify._patch_retry_at.clear()                                    # the next pass after the back-off
    qualify.pipeline_once(db_url)
    qualify.pipeline_once(db_url)
    assert _gates(db_url, h) == [("G0", 1), ("G1", 1), ("G2", 1)]


def test_a_failing_patch_program_stays_draft_for_the_daemon_to_reject(db_url):
    base = _base(db_url)
    _patch(db_url, "P-1", base, _params(kick_alt=300.0, kick_pitch=80.0, turn_exp=0.4))   # Max-Q RUD on the twin
    qualify.pipeline_once(db_url)
    p = _program_of(db_url, "P-1")
    assert _gates(db_url, p["program_hash"]) == [("G0", 1), ("G1", 0)]
    assert p["status"] == "draft"          # the QP mission rejects it; sync_program_status mirrors 'rejected'
    assert _rows(db_url, "SELECT 1 FROM predictions WHERE subject_ref LIKE :s",
                 s=f"program:{p['program_hash']}%") == []


def test_a_bad_patch_is_reported_and_never_blocks_the_pass(db_url):
    _patch(db_url, "P-1", "sha256:nope", _params(s2_target_alt=230000.0))
    out = qualify.pipeline_once(db_url)
    assert _program_of(db_url, "P-1") is None
    assert any("P-1" in e for e in out["errors"])
    assert qualify.pipeline_once(db_url)["errors"] == []              # backed off: no error spam every second


def test_a_site_params_patch_becomes_a_site_program_on_the_official_template_basis(db_url):
    site = qualify.submit(mode="site", phase="site", name="site-fdir-v1", source_text=SITE_FDIR,
                          envelope={**ENV, "blueprint_id": "bp_kit"}, db_url=db_url)
    _site_patch(db_url, "SP-1", site["program_hash"], SITE_PARAMS)
    qualify.pipeline_once(db_url)
    p = _program_of(db_url, "SP-1")
    assert (p["mode"], p["status"], p["parent_hash"]) == ("site", "draft", site["program_hash"])
    assert '    "duty_max": 0.9,\n' in p["source_text"] and '    "t_bus_target_k": 320.0,\n' in p["source_text"]
    assert json.loads(p["params_json"]) == SITE_PARAMS
    assert _gates(db_url, p["program_hash"]) == [("G0", 1), ("G1", 1), ("G2", 1)]
    metrics = [json.loads(r["metrics_json"]) for r in _rows(
        db_url, "SELECT metrics_json FROM qual_results WHERE program_hash = :h AND gate IN ('G1', 'G2')",
        h=p["program_hash"])]
    assert metrics == [{"basis": "official_template"}] * 2


def test_a_site_source_patch_uses_the_engineer_source_only_if_its_sha256_matches(db_url):
    site = qualify.submit(mode="site", phase="site", name="site-fdir-v1", source_text=SITE_FDIR,
                          envelope={**ENV, "blueprint_id": "bp_kit"}, db_url=db_url)
    edited = SITE_FDIR.replace('"heater_kw": 20.0', '"heater_kw": 25.0')
    for tid in ("T-ok", "T-bad"):
        _exec(db_url, """INSERT INTO agent_tasks (task_id, role, mode, kind, priority, dedupe_key, brief_json, prompt_id,
                         prompt_version, model, effort, built_at_tick, status, result_json, created_ms)
                         VALUES (:t, 'engineer', 'site', 'site_patch', 0, :t, '{}', 'engineer.site', 'v1', 'm', 'high',
                         0, 'done', :r, 0)""", t=tid, r=json.dumps({"source_text": edited}))
    sha = hashlib.sha256(edited.encode("utf-8")).hexdigest()
    _site_patch(db_url, "SP-1", site["program_hash"], SITE_PARAMS, change_kind="source", sha=sha, task_id="T-ok")
    _site_patch(db_url, "SP-2", site["program_hash"], SITE_PARAMS, change_kind="source", sha="0" * 64,
                task_id="T-bad")
    out = qualify.pipeline_once(db_url)
    assert _program_of(db_url, "SP-1")["source_text"] == edited
    assert _program_of(db_url, "SP-2") is None and any("SP-2" in e for e in out["errors"])
