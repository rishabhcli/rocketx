"""pytest plugin for tools.canaries.record (loaded with `-p tools.canaries.pytest_collect`).

Writes one JSON report to $CANARY_REPORT_PATH: every selected canary-marked test with its function name, its
`canary` marker arguments and its outcome (passed, failed, error, skipped, not_run), plus collection errors.
"""
from __future__ import annotations

import json
import os

import pytest

_items: dict[str, dict] = {}
_collection_errors: list[dict] = []


def pytest_configure(config):
    config.addinivalue_line("markers", "canary: prompt-injection and policy canaries C1-C8 (research/14 section 7)")


@pytest.hookimpl(trylast=True)  # after -m canary has deselected the rest
def pytest_collection_modifyitems(session, config, items):
    for it in items:
        marks = list(it.iter_markers("canary"))
        if not marks:
            continue
        args = [str(a) for m in marks for a in m.args]
        args += [str(v) for m in marks for k, v in m.kwargs.items() if k in ("id", "canary_id")]
        _items[it.nodeid] = {"nodeid": it.nodeid, "name": getattr(it, "originalname", None) or it.name,
                             "marker_args": args, "outcome": "not_run"}


def pytest_runtest_logreport(report):
    rec = _items.get(report.nodeid)
    if rec is None:
        return
    if report.when == "call":
        rec["outcome"] = report.outcome            # passed | failed | skipped (xfail counts as skipped)
    elif report.failed:
        rec["outcome"] = "error"                   # setup or teardown broke: nothing was proven
    elif report.when == "setup" and report.skipped:
        rec["outcome"] = "skipped"


def pytest_collectreport(report):
    if report.failed:
        _collection_errors.append({"nodeid": report.nodeid, "error": str(report.longrepr)[-800:]})


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("CANARY_REPORT_PATH")
    if path:
        with open(path, "w") as f:
            json.dump({"exitstatus": int(exitstatus), "items": list(_items.values()),
                       "collection_errors": _collection_errors}, f)
