"""Router checks for patches and reviews, the fix loop's breaker, and round-3 requests (research/14 §3.3, §3.6, §6)."""
import json

import anthropic
import httpx
import pytest
from sqlalchemy import text

import agents_canned as canned
from agents_fixtures import T0_MS, make_engine, release_prompt, set_tick, tasks
from ground_segment.agents import tools
from ground_segment.agents.gateway import Gateway, GatewayResult
from ground_segment.agents.router import Rejected, Router
from ground_segment.agents.spawner import Spawner
from ground_segment.agents.worker import Worker
from ground_segment.common import db
from ground_segment.twin import api
from ground_segment.twin.params import DEFAULT_ASCENT_PARAMS, program_hash, render_source

SRC = render_source(DEFAULT_ASCENT_PARAMS)
BASE = program_hash(SRC)
RUN = {"payload_mass_t": 13.5, "destination_node": "leo_return", "spaceport_id": "earth_cape_canaveral",
       "launch_azimuth_deg": 45.0, "wind_shear_ms": None}
NEW = {**DEFAULT_ASCENT_PARAMS, "q_bucket_frac": 0.62, "q_bucket_throttle": 0.60}


@pytest.fixture
def world(tmp_path):
    eng = make_engine(tmp_path)
    api.register_spaceport("earth_cape_canaveral", lat_deg=28.5, elevation_m=0.0, min_azimuth_deg=35.0,
                           max_azimuth_deg=120.0)
    sp = Spawner()
    with eng.begin() as c:
        for p in ("engineer.flight", "reviewer", "strategist.ruling"):
            release_prompt(c, p)
        set_tick(c, 950)
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                          patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', 'b', :s, :p, '{}', 'human:1',
                          'released', 1)"""), {"h": BASE, "s": SRC, "p": db.dumps_json(DEFAULT_ASCENT_PARAMS)})
        c.execute(text("""INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, payload_json)
                          VALUES ('flt-0007', 940, 'asm-1', 'ascent', 'rud', 'max-q', '{}')"""))
        tid = sp.request(c, "engineer.flight", "fe:flight:flt-0007", {"flight_id": "flt-0007"}, 1, tick=950)
    layer = tools.ToolLayer(eng, task_id=tid, role="engineer")
    red = layer.twin_run({"program_hash": BASE, "params": dict(DEFAULT_ASCENT_PARAMS), "seeds": [0], **RUN})
    green = layer.twin_run({"program_hash": BASE, "params": NEW, "seeds": list(range(11)), **RUN})
    with eng.connect() as c:
        task = dict(c.execute(text("SELECT * FROM agent_tasks WHERE task_id = :t"), {"t": tid}).one()._mapping)
    return {"eng": eng, "sp": sp, "task": task, "red": red, "green": green}


def patch_out(w, **kw):
    out = {"status": "done", "concerns": [], "needs_context": [], "blocked_reason": "", "base_program_hash": BASE,
           "params": NEW, "hypothesis": "Bucket too late.", "expected_effect": "Passes 11/11.",
           "red_run_id": w["red"]["run_id"], "green_run_id": w["green"]["run_id"], "green_claims": dict(w["green"]["summary"]),
           "lessons": [], "justification": "Earlier bucket.",
           "cited_refs": ["flight:flt-0007", f"twin:{w['red']['run_id']}", f"twin:{w['green']['run_id']}"]}
    out.update(kw)
    return out


def check(w, out, task=True):
    with w["eng"].connect() as c:
        Router(w["sp"]).validate(c, prompt_id="engineer.flight", role="engineer", output=out, digest_text="",
                                 tick=950, task=w["task"] if task else None)


def test_a_valid_patch_passes_every_layer(world):
    check(world, patch_out(world))


def test_claims_more_than_half_a_percent_off_are_rejected(world):
    claims = dict(world["green"]["summary"], peak_q_pa=world["green"]["summary"]["peak_q_pa"] * 1.01)
    with pytest.raises(Rejected) as e:
        check(world, patch_out(world, green_claims=claims))
    assert e.value.layer == "router:claims_check" and e.value.detail["mismatched"] == ["peak_q_pa"]
    ok = dict(world["green"]["summary"], peak_q_pa=world["green"]["summary"]["peak_q_pa"] * 1.004)
    check(world, patch_out(world, green_claims=ok))


def test_a_green_run_under_eleven_seeds_is_rejected(world):
    small = tools.ToolLayer(world["eng"], task_id=world["task"]["task_id"], role="engineer").twin_run(
        {"program_hash": BASE, "params": NEW, "seeds": [0, 1, 2], **RUN})
    with pytest.raises(Rejected) as e:
        check(world, patch_out(world, green_run_id=small["run_id"], green_claims=small["summary"],
                               cited_refs=["flight:flt-0007", f"twin:{small['run_id']}"]))
    assert e.value.layer == "router:claims_check"


def test_runs_from_another_task_are_rejected(world):
    other = dict(world["task"], task_id="AT-other")
    with world["eng"].connect() as c, pytest.raises(Rejected) as e:
        Router().validate(c, prompt_id="engineer.flight", role="engineer", output=patch_out(world), digest_text="",
                          tick=950, task=other)
    assert e.value.layer == "router:ref_check" and "runs_not_made_by_this_task" in e.value.detail


@pytest.mark.parametrize("params,needle", [
    (dict(DEFAULT_ASCENT_PARAMS), "no PARAMS value differs"),
    ({**DEFAULT_ASCENT_PARAMS, "kick_alt": 1300, "kick_pitch": 85.0, "turn_exp": 0.8, "turn_end_alt": 60000,
      "pitch_floor_s1": 17.0}, "at most 4"),
    ({**DEFAULT_ASCENT_PARAMS, "q_bucket_frac": 0.9}, "q_bucket_frac=0.9 outside"),
])
def test_semantic_param_rules(world, params, needle):
    with pytest.raises(Rejected) as e:
        check(world, patch_out(world, params=params))
    assert e.value.layer == "router:semantic" and any(needle in p for p in e.value.detail["problems"])


def _patch_and_review(w, *, round_n=1, finding="Peak Q claim is not supported.", rep_run=None, prior_keys=None):
    """Write a patch from the fixture's task, mark it reviewable, then route one Review of it."""
    eng, sp = w["eng"], w["sp"]
    router = Router(sp)
    with eng.begin() as c:
        if round_n > 1 or prior_keys:
            inputs = {"flight_id": "flt-0007", "prior_finding_keys": prior_keys or []}
            c.execute(text("UPDATE agent_tasks SET fix_round = :n, brief_json = :b WHERE task_id = :t"),
                      {"n": round_n, "b": db.dumps_json({"inputs": inputs}), "t": w["task"]["task_id"]})
            w["task"]["fix_round"], w["task"]["brief_json"] = round_n, db.dumps_json({"inputs": inputs})
        router.handle(c, w["task"], GatewayResult(status="ok", output=patch_out(w)), tick=950, at_ms=T0_MS)
        new_hash = program_hash(render_source(NEW, SRC))
        c.execute(text("UPDATE patches SET new_program_hash = :h, status = 'in_review'"), {"h": new_hash})
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                          patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', 'p', :s, '{}', '{}', 'P-1',
                          'qualifying', 2)"""), {"h": new_hash, "s": render_source(NEW, SRC)})
        rv = sp.request(c, "reviewer", "rv:patch:P-1:1", {"subject_kind": "patch", "subject_id": "P-1"}, 1, tick=950)
        rv_task = dict(c.execute(text("SELECT * FROM agent_tasks WHERE task_id = :t"), {"t": rv}).one()._mapping)
    if rep_run is None:
        rep_run = tools.ToolLayer(eng, task_id=rv, role="reviewer").twin_run(
            {"program_hash": new_hash, "params": NEW, "seeds": [0, 21, 22], **RUN})["run_id"]
    review = {"status": "done", "concerns": [], "needs_context": [], "blocked_reason": "", "subject_kind": "patch",
              "subject_id": "P-1", "rules_verdict": "pass", "evidence_verdict": "pass" if not finding else "fail",
              "findings": [{"severity": "important", "claim": finding, "ref": ""}] if finding else [],
              "cannot_verify": [], "reproduced": True, "reproduction_run_id": rep_run, "justification": "j"}
    with eng.begin() as c:
        router.handle(c, rv_task, GatewayResult(status="ok", output=review), tick=950, at_ms=T0_MS + 1)
        return c.execute(text("SELECT decision, reproduced_verified FROM reviews")).one(), \
            c.execute(text("SELECT status FROM patches WHERE patch_id = 'P-1'")).scalar(), tasks(c), \
            [r[0] for r in c.execute(text("SELECT body_text FROM agent_messages"))]


def test_a_fabricated_reproduction_rejects_with_a_notice(world):
    (decision, verified), status, _, notes = _patch_and_review(world, finding="", rep_run=world["green"]["run_id"])
    assert (decision, verified, status) == ("reject", 0, "rejected")
    assert any("could not verify" in n for n in notes)


def test_a_clean_verified_review_approves(world):
    (decision, verified), status, _, _ = _patch_and_review(world, finding="")
    assert (decision, verified, status) == ("approve", 1, "approved")


def test_round_three_rejection_parks_and_asks_for_a_ruling(world):
    (decision, _), status, ts, _ = _patch_and_review(world, round_n=3)
    keys = {t["dedupe_key"]: t for t in ts}
    assert (decision, status) == ("reject", "parked")
    assert "rule:patch:P-1:1" in keys and keys["rule:patch:P-1:1"]["kind"] == "ruling"
    assert not any(k.endswith(":r4") for k in keys)


def test_the_same_finding_twice_parks_the_patch(world):
    claim = "Peak Q claim is not supported."
    (_, _), status, ts, _ = _patch_and_review(world, finding=claim, prior_keys=[claim.lower()[:80]])
    assert status == "parked" and any(t["dedupe_key"] == "rule:patch:P-1:1" for t in ts)


def test_housekeeping_mirrors_a_gate_failure(world):
    eng = world["eng"]
    router = Router(world["sp"])
    with eng.begin() as c:
        router.handle(c, world["task"], GatewayResult(status="ok", output=patch_out(world)), tick=950, at_ms=T0_MS)
        h = program_hash(render_source(NEW, SRC))
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                          patch_ref, status, created_ms) VALUES (:h, 'flight', 'ascent', 'p', 's', '{}', '{}', 'P-1',
                          'rejected', 2)"""), {"h": h})
        c.execute(text("""INSERT INTO missions (mission_id, workflow, subject_ref, state, state_since_tick, params_json,
                          created_ms, updated_ms) VALUES ('QP-2', 'qualify_program', :s, 'REJECTED', 950, '{}', 1, 1)"""),
                  {"s": f"program:{h}"})
        assert router.housekeeping_5s(c, tick=950) == 1
        assert c.execute(text("SELECT new_program_hash, status FROM patches")).one() == (h, "gate_failed")


def test_round_three_adds_the_effort_message_and_drops_it_on_a_400(world):
    eng = world["eng"]
    with eng.begin() as c:
        tid = world["sp"].request(c, "engineer.flight", "fe:flight:flt-0007:r3", {"flight_id": "flt-0007",
                                  "task": "Fix round 3."}, 1, tick=950, fix_round=3)
    bad = anthropic.BadRequestError("mid-conversation output_config not allowed",
                                    response=httpx.Response(400, request=httpx.Request("POST", "https://x")), body=None)
    client, m = canned.fake_client(bad, canned.end_turn("m_ok", {"status": "blocked"}))
    w = Worker(eng, Gateway(eng, client), world["sp"], Router(world["sp"]), worker_id="w3",
               toolsets=lambda pid, t: tools.toolset_for(eng, pid, t))
    with eng.begin() as c:
        c.execute(text("UPDATE agent_tasks SET status = 'done' WHERE task_id = :t"), {"t": world["task"]["task_id"]})
    assert w.run_once() == tid
    first, second = m.calls[0][1]["messages"], m.calls[1][1]["messages"]
    assert first[-1] == {"role": "system", "content": [], "output_config": {"effort": "xhigh"}}
    assert [x["role"] for x in second] == ["user"] and m.calls[0][1]["output_config"]["effort"] == "high"
