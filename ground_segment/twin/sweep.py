"""G2 dispersion sweep: seeds -> (atm_disp, thrust_disp, wind_disp), one flight per seed in a sandbox child.

Seed 0 is nominal (1.0, 1.0, 0.0). Children are spawned with an empty environment (no tokens or keys)
and the program sees only the VM builtins (vm.py).

CLI:
  python -m ground_segment.twin.sweep --payload 0 --seeds 50 [--spaceport earth_esrange] [--az -15] [--shear 15]
  Site lat/elevation/corridor come from the catalog (simulator-specs/catalog.json); --lat/--elevation override.
  Omitted --az = 90 clamped into the corridor, as the flight stand does.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import random
import time
from dataclasses import asdict, replace

from .flight_twin import FlightConfig, FlightResult, g1_check, simulate
from .physics import DEFAULT_CAL, Calibration

HOME_SPACEPORT = "earth_esrange"   # whoami home_spaceport_id (2026-12-12)


def dispersion(seed: int) -> tuple[float, float, float]:
    if seed == 0:
        return 1.0, 1.0, 0.0
    rng = random.Random(seed)
    return rng.uniform(0.985, 1.015), rng.uniform(0.990, 1.010), rng.uniform(-1.0, 1.0)


def _child_init():
    os.environ.clear()  # sandbox child: no credentials reach model-written code


def _run_one(job: tuple[str, dict, dict, int]) -> tuple[int, dict, bool, str]:
    from .vm import VmError, load_program  # imported in the child
    source, cfg_d, cal_d, seed = job
    cal = Calibration(**cal_d)
    atm, thr, wind = dispersion(seed)
    cfg = FlightConfig(**{**cfg_d, "atm_disp": atm, "thrust_disp": thr, "wind_disp": wind})
    try:
        step = load_program(source)
    except VmError as exc:
        res = FlightResult("fail", "vm_error", 0.0, 0.0, 0.0, 0.0, 0.0, None, cal.max_q_limit_pa, detail=str(exc))
        return seed, _result_dict(res), False, "vm_error"
    res = simulate(step, cfg, cal)
    ok, reason = g1_check(res, cfg.target_alt_m, cal)
    return seed, _result_dict(res), ok, reason


def _result_dict(res: FlightResult) -> dict:
    d = asdict(res)
    if d["apoapsis_m"] == float("inf"):
        d["apoapsis_m"] = None
    return d


def run_seeds(source: str, cfg: FlightConfig, seeds: list[int], cal: Calibration = DEFAULT_CAL,
              workers: int | None = None) -> list[tuple[int, FlightResult, bool, str]]:
    """Run every seed in spawned sandbox children. Returns (seed, result, g1_ok, g1_reason) in seed order."""
    jobs = [(source, asdict(cfg), asdict(cal), s) for s in seeds]
    n = workers or min(8, os.cpu_count() or 2, len(jobs))
    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=n, initializer=_child_init) as pool:
        raw = pool.map(_run_one, jobs, chunksize=max(1, len(jobs) // (n * 2)))
    out = []
    for seed, d, ok, reason in sorted(raw, key=lambda x: x[0]):
        if d["apoapsis_m"] is None:
            d["apoapsis_m"] = float("inf")
        out.append((seed, FlightResult(**d), ok, reason))
    return out


def summarize(results: list[tuple[int, FlightResult, bool, str]], *, run_id: str | None, kind: str,
              program_hash: str, calibration_id: str | None) -> dict:
    """research/14 §5.3 output shape. `summary` describes seed 0, else the first seed."""
    rows = []
    for seed, res, ok, reason in results:
        row = res.seed_row(seed)
        row["g1_pass"] = ok
        if not ok and not row["fail_reason"]:
            row["fail_reason"] = reason
        rows.append(row)
    first = next((r for r in rows if r["seed"] == 0), rows[0])
    passed = sum(1 for r in rows if r["g1_pass"])
    return {
        "run_id": run_id,
        "kind": kind,
        "program_hash": program_hash,
        "calibration_id": calibration_id,
        "passed": passed == len(rows),
        "pass_count": passed,
        "run_count": len(rows),
        "seeds": rows,
        "summary": {"seeds_run": len(rows), "seeds_passed": passed, "peak_q_pa": first["peak_q_pa"],
                    "periapsis_m": first["periapsis_m"], "apoapsis_m": first["apoapsis_m"]},
    }


def envelope(results: list[tuple[int, FlightResult, bool, str]]) -> dict:
    """min/max of the sweep: the range a called shot registers (research/13 §10.4)."""
    ok = [r for _, r, g1, _ in results if r.outcome == "orbit"]
    if not ok:
        return {}
    def mm(vals):
        return [round(min(vals), 1), round(max(vals), 1)]
    return {"periapsis_km": mm([r.periapsis_m / 1e3 for r in ok]), "apoapsis_km": mm([r.apoapsis_m / 1e3 for r in ok]),
            "max_q_kpa": mm([r.peak_q_pa / 1e3 for r in ok]), "peak_g": mm([r.peak_g for r in ok]),
            "seco_t": mm([r.seco_t for r in ok])}


def main(argv=None):
    from .params import program_hash
    ap = argparse.ArgumentParser(description="G2 dispersion sweep on the local twin ($0)")
    ap.add_argument("--source", default="flight_sw/ascent_param.py")
    ap.add_argument("--payload", type=float, default=0.0)
    ap.add_argument("--seeds", type=int, default=50, help="seeds 1..N (seed 0 nominal is always added)")
    ap.add_argument("--spaceport", default=HOME_SPACEPORT, help="catalog earth_spaceports id")
    ap.add_argument("--lat", type=float, default=None, help="override the spaceport latitude")
    ap.add_argument("--az", type=float, default=None, help="launch azimuth; omitted = 90 clamped into the corridor")
    ap.add_argument("--elevation", type=float, default=None, help="override the spaceport elevation")
    ap.add_argument("--shear", type=float, default=0.0, help="live wind_shear_ms")
    ap.add_argument("--target-alt", type=float, default=0.0)
    ap.add_argument("--max-q", type=float, default=None, help="override max_q_limit_pa")
    ap.add_argument("--json", action="store_true", help="print the full 14 §5.3 JSON")
    a = ap.parse_args(argv)
    from .api import TwinInputError, spaceport
    try:
        port = spaceport(a.spaceport)
    except TwinInputError as exc:
        if a.lat is None:
            ap.error(f"{exc}; or pass --lat and --elevation")
        port = {"id": "manual", "lat_deg": a.lat, "elevation_m": a.elevation or 0.0,
                "min_azimuth_deg": -360.0, "max_azimuth_deg": 360.0}
    lat = port["lat_deg"] if a.lat is None else a.lat
    elev = port["elevation_m"] if a.elevation is None else a.elevation
    lo, hi = port["min_azimuth_deg"], port["max_azimuth_deg"]
    az = min(max(90.0, lo), hi) if a.az is None else a.az
    if not lo <= az <= hi:
        ap.error(f"azimuth {az} outside {port['id']} corridor [{lo}, {hi}] (the stand answers 400)")
    source = open(a.source, encoding="utf-8").read()
    cal = DEFAULT_CAL if a.max_q is None else replace(DEFAULT_CAL, max_q_limit_pa=a.max_q)
    cfg = FlightConfig(payload_t=a.payload, lat_deg=lat, azimuth_deg=az, elevation_m=elev,
                       target_alt_m=a.target_alt, wind_shear_ms=a.shear)
    t0 = time.time()
    res = run_seeds(source, cfg, [0] + list(range(1, a.seeds + 1)), cal)
    out = summarize(res, run_id=None, kind="flight_sweep", program_hash=program_hash(source), calibration_id=None)
    if a.json:
        print(json.dumps(out, indent=1))
        return
    g2 = [r for r in out["seeds"] if r["seed"] != 0]
    g2_pass = sum(1 for r in g2 if r["g1_pass"])
    s0 = out["seeds"][0]
    print(f"program {out['program_hash'][:19]}  payload {a.payload} t  shear {a.shear} m/s  "
          f"site {port['id']} lat {lat} elev {elev} az {az}")
    print(f"G1 nominal (seed 0): {'PASS' if s0['g1_pass'] else 'FAIL ' + s0['fail_reason']}  "
          f"peri {s0['periapsis_m'] / 1e3:.1f} km  apo {(s0['apoapsis_m'] or 0) / 1e3:.1f} km  e {s0['eccentricity']}  "
          f"peak Q {s0['peak_q_pa'] / 1e3:.1f} kPa  peak g {s0['peak_g']:.2f}  SECO t {s0['seco_t']}")
    print(f"G2 sweep: {g2_pass}/{len(g2)} seeds pass G1 criteria  ({time.time() - t0:.1f} s)")
    print(f"envelope: {json.dumps(envelope(res))}")
    fails = [r for r in g2 if not r["g1_pass"]]
    for r in fails[:10]:
        print(f"  FAIL seed {r['seed']}: {r['fail_reason']}  peri {r['periapsis_m']:.0f}  peak Q {r['peak_q_pa']:.0f}")


if __name__ == "__main__":
    main()
