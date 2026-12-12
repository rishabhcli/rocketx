"""Assemble the Tier 1 prompt cards (research/14 §2.1) into prompts/<prompt_id>.md + .schema.json.

Sources, so the frozen prefix stays verbatim:
- the role card: the first ```text block under the card's heading in research/14 §3;
- the shared blocks: the ```text blocks of research/14 §2.2-§2.6;
- the role references: prompts/refs/<fragment>.md (tables copied from research/13 and 14);
- the output schema: the block after research/14's `<!-- schema: Name -->` marker.

The generated files keep the <COMPANY> placeholder; tools/prompt_release.py fills it at release time.
Regenerate with `python -m tools.prompt_release --build`; a test fails if the committed files drift.
A text change needs a new version here plus a docs/CHANGES.md line (research/10 §6 step 4).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import cards

ROOT = Path(__file__).resolve().parents[2]
RESEARCH_14 = ROOT / "research" / "14-prompts-and-eval-fixtures.md"
PROMPTS_DIR = ROOT / "prompts"
REFS_DIR = PROMPTS_DIR / "refs"
COMPANY_TOKEN = "<COMPANY>"

SHARED_HEADINGS = {
    "CONSTITUTION": "### 2.2 `CONSTITUTION v1`",
    "OUTPUT_RULES": "### 2.3 `OUTPUT RULES v1`",
    "UNTRUSTED": "### 2.4 `UNTRUSTED TEXT v1`",
    "FINISHING": "### 2.5 `FINISHING WORK`",
    "COMMUNICATING": "### 2.6 `COMMUNICATING CLEARLY`",
}


@dataclass(frozen=True)
class Spec:
    version: str
    heading: str
    schema_name: str
    blocks: tuple[str, ...]   # "CARD", a SHARED_HEADINGS key, or "refs:<fragment>"


SPECS: dict[str, Spec] = {
    "strategist.directive": Spec("v2", "### 3.1 `strategist.directive` v1", "Directive", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "refs:policy_bounds", "refs:lanes", "refs:mission_kinds")),
    "strategist.ruling": Spec("v1", "### 3.2 `strategist.ruling` v1", "Ruling", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "COMMUNICATING")),
    "engineer.flight": Spec("v1", "### 3.3 `engineer.flight` v1", "ParamPatch", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "refs:flight_params", "refs:flight_icd", "FINISHING")),
    "engineer.site": Spec("v1", "### 3.4 `engineer.site` v1", "SitePatch", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "refs:site_params", "FINISHING")),
    "engineer.calibration": Spec("v1", "### 3.5 `engineer.calibration` v1", "CalibrationDiagnosis", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "refs:calibration_tolerances", "refs:calibration_constants",
        "FINISHING")),
    # v2 (2026-12-12): live QP-2 was rejected because no site twin exists; site_review says the autonomy stands are
    # the gate for a site program (research/13 §7.1) and the router no longer needs a reproduction for one.
    "reviewer": Spec("v2", "### 3.6 `reviewer` v1", "Review", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "refs:flight_params", "refs:gate_thresholds", "refs:site_review",
        "refs:calibration_tolerances", "refs:calibration_constants", "refs:policy_bounds", "refs:directive_review",
        "FINISHING", "COMMUNICATING")),
    # v2 (2026-12-12): live Haiku captions ran to three sentences; the format block restates the router's limit.
    "narrator": Spec("v2", "### 3.7 `narrator` v1", "Caption", ("CARD", "refs:narrator_format", "COMMUNICATING")),
    "design_bureau_worker": Spec("v1", "### 4.1 `design_bureau_worker` v1", "CandidateSpec", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "refs:flight_params")),
    "deals_pricer.bid": Spec("v1", "### 4.2 `deals_pricer.bid` v1", "BidVote", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "UNTRUSTED")),
    "deals_pricer.reply": Spec("v1", "### 4.3 `deals_pricer.reply` v1", "DealReply", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "UNTRUSTED")),
    "incident_analyst": Spec("v1", "### 4.4 `incident_analyst` v1", "Postmortem", (
        "CARD", "CONSTITUTION", "OUTPUT_RULES", "FINISHING", "COMMUNICATING")),
}


@dataclass(frozen=True)
class PromptFile:
    prompt_id: str
    version: str
    model: str
    effort: str
    system_text: str
    schema: dict


# ---- extraction from research/14 ------------------------------------------------------------

def fenced_after(text: str, heading: str, lang: str = "text") -> str:
    """The body of the first ```<lang> block after the line starting with `heading`."""
    start = text.index("\n" + heading) + 1
    open_ = f"```{lang}\n"
    j = text.index(open_, start) + len(open_)
    return text[j:text.index("\n```", j)]


def schema(text: str, name: str) -> dict:
    return json.loads(fenced_after(text, f"<!-- schema: {name} -->", "json"))


def instances(text: str, name: str) -> list[dict]:
    marker = f"<!-- instance-of: {name} -->"
    out, pos = [], 0
    while (i := text.find(marker, pos)) != -1:
        out.append(json.loads(fenced_after(text[i - 1:], marker, "json")))
        pos = i + len(marker)
    return out


def assemble(prompt_id: str, research: str | None = None, refs_dir: Path = REFS_DIR) -> tuple[str, dict]:
    spec = SPECS[prompt_id]
    research = RESEARCH_14.read_text() if research is None else research
    parts = []
    for block in spec.blocks:
        if block == "CARD":
            parts.append(fenced_after(research, spec.heading))
        elif block.startswith("refs:"):
            parts.append((refs_dir / f"{block[5:]}.md").read_text().strip())
        else:
            parts.append(fenced_after(research, SHARED_HEADINGS[block]))
    return "\n\n".join(p.strip() for p in parts), schema(research, spec.schema_name)


# ---- the files in prompts/ ------------------------------------------------------------------

def render_md(prompt_id: str, system_text: str) -> str:
    spec, card = SPECS[prompt_id], cards.card(prompt_id)
    return ("---\n"
            f"prompt_id: {prompt_id}\n"
            f"version: {spec.version}\n"
            f"model: {card.model}\n"
            f"effort: {card.effort}\n"
            f"schema: {prompt_id}.schema.json\n"
            "generated: python -m tools.prompt_release --build (edit research/14 or prompts/refs, not this file)\n"
            "---\n"
            f"{system_text}\n")


def build_all(research: str | None = None, prompts_dir: Path = PROMPTS_DIR) -> dict[Path, str]:
    research = RESEARCH_14.read_text() if research is None else research
    out: dict[Path, str] = {}
    for prompt_id in SPECS:
        system_text, sch = assemble(prompt_id, research, prompts_dir / "refs")
        out[prompts_dir / f"{prompt_id}.md"] = render_md(prompt_id, system_text)
        out[prompts_dir / f"{prompt_id}.schema.json"] = json.dumps(sch, indent=2, ensure_ascii=False) + "\n"
    # research/14 §5.2: the strict tool definitions, verbatim, so the runtime never reads research/
    tools = json.loads(fenced_after(research, "<!-- tools -->", "json"))
    out[prompts_dir / "tools.json"] = json.dumps(tools, indent=2, ensure_ascii=False) + "\n"
    return out


def write_all(prompts_dir: Path = PROMPTS_DIR) -> list[Path]:
    built = build_all(prompts_dir=prompts_dir)
    for path, content in built.items():
        path.write_text(content)
    return sorted(built)


_FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)


def load(prompt_id: str, prompts_dir: Path = PROMPTS_DIR) -> PromptFile:
    raw = (prompts_dir / f"{prompt_id}.md").read_text()
    m = _FRONT.match(raw)
    if not m:
        raise ValueError(f"prompts/{prompt_id}.md has no front matter")
    meta = dict(line.split(": ", 1) for line in m.group(1).splitlines())
    body = raw[m.end():]
    body = body[:-1] if body.endswith("\n") else body
    sch = json.loads((prompts_dir / meta["schema"]).read_text())
    return PromptFile(meta["prompt_id"], meta["version"], meta["model"], meta["effort"], body, sch)


def repo_prompt_ids(prompts_dir: Path = PROMPTS_DIR) -> list[str]:
    return sorted(p.name[:-3] for p in prompts_dir.glob("*.md"))


# ---- release-time helpers -------------------------------------------------------------------

def fill_company(system_text: str, company: str) -> str:
    return system_text.replace(COMPANY_TOKEN, company)


def schema_json(sch: dict) -> str:
    """Compact, in authored key order: property order shapes the generated JSON, so never sort it."""
    return json.dumps(sch, separators=(",", ":"), ensure_ascii=False)


def sha256_of(system_text: str, sch: dict) -> str:
    return hashlib.sha256((system_text + "\n" + schema_json(sch)).encode()).hexdigest()
