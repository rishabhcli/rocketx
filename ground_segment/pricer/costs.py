"""Cash planning shared by the read-only pricer and the daemon. No simulator calls."""
from __future__ import annotations

import math

from ground_segment.desk.pricer import earth_buy_price
from . import store

# This registration is for this match only. Do not infer the BOM of a different blueprint.
COMPUTE_BLUEPRINT = "bp-38059"
COMPUTE_BOM = {"frame_orbital": 1, "compute_cluster": 1, "solar_array": 2, "battery_bank": 1, "radiator": 1}
POWER_BOM = {"frame_orbital": 1, "solar_power_transmitter": 1, "battery_bank": 1, "radiator": 1}
STARTER_BUY_T = {"lox": 415.0, "lch4": 91.0, "lh2": 16.0}


def positive(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and n > 0 else None


def kit_quote(conn, port, bom=COMPUTE_BOM):
    """Insured, local build estimate. Missing prices must not become zero-dollar orders."""
    ports = store.catalog_section(conn, "earth_spaceports") or []
    sp = next((s for s in (ports.values() if isinstance(ports, dict) else ports) if s.get("id") == port), {})
    company = (store.catalog_section(conn, "economy") or {}).get("company", {})
    mods = store.catalog_section(conn, "modules") or []
    if isinstance(mods, list):
        mods = {m["kind"]: m for m in mods if "kind" in m}
    markup = positive(company.get("earth_import_markup"))
    region = positive(sp.get("manufacturing_cost_mult"))
    premium = positive(company.get("hull_insurance_premium"))
    prices = {k: positive(mods.get(k, {}).get("import_cost")) for k in bom}
    if not (markup and region and premium and all(prices.values())):
        return None
    return round(sum(prices[k] * n for k, n in bom.items()) * markup * region * (1 + premium), 2)


def fuel_quote(prices, buys=STARTER_BUY_T, *, conservative=False):
    """Spaceport mids already include the region. Bound exponential impact at the last tonne for R4."""
    if not all(positive(prices.get(c)) and positive(q) for c, q in buys.items()):
        return None
    total = sum(q * earth_buy_price(float(prices[c]), q, c, average_impact=not conservative)
                for c, q in buys.items())
    return math.ceil(total * 100) / 100
