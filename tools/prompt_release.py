"""Prompt release and change control (research/14 §10). A human runs it; agents have no path here.

  python -m tools.prompt_release --build                         regenerate prompts/<id>.md + .schema.json
  python -m tools.prompt_release <prompt_id> <version>            insert inactive, print the diff
  python -m tools.prompt_release --activate <prompt_id> <version> exactly one active version per prompt_id
  python -m tools.prompt_release --sync-from-repo --activate-pinned   after every deploy (Azure: az containerapp exec)

<COMPANY> is filled from --company or COMPANY_NAME at release time. The DB comes from --db-url or DB_URL;
this command never creates tables (the supervisor bootstraps the DB). Before --activate, the standing
cache check (research/14 §1.1.1, tests/agents/test_cache_standing.py, marked live) must pass.
"""
from __future__ import annotations

import argparse
import difflib
import os
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.agents import prompt_assembly as pa
from ground_segment.common import config, db


class ReleaseError(Exception):
    pass


def _company(company: str | None) -> str:
    name = company or os.environ.get("COMPANY_NAME")
    if not name:
        raise ReleaseError("no company name: pass --company or set COMPANY_NAME (it fills <COMPANY> in the cards)")
    return name


def release(conn: Connection, prompt_id: str, version: str, *, company: str | None = None,
            prompts_dir: Path = pa.PROMPTS_DIR, at_ms: int | None = None) -> tuple[bool, str]:
    """Insert (prompt_id, version) with active = 0. Returns (inserted, diff from the active or newest version)."""
    p = pa.load(prompt_id, prompts_dir)
    if p.version != version:
        raise ReleaseError(f"prompts/{prompt_id}.md is version {p.version}, not {version}")
    system_text = pa.fill_company(p.system_text, _company(company))
    sha = pa.sha256_of(system_text, p.schema)
    existing = conn.execute(text("SELECT sha256 FROM prompts WHERE prompt_id = :p AND version = :v"),
                            {"p": prompt_id, "v": version}).first()
    if existing is not None:
        if existing.sha256 != sha:
            raise ReleaseError(f"{prompt_id} {version} is already released with different text: "
                               "a change needs a new version (and a docs/CHANGES.md line)")
        return False, ""
    base = conn.execute(text("SELECT version, system_text FROM prompts WHERE prompt_id = :p "
                             "ORDER BY active DESC, created_ms DESC LIMIT 1"), {"p": prompt_id}).first()
    if base is None:
        diff = f"(first release of {prompt_id})"
    else:
        diff = "".join(difflib.unified_diff(base.system_text.splitlines(keepends=True),
                                            system_text.splitlines(keepends=True),
                                            fromfile=f"{prompt_id} {base.version}", tofile=f"{prompt_id} {version}"))
    conn.execute(text("""INSERT INTO prompts (prompt_id, version, active, model, effort, system_text, schema_json,
                         sha256, created_ms)
                         VALUES (:p, :v, 0, :m, :e, :s, :sj, :sha, :ms)"""),
                 {"p": prompt_id, "v": version, "m": p.model, "e": p.effort, "s": system_text,
                  "sj": pa.schema_json(p.schema), "sha": sha, "ms": db.now_ms() if at_ms is None else at_ms})
    return True, diff


def activate(conn: Connection, prompt_id: str, version: str) -> None:
    """One statement, so exactly one version of prompt_id is active afterwards."""
    if conn.execute(text("SELECT 1 FROM prompts WHERE prompt_id = :p AND version = :v"),
                    {"p": prompt_id, "v": version}).first() is None:
        raise ReleaseError(f"{prompt_id} {version} is not released")
    conn.execute(text("UPDATE prompts SET active = CASE WHEN version = :v THEN 1 ELSE 0 END WHERE prompt_id = :p"),
                 {"p": prompt_id, "v": version})


def sync_from_repo(conn: Connection, *, company: str | None = None,
                   prompts_dir: Path = pa.PROMPTS_DIR) -> list[tuple[str, str]]:
    """Insert every prompts/<id>.md version missing from the DB (active = 0)."""
    inserted = []
    for prompt_id in pa.repo_prompt_ids(prompts_dir):
        version = pa.load(prompt_id, prompts_dir).version
        if conn.execute(text("SELECT 1 FROM prompts WHERE prompt_id = :p AND version = :v"),
                        {"p": prompt_id, "v": version}).first() is not None:
            continue  # present already: sync only adds what is missing
        if release(conn, prompt_id, version, company=company, prompts_dir=prompts_dir)[0]:
            inserted.append((prompt_id, version))
    return inserted


def read_pins(prompts_dir: Path = pa.PROMPTS_DIR) -> list[tuple[str, str]]:
    pins = []
    for line in (prompts_dir / "ACTIVE").read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            prompt_id, version = line.split()
            pins.append((prompt_id, version))
    return pins


def activate_pinned(conn: Connection, prompts_dir: Path = pa.PROMPTS_DIR) -> list[tuple[str, str]]:
    pins = read_pins(prompts_dir)
    for prompt_id, version in pins:
        activate(conn, prompt_id, version)
    return pins


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.prompt_release", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prompt_id", nargs="?")
    ap.add_argument("version", nargs="?")
    ap.add_argument("--activate", action="store_true", help="activate <prompt_id> <version>")
    ap.add_argument("--build", action="store_true", help="regenerate prompts/ from research/14 and prompts/refs")
    ap.add_argument("--sync-from-repo", action="store_true")
    ap.add_argument("--activate-pinned", action="store_true")
    ap.add_argument("--company")
    ap.add_argument("--db-url")
    a = ap.parse_args(argv)
    try:
        if a.build:
            for path in pa.write_all():
                print(f"wrote {path.relative_to(pa.ROOT)}")
            if not (a.prompt_id or a.sync_from_repo or a.activate_pinned):
                return 0
        if bool(a.prompt_id) != bool(a.version):
            ap.error("give both <prompt_id> and <version>")
        if not (a.prompt_id or a.sync_from_repo or a.activate_pinned):
            ap.error("nothing to do")
        engine = db.make_engine(a.db_url or config.db_url())
        with engine.begin() as c:
            if a.sync_from_repo:
                for prompt_id, version in sync_from_repo(c, company=a.company):
                    print(f"inserted {prompt_id} {version}")
            if a.prompt_id and a.activate:
                activate(c, a.prompt_id, a.version)
                print(f"activated {a.prompt_id} {a.version}")
            elif a.prompt_id:
                inserted, diff = release(c, a.prompt_id, a.version, company=a.company)
                print(f"inserted {a.prompt_id} {a.version} (inactive)" if inserted
                      else f"{a.prompt_id} {a.version} already released; unchanged")
                if diff:
                    print(diff)
            if a.activate_pinned:
                for prompt_id, version in activate_pinned(c):
                    print(f"activated {prompt_id} {version}")
        return 0
    except ReleaseError as e:
        print(f"prompt_release: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
