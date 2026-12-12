# Flight gate thresholds
| Gate | Pass when |
| --- | --- |
| G0 | Lint: 0 errors (grammar, ≤ 24,576 B, `step` defined) and the ops estimate ≤ 3,000 ops/step mean |
| G1 | Nominal twin: SECO commanded; periapsis ≥ 150 km; e < 0.20; apoapsis < 0.9 × 4 × target_alt; peak Q ≤ 0.85 × `max_q_limit_pa`; peak g ≤ 10; no RUD condition |
| G2 | 50/50 seeds pass G1's criteria with `live wind_shear_ms` included |
| G2R | Reviewer approves with `reproduced = true` verified by code |
| G3 | HITL nominal + 3 seeds all `outcome = success` |
| G4 | Live `flight_playback` `outcome = success` |
