"""G0: Space Race Python-subset VM lint (portal cookbook `lint_vm_source`) plus an ops estimator.

Thresholds by mode (research/10 §3): flight <= 3,000 ops/step (75% of the VM's 4,000);
site <= 1,800 ops/tick (75% of 2,400). The estimate is a static worst-path count of AST nodes,
with loops multiplied by their range length (16 when the length is not a literal), so it is
conservative relative to the VM's own mean.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

MAX_SOURCE_BYTES = 24_576
OPS_LIMIT = {"flight": 3_000, "site": 1_800}
MEM_LIMIT = {"flight": 65_536, "site": 16_384}
UNKNOWN_LOOP_ITERS = 16

FORBIDDEN_NODES = (
    ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global,
    ast.Nonlocal, ast.Delete, ast.Assert, ast.Yield, ast.YieldFrom,
)
FORBIDDEN_OPS = (ast.Is, ast.IsNot)
FORBIDDEN_AUG = (ast.FloorDiv, ast.Mod, ast.Pow)

# The live telem keys (GET /v1/schema flight_computer_docs.telem_keys and edge_site_autonomy.telem_sensors, v18.3).
# The twin adds keys of its own (body_mu_m3_s2); a program that reads one passes G1/G2 and dies on the live stand.
LIVE_FLIGHT_TELEM_KEYS = frozenset("""
ablator_remaining_t alt_m anchor_grapple_armed anchor_required_above_ms aoa_deg apoapsis_m atm_pressure_pa body_g_ms2
body_id body_radius_m boulder_hazard chute_max_mass_t chutes_deployed closing_speed_ms cone_angle_deg
convective_heat_wm2 downrange_m dyn_pressure_pa engine_count escape_vel_ms fairing_attached g_load gravity_ms2
heat_flux_wm2 isp_eff_s local_g_ms2 mach mars_retro_required mass_t max_accel_ms2 max_q_limit_pa max_rcs_accel_ms2
max_thrust_kn max_touchdown_speed_ms mean_motion_rad_s min_throttle nozzle_eps orbital_speed_ms pad_error_m
periapsis_m phase r_m radiative_heat_wm2 range_m rcs_fuel_t rel_vx_ms rel_vy_ms rel_x_m rel_y_m rot_vel_ms
single_engine_thrust_kn speed_ms stage_fuel_t stage_idx stopping_dist_m t target_alt_m target_orb_vel_ms
terrain_slope_deg twr_local v_air_ms v_radial_ms v_rel_tangential_ms v_surface_ms v_tangential_ms wind_shear_ms
""".split())
LIVE_SITE_TELEM_KEYS = frozenset("""
tick node_id in_transit solar_flux ticks_to_lighting_change env_temp_k ambient_temp_k bus_temp_k solar_gen_kw
nuclear_gen_kw base_draw_kw recipe_energy_mult full_duty_draw_kw heat_gen_kw heat_reject_kw battery_kwh
battery_cap_kwh battery_pct drill_rpm drill_bit_temp_k auger_glaze_mm auger_motor_amps stack_fouling stack_temp_k
cell_voltage_v lox_ullage_kpa lh2_ullage_kpa lch4_ullage_kpa fuel_lox_t fuel_lh2_t fuel_lch4_t loop_a_kpa loop_b_kpa
coolant_loop_cmd heater_kw_cmd cryocooler_kw_cmd solar_dust_coat gimbal_az_deg edac_seu_count sel_latched health
tps_integrity repair_parts_needed_t last_power_ratio last_thermal_ratio flare_active cme_eta_ticks in_conjunction
has_active_fault anomaly_code fault_stress recipe_streak orbital_debris_t collision_risk_pct public_beacon
storage_used_t storage_cap_t
""".split())
LIVE_SITE_TELEM_PREFIXES = ("inv_", "dep_")


def lint_vm_text(src: str, expected_entry: str, filename: str = "<source>") -> list[str]:
    """The portal cookbook linter, unchanged in substance, taking text instead of a path."""
    errs = []
    if len(src.encode("utf-8")) > MAX_SOURCE_BYTES:
        errs.append(f"Source exceeds 24,576 bytes ({len(src.encode('utf-8'))} B)")
    try:
        tree = ast.parse(src, filename=filename)
    except SyntaxError as exc:
        return errs + [f"Line {exc.lineno}: syntax error: {exc.msg}"]
    if not any(isinstance(n, ast.FunctionDef) and n.name == expected_entry for n in tree.body):
        errs.append(f"Missing top-level entry point: def {expected_entry}(telem, mem):")
    for node in ast.walk(tree):
        if isinstance(node, FORBIDDEN_NODES):
            errs.append(f"Line {node.lineno}: unsupported VM syntax {type(node).__name__}")
        elif isinstance(node, ast.Compare) and any(isinstance(op, FORBIDDEN_OPS) for op in node.ops):
            errs.append(f"Line {node.lineno}: use == None / != None instead of is / is not")
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, FORBIDDEN_AUG):
            errs.append(f"Line {node.lineno}: augmented {type(node.op).__name__} not supported")
        elif isinstance(node, ast.Import) and any(a.name != "math" for a in node.names):
            errs.append(f"Line {node.lineno}: only 'import math' is permitted")
        elif isinstance(node, ast.ImportFrom):
            errs.append(f"Line {node.lineno}: 'from ... import' not permitted; use 'import math'")
        elif isinstance(node, ast.JoinedStr):
            errs.append(f"Line {node.lineno}: f-strings are not in the VM grammar")
        elif isinstance(node, ast.Tuple):
            errs.append(f"Line {node.lineno}: tuples are not in the VM grammar (return or unpack a list)")
    return errs


def telem_key_errors(src: str, mode: str) -> list[str]:
    """telem['k'] and telem.get('k', ...) reads of keys the live server does not send."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    errs = []
    for node in ast.walk(tree):
        key = None
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "telem" \
                and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            key = node.slice.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" \
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "telem" and node.args \
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            key = node.args[0].value
        if key is None:
            continue
        ok = key in LIVE_FLIGHT_TELEM_KEYS if mode == "flight" else (
            key in LIVE_SITE_TELEM_KEYS or key.startswith(LIVE_SITE_TELEM_PREFIXES))
        if not ok:
            errs.append(f"Line {node.lineno}: telem['{key}'] is not a live {mode} telem key")
    return errs


def lint_vm_source(path: Path, expected_entry: str) -> list[str]:
    return lint_vm_text(path.read_text(encoding="utf-8"), expected_entry, str(path))


# ---------------------------------------------------------------------------
# ops estimator
# ---------------------------------------------------------------------------
class _Estimator:
    def __init__(self, tree: ast.Module):
        self.funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.stack: list[str] = []

    def expr(self, node: ast.AST | None) -> int:
        if node is None:
            return 0
        n = 1
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.funcs \
                and node.func.id not in self.stack:
            n += self.func(node.func.id)
        if isinstance(node, ast.IfExp):
            return n + self.expr(node.test) + max(self.expr(node.body), self.expr(node.orelse))
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.expr_context, ast.operator, ast.cmpop, ast.boolop, ast.unaryop)):
                continue
            n += self.expr(child)
        return n

    def body(self, stmts: list[ast.stmt]) -> int:
        return sum(self.stmt(s) for s in stmts)

    def stmt(self, s: ast.stmt) -> int:
        if isinstance(s, ast.If):
            return 1 + self.expr(s.test) + max(self.body(s.body), self.body(s.orelse))
        if isinstance(s, ast.For):
            iters = UNKNOWN_LOOP_ITERS
            it = s.iter
            if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range":
                args = [a.value if isinstance(a, ast.Constant) and isinstance(a.value, int) else None for a in it.args]
                if args and all(a is not None for a in args):
                    iters = len(range(*args))
            elif isinstance(it, (ast.List, ast.Tuple)):
                iters = len(it.elts)
            return 1 + self.expr(s.iter) + iters * (1 + self.body(s.body)) + self.body(s.orelse)
        if isinstance(s, ast.While):
            return 1 + UNKNOWN_LOOP_ITERS * (1 + self.expr(s.test) + self.body(s.body))
        if isinstance(s, (ast.FunctionDef, ast.Import)):
            return 0
        return 1 + sum(self.expr(c) for c in ast.iter_child_nodes(s) if isinstance(c, ast.expr))

    def func(self, name: str) -> int:
        self.stack.append(name)
        try:
            return self.body(self.funcs[name].body)
        finally:
            self.stack.pop()


def estimate_ops(src: str, entry: str) -> int:
    tree = ast.parse(src)
    est = _Estimator(tree)
    if entry not in est.funcs:
        return 0
    return est.func(entry)


def mem_bytes(mem: dict) -> int:
    """Approximate persistent-mem footprint (JSON size) for twin-side checks."""
    return len(json.dumps(mem, separators=(",", ":"), default=str).encode("utf-8"))


def g0_check(src: str, mode: str = "flight") -> dict:
    """G0 gate result: {passed, errors, ops_estimate, ops_limit, bytes}."""
    entry = "step" if mode == "flight" else "step_site"
    errors = lint_vm_text(src, entry) + telem_key_errors(src, mode)
    ops = 0
    if not any("syntax error" in e for e in errors):
        ops = estimate_ops(src, entry)
        if ops > OPS_LIMIT[mode]:
            errors.append(f"ops estimate {ops} > {OPS_LIMIT[mode]} per {'step' if mode == 'flight' else 'tick'} ({mode})")
    return {"passed": not errors, "errors": errors, "ops_estimate": ops, "ops_limit": OPS_LIMIT[mode],
            "bytes": len(src.encode("utf-8"))}


if __name__ == "__main__":
    p = Path(sys.argv[1])
    entry = sys.argv[2] if len(sys.argv) > 2 else "step"
    result = g0_check(p.read_text(encoding="utf-8"), "flight" if entry == "step" else "site")
    if result["errors"]:
        for msg in result["errors"]:
            print("VM LINT ERROR:", msg)
        sys.exit(1)
    print(f"OK: {p.as_posix()} passes Space Race Python-subset VM checks "
          f"(ops estimate {result['ops_estimate']} <= {result['ops_limit']}, {result['bytes']} B)")
