"""Kit data, the kit table and the kit readiness check (research/10 §8 steps 1-2, research/05 §8).

The revenue kit: frame_orbital + compute_cluster + solar_array + battery_bank + radiator
(+ comms_relay if needed), registered with register_blueprint and built packed + insured.

Module numbers come from GET /v1/catalog (public). Catalog field names are [CONFIRM]
against /v1/schema; every lookup is in parse_modules(). Sizing targets the Earth-buildable
bus of research/05 §8 ([T3]/[T4]): ~122.4 kW rated solar, ~103.2 kW P_rad_cap, >= 94.4 kWh.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

KIT_KINDS = ("frame_orbital", "compute_cluster", "solar_array", "battery_bank", "radiator", "comms_relay")
PAYLOAD_LIMIT_T = 13.5          # LEO class (spec); S2 ignition T/W >= 0.873 > 0.85 [A1]
CASH_LIMIT_FRAC = 0.40          # research/05 §8.1 (c)
INSURANCE_PREMIUM = 0.08
TARGET_SOLAR_KW = 122.4         # [T3] cliff: 300 m2 at an ASSUMED 0.408 kW/m2
TARGET_RAD_CAP_KW = 103.2       # [T3] cliff: 220 m2 at an ASSUMED 0.469 kW/m2
TARGET_BATT_KWH = 94.4          # [T4] one physical LEO eclipse
SOLAR_CLIFF_M2, RADIATOR_CLIFF_M2 = 300.0, 220.0


@dataclass
class ModuleSpec:
    kind: str
    dry_mass_t: float | None = None
    cost_usd: float | None = None
    power_kw: float | None = None           # + generation / - draw
    heat_rejection_kw: float | None = None
    battery_kwh: float | None = None
    area_m2: float | None = None
    vacuum_only: bool = False
    heat_gen_kw: float | None = None
    raw: dict = field(default_factory=dict)


def _f(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return None


def parse_modules(catalog: dict | list) -> dict[str, ModuleSpec]:
    """Find the 27 modules in a /v1/catalog payload (or its 'modules' section)."""
    mods = catalog
    if isinstance(catalog, dict):
        mods = catalog.get("modules") or catalog.get("module_catalog") or catalog
    items = mods.items() if isinstance(mods, dict) else ((m.get("kind") or m.get("id") or m.get("name"), m)
                                                         for m in mods if isinstance(m, dict))
    out = {}
    for kind, m in items:
        if not isinstance(m, dict) or kind not in KIT_KINDS:
            continue
        out[kind] = ModuleSpec(
            kind=kind,
            # live catalog (confirmed): mass_t, import_cost, power_gen_kw, power_draw_kw, heat_reject_kw,
            # heat_gen_kw, storage_kwh
            dry_mass_t=_f(m, "mass_t", "dry_mass_t", "dry_mass"),
            cost_usd=_f(m, "import_cost", "build_cost_usd", "cost_usd", "cost", "price_usd"),
            power_kw=(_f(m, "power_gen_kw") or 0) - (_f(m, "power_draw_kw") or 0)
            if ("power_gen_kw" in m or "power_draw_kw" in m) else _f(m, "power_kw", "power_output_kw", "rated_kw"),
            heat_rejection_kw=_f(m, "heat_reject_kw", "heat_rejection_kw", "p_rad_cap_kw", "rejection_kw"),
            battery_kwh=_f(m, "storage_kwh", "capacity_kwh", "battery_kwh"),
            area_m2=_f(m, "area_m2", "panel_area_m2"),
            vacuum_only=bool(m.get("vacuum_only", False)),
            heat_gen_kw=_f(m, "heat_gen_kw"),
            raw=m)
    return out


def size_counts(specs: dict[str, ModuleSpec], comms: int = 0) -> dict[str, int]:
    """Module counts that reach the [T3]/[T4] targets without crossing the vacuum_only cliff."""
    def need(kind, attr, target, cliff_area=None):
        s = specs.get(kind)
        per = abs(getattr(s, attr) or 0) if s else 0
        if per <= 0:
            return 1
        n = math.ceil(target / per)
        if cliff_area and s.area_m2:
            n = min(n, int(cliff_area // s.area_m2))
        return max(1, n)
    return {"frame_orbital": 1, "compute_cluster": 1,
            "solar_array": need("solar_array", "power_kw", TARGET_SOLAR_KW, SOLAR_CLIFF_M2),
            "radiator": need("radiator", "heat_rejection_kw", TARGET_RAD_CAP_KW, RADIATOR_CLIFF_M2),
            "battery_bank": need("battery_bank", "battery_kwh", TARGET_BATT_KWH),
            "comms_relay": comms}


@dataclass
class KitPlan:
    counts: dict[str, int]
    mass_t: float | None
    cost_usd: float | None
    insured_cost_usd: float | None
    solar_kw: float | None
    rad_cap_kw: float | None
    batt_kwh: float | None
    vacuum_only: list[str]
    missing: list[str]
    kits_per_launch: int | None
    mass_ok: bool | None
    cash_ok: bool | None
    cash_usd: float | None

    def bus_command(self, node: str) -> str:
        return (f"python3 research/calc/plan_math.py bus --solar-kw {self.solar_kw or 0:.1f} "
                f"--rad-cap-kw {self.rad_cap_kw or 0:.1f} --batt-kwh {self.batt_kwh or 0:.1f} --node {node}")


def plan(specs: dict[str, ModuleSpec], counts: dict[str, int], cash_usd: float | None = None,
         cost_mult: float = 1.0) -> KitPlan:
    """cost_mult = earth_import_markup x home manufacturing_cost_mult (live: 1.25 x 0.92 at Esrange)."""
    missing = [k for k, n in counts.items() if n and k not in specs]
    def total(attr):
        vals = [(getattr(specs[k], attr), n) for k, n in counts.items() if n and k in specs]
        if missing or any(v is None for v, _ in vals):
            return None
        return sum(v * n for v, n in vals)
    def part(kind, attr):
        s = specs.get(kind)
        v = getattr(s, attr) if s else None
        return None if v is None else abs(v) * counts.get(kind, 0)
    mass, cost = total("dry_mass_t"), total("cost_usd")
    cost = None if cost is None else cost * cost_mult
    insured = None if cost is None else cost * (1 + INSURANCE_PREMIUM)
    return KitPlan(
        counts=counts, mass_t=mass, cost_usd=cost, insured_cost_usd=insured,
        solar_kw=part("solar_array", "power_kw"), rad_cap_kw=part("radiator", "heat_rejection_kw"),
        batt_kwh=part("battery_bank", "battery_kwh"),
        vacuum_only=[k for k, n in counts.items() if n and k in specs and specs[k].vacuum_only],
        missing=missing,
        kits_per_launch=None if not mass else int(PAYLOAD_LIMIT_T // mass),
        mass_ok=None if mass is None else mass <= PAYLOAD_LIMIT_T,
        cash_ok=None if insured is None or cash_usd is None else insured <= CASH_LIMIT_FRAC * cash_usd,
        cash_usd=cash_usd)


def table(p: KitPlan, company: str = "<Company>", destination: str = "leo_return") -> str:
    """The 10-line kit table for the operational notes (research/10 §8 step 1)."""
    def fmt(v, unit="", nd=2):
        return "[CONFIRM]" if v is None else f"{v:,.{nd}f}{unit}"
    ok = lambda b: "[CONFIRM]" if b is None else ("PASS" if b else "FAIL")  # noqa: E731
    lines = [
        "| Item | Value | Check |",
        "| --- | --- | --- |",
        "| Modules | " + ", ".join(f"{k} x{n}" for k, n in p.counts.items() if n) + " | " +
        ("missing: " + ", ".join(p.missing) if p.missing else "all in catalog") + " |",
        f"| Kit dry mass | {fmt(p.mass_t, ' t')} | <= {PAYLOAD_LIMIT_T} t at S2 T/W >= 0.85: {ok(p.mass_ok)} |",
        f"| Kits per launch | {p.kits_per_launch if p.kits_per_launch is not None else '[CONFIRM]'} | "
        f"total payload <= {PAYLOAD_LIMIT_T} t; each kit needs its own step_site |",
        f"| Build cost | ${fmt(p.cost_usd, '', 0)} | catalog; readback after register_blueprint |",
        f"| Insured build cost (+8%) | ${fmt(p.insured_cost_usd, '', 0)} | <= 40% of cash "
        f"(${fmt(None if p.cash_usd is None else p.cash_usd * CASH_LIMIT_FRAC, '', 0)}): {ok(p.cash_ok)} |",
        f"| Solar / P_rad_cap / battery | {fmt(p.solar_kw, ' kW', 1)} / {fmt(p.rad_cap_kw, ' kW', 1)} / "
        f"{fmt(p.batt_kwh, ' kWh', 1)} | targets {TARGET_SOLAR_KW} / {TARGET_RAD_CAP_KW} / {TARGET_BATT_KWH} |",
        f"| vacuum_only modules | {', '.join(p.vacuum_only) or 'none'} | must be none to build on Earth: "
        f"{'PASS' if not p.vacuum_only else 'FAIL'} |",
        f"| Destination node | {destination} | to S5 with the blueprint id (site program envelope); "
        f"GEO pays ~1.46x LEO if S2 has the delta-v after deploy (research/05 §8) |",
        f"| Build options | packed: true, insured: true, label {company}-Compute-01 | 45% RUD payout; insure when p_fail > 0.178 |",
        f"| Duty check | `{p.bus_command('leo')}` | then --node geo |",
    ]
    return "\n".join(lines)


def blueprint_action(counts: dict[str, int], name: str = "compute-bus-1", modules_format: str = "list") -> dict:
    """register_blueprint action. The `modules` format is [CONFIRM] in /v1/schema:
    'list' = ["solar_array", "solar_array", ...]; 'counts' = {"solar_array": 2, ...};
    'objects' = [{"kind": "solar_array", "count": 2}, ...]."""
    body = {k: n for k, n in counts.items() if n and k != "frame_orbital"}
    if modules_format == "counts":
        modules = body
    elif modules_format == "objects":
        modules = [{"kind": k, "count": n} for k, n in body.items()]
    else:
        modules = [k for k, n in body.items() for _ in range(n)]
    return {"kind": "register_blueprint", "name": name, "frame": "frame_orbital", "modules": modules}


def register_curl(action: dict, attempt: int = 1) -> str:
    """A dev: key curl to run by hand (research/13 §5.2; only the daemon sends actions automatically)."""
    batch = {"idempotency_key": f"dev:kit-blueprint:{attempt}", "actions": [action]}
    return ("curl -fsS -X POST \"$SPACERACE_API_URL/v1/company/actions\" "
            "-H \"Authorization: Bearer $SPACERACE_API_TOKEN\" -H 'Content-Type: application/json' "
            f"-d '{json.dumps(batch, separators=(',', ':'))}'")


@dataclass(frozen=True)
class Readiness:
    go: bool
    reasons: list[str]


def readiness(g2_g3_at_kit_mass: bool, site_runs_passed: int, insured_cost_usd: float | None,
              cash_usd: float | None) -> Readiness:
    """research/05 §8.1: the kit flies on flight 1 unless (a), (b) or (c) holds. NO-GO -> admin mission drop-kit."""
    reasons = []
    if not g2_g3_at_kit_mass:
        reasons.append("(a) ascent at kit mass has not passed G2/G3 (S2)")
    if site_runs_passed < 4:
        reasons.append(f"(b) site program has {site_runs_passed}/4 passing autonomy-stand runs (S5)")
    if insured_cost_usd is None or cash_usd is None:
        reasons.append("(c) kit cost or cash unknown")
    elif insured_cost_usd > CASH_LIMIT_FRAC * cash_usd:
        reasons.append(f"(c) kit ${insured_cost_usd:,.0f} > 40% of cash ${cash_usd:,.0f}")
    return Readiness(go=not reasons, reasons=reasons)
