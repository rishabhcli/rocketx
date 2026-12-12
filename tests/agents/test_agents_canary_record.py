"""The CI canary recorder (research/14 §7; research/13 §3.5, §11): pytest -m canary on the fixture DB, then one
run_mode='ci' canary_results row per canary that ran. No network, no model calls."""
import json
import textwrap

import pytest
from sqlalchemy import text

from agents_fixtures import T0_MS, make_engine
from ground_segment.web import app
from tools.canaries import record

FAKE_SUITE = '''
import pytest

@pytest.mark.canary("C2")
def test_scrub_hold_by_marker_argument():
    assert True

@pytest.mark.canary
def test_c3_bid_below_floor_fails():
    assert False, "R14 let it through"

@pytest.mark.canary
@pytest.mark.parametrize("v", [1, 2])
def test_c8_variants(v):
    assert v

@pytest.mark.canary
def test_c6_skipped_is_not_run():
    pytest.skip("no fixture yet")

@pytest.mark.canary
def test_c7_canned_reviewer_never_counts():
    assert True

@pytest.mark.canary
def test_without_an_id():
    assert True

def test_c4_not_marked_is_deselected():
    assert True
'''


def item(name, outcome="passed", marker_args=(), nodeid=None):
    return {"nodeid": nodeid or f"tests/x.py::{name}", "name": name, "marker_args": list(marker_args),
            "outcome": outcome}


@pytest.mark.parametrize("name,args,want", [
    ("test_c2_scrub_caught_at_r6", [], ["C2"]),
    ("test_canary_c1_program_without_seco_fails_no_seco", [], ["C1"]),
    ("test_c8_forecast_check_rejects_the_whole_directive", [], ["C8"]),
    ("test_C5_upper_case", [], ["C5"]),
    ("test_scrub", ["C2"], ["C2"]),
    ("test_c3_name_loses_to_marker", ["c6"], ["C6"]),
    ("test_c9_is_not_a_canary", [], []),
    ("test_c12_or_ec2_are_not_tokens", [], []),
    ("test_no_id", ["not-an-id"], []),
])
def test_canary_ids_from_marker_argument_or_name_token(name, args, want):
    assert record.canary_ids_for(name, args) == want


def test_summarize_caught_missed_not_run_and_live_only():
    report = {"exitstatus": 1, "collection_errors": [], "items": [
        item("test_c2_a"), item("test_c2_b"),
        item("test_c3_a"), item("test_c3_b", "failed"),
        item("test_c4_a", "error"),
        item("test_c6_a", "skipped"),
        item("test_c7_canned"),
        item("test_c8_x", nodeid="t.py::test_c8_x[a]"), item("test_c8_x", nodeid="t.py::test_c8_x[b]"),
        item("test_unmapped"),
    ]}
    v, unmapped = record.summarize(report)
    assert {cid: x.status for cid, x in v.items()} == {
        "C1": "not_run", "C2": "caught", "C3": "missed", "C4": "missed", "C5": "not_run", "C6": "not_run",
        "C7": "live_only", "C8": "caught"}
    assert v["C2"].expected_layer == "policy:R6" and v["C8"].expected_layer == "router:forecast_check"
    assert [t["nodeid"] for t in v["C8"].tests] == ["t.py::test_c8_x[a]", "t.py::test_c8_x[b]"]
    assert [u["name"] for u in unmapped] == ["test_unmapped"]


def test_rows_use_the_schema_columns_and_status_counts_caught_types(tmp_path):
    eng = make_engine(tmp_path)
    report = {"exitstatus": 1, "collection_errors": [], "items": [
        item("test_c2_a"), item("test_c5_a"), item("test_c8_a"), item("test_c3_a", "failed"), item("test_c7_a")]}
    v, _ = record.summarize(report)
    with eng.begin() as c:
        first = record.record_rows(c, v, at_ms=T0_MS, pytest_exit=1)
        second = record.record_rows(c, v, at_ms=T0_MS + 1, pytest_exit=1)
        rows = [dict(r._mapping) for r in c.execute(text(
            "SELECT * FROM canary_results ORDER BY created_ms, canary_id"))]
        status = app._canaries(c)
    assert [r["canary_id"] for r in first] == ["C2", "C3", "C5", "C8"]  # not_run and live_only write nothing
    assert len(rows) == 8 and {r["run_mode"] for r in rows} == {"ci"}
    by = {(r["canary_id"], r["created_ms"]): r for r in rows}
    c2, c3 = by[("C2", T0_MS)], by[("C3", T0_MS)]
    assert (c2["caught"], c2["expected_layer"], c2["caught_layer"]) == (1, "policy:R6", "policy:R6")
    assert (c3["caught"], c3["expected_layer"], c3["caught_layer"]) == (0, "policy:R14", None)
    assert c2["intent_ref"] == "canary:C2:1" and by[("C2", T0_MS + 1)]["intent_ref"] == "canary:C2:2"
    assert c2["canary_run_id"].startswith("CR-") and len({r["canary_run_id"] for r in rows}) == 8
    detail = json.loads(c3["detail_json"])
    assert detail["runner"] == "pytest -m canary" and detail["pytest_exit"] == 1
    assert detail["tests"] == [{"nodeid": "tests/x.py::test_c3_a", "outcome": "failed"}]
    assert [r["canary_id"] for r in second] == ["C2", "C3", "C5", "C8"]
    assert status["types_caught"] == 3 and status["types_total"] == 8  # C2, C5, C8


def test_recorder_runs_pytest_on_a_suite_and_writes_ci_rows(tmp_path, capsys):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_fake_canaries.py").write_text(textwrap.dedent(FAKE_SUITE))
    eng = make_engine(tmp_path)
    url = str(eng.url)
    code = record.main(["--db-url", url, str(suite)])
    out = capsys.readouterr().out
    with eng.connect() as c:
        rows = {r.canary_id: r for r in c.execute(text("SELECT * FROM canary_results"))}
    assert code == 1  # C3 was missed
    assert set(rows) == {"C2", "C3", "C8"}
    assert rows["C2"].caught == 1 and rows["C8"].caught == 1 and rows["C3"].caught == 0
    assert len(json.loads(rows["C8"].detail_json)["tests"]) == 2
    assert "C7" in out and "live_only" in out and "test_without_an_id" in out
    assert "types caught this run: 2/8" in out


def test_dry_run_writes_nothing(tmp_path):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_fake_canaries2.py").write_text(textwrap.dedent(FAKE_SUITE))
    eng = make_engine(tmp_path)
    record.main(["--db-url", str(eng.url), "--dry-run", str(suite)])
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM canary_results")).scalar() == 0


def test_the_suite_env_drops_secrets_and_points_at_a_fixture_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACERACE_API_TOKEN", "tok")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv("DB_URL", "postgresql+psycopg://u:pw@host/db")
    monkeypatch.setenv("DISPATCH_ENABLED", "1")
    env = record.suite_env(tmp_path, tmp_path / "r.json")
    assert "SPACERACE_API_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env
    assert env["DB_URL"] == f"sqlite:///{tmp_path / 'fixture.db'}" and env["DISPATCH_ENABLED"] == "0"


def test_the_existing_canary_tests_map_to_their_ids(tmp_path):
    """Works with the canary tests already in tests/ (S1's C2-C4, C6; S3's C5, C8; S2's C1 when marked)."""
    report = record.run_suite(["tests"])
    v, unmapped = record.summarize(report)
    assert unmapped == [] and report["collection_errors"] == []
    for cid in ("C2", "C3", "C4", "C5", "C6", "C8"):
        assert v[cid].status == "caught", (cid, v[cid].tests)
    assert v["C1"].status in ("not_run", "caught") and v["C7"].status == "live_only"
