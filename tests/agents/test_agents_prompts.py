"""Prompt assembly and release (research/14 §1.4, §2.1, §10; research/10 §6 step 1)."""
import json
import shutil

import jsonschema
import pytest
from sqlalchemy import text

from agents_fixtures import make_engine
from ground_segment.agents import cards, prompt_assembly as pa
from tools import prompt_release as rel

ALL_CARDS = tuple(pa.SPECS)
V1 = ("strategist.directive", "engineer.flight", "engineer.calibration", "reviewer", "narrator")
UNSUPPORTED = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength",
               "maxItems", "oneOf", "not", "$ref", "uniqueItems"}


def test_committed_prompt_files_match_a_fresh_build():
    built = pa.build_all()
    assert set(p.name for p in built) == {f"{i}{ext}" for i in ALL_CARDS for ext in (".md", ".schema.json")} | {"tools.json"}
    for path, content in built.items():
        assert path.read_text() == content, f"{path} is stale: run python -m tools.prompt_release --build"


def _walk(node, where, out):
    if isinstance(node, dict):
        if node.get("type") == "object" or "properties" in node:
            props = node.get("properties", {})
            if node.get("additionalProperties") is not False:
                out.append(f"{where}: additionalProperties must be false")
            if sorted(node.get("required", [])) != sorted(props):
                out.append(f"{where}: required must list every property")
        for k in UNSUPPORTED & set(node):
            out.append(f"{where}: unsupported keyword {k}")
        if node.get("minItems", 0) > 1:
            out.append(f"{where}: minItems above 1")
        for k, v in node.items():
            _walk(v, f"{where}.{k}", out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk(v, f"{where}[{i}]", out)


def _unions(node):
    n = 0
    if isinstance(node, dict):
        if isinstance(node.get("type"), list) or "anyOf" in node:
            n += 1
        n += sum(_unions(v) for v in node.values())
    elif isinstance(node, list):
        n += sum(_unions(v) for v in node)
    return n


@pytest.mark.parametrize("prompt_id", ALL_CARDS)
def test_schemas_follow_the_structured_output_rules(prompt_id):
    schema = pa.load(prompt_id).schema
    problems = []
    _walk(schema, prompt_id, problems)
    assert problems == []
    assert _unions(schema) <= 16


def test_research_examples_validate_against_their_schemas():
    research = pa.RESEARCH_14.read_text()
    for prompt_id in ALL_CARDS:
        name = pa.SPECS[prompt_id].schema_name
        examples = pa.instances(research, name)
        if name in ("Directive", "ParamPatch", "Review"):
            assert examples, name
        for ex in examples:
            jsonschema.validate(ex, pa.load(prompt_id).schema)


def test_assembly_order_per_card():
    s = pa.load("strategist.directive").system_text
    assert s.startswith("You are the Strategist for <COMPANY>")
    assert s.index("# Company constitution") < s.index("# Output") < s.index("# Policy parameters")
    assert "# Finishing work" not in s and "# Communicating clearly" not in s
    e = pa.load("engineer.flight").system_text
    assert e.index("# Output") < e.index("# PARAMS bounds") < e.index("# Flight ICD excerpts") < e.index("# Finishing work")
    c = pa.load("engineer.calibration").system_text
    assert c.index("# Output") < c.index("# Twin-vs-stand calibration tolerances") < c.index("# Finishing work")
    r = pa.load("reviewer").system_text
    assert r.index("# Finishing work") < r.index("# Communicating clearly")
    assert r.rstrip().endswith("as human-readable and clear as possible.")
    n = pa.load("narrator").system_text
    assert "# Company constitution" not in n and "# Output" not in n and "# Communicating clearly" in n


def test_front_matter_matches_the_card_settings():
    for prompt_id in ALL_CARDS:
        p = pa.load(prompt_id)
        c = cards.card(prompt_id)
        assert (p.prompt_id, p.version, p.model, p.effort) == (prompt_id, pa.SPECS[prompt_id].version, c.model, c.effort)


def test_v1_carries_forecast_guard_and_program_subject():
    assert "forecast" in pa.load("strategist.directive").schema["required"]
    assert "released or qualifying program" in pa.load("strategist.directive").system_text
    assert "program" in pa.load("reviewer").schema["properties"]["subject_kind"]["enum"]


def test_active_file_pins_the_current_version_of_each_card():
    assert rel.read_pins(pa.PROMPTS_DIR) == [(i, pa.SPECS[i].version) for i in ALL_CARDS]


# ---- the release command -------------------------------------------------------------------

def _rows(eng):
    with eng.connect() as c:
        return {(r.prompt_id, r.version): r for r in c.execute(text("SELECT * FROM prompts"))}


def test_release_inserts_inactive_with_company_and_sha(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        inserted, _ = rel.release(c, "reviewer", "v2", company="Apoapsis Inc.")
        again, _ = rel.release(c, "reviewer", "v2", company="Apoapsis Inc.")
    row = _rows(eng)[("reviewer", "v2")]
    assert inserted and not again
    assert row.active == 0 and row.model == "claude-fable-5-2" and row.effort == "medium"
    assert "Apoapsis Inc." in row.system_text and "<COMPANY>" not in row.system_text
    assert row.sha256 == pa.sha256_of(row.system_text, json.loads(row.schema_json))
    assert json.loads(row.schema_json) == pa.load("reviewer").schema


def test_release_refuses_a_changed_text_under_the_same_version(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        rel.release(c, "reviewer", "v2", company="A")
        with pytest.raises(rel.ReleaseError):
            rel.release(c, "reviewer", "v2", company="B")


def test_release_needs_a_company_and_the_matching_version(tmp_path, monkeypatch):
    eng = make_engine(tmp_path)
    monkeypatch.delenv("COMPANY_NAME", raising=False)
    with eng.begin() as c:
        with pytest.raises(rel.ReleaseError):
            rel.release(c, "reviewer", "v2", company=None)
        with pytest.raises(rel.ReleaseError):
            rel.release(c, "reviewer", "v9", company="A")


def test_activate_leaves_exactly_one_active_version(tmp_path):
    eng = make_engine(tmp_path)
    src = tmp_path / "prompts"
    shutil.copytree(pa.PROMPTS_DIR, src)
    with eng.begin() as c:
        rel.release(c, "reviewer", "v2", company="A", prompts_dir=src)
        md = (src / "reviewer.md").read_text().replace("version: v2", "version: v3").replace("usual failure", "common failure")
        (src / "reviewer.md").write_text(md)
        inserted, diff = rel.release(c, "reviewer", "v3", company="A", prompts_dir=src)
        assert inserted and "-" in diff and "common failure" in diff
        rel.activate(c, "reviewer", "v2")
        rel.activate(c, "reviewer", "v3")
        with pytest.raises(rel.ReleaseError):
            rel.activate(c, "reviewer", "v9")
    rows = _rows(eng)
    assert (rows[("reviewer", "v2")].active, rows[("reviewer", "v3")].active) == (0, 1)


def test_sync_from_repo_then_activate_pinned(tmp_path):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        pins = [(i, pa.SPECS[i].version) for i in ALL_CARDS]
        assert sorted(rel.sync_from_repo(c, company="A")) == sorted(pins)
        assert rel.sync_from_repo(c, company="A") == []
        assert rel.activate_pinned(c) == pins
    rows = _rows(eng)
    assert all(rows[pin].active == 1 for pin in pins)


def test_cli_sync_and_activate(tmp_path, capsys):
    make_engine(tmp_path)  # the CLI never bootstraps (the supervisor does), so use the fixture's DB file
    url = f"sqlite:///{tmp_path / 't.db'}"
    assert rel.main(["--sync-from-repo", "--activate-pinned", "--company", "A", "--db-url", url]) == 0
    out = capsys.readouterr().out
    assert "inserted strategist.directive v2" in out and "activated narrator v2" in out


def test_narrator_v2_adds_the_caption_format_block():
    n = pa.load("narrator")
    assert n.version == "v2"
    text = n.system_text
    assert text.startswith("You write one caption for the Mission Control screen of <COMPANY>")
    assert text.index("# Caption format") < text.index("# Communicating clearly")
    assert "one sentence, or two at most" in text and "240 characters" in text
