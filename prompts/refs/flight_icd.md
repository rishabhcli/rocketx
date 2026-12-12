# Flight ICD excerpts
- **Orbit success:** peri ≥ atm_top + 35 km (145 km); e < 0.22; apo < 4 × target_alt; explicit SECO.
- **RUD limits:** Q > `max_q_limit_pa`, which becomes 14 kPa if the fairing is jettisoned in the atmosphere; Q > 5 kPa while Q·sin(aoa) > 0.30·max_q; unfaired heating > 280 kW/m²; axial load > 13 g.
- **Gate thresholds:** G1 needs SECO commanded, peri ≥ 150 km, e < 0.20, apo < 0.9 × 4 × target_alt, peak Q ≤ 0.85 × `max_q_limit_pa` and peak g ≤ 10. G2 needs 50 of 50 seeds.
- **Telemetry:** the raw telem keys (portal flight-VM §2.1). It has no apoapsis or periapsis; derive them via vis-viva.
