"""Engineer, calibration and reviewer digests (research/14 §3.3, §3.5, §3.6; §1.5 never the author's concerns)."""
import json

from sqlalchemy import text

from agents_fixtures import T0_MS, make_engine, release_prompt, set_tick, tasks
from ground_segment.agents import digest
from ground_segment.agents.spawner import Spawner
from ground_segment.common import db

ENV = {"destination_node": "leo_return", "payload_mass_t_max": 13.5, "spaceport_id": "earth_cape_canaveral",
       "launch_azimuth_deg": 45, "blueprint_id": "bp_starter_lifter_mk1"}


def seed_world(c):
    """JSON literals go through binds: text() would read ':0.72' as a bind parameter."""
    set_tick(c, 950)
    c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                      patch_ref, status, created_ms) VALUES ('sha256:base', 'flight', 'ascent', 'ascent v1', 'src',
                      :p, :e, 'human:1', 'released', 1)"""),
              {"p": json.dumps({"q_bucket_frac": 0.72}), "e": json.dumps(ENV)})
    c.execute(text("""INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, peak_q_pa,
                      flight_time_s, payload_json) VALUES ('flt-0007', 940, 'asm-1', 'ascent', 'rud',
                      'RUD at T+71.5s, dynamic pressure 55.2 kPa', 55200, 71.5, '{}')"""))
    c.execute(text("""INSERT INTO qual_results (qual_id, program_hash, gate, mode, passed, status, metrics_json,
                      created_tick, created_ms) VALUES ('Q-2', 'sha256:base', 'G2', 'flight', 1, 'done', :m, 900, 5)"""),
              {"m": json.dumps({"seeds_passed": 50})})
    c.execute(text("""INSERT INTO patches (patch_id, task_id, base_program_hash, params_json, hypothesis, expected_effect,
                      red_run_id, green_run_id, green_claims_json, fix_round, status, created_ms) VALUES
                      ('P-1', 'AT-old', 'sha256:base', :p, 'Old idea.', 'x', 'TR-1', 'TR-2', '{}', 1, 'rejected', 2)"""),
              {"p": json.dumps({"q_bucket_frac": 0.60})})


def test_engineer_flight_digest(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        release_prompt(c, "engineer.flight")
        seed_world(c)
        Spawner().run_rules(c, at_ms=T0_MS)
        t = [x for x in tasks(c) if x["dedupe_key"] == "fe:flight:flt-0007"][0]
        txt = digest.build(c, t, tick=950, epoch=1, at_ms=T0_MS)
    for s in ("## failure (D-F1a)", "## program under repair (D-F2)", "## gate history (D-F3)",
              "## earlier patches on this program (D-F4)", "## calibration in force (D-F5)", "## lessons (D-L1)"):
        assert s in txt
    assert "flight:flt-0007 tick 940 phase ascent outcome rud" in txt and "peak_q_pa 55200" in txt
    assert "sha256:base" in txt and "newest released flight program" in txt and '"payload_mass_t_max": 13.5' in txt
    assert "qual:Q-2 G2 passed 1" in txt and "P-1 rejected" in txt and "Old idea." in txt
    assert "none: the twin runs on its default constants" in txt


def test_findings_appear_on_later_rounds(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        release_prompt(c, "engineer.flight")
        seed_world(c)
        Spawner().request(c, "engineer.flight", "fe:flight:flt-0007:r2",
                          {"program_hash": "sha256:base", "flight_id": "flt-0007", "evidence": ["flight:flt-0007"],
                           "findings": "[important] Periapsis 148 km on seed 3 is below 150 km (twin:TR-9).",
                           "task": "Fix round 2."}, tick=950, fix_round=2)
        txt = digest.build(c, tasks(c)[0], tick=950, epoch=1, at_ms=T0_MS)
    assert '<findings round="1">' in txt and "Periapsis 148 km" in txt


def test_calibration_digest(tmp_path):
    eng = make_engine(tmp_path)
    diff = {"violations": ["seco_t: |3.0| s > 2.0 s", "max_q_limit_pa: twin 52000 != stand 54000"],
            "verdict": "out_of_tolerance"}
    with eng.begin() as c:
        release_prompt(c, "engineer.calibration")
        set_tick(c, 950)
        c.execute(text("""INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json,
                          constants_json, verdict, created_ms) VALUES ('CAL-1', 'qual:Q-3', 'TR-12', :d, :k,
                          'out_of_tolerance', 1)"""),
                  {"d": json.dumps(diff), "k": json.dumps({"max_q_limit_pa": 52000})})
        Spawner().run_rules(c, at_ms=T0_MS)
        txt = digest.build(c, tasks(c)[0], tick=950, epoch=1, at_ms=T0_MS)
    assert "## calibration (CAL-1)" in txt and "qual:Q-3" in txt and "twin:TR-12" in txt
    assert "max_q_limit_pa: twin 52000 != stand 54000" in txt and '"max_q_limit_pa": 52000' in txt


def test_reviewer_patch_digest_shows_claims_but_never_the_authors_concerns(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        release_prompt(c, "reviewer")
        seed_world(c)
        author = {"concerns": ["SECRET-AUTHOR-DOUBT"], "cited_refs": ["flight:flt-0007", "twin:TR-14", "twin:TR-15"]}
        c.execute(text("""INSERT INTO agent_tasks (task_id, role, mode, kind, priority, dedupe_key, brief_json, prompt_id,
                          prompt_version, model, effort, built_at_tick, status, result_json, transcript_json, created_ms)
                          VALUES ('AT-eng', 'engineer', 'flight', 'param_patch', 1, 'fe:flight:flt-0007', :b,
                          'engineer.flight', 'v1', 'claude-fable-5-2', 'high', 945, 'done', :r, :tr, 1)"""),
                  {"b": db.dumps_json({"inputs": {"evidence": ["flight:flt-0007"]}}), "r": json.dumps(author),
                   "tr": json.dumps([{"role": "assistant", "content": "SECRET-TRANSCRIPT"}])})
        c.execute(text("""INSERT INTO patches (patch_id, task_id, base_program_hash, new_program_hash, params_json,
                          hypothesis, expected_effect, red_run_id, green_run_id, green_claims_json, fix_round, status,
                          created_ms) VALUES ('P-9', 'AT-eng', 'sha256:base', 'sha256:new', :p,
                          'Bucket starts too late.', 'Peak Q 44.1 kPa on seed 0.', 'TR-14', 'TR-15', :g, 1,
                          'in_review', 3)"""),
                  {"p": json.dumps({"q_bucket_frac": 0.62}), "g": json.dumps({"seeds_passed": 11, "seeds_run": 11})})
        for rid in ("TR-14", "TR-15"):
            c.execute(text("""INSERT INTO twin_runs (run_id, kind, program_hash, params_json, seeds_json, passed,
                              pass_count, run_count, summary_json, requested_by_task, created_ms) VALUES
                              (:r, 'flight_sweep', 'sha256:x', '{}', '[0,1]', 1, 2, 2, :s, 'AT-eng', 1)"""),
                      {"r": rid, "s": json.dumps({"summary": {"seeds_run": 2}, "seeds": [{"seed": 0}, {"seed": 1}]})})
        c.execute(text("""INSERT INTO qual_results (qual_id, program_hash, gate, mode, passed, status, metrics_json,
                          created_tick, created_ms) VALUES ('Q-20', 'sha256:new', 'G2', 'flight', 1, 'done', '{}', 949, 9)"""))
        Spawner().request(c, "reviewer", "rv:patch:P-9:1", {"subject_kind": "patch", "subject_id": "P-9",
                                                             "task": "Review patch P-9."}, tick=950)
        txt = digest.build(c, [t for t in tasks(c) if t["role"] == "reviewer"][0], tick=950, epoch=1, at_ms=T0_MS)
    assert "SECRET-AUTHOR-DOUBT" not in txt and "SECRET-TRANSCRIPT" not in txt
    for s in ("## subject patch (D-R1)", "## base params and the change (D-R2)", "## compiled gates on the new hash (D-R3)",
              "## cited twin runs (D-R4)", "## launch envelope"):
        assert s in txt
    assert "Bucket starts too late." in txt and "Peak Q 44.1 kPa on seed 0." in txt
    assert "q_bucket_frac 0.72 -> 0.62" in txt and "qual:Q-20 G2 passed 1" in txt
    assert "twin:TR-15" in txt and "seeds [0, 1]" in txt and "flight:flt-0007" in txt
