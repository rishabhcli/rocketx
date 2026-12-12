"""Export prices from a /v1/market/macro payload (research/10 §8 step 3).

Imported in-process by the router and the Strategist digest:

    from ground_segment.pricer.prices import export_price, export_prices
    export_price(macro_payload)                        # orbital_compute $/PFLOP-tick now
    export_price(macro_payload, "rare_metals", "pgms") # a commodity on a curve
    export_prices(macro_payload)                       # every curve and commodity

P = P_base / (1 + 0.65 * Q_world / Q_cap(tick)), portal physics §6. If the server
publishes a live price we prefer it; otherwise we compute it from Q_world / Q_cap.
Field names confirmed against the live server on 2026-12-12 (macro.sectors.*); lookups in _curve().
"""
from __future__ import annotations

ELASTICITY = 0.65

CURVES = {
    "beamed_energy": {"p_base": 480.0, "unit": "usd_per_mwh", "q_cap": 115.0},
    "orbital_compute": {"p_base": 620.0, "unit": "usd_per_pflop_tick", "q_cap": 90.0},
    "zero_g_manufacturing": {"p_base": 175_000.0, "unit": "usd_per_t", "q_cap": 62.0},
    "rare_metals": {"p_base": 105_000.0, "unit": "usd_per_t", "q_cap": 135.0},
}
COMMODITY_BASE = {
    "zero_g_manufacturing": {"zero_g_semiconductors": 137_700.0, "zblan_fiber": 175_000.0,
                             "zero_g_biopharma": 241_800.0},
    "rare_metals": {"refined_rare": 58_500.0, "thorium_isotopes": 92_000.0, "pgms": 105_000.0},
}


def curve_price(p_base: float, q_world: float, q_cap: float) -> float:
    return p_base / (1.0 + ELASTICITY * q_world / max(q_cap, 1e-9))


def _first(d: dict, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d[k]
    return None


def _curve(macro: dict, name: str) -> dict | None:
    """Find one curve's numbers in the payload, whatever the exact nesting."""
    containers = (macro.get("sectors"), (macro.get("macro_economy") or {}).get("sectors"), macro,
                  _first(macro, "curves", "demand", "demand_curves", "exports"))
    for container in (c for c in containers if isinstance(c, dict)):
        c = container.get(name) if isinstance(container, dict) else None
        if isinstance(c, dict):
            # live (confirmed): tick_world_supply, demand_capacity, clearing_price_usd, base_price_usd
            return {"q_world": _first(c, "tick_world_supply", "q_world", "Q_world", "world_supply", "supply"),
                    "q_cap": _first(c, "demand_capacity", "q_cap", "Q_cap", "capacity"),
                    "price": _first(c, "clearing_price_usd", "price", "p", "current_price", "price_usd"),
                    "p_base": _first(c, "base_price_usd", "p_base", "base_price", "P_base")}
    return None


def export_price(macro: dict, curve: str = "orbital_compute", commodity: str | None = None,
                 extra_q: float = 0.0) -> float | None:
    """Current price on one curve (or one commodity on it). extra_q = tonnes/units we'd add now.

    Returns None when the curve isn't in the payload, so callers never act on a guess.
    """
    c = _curve(macro or {}, curve)
    if c is None:
        return None
    base = CURVES[curve]["p_base"] if c["p_base"] is None else float(c["p_base"])
    if commodity:
        base = COMMODITY_BASE.get(curve, {}).get(commodity, base)
    if c["q_world"] is None or c["q_cap"] is None:
        # Only a published price is available: use it (scaled for a commodity on an index curve).
        if c["price"] is None or extra_q:
            return None
        scale = base / (CURVES[curve]["p_base"] if c["p_base"] is None else float(c["p_base"]))
        return float(c["price"]) * scale
    return curve_price(base, float(c["q_world"]) + extra_q, float(c["q_cap"]))


def crowding(macro: dict, curve: str) -> float | None:
    """Q_world / Q_cap: how crowded an export is (lower = better to enter)."""
    c = _curve(macro or {}, curve)
    if not c or c["q_world"] is None or not c["q_cap"]:
        return None
    return float(c["q_world"]) / float(c["q_cap"])


def export_prices(macro: dict) -> dict:
    """Everything the digest shows: per curve price and crowding, plus per commodity prices."""
    out = {}
    for name in CURVES:
        p = export_price(macro, name)
        if p is None:
            continue
        out[name] = {"price": round(p, 2), "unit": CURVES[name]["unit"], "crowding": crowding(macro, name)}
        for com in COMMODITY_BASE.get(name, {}):
            out[name].setdefault("commodities", {})[com] = round(export_price(macro, name, com), 2)
    return out
