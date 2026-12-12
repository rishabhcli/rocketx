#!/usr/bin/env python3
"""Planning calculations for the Space Race research docs.

Planning math only. This file makes no network calls, reads no token, and
contains no flight software, site software or vehicle simulator. It turns the
published formulas into the "(calc)" numbers quoted in research/00, 02, 03,
05, 12, 13 and 14. Each printed block has a label such as "[C2]"; the docs
cite that label.

Sources: resources/official-portal-offline.md (physics, comms, thermal,
economy and VM limits) and the model prices in research/14 §1. A value marked
ASSUMED is not published. Replace it with the live /v1/catalog value at connection
(research/08 §3) and re-run.

Usage:
  python3 research/calc/plan_math.py                 # every section, deterministic
  python3 research/calc/plan_math.py --only C,T      # only these section families
  python3 research/calc/plan_math.py azimuth --help  # Launch azimuth per LEO node from whoami (research/05 §6)
  python3 research/calc/plan_math.py bus --help      # Compute-bus check (research/05 §8)
  python3 research/calc/plan_math.py pads --help     # second-pad pick from the catalog (research/02 §3)

Families: E economy, C comms, T thermal/power, A ascent, B booster,
D docking, R reentry, P powered descent, O orbits, S swarm cost,
K kit on flight 1, L spent-S2 probe and departure search, W weather check.
K, L and W print after S so the earlier output lines never move.
"""
import argparse
import json
import math
import sys

# ---------------------------------------------------------------------------
# Published constants (resources/official-portal-offline.md)
# ---------------------------------------------------------------------------
G0 = 9.80665
MU_E = 3.986004418e14          # m^3/s^2
MU_E_KM = 398_600.4418         # km^3/s^2
MU_MOON_KM = 4_904.8695
MU_SUN_KM = 1.32712440018e11
R_E = 6_371_000.0              # flight-engine Earth radius, m
AU_KM = 149_597_870.7
TICK_S = 31_104.0              # one tick = 8.64 sim hours
TICK_H = 8.64
V_EQ = 465.1                   # m/s, equatorial rotation speed
ATM_TOP = 110_000.0            # m
H_SCALE = 8_400.0              # m
RHO0 = 1.225                   # kg/m^3
K_SG = 1.7415e-4               # Sutton-Graves constant, Earth
V_CIRC_TABLE = 7_772.5         # m/s, Earth V_CIRC column (reentry default uses 1.03x)
DISH_RATE = 129.6              # deg/tick, exactly as in the visibility formula
DISH_HALF = 118.0              # deg, half-width of the pass cone
DISH_MBPS = 150.0
BW_CAP_KBPS = 500_000.0
KBPS_PER_PFLOP = 1_200.0
BEACON_KBPS = 8.0
CLUSTER_KWE = 180.0
CLUSTER_PFLOPS = 4.5
RAD_NORM = 9.190e9             # = 309.6 K ** 4
CAP_SOLAR_M2, CAP_RAD_M2, CAP_CARGO_T = 300.0, 220.0, 80.0   # vacuum_only cliff
S1_ENGINE_KN, S1_N, S1_PROP_T, S1_EPS = 890.0, 9, 410.0, 16.0
S2_ENGINE_KN, S2_N, S2_PROP_T, S2_EPS = 580.0, 2, 110.0, 78.0
MIN_THROTTLE = 0.32

# ---------------------------------------------------------------------------
# ASSUMED values (not published; replace from /v1/catalog or a $0 readback)
# ---------------------------------------------------------------------------
SOLAR_KW_PER_M2 = 0.408        # ASSUMED: 1361 W/m^2 x 30 % cell efficiency at 1 AU
RAD_KW_PER_M2 = 0.469          # ASSUMED: P_rad_cap per m^2 = 0.9 x 5.670e-8 x 309.6^4 / 1000
FAIRING_T = 2.0                # ASSUMED fairing mass, t
DV_TO_LEO = 9_400.0            # ASSUMED vacuum-equivalent dv to a 155 x 400 km orbit, m/s
PHOBOS_R_M, DEIMOS_R_M = 11_100.0, 6_200.0   # ASSUMED radii (real-world values)

SECTIONS = []


def section(family):
    def wrap(fn):
        SECTIONS.append((family, fn))
        return fn
    return wrap


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def angdiff(a, b):
    return abs((a - b + 180.0) % 360.0 - 180.0)


def period_h(a_km, mu_km=MU_E_KM):
    return 2.0 * math.pi * math.sqrt(a_km ** 3 / mu_km) / 3600.0


def export_price(base, q_world, q_cap):
    """Earth export demand curve: P = P_base / (1 + 0.65 * Q_world / Q_cap)."""
    return base / (1.0 + 0.65 * q_world / q_cap)


def isp_vac(base_isp, eps):
    en = clamp(math.log(eps / 8.0) / math.log(15.0), 0.0, 1.0)
    return base_isp * (0.91 + 0.13 * en)


def eta_p(p_amb_pa, eps):
    return max(0.20, 1.0 - clamp((p_amb_pa / 101_325.0) * (0.045 + 0.0072 * eps), 0.0, 0.72))


def dry_floor(m_prop, tank_frac, thrust_total_kn, n_eng, eps, reusable):
    m_eng = max(thrust_total_kn / 1150.0, 0.08 * n_eng)
    m_reu = min(4.5, 0.6 + 0.012 * m_prop) if reusable else 0.0
    return max(0.6, m_prop * tank_frac + m_eng + 0.004 * (eps - 8) + m_reu + 0.45)


def earth_rho(h_asl):
    """Elevation-shifted barometric density (nominal atm_disp = 1)."""
    h = max(0.0, h_asl)
    if h >= ATM_TOP:
        return 0.0
    h_eff = (1.04 if h < 12_000.0 else 0.90) * H_SCALE
    tau = clamp((ATM_TOP - h) / 6000.0, 0.0, 1.0)
    return RHO0 * math.exp(-h / h_eff) * tau


def rho_to_alt(rho):
    """Inverse of earth_rho above 12 km and below the 104 km taper."""
    return 0.90 * H_SCALE * math.log(RHO0 / rho)


S1_DRY = dry_floor(S1_PROP_T, 0.048, S1_N * S1_ENGINE_KN, S1_N, S1_EPS, True)
S2_DRY = dry_floor(S2_PROP_T, 0.075, S2_N * S2_ENGINE_KN, S2_N, S2_EPS, False)
S1_ISP_VAC = isp_vac(378.0, S1_EPS)
S2_ISP_VAC = isp_vac(455.0, S2_EPS)
S1_ETA_SL = eta_p(101_325.0, S1_EPS)


# ---------------------------------------------------------------------------
# E  Economy
# ---------------------------------------------------------------------------
def pass_fraction_one_dish():
    return 2.0 * DISH_HALF / 360.0


def compute_revenue(n_clusters, pass_frac, duty, q_rival=0.0, q_cap=90.0):
    q_own = n_clusters * CLUSTER_PFLOPS * duty * pass_frac
    price = export_price(620.0, q_own + q_rival, q_cap)
    return q_own * price, price


@section("E")
def e1_export_prices():
    print("== [E1] Earth export demand curves P = P_base / (1 + 0.65 Q/Q_cap)")
    print("  orbital_compute ($620/PFLOP-tick, Q_cap 90 at start):")
    for q in (4.5, 13.5, 22.5, 45, 90, 180):
        p = export_price(620, q, 90)
        print(f"    Q_world={q:6.1f}  price=${p:6.1f}  nominal one-cluster revenue/tick=${CLUSTER_PFLOPS * p:7.0f}")
    print("  beamed_energy ($480/MWh, Q_cap 115):", ", ".join(
        f"Q={q}: ${export_price(480, q, 115):.1f}" for q in (1, 10, 57.5, 115, 230)))
    print("  zblan_fiber ($175k/t, Q_cap 62 start, ~223 end):", ", ".join(
        f"Q={q}: ${export_price(175000, q, 62):,.0f}/${export_price(175000, q, 223):,.0f}" for q in (5, 31, 62, 124)))
    print("  pgms ($105k/t, Q_cap 135 start, ~432 end):", ", ".join(
        f"Q={q}: ${export_price(105000, q, 135):,.0f}/${export_price(105000, q, 432):,.0f}" for q in (5, 50, 135)))


@section("E")
def e2_compute_revenue():
    f1 = pass_fraction_one_dish()
    print("== [E2] Compute revenue per cluster per tick = PFLOPs x duty x junction x pass fraction x price")
    print(f"  one dish: pass fraction {f1:.4f}; two dishes >= 124 deg apart: 1.0000 (see [C1], [C2])")
    rows = (("nominal duty 1.0", 1.0), ("GEO Earth-build cap, duty 0.66 [T3]", 0.66),
            ("LEO Earth-build cap, duty 0.449 [T3]", 0.449))
    for label, duty in rows:
        r1, p1 = compute_revenue(1, f1, duty)
        r2, p2 = compute_revenue(1, 1.0, duty)
        print(f"  {label:38s} one dish ${r1:7.0f}/tick (price ${p1:5.1f})   two dishes ${r2:7.0f}/tick (price ${p2:5.1f})")
    r_rival, _ = compute_revenue(1, 1.0, 1.0, q_rival=22.5)
    print(f"  with 22.5 PFLOP/tick of rival supply, two dishes, duty 1.0: ${r_rival:.0f}/tick")


@section("E")
def e3_dish_payback():
    f1 = pass_fraction_one_dish()
    print("== [E3] Second ground dish payback (dish $250k; pad + dish $900k; pad operational 12 ticks after build)")
    print("  price self-consistent with own supply; rival supply 0 unless stated")
    for duty in (1.0, 0.66):
        for q_rival in (0.0, 22.5):
            for n in (1, 2, 3):
                r1, _ = compute_revenue(n, f1, duty, q_rival)
                r2, _ = compute_revenue(n, 1.0, duty, q_rival)
                gain = r2 - r1
                print(f"  duty {duty:4.2f} rival {q_rival:4.1f}  {n} cluster(s): +${gain:7.0f}/tick  "
                      f"dish payback {250_000 / gain:6.1f} ticks  pad+dish payback {900_000 / gain:7.1f} ticks")


@section("E")
def e4_credit():
    print("== [E4] Credit cost: 2% origination + 0.00015/tick")
    for ticks in (100, 300, 600, 1800, 3600, 7200, 16200):
        simple = 0.02 + 0.00015 * ticks
        comp = 1.02 * math.exp(0.00015 * ticks) - 1
        print(f"  {ticks:5d} ticks ({ticks / 60:5.1f} min at 1 tick/s): simple {simple * 100:6.1f}%  compounding {comp * 100:7.1f}%")
    print("  rule: a draw pays back only if (project return per tick / principal) > 0.00015 + 0.02 / payback_ticks;")
    print(f"  at a 600-tick payback the hurdle is {(0.00015 + 0.02 / 600) * 100:.4f}% of principal per tick")


@section("E")
def e5_insurance():
    print("== [E5] Insurance: +8% premium, 45% RUD payout")
    print(f"  breakeven failure probability = 0.08 / 0.45 = {0.08 / 0.45:.3f}; insure only when p_fail > 0.178")


def rfp_ask_floor(cost, p_deliver, margin=0.15, bond=0.10, carry_ticks=0):
    """Smallest ask with EV >= margin * cost when the bond is lost on failure."""
    carry = bond * 0.00015 * carry_ticks
    denom = p_deliver - bond * (1.0 - p_deliver) - carry
    return math.inf if denom <= 0 else (1.0 + margin) * cost / denom


@section("E")
def e6_rfp_floor():
    print("== [E6] RFP ask floor = (1+m) * C_fulfil / (p_d - 0.10 (1 - p_d) - 0.10 * 0.00015 * carry_ticks)")
    print("  bond 10% of ask (ASSUMED base), m = 0.15; bid only if floor <= ceiling; clamp to [0.35, 1.00] x ceiling")
    ceiling = 1_000_000.0
    for cost in (200_000.0, 300_000.0, 500_000.0):
        cells = []
        for p_d in (0.95, 0.80, 0.60):
            floor = rfp_ask_floor(cost, p_d, carry_ticks=1200)
            ask = clamp(floor, 0.35 * ceiling, ceiling)
            cells.append(f"p_d {p_d:.2f}: floor ${floor / 1e3:6.0f}k -> ask {ask / ceiling * 100:5.1f}%"
                         + ("" if floor <= ceiling else " NO BID"))
        print(f"  ceiling $1.0M, cost ${cost / 1e3:.0f}k | " + " | ".join(cells))


@section("E")
def e7_orbital_propellant():
    print("== [E7] Propellant economics: Earth buy multiplier and orbital value V_orbit = P_ask_earth + C_flight / payload_t")
    k = 0.00026
    for label, q in (("lox 415 t", 415.0), ("lch4 91 t", 91.0), ("lh2 16 t", 16.0)):
        end = math.exp(k * q)
        avg = (end - 1.0) / (k * q)
        print(f"  {label:10s}: ask = mid x 1.07 x impact; impact at the last tonne x{end:.4f}, average over the buy x{avg:.4f} "
              f"-> total x{1.07 * end:.4f} or x{1.07 * avg:.4f} of mid (which one: CONFIRM on the first fuel receipt)")
    print("  lift cost per tonne C_flight / payload (C_flight = propellant + expended S2 + pad fees; measure from receipts):")
    for c_flight in (0.5e6, 1.0e6, 2.5e6):
        cells = "  ".join(f"{p:4.1f} t: ${c_flight / p:9,.0f}/t" for p in (10.0, 13.5, 20.0))
        print(f"    C_flight ${c_flight / 1e6:3.1f}M -> {cells}")
    print("  Earth-lifted propellant is worth ~C_flight/payload in orbit, 10-100x any Earth spot price; the portal's")
    print("  depot tariff example (lox $1,400/t, lh2 $4,800/t) can only be undercut by in-space supply, not by Earth lift")


@section("E")
def e8_match_length():
    print("== [E8] Match length scenarios at 1 tick/s")
    for label, ticks in (("spec default", 10080), ("4.5 h scenario", 16200), ("6.75 h extended scenario", 24300)):
        print(f"  {label}: {ticks} ticks = {ticks * TICK_H / 24 / 365.25:.1f} sim years = {ticks / 3600:.2f} h")


# ---------------------------------------------------------------------------
# C  Comms
# ---------------------------------------------------------------------------
@section("C")
def c1_one_dish():
    print("== [C1] One ground dish: pass fraction")
    print(f"  analytic: 2 x {DISH_HALF:.0f} / 360 = {pass_fraction_one_dish():.4f}")
    print(f"  129.6 x 25 = {DISH_RATE * 25:.0f} = 9 x 360, so a fixed target sees 25 dish phases 14.4 deg apart:")
    counts = {}
    for i in range(1440):
        off = i * 0.25
        hits = sum(angdiff(off + DISH_RATE * t, 0.0) <= DISH_HALF + 1e-9 for t in range(25))
        counts[hits] = counts.get(hits, 0) + 1
    mean = sum(k * v for k, v in counts.items()) / 1440 / 25
    print("   " + ", ".join(f"{k}/25 ticks in view for {v / 1440 * 100:.1f}% of phases" for k, v in sorted(counts.items()))
          + f"; mean {mean:.4f}")
    t_geo = period_h(42_164.0)
    t_leo = period_h(6_778.0)
    geo_rate = 360.0 * TICK_H / t_geo
    leo_rate = (360.0 * TICK_H / t_leo) % 360.0
    rel_geo = geo_rate - DISH_RATE
    print(f"  geo_ring: period {t_geo:.4f} h -> {geo_rate:.3f} deg/tick; relative drift {rel_geo:.3f} deg/tick")
    print(f"    -> {2 * DISH_HALF / rel_geo:.0f} ticks in view, {(360 - 2 * DISH_HALF) / rel_geo:.0f} ticks out, "
          f"cycle {360 / rel_geo:.0f} ticks (ASSUMED: target longitude = node mean longitude)")
    print(f"  leo_return: period {t_leo * 60:.2f} min -> {leo_rate:.1f} deg/tick mod 360; relative {leo_rate - DISH_RATE:.1f} deg/tick (quasi-random)")


def union_coverage(sep_deg):
    sep = min(sep_deg % 360.0, 360.0 - sep_deg % 360.0)
    return min(360.0, 2 * DISH_HALF + sep) / 360.0


@section("C")
def c2_two_dishes():
    print("== [C2] Two dishes: union coverage = min(360, 236 + separation) / 360")
    for sep in (0, 30, 60, 90, 110, 124, 150, 180):
        print(f"  separation {sep:3d} deg: {union_coverage(sep) * 100:6.2f}%")
    print("  full coverage needs separation >= 124 deg; 180 deg leaves 56 deg of margin on both sides")


def pass_kbps(r_au, relay=False):
    bw_raw = DISH_MBPS * 1000.0 / (max(0.015, r_au) ** 2 * 400.0)
    floor = 25_000.0 if r_au <= 0.02 else 80.0
    return clamp(bw_raw * (1.35 if relay else 1.0), floor, BW_CAP_KBPS)


@section("C")
def c3_friis():
    print("== [C3] Friis pass bandwidth and the compute downlink cap min(raw, kbps/1200)")
    for label, r in (("Earth orbit (r clamps to 0.015 AU)", 0.0), ("Moon 0.00257 AU", 0.00257),
                     ("0.10 AU", 0.10), ("0.2635 AU", 0.2635), ("0.50 AU", 0.50), ("Mars 1.0 AU", 1.0), ("Mars 2.5 AU", 2.5)):
        k = pass_kbps(r)
        print(f"  {label:36s} {k:12,.0f} kbps -> cap {k / KBPS_PER_PFLOP:9.3f} PFLOPs")
    r_bind = math.sqrt(DISH_MBPS * 1000.0 / (CLUSTER_PFLOPS * KBPS_PER_PFLOP * 400.0))
    print(f"  one 4.5-PFLOP cluster becomes downlink-capped beyond {r_bind:.4f} AU "
          f"({math.sqrt(1.35) * r_bind:.4f} AU with relay boost)")
    print(f"  low_rate_beacon {BEACON_KBPS:.0f} kbps -> {BEACON_KBPS / KBPS_PER_PFLOP:.4f} PFLOPs: no revenue outside passes")


@section("C")
def c4_light_lag():
    print("== [C4] Round-trip light lag = ceil(2 * light_time_s / 31104) ticks")
    for label, km in (("LEO 400 km", 400.0), ("GEO", 35_786.0), ("Moon", 384_400.0), ("Mars 1.5 AU", 1.5 * AU_KM)):
        lt = km / 299_792.458
        print(f"  {label:12s}: one-way {lt:9.3f} s -> {math.ceil(2 * lt / TICK_S)} tick")
    print(f"  lag stays 1 tick out to {TICK_S / 2 * 299_792.458 / AU_KM:.1f} AU (0 only if the server treats Earth orbit as lt = 0)")


# ---------------------------------------------------------------------------
# T  Thermal and power bus
# ---------------------------------------------------------------------------
def louver(t):
    return clamp((t - 268.0) / 18.0, 0.045, 1.0)


def q_rad(p_rad_cap_kw, t_bus, t_sink):
    return p_rad_cap_kw * louver(t_bus) * (t_bus ** 4 - t_sink ** 4) / RAD_NORM


def q_mli(m_proxy, t_bus, t_env):
    return (0.011 + 0.00075 * m_proxy) * (t_bus - t_env)


def junction(t):
    if t < 218.0 or t > 385.0:
        return 0.0
    return 1.0 if t <= 335.0 else (385.0 - t) / 50.0


def t_steady(heat_kw, p_rad_cap_kw, t_sink, m_proxy=0.0, t_env=None):
    """Bus temperature where Q_rad + Q_mli = heat (bisection)."""
    lo, hi = t_sink + 1e-6, 2000.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        out = q_rad(p_rad_cap_kw, mid, t_sink) + (q_mli(m_proxy, mid, t_env) if t_env is not None else 0.0)
        if out < heat_kw:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


@section("T")
def t1_rejection_factor():
    print("== [T1] Radiator rejection factor F = louver(T) * (T^4 - T_sink^4) / 9.190e9 ; Q_rad = P_rad_cap * F")
    print(f"  9.190e9 = {RAD_NORM ** 0.25:.1f} K ^ 4, so P_rad_cap is the rejection at 309.6 K into a 0 K sink")
    sinks = (195.0, 212.0, 245.0, 255.0, 265.0)
    print("  T_bus \\ T_sink " + " ".join(f"{s:7.0f}" for s in sinks))
    for tb in (280.0, 290.0, 300.0, 310.0, 320.0, 335.0, 345.0):
        print(f"  {tb:5.0f} K (louver {louver(tb):.3f}) " + " ".join(f"{q_rad(1.0, tb, s):7.3f}" for s in sinks))


@section("T")
def t2_rad_cap_needed():
    print("== [T2] P_rad_cap needed per 100 kW of bus heat")
    for label, ts in (("LEO sunlit worst (265 K)", 265.0), ("LEO sunlit mid (255 K)", 255.0),
                      ("LEO umbra (195 K)", 195.0), ("GEO worst (212 K)", 212.0)):
        print(f"  {label:26s} hold 335 K: {100.0 / q_rad(1.0, 335.0, ts):6.1f} kW   hold 320 K: {100.0 / q_rad(1.0, 320.0, ts):6.1f} kW")


@section("T")
def t3_earth_build_cap():
    print("== [T3] Earth-built bus at the vacuum_only cliff (solar <= 300 m^2, radiator <= 220 m^2, cargo <= 80 t)")
    solar_kw = CAP_SOLAR_M2 * SOLAR_KW_PER_M2
    rad_cap = CAP_RAD_M2 * RAD_KW_PER_M2
    print(f"  ASSUMED {SOLAR_KW_PER_M2} kW/m^2 solar and {RAD_KW_PER_M2} kW/m^2 radiator -> "
          f"{solar_kw:.1f} kW rated solar, P_rad_cap {rad_cap:.1f} kW")
    for label, sunlit, ts in (("LEO", 0.66, 265.0), ("LEO mid sink", 0.66, 255.0), ("GEO", 0.98, 212.0)):
        d_pow = min(1.5, solar_kw * sunlit / CLUSTER_KWE)
        q335 = q_rad(rad_cap, 335.0, ts)
        d_th = min(1.5, q335 / CLUSTER_KWE)
        d = min(d_pow, d_th)
        print(f"  {label:12s} sunlit {sunlit:.2f} T_sink {ts:.0f} K: power duty {d_pow:.3f}, thermal duty {d_th:.3f} "
              f"(rejects {q335:.1f} kW at 335 K) -> duty {d:.3f} = {CLUSTER_PFLOPS * d:.2f} PFLOPs")
    for kw_m2 in (0.30, 0.408, 0.50):
        print(f"  sensitivity: solar {kw_m2:.3f} kW/m^2 -> LEO power duty {CAP_SOLAR_M2 * kw_m2 * 0.66 / CLUSTER_KWE:.3f}, "
              f"GEO {CAP_SOLAR_M2 * kw_m2 * 0.98 / CLUSTER_KWE:.3f}")
    need_leo = CLUSTER_KWE / 0.66 / SOLAR_KW_PER_M2
    need_geo = CLUSTER_KWE / 0.98 / SOLAR_KW_PER_M2
    print(f"  full 180 kWe needs {need_leo:.0f} m^2 solar in LEO or {need_geo:.0f} m^2 in GEO (both above the 300 m^2 cliff)")
    print(f"  duty 1.5 (270 kWe, 6.75 PFLOPs) needs {270 / 0.98 / SOLAR_KW_PER_M2:.0f} m^2 solar and "
          f"P_rad_cap {270 / q_rad(1.0, 335.0, 212.0):.0f} kW in GEO: vacuum-built buses only")
    for label, sunlit, ts in (("LEO", 0.66, 265.0), ("GEO", 0.98, 212.0)):
        d = min(solar_kw * sunlit, q_rad(rad_cap, 330.0, ts)) / CLUSTER_KWE
        print(f"  operating margin: hold 330 K (5 K below the derate) -> {label} duty {d:.3f} = {CLUSTER_PFLOPS * d:.2f} PFLOPs")


@section("T")
def t4_battery():
    print("== [T4] Battery sizing for one 180 kWe cluster at duty 1.0")
    t_leo_min = period_h(6_778.0) * 60.0
    for label, sunlit in (("LEO", 0.66), ("GEO worst", 0.96), ("GEO typical", 0.98)):
        per_tick = CLUSTER_KWE * (1 - sunlit) * TICK_H
        print(f"  {label:12s} conservative per-tick umbra bound 180 x {1 - sunlit:.2f} x 8.64 h = {per_tick:6.1f} kWh")
    print(f"  one physical LEO eclipse: 0.34 x {t_leo_min:.1f} min = {0.34 * t_leo_min:.1f} min -> "
          f"{CLUSTER_KWE * 0.34 * t_leo_min / 60:.1f} kWh")
    print("  if the sim averages sunlit fraction within a tick, the battery only covers avg generation < draw")


# ---------------------------------------------------------------------------
# A  Ascent (starter lifter, Earth)
# ---------------------------------------------------------------------------
def lifter_dv(payload_t, s1_reserve_t=0.0, fairing_t=FAIRING_T):
    m0 = S1_PROP_T + S1_DRY + S2_PROP_T + S2_DRY + payload_t + fairing_t
    dv1 = S1_ISP_VAC * G0 * math.log(m0 / (m0 - (S1_PROP_T - s1_reserve_t)))
    m2 = S2_PROP_T + S2_DRY + payload_t
    dv2 = S2_ISP_VAC * G0 * math.log(m2 / (m2 - S2_PROP_T))
    return m0, dv1, dv2


@section("A")
def a1_lifter():
    s1f, s2f = S1_N * S1_ENGINE_KN, S2_N * S2_ENGINE_KN
    print(f"== [A1] Starter Lifter Mk-I estimates (S1 9x890 kN eps16 reusable; S2 2x580 kN eps78; fairing {FAIRING_T} t ASSUMED)")
    print(f"  S1 dry {S1_DRY:.1f} t, Isp_vac {S1_ISP_VAC:.1f} s, Isp_SL {S1_ISP_VAC * S1_ETA_SL:.1f} s, "
          f"sea-level thrust {s1f * S1_ETA_SL:.0f} kN, burn {S1_PROP_T * 1e3 / (s1f * 1e3 / (S1_ISP_VAC * G0)):.0f} s")
    mdot2 = s2f * 1e3 / (S2_ISP_VAC * G0)
    print(f"  S2 dry {S2_DRY:.1f} t, Isp_vac {S2_ISP_VAC:.1f} s, mdot {mdot2:.1f} kg/s, burn {S2_PROP_T * 1e3 / mdot2:.0f} s")
    for payload in (0.0, 5.0, 10.0, 13.5, 20.0, 25.0):
        m0, dv1, dv2 = lifter_dv(payload)
        m2_fair = S2_PROP_T + S2_DRY + payload + FAIRING_T
        print(f"  payload {payload:5.1f} t: liftoff {m0:5.0f} t, T/W_SL {s1f * S1_ETA_SL / (m0 * G0):.2f}, "
              f"S2 ignition T/W {s2f / (m2_fair * G0):.3f} with fairing ({s2f / ((m2_fair - FAIRING_T) * G0):.3f} without), "
              f"vacuum dv {dv1:.0f}+{dv2:.0f}={dv1 + dv2:.0f} m/s")
    for reserve in (0.0, 10.0):
        _, dv1, dv2 = lifter_dv(13.5, reserve)
        print(f"  13.5 t payload, S1 landing reserve {reserve:4.1f} t: vacuum dv {dv1 + dv2:.0f} m/s "
              f"(margin {dv1 + dv2 - DV_TO_LEO:+.0f} vs ASSUMED {DV_TO_LEO:.0f} m/s need)")
    for tw in (0.80, 0.85):
        print(f"  S2 ignition T/W {tw:.2f} with fairing caps payload at {s2f / (tw * G0) - S2_PROP_T - S2_DRY - FAIRING_T:.1f} t")


@section("A")
def a2_atmosphere():
    print("== [A2] Earth atmosphere (rho = 1.225 exp(-h/H_eff) tau; H_eff 8736 m below 12 km, 7560 m above; tau tapers above 104 km)")
    for h in (0, 5e3, 10e3, 11_999.0, 12_001.0, 20e3, 30e3, 40e3, 60e3, 80e3, 95e3, 104e3, 108e3, 110e3, 112e3):
        rho = earth_rho(h)
        print(f"  h_asl {h / 1e3:7.3f} km: rho {rho:10.3e} kg/m^3, p {101_325.0 * rho / RHO0:10.3e} Pa")
    print("  density drops 19% in one step at 12 km (H_eff switch); a twin must copy this")


@section("A")
def a3_fairing():
    print("== [A3] Fairing jettison: Q and unfaired q_dot = k_SG sqrt(rho/1.5) v^3 (RUD above 280 kW/m^2)")
    for h in (50e3, 60e3, 80e3, 95e3, 104e3, 112e3):
        rho = earth_rho(h)
        cells = []
        for v in (2000.0, 2500.0, 3000.0, 3500.0):
            q = 0.5 * rho * v * v
            qdot = K_SG * math.sqrt(rho / 1.5) * v ** 3
            cells.append(f"v {v:4.0f}: Q {q:9.1f} Pa, q_dot {qdot / 1e3:7.1f} kW/m^2")
        print(f"  {h / 1e3:5.0f} km | " + " | ".join(cells))
    print("  alt_m >= 112 km is above atm_top for any pad elevation (h_asl >= alt_m), so jettison there sees rho = 0")


@section("A")
def a4_s2_hold():
    print("== [A4] S2 altitude hold: sin(pitch) = (a_r_cmd + mu/r^2 - v_t^2/r) / a_T")
    for h_km in (100.0, 130.0, 160.0):
        r = R_E + h_km * 1e3
        g = MU_E / r ** 2
        cells = [f"{v / 1e3:.1f}:{g - v * v / r:5.2f}" for v in (2000.0, 2500.0, 3000.0, 4000.0, 5000.0, 6000.0, 7000.0, 7800.0)]
        print(f"  h {h_km:5.0f} km, mu/r^2 {g:.3f}: g_eff by v_t (km/s:m/s^2) " + "  ".join(cells))
    r = R_E + 100e3
    g = MU_E / r ** 2
    for tw in (0.80, 0.87, 0.89, 0.95, 0.99):
        a_t = tw * G0
        if g > a_t:
            print(f"  S2 T/W {tw:.2f} at 100 km: hold needs v_t >= {math.sqrt(r * (g - a_t)):6.0f} m/s inertial (pitch +90 deg at that speed)")
        else:
            print(f"  S2 T/W {tw:.2f} at 100 km: a_T {a_t:.3f} > mu/r^2 {g:.3f}, so it can hold altitude at any v_t")
    mdot2 = S2_N * S2_ENGINE_KN * 1e3 / (S2_ISP_VAC * G0)
    m_start = (S2_PROP_T + S2_DRY + 13.5 + FAIRING_T) * 1e3
    for t in (0, 60, 120, 240, 360, 420):
        m = m_start - mdot2 * t - (FAIRING_T * 1e3 if t >= 60 else 0.0)
        print(f"  13.5 t payload, t+{t:3d} s into S2 burn (fairing off at ~60 s ASSUMED): a_T {S2_N * S2_ENGINE_KN * 1e3 / m:6.2f} m/s^2")


@section("A")
def a5_orbit_targets():
    print("== [A5] Orbit insertion targets (flight-engine R = 6371 km)")
    min_peri = ATM_TOP + 35e3
    for target_alt in (0.0, 400e3):
        t_alt = max(target_alt, ATM_TOP + 35e3)
        print(f"  target_alt_m {target_alt / 1e3:5.0f} km -> target_alt {t_alt / 1e3:.0f} km, apoapsis must stay < {4 * t_alt / 1e3:.0f} km")
    rp, ra = R_E + 155e3, R_E + 400e3
    a = 0.5 * (rp + ra)
    e = (ra - rp) / (ra + rp)
    v_a = math.sqrt(MU_E * (2 / ra - 1 / a))
    print(f"  min_safe_peri {min_peri / 1e3:.0f} km; plan SECO at peri >= 155 km, e < 0.15. 155 x 400 km orbit: e = {e:.4f}, "
          f"circularize at apoapsis dv {math.sqrt(MU_E / ra) - v_a:.0f} m/s")
    print("  catalog leo_return a = 6778 km implies R = 6378 km; flight-engine 400 km is r = 6771 km (7 km lower)")


@section("A")
def a7_twin_sanity_values():
    print("== [A7] Twin sanity-test expected values (research/05 §11 tests T-01..T-12; nominal dispersions = 1.0)")
    print(f"  T-01 rho(110.000 km) = {earth_rho(110e3):.1f}, rho(115 km) = {earth_rho(115e3):.1f}: drag must be exactly 0 at or above atm_top")
    print(f"  T-02 rho(104 km) = {earth_rho(104e3):.6e}, rho(108 km) = {earth_rho(108e3):.6e} (tau = 1/3)")
    print(f"  T-03 rho(11.999 km) = {earth_rho(11_999.0):.6f}, rho(12.001 km) = {earth_rho(12_001.0):.6f} (H_eff switch)")
    print(f"  T-04 Isp_vac(378, eps 16) = {isp_vac(378.0, 16.0):.4f} s; Isp_vac(455, eps 78) = {isp_vac(455.0, 78.0):.4f} s")
    print(f"  T-05 eta_p(p 101325, eps 16) = {eta_p(101_325.0, 16.0):.4f}; eta_p(p 101325, eps 78) = {eta_p(101_325.0, 78.0):.4f}; "
          f"eta_p(p 0) = {eta_p(0.0, 16.0):.4f}")
    f_sl = S1_N * S1_ENGINE_KN * eta_p(101_325.0, 16.0)
    mdot_sl = f_sl * 1e3 / (S1_ISP_VAC * eta_p(101_325.0, 16.0) * G0)
    mdot_vac = S1_N * S1_ENGINE_KN * 1e3 / (S1_ISP_VAC * G0)
    print(f"  T-06 S1 F_max at sea level {f_sl:.2f} kN; mdot {mdot_sl:.2f} kg/s at sea level = {mdot_vac:.2f} kg/s in vacuum "
          f"(F and Isp both scale by eta_p)")
    print(f"  T-07 F at throttle 0.10 equals F at 0.32 (floor); throttle 0.0 gives F = 0")
    print(f"  T-08 dry floor S1 {S1_DRY:.4f} t, S2 {S2_DRY:.4f} t")
    f_ratio = 12.5 / 4.8
    cd_base = clamp(0.34 / math.sqrt(f_ratio), 0.14, 0.34)

    def cd(mach, attached=True):
        trans = 0.28 * math.exp(-((mach - 1.05) / 0.32) ** 2)
        sup = 0.13 / math.sqrt(max(0.3, mach * mach - 0.85)) if mach > 1.25 else 0.0
        return (cd_base + trans + sup) * (1.0 if attached else 2.75)

    print(f"  T-09 fairing 4.8 x 12.5 m: A_ref {math.pi * 2.4 ** 2:.3f} m^2, f {f_ratio:.4f}, C_d_base {cd_base:.4f}; "
          f"C_d(M 0.5) {cd(0.5):.4f}, C_d(M 1.05) {cd(1.05):.4f}, C_d(M 2.0) {cd(2.0):.4f}, unfaired x2.75")
    r = R_E + 400e3
    v_c = math.sqrt(MU_E / r)
    rp, ra = R_E + 155e3, R_E + 400e3
    a = 0.5 * (rp + ra)
    v_p = math.sqrt(MU_E * (2 / rp - 1 / a))
    print(f"  T-10 vis-viva: r {r:.0f} m, v_r 0, v_t {v_c:.3f} m/s -> e 0, apo = peri = 400000 m; "
          f"r {rp:.0f} m, v_r 0, v_t {v_p:.3f} m/s -> peri 155000 m, apo 400000 m, e {(ra - rp) / (ra + rp):.6f}")
    print(f"  T-11 coast above 110 km with throttle 0: |dE/E| <= 1e-8 after one orbit ({2 * math.pi * math.sqrt(r ** 3 / MU_E) / 0.5:.0f} RK4 steps of 0.5 s)")
    print(f"  T-12 evaluate_earth_azimuth(28.57, 35.0, 120.0, 51.64) == (45.0, 288.83, 3.95); "
          f"surface gravity mu/R^2 = {MU_E / R_E ** 2:.4f} m/s^2 (not g0)")


@section("A")
def a8_calibration_sensitivity():
    print("== [A8] Twin-vs-HITL calibration sensitivities (what a known model error does to the trace)")
    base = lifter_dv(13.5)
    for label, kw in (("S2 dry +0.5 t", "s2"), ("fairing +1.0 t (S1 portion only)", "fair"), ("payload +1.0 t", "pay")):
        if kw == "s2":
            m2 = S2_PROP_T + S2_DRY + 0.5 + 13.5
            dv2 = S2_ISP_VAC * G0 * math.log(m2 / (m2 - S2_PROP_T))
            d = (base[1] + dv2) - (base[1] + base[2])
        elif kw == "fair":
            d = sum(lifter_dv(13.5, fairing_t=FAIRING_T + 1.0)[1:2]) - base[1]
        else:
            d = sum(lifter_dv(14.5)[1:]) - sum(base[1:])
        print(f"  {label:40s}: vacuum dv {d:+6.1f} m/s")
    print(f"  max_q_limit 52 vs 54 kPa: throttle-bucket target 0.85 x limit = 44.2 vs 45.9 kPa (read telem max_q_limit_pa)")
    print(f"  radius 6371 vs 6378 km: same r reads 7.0 km apart in alt_m; g at 400 km {MU_E / (R_E + 400e3) ** 2:.4f} "
          f"vs {MU_E / (6_378_000.0 + 400e3) ** 2:.4f} m/s^2")
    print(f"  pad elevation 100 m: h_asl = alt_m + 100 -> rho x{math.exp(-100 / (1.04 * H_SCALE)):.4f} near the ground")


@section("A")
def a6_ops_budget():
    print("== [A6] Flight VM budget: 4,000 ops/step, 12,000,000 ops/flight, dt 0.5 s")
    for t_s in (600, 900, 1200, 1500, 1800, 3000):
        steps = t_s / 0.5
        print(f"  {t_s:5d} s flight = {steps:6.0f} steps -> mean ops/step cap {min(4000.0, 12e6 / steps):6.0f}")
    print("  the per-flight cap binds only beyond 1,500 s at the full 4,000 ops/step")


# ---------------------------------------------------------------------------
# B  Booster recovery (standalone stand state: 62 km, 95 km downrange, v_r +380, v_t rel 1550 m/s)
# ---------------------------------------------------------------------------
def booster_aref(m_prop_t):
    return clamp(6.5 + 0.045 * m_prop_t, 7.0, 28.0)


@section("B")
def b1_booster_drag():
    print("== [B1] Booster drag: Cd 1.15, A_ref = clamp(6.5 + 0.045 m_prop_s1_t, 7, 28) m^2")
    print("  A_ref reading 1 (stage capacity 410 t): %.2f m^2; reading 2 (fuel left): 7.00 m^2 for <= 11 t" % booster_aref(S1_PROP_T))
    for reserve in (5.0, 10.0, 20.0):
        m = (S1_DRY + reserve) * 1e3
        for label, area in (("capacity", booster_aref(S1_PROP_T)), ("fuel-left", booster_aref(reserve))):
            beta = m / (1.15 * area)
            vt = [math.sqrt(2 * m * G0 / (earth_rho(h) * 1.15 * area)) for h in (0.0, 5e3, 10e3)]
            print(f"  reserve {reserve:4.1f} t, A_ref {label:9s} {area:5.2f} m^2: beta {beta:6.0f} kg/m^2, "
                  f"terminal v at 0/5/10 km {vt[0]:4.0f}/{vt[1]:4.0f}/{vt[2]:4.0f} m/s")


@section("B")
def b2_booster_q():
    print("== [B2] Booster Q limit 72 kPa (plan 85% = 61.2 kPa): velocity ceiling and Allen-Eggers peak-Q bound")
    for h in (40e3, 30e3, 25e3, 20e3, 15e3, 10e3, 5e3):
        print(f"  {h / 1e3:4.0f} km: v_max {math.sqrt(2 * 61_200.0 / earth_rho(h)):6.0f} m/s")
    g = 9.64
    h_apex = 62e3 + 380.0 ** 2 / (2 * g)
    v_vert = math.sqrt(2 * g * (h_apex - 40e3))
    v_e = math.hypot(1550.0, v_vert)
    sin_g = v_vert / v_e
    h_eff = 0.90 * H_SCALE
    print(f"  stand state: apex {h_apex / 1e3:.1f} km; at 40 km v {v_e:.0f} m/s, flight-path angle {math.degrees(math.asin(sin_g)):.1f} deg")
    for reserve in (5.0, 10.0):
        m = (S1_DRY + reserve) * 1e3
        for label, area in (("capacity", booster_aref(S1_PROP_T)), ("fuel-left", booster_aref(reserve))):
            beta = m / (1.15 * area)
            q_peak = beta * sin_g * v_e ** 2 / (2 * math.e * h_eff)
            v_ok = math.sqrt(61_200.0 * 2 * math.e * h_eff / (beta * sin_g))
            dv = max(0.0, v_e - v_ok)
            m_burn = m * (1 - math.exp(-dv / (S1_ISP_VAC * G0))) / 1e3
            verdict = ("no entry burn needed" if dv == 0.0 else
                       f"entry burn to {v_ok:5.0f} m/s: dv {dv:4.0f} m/s, {m_burn:4.1f} t propellant")
            print(f"  reserve {reserve:4.1f} t A_ref {label:9s}: peak Q {q_peak / 1e3:6.1f} kPa -> {verdict}")


@section("B")
def b3_booster_thrust():
    f1 = S1_ENGINE_KN * S1_ETA_SL
    print(f"== [B3] Booster thrust at sea level: one engine {f1:.1f} kN, at min throttle 0.32 {f1 * MIN_THROTTLE:.1f} kN")
    for reserve in (3.0, 5.0, 10.0):
        m = (S1_DRY + reserve) * 1e3
        w = m * G0
        cells = []
        for n in (1, 3):
            a_net = n * f1 * 1e3 / m - G0
            cells.append(f"{n} eng: T/W min {n * f1 * 1e3 * MIN_THROTTLE / w:4.2f} max {n * f1 * 1e3 / w:4.2f}, stop from "
                         + "/".join(f"{v ** 2 / (2 * a_net):5.0f}" for v in (100.0, 200.0, 300.0)) + " m")
        print(f"  reserve {reserve:4.1f} t (m {m / 1e3:4.1f} t), hover throttle 1 eng {w / (f1 * 1e3):.2f} | " + " | ".join(cells)
              + "  (stop distance from 100/200/300 m/s, drag ignored)")
    m = (S1_DRY + 5.0) * 1e3
    v_term = math.sqrt(2 * m * G0 / (RHO0 * 1.15 * booster_aref(S1_PROP_T)))
    a_net = f1 * 1e3 / m - G0
    dv = v_term * (1 + G0 / a_net)
    print(f"  landing burn from terminal {v_term:.0f} m/s on one engine: dv ~{dv:.0f} m/s -> "
          f"{m * (1 - math.exp(-dv / (S1_ISP_VAC * S1_ETA_SL * G0))) / 1e3:.1f} t propellant (5 t reserve, capacity A_ref)")


@section("B")
def b4_booster_impact():
    g = 9.64
    t_up = 380.0 / g
    h_apex = 62e3 + 380.0 ** 2 / (2 * g)
    t_down = math.sqrt(2 * h_apex / g)
    x = 95e3 + 1550.0 * (t_up + t_down)
    print("== [B4] Booster ballistic impact from the standalone stand state (vacuum, flat Earth, g 9.64 m/s^2)")
    print(f"  apex {h_apex / 1e3:.1f} km at {t_up:.0f} s; fall {t_down:.0f} s; impact ~{x / 1e3:.0f} km downrange (drag shortens it)")
    print("  ASDS window 20-680 km contains it with no boostback; RTLS (pad_error <= 1.5 km) needs ~1,550 m/s reversal")
    m = (S1_DRY + 20.0) * 1e3
    dv = 1550.0 + 650.0
    print(f"  RTLS boostback ~{dv:.0f} m/s ASSUMED -> {m * (1 - math.exp(-dv / (S1_ISP_VAC * G0))) / 1e3:.1f} t of propellant: choose ASDS")


# ---------------------------------------------------------------------------
# D  Docking (Clohessy-Wiltshire, -Y V-bar)
# ---------------------------------------------------------------------------
@section("D")
def d1_docking():
    n = math.sqrt(MU_E_KM / 6_778.0 ** 3)
    print("== [D1] Docking: CW in the Hill frame, |a| <= 0.45 m/s^2, Isp 290 s, capture <= 2.2 m, <= 0.45 m/s, cone <= 18 deg, <= 900 s")
    print(f"  mean motion at 400 km n = {n:.4e} rad/s; n * 900 s = {n * 900:.3f} rad")
    print(f"  CW accel from a 100 m radial offset 3 n^2 x = {3 * n * n * 100:.2e} m/s^2 (vs 0.45 authority)")
    print(f"  cone limit at range 2.2 m: |x| <= {2.2 * math.sin(math.radians(18)):.3f} m with y <= {-2.2 * math.cos(math.radians(18)):.3f} m")
    v_f, r_f, a_b, v_cr = 0.15, 2.0, 0.05, 1.5

    def v_cmd(r):
        return min(v_cr, math.sqrt(v_f ** 2 + 2 * a_b * max(0.0, r - r_f)))

    for r0 in (50.0, 100.0, 300.0, 1000.0):
        steps = 20000
        dr = (r0 - r_f) / steps
        t = sum(dr / v_cmd(r_f + (i + 0.5) * dr) for i in range(steps))
        print(f"  approach from {r0:6.0f} m (v_cmd = min(1.5, sqrt(0.15^2 + 2*0.05*(r-2)))): {t:6.0f} s")
    for m_t in (10.0, 20.0, 50.0):
        print(f"  RCS propellant per 1 m/s at {m_t:4.0f} t: {m_t * 1e3 * (1 - math.exp(-1.0 / (290 * G0))):5.2f} kg")


# ---------------------------------------------------------------------------
# R  Reentry
# ---------------------------------------------------------------------------
def ablation_bound(beta, r_n, a_s, v_e, sin_g, h_eff):
    """Ablator used on a ballistic Allen-Eggers entry (kg), integrated over density."""
    total = 0.0
    lo, hi = math.log(1e-9), math.log(5.0)
    steps = 4000
    dl = (hi - lo) / steps
    for i in range(steps):
        rho = math.exp(lo + (i + 0.5) * dl)
        v = v_e * math.exp(-rho * h_eff / (2 * beta * sin_g))
        if v < 50.0:
            break
        q = K_SG * math.sqrt(rho / r_n) * v ** 3
        if q > 140_000.0:
            dt = h_eff * (rho * dl) / (rho * v * sin_g)
            total += (q - 140_000.0) * a_s / 1.8e7 * dt
    return total


@section("R")
def r1_ballistic():
    v_e = 1.03 * V_CIRC_TABLE
    gam = math.radians(3.5)
    sin_g = math.sin(gam)
    h_eff = 0.90 * H_SCALE
    a_peak = v_e ** 2 * sin_g / (2 * math.e * h_eff)
    print(f"== [R1] Ballistic reentry bound (Allen-Eggers) at the stand default: v_E 1.03 x 7772.5 = {v_e:.0f} m/s, -3.5 deg")
    print(f"  peak deceleration {a_peak:.1f} m/s^2 = {a_peak / G0:.2f} g (limit 14.5 g); peak heating at v = {v_e * math.exp(-1 / 6):.0f} m/s")
    for d in (3.0, 4.0, 5.0):
        r_n = max(0.5, 0.45 * d)
        a_s = math.pi * (d / 2) ** 2
        for m_t in (4.0, 8.0, 14.0):
            beta = m_t * 1e3 / (1.35 * a_s)
            rho_s = beta * sin_g / (3 * h_eff)
            q_pk = K_SG * math.sqrt(rho_s / r_n) * (v_e * math.exp(-1 / 6)) ** 3
            abl = ablation_bound(beta, r_n, a_s, v_e, sin_g, h_eff)
            print(f"  D {d:.0f} m, {m_t:4.1f} t: beta {beta:5.0f} kg/m^2, peak q {q_pk / 1e3:6.0f} kW/m^2 at "
                  f"{rho_to_alt(rho_s) / 1e3:4.1f} km, ablator used ~{abl:5.0f} kg")
    print("  every ballistic case exceeds 220 kW/m^2: carry ablator >= 2x the figure above, or fly lift-up (see [R2])")


@section("R")
def r2_glide():
    print("== [R2] Equilibrium glide: D/m = (g - v^2/r) / (L/D)_eff, Q = (D/m) beta, rho = 2Q/v^2 (beta 300, R_n 1.8)")
    r = R_E + 60e3
    g = MU_E / r ** 2
    for ld in (0.2, 0.3, 0.5):
        cells = []
        for v in (7500.0, 7000.0, 6000.0, 5000.0, 4000.0):
            need = g - v * v / r
            q_dyn = need / ld * 300.0
            rho = 2 * q_dyn / (v * v)
            qdot = K_SG * math.sqrt(rho / 1.8) * v ** 3
            cells.append(f"{v / 1e3:.1f} km/s: {qdot / 1e3:4.0f} kW/m^2 @ {rho_to_alt(rho) / 1e3:4.1f} km")
        print(f"  (L/D)_eff {ld:.1f} | " + " | ".join(cells))
    print("  (L/D)_eff = (L/D)_max x (aoa/30) x cos(bank); C_D_belly = 1.35 + 0.95 |aoa|/30 lowers beta at high aoa")
    print("  chutes land <= 14.0 t on Earth; touchdown <= 8.0 m/s")


# ---------------------------------------------------------------------------
# P  Powered descent
# ---------------------------------------------------------------------------
@section("P")
def p1_touchdown():
    print("== [P1] Touchdown limits: 7.5 m/s if g0 >= 0.05; else clamp(0.45 v_esc, 1.2, 4.5) and anchor_grapple below 40 m")
    for label, g0, r_m in (("Phobos (R ASSUMED 11.1 km)", 0.0057, PHOBOS_R_M), ("Deimos (R ASSUMED 6.2 km)", 0.0030, DEIMOS_R_M),
                           ("NEA g0 1e-4, R 0.5 km", 1e-4, 500.0), ("NEA g0 6.29e-3, R 5 km", 6.29e-3, 5000.0)):
        v_esc = math.sqrt(2 * g0 * r_m)
        print(f"  {label:28s}: v_esc {v_esc:6.2f} m/s -> touchdown <= {clamp(0.45 * v_esc, 1.2, 4.5):.2f} m/s")
    v_llo = math.sqrt(MU_MOON_KM / (1737.4 + 100.0)) * 1e3
    print(f"  Moon (g0 1.625): touchdown <= 7.5 m/s; LLO 100 km circular speed {v_llo:.0f} m/s is the dv floor for descent")
    print("  slope <= 28 deg after divert; divert_cmd_ms 0-12 only below 800 m")


# ---------------------------------------------------------------------------
# O  Orbits and transfers
# ---------------------------------------------------------------------------
def hohmann(r1, r2, mu=MU_E_KM):
    a = 0.5 * (r1 + r2)
    v1 = math.sqrt(mu / r1)
    vp = math.sqrt(mu * (2 / r1 - 1 / a))
    va = math.sqrt(mu * (2 / r2 - 1 / a))
    v2 = math.sqrt(mu / r2)
    tof_h = math.pi * math.sqrt(a ** 3 / mu) / 3600.0
    return vp - v1, va, v2, tof_h


@section("O")
def o1_leo_geo():
    print("== [O1] LEO -> GEO Hohmann (r2 42,164 km), plane change at apogee")
    for label, r1, inc in (("leo_return 400 km, 51.64 deg", 6_778.0, 51.64), ("leo_freeflyer 560 km, 28.5 deg", 6_938.0, 28.5),
                           ("leo_equatorial 400 km, 2.5 deg", 6_778.0, 2.5)):
        dv1, va, v2, tof = hohmann(r1, 42_164.0)
        di = math.radians(abs(inc - 0.2))
        dv2 = math.sqrt(va ** 2 + v2 ** 2 - 2 * va * v2 * math.cos(di))
        dv2_flat = v2 - va
        print(f"  {label:31s}: tof {tof:.3f} h ({tof / TICK_H:.2f} ticks), dv {dv1:.3f} + {dv2:.3f} = {dv1 + dv2:.3f} km/s "
              f"(coplanar {dv1 + dv2_flat:.3f})")


@section("O")
def o2_tli():
    r1, r_moon = 6_778.0, 384_400.0
    dv1, _, _, tof = hohmann(r1, r_moon)
    print("== [O2] Trans-lunar injection from 400 km")
    print(f"  Hohmann: tof {tof:.1f} h ({tof / TICK_H:.1f} ticks), dv {dv1:.3f} km/s")

    def tof_to_moon(r_a):
        a = 0.5 * (r1 + r_a)
        e = (r_a - r1) / (r_a + r1)
        cos_e = (1 - r_moon / a) / e
        ea = math.acos(clamp(cos_e, -1.0, 1.0))
        return (ea - e * math.sin(ea)) / math.sqrt(MU_E_KM / a ** 3) / 3600.0

    lo, hi = r_moon, 5e6
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if tof_to_moon(mid) > 72.0:
            lo = mid
        else:
            hi = mid
    r_a = 0.5 * (lo + hi)
    a = 0.5 * (r1 + r_a)
    dv72 = math.sqrt(MU_E_KM * (2 / r1 - 1 / a)) - math.sqrt(MU_E_KM / r1)
    print(f"  72 h transfer: apogee {r_a:,.0f} km, dv {dv72:.3f} km/s ({(dv72 - dv1) * 1e3:+.0f} m/s vs Hohmann)")


@section("O")
def o3_mars():
    r1, r2 = AU_KM, 1.523679 * AU_KM
    a = 0.5 * (r1 + r2)
    tof_s = math.pi * math.sqrt(a ** 3 / MU_SUN_KM)
    v_e, v_m = math.sqrt(MU_SUN_KM / r1), math.sqrt(MU_SUN_KM / r2)
    v_inf_d = math.sqrt(MU_SUN_KM * (2 / r1 - 1 / a)) - v_e
    v_inf_a = v_m - math.sqrt(MU_SUN_KM * (2 / r2 - 1 / a))
    syn_d = 1.0 / (1.0 / 365.256 - 1.0 / 686.98)
    print("== [O3] Earth -> Mars Hohmann (circular, coplanar)")
    print(f"  tof {tof_s / 86400:.1f} d = {tof_s / 3600 / TICK_H:.0f} ticks; v_inf depart {v_inf_d:.3f} km/s, arrive {v_inf_a:.3f} km/s")
    print(f"  synodic period {syn_d:.1f} d = {syn_d * 24 / TICK_H:.0f} ticks = {syn_d * 24 / TICK_H / 60:.1f} real minutes at 1 tick/s")


def evaluate_earth_azimuth(lat_deg, min_az_deg, max_az_deg, target_inc_deg, target_v_orb_ms=7668.0):
    """Portal cookbook formula, reproduced to check the numbers."""
    lat = math.radians(lat_deg)
    best = None
    steps = max(1, int(round((max_az_deg - min_az_deg) * 4)))
    for i in range(steps + 1):
        az_deg = min_az_deg + (max_az_deg - min_az_deg) * (i / steps)
        sin_az = math.sin(math.radians(az_deg))
        inc = math.degrees(math.acos(clamp(math.cos(lat) * sin_az, -1.0, 1.0)))
        dv_plane = 2.0 * target_v_orb_ms * math.sin(math.radians(abs(inc - target_inc_deg)) / 2.0)
        v_rot = V_EQ * math.cos(lat) * sin_az
        cost = dv_plane - v_rot
        if best is None or cost < best[0]:
            best = (cost, az_deg, v_rot, dv_plane)
    return round(best[1], 3), round(best[2], 2), round(best[3], 2)


@section("O")
def o4_azimuth():
    got = evaluate_earth_azimuth(28.57, 35.0, 120.0, 51.64)
    print("== [O4] Cookbook azimuth check: Cape Canaveral (28.57 deg, corridor 35-120) into leo_return (51.64 deg)")
    print(f"  {got}  expected (45.0, 288.83, 3.95): {'OK' if got == (45.0, 288.83, 3.95) else 'MISMATCH'}")
    for lat, lo, hi, label in ((28.57, 35.0, 120.0, "Cape -> leo_freeflyer 28.5"), (5.2, 0.0, 180.0, "Kourou-like 5.2 -> leo_equatorial 2.5 (corridor ASSUMED)")):
        tgt = 28.5 if "freeflyer" in label else 2.5
        print(f"  {label}: {evaluate_earth_azimuth(lat, lo, hi, tgt)}")


@section("O")
def o5_oberth():
    r_p = 6_778.0
    v_c = math.sqrt(MU_E_KM / r_p)
    v_esc = math.sqrt(2) * v_c
    print(f"== [O5] Oberth ejection from 400 km: dv = sqrt(v_inf^2 + {v_esc:.3f}^2) - {v_c:.3f} km/s")
    for v_inf in (0.0, 1.0, 2.945, 3.5, 5.0):
        print(f"  v_inf {v_inf:5.3f} km/s -> dv {math.sqrt(v_inf ** 2 + v_esc ** 2) - v_c:.3f} km/s")


@section("O")
def o6_ticks():
    print("== [O6] Transit length in ticks (tof_hours must be 1.0..200000)")
    _, _, _, t_geo = hohmann(6_778.0, 42_164.0)
    _, _, _, t_moon = hohmann(6_778.0, 384_400.0)
    for name, hours in (("LEO->GEO Hohmann", t_geo), ("TLI 72 h", 72.0), ("TLI Hohmann", t_moon),
                        ("Earth->Mars Hohmann", 258.9 * 24), ("Mars synodic", 779.9 * 24)):
        print(f"  {name:20s}: {hours:9.1f} h = {hours / TICK_H:7.1f} ticks = {hours / TICK_H / 60:6.2f} real minutes")


# ---------------------------------------------------------------------------
# S  Swarm cost (research/12 §9, research/14 §1)
# ---------------------------------------------------------------------------
# $/MTok: input, cache read, 5-minute cache write, output (output includes thinking tokens)
PRICES = {
    "claude-fable-5-2": (8.00, 0.20, 10.00, 40.00),
    "claude-haiku-5-5": (0.10, 0.01, 0.125, 0.50),   # cache multipliers ASSUMED standard (0.1x read, 1.25x write)
}

# (tier, role, tasks per day, model, effort, uncached input, cache-read input, output, cached prefix, cache writes per day)
# The cost scenario models four hours of Tier 1 and three hours of Tier 2.
SWARM_PLAN = [
    (1, "Strategist (high, every 90 s + events)", 180, "claude-fable-5-2", "high", 5_000, 20_000, 6_000, 20_000, 8),
    (1, "Engineer mode=flight (high, red->green)", 25, "claude-fable-5-2", "high", 20_000, 10_000, 8_000, 10_000, 6),
    (1, "Engineer mode=site (high, red->green)", 15, "claude-fable-5-2", "high", 15_000, 8_000, 7_000, 8_000, 4),
    (1, "Reviewer (medium, fresh context per patch)", 60, "claude-fable-5-2", "medium", 6_000, 4_000, 2_000, 4_000, 6),
    (1, "Narrator (Haiku 5.5, optional, every 60 s)", 240, "claude-haiku-5-5", "low", 2_000, 1_000, 400, 1_000, 4),
    (2, "DesignBureauWorker (low, 6 fan-outs x 8)", 48, "claude-fable-5-2", "low", 2_000, 6_000, 3_000, 6_000, 6),
    (2, "DealsPricer (low, 20 RFPs x 3 votes)", 60, "claude-fable-5-2", "low", 2_000, 3_000, 1_000, 3_000, 6),
    (2, "IncidentAnalyst (medium, per incident)", 10, "claude-fable-5-2", "medium", 10_000, 5_000, 3_000, 5_000, 4),
]


def call_cost(model, uncached, cache_read, cache_write, out):
    p_in, p_read, p_write, p_out = PRICES[model]
    return (uncached * p_in + cache_read * p_read + cache_write * p_write + out * p_out) / 1e6


@section("S")
def s1_swarm_cost():
    print("== [S1] Agent swarm cost model; cost = (in x $in + read x $read + write x $write + out x $out) / 1e6")
    totals = {1: [0, 0.0], 2: [0, 0.0]}
    for tier, role, n, model, _effort, unc, read, out, prefix, writes in SWARM_PLAN:
        per = call_cost(model, unc, read, 0, out)
        write_extra = writes * prefix * (PRICES[model][2] - PRICES[model][1]) / 1e6
        role_usd = n * per + write_extra
        totals[tier][0] += n
        totals[tier][1] += role_usd
        print(f"  Tier {tier} {role:44s} {n:4d} x ${per:6.3f} + writes ${write_extra:5.2f} = ${role_usd:7.2f}")
    t1n, t1u = totals[1]
    t2n, t2u = totals[2]
    print(f"  TIER 1 {t1n} tasks, ${t1u:.2f}, {t1n / 4.0:.0f} tasks/hour over 4.0 h")
    print(f"  TIER 2 adds {t2n} tasks, ${t2u:.2f} over 3.0 h")
    print(f"  TIER 1 + TIER 2 {t1n + t2n} tasks, ${t1u + t2u:.2f}, avg ${(t1u + t2u) / (t1n + t2n):.3f}/task")
    print(f"  one 10k-in / 2k-out Fable call uncached: ${call_cost('claude-fable-5-2', 10_000, 0, 0, 2_000):.3f}; "
          f"with 8k of it cache-read: ${call_cost('claude-fable-5-2', 2_000, 8_000, 0, 2_000):.3f}")


# ---------------------------------------------------------------------------
# K, L, W  Payload, transfer, and weather calculations (research/05 §6, §8, §10).
# ---------------------------------------------------------------------------
MU_MARS_KM = 42_828.37                  # portal P:1189
R_MOON_KM, LLO_ALT_KM = 1_737.4, 100.0  # portal P:1316 (radius, parking altitude)
R_MARS_KM, LMO_ALT_KM = 3_389.5, 250.0  # portal P:1317 (radius, parking altitude)
R_MOON_ORBIT_KM = 384_400.0             # Earth-Moon distance, as in [O2]
MOON_SIDEREAL_D = 27.3217               # ASSUMED real-world value; the sim propagates the Moon from /v1/catalog elements
INSURE_PREMIUM = 0.08                   # build_assembly insured?: +8% premium (portal P:1103), paid at build, [E5]
INSURE_PAYOUT = 0.45                    # build_assembly insured?: 45% RUD payout (portal P:1103), [E5]
STAND_RUN_USD = 2_000.0                 # flight stand, $2,000 per completed run (portal P:631, P:1454)
KIT_DELAY_MIN = (45, 75)                # kit on flight 2 instead of flight 1 starts revenue 45-75 min later (research/05 §8)
KIT_COST_USD = (1.0e6, 2.0e6)           # ASSUMED kit build cost; read it from the build_assembly receipt [CONFIRM]
KIT_P_FAIL = (0.20, 0.35)               # ASSUMED failure odds of flight 1 (first flight of a new program)
S2_PROP_LEFT_T = (20.0, 28.8, 34.0)     # t left in S2 at orbit; 28.8 t is the portal flight_playback example (P:886)
S2_PAYLOAD_LEFT_T = (0.0, 5.0)          # 0 t after deploy_kit; 5 t if the kit stays aboard
ASCENT_DV_EXAMPLE = 9_140.0             # portal example delta_v_expended_ms (P:884); research/05 §1 budgets DV_TO_LEO
SEARCH_N = (3, 25, 50, 100, 150, 250)   # departure offsets 0..N searched (old research/05 §10 used N = 3)


def usd_m(x):
    """Signed millions, e.g. +$1.57M."""
    return f"{'+' if x >= 0 else '-'}${abs(x) / 1e6:.2f}M"


def kit_revenue_per_tick():
    """[E2] one-dish revenue per tick of the Earth-built bus: LEO duty 0.449, GEO duty 0.66."""
    f1 = pass_fraction_one_dish()
    return compute_revenue(1, f1, 0.449)[0], compute_revenue(1, f1, 0.66)[0]


@section("K")
def k1_kit_on_flight_1():
    leo, geo = kit_revenue_per_tick()
    print("== [K1] Kit on flight 1 vs flight 2: revenue forgone by waiting, and risk-adjusted value of an insured kit")
    print(f"  revenue per tick, one dish ([E2]): LEO ${leo:.0f}, GEO ${geo:.0f}; 1 tick = 1 s, so 1 min = 60 ticks")
    for minutes in KIT_DELAY_MIN:
        print(f"  kit {minutes} min later ({minutes * 60} ticks): LEO ${leo * minutes * 60 / 1e6:.2f}M, "
              f"GEO ${geo * minutes * 60 / 1e6:.2f}M of revenue forgone")
    print(f"  insured: +{INSURE_PREMIUM * 100:.0f}% premium paid at build whatever happens, {INSURE_PAYOUT * 100:.0f}% RUD payout "
          f"(P:1103); LEO; the flight-2 kit is treated as risk-free and uninsured")
    print("  net = (1 - p) x LEO revenue x delay - p x (1 - payout) x K - premium x K; the variant charges the premium only on failure")
    nets, nets_b = {m: [] for m in KIT_DELAY_MIN}, []
    for k in KIT_COST_USD:
        for p in KIT_P_FAIL:
            loss = p * (1.0 - INSURE_PAYOUT) * k + INSURE_PREMIUM * k
            loss_b = p * k * (1.0 - INSURE_PAYOUT + INSURE_PREMIUM)
            cells = []
            for m in KIT_DELAY_MIN:
                net = (1.0 - p) * leo * m * 60 - loss
                nets[m].append(net)
                cells.append(f"{m} min {usd_m(net)}")
            nets_b.append((1.0 - p) * leo * KIT_DELAY_MIN[0] * 60 - loss_b)
            print(f"  K ${k / 1e6:.0f}M, p_fail {p:.2f}: expected loss ${loss / 1e3:.1f}k (uninsured ${p * k / 1e3:.0f}k, "
                  f"variant ${loss_b / 1e3:.0f}k) -> net " + "  ".join(cells))
    m0, m1 = KIT_DELAY_MIN
    print(f"  risk-adjusted range: {m0} min {usd_m(min(nets[m0]))} to {usd_m(max(nets[m0]))} "
          f"(variant {usd_m(min(nets_b))} to {usd_m(max(nets_b))}); {m1} min {usd_m(min(nets[m1]))} to {usd_m(max(nets[m1]))}")
    gain = leo * m0 * 60
    print(f"  break-even p_fail at {m0} min (net = 0): " + ", ".join(
        f"K ${k / 1e6:.0f}M {(gain - INSURE_PREMIUM * k) / (gain + (1.0 - INSURE_PAYOUT) * k):.2f}" for k in KIT_COST_USD)
          + "; insurance beats self-insuring above p_fail 0.178 [E5]; a lost kit's rebuild time is extra [CONFIRM]")


def rocket_dv(isp_s, m_final_t, m_prop_t):
    """Tsiolkovsky (portal P:1232): dv = Isp_vac g0 ln((m_final + m_prop) / m_final), m/s."""
    return isp_s * G0 * math.log((m_final_t + m_prop_t) / m_final_t)


def lunar_orbit_dv(r_leo=6_778.0):
    """TLI from a circular LEO ([O2] Hohmann) + capture from v_inf into a circular 100 km LLO; km/s, hours."""
    tli, v_apo, v_moon, tof_h = hohmann(r_leo, R_MOON_ORBIT_KM)
    v_c = math.sqrt(MU_MOON_KM / (R_MOON_KM + LLO_ALT_KM))
    loi = math.sqrt((v_moon - v_apo) ** 2 + 2.0 * v_c ** 2) - v_c
    return tli, loi, tof_h


def mars_orbit_dv(r_leo=6_778.0):
    """Oberth departure from LEO ([O3] v_inf, [O5] formula) + capture into a circular 250 km Mars orbit; km/s."""
    r1, r2 = AU_KM, 1.523679 * AU_KM
    a = 0.5 * (r1 + r2)
    v_inf_d = math.sqrt(MU_SUN_KM * (2 / r1 - 1 / a)) - math.sqrt(MU_SUN_KM / r1)
    v_inf_a = math.sqrt(MU_SUN_KM / r2) - math.sqrt(MU_SUN_KM * (2 / r2 - 1 / a))
    v_c = math.sqrt(MU_E_KM / r_leo)
    dep = math.sqrt(v_inf_d ** 2 + 2.0 * v_c ** 2) - v_c
    r_lmo = R_MARS_KM + LMO_ALT_KM
    moi = math.sqrt(v_inf_a ** 2 + 2.0 * MU_MARS_KM / r_lmo) - math.sqrt(MU_MARS_KM / r_lmo)
    return dep, moi


def leo_to_geo_dv(r1, inc_deg):
    """[O1] LEO -> GEO Hohmann with the plane change at apogee (geo_ring 0.2 deg, P:1217); km/s."""
    dv1, va, v2, _ = hohmann(r1, 42_164.0)
    di = math.radians(abs(inc_deg - 0.2))
    return dv1 + math.sqrt(va ** 2 + v2 ** 2 - 2 * va * v2 * math.cos(di))


@section("L")
def l1_spent_s2():
    print(f"== [L1] Spent second stage dv = Isp_vac g0 ln((dry + payload + prop) / (dry + payload)); "
          f"S2 Isp_vac {S2_ISP_VAC:.1f} s, dry {S2_DRY:.1f} t ([A1], [A7] T-04, T-08)")
    tli, loi, tof_h = lunar_orbit_dv()
    dep, moi = mars_orbit_dv()
    v_c = math.sqrt(MU_E_KM / 6_778.0)
    targets = (("lunar orbit", tli + loi), ("escape", math.sqrt(2.0) * v_c - v_c),
               ("GEO 51.64", leo_to_geo_dv(6_778.0, 51.64)), ("Mars orbit", dep + moi))
    print(f"  targets from a 400 km LEO: lunar orbit {tli:.3f} + {loi:.3f} = {tli + loi:.3f} km/s into a 100 km LLO, "
          f"{tof_h:.1f} h = {tof_h / TICK_H:.1f} ticks ([O2]); Earth escape {targets[1][1]:.3f} ([O5]); "
          f"GEO from leo_return {targets[2][1]:.3f} ([O1]); Mars orbit {dep:.3f} + {moi:.3f} = {dep + moi:.3f} into 250 km ([O3])")
    ve = S2_ISP_VAC * G0
    cells = []
    for payload, ascent in ((13.5, DV_TO_LEO), (5.0, DV_TO_LEO), (5.0, ASCENT_DV_EXAMPLE), (0.0, ASCENT_DV_EXAMPLE)):
        _, dv1, dv2 = lifter_dv(payload)
        m_f = S2_DRY + payload
        cells.append(f"{payload:.1f} t at {ascent:,.0f} m/s -> {m_f * (math.exp((dv1 + dv2 - ascent) / ve) - 1.0):.1f} t")
    print("  propellant left at orbit ([A1] dv minus ascent dv, all of it in S2): " + "; ".join(cells))
    for payload in S2_PAYLOAD_LEFT_T:
        for prop in S2_PROP_LEFT_T:
            dv = rocket_dv(S2_ISP_VAC, S2_DRY + payload, prop) / 1e3
            print(f"  payload {payload:3.1f} t, prop {prop:4.1f} t: dv {dv:.3f} km/s | margin "
                  + ", ".join(f"{name} {dv - need:+.3f}" for name, need in targets))
    for payload in S2_PAYLOAD_LEFT_T:
        m_f = S2_DRY + payload
        print(f"  propellant needed with {payload:.0f} t aboard: " + ", ".join(
            f"{name} {m_f * (math.exp(need * 1e3 / ve) - 1.0):.1f} t" for name, need in targets))


def max_phase_gap(step_deg, n_ticks):
    """Largest gap (deg) between the phases sampled at departure offsets 0..n_ticks."""
    ph = sorted((k * step_deg) % 360.0 for k in range(n_ticks + 1))
    return max([b - a for a, b in zip(ph, ph[1:])] + [360.0 - ph[-1] + ph[0]])


@section("L")
def l2_leo_phase():
    print("== [L2] LEO node phase advance per tick and the departure-search window (nodes are Kepler orbits at t = tick x 8.64 h, P:1221)")
    moon_step = 360.0 * TICK_H / (MOON_SIDEREAL_D * 24.0)
    for label, a in (("400 km (a 6,778 km)", 6_778.0), ("560 km (a 6,938 km)", 6_938.0)):
        t_min = period_h(a) * 60.0
        rev = TICK_H * 60.0 / t_min
        step = (rev % 1.0) * 360.0
        near = next(n for n in range(1, 400) if abs((n * step + 180.0) % 360.0 - 180.0) < 5.0)
        drift = (near * step + 180.0) % 360.0 - 180.0
        print(f"  {label}: period {t_min:.2f} min, {rev:.4f} rev/tick -> phase advance {step:.1f} deg/tick; "
              f"first near-repeat (< 5 deg) after {near} ticks, drift {drift:+.1f} deg")
        print("    largest unsampled phase gap after offsets 0..N: "
              + ", ".join(f"N={n} {max_phase_gap(step, n):.1f}" for n in SEARCH_N)
              + " deg; relative to the Moon: "
              + ", ".join(f"N={n} {max_phase_gap(step - moon_step, n):.1f}" for n in SEARCH_N[1:]))
    print(f"  Moon moves {moon_step:.2f} deg/tick (sidereal {MOON_SIDEREAL_D} d ASSUMED) and crosses a fixed LEO plane every "
          f"{MOON_SIDEREAL_D * 12.0 / TICK_H:.1f} ticks; 100-250 ticks span {100 / (MOON_SIDEREAL_D * 12.0 / TICK_H):.1f}-"
          f"{250 / (MOON_SIDEREAL_D * 12.0 / TICK_H):.1f} crossings")
    print("  -> porkchop departure offsets 0..N with N = 100-250 ticks (1.7-4.2 real minutes, $0 locally), not N = 3")


@section("W")
def w1_caution_check():
    leo, geo = kit_revenue_per_tick()
    print(f"== [W1] Caution launch check: live-wind stand run(s) at ${STAND_RUN_USD:,.0f} each (P:1454) vs holding the launch")
    print(f"  a hold delays the payload's revenue tick for tick: LEO ${leo:.0f}/tick, GEO ${geo:.0f}/tick ([E2], one dish)")
    for runs in (1, 2):
        print(f"  {runs} run{'s' if runs > 1 else ''} ${runs * STAND_RUN_USD:,.0f}: break-even hold {runs * STAND_RUN_USD / leo:.1f} ticks (LEO), "
              f"{runs * STAND_RUN_USD / geo:.1f} ticks (GEO)")
    print("  holding N ticks forgoes (LEO): " + ", ".join(f"{n} ticks ${n * leo / 1e3:,.1f}k" for n in (10, 30, 60, 120, 300)))
    print("  before first revenue a hold also slips first revenue and the Tier 2 evidence tick for tick (schedule, not cash)")


# ---------------------------------------------------------------------------
# Subcommands for catalog checks
# ---------------------------------------------------------------------------
NODE_PRESETS = {"leo": (0.66, 265.0), "geo": (0.98, 212.0), "meo": (0.86, 212.0)}


def cmd_bus(a):
    sunlit, t_sink = NODE_PRESETS.get(a.node, (None, None))
    sunlit = a.sunlit if a.sunlit is not None else sunlit
    t_sink = a.t_sink if a.t_sink is not None else t_sink
    if sunlit is None or t_sink is None:
        sys.exit("give --node leo|geo|meo or both --sunlit and --t-sink")
    fixed_heat = a.extra_heat_kw + 1.15 * a.cryo_kw
    d_pow = min(1.5, a.solar_kw * sunlit / a.draw_kw)
    d_th = clamp((q_rad(a.rad_cap_kw, a.t_max, t_sink) - fixed_heat) / a.draw_kw, 0.0, 1.5)
    duty = min(a.duty, d_pow, d_th)
    t_bus = t_steady(a.draw_kw * duty + fixed_heat, a.rad_cap_kw, t_sink,
                     a.m_proxy, a.t_env if a.t_env is not None else None)
    jf = junction(t_bus)
    pflops = a.pflops * duty * jf
    price = export_price(620.0, pflops * a.pass_frac + a.q_rival, 90.0)
    batt_need = a.draw_kw * duty * (1 - sunlit) * TICK_H
    print(f"node {a.node}: sunlit {sunlit:.2f}, T_sink {t_sink:.0f} K, solar {a.solar_kw:.1f} kW, P_rad_cap {a.rad_cap_kw:.1f} kW")
    print(f"duty limits: requested {a.duty:.2f}, power {d_pow:.3f}, thermal (hold {a.t_max:.0f} K) {d_th:.3f} -> use duty_cycle {duty:.3f}")
    print(f"steady bus {t_bus:.1f} K, junction {jf:.2f}, louver {louver(t_bus):.3f}; freeze < 218 K, throttle > 345 K")
    print(f"output {pflops:.2f} PFLOPs raw; revenue ${pflops * a.pass_frac * price:,.0f}/tick at pass fraction {a.pass_frac:.4f}, price ${price:.1f}")
    print(f"battery {a.batt_kwh:.0f} kWh vs conservative per-tick umbra need {batt_need:.0f} kWh: "
          + ("OK" if a.batt_kwh >= batt_need else "SHORT (fine only if the sim averages sunlit within a tick)"))
    if t_bus < 238.0:
        print("WARNING: bus below 238 K: battery derates; add heater_kw or close louvers by lowering P_rad_cap")


def cmd_pads(a):
    data = json.load(open(a.catalog) if a.catalog != "-" else sys.stdin)
    ports = data.get("earth_spaceports", data) if isinstance(data, dict) else data
    by_id = {p["id"]: p for p in ports}
    if a.home not in by_id:
        sys.exit(f"home {a.home!r} not in the {len(ports)} spaceports given")
    home = by_id[a.home]
    rows = []
    for p in ports:
        if p["id"] == a.home:
            continue
        sep = angdiff(p["lon_deg"], home["lon_deg"])
        rows.append((union_coverage(sep), min(sep - 124.0, 236.0 - sep), p.get("base_clear_weather_prob", 0.0),
                     -p.get("manufacturing_cost_mult", 1.0), sep, p))
    rows.sort(key=lambda r: (r[0], r[1], r[2], r[3]), reverse=True)
    print(f"home {a.home} lon {home['lon_deg']:.2f}; rank by coverage, then margin past 124 deg, weather, cost")
    for cov, margin, wx, neg_cost, sep, p in rows[: a.top]:
        print(f"  {p['id']:28s} lon {p['lon_deg']:8.2f} sep {sep:6.1f} coverage {cov * 100:6.2f}% margin {margin:6.1f} "
              f"clear {wx:.2f} mfg x{-neg_cost:.2f} corridor {p.get('min_azimuth_deg')}-{p.get('max_azimuth_deg')}")


# LEO node inclinations used for azimuth planning. ASSUMED until the catalog’s orbital_elements are confirmed;
# override with --inc name=deg (repeatable).
LEO_NODE_INC = {"leo_return": 51.64, "leo_freeflyer": 28.5, "leo_equatorial": 2.5}


def cmd_azimuth(a):
    targets = dict(LEO_NODE_INC)
    for spec in a.inc or []:
        name, _, val = spec.partition("=")
        if not val:
            sys.exit(f"--inc expects name=deg, got {spec!r}")
        targets[name] = float(val)
    print(f"home lat {a.lat:.2f} deg, corridor {a.min_az:.1f}-{a.max_az:.1f} deg")
    print("tuple = (launch_azimuth_deg, rotational assist m/s, plane-change dv m/s), as in the portal cookbook")
    for name, inc in sorted(targets.items(), key=lambda kv: kv[1]):
        az, assist, dv_plane = evaluate_earth_azimuth(a.lat, a.min_az, a.max_az, inc)
        if dv_plane <= 50.0:
            note = "direct ascent"
        elif inc < abs(a.lat):
            note = "inclination below latitude: plane change needed"
        else:
            note = "outside the azimuth corridor: plane change needed"
        print(f"  {name:16s} inc {inc:6.2f}: ({az}, {assist}, {dv_plane})  net {dv_plane - assist:+8.1f} m/s  {note}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated families, e.g. C,T")
    sub = ap.add_subparsers(dest="cmd")
    z = sub.add_parser("azimuth", help="launch azimuth per LEO node from whoami latitude and corridor")
    z.add_argument("--lat", type=float, required=True, help="home_spaceport.lat_deg from whoami")
    z.add_argument("--min-az", type=float, required=True, help="home_spaceport.min_azimuth_deg")
    z.add_argument("--max-az", type=float, required=True, help="home_spaceport.max_azimuth_deg")
    z.add_argument("--inc", action="append", help="node=inclination_deg from the catalog (repeatable)")
    b = sub.add_parser("bus", help="compute-bus duty, temperature and revenue from catalog numbers")
    b.add_argument("--solar-kw", type=float, required=True, help="rated solar output at 1 AU in sunlight")
    b.add_argument("--rad-cap-kw", type=float, required=True, help="P_rad_cap of all radiators on the bus")
    b.add_argument("--batt-kwh", type=float, default=0.0)
    b.add_argument("--draw-kw", type=float, default=CLUSTER_KWE, help="draw at duty 1.0 (180 per cluster)")
    b.add_argument("--pflops", type=float, default=CLUSTER_PFLOPS, help="PFLOPs at duty 1.0 (4.5 per cluster)")
    b.add_argument("--node", default="geo", help="leo | geo | meo | custom")
    b.add_argument("--sunlit", type=float)
    b.add_argument("--t-sink", type=float)
    b.add_argument("--extra-heat-kw", type=float, default=0.0)
    b.add_argument("--cryo-kw", type=float, default=0.0, help="cryocooler draw; adds 1.15x heat")
    b.add_argument("--m-proxy", type=float, default=0.0)
    b.add_argument("--t-env", type=float)
    b.add_argument("--duty", type=float, default=1.5, help="requested duty_cycle 0..1.5")
    b.add_argument("--t-max", type=float, default=330.0, help="bus temperature to hold (derate starts above 335 K)")
    b.add_argument("--pass-frac", type=float, default=pass_fraction_one_dish())
    b.add_argument("--q-rival", type=float, default=0.0)
    p = sub.add_parser("pads", help="rank second-pad candidates for dish coverage")
    p.add_argument("--home", required=True, help="home_spaceport_id from whoami")
    p.add_argument("--catalog", default="-", help="path to catalog JSON (or earth_spaceports array); '-' = stdin")
    p.add_argument("--top", type=int, default=8)
    a = ap.parse_args(argv)
    if a.cmd == "azimuth":
        return cmd_azimuth(a)
    if a.cmd == "bus":
        return cmd_bus(a)
    if a.cmd == "pads":
        return cmd_pads(a)
    only = set(a.only.upper().split(",")) if a.only else None
    for family, fn in SECTIONS:
        if only is None or family in only:
            fn()


if __name__ == "__main__":
    main()
