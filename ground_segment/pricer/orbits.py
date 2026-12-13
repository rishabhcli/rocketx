"""Where can a kit go and live? Live destination selector (read-only, no LLM).

Two kits died at sso_polar (100% collision risk; debris 87 t -> 1,400 t in a Kessler cascade) and LEO
followed (leo_freeflyer 21% -> 100% in ~190 ticks). So the destination is chosen LIVE, per launch:

  for each spaceport and Earth node:
    reachable?   LEO/SSO: a direct surface launch inside the port's azimuth corridor (the server charges only
                 the inclination mismatch). MEO/GEO: a direct launch into a parking node, then a node-to-node
                 transfer whose cost depends on the angle between the two node PLANES (inclination AND
                 ascending node), paid by the upper stage with the kit aboard
    survivable?  live collision_risk_pct below the limit (30%: the kessler stand at 38% kept health 1.0), at the
                 destination and at the parking node the kit waits in for at least one tick

    from ground_segment.pricer.orbits import rank
    rank(catalog, kit_mass_t=10.1)  -> [Candidate(...)], best first; feasible ones carry ok=True

Stage fuel is MEASURED, not assumed: the upper stage's propellant left after our own live ascents (flight_logs),
fitted against the payload carried. The research estimate (20.7 t with a 10.1 t kit) was ~8 t too high.
Transfer cost is the floor of any two-burn transfer between the node orbits (Hohmann with the plane change split
optimally between the burns), plus PHASING_KMS: the server's Lambert transfer between the nodes' actual positions
cost 0.15-0.32 km/s more in a 60-tick departure sweep at tick 6712. Below the floor is impossible ('out_of_reach');
inside the allowance is 'marginal'; neither is ever 'ok'.

Physics: azimuth/inclination from twin.physics.evaluate_earth_azimuth; node shells from twin.physics.EARTH_NODES;
node planes from each catalog node's orbital_elements (inc_deg, lon_asc_node_deg).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

MU = 3.986004418e14
R_E = 6_371_000.0
RISK_LIMIT_PCT = 30.0
G0 = 9.80665
# Starter Lifter Mk-I upper stage (live blueprint bp_starter_lifter_mk1, Upper-S2): dry 9.989 t, hydrolox Isp 463.8 s.
S2_DRY_T = 9.989
S2_ISP_S = 463.79
VE_KMS = S2_ISP_S * G0 / 1000.0
# Upper-stage propellant left at orbit on our live ascents (Esrange az -15 -> sso_polar; flight_logs):
# (flight_id, payload aboard t, propellant_remaining_t). Lower-latitude ports leave a little more (no ~0.26 km/s
# plane change, more rotation), so using these everywhere is conservative. Append new kit flights here.
MEASURED_ASCENTS = (
    ("flt-42761", 0.0, 22.505),     # LM-D-72-0, kit dropped
    ("flt-45410", 10.1, 12.982),    # LM-H-1-0, compute kit bp-38059
    ("flt-46804", 10.1, 12.904),    # LM-H-2-0, compute kit bp-38059
    ("flt-51026", 13.4, 9.528),     # LM-H-3-0, kit + 3.3 t structural_parts
)
MARGIN_KMS = 0.15
PHASING_KMS = 0.30                # Lambert between real node positions vs the two-burn floor (live sweep: +0.15..0.32)
LEO_MAX_ALT_M = 2_000_000.0
DIRECT_PLANE_TOL_DEG = 0.5        # a direct launch must hit the node's inclination within this


def _shells() -> dict[str, tuple[float, float]]:
    from ground_segment.twin.physics import EARTH_NODES
    return dict(EARTH_NODES)


def _fit(points) -> tuple[float, float]:
    """Least-squares line propellant_left = a + b * payload through the measured ascents."""
    xs, ys = [p[1] for p in points], [p[2] for p in points]
    n, mx, my = len(xs), sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if n > 1 and sxx > 0 else 0.0
    return my - b * mx, b


def s2_fuel_left_t(payload_t: float, points=MEASURED_ASCENTS) -> float:
    """Upper-stage propellant left at orbit with this payload aboard, from our measured ascents."""
    a, b = _fit(points)
    return max(0.0, a + b * payload_t)


def stage_dv_kms(kit_mass_t: float, prop_t: float | None = None, dry_t: float = S2_DRY_T) -> float:
    """Upper-stage delta-v left after ascent with the kit still aboard (rocket equation)."""
    prop = s2_fuel_left_t(kit_mass_t) if prop_t is None else prop_t
    return VE_KMS * math.log((dry_t + prop + kit_mass_t) / (dry_t + kit_mass_t))


def hohmann_kms(alt1_m: float, alt2_m: float, plane_deg: float = 0.0) -> tuple[float, float]:
    """(total delta-v km/s, time of flight hours); any plane change is combined with the apoapsis burn."""
    r1, r2 = R_E + alt1_m, R_E + alt2_m
    a = (r1 + r2) / 2
    v1, v2 = math.sqrt(MU / r1), math.sqrt(MU / r2)
    vp, va = math.sqrt(MU * (2 / r1 - 1 / a)), math.sqrt(MU * (2 / r2 - 1 / a))
    dv2 = math.sqrt(va ** 2 + v2 ** 2 - 2 * va * v2 * math.cos(math.radians(plane_deg)))
    return ((vp - v1) + dv2) / 1000.0, math.pi * math.sqrt(a ** 3 / MU) / 3600.0


def transfer_floor_kms(alt1_m: float, alt2_m: float, plane_deg: float) -> float:
    """Cheapest two-burn transfer between circular orbits (Hohmann) with the plane change split optimally
    between the two burns: a lower bound on what the server's Lambert transfer can cost."""
    r1, r2 = R_E + alt1_m, R_E + alt2_m
    a = (r1 + r2) / 2
    v1, v2 = math.sqrt(MU / r1), math.sqrt(MU / r2)
    vp, va = math.sqrt(MU * (2 / r1 - 1 / a)), math.sqrt(MU * (2 / r2 - 1 / a))
    total = math.radians(abs(plane_deg))

    def dv(d1: float) -> float:
        d2 = total - d1
        return (math.sqrt(v1 * v1 + vp * vp - 2 * v1 * vp * math.cos(d1)) +
                math.sqrt(va * va + v2 * v2 - 2 * va * v2 * math.cos(d2)))

    steps = 720
    k = min(range(steps + 1), key=lambda i: dv(total * i / steps))
    lo, hi = total * max(0, k - 1) / steps, total * min(steps, k + 1) / steps
    for _ in range(60):                                   # refine inside the best grid cell
        m1, m2 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if dv(m1) <= dv(m2):
            hi = m2
        else:
            lo = m1
    return min(dv(total * k / steps), dv((lo + hi) / 2)) / 1000.0


def plane_angle_deg(el1: dict, el2: dict) -> float:
    """Angle between two orbit planes from (inc_deg, lon_asc_node_deg): equal inclinations are not equal planes."""
    def normal(el):
        i, o = math.radians(float(el["inc_deg"])), math.radians(float(el["lon_asc_node_deg"]))
        return math.sin(i) * math.sin(o), -math.sin(i) * math.cos(o), math.cos(i)
    d = sum(x * y for x, y in zip(normal(el1), normal(el2)))
    return math.degrees(math.acos(max(-1.0, min(1.0, d))))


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
    status: str                # "ok" | "marginal" | "too_risky" | "out_of_reach" | "no_risk_data" | "no_orbit_data"
    reason: str
    via: str | None = None             # transfer: the parking node the kit waits in
    via_risk_pct: float | None = None
    plane_deg: float | None = None     # transfer: angle between the parking and destination planes

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def _nodes(catalog: dict) -> dict:
    n = catalog.get("nodes") or {}
    return n if isinstance(n, dict) else {x.get("id"): x for x in n if isinstance(x, dict)}


def _ports(catalog: dict) -> list[dict]:
    p = catalog.get("earth_spaceports") or []
    return list(p.values()) if isinstance(p, dict) else [x for x in p if isinstance(x, dict)]


def _elements(node: dict | None) -> dict | None:
    el = (node or {}).get("orbital_elements")
    if isinstance(el, dict) and el.get("inc_deg") is not None and el.get("lon_asc_node_deg") is not None:
        return el
    return None


def _direct(port: dict, inc: float, alt: float) -> tuple[float | None, float]:
    """(best corridor azimuth, plane change km/s the stage pays at launch) into a node shell."""
    from ground_segment.twin.physics import evaluate_earth_azimuth
    lat, lo, hi = float(port["lat_deg"]), float(port["min_azimuth_deg"]), float(port["max_azimuth_deg"])
    az, _, dv_plane_ms = evaluate_earth_azimuth(lat, lo, hi, inc, target_v_orb_ms=math.sqrt(MU / (R_E + alt)))
    return az, dv_plane_ms / 1000.0


def _risk_status(risk, debris, risk_limit, where=""):
    if risk is None:
        return "no_risk_data", f"no live collision risk{where}"
    if risk >= risk_limit:
        return "too_risky", f"live collision risk{where} {risk:.1f}% >= {risk_limit:.0f}% (debris {debris or 0:.1f} t)"
    return None, ""


def assess(port: dict, node_id: str, nodes: dict, kit_mass_t: float, risk_limit: float = RISK_LIMIT_PCT,
           fuel_points=MEASURED_ASCENTS) -> Candidate:
    shells = _shells()
    alt, inc = shells[node_id]
    node = nodes.get(node_id) or {}
    have = stage_dv_kms(kit_mass_t, s2_fuel_left_t(kit_mass_t, fuel_points))
    risk, debris = node.get("collision_risk_pct"), node.get("orbital_debris_t")
    lat, lo, hi = float(port["lat_deg"]), float(port["min_azimuth_deg"]), float(port["max_azimuth_deg"])
    inc_lo, inc_hi = min_inclination(lat, lo, hi)
    if alt <= LEO_MAX_ALT_M:
        az, need = _direct(port, inc, alt)
        if need > have - MARGIN_KMS:
            status, why = "out_of_reach", (f"{port['id']} launches into {inc_lo:.1f}-{inc_hi:.1f} deg; reaching "
                                           f"{inc:.1f} deg needs a {need:.2f} km/s plane change (stage ~{have:.2f})")
        else:
            status, why = "ok", f"direct launch at az {az}" + (f" + {need:.2f} km/s plane change" if need > 0.01 else "")
        if status == "ok":
            rs, rwhy = _risk_status(risk, debris, risk_limit)
            if rs is not None:
                status, why = rs, rwhy
        return Candidate(port["id"], node_id, risk, debris, "direct", round(need, 3), round(have, 3), None, az,
                         status, why)
    return _transfer(port, node_id, nodes, alt, have, risk, debris, risk_limit)


def _transfer(port, node_id, nodes, alt, have, risk, debris, risk_limit) -> Candidate:
    """Direct launch into each parking node the port can reach, then a node-to-node transfer; keep the best."""
    shells = _shells()
    target_el = _elements(nodes.get(node_id))
    order = {"ok": 0, "marginal": 1, "too_risky": 2, "no_risk_data": 3, "out_of_reach": 4, "no_orbit_data": 5}
    best = None
    for pid, (p_alt, p_inc) in shells.items():
        if p_alt > LEO_MAX_ALT_M or pid not in nodes:
            continue
        p_node = nodes[pid]
        p_el = _elements(p_node)
        az, launch_plane = _direct(port, p_inc, p_alt)
        left = have - launch_plane                    # delta-v adds along the burns (rocket equation)
        p_risk, p_debris = p_node.get("collision_risk_pct"), p_node.get("orbital_debris_t")
        if target_el is None or p_el is None:
            c = Candidate(port["id"], node_id, risk, debris, "transfer", 0.0, round(have, 3), None, az,
                          "no_orbit_data", f"no orbital_elements for {node_id if target_el is None else pid}: "
                                           "the transfer plane change is unknown", pid, p_risk, None)
        else:
            plane = plane_angle_deg(p_el, target_el)
            floor = transfer_floor_kms(p_alt, alt, plane)
            _, tof = hohmann_kms(p_alt, alt, 0.0)
            need = floor + PHASING_KMS
            if launch_plane > 0.01:
                need_txt = f"{launch_plane:.2f} km/s launch plane change + "
            else:
                need_txt = ""
            if floor > left:
                status = "out_of_reach"
                why = (f"via {pid}: {need_txt}{floor:.2f} km/s transfer floor ({plane:.1f} deg plane change) "
                       f"> ~{have:.2f} km/s stage with the kit aboard")
            elif need > left - MARGIN_KMS:
                status = "marginal"
                why = (f"via {pid}: transfer {floor:.2f}-{need:.2f} km/s ({plane:.1f} deg plane change) of "
                       f"~{left:.2f} km/s left: inside the phasing/estimate margin")
            else:
                status = "ok"
                why = f"via {pid}: transfer ~{need:.2f} of ~{left:.2f} km/s ({plane:.1f} deg plane change), {tof:.1f} h"
            if status in ("ok", "marginal"):
                rs, rwhy = _risk_status(p_risk, p_debris, risk_limit, f" at parking node {pid}")
                if rs is None:
                    rs, rwhy = _risk_status(risk, debris, risk_limit)
                if rs is not None:
                    status, why = rs, f"via {pid}: {rwhy}"
            c = Candidate(port["id"], node_id, risk, debris, "transfer", round(need + launch_plane, 3),
                          round(have, 3), round(tof, 2), az, status, why, pid, p_risk, round(plane, 2))
        key = (order[c.status], c.dv_need_kms - c.dv_have_kms)
        if best is None or key < best[0]:
            best = (key, c)
    if best is None:
        return Candidate(port["id"], node_id, risk, debris, "transfer", 0.0, round(have, 3), None, None,
                         "no_orbit_data", "no parking node in the catalog")
    return best[1]


def rank(catalog: dict, kit_mass_t: float, ports: list[str] | None = None,
         risk_limit: float = RISK_LIMIT_PCT, fuel_points=MEASURED_ASCENTS) -> list[Candidate]:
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
                out.append(assess(p, nid, nodes, kit_mass_t, risk_limit, fuel_points))
    order = {"ok": 0, "marginal": 1, "too_risky": 2, "no_risk_data": 3, "out_of_reach": 4, "no_orbit_data": 5}
    return sorted(out, key=lambda c: (order[c.status], c.risk_pct if c.risk_pct is not None else 999,
                                      c.dv_need_kms, c.spaceport))


def best(catalog: dict, kit_mass_t: float, **kw) -> Candidate | None:
    r = [c for c in rank(catalog, kit_mass_t, **kw) if c.ok]
    return r[0] if r else None
