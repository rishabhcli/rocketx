"""Chain A on fixture F1 (research/10 §6 step 3): one approved and one rejected patch.

flight failure -> spawner (fe:flight, P1) -> engineer.flight over the real twin library -> router (patches) ->
qualification gates (simulated here: S2's pipeline and S1's daemon own them) -> router housekeeping -> spawner
(rv:patch) -> reviewer reproduces on fresh seeds -> router computes the decision. The rejected patch starts fix
round 2, which continues the engineer's conversation with one findings turn.
"""
import json

from sqlalchemy import text

import agents_canned as canned
from agents_fixtures import make_engine, set_tick, tasks
from ground_segment.agents import tools
from ground_segment.agents.gateway import Gateway
from ground_segment.agents.router import Router
from ground_segment.agents.spawner import Spawner
from ground_segment.agents.worker import Worker
from ground_segment.common import db
from ground_segment.twin import api
from ground_segment.twin.params import DEFAULT_ASCENT_PARAMS, program_hash, render_source
from tools import prompt_release as rel

SRC = render_source(DEFAULT_ASCENT_PARAMS)
BASE = program_hash(SRC)
PORT = "earth_cape_canaveral"
ENV = {"destination_node": "leo_return", "payload_mass_t_max": 13.5, "spaceport_id": PORT,
       "launch_azimuth_deg": 45.0, "blueprint_id": "bp_starter_lifter_mk1"}
RUN = {"payload_mass_t": 13.5, "destination_node": "leo_return", "spaceport_id": PORT, "launch_azimuth_deg": 45.0,
       "wind_shear_ms": None}
PATCH_A = {**DEFAULT_ASCENT_PARAMS, "q_bucket_frac": 0.62, "q_bucket_throttle": 0.60}
PATCH_B = {**DEFAULT_ASCENT_PARAMS, "q_bucket_frac": 0.66, "q_bucket_throttle": 0.62}
BAD_FINDING = "Expected effect claims a lower peak Q, but peak Q is unchanged on seed 0."


def engineer_script(flight_id):
    new = PATCH_A if flight_id == "flt-0007" else PATCH_B
    st = {}

    def red(kw):
        return canned.tool_use(f"m_{flight_id}_1", [("twin_run", {"program_hash": BASE, "params": dict(DEFAULT_ASCENT_PARAMS),
                                                                   "seeds": [0], **RUN})])

    def green(kw):
        st["red"] = canned.tool_results(kw)[0]
        return canned.tool_use(f"m_{flight_id}_2", [("twin_run", {"program_hash": BASE, "params": new,
                                                                   "seeds": list(range(11)), **RUN})])

    def answer(kw):
        g = canned.tool_results(kw)[0]
        s = g["summary"]
        return canned.end_turn(f"m_{flight_id}_3", {
            "status": "done", "concerns": [], "needs_context": [], "blocked_reason": "", "base_program_hash": BASE,
            "params": new, "hypothesis": f"The Max-Q bucket starts too late for 13.5 t ({flight_id}).",
            "expected_effect": f"Green run passes {s['seeds_passed']}/{s['seeds_run']} seeds, peak Q {s['peak_q_pa']:.0f} Pa.",
            "red_run_id": st["red"]["run_id"], "green_run_id": g["run_id"], "green_claims": s, "lessons": [],
            "justification": "An earlier throttle bucket; the green run passes every seed.",
            "cited_refs": [f"flight:{flight_id}", f"twin:{st['red']['run_id']}", f"twin:{g['run_id']}"]})
    return [red, green, answer]


def reviewer_script(patch_id, params, approve):
    new_hash = program_hash(render_source(params, SRC))

    def run(kw):
        return canned.tool_use(f"m_{patch_id}_r1", [("twin_run", {"program_hash": new_hash, "params": params,
                                                                   "seeds": [0, 11, 12, 13, 14], **RUN})])

    def answer(kw):
        r = canned.tool_results(kw)[0]
        findings = [] if approve else [{"severity": "important", "claim": BAD_FINDING, "ref": f"twin:{r['run_id']}"}]
        return canned.end_turn(f"m_{patch_id}_r2", {
            "status": "done", "concerns": [], "needs_context": [], "blocked_reason": "", "subject_kind": "patch",
            "subject_id": patch_id, "rules_verdict": "pass", "evidence_verdict": "pass" if approve else "fail",
            "findings": findings, "cannot_verify": [], "reproduced": True, "reproduction_run_id": r["run_id"],
            "justification": "In bounds; my own 5-seed run passes." if approve else "The claimed peak-Q drop is not there."})
    return [run, answer]


def pipeline_sweep_ok(c, patch_id, n):
    """What S2's pipeline and S1's daemon do between the patch and the review (research/13 §7.1)."""
    params = json.loads(c.execute(text("SELECT params_json FROM patches WHERE patch_id = :p"), {"p": patch_id}).scalar())
    src = render_source(params, SRC)
    h = program_hash(src)
    c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                      parent_hash, patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', :name, :s, :p, :e,
                      :base, :ref, 'qualifying', :ms)"""),
              {"h": h, "name": f"patch {patch_id}", "s": src, "p": db.dumps_json(params), "e": json.dumps(ENV),
               "base": BASE, "ref": patch_id, "ms": 100 + n})
    for i, gate in enumerate(("G0", "G1", "G2")):
        c.execute(text("""INSERT INTO qual_results (qual_id, program_hash, gate, mode, passed, status, metrics_json,
                          created_tick, created_ms) VALUES (:q, :h, :g, 'flight', 1, 'done', '{}', 950, :ms)"""),
                  {"q": f"Q-{10 * n + i}", "h": h, "g": gate, "ms": 100 + i})
    c.execute(text("""INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json,
                      created_ms, updated_ms) VALUES (:m, 'qualify_program', :s, 'SWEEP_OK', 950, '{}', :ms, :ms)"""),
              {"m": f"QP-{n}", "s": f"program:{h}", "ms": 100 + n})
    return h


def test_chain_a_one_approved_and_one_rejected_patch(tmp_path):
    eng = make_engine(tmp_path)
    api.register_spaceport(PORT, lat_deg=28.5, elevation_m=0.0, min_azimuth_deg=35.0, max_azimuth_deg=120.0)
    with eng.begin() as c:
        rel.sync_from_repo(c, company="Apoapsis Inc.")
        rel.activate(c, "engineer.flight", "v1")
        rel.activate(c, "reviewer", "v2")
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                          patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', 'ascent v1', :s, :p, :e,
                          'human:1', 'released', 1)"""),
                  {"h": BASE, "s": SRC, "p": db.dumps_json(DEFAULT_ASCENT_PARAMS), "e": json.dumps(ENV)})
        set_tick(c, 950)
        c.execute(text("""INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, peak_q_pa,
                          payload_json) VALUES ('flt-0007', 940, 'asm_starter_lifter_1', 'ascent', 'rud',
                          'RUD at T+71.5s, dynamic pressure 55.2 kPa exceeded max_q_limit 54.0 kPa', 55200, '{}')"""))
    seen = {}

    def round2(kw):
        seen["messages"] = kw["messages"]
        return canned.end_turn("m_r2", {
            "status": "blocked", "concerns": [], "needs_context": [], "blocked_reason": "Needs a source change.",
            "base_program_hash": BASE, "params": dict(DEFAULT_ASCENT_PARAMS), "hypothesis": "", "expected_effect": "",
            "red_run_id": "TR-0", "green_run_id": "TR-0",
            "green_claims": {"seeds_run": 0, "seeds_passed": 0, "peak_q_pa": 0, "periapsis_m": 0, "apoapsis_m": 0},
            "lessons": [], "justification": "", "cited_refs": []})

    client, _ = canned.fake_client(*engineer_script("flt-0007"), *reviewer_script("P-1", PATCH_A, True),
                                   *engineer_script("flt-0008"), *reviewer_script("P-2", PATCH_B, False), round2)
    sp = Spawner()
    router = Router(sp)
    w = Worker(eng, Gateway(eng, client), sp, router, worker_id="w-chain",
               toolsets=lambda pid, task: tools.toolset_for(eng, pid, task))

    # --- patch A: approved
    with eng.begin() as c:
        sp.run_rules(c)
    assert w.run_once() is not None
    with eng.begin() as c:
        p1 = c.execute(text("SELECT * FROM patches WHERE patch_id = 'P-1'")).one()
        assert p1.status == "proposed" and p1.base_program_hash == BASE and json.loads(p1.params_json) == PATCH_A
        new_a = pipeline_sweep_ok(c, "P-1", 1)
        router.housekeeping_5s(c, tick=950)
        sp.run_rules(c)
        assert c.execute(text("SELECT new_program_hash, status FROM patches WHERE patch_id = 'P-1'")).one() == (
            new_a, "in_review")
        rv = [t for t in tasks(c) if t["dedupe_key"] == "rv:patch:P-1:1"]
        assert rv and rv[0]["priority"] == 1
    w.run_once()
    with eng.connect() as c:
        r1 = c.execute(text("SELECT * FROM reviews WHERE subject_id = 'P-1'")).one()
        assert (r1.decision, r1.reproduced, r1.reproduced_verified) == ("approve", 1, 1)
        assert c.execute(text("SELECT status FROM patches WHERE patch_id = 'P-1'")).scalar() == "approved"

    # --- patch B: rejected, then fix round 2 continues the conversation
    with eng.begin() as c:
        c.execute(text("""INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, payload_json)
                          VALUES ('flt-0008', 945, 'asm_starter_lifter_2', 'ascent', 'rud', 'max-q', '{}')"""))
        sp.run_rules(c)
    w.run_once()
    with eng.begin() as c:
        pipeline_sweep_ok(c, "P-2", 2)
        router.housekeeping_5s(c, tick=950)
        sp.run_rules(c)
    w.run_once()
    with eng.connect() as c:
        r2 = c.execute(text("SELECT * FROM reviews WHERE subject_id = 'P-2'")).one()
        assert (r2.decision, r2.evidence_verdict, r2.reproduced_verified) == ("reject", "fail", 1)
        assert c.execute(text("SELECT status FROM patches WHERE patch_id = 'P-2'")).scalar() == "rejected"
        eng_b = c.execute(text("SELECT task_id, transcript_json FROM agent_tasks "
                               "WHERE dedupe_key = 'fe:flight:flt-0008'")).one()
        child = c.execute(text("SELECT * FROM agent_tasks WHERE dedupe_key = 'fe:flight:flt-0008:r2'")).one()
    assert (child.parent_task_id, child.fix_round, child.status, child.priority) == (eng_b.task_id, 2, "queued", 1)
    inputs = json.loads(child.brief_json)["inputs"]
    assert inputs["program_hash"] == BASE and BAD_FINDING in inputs["findings"]

    assert w.run_once() == child.task_id
    parent = json.loads(eng_b.transcript_json)
    msgs = seen["messages"]
    assert msgs[:len(parent)] == parent and parent[1]["content"][0]["type"] == "thinking"
    last = msgs[-1]["content"][0]["text"]
    assert last.startswith('<findings round="1">') and BAD_FINDING in last
    assert last.endswith("Produce a new ParamPatch that addresses these findings.")
    with eng.connect() as c:
        assert c.execute(text("SELECT status FROM agent_tasks WHERE task_id = :t"), {"t": child.task_id}).scalar() == "blocked"
