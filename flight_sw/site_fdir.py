# Kit site program (S5): official FDIR template, portal "Site autonomy and fault recovery"
# (resources/official-portal-offline.md P:2176-2229) + SITE_PARAMS of research/05 §9.
# Priority: 1 latch-up -> 2 conjunction -> 3 load shed -> 4 thermal governor -> 5 cryo (-> 6 dust/glaze).
# Lint:   python3 tools/lint_vm.py flight_sw/site_fdir.py step_site
# Submit (S5, once the kit blueprint exists; do not run before):
#   python -m ground_segment.twin.qualify submit --mode site --phase site --name site-fdir-v3 --source flight_sw/site_fdir.py --envelope "$(cat flight_sw/site_fdir.envelope.json)"
# Keys: telem/actuator names from portal "Flight VM" §3. Units [CONFIRM]: battery_pct and health are
# fractions 0..1 and collision_risk_pct is percent, as the portal template compares them (0.25, 0.92, 1.2).
# [CONFIRM] mem persists by in-place mutation between ticks (portal gives only the 16,384 B limit).
# Confirmed live 2026-12-12: the VM accepts a top-level dict constant (ascent-v2's PARAMS compiled and flew, SR-2..SR-5).

# SITE_PARAMS: the only block an engineer.site patch may change (research/05 §9, research/14 §3.4 bounds).
SITE_PARAMS = {
    "duty_max": 1.0,
    "t_bus_target_k": 325.0,
    "t_bus_shed_k": 333.0,
    "t_bus_heater_k": 250.0,
    "battery_min_frac": 0.35,
    "heater_kw": 20.0,
    "cryo_ullage_kpa": 225.0,
    "evade_risk_pct": 1.2,
    "duty_step": 0.05,
}


def step_site(telem, mem):
    P = SITE_PARAMS
    # .get with safe defaults: a KeyError is a VmError, which latches actuators at full draw.
    cmd = {
        "enabled": True,
        "duty_cycle": 1.0,
        "heater_kw": 0.0,
        "cryocooler_kw": 0.0,
        "coolant_loop": "dual",
        "edac_scrub": telem.get("edac_seu_count", 0) > 0,
        # Repair early and keep repairing while structural_parts last: at sso_polar debris wore ~2.7%/tick and
        # LM-H-1-0's kit (no parts aboard) died in ~20 ticks; waiting for 0.92 lost the race.
        "auto_repair": telem.get("health", 1.0) < 0.99 and (
            telem.get("inv_structural_parts", 0.0) > 0.0 or telem.get("repair_parts_needed_t", 0.0) > 0.0),
    }

    # 1. Clear radiation latch-up immediately (power-cycle, duty 0, EDAC scrub)
    if telem.get("sel_latched", False):
        cmd["avionics_power_cycle"] = True
        cmd["duty_cycle"] = 0.0
        cmd["edac_scrub"] = True
        return cmd

    # 2. Evade orbital debris conjunctions
    if telem.get("collision_risk_pct", 0.0) > P["evade_risk_pct"]:
        cmd["evade_conjunction"] = True

    # 4a. Duty governor (persistent): step toward duty_max below t_bus_target_k, back off above it
    t_bus = telem.get("bus_temp_k", 293.0)
    gov = mem.get("gov_duty", min(1.0, P["duty_max"]))
    if t_bus < P["t_bus_target_k"]:
        gov = min(P["duty_max"], gov + P["duty_step"])
    else:
        gov = max(0.0, gov - P["duty_step"])
    mem["gov_duty"] = gov
    cmd["duty_cycle"] = gov

    # 3. Shed load during active flares, incoming CMEs (cme_eta_ticks is -1.0 when none), or low battery
    batt = telem.get("battery_pct", 1.0)
    cme_eta = telem.get("cme_eta_ticks", -1.0)
    flare = telem.get("flare_active", False) or (cme_eta >= 0.0 and cme_eta <= 2.0)
    if flare:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.15)
    elif batt < 0.25:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.10)
    elif batt < P["battery_min_frac"] or (batt < 0.45 and telem.get("solar_flux", 1.0) < 0.1):
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.35)

    # 4b. Thermal envelope 245..335 K (freeze < 218 K, runaway > 395 K)
    if t_bus < P["t_bus_heater_k"]:
        cmd["heater_kw"] = clamp(max(P["heater_kw"], (P["t_bus_heater_k"] + 2.0 - t_bus) * 3.5),
                                 0.0, max(90.0, P["heater_kw"]))
        cmd["coolant_loop"] = "stowed"
    elif t_bus > P["t_bus_shed_k"]:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.45 if t_bus < 360.0 else 0.0)
        cmd["coolant_loop"] = "dual"

    # 5. Active ZBO cryocooling before 285 kPa relief venting
    max_ullage = max(telem.get("lox_ullage_kpa", 0.0), telem.get("lh2_ullage_kpa", 0.0),
                     telem.get("lch4_ullage_kpa", 0.0))
    if max_ullage > P["cryo_ullage_kpa"] and batt > 0.30 and t_bus < 340.0:
        cmd["cryocooler_kw"] = clamp((max_ullage - (P["cryo_ullage_kpa"] - 5.0)) * 1.4, 8.0, 95.0)

    # 6. Clear lunar/Martian dust and auger glaze when power is healthy
    if telem.get("solar_dust_coat", 0.0) > 0.12 and batt > 0.50:
        cmd["eds_dust_sweep_kw"] = 12.0
    if telem.get("auger_glaze_mm", 0.0) > 0.8 and batt > 0.50:
        cmd["bakeout_kw"] = 20.0
        cmd["drill_rpm"] = -40.0

    return cmd
