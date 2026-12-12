# Twin-vs-stand calibration tolerances
Every tolerance must hold at every sample for a within_tolerance verdict.

| Field | Tolerance |
| --- | --- |
| `alt_m` | max(250 m, 0.5%) |
| `v_radial_ms` | 5 m/s |
| `v_tangential_ms` | max(10 m/s, 0.3%) |
| `dyn_pressure_pa` | max(300 Pa, 3%) |
| `mass_t` | 0.2 t (inclusive) |
| `stage_idx` | Equal at every sample; `stage_sep_t` within 1.0 s |
| `fairing_jettison_t` | Within 2.0 s |
| `peak_q_pa` | 3% |
| `peak_g_load` | 0.2 g |
| SECO | Both commanded; `seco_t` within 2 s; periapsis and apoapsis within 2 km |
| Constants read from the trace | Equal (any mismatch is a violation) |
