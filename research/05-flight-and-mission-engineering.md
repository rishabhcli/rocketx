# 05 · Flight and mission engineering: from dry pad to revenue in orbit

**Owner:** the Physics lead (S2), with the Engineer agent (`14` §3.3–§3.5).

**Goal:** qualify the starter lifter, reach orbit, and deploy a revenue asset when the payload passes readiness checks.

**Sources:**
- Every **(spec)** number comes from `resources/official-portal-offline.md`.
- Every **(calc)** number cites a `calc/plan_math.py` label.
- Values marked *ASSUMED* are re-read from `/v1/catalog` during setup (`06` §4).

## 1. Starter Lifter Mk-I: the numbers we fly

| Item | Stage 1 | Stage 2 |
| --- | --- | --- |
| Propellant (spec) | methalox, 410 t (78% LOX / 22% LCH4 = 319.8 / 90.2 t) | hydrolox, 110 t (85.7% / 14.3% = 94.3 / 15.7 t) |
| Engines (spec) | 9 × 890 kN, ε = 16, reusable | 2 × 580 kN, ε = 78 |
| Vacuum Isp (calc `[A1]`, `[A7]` T-04) | 356.6 s | 463.8 s |
| Sea-level thrust (calc `[A7]` T-06) | 6,726.8 kN (η_p 0.8398 at sea level) | n/a (η_p 0.3934 at sea level; S2 lights high) |
| Mass flow (calc) | 2,290.77 kg/s (the same at sea level and in vacuum) | 255.0 kg/s |
| Dry-mass floor (calc `[A7]` T-08) | 31.6 t | 10.0 t |
| Full-throttle burn (calc) | about 179 s | about 431 s |
| Fairing (spec, quickstart) | 4.8 m × 12.5 m, **max-Q 54 kPa** (`FairingSpec` default is 52 kPa; read `max_q_limit_pa` from telemetry). Mass ASSUMED 2.0 t | |
| Other (spec) | 14 m² solar, 12 m² radiator; LEO class 13.5 t | |

**Thrust-to-weight and Δv** (calc `[A1]`, fairing 2.0 t ASSUMED). The fairing is still attached at S2 ignition, because it jettisons at 112 km (§3), so the "fairing on" column is the one that applies.

| Payload | Liftoff mass | T/W at liftoff | **S2 ignition T/W, fairing on** (off) | Vacuum Δv S1 + S2 | Margin vs the ASSUMED 9,400 m/s to LEO |
| --- | --- | --- | --- | --- | --- |
| 0 t | 564 t | 1.22 | **0.970** (0.986) | 4,545 + 11,307 = 15,852 m/s | +6,452 m/s |
| 5 t | 569 t | 1.21 | **0.931** (0.946) | 4,464 + 9,646 = 14,111 m/s | +4,711 m/s |
| 10 t | 574 t | 1.20 | **0.896** (0.910) | 4,386 + 8,516 = 12,902 m/s | +3,502 m/s |
| 13.5 t | 577 t | 1.19 | **0.873** (0.886) | 4,334 + 7,903 = 12,236 m/s | +2,836 m/s |
| 20 t | 584 t | 1.18 | **0.833** (0.845) | 4,239 + 7,008 = 11,247 m/s | +1,847 m/s |

- **S2 lights below T/W 1 for every payload.** S2 T/W 0.85 caps the payload at 17.2 t, and T/W 0.80 at 25.9 t (`[A1]`).
- **A 10 t S1 landing reserve costs 203 m/s** at 13.5 t (12,236 → 12,033 m/s, `[A1]`).
- **Portal example vs our budget.** The portal's `flight_playback` example (Kourou → `leo_return`, 162 × 225 km) expended **9,140 m/s** (`delta_v_expended_ms`) and ended with **28.8 t** of propellant (`propellant_remaining_t`) (spec). Our ASSUMED 9,400 m/s is 260 m/s conservative. **Keep 9,400 for budgeting** until flight 1's own `delta_v_expended_ms` replaces it. The leftover propellant feeds the lunar probe (§10.1).

**What this implies for guidance:**

1. **Low liftoff T/W (about 1.2) means high gravity losses.** Don't pitch over early or the vehicle sags. Run full throttle until the Max-Q bucket.
2. **Stage 2 starts below T/W 1, so S1 must loft it.** At 100 km, S2 can hold altitude only above a minimum horizontal speed (`[A4]`, vertical thrust only):

   | S2 T/W | Minimum v_t at 100 km |
   | --- | --- |
   | 0.80 | 3,291 m/s |
   | 0.87 | 2,528 m/s |
   | 0.89 | 2,263 m/s |
   | 0.95 | 1,145 m/s |
   | 0.99 (above μ/r²) | holds at any speed |

   S2 guidance must manage `v_radial` actively (§4.1).
3. **Light payloads leave large margins.** Flights with no payload or about 5 t can afford conservative steering, and are candidates for GEO (§10).

## 2. Orbit success criteria and RUD limits (Earth, physics §4.3)

**Success** needs all of these:
- **Periapsis ≥ atm_top + 35 km = 145 km.** The skeleton cookbook guards at 152 km; we latch SECO at **155 km**, and gate G1 at **150 km** (§5).
- **Eccentricity < 0.22.**
- **Apoapsis < 4 × target_alt**, where target_alt = max(`target_alt_m`, atm_top + 35 km). With `target_alt_m` = 0 that is apoapsis < 580 km; with 400 km it is < 1,600 km (`[A5]`). Read `target_alt_m` from telemetry for the chosen node.
- **Explicit SECO:** the program must return `throttle: 0.0` (active throttle < 0.01) while inside the envelope.

**Ascent RUD limits:**
- Q above `max_q_limit_pa` (54 kPa for the starter fairing). It drops to **14 kPa if the fairing is jettisoned inside the atmosphere**.
- Q above 5 kPa while Q·sin(AoA) > 0.30·max_q. So **don't steer hard at high Q**.
- Unfaired heating above 280 kW/m².
- Axial load above 13 g.

**Radius note.** The flight engine's Earth radius is 6,371 km. The catalog's `leo_return` (a = 6,778 km) implies 6,378 km, so "400 km" in the flight engine is a 7 km lower orbit than in the catalog (`[A5]`). Read `body_radius_m` from telemetry; calibration (§11) settles which radius the server uses.

## 3. Ascent controller: parametric, so the agent tunes numbers, not code

There is **one** parametric `step(telem, mem)`. A PARAMS block at the top of the file sets all of its behaviour, and uploads differ only in that block. The Engineer agent may change PARAMS **only inside these bounds**; the router rejects anything else (`14` §3.3).

| Key | Default | Min | Max | Meaning |
| --- | --- | --- | --- | --- |
| `kick_alt` | 1200 | 300 | 5000 | m, end of the vertical rise |
| `kick_pitch` | 86.0 | 80.0 | 89.5 | deg above horizontal after the kick |
| `turn_end_alt` | 62000 | 30000 | 90000 | m, where the S1 gravity turn reaches `pitch_floor_s1` |
| `turn_exp` | 0.75 | 0.40 | 1.20 | shape of the altitude-scheduled pitch curve |
| `pitch_floor_s1` | 18.0 | 5.0 | 35.0 | deg, minimum S1 pitch |
| `q_bucket_frac` | 0.72 | 0.50 | 0.80 | the bucket starts at Q > frac × `max_q_limit_pa` |
| `q_bucket_throttle` | 0.65 | 0.32 | 1.00 | throttle inside the bucket (0.32 is the engine floor) |
| `s1_reserve_t` | 0.0 | 0.0 | 30.0 | t of S1 propellant left at staging (Tier 2 booster recovery, §7) |
| `fairing_alt` | 112000 | 112000 | 130000 | m, jettison altitude (below) |
| `fairing_q_max` | 50.0 | 0.0 | 100.0 | Pa, Q must also be below this to jettison |
| `s2_vr_gain` | 0.025 | 0.005 | 0.100 | deg of pitch per m/s of `v_radial` error |
| `s2_pitch_min` | −6.0 | −15.0 | 0.0 | deg |
| `s2_pitch_max` | 35.0 | 10.0 | 60.0 | deg |
| `s2_target_alt` | 220000 | 160000 | 400000 | m, S2 apoapsis target |
| `seco_peri_m` | 155000 | 150000 | 200000 | m, SECO latches at the first step with peri ≥ this … |
| `seco_ecc_max` | 0.15 | 0.02 | 0.20 | … and e < this |

**Fairing rule.** The resolved contradiction: jettison at `alt_m > 112 km` and Q < `fairing_q_max`, and never lower.
- `h_asl = max(0, alt) + max(0, elevation) ≥ alt_m`, so at 112 km the density is exactly 0 for any pad elevation (`[A3]`, `[A7]` T-01).
- That means the 14 kPa "jettisoned in atmosphere" downgrade can't happen.
- The cookbook skeleton's `alt > 95000` is also survivable on a nominal profile: at 95 km and 2.5 km/s, Q is 13.4 Pa and q̇ is 4.6 kW/m² (`[A3]`). But it is inside the atmosphere, so it depends on the trajectory not sagging. We don't use it, and the bounds table makes 112 km the minimum.

**VM rules that bite** (the linter catches all of these):
- No `is` / `is not` (use `== None`).
- No `try`, `lambda`, `class`, `with`, `global`, `del`, `assert` or `yield`.
- No `//=`, `%=` or `**=`.
- Only `import math`.
- Collections hold at most 256 items. Source is at most 24,576 bytes. `mem` is 64 KB.
- The built-in `clamp(x, lo, hi)` is available.
- **Op budget:** 4,000 ops per step and 12M per flight. The per-flight cap binds only after 1,500 s at full use (`[A6]`).

## 4. Guidance math for the five flight regimes

The flight VM gives raw state only: no apsides and no helper values (flight-VM §2.1). Each regime below lists the equations the program computes every 0.5 s step. Tier 1 flies only §4.1. §4.2 is Tier 2, and §4.3–§4.5 are stretch work, kept so that the Engineer and Design Bureau prompts can cite them.

### 4.1 Ascent (Tier 1)

- **Orbit from state.** Each step computes the orbit from the state:

  ```text
  r = r_m;  v² = v_radial² + v_tangential²;  ε = v²/2 − μ/r;  h = r·v_tangential
  e = sqrt(max(0, 1 + 2·ε·h²/μ²));  p = h²/μ
  r_p = p/(1 + e);  r_a = p/(1 − e) if e < 1 else ∞
  peri_alt = r_p − R;  apo_alt = r_a − R          (μ = body_mu_m3_s2, R = body_radius_m from telem)
  ```

  Check: r 6,526 km, v_r 0, v_t 7,886.965 m/s gives 155 × 400 km and e 0.018425 (`[A7]` T-10).
- **S1 pitch program:**
  - 90° below `kick_alt`.
  - Then `kick_pitch − (kick_pitch − pitch_floor_s1)·x^turn_exp`, with `x = clamp((alt − kick_alt)/(turn_end_alt − kick_alt), 0, 1)`.
- **AoA protection.** When Q > 5 kPa, limit the commanded pitch so that `|pitch − flight_path_angle| ≤ asin(min(1, 0.25·max_q/Q))`. That leaves a 17% margin under the 0.30 RUD rule.
- **Max-Q bucket:**
  - `Q = dyn_pressure_pa` (from telemetry; the twin computes ½ρv_air² with ρ(h_asl), `[A2]`).
  - The throttle is `q_bucket_throttle` while Q > `q_bucket_frac × max_q_limit_pa`, and 1.0 otherwise.
  - The G1 limit is 0.85 × max_q: 45.9 kPa at 54 kPa, or 44.2 kPa at 52 kPa (`[A8]`).
- **Staging:** `stage_sep` when `stage_idx == 0` and `stage_fuel_t ≤ s1_reserve_t + 0.5`.
- **S2 closed loop.** With `a_T = max_thrust_kn·1e3·throttle/(mass_t·1e3)`:

  ```text
  θ_hold = asin(clamp((μ/r² − v_t²/r)/a_T, −1, 1))                    ([A4] altitude-hold pitch)
  v_r_ref = clamp((s2_target_alt − alt_m)/100 s, −50, 150) m/s        (fixed 100 s time constant; structure, not a PARAM)
  pitch = clamp(θ_hold + s2_vr_gain·(v_r_ref − v_radial), s2_pitch_min, s2_pitch_max)
  ```

  Below `θ_hold` the stage sinks; the `v_r` term lofts it toward the apoapsis target, then flattens it as `v_t` builds and centripetal acceleration takes over.
- **SECO.** Set `mem["seco"] = True` at the first step with `peri_alt ≥ seco_peri_m` and `e < seco_ecc_max`. From then on, return `throttle: 0.0` every step; it never re-lights.

### 4.2 Booster landing (Tier 2, `booster_landing` phase)

- **Retrograde is not the default.** An omitted pitch holds +90° (radial up). Command `pitch = degrees(atan2(−v_radial, −v_h))` with `v_h = v_rel_tangential_ms` (surface-relative). That points thrust against the surface-relative velocity, between +90° and ±180° during descent. `[CONFIRM]` the meaning of `v_rel_tangential_ms`.
- **Drag and terminal speed** (`[B1]`). `A_ref = clamp(6.5 + 0.045·m_prop_s1_t, 7, 28)` m², and `Cd = 1.15`. The reading of `m_prop_s1_t` matters:

  | Reading | A_ref | β at a 5 t reserve | Terminal speed at sea level |
  | --- | --- | --- | --- |
  | Stage **capacity** (410 t) | 24.95 m² | 1,277 kg/m² | 143 m/s |
  | **Fuel left** | 7.00 m² | 4,550 kg/m² | 270 m/s |

  `[CONFIRM]` the reading with one $2,000 standalone booster stand run.
- **Q limit 72 kPa** (plan to 85%, `[B2]`). From the standalone stand state (62 km, v_r +380 m/s), the stage passes 40 km at 1,724 m/s.
  - Capacity reading: peak Q 40.4 kPa, so **no entry burn**.
  - Fuel-left reading: 143.9 kPa, so an **entry burn** to 1,124 m/s is needed: 600 m/s, 5.8 t.
- **Landing burn (suicide burn)** (`[B3]`):
  - One engine gives 747.4 kN at sea level (239.2 kN at the 0.32 throttle floor). At a 5 t reserve the hover throttle is 0.48.
  - Ignite when `alt_m ≤ 1.2·v²/(2·(n·F₁/m − g))`. From 143 m/s that is about 965 m with one engine, or about 199 m with three, before the 1.2 margin.
  - Then `throttle = clamp(m·(v²/(2·alt) + g)/(n·F₁), 0.32, 1.0)`.
  - Touchdown at ≤ 3.5 m/s.
  - The landing burn uses about 275 m/s, or 3.3 t.
- **Site.** The ballistic impact from the stand state is about 342 km downrange, inside the ASDS window of 20–680 km. RTLS needs a reversal of about 2.2 km/s (24 t), so **choose ASDS** (`[B4]`).

### 4.3 Atmospheric reentry (stretch)

- **Ballistic entry is too hot.** At the stand default (8,006 m/s, −3.5°) the peak is 9.71 g and 728–2,931 kW/m² for 3–5 m capsules of 4–14 t. Every case is above the 220 kW/m² burn-through threshold (`[R1]`).
- **Fly lift-up.** Equilibrium glide gives `D/m = (g − v²/r)/(L/D)_eff`, and heating falls to 192–325 kW/m² at `(L/D)_eff` 0.5 (`[R2]`).
- **Command** `aoa_cmd_deg` up to ±30 and `bank_deg`:
  - `(L/D)_eff = (L/D)_max·(aoa/30)·cos(bank)`
  - `C_D,belly = 1.35 + 0.95|aoa|/30`
  - Modulate the bank to keep q̇ under 200 kW/m².
- **Ablation** starts above 140 kW/m². Chutes land at most 14 t, and touchdown must be ≤ 8 m/s.

### 4.4 Powered descent (stretch)

- **Touchdown limits** (`[P1]`): 7.5 m/s where g0 ≥ 0.05 m/s², otherwise `clamp(0.45·v_esc, 1.2, 4.5)`. That gives 4.50 m/s for Phobos (R ASSUMED 11.1 km) and 2.74 m/s for Deimos.
- **Same braking law as §4.2,** with `local_g_ms2`.
- **Divert:** `divert_cmd_ms` 0–12, only below 800 m. The slope after divert must be ≤ 28°. Arm `anchor_grapple` below 40 m on microgravity bodies.
- **Moon:** a 100 km circular orbit is 1,634 m/s, the Δv floor for the descent.

### 4.5 Orbital docking (stretch)

- **Clohessy-Wiltshire equations** in the Hill frame (x radial, y along-track), with n = 1.1314e-3 rad/s at 400 km (`[D1]`):

  ```text
  ẍ − 3n²x − 2nẏ = a_x;   ÿ + 2nẋ = a_y;   |a| ≤ max_rcs_accel_ms2 (0.45 m/s²), thrust_x/y ∈ [−1, 1]
  ```

- **Approach law:** `v_cmd = min(1.5, sqrt(0.15² + 2·0.05·(r − 2)))` along the line of sight. Approach times are 44 / 77 / 211 / 677 s from 50 / 100 / 300 / 1,000 m.
- **Capture:** within 900 s at range ≤ 2.2 m, closing speed ≤ 0.45 m/s and cone ≤ 18°, which means |x| ≤ 0.680 m at 2.2 m.
- **RCS propellant:** 3.52 kg per m/s at 10 t.

## 5. The qualification pipeline (test-driven flight software)

Every program version passes these gates. The qualification pipeline stores each gate's evidence with the program hash, so nothing advances on an agent's claim (`13` §7.1, §10.2):

| Gate | Tool | Pass criterion | Cost |
| --- | --- | --- | --- |
| G0 Lint | `tools/lint_vm.py` (cookbook) + ops estimator | 0 errors; ≤ 24,576 B; mean ops estimate ≤ 3,000 per step | $0 |
| G1 Twin, nominal | Calibrated 0.5 s polar RK4 twin (§11) | SECO commanded; peri ≥ 150 km; e < 0.20; apo < 0.9 × 4 × target_alt; peak Q ≤ 0.85 × `max_q_limit_pa`; peak g ≤ 10; no RUD | $0 |
| G2 Dispersion | 50 seeds: atm 0.985–1.015, thrust 0.99–1.01, wind −1 to 1, plus the live `wind_shear_ms` | **50/50** pass G1's criteria | $0 |
| G2R Review | Fresh-context Reviewer with its own 5-seed reproduction (`14` §3.6) | Code-computed `approve` | about $0.13 |
| G3 HITL | `POST /v1/company/test-stand/flight` at our spaceport, envelope azimuth and payload, nominal + seeds 1–3 | All 4 `outcome = success`; the first nominal run also builds the calibration and grades the `hitl_nominal` called shot (§11) | $8,000 |
| G4 Flight | Real `launch_transit` after a `go` GO/NO-GO poll (§6 weather rule; `13` §7.2) | `action_receipt` ok + `flight_playback` success; grades the `flight` called shots | Vehicle + fuel |

- **Why G1 uses 150 km, not 160 km.** SECO latches at 155 km, so a 160 km gate could never pass. 150 km keeps a 5 km margin over the server's 145 km floor while the twin's SECO target sits 5 km higher.
- **Calibration is a gate too.** No flight program binds to a real vehicle until a twin calibration is locked (R12, `13` §10.3).
- **Entry path for the first program.** The human-written base program enters with `python -m ground_segment.twin.qualify submit --mode flight --phase ascent --name ascent-v1 --source flight_sw/ascent_param.py --envelope '{...}'`. That writes a `programs` row (`status='draft'`, `patch_ref='human:<n>'`) and runs G0 → G1 → G2 at once. The daemon then starts `qualify_program` for subject `program:<hash>`, and the Reviewer is spawned as `rv:program:<hash>:1` (subject kind `'program'`). The kit's site program uses `--mode site --source flight_sw/site_fdir.py` (§9). Details: `10` §4, `13` §7.1.
- **Called shots at the gates** (S2's hook, `13` §10.4): `hitl_nominal` before the first G3 stand call (§11), `weather_go` before a caution-check stand call (§6), `flight` at GO (§12), and `transfer_arrival` before a transfer departs (§10.1).

## 6. Launch geometry, ground dishes and the second pad

- **Azimuth.**
  - `cos(inc) = cos(lat)·sin(az)`, and the azimuth must lie inside `[min_azimuth_deg, max_azimuth_deg]` from `whoami`. The rotational assist is `465.1·cos(lat)·sin(az)` m/s.
  - Run `python3 research/calc/plan_math.py azimuth --lat <lat> --min-az <min> --max-az <max>` with the catalog's node inclinations (`--inc node=deg`). In the team repo this folder lives under `research/` (`06` §2).
  - **Worked case:** Cape Canaveral (28.57°, corridor 35–120°) into `leo_return` (51.64°) gives **(45.0, 288.83, 3.95)**: azimuth 45°, assist 288.83 m/s, plane-change residual 3.95 m/s (`[O4]`). Into `leo_freeflyer` (28.5°) it gives (90.0, 408.47, 9.37). That is about 120 m/s more assist, but the node is not a market hub.
- **Market hubs:** `leo_equatorial`, `leo_return`, `sso_polar`, `meo_ring`, `geo_ring` (P2P books exist there). `leo_freeflyer` is the undisturbed microgravity node.
- **Weather: the GO/NO-GO weather station** (R6; rule text `13` §8.1, the poll `15` §5). The portal holds only on `scrub`: "scrub aborts safely on the pad unless `weather_override: true`". `caution` launches normally at the live shear (spec, "White-box physics", synoptic weather line).
  - `clear` → `go`.
  - `scrub` → `hold`, always. `weather_override` is never sent: it launches through 1.65× wind shear (≥ 52 m/s) plus a lightning RUD hazard (spec).
  - `caution` under **R6 v1** (flight 1; `policy_params.r6_caution_go = 0`, the bootstrap default) → `hold`. This is the current safe rule.
  - `caution` under **R6 v2** (S1, at the Tier 2 gate; `r6_caution_go = 1`) → `go` only if both checks pass, otherwise `hold`:
    1. A flight-stand run at **`wind_shear_ms = max(1.25 × live_shear, live_shear + 5)`** within the last 10 ticks, with the same `program_hash`, `payload_mass_t` and `spaceport_id`, succeeded with every G3 margin passing. The stand's `wind_shear_ms` defaults to the live synoptic shear and may be overridden (spec, "Flight VM and HITL", flight-stand request table).
    2. Its `weather_go` called shot (min/max of the 50-seed sweep at that shear) was registered before the stand call.
  - **Cost vs a hold** (`[W1]`): $2,000 per check. One check breaks even against a **2.5-tick** hold once the payload would earn $813/tick (LEO), or 1.7 ticks at $1,190/tick (GEO). A 60-tick hold forgoes $48.8k. Before first revenue a hold also slips first revenue and the Tier 2 gate, tick for tick.
  - **At GO** the daemon asks the twin for the live-shear envelope: `run_flight(program_hash, params, *, seeds, destination_node, spaceport_id, launch_azimuth_deg, payload_mass_t, phase="ascent", calibration_id=None, requested_by_task=None, wind_shear_ms=None)` with `wind_shear_ms` = the live shear (`13` §10.1). The twin registers the `flight` called shots, and the daemon writes the GO poll row before it sends the launch batch (`13` §7.2).
  - `next_clear_eta_ticks` drives the workflow timer.
  - The cap is 4 surface launches per company per tick (spec).
  - `[CONFIRM]` how often `caution` occurs at our port, and whether stand weather at an overridden `spaceport_id` is live there.
- **Ground dishes and revenue.** Compute revenue needs a `high_gain_pass` (spec).
  - One dish sweeps 129.6° per tick with a ±118° cone, so it sees a target **65.56%** of ticks (16 or 17 ticks of every 25; `[C1]`).
  - A second dish at another pad gives union coverage `min(360, 236 + separation)/360`. That is **100% once the separation is ≥ 124°**, 90.56% at 90°, and 96.11% at 110° (`[C2]`).
  - The second pad + dish costs $900k ($250k for the dish). The dish pays back in 274 / 144 / 101 ticks for 1 / 2 / 3 clusters at duty 1.0 (`[E3]`).
  - **A second pad buys dish coverage and weather diversity** (a second storm front, so one `scrub` doesn't ground us). **It does not double launch cadence:** a pad is operational 12 ticks after the build, and surface launches are capped at 4 per company per tick (spec). Vehicles, qualification and weather set the cadence, not pads.
  - Pick the site with `python3 research/calc/plan_math.py pads --home <id> --catalog simulator-specs/catalog.json`. It ranks by coverage, then by margin past 124°, then weather, then cost.
- **GEO is not geostationary against the dish.** GEO moves 129.956° per tick while the dish moves 129.6°, so a GEO asset drifts 0.356° per tick against one dish: about 664 ticks in view, then 349 out (`[C1]`, ASSUMED target longitude). Two well-separated dishes remove the outage.
- **Downlink cap.** Friis bandwidth clamps at 500,000 kbps anywhere in Earth orbit. That would carry 416.7 PFLOPs, so the downlink never limits a cluster near Earth. It starts to bind beyond 0.26 AU (`[C3]`). Light lag stays at 1 tick out to 31 AU (`[C4]`).

## 7. Booster recovery (Tier 2, from flight 3, once ascent is boring)

- **Reserve.** S1 must be `reusable: true` (it is) and keep more than 0.1 t of fuel at separation. Set `s1_reserve_t` (§3) by landing site and A_ref reading:

  | Landing | Reserve needed | Basis |
  | --- | --- | --- |
  | ASDS, capacity reading | about 5 t | Landing burn only, 3.3 t, plus margin |
  | ASDS, fuel-left reading | about 12 t | Entry burn 5.8–7.3 t + landing burn 3.3 t + margin |
  | RTLS | about 24 t + | Boostback; don't (`[B4]`) |

  A 10 t reserve costs 203 m/s of payload Δv (§1).
- **Program.** Upload a separate `booster_landing` program; the HITL stand takes `booster_script` alongside the ascent script. Guidance is in §4.2.
- **Limits:** Q ≤ 72 kPa, load ≤ 14.5 g, touchdown ≤ 3.5 m/s. ASDS 20–680 km downrange, or RTLS within 1.5 km of the pad.
- **Payoff:** 62% off the Stage 1 share of the next build, and recovered boosters count in NEV (spec).
- **RTLS in the portal example.** The portal's `flight_playback` example shows `booster_recovered: true`, `booster_touchdown_ms` 1.9 and `booster_pad_error_m` 820, inside the RTLS window of ≤ 1,500 m (spec). It is illustrative, but RTLS looks like a designed-for outcome `[CONFIRM]`. **Our plan stays ASDS** (`[B4]`: RTLS needs about a 2.2 km/s reversal, 24 t) unless the portal or a $2,000 booster stand run shows a cheaper RTLS.

## 8. Payloads, kits and the standard bus

The path to a revenue satellite. Field names are confirmed against `/v1/schema` during setup, and the exact payloads are in `13` §5.4.

1. **Design.** Either `register_blueprint` (frame `frame_orbital` + `compute_cluster` + `solar_array` + `battery_bank` + `radiator` + comms as needed) or `design_parametric_vehicle` with `solar_area_m2` / `radiator_area_m2`.
   - **The `vacuum_only` cliff:** anything with solar > 300 m², radiator > 220 m², cargo > 80 t, `frame_shipyard`, or a nuclear or electric part becomes `vacuum_only`, which can't be built on Earth.
   - `[CONFIRM]` whether a modular `register_blueprint` bus avoids the cliff ($0 readback).
2. **Build.** `build_assembly {blueprint_id, node_id: <home_spaceport_id>, packed: true, insured: true, label: "<Company>-Compute-01"}` gives an insured payload kit: +8% premium, 45% RUD payout (spec). Insurance pays when p_fail > 0.178 (`[E5]`). The label is accepted as `kit_id`. `insured` exists only on `build_assembly`, so the pre-built starter is probably uninsurable (`02` §5) `[CONFIRM]`.
3. **Launch.** `launch_transit` with `kits: [label]` on **flight 1** (§8.1).
4. **Deploy.** Upload the released site program before launch (`upload_site_autonomy`). On arrival send **one batch**: `deploy_kit {kit_id: label}` → `bind_site_autonomy` (mandatory) → `set_policy {enabled: true, duty_cycle}`. `[CONFIRM]` that all three can share one batch and run in order within the tick, and which id `bind_site_autonomy` takes for an assembly created in the same batch.

**Power and thermal sizing at the cliff** (calc `[T1]`–`[T4]`; solar 0.408 kW/m² and radiator 0.469 kW/m² are ASSUMED):
- **Capacity:** an Earth-built bus tops out near **122.4 kW of solar and a P_rad_cap of 103.2 kW**.
- **Duty and output.** Holding 330 K, 5 K under the 335 K derate:

  | Orbit | Duty | Output | Limited by |
  | --- | --- | --- | --- |
  | LEO | 0.432 | 1.94 PFLOPs | power, then thermal |
  | GEO | 0.614 | 2.76 PFLOPs | thermal |

- **Full power isn't Earth-buildable.** A full 180 kWe needs 668 m² of solar in LEO or 450 m² in GEO, beyond the cliff. Duty 1.5 needs 675 m² and a 235 kW P_rad_cap, so vacuum-built buses only.
- **Revenue at those duties** (`[E2]`, one cluster, no rivals):

  | Orbit and duty | One dish | Two dishes |
  | --- | --- | --- |
  | GEO, duty 0.66 | $1,190/tick | $1,803/tick |
  | LEO, duty 0.449 | $813/tick | $1,235/tick |
  | (unrealistic) duty 1.0 | $1,791/tick | $2,702/tick |

- **Battery** (`[T4]`): 94.4 kWh covers one physical LEO eclipse. The conservative per-tick bound is 528.8 kWh (LEO) and 62.2 kWh (GEO). `[CONFIRM]` how the sim averages sunlight within a tick.

**The bus workflow** takes under 3 minutes, once the catalog is cached:
1. Read the module numbers with `jq` from `simulator-specs/catalog.json`.
2. Run `python3 research/calc/plan_math.py bus --solar-kw <rated kW> --rad-cap-kw <P_rad_cap kW> --batt-kwh <kWh> --node leo` (then `--node geo`). Add `--cryo-kw` if the bus has tanks.
3. Read off `duty_cycle`, the steady bus temperature, PFLOPs, revenue per tick and the battery verdict.
4. Paste them into the payback table (`13` §9.2, option keys `cluster_leo_dutyX` / `cluster_geo_dutyX`) and into the payload readiness decision (§8.1).

### 8.1 Kit on flight 1 (default) and the payload readiness decision

**The revenue kit flies on the first launch** when its ascent and site qualification pass and the cost stays within the cash limit.

**the payload readiness decision** (when G3 is due). Flight 1 switches to a unladen qualification flight only if one of these holds:
- (a) the ascent at kit mass hasn't passed G2/G3 at payload qualification;
- (b) the kit's site program (the official FDIR template, §9) hasn't passed its 4 autonomy-stand runs at payload qualification;
- (c) the kit costs more than 40% of cash.

**Why** (`[K1]`; LEO, one dish, $813/tick; insured; p_fail 0.20–0.35; kit $1–2M):

| Kit on flight 2 instead | Revenue forgone (GEO at $1,190/tick) | Risk-adjusted gain of flying it on flight 1 |
| --- | --- | --- |
| 45 min later | $2.20M ($3.21M) | +$0.88M to +$1.57M |
| 75 min later | $3.66M ($5.36M) | +$1.83M to +$2.74M |

- Net = (1 − p) × revenue gained − p × 55% × K − 8% × K. The premium is paid at build whatever happens; charging it only on failure overstates the gain (+$0.99M to +$1.63M at 45 min).
- **Break-even failure odds at 45 min: 0.77** for a $1M kit and **0.62** for a $2M kit. Fly the kit unless flight 1 is likelier than that to fail.
- Insurance beats self-insuring at both odds, since both exceed 0.178 (`[E5]`).
- `[CONFIRM]` the kit's build cost, mass and build time. A lost kit also costs its rebuild time, which `[K1]` doesn't count.

### 8.2 Several kits per launch

`launch_transit.kits` is a list (spec). When the kit mass allows, fly more than one kit: each deployed kit is one more operating asset.
- **Limit:** total payload ≤ **13.5 t** (LEO class, spec). S2 ignition T/W then stays ≥ 0.873, above 0.85 (`[A1]`). Qualify G2/G3 at the total `payload_mass_t`.
- Kit mass is `[CONFIRM]`.
- Each kit needs its own bound `step_site` with FDIR (§9). An unmanaged site program can wreck an asset in 4 ticks of thermal runaway (spec).
- More mass leaves less for the probe: a 13.5 t payload at 9,400 m/s leaves about 20.3 t in S2, which is 5.00 km/s once empty (`[L1]`).

## 9. Off-Earth FDIR (`step_site`) for revenue assets

- **Starting point.** Use the cookbook template and keep its priority order:
  1. `sel_latched` → power-cycle, duty 0, EDAC scrub.
  2. `collision_risk_pct` > `evade_risk_pct` → `evade_conjunction`.
  3. Load shed when the battery falls below `battery_min_frac`.
  4. Thermal: heater below `t_bus_heater_k`, hard duty cut above `t_bus_shed_k`, and a governor that raises `duty_cycle` toward `duty_max` by `duty_step` per tick while the bus stays under `t_bus_target_k`.
  5. Cryocooler above `cryo_ullage_kpa`.
- **SITE_PARAMS bounds.** These are the router's whitelist for `engineer.site` (`14` §3.4):

  | Key | Default | Min | Max |
  | --- | --- | --- | --- |
  | `duty_max` | 1.0 | 0.0 | 1.5 |
  | `t_bus_target_k` | 325.0 | 290.0 | 330.0 |
  | `t_bus_shed_k` | 333.0 | 300.0 | 335.0 |
  | `t_bus_heater_k` | 250.0 | 240.0 | 270.0 |
  | `battery_min_frac` | 0.35 | 0.15 | 0.60 |
  | `heater_kw` | 20.0 | 0.0 | 150.0 |
  | `cryo_ullage_kpa` | 225.0 | 200.0 | 280.0 |
  | `evade_risk_pct` | 1.2 | 0.5 | 5.0 |
  | `duty_step` | 0.05 | 0.01 | 0.25 |

  The router also requires `t_bus_heater_k < t_bus_target_k < t_bus_shed_k`.
- **Qualification.** The kit's site program is the **official FDIR template** (portal "Site autonomy and fault recovery"). It qualifies with **4 autonomy-stand runs** ($750 each, $3,000; 72 ticks, seed 42) on `high_heat`, `cme_storm`, `kessler_debris` and `orbital_conjunction`, through `qualify submit --mode site` (§5). Add `cryo_boiloff` if there are tanks. A pass is `outcome = survived` with `min_health ≥ 0.90`. The site twin is **not** required for it; the site twin and `engineer.site` come after first-flight integration.
- **Why this matters.** A VmError or an unhandled latch **freezes actuators at full draw**. That is where assets die and NEV collapses to 0.05×.

## 10. Transfers beyond LEO: Lambert / porkchop spec (J2000)

- **The server needs a caller-computed `tof_hours`** (1.0–200,000) for every orbital or inter-body `launch_transit`. It evaluates the patched-conic Lambert solution at (departure tick, TOF) and charges the burns to the vehicle's propellant (spec). `transfer_mode` is one of `hohmann`, `lambert`, `fast_burn` or `low_energy`. Our solver only chooses **when** and **how long**.
- **Inputs:**
  - Node `orbital_elements` from the catalog (J2000; a, e, i, Ω, ω and the anomaly at epoch).
  - μ of the central body.
  - The current tick, at 8.64 h per tick.
- **Propagation:** the cookbook Kepler propagator gives r and v for each node at time t.
- **Lambert:**
  - A single-revolution, prograde universal-variable solver (Bate–Mueller–White) or Izzo, giving `v1` and `v2`.
  - `Δv = |v1 − v_dep| + |v_arr − v2|`.
  - Unit test: for coplanar circular orbits with a 179.9° transfer angle at the Hohmann TOF, it must reproduce the `[O1]` coplanar Δv within 1%. Exactly 180° is singular, because the transfer plane is undefined.
- **Porkchop grid:**
  - Departure tick offset 0…N in 1-tick steps (8.64 h). **Use N = 100–250 inside Earth orbit** (`[L2]`), and up to one synodic period for planets.
    - A 400 km node advances 216.3° per tick and nearly repeats every 5 ticks (1.5° drift). N = 3 samples only 4 phases and leaves a 143.7° hole.
    - At N = 100 the LEO-to-Moon phase gap is down to 4.6° (4.8° at 560 km); at N = 250 every 400 km phase is sampled within 1.5°.
    - The Moon crosses a given LEO plane every 37.9 ticks, so 100–250 ticks span 2.6–6.6 crossings.
    - The search costs 1.7–4.2 real minutes of waiting and $0 of local compute.
  - TOF from 0.5× to 2× the Hohmann TOF in 40 steps.
  - Keep the minimum Δv with `Δv ≤ vehicle Δv × 0.9`, where vehicle Δv comes from mass, propellant and Isp.
  - Output `(depart_tick, tof_hours, Δv, transfer_mode)`.

**Worked cases** (calc):

| Case | TOF | Δv | Notes |
| --- | --- | --- | --- |
| Cape → `leo_return` (ascent) | — | — | Azimuth tuple (45.0, 288.83, 3.95) (§6) |
| **`leo_return` (400 km, 51.64°) → `geo_ring`** (Hohmann, plane change at apogee) | **5.291 h (0.61 ticks)** | **2.398 + 2.423 = 4.820 km/s** | Coplanar would be 3.854 km/s (`[O1]`) |
| `leo_freeflyer` (560 km, 28.5°) → `geo_ring` | 5.317 h | 4.163 km/s | `[O1]` |
| `leo_equatorial` (400 km, 2.5° ASSUMED) → `geo_ring` | 5.291 h | 3.857 km/s | `[O1]` |
| TLI from 400 km | 119.6 h (13.8 ticks) Hohmann; 72 h (8.3 ticks) | 3.082 km/s; 3.106 km/s (+24 m/s) | A 72 h transfer has apogee 514,362 km (`[O2]`) |
| Earth → Mars (Hohmann) | 258.9 d = 719 ticks (12.0 real minutes) | v∞ 2.945 km/s out, 2.649 km/s in; 3.569 km/s from 400 km (Oberth) | Synodic 779.9 d = 2,166 ticks = 36.1 real minutes, so windows open during the afternoon (`[O3]`, `[O5]`) |

**GEO with the starter (planning insight, calc).** This assumes the ascent used exactly the ASSUMED 9,400 m/s and that the S2-plus-kit assembly can make the orbital transit with its remaining propellant. `[CONFIRM]` both on the first flight's `propellant_remaining_t`.
- A **5 t payload** keeps about 4.71 km/s after reaching LEO (§1). That is enough for GEO from `leo_freeflyer` (4.163 km/s, about 550 m/s margin) or `leo_equatorial` (3.857 km/s), but **not** from `leo_return` (4.820 km/s).
- A **13.5 t payload** keeps about 2.84 km/s, so it can't reach GEO at all.
- GEO raises duty-limited compute revenue per cluster by about 46% ($1,190 vs $813 per tick with one dish, `[E2]`). That makes a light GEO compute kit worth evaluating at the payload readiness decision (§8.1).
- These figures carry the payload. **After `deploy_kit` the empty S2 keeps 5.00–6.74 km/s** (20–34 t left, `[L1]`): enough for GEO from `leo_return` or for lunar orbit (§10.1).

### 10.1 The spent second stage as a lunar probe (Tier 1.5 stretch for the flight workstream)

After `deploy_kit`, the starter's second stage stays in LEO with its leftover hydrolox. One more `launch_transit` sends it to lunar orbit: our "far" milestone, at $0 cash. The Moon is 384,400 km out, about 10× GEO's distance, for less Δv than GEO from 51.64° (3.903 vs 4.820 km/s).

**Δv budget** (`[L1]`; S2 Isp_vac 463.8 s, dry 10.0 t; margins in km/s):

| Propellant left | Payload aboard | Δv (km/s) | Lunar orbit 3.903 | Escape 3.176 | GEO from 51.64° 4.820 | Mars orbit 5.666 |
| --- | --- | --- | --- | --- | --- | --- |
| 20.0 t | 0 t (kit deployed) | 5.000 | +1.097 | +1.824 | +0.180 | −0.666 |
| 28.8 t (portal example) | 0 t | 6.170 | +2.268 | +2.994 | +1.350 | +0.504 |
| 34.0 t | 0 t | 6.743 | +2.840 | +3.566 | +1.922 | +1.077 |
| 20.0 t | 5 t (kit not deployed) | 3.856 | **−0.047** | +0.679 | −0.965 | −1.810 |
| 28.8 t | 5 t | 4.876 | +0.973 | +1.700 | +0.056 | −0.790 |
| 34.0 t | 5 t | 5.386 | +1.483 | +2.210 | +0.566 | −0.280 |

- Propellant left at orbit ranges from 20.3 t (13.5 t payload, 9,400 m/s ascent) to 33.7 t (no payload, 9,140 m/s) (`[L1]`).
- Lunar orbit needs **13.6 t** of propellant with the kit deployed, or 20.4 t with 5 t still aboard. **Deploy the kit first.**

**Plan:**
1. **Transit 8–14 ticks:** 72 h = 8.3 ticks (+24 m/s), or Hohmann 119.6 h = 13.8 ticks (`[O2]`, `[O6]`).
2. **Departure search** over 100–250 ticks (§10, `[L2]`), computed locally from J2000 catalog elements.
3. **Called shot first:** register a `transfer_arrival` prediction (metric `arrival_tick`, predicted tick ± 1) before departure (`13` §10.4).
4. **Send** `launch_transit {assembly_id: <S2 id>, destination_node: <Moon node>, tof_hours, transfer_mode}` with an explicit `tof_hours`. The server has no auto-Lambert: it evaluates the patched-conic Lambert at (departure, `tof_hours`) and computes the ejection and capture burns (spec).

**Gates (all must hold):**
- The S2 stays a controllable assembly after `deploy_kit`, and `launch_transit` is allowed on it `[CONFIRM]`.
- Moon node ids come from `/v1/catalog .nodes[]` `[CONFIRM]`.
- The departure search covers 100–250 ticks, not 3.
- The `transfer_arrival` called shot is registered before departure.
- First revenue has started. **The probe never delays the revenue path.**

**Owner:** flight workstream, after first revenue.

**Risks:**
- **Boil-off while waiting.** Every real minute in LEO is 60 ticks, or 21.6 sim days. Relief valves vent above 285 kPa ullage (spec), and a passive S2 has no cryocooler. Read the S2's `fuel_t` from `telemetry_pulse` every tick after SECO. If it falls, depart at the first good tick after first revenue, or drop the probe. `[CONFIRM]` whether a passive stage boils off.
- `[CONFIRM]` whether an under-fuelled transfer is rejected with no state change, and whether capture burns are charged at departure.
- If the S2 is appraised as a fleet asset, a frozen or wrecked S2 at the Moon drops from 1.10× to 0.05× of its value in NEV (spec). Check the S2's appraisal first.
- Far-side occlusion (`occluded_blackout`) delays receipts (spec).

**Follow-ons:**
- **Earth escape or Sun–Earth L1/L2** ("escape orbit" is the portal's own milestone wording): about 3.18–3.3 km/s from 400 km (`[O5]`, `[L1]`), and roughly 30–100 sim days (80–280 ticks, 1.5–4.7 real minutes) of transit. Use the second revenue flight's S2, if Sun–Earth L-point node ids exist `[CONFIRM]`.
- **Mars orbit is a risky stretch.** 5.666 km/s needs 24.7 t of propellant with nothing aboard (`[L1]`). Only the 28.8–34 t cases have margin (+0.50 to +1.08 km/s), and an off-Hohmann departure costs 0.1–0.5 km/s more. Transit takes 719 ticks (12 min), with windows every 2,166 ticks (36 min) (`[O3]`). That is 259 sim days of LH2 boil-off exposure unless a cryo `step_site` is bound (spec).

## 11. Twin sanity tests and calibration

The twin must pass these **before any G1 result counts** (expected values from `[A7]`, nominal dispersions):

| Test | Check | Expected |
| --- | --- | --- |
| T-01 | Drag is exactly 0 at or above atm_top | ρ(110 km) = 0; ρ(115 km) = 0 |
| T-02 | Taper above 104 km | ρ(104 km) = 1.299316e-06; ρ(108 km) = 2.551573e-07 (τ = 1/3) |
| T-03 | H_eff switch at 12 km (a 19% density step) | ρ(11.999 km) = 0.310190; ρ(12.001 km) = 0.250451 |
| T-04 | Vacuum Isp from ε | Isp_vac(378 s, ε 16) = 356.5578 s; Isp_vac(455 s, ε 78) = 463.7907 s |
| T-05 | Backpressure η_p | η_p(p 101,325, ε 16) = 0.8398; η_p(101,325, ε 78) = 0.3934; η_p(p 0) = 1.0000 |
| T-06 | Thrust and Isp both scale by η_p, so mass flow is unchanged | S1 F_max at sea level 6,726.80 kN; mdot 2,290.77 kg/s at sea level = in vacuum |
| T-07 | Throttle floor | F(0.10) = F(0.32); F(0.0) = 0 |
| T-08 | Dry-mass floors | S1 31.6272 t; S2 9.9887 t |
| T-09 | Fairing drag | A_ref 18.096 m², f 2.6042, C_d_base 0.2107; C_d at M 0.5 / 1.05 / 2.0 = 0.2253 / 0.4907 / 0.2840; ×2.75 unfaired |
| T-10 | Vis-viva | r 6,771 km, v_t 7,672.599 m/s gives a circular 400 km orbit; r 6,526 km, v_t 7,886.965 m/s gives 155 × 400 km, e 0.018425 |
| T-11 | Energy conservation in coast | Above 110 km with throttle 0: \|ΔE/E\| ≤ 1e-8 over one orbit (11,090 RK4 steps of 0.5 s) |
| T-12 | Geometry and gravity | `evaluate_earth_azimuth(28.57, 35.0, 120.0, 51.64) == (45.0, 288.83, 3.95)`; surface μ/R² = 9.8203 m/s² (not g0) |

**Calibration** (mandatory, `13` §10.3):
- **Diff and tolerances.** After the first G3 nominal run, the pipeline diffs the twin against the stand trace field by field: alt, v_r, v_t, Q, mass, stage, event times, peaks and SECO state. It reads the server's own constants from the trace (`max_q_limit_pa`, `body_radius_m`, `rot_vel_ms`, `target_alt_m`) and applies the tolerance table.
- **Out of tolerance:** the `engineer.calibration` agent proposes bounded constants and proves them with `twin_replay`. The pipeline replays them independently, and a Reviewer checks the result.
- **Lock:** a human locks the calibration before any flight program binds (R12). The daemon writes the `approvals` row (rule R3, `intent_ref='calibration:<CAL-n>'`, deadline 900 ticks), and a human approves it with the admin CLI, which exists during integration (`10` §2.1).
- **Called shots** (`13` §10.4): a `hitl_nominal` called shot's range is the twin nominal (seed 0) point ∓ the `13` §10.3 calibration tolerance for that metric (`apoapsis_km`, `periapsis_km`, `max_q_kpa`, `orbit_ok`). It is registered before the stand call, and the stand response grades it.
- **Signatures to expect** (`[A8]`):

  | Cause | Effect |
  | --- | --- |
  | S2 dry +0.5 t | −78.8 m/s Δv |
  | Fairing +1 t (S1 portion) | −14.8 m/s |
  | Payload +1 t | −170.5 m/s |
  | 52 vs 54 kPa limit | Q target 44.2 vs 45.9 kPa |
  | 6,371 vs 6,378 km radius | `alt_m` 7 km apart at the same radius; g at 400 km 8.6943 vs 8.6763 m/s² |
  | 100 m of pad elevation | Near-ground density × 0.9886 |

## 12. First-flight sequence (first launch; matches `06` §6)

1. **Check the launch corridor:** `whoami` → lat, corridor, weather. Run `plan_math.py azimuth`. Pick the destination node and azimuth, and read `target_alt_m` for it.
2. **Verify the twin:** twin core + T-01–T-12 green (60–90 min is realistic). Start from the portal cookbook's linter and local RK4 pipeline; extend it, don't rewrite it. The ICD diff was done during setup (`06` §4).
3. **Qualify the ascent:** the bus check (§8) fixes the kit mass. Parametric controller → `qualify submit --mode flight` (§5) → G0, G1, then G2 50/50 at kit mass. In parallel, the kit's site program (the FDIR template) → `qualify submit --mode site` → 4 autonomy-stand runs (§9).
4. **Review and refuel:** the Reviewer approves the base program (G2R, `rv:program:<hash>:1`). In parallel, `launch_mission` starts while the program is still qualifying (`13` §7.2), buys propellant (LOX 415 / LCH4 91 / LH2 16 t) and refuels (414.1 / 90.2 / 15.8 t) → `FUELED`. `[CONFIRM]` whether a fueled vehicle loses propellant on the pad.
5. **Calibrate against the stand:** register the **`hitl_nominal` called shot**, then G3 nominal ($2k) → calibration diff → the daemon raises the approvals row → a human approves → `CAL-1` locked (§11). Then G3 seeds 1–3 → `RELEASED`.
6. **Check payload readiness:** (§8.1), once G3 has passed or failed. By default the kit flies on flight 1.
7. **After release:** upload and bind (R12 and R13 guard `FUELED`), then wait in `AWAITING_WEATHER`. Flight 1 flies under R6 v1: `clear` only (§6).
8. **GO:** the **GO poll** row is written with every station's vote. On `go`, the twin registers the **`flight` called shots** at the live shear, and the daemon sends `launch_transit {assembly_id: "asm_starter_lifter_1", destination_node, launch_azimuth_deg, kits: ["<Company>-Compute-01"]}`. **The first launch carries the kit.** Wait for the `action_receipt` (`tr-` id), then `flight_playback`. Book success only on the packet.
9. **On arrival:** one batch, `deploy_kit` → `bind_site_autonomy` → `set_policy` (§8). At `OPERATING` the pricer registers the **`asset_revenue` called shot**. First revenue comes on the first `high_gain_pass` tick (65.56% of ticks with one dish, `[C1]`).
10. **On failure:** `engineer.flight` gets the `flight:` ref within seconds. S2 runs a human fix in parallel with round 1; whichever passes G2 first goes to review, then G0–G3 (`12` §4 Chain A, `06` §12). Start the replacement `build_assembly` at once (the vehicle, and the kit if it was lost); R13 still blocks binding until release.
11. **After first revenue:** the lunar-probe stretch (§10.1). Read the S2's `fuel_t`, search departures over 100–250 ticks, register `transfer_arrival`, then send `launch_transit` with `tof_hours`.
