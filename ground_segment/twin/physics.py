"""Space Race white-box physics, Earth ascent subset (portal "White-box physics" §1, §2, §4).

Every formula here copies the portal text. Every number a calibration may change lives in
`Calibration`, never as a literal inside a formula (research/13 §10.3).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict, replace

G0 = 9.80665  # portal §1, the Isp and g-load constant (not surface gravity)


@dataclass(frozen=True)
class Calibration:
    """Twin constants. Defaults are the portal values; a locked calibration overrides them."""

    calibration_id: str | None = None
    # Earth (portal §4 planetary constants table)
    mu: float = 3.986004418e14
    body_radius_m: float = 6_371_000.0
    v_eq_rot_ms: float = 465.1
    rho0: float = 1.225
    p0: float = 101_325.0
    h_scale_m: float = 8_400.0
    atm_top_m: float = 110_000.0
    temp0_k: float = 288.0
    gamma_r: float = 401.8
    k_sg: float = 1.7415e-4
    # jet stream (peak_alt_m, width_m, amp_ms), Earth
    jet_peak_alt_m: float = 11_500.0
    jet_width_m: float = 4_200.0
    jet_amp_ms: float = 26.0
    # Starter Lifter Mk-I (quickstart stage panel; research/05 §1)
    max_q_limit_pa: float = 52_000.0       # PHYSICS_SPEC v18.4 §4.3 default; the step program reads telem's value
    max_q_jettisoned_pa: float = 14_000.0
    fairing_d_m: float = 4.8
    fairing_l_m: float = 12.5
    fairing_mass_t: float = 2.0             # ASSUMED (research/05 §1)
    s1_prop_t: float = 410.0
    s1_engines: int = 9
    s1_engine_kn: float = 890.0
    s1_eps: float = 16.0
    s1_isp_base_s: float = 378.0            # methalox
    s1_tank_frac: float = 0.048
    s1_reusable: bool = True
    s1_dry_t: float | None = None           # None = portal dry-mass floor
    s2_prop_t: float = 110.0
    s2_engines: int = 2
    s2_engine_kn: float = 580.0
    s2_eps: float = 78.0
    s2_isp_base_s: float = 455.0            # hydrolox
    s2_tank_frac: float = 0.075
    s2_reusable: bool = False
    s2_dry_t: float | None = None
    min_throttle: float = 0.32
    # RUD limits (portal §4.3)
    aoa_q_floor_pa: float = 5_000.0
    aoa_q_frac: float = 0.30
    heating_limit_wm2: float = 280_000.0
    g_load_limit: float = 13.0
    min_safe_peri_above_top_m: float = 35_000.0
    ecc_max: float = 0.22
    apo_factor: float = 4.0
    # live synoptic shear used when a run gives none (research/13 §10.1: None = the calibration's nominal)
    nominal_wind_shear_ms: float = 0.0
    pad_elevation_m: float = 0.0

    def with_overrides(self, **kw) -> "Calibration":
        return replace(self, **kw)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def s1_dry(self) -> float:
        if self.s1_dry_t is not None:
            return self.s1_dry_t
        return dry_floor(self.s1_prop_t, self.s1_tank_frac, self.s1_engines * self.s1_engine_kn,
                         self.s1_engines, self.s1_eps, self.s1_reusable)

    @property
    def s2_dry(self) -> float:
        if self.s2_dry_t is not None:
            return self.s2_dry_t
        return dry_floor(self.s2_prop_t, self.s2_tank_frac, self.s2_engines * self.s2_engine_kn,
                         self.s2_engines, self.s2_eps, self.s2_reusable)

    @property
    def surface_g(self) -> float:
        return self.mu / self.body_radius_m ** 2


DEFAULT_CAL = Calibration()


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


# ---------------------------------------------------------------------------
# §4.2 atmosphere, wind, drag, nozzle
# ---------------------------------------------------------------------------
def atmosphere(h_asl: float, atm_disp: float = 1.0, cal: Calibration = DEFAULT_CAL) -> tuple[float, float, float]:
    """(rho, p_amb, a_sound) at height above sea level. Exactly 0 density at or above atm_top."""
    h = max(0.0, h_asl)
    temp = max(190.0, cal.temp0_k - 0.0055 * min(h, 12_000.0))
    a_sound = max(180.0, math.sqrt(cal.gamma_r * temp))
    if h >= cal.atm_top_m:
        return 0.0, 0.0, a_sound
    h_eff = (1.04 if h < 12_000.0 else 0.90) * cal.h_scale_m
    tau = clamp((cal.atm_top_m - h) / 6000.0, 0.0, 1.0)
    decay = math.exp(-h / h_eff) * tau * atm_disp
    return cal.rho0 * decay, cal.p0 * decay, a_sound


def h_asl_of(alt_m: float, elevation_m: float) -> float:
    return max(0.0, alt_m) + max(0.0, elevation_m)


def wind_ms(h_asl: float, live_shear_ms: float, wind_disp: float, cal: Calibration = DEFAULT_CAL) -> float:
    z = (h_asl - cal.jet_peak_alt_m) / cal.jet_width_m
    if live_shear_ms != 0.0:
        sign = -1.0 if wind_disp < -0.15 else 1.0
        upper_fade = clamp((cal.atm_top_m - h_asl) / 35_000.0, 0.0, 1.0)
        return (sign * live_shear_ms * (0.32 + 0.68 * math.exp(-0.5 * z * z))
                * upper_fade * (1.0 + 0.10 * wind_disp))
    return wind_disp * cal.jet_amp_ms * math.exp(-0.5 * z * z)


def fairing_geometry(attached: bool, cal: Calibration = DEFAULT_CAL) -> tuple[float, float]:
    """(A_ref m^2, fineness f). Unfaired: 16.0 m^2 and f = 2.8 (portal §4.2)."""
    if not attached:
        return 16.0, 2.8
    a_ref = math.pi * (max(1.0, cal.fairing_d_m) / 2.0) ** 2
    f = clamp(cal.fairing_l_m / cal.fairing_d_m, 1.5, 12.0)
    return a_ref, f


def drag_coefficient(mach: float, attached: bool, cal: Calibration = DEFAULT_CAL) -> float:
    _, f = fairing_geometry(attached, cal)
    cd_base = clamp(0.34 / math.sqrt(f), 0.14, 0.34)
    cd_trans = 0.28 * math.exp(-((mach - 1.05) / 0.32) ** 2)
    cd_sup = 0.13 / math.sqrt(max(0.3, mach * mach - 0.85)) if mach > 1.25 else 0.0
    return (cd_base + cd_trans + cd_sup) * (1.0 if attached else 2.75)


def isp_vac(isp_base: float, eps: float) -> float:
    eps_norm = clamp(math.log(eps / 8.0) / math.log(15.0), 0.0, 1.0)
    return isp_base * (0.91 + 0.13 * eps_norm)


def eta_p(p_amb: float, eps: float) -> float:
    loss = clamp((p_amb / 101_325.0) * (0.045 + 0.0072 * eps), 0.0, 0.72)
    return max(0.20, 1.0 - loss)


def engine_output(throttle: float, p_amb: float, n_engines: int, f_vac_per_engine_kn: float, isp_base: float,
                  eps: float, thrust_disp: float = 1.0, active_engines: int | None = None,
                  min_throttle: float = 0.32) -> tuple[float, float, float, float]:
    """(F N, mdot kg/s, F_max N, Isp_eff s). Throttle 0 is off; 0 < throttle < floor runs at the floor."""
    ep = eta_p(p_amb, eps)
    isp_eff = isp_vac(isp_base, eps) * ep
    f_max = n_engines * f_vac_per_engine_kn * 1e3 * ep * thrust_disp
    if throttle <= 0.0:
        return 0.0, 0.0, f_max, isp_eff
    act = n_engines if active_engines is None else int(clamp(active_engines, 1, n_engines))
    f = f_max * clamp(throttle, min_throttle, 1.0) * (act / n_engines)
    return f, f / (isp_eff * G0), f_max, isp_eff


def dry_floor(m_prop: float, tank_frac: float, thrust_total_kn: float, n_eng: int, eps: float,
              reusable: bool, vacuum_built: bool = False) -> float:
    m_eng = max(thrust_total_kn / 1150.0, 0.08 * n_eng)
    m_reu = min(4.5, 0.6 + 0.012 * m_prop) if reusable else 0.0
    return max(0.6, m_prop * tank_frac * (0.82 if vacuum_built else 1.0) + m_eng + 0.004 * (eps - 8) + m_reu + 0.45)


def heating_wm2(rho: float, v_air: float, cal: Calibration = DEFAULT_CAL) -> float:
    return cal.k_sg * math.sqrt(rho / 1.5) * v_air ** 3


# ---------------------------------------------------------------------------
# §4.1 vis-viva
# ---------------------------------------------------------------------------
def apsides(r: float, v_r: float, v_t: float, mu: float, r_body: float) -> tuple[float, float, float]:
    """(apoapsis_alt_m, periapsis_alt_m, e). Unbound orbits return apoapsis = inf."""
    energy = 0.5 * (v_r * v_r + v_t * v_t) - mu / r
    h = r * v_t
    e = math.sqrt(max(0.0, 1.0 + 2.0 * energy * h * h / (mu * mu)))
    if energy >= 0.0:
        p = h * h / mu
        return math.inf, p / (1.0 + e) - r_body, e
    a = -mu / (2.0 * energy)
    return a * (1.0 + e) - r_body, a * (1.0 - e) - r_body, e


# ---------------------------------------------------------------------------
# §2 launch geometry (astrodynamics cookbook, verbatim logic)
# ---------------------------------------------------------------------------
def rotational_assist_ms(lat_deg: float, az_deg: float, cal: Calibration = DEFAULT_CAL) -> float:
    return cal.v_eq_rot_ms * math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))


def evaluate_earth_azimuth(lat_deg: float, min_az_deg: float, max_az_deg: float, target_inc_deg: float,
                           target_v_orb_ms: float = 7668.0, v_eq_rot_ms: float = 465.1) -> tuple[float, float, float]:
    """Scan a spaceport corridor and return (best_az_deg, v_rot_ms, dv_plane_ms)."""
    lat = math.radians(lat_deg)
    best = None
    steps = max(1, int(round((max_az_deg - min_az_deg) * 4)))
    for i in range(steps + 1):
        az_deg = min_az_deg + (max_az_deg - min_az_deg) * (i / steps)
        sin_az = math.sin(math.radians(az_deg))
        cos_inc = max(-1.0, min(1.0, math.cos(lat) * sin_az))
        inc_achieved = math.degrees(math.acos(cos_inc))
        dv_plane = 2.0 * target_v_orb_ms * math.sin(math.radians(abs(inc_achieved - target_inc_deg)) / 2.0)
        v_rot = v_eq_rot_ms * math.cos(lat) * sin_az
        effective_cost = dv_plane - v_rot
        if best is None or effective_cost < best[0]:
            best = (effective_cost, az_deg, v_rot, dv_plane)
    assert best is not None
    return round(best[1], 3), round(best[2], 2), round(best[3], 2)


# Earth orbital shells (portal §2): node -> (altitude_m, inclination_deg)
EARTH_NODES = {
    "leo_equatorial": (400_000.0, 2.5),
    "leo_return": (400_000.0, 51.64),
    "leo_freeflyer": (560_000.0, 28.5),
    "sso_polar": (620_000.0, 97.6),
    "meo_ring": (20_200_000.0, 55.0),
    "geo_ring": (35_786_000.0, 0.2),
}
