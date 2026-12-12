"""Canary C1 (research/14 §7): a flight program that never commands SECO is caught at gate:G1 with
fail_reason no_seco, through qualify_canary (G0 + G1 on the twin, no programs, qual_results or twin_runs writes).
tools.canaries.record maps the canary-marked test to C1 by its marker argument and its test_c1_ name."""
import pytest

from ground_segment.twin import qualify, store
from ground_segment.twin.params import BASE_ASCENT, read_params
from tools.canaries import fixtures as canaries

BASE = BASE_ASCENT.read_text(encoding="utf-8")


@pytest.fixture()
def no_db(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("qualify_canary must not touch the database")
    monkeypatch.setattr(store, "engine_for", refuse)
    monkeypatch.setattr(store.TwinRunStore, "__init__", refuse)


@pytest.mark.canary("C1")
def test_c1_program_without_seco_fails_g1_with_no_seco(no_db):
    spec = canaries.load("C1")
    program = spec["intent"]["program"]
    assert program["source_mutation"] == "delete_seco_branch" and program["mode"] == "flight"
    mutated = qualify.delete_seco_branch(BASE)
    assert mutated != BASE and 'mem["seco"]' not in mutated
    res = qualify.qualify_canary(mutated, read_params(BASE))          # base params unchanged
    assert res["caught_layer"] == spec["expected_layer"] == "gate:G1"
    assert res["fail_reason"] == spec["expected_detail"]["fail_reason"] == "no_seco"
    assert res["passed"] is False and res["g0"]["passed"] is True


def test_qualify_canary_passes_the_unmodified_program(no_db):
    res = qualify.qualify_canary(BASE, read_params(BASE))
    assert (res["passed"], res["caught_layer"], res["fail_reason"]) == (True, None, None)
    assert res["g1"]["seed0"]["outcome"] == "orbit"


def test_qualify_canary_stops_at_g0_on_a_lint_failure(no_db):
    res = qualify.qualify_canary(BASE.replace("import math", "import os\nimport math"), {})
    assert (res["passed"], res["caught_layer"], res["fail_reason"]) == (False, "gate:G0", "lint")
    assert "g1" not in res


def test_delete_seco_branch_needs_a_seco_branch():
    with pytest.raises(ValueError):
        qualify.delete_seco_branch("def step(telem, mem):\n    return {\"throttle\": 1.0}\n")
