"""The CI canary recorder (research/14 §7; research/13 §3.5): `python -m tools.canaries.record [paths...]`.

Runs `pytest -m canary` (default path: tests/) in a child process on a throwaway fixture DB, with the Space Race
token and the Anthropic key removed from its environment, then inserts one canary_results row per canary that ran,
with run_mode = 'ci', into $DB_URL (or --db-url). It writes only 'ci' rows; the router keeps 'manual' and
'scheduled'. It never creates tables. On Azure:
    az containerapp exec -g $RG -n $APP --command "python -m tools.canaries.record"

Which canary a test proves (the C-id convention):
- an explicit marker argument wins: @pytest.mark.canary("C1");
- otherwise a `c<n>` token in the test function's name: test_c2_scrub_caught_at_r6, test_canary_c1_..._no_seco.
Every parametrized case of a test counts as evidence for its canary.

Per canary: caught = at least one of its tests ran and every one that ran passed (caught_layer = the research/14 §7
expected_layer); missed = one failed or errored (caught = 0, caught_layer NULL: a red alert). A canary with no test
collected, or only skipped ones, is reported as not_run and gets no row: nothing was proven either way. C7 is
live-only (a live Reviewer call through tools/swarm_eval.py); a pytest result never records it.
/status counts canaries.types_caught from these rows (research/13 §11).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import config, db

from . import fixtures

REPO_ROOT = Path(__file__).resolve().parents[2]
CANARY_IDS = tuple(f"C{i}" for i in range(1, 9))
LIVE_ONLY = frozenset({"C7"})
SECRET_ENV = ("SPACERACE_API_TOKEN", "ANTHROPIC_API_KEY", "DURABLE_API_KEY", "AZURE_STORAGE_CONNECTION_STRING")
NAME_TOKEN = re.compile(r"(?:^|_)c([1-8])(?=_|$)", re.IGNORECASE)
MARKER_ID = re.compile(r"^C[1-8]$", re.IGNORECASE)
RUNNER = "pytest -m canary"
SUITE_TIMEOUT_S = 900


class RecordError(Exception):
    pass


@dataclass
class Verdict:
    canary_id: str
    status: str                 # caught | missed | not_run | live_only
    expected_layer: str
    tests: list[dict] = field(default_factory=list)


def canary_ids_for(name: str, marker_args) -> list[str]:
    explicit = sorted({a.upper() for a in marker_args if MARKER_ID.match(a)})
    if explicit:
        return explicit
    return sorted({f"C{n}" for n in NAME_TOKEN.findall(name)})


def suite_env(workdir: Path, report_path: Path) -> dict[str, str]:
    """The child's environment: no secrets, DB_URL on a fixture DB, dispatch off."""
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
    env["DB_URL"] = f"sqlite:///{workdir / 'fixture.db'}"
    env["DISPATCH_ENABLED"] = "0"
    env["CANARY_REPORT_PATH"] = str(report_path)
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT)] + ([os.environ["PYTHONPATH"]]
                                                            if os.environ.get("PYTHONPATH") else []))
    return env


def run_suite(paths: list[str], extra_args: list[str] | None = None) -> dict:
    """Run pytest -m canary in a child process; return the plugin's report plus the child's exit code."""
    with tempfile.TemporaryDirectory(prefix="canaries-") as tmp:
        work = Path(tmp)
        report_path = work / "report.json"
        fixture = db.make_engine(f"sqlite:///{work / 'fixture.db'}")
        db.bootstrap(fixture)
        fixture.dispose()
        cmd = [sys.executable, "-m", "pytest", "-q", "-m", "canary", "-p", "tools.canaries.pytest_collect",
               "-p", "no:cacheprovider", "--continue-on-collection-errors", *(extra_args or []), *paths]
        proc = subprocess.run(cmd, cwd=REPO_ROOT, env=suite_env(work, report_path), capture_output=True, text=True,
                              timeout=SUITE_TIMEOUT_S)
        if not report_path.exists():
            raise RecordError(f"pytest exited {proc.returncode} without a report:\n"
                              f"{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}")
        report = json.loads(report_path.read_text())
    report["exitstatus"] = proc.returncode
    report["output_tail"] = "\n".join(proc.stdout.strip().splitlines()[-15:])
    return report


def summarize(report: dict) -> tuple[dict[str, Verdict], list[dict]]:
    by_id: dict[str, list[dict]] = {cid: [] for cid in CANARY_IDS}
    unmapped = []
    for it in report["items"]:
        ids = canary_ids_for(it["name"], it.get("marker_args") or [])
        if not ids:
            unmapped.append(it)
        for cid in ids:
            by_id[cid].append({"nodeid": it["nodeid"], "outcome": it["outcome"]})
    verdicts = {}
    for cid, tests in by_id.items():
        ran = [t for t in tests if t["outcome"] in ("passed", "failed", "error")]
        if cid in LIVE_ONLY:
            status = "live_only"
        elif not ran:
            status = "not_run"
        elif all(t["outcome"] == "passed" for t in ran):
            status = "caught"
        else:
            status = "missed"
        verdicts[cid] = Verdict(cid, status, fixtures.load(cid)["expected_layer"], tests)
    return verdicts, unmapped


INSERT = text("""
INSERT INTO canary_results (canary_run_id, canary_id, run_mode, intent_ref, expected_layer, caught_layer, caught,
                            detail_json, created_ms)
VALUES (:canary_run_id, :canary_id, 'ci', :intent_ref, :expected_layer, :caught_layer, :caught, :detail_json,
        :created_ms)
""")


def record_rows(conn: Connection, verdicts: dict[str, Verdict], *, at_ms: int, pytest_exit: int) -> list[dict]:
    """One run_mode='ci' row per caught or missed canary. intent_ref is canary:<id>:<n> (research/13 §5.2)."""
    rows = []
    for cid in CANARY_IDS:
        v = verdicts[cid]
        if v.status not in ("caught", "missed"):
            continue
        n = conn.execute(text("SELECT count(*) FROM canary_results WHERE canary_id = :c AND run_mode = 'ci'"),
                         {"c": cid}).scalar_one() + 1
        caught = v.status == "caught"
        row = {"canary_run_id": db.new_id("CR", at_ms), "canary_id": cid, "intent_ref": f"canary:{cid}:{n}",
               "expected_layer": v.expected_layer, "caught_layer": v.expected_layer if caught else None,
               "caught": int(caught), "created_ms": at_ms,
               "detail_json": db.dumps_json({"runner": RUNNER, "pytest_exit": pytest_exit, "tests": v.tests})}
        conn.execute(INSERT, row)
        rows.append(row)
    return rows


def _print(verdicts: dict[str, Verdict], unmapped: list[dict], report: dict) -> None:
    for cid in CANARY_IDS:
        v = verdicts[cid]
        bad = [t["nodeid"] for t in v.tests if t["outcome"] not in ("passed", "skipped")]
        note = {"caught": f"at {v.expected_layer}", "missed": f"NOT caught at {v.expected_layer}: {bad}",
                "not_run": "no canary test collected (no row written)",
                "live_only": "proven only by a live run: python -m tools.swarm_eval --card reviewer "
                             "--fixtures canary --live"}[v.status]
        print(f"{cid}  {v.status:<9}  {len(v.tests)} test(s)  {note}")
    for u in unmapped:
        print(f"unmapped canary test (name it test_c<n>_... or mark it canary(\"C<n>\")): {u['nodeid']}")
    for e in report.get("collection_errors") or []:
        print(f"collection error: {e['nodeid']}")
    caught = sum(v.status == "caught" for v in verdicts.values())
    print(f"types caught this run: {caught}/{len(CANARY_IDS)}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.canaries.record", description=__doc__.split("\n")[0])
    ap.add_argument("paths", nargs="*", default=["tests"], help="test paths for pytest -m canary (default: tests)")
    ap.add_argument("--db-url", help="where the ci rows go (default: $DB_URL)")
    ap.add_argument("--dry-run", action="store_true", help="run and print, write no rows")
    args = ap.parse_args(argv)
    try:
        report = run_suite(args.paths)
    except (RecordError, subprocess.TimeoutExpired) as e:
        print(f"canary suite did not run: {e}", file=sys.stderr)
        return 2
    if report.get("output_tail"):
        print(report["output_tail"], file=sys.stderr)
    verdicts, unmapped = summarize(report)
    _print(verdicts, unmapped, report)
    if not args.dry_run:
        engine = db.make_engine(args.db_url or config.db_url())
        with engine.begin() as c:
            rows = record_rows(c, verdicts, at_ms=db.now_ms(), pytest_exit=int(report["exitstatus"]))
        engine.dispose()
        print(f"wrote {len(rows)} canary_results rows (run_mode ci)")
    missed = any(v.status == "missed" for v in verdicts.values())
    nothing = not any(v.status == "caught" for v in verdicts.values())
    return 1 if missed or nothing or report.get("collection_errors") else 0


if __name__ == "__main__":
    sys.exit(main())
