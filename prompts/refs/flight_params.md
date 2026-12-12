# PARAMS bounds
You may change only these keys, and only inside [Min, Max]. The router rejects any value outside them.

| Key | Default | Min | Max | Unit / meaning |
| --- | --- | --- | --- | --- |
| `kick_alt` | 1200 | 300 | 5000 | m, end of the vertical rise |
| `kick_pitch` | 86.0 | 80.0 | 89.5 | deg above horizontal after the kick |
| `turn_end_alt` | 62000 | 30000 | 90000 | m, where the S1 gravity turn reaches `pitch_floor_s1` |
| `turn_exp` | 0.75 | 0.40 | 1.20 | exponent of the altitude-scheduled pitch curve |
| `pitch_floor_s1` | 18.0 | 5.0 | 35.0 | deg, minimum S1 pitch |
| `q_bucket_frac` | 0.72 | 0.50 | 0.80 | the bucket starts when Q > frac × `max_q_limit_pa` |
| `q_bucket_throttle` | 0.65 | 0.32 | 1.00 | throttle inside the bucket (0.32 is the engine floor) |
| `s1_reserve_t` | 0.0 | 0.0 | 30.0 | t of S1 propellant kept at staging (Tier 2 booster recovery) |
| `fairing_alt` | 112000 | 112000 | 130000 | m. Jettison only above atm_top 110 km; the bound makes this unbreakable |
| `fairing_q_max` | 50.0 | 0.0 | 100.0 | Pa, Q must also be below this to jettison |
| `s2_vr_gain` | 0.025 | 0.005 | 0.100 | deg of pitch per m/s of `v_radial` |
| `s2_pitch_min` | −6.0 | −15.0 | 0.0 | deg |
| `s2_pitch_max` | 35.0 | 10.0 | 60.0 | deg |
| `s2_target_alt` | 220000 | 160000 | 400000 | m, S2 apoapsis target |
| `seco_peri_m` | 155000 | 150000 | 200000 | m, SECO latches at the first step with peri ≥ this … |
| `seco_ecc_max` | 0.15 | 0.02 | 0.20 | … and e < this |
