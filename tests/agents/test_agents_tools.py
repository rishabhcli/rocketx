"""Tool layer (research/14 §5): strict definitions, semantic bounds, implementations over the twin library."""
import json

import pytest
from sqlalchemy import text

from agents_fixtures import make_engine
from ground_segment.agents import prompt_assembly as pa
from ground_segment.agents import tools as T
from ground_segment.common import db
from ground_segment.twin import api
from ground_segment.twin.params import DEFAULT_ASCENT_PARAMS, program_hash, render_source

SRC = render_source(DEFAULT_ASCENT_PARAMS)
BASE = program_hash(SRC)
PORT = "earth_cape_canaveral"


@pytest.fixture
def eng(tmp_path):
    e = make_engine(tmp_path)
    api.register_spaceport(PORT, lat_deg=28.5, elevation_m=0.0, min_azimuth_deg=35.0, max_azimuth_deg=120.0)
    with e.begin() as c:
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                          patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', 'base', :s, :p, '{}',
                          'human:1', 'released', 1)"""), {"h": BASE, "s": SRC, "p": db.dumps_json(DEFAULT_ASCENT_PARAMS)})
    return e


def run_args(**kw):
    a = {"program_hash": BASE, "params": dict(DEFAULT_ASCENT_PARAMS), "seeds": [0, 1, 2], "payload_mass_t": 13.5,
         "destination_node": "leo_return", "spaceport_id": PORT, "launch_azimuth_deg": 45.0, "wind_shear_ms": None}
    a.update(kw)
    return a


def test_definitions_are_the_research_tools_in_card_order():
    research = {t["name"]: t for t in json.loads(pa.fenced_after(pa.RESEARCH_14.read_text(), "<!-- tools -->", "json"))}
    defs = T.definitions("engineer.flight")
    assert [d["name"] for d in defs] == ["trace_summary", "qual_results", "metric_series", "twin_run", "twin_run_summary"]
    for d in defs:
        if d["name"] in T.NON_STRICT:
            assert "strict" not in d and d == {k: v for k, v in research[d["name"]].items() if k != "strict"}
        else:
            assert d == research[d["name"]] and d["strict"] is True
    assert [d["name"] for d in T.definitions("reviewer")] == ["qual_results", "twin_run_summary", "trace_summary",
                                                              "twin_run", "site_twin_run"]
    assert [d["name"] for d in T.definitions("engineer.calibration")] == ["twin_diff", "trace_summary", "twin_replay"]
    assert T.toolset_for(None, "strategist.directive", {"task_id": "AT-1", "role": "strategist"}) is None


def test_twin_tools_are_not_strict_so_the_grammar_fits():
    # The live API 400s the reviewer and engineer.flight requests with "The compiled grammar is too large ... reduce
    # the number of strict tools" while twin_run and site_twin_run are strict; their bounds are checked here instead.
    assert T.NON_STRICT == {"twin_run", "site_twin_run"}
    for prompt_id in T.TOOLSETS:
        for d in T.definitions(prompt_id):
            assert ("strict" in d) is (d["name"] not in T.NON_STRICT), (prompt_id, d["name"])
    assert all("strict" in d for d in json.loads((pa.PROMPTS_DIR / "tools.json").read_text()))


def test_twin_run_stores_the_run_for_this_task(eng):
    impls = T.ToolLayer(eng, task_id="AT-7", role="engineer").impls("engineer.flight")
    out = impls["twin_run"](run_args())
    assert out["run_id"].startswith("TR-") and out["run_count"] == 3 and set(out["summary"]) == {
        "seeds_run", "seeds_passed", "peak_q_pa", "periapsis_m", "apoapsis_m"}
    assert len(json.dumps(out)) <= T.RESULT_MAX_BYTES
    with eng.connect() as c:
        row = c.execute(text("SELECT requested_by_task, program_hash, params_json FROM twin_runs WHERE run_id = :r"),
                        {"r": out["run_id"]}).one()
    assert row.requested_by_task == "AT-7" and row.program_hash == BASE
    assert json.loads(row.params_json) == DEFAULT_ASCENT_PARAMS
    assert impls["twin_run_summary"]({"run_id": out["run_id"]})["summary"] == out["summary"]


def test_twin_run_with_new_params_records_the_new_program_hash(eng):
    impls = T.ToolLayer(eng, task_id="AT-7", role="engineer").impls("engineer.flight")
    new = {**DEFAULT_ASCENT_PARAMS, "q_bucket_frac": 0.62, "q_bucket_throttle": 0.60}
    out = impls["twin_run"](run_args(params=new, seeds=[0]))
    assert out["program_hash"] == program_hash(render_source(new, SRC)) != BASE


@pytest.mark.parametrize("role,args,code,needle", [
    ("engineer", {"params": {**DEFAULT_ASCENT_PARAMS, "q_bucket_frac": 0.9}}, "out_of_bounds", "q_bucket_frac"),
    ("engineer", {"seeds": list(range(12))}, "out_of_bounds", "at most 11"),
    ("reviewer", {"seeds": [0, 11, 12, 13, 14, 15]}, "out_of_bounds", "at most 5"),
    ("engineer", {"seeds": [10000]}, "out_of_bounds", "0-9999"),
    ("engineer", {"seeds": []}, "invalid_argument", "seeds"),
    ("engineer", {"payload_mass_t": 31.0}, "out_of_bounds", "payload_mass_t"),
    ("engineer", {"wind_shear_ms": -1.0}, "out_of_bounds", "wind_shear_ms"),
    ("engineer", {"program_hash": "sha256:nope"}, "not_found", "sha256:nope"),
    ("engineer", {"spaceport_id": "earth_nowhere"}, "invalid_argument", "spaceport"),
])
def test_twin_run_bounds(eng, role, args, code, needle):
    impls = T.ToolLayer(eng, task_id="AT-7", role=role).impls("engineer.flight" if role == "engineer" else "reviewer")
    with pytest.raises(T.ToolError) as e:
        impls["twin_run"](run_args(**args))
    assert e.value.code == code and needle in e.value.message


def test_read_tools(eng):
    with eng.begin() as c:
        for i, gate in enumerate(["G0", "G1", "G2"] * 4):
            c.execute(text("""INSERT INTO qual_results (qual_id, program_hash, gate, mode, passed, status, metrics_json,
                              created_tick, created_ms) VALUES (:q, :h, :g, 'flight', 1, 'done', '{}', 1, :ms)"""),
                      {"q": f"Q-{i + 1}", "h": BASE, "g": gate, "ms": i})
        c.execute(text("""INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, peak_q_pa,
                          payload_json) VALUES ('flt-0007', 940, 'asm_starter_lifter_1', 'ascent', 'rud', 'max-q', 55200,
                          :p)"""), {"p": json.dumps({"events": ["T+0.0s Liftoff", "T+71.5s RUD"],
                                                     "telemetry": [{"t": float(t), "alt_m": t * 100.0} for t in range(0, 72)]})})
        for t in range(10):
            c.execute(text("INSERT INTO nev_samples (tick, nev_usd, cash_usd, debt_usd, lane_breakdown_json) "
                           "VALUES (:t, :n, 1, 0, '{}')"), {"t": t, "n": 1000 + t})
        c.execute(text("""INSERT INTO policy_blocks (block_id, tick, rule_id, intent_kind, intent_ref, detail_json,
                          created_ms) VALUES ('PB-1', 5, 'R4', 'batch', 'm:x', '{}', 1)"""))
        c.execute(text("""INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json,
                          constants_json, verdict, created_ms) VALUES ('CAL-1', 'qual:Q-3', 'TR-12', :d, '{}',
                          'out_of_tolerance', 1)"""),
                  {"d": json.dumps({"samples": [{"t": float(t)} for t in range(0, 600, 10)], "verdict": "out_of_tolerance",
                                    "violations": ["seco_t: |3.0| s > 2.0 s"]})})
    L = T.ToolLayer(eng, task_id="AT-7", role="engineer")
    q = L.qual_results({"program_hash": BASE, "gate": "G1"})
    assert [r["gate"] for r in q["results"]] == ["G1"] * 4 and q["results"][0]["qual_id"] == "Q-11"
    assert len(L.qual_results({"program_hash": BASE, "gate": "any"})["results"]) == 10
    tr = L.trace_summary({"flight_ref": "flight:flt-0007"})
    assert tr["outcome"] == "rud" and tr["peak_q_pa"] == 55200 and tr["events"][-1] == "T+71.5s RUD"
    assert [p["t"] for p in tr["profile"]] == [0.0, 20.0, 40.0, 60.0, 71.0]
    with pytest.raises(T.ToolError) as e:
        L.trace_summary({"flight_ref": "flight:flt-9999"})
    assert e.value.code == "not_found"
    m = L.metric_series({"name": "nev_usd", "last_n": 3})
    assert m["points"] == [{"tick": 7, "value": 1007.0}, {"tick": 8, "value": 1008.0}, {"tick": 9, "value": 1009.0}]
    with pytest.raises(T.ToolError):
        L.metric_series({"name": "nev_usd", "last_n": 0})
    ev = L.top_events({"category": "policy_block", "k": 5})
    assert ev["events"][0]["rule_id"] == "R4"
    d = L.twin_diff({"calibration_id": "CAL-1"})
    assert [s["t"] for s in d["samples"]][:3] == [0.0, 30.0, 60.0] and d["violations"]
    with pytest.raises(T.ToolError) as e:   # the replay itself: tests/agents/test_agents_tool_twin_replay.py
        L.twin_replay({"calibration_id": "CAL-1", "constants": {}})
    assert e.value.code == "invalid_argument" and "max_q_limit_pa" in e.value.message


def test_tool_errors_reach_the_model_as_error_json():
    from types import SimpleNamespace

    from ground_segment.agents.gateway import Gateway

    def impl(inp):
        raise T.ToolError("out_of_bounds", "seeds must be 0-9999")
    block = SimpleNamespace(name="twin_run", id="toolu_1", input={})
    res = Gateway._run_tool(block, {"twin_run": impl})
    assert res["is_error"] is True
    assert json.loads(res["content"]) == {"error": {"code": "out_of_bounds", "message": "seeds must be 0-9999"}}
    res = Gateway._run_tool(block, {"twin_run": lambda inp: 1 / 0})
    assert json.loads(res["content"])["error"]["code"] == "internal"
