import math

# PARAMS: the only block an Engineer patch may change (research/05 §3; bounds checked by the router).
PARAMS = {
    "kick_alt": 1200.0,
    "kick_pitch": 86.0,
    "turn_end_alt": 62000.0,
    "turn_exp": 0.75,
    "pitch_floor_s1": 18.0,
    "q_bucket_frac": 0.72,
    "q_bucket_throttle": 0.65,
    "s1_reserve_t": 0.0,
    "fairing_alt": 112000.0,
    "fairing_q_max": 50.0,
    "s2_vr_gain": 0.025,
    "s2_pitch_min": -6.0,
    "s2_pitch_max": 35.0,
    "s2_target_alt": 220000.0,
    "seco_peri_m": 155000.0,
    "seco_ecc_max": 0.15,
}


def apsides(telem):
    r = telem["r_m"]
    mu = telem["local_g_ms2"] * r * r     # the live telem has no mu; local_g_ms2 = mu / r^2
    rb = telem["body_radius_m"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    energy = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    disc = 1.0 + 2.0 * energy * h * h / (mu * mu)
    ecc = math.sqrt(disc) if disc > 0.0 else 0.0
    if energy >= 0.0:
        return [1.0e12, h * h / mu / (1.0 + ecc) - rb, ecc]
    a = -mu / (2.0 * energy)
    return [a * (1.0 + ecc) - rb, a * (1.0 - ecc) - rb, ecc]


def step(telem, mem):
    P = PARAMS
    if mem.get("seco", False):
        return {"throttle": 0.0, "pitch_deg": 0.0}

    aps = apsides(telem)     # [apo, peri, ecc]: the VM has no tuples
    peri = aps[1]
    ecc = aps[2]
    if peri >= P["seco_peri_m"] and ecc < P["seco_ecc_max"]:
        mem["seco"] = True
        return {"throttle": 0.0, "pitch_deg": 0.0}

    alt = telem["alt_m"]
    q = telem["dyn_pressure_pa"]
    max_q = telem["max_q_limit_pa"]
    stage = telem["stage_idx"]
    vr = telem["v_radial_ms"]

    stage_sep = stage == 0 and telem["stage_fuel_t"] <= P["s1_reserve_t"] + 0.5
    jettison = telem["fairing_attached"] and alt > P["fairing_alt"] and q < P["fairing_q_max"]

    throttle = 1.0
    if q > P["q_bucket_frac"] * max_q:
        throttle = P["q_bucket_throttle"]

    if stage == 0 and not stage_sep:
        if alt < P["kick_alt"]:
            pitch = 90.0
        else:
            span = P["turn_end_alt"] - P["kick_alt"]
            x = clamp((alt - P["kick_alt"]) / span, 0.0, 1.0)
            pitch = P["kick_pitch"] - (P["kick_pitch"] - P["pitch_floor_s1"]) * (x ** P["turn_exp"])
        # AoA protection: |pitch - fpa| <= asin(0.25 * max_q / Q) when Q > 5 kPa
        if q > 5000.0:
            fpa = math.degrees(math.atan2(vr, telem["v_rel_tangential_ms"]))
            lim = math.degrees(math.asin(min(1.0, 0.25 * max_q / q)))
            pitch = clamp(pitch, fpa - lim, fpa + lim)
    else:
        r = telem["r_m"]
        vt = telem["v_tangential_ms"]
        a_t = telem["max_thrust_kn"] * 1000.0 * throttle / (telem["mass_t"] * 1000.0)
        g_eff = telem["local_g_ms2"] - vt * vt / r
        hold = math.degrees(math.asin(clamp(g_eff / a_t, -1.0, 1.0))) if a_t > 0.0 else 90.0
        vr_ref = clamp((P["s2_target_alt"] - alt) / 100.0, -50.0, 150.0)
        pitch = clamp(hold + P["s2_vr_gain"] * (vr_ref - vr), P["s2_pitch_min"], P["s2_pitch_max"])

    return {
        "throttle": throttle,
        "pitch_deg": pitch,
        "stage_sep": stage_sep,
        "fairing_jettison": jettison,
    }
