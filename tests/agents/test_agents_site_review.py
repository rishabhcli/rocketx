"""Site programs in Tier 1 have no site twin, so no review can reproduce them; research/13 §7.1 makes their autonomy-
stand runs (after REVIEW_OK) the ground-truth gate. A clean review of a site program approves without a reproduction
(live: QP-2 could never pass G2R). Flight programs still need a code-verified reproduction."""
import pytest
from sqlalchemy import text

from agents_fixtures import T0_MS
from ground_segment.agents.gateway import GatewayResult
from ground_segment.agents.router import Router
from test_agents_router_engineering import world  # noqa: F401  (fixture)

SITE = "sha256:" + "5" * 64
FLIGHT = "sha256:" + "6" * 64


def _review(w, subject, mode, **kw):
    eng, sp = w["eng"], w["sp"]
    with eng.begin() as c:
        c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json,
                          patch_ref, status, created_ms) VALUES (:h, :m, :ph, 'p', 'x', '{}', '{}', 'human:9',
                          'qualifying', 3)"""), {"h": subject, "m": mode, "ph": "site" if mode == "site" else "ascent"})
        rv = sp.request(c, "reviewer", f"rv:program:{subject}:1", {"subject_kind": "program", "subject_id": subject},
                        1, tick=950)
        task = dict(c.execute(text("SELECT * FROM agent_tasks WHERE task_id = :t"), {"t": rv}).one()._mapping)
    out = {"status": "done", "concerns": [], "needs_context": [], "blocked_reason": "", "subject_kind": "program",
           "subject_id": subject, "rules_verdict": "pass", "evidence_verdict": "pass", "findings": [],
           "cannot_verify": ["scenario behaviour: no site twin; the autonomy stands are the gate"], "reproduced": False,
           "reproduction_run_id": "", "justification": "j"}
    out.update(kw)
    with eng.begin() as c:
        Router(sp).handle(c, task, GatewayResult(status="ok", output=out), tick=950, at_ms=T0_MS + 5)
        return c.execute(text("SELECT decision FROM reviews WHERE subject_id = :s"), {"s": subject}).scalar()


def test_a_clean_site_program_review_approves_without_reproduction(world):
    assert _review(world, SITE, "site") == "approve"


@pytest.mark.parametrize("kw", [{"evidence_verdict": "fail"}, {"rules_verdict": "fail"},
                                {"findings": [{"severity": "important", "claim": "Heater never commanded.", "ref": ""}]}])
def test_a_site_program_review_still_rejects_on_findings(world, kw):
    assert _review(world, SITE, "site", **kw) == "reject"


def test_a_flight_program_review_still_needs_a_reproduction(world):
    assert _review(world, FLIGHT, "flight") == "reject"
