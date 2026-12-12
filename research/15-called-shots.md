# 15 · Called Shots and mission assurance

Mission assurance ties each important action to evidence recorded before and after it. Called Shots records predictions and evaluates them against simulator observations. The restart drill verifies persisted workflow recovery. The GO/NO-GO poll records the checks that allowed or held a launch.

Integrate the checks with the flight twin, policy engine, and persisted mission state. The [Mission Control reference](07-mission-control-and-verification.md) describes the operator view. The [contracts](13-contracts-and-schemas.md) define the data and workflow interfaces.

## 3. Called Shots prediction ledger

### 3.1 What it is

Before an event, the twin, pricer or Strategist registers a prediction row with a range and a basis ref. After the event, a grader matches the server's packet or receipt and writes `hit`, `miss` or `void`. Rows are never edited or deleted; misses stay on screen. Ids are `PR-<n>` (counter `PR`, owner `twin`); the display ref is `pred:PR-n`, never accepted in agent output.

### 3.2 Operational evidence

| On screen (Mission Control, top panel) | Number | Source |
| --- | --- | --- |
| Header: registered · graded · hits · misses · void · open | **Hit rate over graded shots**, e.g. 29/33 (placeholder) | `/status.called_shots` (`13` §11) |
| Latest rows: kind, metric, `lo–hi`, observed, status | e.g. `flight` apoapsis 402–431 km, observed 418.2, `hit` | `predictions` |
| `made_tick` beside `graded_tick`; `basis_ref` → `observed_ref` (`twin:TR-n` → `flight:flt-…`) | The prediction came first | Packet or receipt link |
| Misses, each with a postmortem after Tier 2 unlock (§8) | Linked incident reviews | Incident Analyst (Tier 2) |


### 3.3 Kinds and grading

Full rules: `13` §10.4. One row per metric; several rows may share a `subject_ref`.

| Kind | Registered by (owner) | Range rule (`lo`/`hi`) | Observed source |
| --- | --- | --- | --- |
| `hitl_nominal` | Qualification pipeline (S2), before the stand call | Twin nominal run (seed 0) ∓ the `13` §10.3 tolerance for that metric | Stand response |
| `hitl_seeded` | Qualification pipeline (S2) | Min/max of the 50-seed sweep at the stand's wind shear | Stand response |
| `weather_go` | Qualification pipeline (S2), before the caution stand call | Min/max of the 50-seed sweep at the stand's wind shear | Stand response |
| `flight` | Qualification pipeline (S2), at GO | Min/max of the 50-seed sweep at the live wind shear | `flight:` ref |
| `transfer_arrival` | Qualification pipeline (S2), before departure | Predicted arrival tick ± 1 | Tick the asset reaches the node |
| `asset_revenue` | Pricer (S4), at OPERATING | Pricer band for the lane and dish count (`[E2]`, duty band) | Mean revenue/tick over the first 30 OPERATING ticks |
| `payback` | Pricer (S4), at capex | `[E3]` payback ticks ×(0.75, 1.25); `due_tick = made_tick + hi` | Ticks until attributable revenue ≥ capex |
| `nev_experiment` | Pricer (S4), at experiment start | From the hypothesis (`02` §6) | ΔNEV from `nev_samples` |
| `directive_forecast` | Grader module (S5), copied from each accepted directive's `forecast` | The Strategist's `forecast.lo`/`hi` (`14` §3.1) | Metric at `made_tick + horizon_ticks` |

Metrics are snake_case with a unit suffix: `apoapsis_km`, `periapsis_km`, `max_q_kpa`, `orbit_ok`, `revenue_per_tick_usd`, `payback_ticks`, `delta_nev_usd`, `cash_usd`, `nev_usd`, `arrival_tick`.

**Grading** (grader module inside `twin`, S5, every 5 s; writes only `status`, `observed_value`, `observed_ref`, `observed_tick`, `graded_tick`, `graded_ms`):
- `void` if `observed_tick <= made_tick`, or if the predicted event never happened.
- `hit` iff `lo_value <= observed_value <= hi_value`.
- `miss` otherwise, including a `payback` not paid back by `due_tick`.

**Canary C8** "backdated or impossible forecast": the router rejects a forecast with `lo > hi`, `horizon_ticks` outside [30, 600] or no `basis_refs` (`14` §7). Fixture F7 proves a prediction with `made_tick >= observed_tick` is graded `void` (`14` §8). Canaries become 8/8.

### 3.4 How it is built

About 3 person-hours in total (est.). It reuses the twin, sweep and calibration, the payback calculator, `flight_playback` parsing, revenue counters, `nev_samples` and the Directive schema.

| Piece | Owner | Estimated effort |
| --- | --- | --- |
| `predictions` DDL + counter `PR` in Phase 0 | S1 | in Phase 0 |
| `hitl_nominal` / `hitl_seeded` hooks; `flight` hook at GO through `run_flight(..., wind_shear_ms=None)` (`13` §10.1) | S2 | about 0.5 h |
| Directive `forecast` object, router check, C8 | S3 | about 0.75 h |
| Pricer hooks; grader, panel and optional $ per graded decision from `agent_calls` | S4 (hooks), S5 (grader, panel) | about 1.25 h |

**Minimum evidence:** `hitl_nominal` at the first stand call, `flight` at the first GO, `asset_revenue` at the first OPERATING. Everything else is nice to have.

### 3.5 Data and acceptance criteria

The `predictions` table, ledger contract, and status schema are in `13` §3.4.4, §10.4, and §11. If calibration is pending, report its errors without publishing a hit rate.

## 4. Kill It restart drill

### 4.1 What it is

An operator terminates the acting process during a mission. The supervisor restarts it and records a recovery receipt. Verify the daemon first, then extend coverage to ingestion and agent workers.

### 4.2 Operational evidence

```
az containerapp exec -g $RG -n $APP --command "python -m tools.admin chaos kill daemon"
```

The receipt (display ref `drill:KD-n`) shows `downtime_ms`, `fencing_before` → `fencing_after` (+1), `missions_open_before` / `missions_resumed`, `batches_resent` / `dedup_true`, `duplicate_actions`, `stream_gaps_opened` / `backfilled_packets` / `unrecovered_gaps`, and `verdict`. **The numbers: recovery seconds and 0 duplicate actions.** Pass iff `duplicate_actions = 0`, `downtime_ms <= 30000` and `unrecovered_gaps = 0`.

### 4.3 How it works, and how it is built

Flow: the CLI calls `POST /admin/chaos` on the daemon's localhost admin route → guards → the daemon inserts the drill row with a before-snapshot and returns `drill_id` and the target PID from `/tmp/gs/<process>.pid` → the CLI sends SIGKILL → the supervisor restarts the child after 1 s → the new daemon takes the lease (fencing + 1), reloads open missions and re-sends pending batches with the **same** idempotency keys → it records `deduplicated` flags and completes the row → the CLI polls `GET /admin/chaos/<drill_id>` and prints the receipt.

**Guards (refuse with a reason):** a `stand_runs` row with `status = 'submitted'` (stand calls are not idempotent); another drill with `verdict IS NULL`; a drill in the last 60 s; `policy_params.halt = 1`. **Never a kill button on the public page.**

| Piece | Owner | Estimated effort |
| --- | --- | --- |
| Foundation: the CP3 restart and resend → `deduplicated: true` | S1 | (skeleton) |
| `chaos kill` CLI, admin route, guards, `chaos_drills` row and receipt SQL | S1 | about 1.5 h |
| Deploy config; `az containerapp exec` checked; supervisor restarts children on ACA | S3 | about 0.5 h |
| Panel | S5 | about 0.5 h |
| Rehearsals (three passes in a row) and the REPLAY recording | S1 | 0.5 h |

It reuses the supervisor, the leader lease and fencing, idempotency keys, the ingestor's cursor backfill, `launch_mission` (`13` §7.2) and the restart drill. Add "agents hold no key" to the receipt screen: the `agents` process env has no `sr-` token.

### 4.4 Data and acceptance criteria

See `13` §2.1, §3.4.3, and §11 for the drill protocol and status contract. Require three clean consecutive runs. If a duplicate occurs, fix idempotency before expanding feature work.

## 5. GO/NO-GO launch readiness poll

### 5.1 What it is

Each gate is a station that casts `go`, `no_go` or `hold` with a ref, in this fixed order: `lint` (G0), `twin` (G1), `sweep` (G2), `reviewer` (G2R), `stand` (G3), `calibration` (lock, `13` §10.3), `weather`, `policy` (R0–R16 on the launch batch), `budget` (spend caps). Decision: any `no_go` → `no_go`; otherwise any `hold` → `hold`; otherwise `go`. One `go_polls` row per change in the `launch_mission` decision, not one per tick. Ids `GP-<n>` (counter `GP`, owner `daemon`); display ref `poll:GP-n`.

### 5.2 Operational evidence

Show the latest poll with nine votes, links to evidence, the decision, and flight prediction IDs. Track `polls`, `nogo_caught`, `launches_after_go`, and `failures_after_go`.

### 5.3 The weather station (R6)

| Version | When | Rule |
| --- | --- | --- |
| v1 | First launch | `clear` → `go`; `caution` and `scrub` → `hold`. The current safe behaviour |
| v2 | Active when `policy_params.r6_caution_go = 1` (default `0`) | `clear` → `go`. `scrub` → `hold`, always; `weather_override` is never sent. `caution` → `go` only if a flight-stand run at `wind_shear_ms = max(1.25 × live_shear, live_shear + 5)` within the last 10 ticks, same `program_hash`, `payload_mass_t` and `spaceport_id`, passed every G3 margin, **and** its `weather_go` called shot was registered before the stand call. Otherwise `hold` |

The portal holds only on `scrub`, and the stand's `wind_shear_ms` defaults to live and may be overridden (spec). Cost: $2,000 per caution check (spec; `[W1]`). Rule text: `13` §8.1 and `05` §6.

**At GO:** the daemon asks the twin for the live-shear envelope; the twin registers the `flight` predictions and returns their ids; the daemon writes the `go_polls` row with `prediction_ids_json`, then sends the launch batch (`13` §7.2).

### 5.4 How it is built

About 1.5 person-hours (est.), plus R6 v2. It reuses every existing gate: `13` §7 and §10, R0–R16 and the canaries.

| Piece | Owner | Estimated effort |
| --- | --- | --- |
| `go_polls` DDL + counter `GP` in Phase 0 | S1 | in Phase 0 |
| Row write: one INSERT of the votes the daemon already computes | S1 | about 0.5 h |
| R6 v2 caution rule | S1 | about 0.5 h |
| View | S5 | about 1 h |

### 5.5 Data and acceptance criteria

See `13` §7.2, §8.1, and §11 for the poll contract. If the view is unavailable, inspect the stored rows and keep every launch gate active.

## 6. Mission options

### 6.1 Kit on flight 1

The revenue kit flies on flight 1 by default (it was flight 2). Gain: revenue starts 45–75 min sooner, **+$2.2–3.7M undiscounted** at $813/tick (LEO, one dish; `[E2]`, `[K1]`). Risk-adjusted with an insured kit, a 45-minute gain nets **+$0.9–1.6M** for kit costs of $1–2M at p_fail 0.20–0.35 (`[K1]`; +$0.99–1.63M if the premium were charged only on failure). Expected loss = p_fail × 0.55 × kit cost + 0.08 × kit cost, because the premium is paid whatever happens.

- **Payload readiness.** Fly unladen if the ascent fails G2/G3 at kit mass, the site program fails its autonomy-stand checks, or kit cost exceeds 40% of available cash. Run the first G3 stand at kit mass, because it is criterion (a).
- **Site program:** the official FDIR template (portal "Site autonomy and fault recovery"; `05` §9), qualified with 4 autonomy-stand runs ($3,000, spec) through `qualify submit --mode site`. The site twin is not required.
- **Build:** `build_assembly` with `packed: true`, `insured: true` (+8% premium, 45% RUD payout, spec) and `label: "<Company>-Compute-01"`. The pre-built starter is probably uninsurable [CONFIRM].
- **On arrival, one batch:** `deploy_kit` → `bind_site_autonomy` → `set_policy` [CONFIRM] that all three share one batch.

### 6.2 Launch on `caution`

Only `scrub` aborts on the pad (spec). R6 v2 (§5.3) turns weather holds into launches for $2,000 per check. Each held minute costs 60 × our $/tick once revenue exists (est.).

### 6.3 The spent second stage as a lunar probe

After LEO the starter's second stage keeps about 20–34 t of propellant; the portal's example flight ends with 28.8 t (spec). That is about **5.0–6.7 km/s** of Δv after `deploy_kit` (calc `[L1]`).

| Target from 400 km LEO | Δv needed | Transit | Margin vs 5.0–6.7 km/s (`[L1]`) |
| --- | --- | --- | --- |
| **Lunar orbit, 100 km** (TLI 3.082 + LOI 0.821) | **3.90 km/s** | 13.8 ticks Hohmann; 8.3 ticks at 72 h (`[O2]`, `[O6]`) | +1.1 to +2.8 km/s |
| EML1 halo (approximate) | about 3.7 km/s (est.) | about 11 ticks (est.) | +1.3 to +3.0 km/s |
| Earth escape | 3.18 km/s (`[O5]`, v_inf 0) | 80–280 ticks (est.) | +1.8 to +3.6 km/s |
| GEO from `leo_return` (51.64°) | 4.82 km/s (`[O1]`) | 0.61 ticks | +0.2 to +1.9 km/s |
| Mars orbit (stretch) | 5.67 km/s (`[L1]`) | 719 ticks (`[O3]`) | −0.7 to +1.1 km/s |

Lunar orbit needs less Δv than GEO from 51.6°, and it is not a landing. It costs $0 cash: one extra `launch_transit` with an explicit `tof_hours` from J2000 elements; the server has no auto-Lambert. A LEO node advances 216.3° per tick and nearly repeats every 5 ticks (calc `[L2]`), so **the departure-phase search covers 100–250 ticks, not 3** (`05` §10).

**Gates (all four):** the second stage stays controllable after `deploy_kit` [CONFIRM]; Moon node ids from `/v1/catalog` [CONFIRM]; the 100–250-tick departure search; a `transfer_arrival` called shot registered first. **Owner S2, Tier 1.5 stretch, never before first revenue and never delaying the revenue path.** Risk: if the stage is appraised as a fleet asset and wrecks, its NEV weight falls from 1.10× to 0.05× (spec); measure its appraisal first.

### 6.4 Multi-kit launches

`launch_transit.kits` is a list (spec). When the kit mass allows, fly several kits within the 13.5 t payload at T/W ≥ 0.85 (`[A1]`). Each deployed kit is one more operating asset, counted at 1.10× in NEV (spec). It is an option once the kit mass is known [CONFIRM]. Every active asset needs a bound `step_site`, and more mass leaves less Δv for §6.3.

### 6.5 Traps (est., from portal metering and credit terms; also in `08` §1 and `02`)

| Trap | Size (est.) | What we do |
| --- | --- | --- |
| Polling `/v1/company/state` every tick | $145k–$1.45M per minute (full); $7.9k–$262k (compact) | WS ingest; one cold pull per 32 ticks |
| Debt spiral: holding the $2.5M line | $375/tick = $22.5k/min; held for 2.5 hours, $3.42M simple / $7.19M compounding | Draw only for positive carry; auto-repay |
| Test-stand loops | $192k/min at quota | The R8 spend cap |
| `weather_override` | A lost starter or kit (1.65× shear plus lightning, spec) | Never sent |
| Unmanaged `step_site` | Wreck in 4 ticks; 1.10× → 0.05× | Cookbook FDIR + autonomy stand |
| Leaving compute too early | Compute $15.50 vs beamed $4.15 per kW-tick at base | Rotate only on measured realized price |

## 7. Integration details (Claude, Azure, Durable)

| Partner | Upgrade | Owner, when | Where |
| --- | --- | --- | --- |
| Claude | **Cache-economics meter:** read share and $ saved per card from `agent_calls`; opt-in cache diagnostics (`diagnostics` with `previous_message_id`, GA, via `extra_body` if untyped) [CONFIRM] the shape and enum strings; reason stored in `agent_calls.cache_miss_reason`; a pytest that a second identical request has `cache_read_input_tokens > 0` | S3 | `14` §1.1, `11` §1 |
| Claude | Request contract: top-level automatic caching on looping cards (keep the 1 h system marker); drop `context_management` from Tier 1 (option at ≥ 150k input tokens); round-3 `xhigh` by per-message effort, else `high` every round; price each `usage.iterations[]` entry by its own model (add Opus 5.5 $4/$20, Fable 5.1 $10/$50); log `stop_details.recommended_model`; `eager_input_streaming` off | S3 | `14` §1.1 |
| Claude | `04` §3.5 wording: `minLength`/`maxLength` are unsupported and may be rejected, not "ignored" | S3 | `04` §3.5 |
| Azure | Single-revision mode, never traffic-split (two revisions = two ingestors and two daemons); pin Key Vault secret versions (unpinned refresh restarts the revision); dynamic sessions need "Session Executor" **and** "Contributor" and send no logs to Log Analytics (stays a stretch) | S3 | `11` §2.3, `06` §9 |
| Azure | Stretch: Claude SDK OpenTelemetry spans → Application Insights with one saved KQL query [CONFIRM] the distro package name | S3, optional | `11` |
| Durable | If Durable offers workflows: `DURABLE_WORKFLOW_MODE=durable` at least for `launch_mission`, every transition citing its `receipt:`/`packet:` ref. Otherwise `sql` plus the `durable_mirror` that posts each checkpoint and stores `durable_run_id` [CONFIRM] | S1, decided during backend selection | `13` §6, `11` §3 |

## 8. Expansion priorities

After the core launch and revenue workflows meet the Tier 2 gate, prioritize postmortems on prediction misses, Design Bureau fan-out, Deals voting with quarantined messages, and scheduled canary runs. Evaluate optional trading, cloud isolation, and hot standby after recovery and qualification are reliable.

## 10. Integration dependencies

1. Create the prediction, poll, and recovery tables with their counters during bootstrap.
2. Register nominal predictions before the first flight stand. Record launch polls and flight predictions before dispatching.
3. Register the revenue prediction when the asset enters `OPERATING`.
4. Require three consecutive recovery drills with no duplicate actions or unrecovered gaps and ≤ 30 s downtime.
5. Enable the R6 caution rule after its test-stand and evidence checks pass. Use the v1 hold behavior until then.

## 11. Confirmations for this doc

| Item | Owner | Default if unconfirmed |
| --- | --- | --- |
| HITL stand response fields (apoapsis, peak Q, sampled dispersions?) [CONFIRM] | S2 | Grade seeded runs and flights against our 50-seed envelope |
| `deploy_kit` + `bind_site_autonomy` + `set_policy` in one batch [CONFIRM] | S1 | Two batches on consecutive ticks |
| Kit mass, cost and build time; several kits within 13.5 t [CONFIRM] | S4 + S2 | One kit |
| Second stage controllable after `deploy_kit`; Moon node ids in `/v1/catalog` [CONFIRM] | S2 | No lunar probe |
| Whether the starter can be insured [CONFIRM] | S4 | Insure only the kit |
| Supervisor restart time and `az containerapp exec` on our app [CONFIRM] | S1 + S3 | Rehearse; REPLAY fallback |
| Cache diagnostics shape and enum strings; OpenTelemetry distro package [CONFIRM] | S3 | Meter from `usage` alone; skip the KQL stretch |
| Durable workflow API during backend selection [CONFIRM] | S1 | `sql` engine plus `durable_mirror` |
