"""S5 kit site program flight_sw/site_fdir.py (research/10 §9 item 3; research/05 §9; portal
"Site autonomy and fault recovery" template; portal "Flight VM" §1 and §3)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ground_segment.twin.vm import load_program
from tools.lint_vm import g0_check, mem_bytes

ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = ROOT / "flight_sw" / "site_fdir.py"

# research/05 §9 SITE_PARAMS table: key -> (default, min, max)
SITE_BOUNDS = {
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

# portal "Flight VM" §3 return actuator keys
ACTUATOR_KEYS = {
    "duty_cycle", "enabled", "priority", "recipe", "extract_target", "power_beam_target_node", "auto_repair",
    "repair_kw", "heater_kw", "cryocooler_kw", "coolant_loop", "drill_rpm", "bakeout_kw", "purge_valve_open",
    "eds_dust_sweep_kw", "gimbal_dither", "edac_scrub", "avionics_power_cycle", "evade_conjunction", "vent",
}


def src() -> str:
    return SRC_PATH.read_text(encoding="utf-8")


def step():
    return load_program(src(), "step_site")


def site_params() -> dict:
    fn_ns = {"__builtins__": {}}
    m = re.search(r"^SITE_PARAMS = \{.*?^\}\n", src(), re.S | re.M)
    assert m, "top-level SITE_PARAMS = {...} block (one key per line, closing brace in column 0)"
    exec(m.group(0), fn_ns)
    return fn_ns["SITE_PARAMS"]


def nominal() -> dict:
    """Healthy daylit asset well inside every threshold. Keys from portal Flight VM §3 telem list."""
    return {
        "tick": 100, "node_id": "leo", "in_transit": False, "solar_flux": 1.0, "ticks_to_lighting_change": 10,
        "env_temp_k": 290.0, "ambient_temp_k": 290.0, "bus_temp_k": 300.0, "solar_gen_kw": 40.0,
        "nuclear_gen_kw": 0.0, "base_draw_kw": 5.0, "battery_kwh": 80.0, "battery_cap_kwh": 100.0,
        "battery_pct": 0.80, "last_power_ratio": 1.0, "last_thermal_ratio": 1.0,
        "lox_ullage_kpa": 150.0, "lh2_ullage_kpa": 150.0, "lch4_ullage_kpa": 150.0,
        "edac_seu_count": 0, "sel_latched": False, "health": 1.0, "repair_parts_needed_t": 0.0,
        "flare_active": False, "cme_eta_ticks": -1.0, "in_conjunction": False, "collision_risk_pct": 0.0,
        "solar_dust_coat": 0.0, "auger_glaze_mm": 0.0,
    }


def run(**overrides):
    t = nominal()
    t.update(overrides)
    mem = {}
    return step()(t, mem), mem


# ---- (a) lint ---------------------------------------------------------------------------------------------
def test_lint_cli_prints_ok_at_site_thresholds():
    out = subprocess.run([sys.executable, "tools/lint_vm.py", "flight_sw/site_fdir.py", "step_site"],
                         cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    assert out.stdout.startswith("OK: flight_sw/site_fdir.py passes Space Race Python-subset VM checks")
    assert "<= 1800" in out.stdout


def test_g0_site_mode_passes():
    r = g0_check(src(), "site")
    assert r["passed"], r["errors"]
    assert r["ops_estimate"] <= 1800


def test_submit_command_left_in_header():
    head = src()[:1500]
    # The live submit uses the committed envelope file; the program name/version may move (v1 -> v3 live).
    assert re.search(r"python -m ground_segment\.twin\.qualify submit --mode site --phase site --name site-fdir-v\d+ "
                     r"--source flight_sw/site_fdir\.py --envelope \"\$\(cat flight_sw/site_fdir\.envelope\.json\)\"", head)


# ---- SITE_PARAMS -------------------------------------------------------------------------------------------
def test_site_params_match_research05_defaults_and_order():
    p = site_params()
    assert list(p) == list(SITE_BOUNDS)
    for k, (default, lo, hi) in SITE_BOUNDS.items():
        assert p[k] == default and lo <= p[k] <= hi, k
    assert p["t_bus_heater_k"] < p["t_bus_target_k"] < p["t_bus_shed_k"]


# ---- (b) fault classes -------------------------------------------------------------------------------------
def test_nominal_full_duty_and_only_actuator_keys():
    cmd, _ = run()
    assert set(cmd) <= ACTUATOR_KEYS
    assert cmd["enabled"] is True
    assert cmd["duty_cycle"] == pytest.approx(1.0)
    assert cmd["heater_kw"] == 0.0 and cmd["cryocooler_kw"] == 0.0
    assert cmd["coolant_loop"] == "dual"
    assert not cmd.get("avionics_power_cycle", False)
    assert not cmd.get("evade_conjunction", False)
    assert cmd["edac_scrub"] is False


def test_latch_up_wins_over_everything():
    cmd, _ = run(sel_latched=True, collision_risk_pct=50.0, battery_pct=0.05, bus_temp_k=380.0,
                 lh2_ullage_kpa=280.0, flare_active=True)
    assert cmd["avionics_power_cycle"] is True
    assert cmd["duty_cycle"] == 0.0
    assert cmd["edac_scrub"] is True          # research/05 §9 step 1: power-cycle, duty 0, EDAC scrub
    assert not cmd.get("evade_conjunction", False)   # returned immediately (template step 1)
    assert cmd["cryocooler_kw"] == 0.0


def test_seu_count_triggers_scrub_without_latch():
    cmd, _ = run(edac_seu_count=3)
    assert cmd["edac_scrub"] is True
    assert not cmd.get("avionics_power_cycle", False)


def test_conjunction_threshold_is_evade_risk_pct():
    at, _ = run(collision_risk_pct=1.2)
    above, _ = run(collision_risk_pct=1.21)
    assert not at.get("evade_conjunction", False)
    assert above["evade_conjunction"] is True
    assert above["duty_cycle"] == pytest.approx(1.0)  # evasion does not by itself shed load


def test_conjunction_combined_with_load_shed():
    cmd, _ = run(collision_risk_pct=3.0, battery_pct=0.20)
    assert cmd["evade_conjunction"] is True
    assert cmd["duty_cycle"] == pytest.approx(0.10)


@pytest.mark.parametrize("over, duty", [
    ({"battery_pct": 0.36}, 1.0),                      # above battery_min_frac
    ({"battery_pct": 0.34}, 0.35),                     # below battery_min_frac
    ({"battery_pct": 0.20}, 0.10),                     # template hard floor < 0.25
    ({"battery_pct": 0.40, "solar_flux": 0.05}, 0.35),  # template night pre-shed (< 0.45 and dark)
    ({"flare_active": True}, 0.15),
    ({"cme_eta_ticks": 2.0}, 0.15),
    ({"cme_eta_ticks": 3.0}, 1.0),
    ({"cme_eta_ticks": -1.0}, 1.0),                    # -1.0 = no CME (portal)
])
def test_load_shed(over, duty):
    cmd, _ = run(**over)
    assert cmd["duty_cycle"] == pytest.approx(duty)


def test_cold_bus_heater_on_below_t_bus_heater_k():
    cmd, _ = run(bus_temp_k=249.0)
    assert cmd["heater_kw"] == pytest.approx(20.0)     # SITE_PARAMS heater_kw
    assert cmd["coolant_loop"] == "stowed"
    off, _ = run(bus_temp_k=251.0)
    assert off["heater_kw"] == 0.0


def test_deep_cold_heater_scales_up_within_actuator_range():
    cmd, _ = run(bus_temp_k=215.0)
    assert 20.0 < cmd["heater_kw"] <= 150.0


def test_over_temperature_hard_cut_above_shed():
    cmd, _ = run(bus_temp_k=334.0)
    assert cmd["duty_cycle"] <= 0.45
    assert cmd["coolant_loop"] == "dual"
    runaway, _ = run(bus_temp_k=365.0)
    assert runaway["duty_cycle"] == 0.0


def test_governor_steps_down_above_target_and_up_below():
    fn = step()
    mem = {}
    t = nominal()
    t["bus_temp_k"] = 328.0                 # between target 325 and shed 333
    duties = []
    for _ in range(3):
        duties.append(fn(dict(t), mem)["duty_cycle"])
    assert duties == pytest.approx([0.95, 0.90, 0.85])
    t["bus_temp_k"] = 310.0
    assert fn(dict(t), mem)["duty_cycle"] == pytest.approx(0.90)


def test_governor_never_exceeds_duty_max():
    fn = step()
    mem = {}
    for _ in range(30):
        cmd = fn(nominal(), mem)
    assert cmd["duty_cycle"] <= 1.0 + 1e-9


def test_cryo_above_threshold():
    off, _ = run(lh2_ullage_kpa=225.0)
    on, _ = run(lh2_ullage_kpa=240.0)
    assert off["cryocooler_kw"] == 0.0
    assert on["cryocooler_kw"] == pytest.approx(min(95.0, max(8.0, (240.0 - 220.0) * 1.4)))


def test_cryo_waits_when_battery_low_or_bus_hot():
    low, _ = run(lox_ullage_kpa=260.0, battery_pct=0.25)
    hot, _ = run(lox_ullage_kpa=260.0, bus_temp_k=345.0)
    assert low["cryocooler_kw"] == 0.0 and hot["cryocooler_kw"] == 0.0


def test_missing_optional_sensors_do_not_raise():
    # A VmError latches actuators at full draw (portal Flight VM §1): a sparse telem must still return.
    cmd = step()({"tick": 1}, {})
    assert cmd["enabled"] is True and 0.0 <= cmd["duty_cycle"] <= 1.5


# ---- (c) mem contract (Site VM: 16,384 bytes persistent mem) ----------------------------------------------
def test_mem_is_json_round_trippable_and_small():
    fn = step()
    mem = {}
    t = nominal()
    t["bus_temp_k"] = 328.0
    fn(t, mem)
    mem2 = json.loads(json.dumps(mem))
    assert mem2 == mem
    assert mem_bytes(mem) < 16_384
    assert fn(t, mem2)["duty_cycle"] == pytest.approx(0.90)  # state survives a serialise/restore cycle


def test_site_envelope_file_has_the_pipeline_keys_and_the_registered_kit():
    """flight_sw/site_fdir.envelope.json is what S1 passes to `qualify submit --envelope` (Catherine CP4 handoff)."""
    import json
    from pathlib import Path

    from ground_segment.twin.qualify import ENVELOPE_KEYS
    env = json.loads((Path(__file__).resolve().parents[2] / "flight_sw" / "site_fdir.envelope.json").read_text())
    assert set(ENVELOPE_KEYS) <= set(env)
    assert env["blueprint_id"] == "bp-38059" and env["destination_node"] == "sso_polar"
    assert "has_tanks" not in env          # no cryo tanks on the compute kit: exactly 4 autonomy runs


def test_envelope_duty_cycle_start_matches_what_the_program_commands_first():
    """S1's kit-arrival set_policy uses duty_cycle_start; it must equal the program's own first duty."""
    import json
    from pathlib import Path
    env = json.loads((Path(__file__).resolve().parents[2] / "flight_sw" / "site_fdir.envelope.json").read_text())
    assert env["duty_cycle_start"] == min(1.0, site_params()["duty_max"])
