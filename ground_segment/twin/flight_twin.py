"""0.5 s polar 2D RK4 ascent twin (portal "White-box physics" §4), extended from the portal cookbook
`local_rk4_ascent.py`. It runs the SAME `step(telem, mem)` program we upload, fed raw telem keys only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .physics import (G0, DEFAULT_CAL, Calibration, apsides, atmosphere, clamp, drag_coefficient,
                      engine_output, fairing_geometry, h_asl_of, heating_wm2, rotational_assist_ms, wind_ms)

DT = 0.5


@dataclass
class FlightConfig:
    payload_t: float = 0.0
    lat_deg: float = 28.57
    azimuth_deg: float = 90.0
    elevation_m: float | None = None     # None = the calibration's pad_elevation_m
    target_alt_m: float = 0.0            # telemetry target_alt_m for the destination node
    wind_shear_ms: float | None = None   # None = the calibration's nominal live shear
    atm_disp: float = 1.0
    thrust_disp: float = 1.0
    wind_disp: float = 0.0
    t_max_s: float = 1500.0
    sample_every_s: float = 10.0


@dataclass
class FlightResult:
    outcome: str                  # "orbit" | "fail"
    fail_reason: str              # "" or one of research/14 §5.3 fail reasons
    periapsis_m: float
    apoapsis_m: float
    eccentricity: float
    peak_q_pa: float
    peak_g: float
    seco_t: float | None
    max_q_limit_pa: float
    events: dict = field(default_factory=dict)
    samples: list = field(default_factory=list)
    t_end: float = 0.0
    detail: str = ""

    def seed_row(self, seed: int) -> dict:
        return {"seed": seed, "outcome": self.outcome, "periapsis_m": round(self.periapsis_m, 1),
                "apoapsis_m": round(self.apoapsis_m, 1) if math.isfinite(self.apoapsis_m) else None,
                "eccentricity": round(self.eccentricity, 5), "peak_q_pa": round(self.peak_q_pa, 1),
                "peak_g": round(self.peak_g, 3), "seco_t": self.seco_t, "fail_reason": self.fail_reason}


def _deriv(r, vr, vt, f_r, f_t, m, cd_area, rho, v_rot, v_wind, cal: Calibration):
    R = cal.body_radius_m
    v_air_t = vt - v_rot * (r / R) - v_wind
    v_air = math.hypot(vr, v_air_t)
    drag = 0.5 * rho * v_air * v_air * cd_area
    d_r = -drag * (vr / v_air) if v_air > 1e-6 else 0.0
    d_t = -drag * (v_air_t / v_air) if v_air > 1e-6 else 0.0
    a_r = (f_r + d_r) / m - cal.mu / (r * r) + (vt * vt) / r
    a_t = (f_t + d_t) / m - (vr * vt) / r
    return vr, vt / r - v_rot / R, a_r, a_t


def rk4_step(r, th, vr, vt, m, f_r, f_t, cd_area, rho, v_rot, v_wind, cal: Calibration, dt: float = DT):
    """Cookbook rk4_step plus the synoptic wind term; thrust, mass and density held over the step."""
    k1 = _deriv(r, vr, vt, f_r, f_t, m, cd_area, rho, v_rot, v_wind, cal)
    k2 = _deriv(r + 0.5 * dt * k1[0], vr + 0.5 * dt * k1[2], vt + 0.5 * dt * k1[3], f_r, f_t, m, cd_area, rho, v_rot, v_wind, cal)
    k3 = _deriv(r + 0.5 * dt * k2[0], vr + 0.5 * dt * k2[2], vt + 0.5 * dt * k2[3], f_r, f_t, m, cd_area, rho, v_rot, v_wind, cal)
    k4 = _deriv(r + dt * k3[0], vr + dt * k3[2], vt + dt * k3[3], f_r, f_t, m, cd_area, rho, v_rot, v_wind, cal)
    return (
        r + (dt / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0]),
        th + (dt / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1]),
        vr + (dt / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2]),
        vt + (dt / 6.0) * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3]),
    )


def orbit_envelope(r, vr, vt, target_alt_m, cal: Calibration) -> tuple[str, float, float, float]:
    """Portal §4.3 insertion criteria. Returns (fail_reason or "", apo_alt, peri_alt, e)."""
    apo, peri, e = apsides(r, vr, vt, cal.mu, cal.body_radius_m)
    min_peri = cal.atm_top_m + cal.min_safe_peri_above_top_m
    t_alt = max(target_alt_m, cal.atm_top_m + 35_000.0)
    if peri < min_peri:
        return "peri_low", apo, peri, e
    if e >= cal.ecc_max:
        return "ecc_high", apo, peri, e
    if not apo < cal.apo_factor * t_alt:
        return "apo_high", apo, peri, e
    return "", apo, peri, e


def simulate(step_fn, cfg: FlightConfig, cal: Calibration = DEFAULT_CAL) -> FlightResult:
    R = cal.body_radius_m
    elev = cal.pad_elevation_m if cfg.elevation_m is None else cfg.elevation_m
    shear = cal.nominal_wind_shear_ms if cfg.wind_shear_ms is None else cfg.wind_shear_ms
    v_rot = rotational_assist_ms(cfg.lat_deg, cfg.azimuth_deg, cal)

    stages = [
        dict(prop=cal.s1_prop_t, dry=cal.s1_dry, n=cal.s1_engines, f=cal.s1_engine_kn, eps=cal.s1_eps, isp=cal.s1_isp_base_s),
        dict(prop=cal.s2_prop_t, dry=cal.s2_dry, n=cal.s2_engines, f=cal.s2_engine_kn, eps=cal.s2_eps, isp=cal.s2_isp_base_s),
    ]
    fuel = [stages[0]["prop"], stages[1]["prop"]]
    stage = 0
    fairing = True
    max_q_limit = cal.max_q_limit_pa

    def mass_t():
        m = cfg.payload_t + (cal.fairing_mass_t if fairing else 0.0)
        for i in range(stage, 2):
            m += stages[i]["dry"] + fuel[i]
        return m

    r, th, vr, vt = R, 0.0, 0.0, v_rot
    t = 0.0
    mem: dict = {}
    lifted = False
    peak_q = 0.0
    peak_g = 0.0
    events: dict = {}
    samples: list = []
    next_sample = 0.0
    aoa = 0.0
    last_g = 0.0
    seco_t = None
    envelope_fail = ""
    fuel_out = False

    def finish(outcome, reason, detail=""):
        apo, peri, e = apsides(r, vr, vt, cal.mu, R)
        return FlightResult(outcome=outcome, fail_reason=reason, periapsis_m=peri, apoapsis_m=apo, eccentricity=e,
                            peak_q_pa=peak_q, peak_g=peak_g, seco_t=seco_t, max_q_limit_pa=max_q_limit,
                            events=events, samples=samples, t_end=t, detail=detail)

    while t <= cfg.t_max_s:
        alt = r - R
        h_asl = h_asl_of(alt, elev)
        rho, p_amb, a_sound = atmosphere(h_asl, cfg.atm_disp, cal)
        v_wind = wind_ms(h_asl, shear, cfg.wind_disp, cal) if rho > 0.0 else 0.0
        v_air_t = vt - v_rot * (r / R) - v_wind
        v_air = math.hypot(vr, v_air_t)
        mach = v_air / a_sound
        q = 0.5 * rho * v_air * v_air
        st = stages[stage]
        _, _, f_max, isp_eff = engine_output(1.0, p_amb, st["n"], st["f"], st["isp"], st["eps"], cfg.thrust_disp,
                                             min_throttle=cal.min_throttle)
        m_t = mass_t()
        a_ref, _ = fairing_geometry(fairing, cal)
        cd = drag_coefficient(mach, fairing, cal)
        qdot = heating_wm2(rho, v_air, cal) if not fairing else 0.0

        if t >= next_sample:
            samples.append({"t": round(t, 3), "stage_idx": stage, "alt_m": alt, "v_radial_ms": vr,
                            "v_tangential_ms": vt, "dyn_pressure_pa": q, "mass_t": m_t})
            next_sample += cfg.sample_every_s

        telem = {
            "phase": "ascent", "body_id": "earth", "t": t, "alt_m": alt, "r_m": r, "body_radius_m": R,
            "body_mu_m3_s2": cal.mu, "body_g_ms2": G0, "gravity_ms2": G0, "local_g_ms2": cal.mu / (r * r),
            "rot_vel_ms": cal.v_eq_rot_ms * math.cos(math.radians(cfg.lat_deg)),
            "escape_vel_ms": math.sqrt(2.0 * cal.mu / r), "target_alt_m": cfg.target_alt_m,
            "downrange_m": th * R, "pad_error_m": 0.0, "v_radial_ms": vr, "v_tangential_ms": vt,
            "v_rel_tangential_ms": vt - v_rot * (r / R), "v_surface_ms": math.hypot(vr, vt - v_rot * (r / R)),
            "v_air_ms": v_air, "wind_shear_ms": shear, "orbital_speed_ms": math.hypot(vr, vt),
            "speed_ms": math.hypot(vr, vt), "mach": mach, "dyn_pressure_pa": q, "max_q_limit_pa": max_q_limit,
            "aoa_deg": math.degrees(aoa), "atm_pressure_pa": p_amb, "heat_flux_wm2": qdot,
            "convective_heat_wm2": qdot, "radiative_heat_wm2": 0.0, "ablator_remaining_t": 0.0,
            "g_load": last_g, "mass_t": m_t, "stage_idx": stage,
            "stage_fuel_t": fuel[stage], "engine_count": st["n"], "single_engine_thrust_kn": f_max / 1e3 / st["n"],
            "min_throttle": cal.min_throttle, "max_thrust_kn": f_max / 1e3, "isp_eff_s": isp_eff,
            "nozzle_eps": st["eps"], "fairing_attached": fairing,
        }
        try:
            cmd = step_fn(telem, mem)
        except Exception as exc:  # runtime VmError
            return finish("fail", "vm_error", f"{type(exc).__name__}: {exc}")
        if not isinstance(cmd, dict):
            return finish("fail", "vm_error", "step() did not return a dict")

        throttle = float(cmd.get("throttle", 0.0) or 0.0)
        pitch_deg = clamp(float(cmd.get("pitch_deg", 90.0)), -90.0, 90.0)
        active = cmd.get("active_engines")

        if cmd.get("fairing_jettison") and fairing:
            fairing = False
            events["fairing_jettison_t"] = t
            if h_asl < cal.atm_top_m:
                max_q_limit = cal.max_q_jettisoned_pa
            a_ref, _ = fairing_geometry(False, cal)
            cd = drag_coefficient(mach, False, cal)
        if cmd.get("stage_sep") and stage == 0:
            stage = 1
            events["stage_sep_t"] = t
            st = stages[1]
            _, _, f_max, isp_eff = engine_output(1.0, p_amb, st["n"], st["f"], st["isp"], st["eps"],
                                                 cfg.thrust_disp, min_throttle=cal.min_throttle)
        m_t = mass_t()

        # explicit SECO: commanded throttle below 0.01 after liftoff
        if lifted and throttle < 0.01:
            reason, _, _, _ = orbit_envelope(r, vr, vt, cfg.target_alt_m, cal)
            if seco_t is None:
                seco_t = t
                events["seco_t"] = t
            if reason == "":
                return finish("orbit", "")
            envelope_fail = reason

        if fuel[stage] <= 0.0:
            throttle_eff = 0.0
            if stage == 1:
                fuel_out = True
        else:
            throttle_eff = throttle
        f, mdot, _, _ = engine_output(throttle_eff, p_amb, st["n"], st["f"], st["isp"], st["eps"], cfg.thrust_disp,
                                      active, cal.min_throttle)
        burn_t = mdot * DT / 1000.0
        if burn_t > fuel[stage] > 0.0:          # last partial step of a stage
            frac = fuel[stage] / burn_t
            f, mdot, burn_t = f * frac, mdot * frac, fuel[stage]

        pitch = math.radians(pitch_deg)
        f_r, f_t = f * math.sin(pitch), f * math.cos(pitch)
        cd_area = cd * a_ref
        m_kg = m_t * 1000.0

        fpa = math.atan2(vr, v_air_t) if v_air > 15.0 else math.pi / 2.0
        aoa = min(math.pi, abs(pitch - fpa)) if v_air > 40.0 else 0.0
        drag = 0.5 * rho * v_air * v_air * cd_area
        d_r = -drag * (vr / v_air) if v_air > 1e-6 else 0.0
        d_t = -drag * (v_air_t / v_air) if v_air > 1e-6 else 0.0
        last_g = math.hypot(f_r + d_r, f_t + d_t) / (m_kg * G0)
        peak_q = max(peak_q, q)
        peak_g = max(peak_g, last_g)

        # ascent RUD limits (portal §4.3)
        if q > max_q_limit:
            return finish("fail", "max_q", f"Q {q:.0f} Pa > {max_q_limit:.0f} Pa at t {t:.1f}")
        if q > cal.aoa_q_floor_pa and q * math.sin(aoa) > cal.aoa_q_frac * max_q_limit:
            return finish("fail", "aoa_q", f"Q*sin(aoa) {q * math.sin(aoa):.0f} Pa at t {t:.1f}")
        if not fairing and qdot > cal.heating_limit_wm2:
            return finish("fail", "heating", f"q_dot {qdot:.0f} W/m^2 at t {t:.1f}")
        if last_g > cal.g_load_limit:
            return finish("fail", "g_load", f"g_load {last_g:.2f} at t {t:.1f}")

        # pad hold until thrust exceeds weight
        if not lifted and (f_r / m_kg) - cal.mu / (r * r) + vt * vt / r <= 0.0:
            fuel[stage] -= burn_t
            t += DT
            continue

        r, th, vr, vt = rk4_step(r, th, vr, vt, m_kg, f_r, f_t, cd_area, rho, v_rot, v_wind, cal)
        fuel[stage] = max(0.0, fuel[stage] - burn_t)
        t += DT
        if r - R > 1.0:
            lifted = True
        if lifted and r < R:
            return finish("fail", envelope_fail or ("fuel_out" if fuel_out else "peri_low"), f"ground impact at t {t:.1f}")

    if seco_t is None:
        return finish("fail", "no_seco", "timeout: SECO never commanded")
    reason, _, _, _ = orbit_envelope(r, vr, vt, cfg.target_alt_m, cal)
    return finish("fail", envelope_fail or reason or "no_seco", "timeout")


# ---------------------------------------------------------------------------
# G1 gate (research/13 §10.2)
# ---------------------------------------------------------------------------
def g1_check(res: FlightResult, target_alt_m: float, cal: Calibration = DEFAULT_CAL) -> tuple[bool, str]:
    if res.outcome != "orbit":
        return False, res.fail_reason or "fail"
    t_alt = max(target_alt_m, cal.atm_top_m + 35_000.0)
    if res.periapsis_m < 150_000.0:
        return False, "peri_low"
    if res.eccentricity >= 0.20:
        return False, "ecc_high"
    if not res.apoapsis_m < 0.9 * 4.0 * t_alt:
        return False, "apo_high"
    if res.peak_q_pa > 0.85 * res.max_q_limit_pa:
        return False, "max_q"
    if res.peak_g > 10.0:
        return False, "g_load"
    return True, ""
