# SITE_PARAMS bounds (`research/14` §3.4, `research/05` §9)
Every `SITE_PARAMS` value must stay inside `[min, max]`, and `t_bus_heater_k < t_bus_target_k < t_bus_shed_k`.

| Key | Default | Min | Max | Meaning |
| --- | --- | --- | --- | --- |
| `duty_max` | 1.0 | 0.0 | 1.5 | Ceiling of the duty governor |
| `t_bus_target_k` | 325.0 | 290.0 | 330.0 | Governor setpoint (5 K below 335 K derate) |
| `t_bus_shed_k` | 333.0 | 300.0 | 335.0 | Hard duty cut above this |
| `t_bus_heater_k` | 250.0 | 240.0 | 270.0 | Heater on below this (nominal floor 245 K) |
| `battery_min_frac` | 0.35 | 0.15 | 0.60 | Load shed below this |
| `heater_kw` | 20.0 | 0.0 | 150.0 | Heater power when on |
| `cryo_ullage_kpa` | 225.0 | 200.0 | 280.0 | Cryocooler on above this (relief vent at 285 kPa) |
| `evade_risk_pct` | 1.2 | 0.5 | 5.0 | `evade_conjunction` above this `collision_risk_pct` |
| `duty_step` | 0.05 | 0.01 | 0.25 | Governor step per tick |

# Autonomy stand facts
- $750 per run; scenarios: `lunar_night`, `cme_storm`, `cryo_boiloff`, `silica_glaze`, `high_heat`, `kessler_debris`, `orbital_conjunction`; 1–72 ticks; seed 42 by default.
- Passing gate requires `outcome = "survived"` and `min_health >= 0.90`.
