"""Where can a kit go and live? Live destination selector (read-only, no LLM).

Two kits died at sso_polar (100% collision risk; debris 87 t -> 1,400 t in a Kessler cascade) and LEO
followed (leo_freeflyer 21% -> 100% in ~190 ticks). So the destination is chosen LIVE, per launch:

  for each spaceport and Earth node:
    reachable?   direct surface launch (LEO/SSO shells) inside the port's azimuth corridor, or a Hohmann
                 transfer (MEO/GEO) from a parking orbit, within the upper stage's delta-v with the kit aboard
    survivable?  live collision_risk_pct below the limit (30%: the kessler stand at 38% kept health 1.0)

    from ground_segment.pricer.orbits import rank
    rank(catalog, kit_mass_t=10.1)  -> [Candidate(...)], best first; feasible ones carry ok=True

Physics: azimuth/inclination from twin.physics.evaluate_earth_azimuth; node shells from twin.physics.EARTH_NODES.
Upper stage after ascent (research/05 table, [L1]): ~9.84 t dry, ~20.7 t hydrolox left, Isp ~450 s (ve 4.41 km/s).
Those are estimates: a candidate within MARGIN_KMS of the limit is marked 'marginal', never 'ok'.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

MU = 3.986004418e14
R_E = 6_371_000.0
RISK_LIMIT_PCT = 30.0
S2_DRY_T, S2_PROP_LEFT_T, VE_KMS = 9.84, 20.7, 4.41   # fits both research/05 points (5.0 and 3.856 km/s)
MARGIN_KMS = 0.15
PARKING_ALT_M = 600_000.0
LEO_MAX_ALT_M = 2_000_000.0
DIRECT_PLANE_TOL_DEG = 0.5        # a direct launch must hit the node's inclination within this


def _shells() -> dict[str, tuple[float, float]]:
    from ground_segment.twin.physics import EARTH_NODES
    return dict(EARTH_NODES)


def stage_dv_kms(kit_mass_t: float, prop_t: float = S2_PROP_LEFT_T, dry_t: float = S2_DRY_T) -> float:
    """Upper-stage delta-v left after ascent with the kit still aboard (rocket equation)."""
    return VE_KMS * math.log((dry_t + prop_t + kit_mass_t) / (dry_t + kit_mass_t))


def hohmann_kms(alt1_m: float, alt2_m: float, plane_deg: float = 0.0) -> tuple[float, float]:
    """(total delta-v km/s, time of flight hours); any plane change is combined with the apoapsis burn."""
    r1, r2 = R_E + alt1_m, R_E + alt2_m
    a = (r1 + r2) / 2
    v1, v2 = math.sqrt(MU / r1), math.sqrt(MU / r2)
    vp, va = math.sqrt(MU * (2 / r1 - 1 / a)), math.sqrt(MU * (2 / r2 - 1 / a))
    dv2 = math.sqrt(va ** 2 + v2 ** 2 - 2 * va * v2 * math.cos(math.radians(plane_deg)))
    return ((vp - v1) + dv2) / 1000.0, math.pi * math.sqrt(a ** 3 / MU) / 3600.0


def min_inclination(lat_deg: float, min_az: float, max_az: float) -> tuple[float, float]:
    """(lowest, highest) inclination a port's azimuth corridor can launch into directly."""
    incs = []
    for i in range(0, 721):
        az = min_az + (max_az - min_az) * i / 720
        c = max(-1.0, min(1.0, math.cos(math.radians(lat_deg)) * math.sin(math.radians(az))))
        incs.append(math.degrees(math.acos(c)))
    return min(incs), max(incs)


@dataclass
class Candidate:
    spaceport: str
    node: str
    risk_pct: float | None
    debris_t: float | None
    route: str                 # "direct" | "transfer"
    dv_need_kms: float
    dv_have_kms: float
    tof_hours: float | None
    launch_az_deg: float | None
    status: str                # "ok" | "marginal" | "too_risky" | "out_of_reach" | "no_risk_data"
    reason: str

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def _nodes(catalog: dict) -> dict:
    n = catalog.get("nodes") or {}
    return n if isinstance(n, dict) else {x.get("id"): x for x in n if isinstance(x, dict)}


def _ports(catalog: dict) -> list[dict]:
    p = catalog.get("earth_spaceports") or []
    return list(p.values()) if isinstance(p, dict) else [x for x in p if isinstance(x, dict)]


def _az_for(lat, min_az, max_az, inc) -> float | None:
    c = math.cos(math.radians(inc)) / max(1e-9, math.cos(math.radians(lat)))
    if abs(c) > 1:
        return None
    for az in (math.degrees(math.asin(c)), 180 - math.degrees(math.asin(c))):
        if min_az <= az <= max_az:
            return round(az, 2)
    return None


def assess(port: dict, node_id: str, node: dict, kit_mass_t: float, risk_limit: float = RISK_LIMIT_PCT) -> Candidate:
    shells = _shells()
    alt, inc = shells[node_id]
    lat, lo, hi = float(port["lat_deg"]), float(port["min_azimuth_deg"]), float(port["max_azimuth_deg"])
    have = stage_dv_kms(kit_mass_t)
    risk, debris = node.get("collision_risk_pct"), node.get("orbital_debris_t")
    inc_lo, inc_hi = min_inclination(lat, lo, hi)
    if alt <= LEO_MAX_ALT_M:
        # Direct: best corridor azimuth (twin solver), plus whatever plane change remains, paid by the stage.
        from ground_segment.twin.physics import evaluate_earth_azimuth
        v_orb = math.sqrt(MU / (R_E + alt))
        az, _, dv_plane_ms = evaluate_earth_azimuth(lat, lo, hi, inc, target_v_orb_ms=v_orb)
        route, tof, need = "direct", None, dv_plane_ms / 1000.0
        if need > have - MARGIN_KMS:
            status, why = "out_of_reach", (f"{port['id']} launches into {inc_lo:.1f}-{inc_hi:.1f} deg; reaching "
                                           f"{inc:.1f} deg needs a {need:.2f} km/s plane change (stage ~{have:.2f})")
        else:
            status, why = "ok", f"direct launch at az {az}" + (f" + {need:.2f} km/s plane change" if need > 0.01 else "")
    else:
        # Transfer: park at the closest achievable inclination, then Hohmann with the leftover plane change.
        park_inc = min(max(inc, inc_lo), inc_hi)
        az = _az_for(lat, lo, hi, park_inc) if inc_lo <= park_inc <= inc_hi else None
        need, tof = hohmann_kms(PARKING_ALT_M, alt, abs(park_inc - inc))
        route = "transfer"
        if need > have:
            status, why = "out_of_reach", f"needs {need:.2f} km/s, stage has ~{have:.2f} with a {kit_mass_t:.1f} t kit"
        elif need > have - MARGIN_KMS:
            status, why = "marginal", f"needs {need:.2f} of ~{have:.2f} km/s (inside the {MARGIN_KMS} km/s estimate margin)"
        else:
            status, why = "ok", f"transfer {need:.2f} of ~{have:.2f} km/s, {tof:.1f} h"
    if status in ("ok", "marginal"):
        if risk is None:
            status, why = "no_risk_data", "no live collision risk for this node"
        elif risk >= risk_limit:
            status, why = "too_risky", f"live collision risk {risk:.1f}% >= {risk_limit:.0f}% (debris {debris or 0:.1f} t)"
    return Candidate(port["id"], node_id, risk, debris, route, round(need, 3), round(have, 3),
                     None if tof is None else round(tof, 2), az, status, why)


def rank(catalog: dict, kit_mass_t: float, ports: list[str] | None = None,
         risk_limit: float = RISK_LIMIT_PCT) -> list[Candidate]:
    """Every (spaceport, Earth node) pair, best first: ok, then marginal, then the rest; lower risk first."""
    nodes = _nodes(catalog)
    shells = _shells()
    out = []
    for p in _ports(catalog):
        if ports and p.get("id") not in ports:
            continue
        if not all(k in p for k in ("lat_deg", "min_azimuth_deg", "max_azimuth_deg")):
            continue
        for nid in shells:
            if nid in nodes:
                out.append(assess(p, nid, nodes[nid], kit_mass_t, risk_limit))
    order = {"ok": 0, "marginal": 1, "too_risky": 2, "no_risk_data": 3, "out_of_reach": 4}
    return sorted(out, key=lambda c: (order[c.status], c.risk_pct if c.risk_pct is not None else 999,
                                      c.dv_need_kms, c.spaceport))


def best(catalog: dict, kit_mass_t: float, **kw) -> Candidate | None:
    r = [c for c in rank(catalog, kit_mass_t, **kw) if c.ok]
    return r[0] if r else None
