"""Qualification pipeline entry for hand-written programs (research/10 §3 item 7; research/13 §7.1).

    python -m ground_segment.twin.qualify submit --mode flight --phase ascent --name ascent-v1 \
        --source flight_sw/ascent_param.py \
        --envelope '{"destination_node":"leo_return","payload_mass_t_max":13.5,"spaceport_id":"<home>","launch_azimuth_deg":45,"blueprint_id":"bp_starter_lifter_mk1"}'

Inserts a `programs` row (status 'draft', patch_ref 'human:<n>', parent_hash NULL) and runs G0 -> G1 -> G2 at
once, writing one `qual_results` row per gate. Never calls the paid stand: the daemon does G3 inside qualify_program.
"""
from __future__ import annotations

import argparse
import json
import sys

from tools.lint_vm import g0_check

from . import api
from .params import program_hash, read_params, render_source
from .store import TwinRunStore

G2_SEEDS = list(range(1, 51))
ENVELOPE_KEYS = ("destination_node", "payload_mass_t_max", "spaceport_id", "launch_azimuth_deg", "blueprint_id")


def submit(*, mode: str, phase: str, name: str, source_text: str, envelope: dict, db_url: str | None = None,
           wind_shear_ms: float | None = None) -> dict:
    missing = [k for k in ENVELOPE_KEYS if k not in envelope]
    if missing:
        raise ValueError(f"envelope missing {missing}")
    store = TwinRunStore(db_url)
    if mode == "flight":
        params = read_params(source_text)
        source = render_source(params, source_text)   # canonical form: the bytes we qualify are the bytes we upload
    else:
        params, source = {}, source_text
    h = program_hash(source)

    n_ref = store.insert_human_program(program_hash=h, mode=mode, phase=phase, name=name, source_text=source,
                                       params=params, envelope=envelope)

    out = {"program_hash": h, "patch_ref": n_ref, "gates": []}

    def record(gate, passed, run_ref, metrics):
        q = store.insert_qual(program_hash=h, gate=gate, mode=mode, passed=passed, run_ref=run_ref, metrics=metrics)
        out["gates"].append({"gate": gate, "passed": passed, "qual_id": q, "run_ref": run_ref})
        return passed

    g0 = g0_check(source, mode)
    if not record("G0", g0["passed"], None, g0):
        return _finish(store, h, out, "rejected")

    if mode == "site":
        # site mode before the site twin exists: the official template passes G1/G2 by basis; G3 stands are the gate
        record("G1", True, None, {"basis": "official_template"})
        record("G2", True, None, {"basis": "official_template"})
        return _finish(store, h, out, "draft")

    common = dict(destination_node=envelope["destination_node"], spaceport_id=envelope["spaceport_id"],
                  launch_azimuth_deg=float(envelope["launch_azimuth_deg"]),
                  payload_mass_t=float(envelope["payload_mass_t_max"]), wind_shear_ms=wind_shear_ms,
                  db_url=db_url, base_source=source_text, requested_by_task=None)
    g1_run = api.run_flight(h, params, seeds=[0], **common)
    g1 = api.summary(g1_run, db_url)
    if not record("G1", g1["passed"], g1_run, {"summary": g1["summary"], "seed0": g1["seeds"][0]}):
        return _finish(store, h, out, "rejected")

    g2_run = api.run_flight(h, params, seeds=G2_SEEDS, **common)
    g2 = api.summary(g2_run, db_url)
    failing = [r for r in g2["seeds"] if not r["g1_pass"]]
    record("G2", g2["passed"], g2_run, {"summary": g2["summary"], "failing_seeds": failing[:10]})
    return _finish(store, h, out, "draft" if g2["passed"] else "rejected")


def _finish(store: TwinRunStore, h: str, out: dict, status: str) -> dict:
    store.set_program_status(h, status)
    out["status"] = status
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m ground_segment.twin.qualify")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit", help="enter a hand-written program into qualification (G0 -> G1 -> G2)")
    s.add_argument("--mode", choices=("flight", "site"), required=True)
    s.add_argument("--phase", default="ascent")
    s.add_argument("--name", required=True)
    s.add_argument("--source", required=True)
    s.add_argument("--envelope", required=True, help="JSON with " + ", ".join(ENVELOPE_KEYS))
    s.add_argument("--wind-shear", type=float, default=None, help="live wind_shear_ms for G1/G2 (default: calibration nominal)")
    a = ap.parse_args(argv)
    src = open(a.source, encoding="utf-8").read()
    res = submit(mode=a.mode, phase=a.phase, name=a.name, source_text=src, envelope=json.loads(a.envelope),
                 wind_shear_ms=a.wind_shear)
    print(json.dumps(res, indent=1))
    sys.exit(0 if res["status"] == "draft" else 1)


if __name__ == "__main__":
    main()
