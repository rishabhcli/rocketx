"""Sandboxed local site FDIR twin (research/14 §3.4, §5.2; flight_sw/site_fdir.py)."""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import random
from pathlib import Path

from .params import program_hash as hash_source
from .qualify import SITE_MIN_HEALTH, SITE_PARAM_KEYS, render_site_source
from .vm import VmError, load_program

SITE_SCENARIOS = (
    "lunar_night",
    "cme_storm",
    "cryo_boiloff",
    "silica_glaze",
    "high_heat",
    "kessler_debris",
    "orbital_conjunction",
)

# research/14 §3.4 SITE_PARAMS whitelist: key -> (default, min, max)
SITE_PARAM_BOUNDS: dict[str, tuple[float, float, float]] = {
    "duty_max": (1.0, 0.0, 1.5),
    "t_bus_target_k": (325.0, 290.0, 330.0),
    "t_bus_shed_k": (333.0, 300.0, 335.0),
    "t_bus_heater_k": (250.0, 240.0, 270.0),
    "battery_min_frac": (0.35, 0.15, 0.60),
    "heater_kw": (20.0, 0.0, 150.0),
    "cryo_ullage_kpa": (225.0, 200.0, 280.0),
    "evade_risk_pct": (1.2, 0.5, 5.0),
    "duty_step": (0.05, 0.01, 0.25),
}
DEFAULT_SITE_PARAMS = {k: d for k, (d, _, _) in SITE_PARAM_BOUNDS.items()}
DEFAULT_SITE_PATH = Path(__file__).resolve().parents[2] / "flight_sw" / "site_fdir.py"
MEM_LIMIT_BYTES = 16_384


def validate_site_params(params: dict) -> dict[str, float]:
    unknown = sorted(set(params) - set(SITE_PARAM_BOUNDS))
    if unknown:
        raise ValueError(f"unknown SITE_PARAMS keys: {unknown}")
    out: dict[str, float] = {}
    for k, (default, lo, hi) in SITE_PARAM_BOUNDS.items():
        v = float(params.get(k, default))
        if not lo <= v <= hi:
            raise ValueError(f"SITE_PARAMS.{k}={v} outside [{lo}, {hi}]")
        out[k] = v
    if not out["t_bus_heater_k"] < out["t_bus_target_k"] < out["t_bus_shed_k"]:
        raise ValueError("SITE_PARAMS must satisfy t_bus_heater_k < t_bus_target_k < t_bus_shed_k")
    return out


def default_site_source() -> str:
    return DEFAULT_SITE_PATH.read_text(encoding="utf-8")


def _child_init() -> None:
    os.environ.clear()


def _num(cmd: dict, key: str, default: float = 0.0) -> float:
    v = cmd.get(key, default)
    return float(default if v is None else v)


def _simulate_scenario(source: str, scenario: str, ticks: int, seed: int) -> dict:
    try:
        step_site = load_program(source, "step_site")
    except VmError as exc:
        return {"scenario": scenario, "seed": seed, "outcome": "failed", "min_health": 0.0,
                "ticks": 0, "fail_reason": "vm_error", "detail": str(exc)}

    rng = random.Random(seed)
    mem: dict = {}
    bus_temp = 295.0 if scenario != "high_heat" else 318.0
    if scenario == "lunar_night":
        bus_temp = 262.0
    battery_cap = 100.0
    battery_kwh = 72.0 if scenario == "lunar_night" else 85.0
    lox_kpa = 215.0 if scenario == "cryo_boiloff" else 150.0
    lh2_kpa = 232.0 if scenario == "cryo_boiloff" else 150.0
    lch4_kpa = 205.0 if scenario == "cryo_boiloff" else 150.0
    dust = 0.22 if scenario == "silica_glaze" else 0.0
    glaze = 1.1 if scenario == "silica_glaze" else 0.0
    health = 1.0
    min_health = 1.0
    fail_reason = ""
    conjunction_evaded = False

    for t in range(1, ticks + 1):
        solar_flux = 0.0 if scenario == "lunar_night" else (1.25 if scenario == "high_heat" else 1.0)
        env_temp = {"lunar_night": 110.0, "high_heat": 342.0}.get(scenario, 290.0)
        flare_active = scenario == "cme_storm" and (4 <= (t % 12) <= 6)
        cme_eta = 2.0 if (scenario == "cme_storm" and (t % 12) == 3) else -1.0
        sel_latched = scenario == "cme_storm" and (t in (5, 17))
        seu_count = 2 if (scenario in ("cme_storm", "kessler_debris") and t % 4 == 0) else 0
        risk = 0.0
        if scenario == "orbital_conjunction" and t >= 4 and not conjunction_evaded:
            risk = 2.8 + rng.uniform(0.0, 0.5)
        elif scenario == "kessler_debris" and (t % 6 == 3):
            risk = 2.1 + rng.uniform(0.0, 0.6)

        telem = {
            "tick": t,
            "node_id": "lunar_south" if scenario in ("lunar_night", "silica_glaze") else "sso_polar",
            "in_transit": False,
            "solar_flux": solar_flux,
            "ticks_to_lighting_change": max(1, ticks - t),
            "env_temp_k": env_temp,
            "ambient_temp_k": env_temp,
            "bus_temp_k": round(bus_temp, 2),
            "solar_gen_kw": round(40.0 * solar_flux * max(0.25, 1.0 - dust), 2),
            "nuclear_gen_kw": 12.0 if scenario == "lunar_night" else 0.0,
            "base_draw_kw": 5.0,
            "battery_kwh": round(battery_kwh, 2),
            "battery_cap_kwh": battery_cap,
            "battery_pct": round(battery_kwh / battery_cap, 4),
            "last_power_ratio": 1.0,
            "last_thermal_ratio": 1.0,
            "lox_ullage_kpa": round(lox_kpa, 2),
            "lh2_ullage_kpa": round(lh2_kpa, 2),
            "lch4_ullage_kpa": round(lch4_kpa, 2),
            "edac_seu_count": seu_count,
            "sel_latched": sel_latched,
            "health": round(health, 4),
            "repair_parts_needed_t": 0.0,
            "flare_active": flare_active,
            "cme_eta_ticks": cme_eta,
            "in_conjunction": risk > 0.0,
            "collision_risk_pct": round(risk, 3),
            "solar_dust_coat": round(dust, 3),
            "auger_glaze_mm": round(glaze, 3),
        }
        try:
            cmd = step_site(telem, mem)
            if not isinstance(cmd, dict):
                raise TypeError("step_site must return a dict")
            mem_raw = json.dumps(mem)
            if len(mem_raw.encode("utf-8")) > MEM_LIMIT_BYTES:
                raise ValueError("mem exceeds 16384 bytes")
        except Exception as exc:
            return {"scenario": scenario, "seed": seed, "outcome": "failed", "min_health": 0.0,
                    "ticks": t, "fail_reason": "vm_error", "detail": f"{type(exc).__name__}: {exc}"}

        duty = max(0.0, min(1.5, _num(cmd, "duty_cycle", 1.0)))
        heater_kw = max(0.0, _num(cmd, "heater_kw", 0.0))
        cryo_kw = max(0.0, _num(cmd, "cryocooler_kw", 0.0))
        dust_kw = max(0.0, _num(cmd, "eds_dust_sweep_kw", 0.0))
        bake_kw = max(0.0, _num(cmd, "bakeout_kw", 0.0))
        stowed = cmd.get("coolant_loop") == "stowed"

        if sel_latched and (not cmd.get("avionics_power_cycle") or duty > 0.05):
            health -= 0.14
            fail_reason = fail_reason or "latchup"
        if flare_active and duty > 0.30:
            health -= 0.08
            fail_reason = fail_reason or "radiation"
        if risk > 1.8:
            if cmd.get("evade_conjunction"):
                if scenario == "orbital_conjunction":
                    conjunction_evaded = True
            else:
                health -= 0.18
                fail_reason = fail_reason or "collision"

        gen_kw = telem["solar_gen_kw"] + telem["nuclear_gen_kw"]
        load_kw = 5.0 + 18.0 * duty + heater_kw * 0.4 + cryo_kw * 0.25 + dust_kw * 0.2 + bake_kw * 0.2
        battery_kwh = max(0.0, min(battery_cap, battery_kwh + (gen_kw - load_kw) * 0.12))
        if battery_kwh <= 1.0:
            health -= 0.06
            fail_reason = fail_reason or "battery_empty"

        if scenario == "lunar_night":
            cooling = 1.6 if stowed else 5.5
            bus_temp += (heater_kw * 0.22 + duty * 4.0) - cooling
            if bus_temp < 218.0:
                health -= 0.08
                fail_reason = fail_reason or "freeze"
        elif scenario == "high_heat":
            reject = 22.0 if cmd.get("coolant_loop") == "dual" else 8.0
            bus_temp += (duty * 28.0 + heater_kw * 0.2) - reject
            bus_temp = max(280.0, bus_temp)
            if bus_temp > 335.0:
                health -= 0.05 if bus_temp < 360.0 else 0.18
                fail_reason = fail_reason or "overheat"
        else:
            bus_temp = max(240.0, min(334.0, bus_temp + (duty * 6.0 + heater_kw * 0.15) - 6.0))

        if scenario == "cryo_boiloff":
            lh2_kpa += 6.0 - (cryo_kw * 0.35)
            lox_kpa += 3.0 - (cryo_kw * 0.25)
            if max(lh2_kpa, lox_kpa, lch4_kpa) >= 285.0:
                health -= 0.10
                fail_reason = fail_reason or "cryo_vent"
        if scenario == "silica_glaze":
            dust = max(0.0, min(0.8, dust + 0.015 - (0.04 if dust_kw >= 8.0 else 0.0)))
            glaze = max(0.0, min(2.0, glaze + 0.05 - (0.25 if bake_kw >= 10.0 and _num(cmd, "drill_rpm") < 0 else 0.0)))
            if dust > 0.55 or glaze > 1.8:
                health -= 0.05
                fail_reason = fail_reason or "dust_glaze"

        health = max(0.0, min(1.0, health))
        min_health = min(min_health, health)

    passed = min_health >= SITE_MIN_HEALTH and not fail_reason
    return {
        "scenario": scenario,
        "seed": seed,
        "outcome": "survived" if passed else "failed",
        "min_health": round(min_health, 4),
        "ticks": ticks,
        "fail_reason": "" if passed else (fail_reason or "low_health"),
    }


def _run_job(job: tuple[str, str, int, int]) -> dict:
    return _simulate_scenario(*job)


def run_site_scenarios(source: str, scenarios: list[str], *, ticks: int = 24,
                       seeds: list[int] | None = None, workers: int | None = None) -> list[dict]:
    """Run every (scenario, seed) pair inside spawned sandbox children."""
    seed_list = list(seeds) if seeds else [42]
    jobs = [(source, sc, ticks, sd) for sc in scenarios for sd in seed_list]
    if not jobs:
        return []
    n = workers or min(4, os.cpu_count() or 2, len(jobs))
    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=n, initializer=_child_init) as pool:
        return pool.map(_run_job, jobs)


def run_site(program_hash: str, params: dict | None, *, scenarios: list[str], ticks: int = 24,
             seeds: list[int] | None = None, base_source: str | None = None) -> tuple[str, dict, dict]:
    """Validate inputs, run site scenarios in sandbox children, and return (actual_hash, used_params, summary_dict)."""
    if not scenarios:
        raise ValueError("scenarios must not be empty")
    bad = [s for s in scenarios if s not in SITE_SCENARIOS]
    if bad:
        raise ValueError(f"unknown site scenarios: {bad}")
    if not 1 <= ticks <= 72:
        raise ValueError(f"ticks must be in [1, 72], got {ticks}")
    src = base_source if base_source is not None else default_site_source()
    used_params = validate_site_params(dict(params)) if params else dict(DEFAULT_SITE_PARAMS)
    if params:
        src = render_site_source(used_params, src)
    actual_hash = hash_source(src)
    if program_hash and program_hash != actual_hash:
        raise ValueError(f"program_hash {program_hash} does not match the rendered source {actual_hash}")
    rows = run_site_scenarios(src, list(scenarios), ticks=ticks, seeds=seeds)
    passed_count = sum(1 for r in rows if r["outcome"] == "survived")
    min_health = min((float(r["min_health"]) for r in rows), default=0.0)
    kind = "site_scenario" if len(scenarios) == 1 else "site_sweep"
    summary = {
        "run_id": None,
        "kind": kind,
        "program_hash": actual_hash,
        "calibration_id": None,
        "passed": passed_count == len(rows),
        "pass_count": passed_count,
        "run_count": len(rows),
        "scenarios": rows,
        "summary": {
            "scenarios_run": len(rows),
            "scenarios_passed": passed_count,
            "min_health": round(min_health, 4),
        },
        "inputs": {"scenarios": list(scenarios), "ticks": ticks, "seeds": list(seeds or [42])},
    }
    return actual_hash, used_params, summary
