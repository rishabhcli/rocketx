# 08 · Risk register and validation questions

## 1. Risk register

Likelihood (L) and impact (I) are rated High / Medium / Low.

| # | Risk | L | I | Mitigation | Trigger → response |
| --- | --- | --- | --- | --- | --- |
| R1 | **Spec drift** | H | M | Compare the simulator ICDs, catalog, and telemetry with the planning constants | Recheck the twin and action fixtures when a field or constant changes |
| R2 | **Match horizon differs from the planning model** | H | H | Read `default_match_ticks` and `tick_ms` from `/v1/health` | Recalculate payback and reduce capital spend if the operating horizon is shorter |
| R3 | **Durable API differs from the design** | M | M | Keep workflow and gateway interfaces separate with an SQL fallback | Verify backends before enabling them |
| R4 | **First flight fails and we lose the free starter** | M | H | 4-gate qualification; HITL with seeds and payload mass; insure the payload; never weather-override | Failure → `engineer.flight` fix loop (`14` §6); rebuild vehicle; keep the second attempt on the same pad |
| R5 | **Azure deploy friction** (student subscription limits, ACR Tasks paused, provider registration) | M | M | Providers confirmed during setup; local amd64 builds; VM fallback; leader lease lets a laptop act safely meanwhile | Over 20 min blocked → VM; over 40 min → laptop actor while fixing Azure |
| R6 | **Two actors drive the company** (laptop + Azure) → double spends | M | H | Leader lease with a fencing token (`13` §3.2) + deterministic idempotency keys + the `dev:` prefix for manual `curl` smoke tests (`13` §5.2) | Lease contention alarm on `/status`; stop the laptop daemon after the first Azure deploy (`06` §9) |
| R7 | **Stream gaps** (16-tick retention) lose receipts or playback | M | M | Persistent ingestor first; HTTP backfill on `stream_lagged`; keep the reconnect path well tested | `buffer_evicted_before_seq` non-null → log it, one cold resync |
| R8 | **Revenue asset dies** (thermal runaway, latch-up, VmError latches actuators at full draw) | M | H | Qualified step_site FDIR on four or more scenarios; thermal-aware duty governor; `AssetCare` workflow | Health < 0.8 → `asset_care` DEGRADED + duty shed + `engineer.site`; < 0.5 → duty 0 and repair |
| R9 | **Anthropic credits drained** by Claude Code + runtime | M | M | Personal subscriptions for building; cost ledger; caching. Policy R9: $40/h soft and $60/h hard; Narrator off at $300 total and Deals at $400. The plan is about $92 for the day (`[S1]`) | > $40 in an hour or > $300 at the Tier 2 gate → shed per `12` §2 (P3, fan-out, votes, cadence) |
| R10 | **Prompt injection from counterparty text** | M | M | Quarantine untrusted text and enforce the typed intent allowlist | Record any blocked intent and the policy decision |
| R11 | **Rate limits / 429** from polling too much | M | L | Budgeted world-cache cadence; backoff 0.35/0.8/1.6 s; one WS per company stream reader | Sustained 429 → halve poll rates |
| R12 | **Compute payload doesn't fit the starter** (power/thermal/mass) | M | M | Calculator during integration; reduced-duty design; `design_parametric_vehicle` for a bigger launcher | Decide at payload readiness review |
| R13 | **Market crowding** cuts compute price | H | M | Lane rotation on realized price; beamed energy hedge; licenses/RFPs | Realized compute price < energy-equivalent → route new capacity to energy |
| R14 | **A critical workstream lacks coverage** | L | H | Define subsystem owners and deputies | Consolidate assignments around ingestion, qualification, and actuation |
| R15 | **Over-scoping** (chasing the Moon before revenue works) | H | H | Decision gates in `03`; showpieces only after the Tier 2 gate | Any lane added after core verification needs everyone's agreement |
| R16 | **Simulator market constraints are unclear** | L | H | Validate allowed actions against the simulator contract | Disable the affected strategy until constraints are clarified |
| R17 | **Secrets leak** in screenshots, git or the stage | L | H | Container App secrets / `.env` with chmod 600, gitignored; `/status` never shows tokens; redacted logs | Rotate the token (re-register?) if leaked; ask organizers |
| R18 | **Azure subscription is suspended** | L | H | Check available capacity and set a budget alert | Reduce the footprint or migrate to the VM path |
| R19 | **Deployment access depends on one operator** | M | M | Document the deployment and assign individual Entra access | Use the fallback path while resolving access |
| R20 | **Model-written flight code runs in a privileged process** (the twin executes Claude's `step()`) | M | M | Sweeps run in a secret-free worker with timeouts; stretch: ACA dynamic sessions / Sandboxes (`11` §2.3) | Any lint bypass or timeout → reject the candidate, log it, show the Reviewer |
| R21 | **The Reviewer rubber-stamps.** "The default failure mode is a grader that approves everything." | M | M | Evidence-requiring rubric; compiled checks first; track the approval rate and show it on Mission Control | Approval rate > 90% over 10 reviews → tighten the rubric |
| R22 | **Runtime work delays flight qualification** (queue, router, canaries, fan-out before anything flies) | M | H | **Tier 1 until the expansion gate passes** (`12` §12): runtime + deterministic captions first, then Chain A, because it unblocks flights. Tier 1 cut order: Narrator → `engineer.site` → Strategist cadence → human mission requests. Never cut the Reviewer, the ref and claims checks, the calibration lock or the canary suite | Chain A not working before launch qualification → stop new roles; pair with Physics on the first flight |
| R23 | **Twin calibration doesn't converge** (the twin can't match the stand within `13` §10.3 tolerances) | M | H | Read the server's constants straight from the stand trace; `engineer.calibration` with `twin_replay`; a human can lock with documented residuals | No lock before launch qualification → a human reviews the diff; lock if every violation is explained by a listed constant, otherwise simplify guidance and fly the most conservative released program (`06` §12) |
| R24 | **Tier 2 creep** (fan-outs and Deals before revenue) | H | M | The `tier2_unlocked` policy param; Tier 2 code paths check it; the unlock is a team decision after the evidence check (`06` §7) | Any Tier 2 work before the unlock → defer it until the unlock |
| R25 | **Local Python too new for the wheels** (Homebrew ships 3.14 and 3.15; some binary wheels may not exist yet) | M | M | `uv python install 3.12` during setup; wheels downloaded for 3.12 (`13` §12) | A pip install fails → `uv venv --python 3.12 --seed` and install from the vendor folder |
| R26 | **Contract drift between sessions** (five sessions invent five schemas) | M | H | Phase 0 merges the full `13` DDL before anyone builds; `CLAUDE.md` points to `13` and `14`; contract changes need standup agreement + `docs/CHANGES.md` | A session's tests fail on another's tables → stop and reconcile against `13` first |
| R27 | **A second pad has no visible live weather** | M | L | Launch from the home pad only until `13` §13 confirms where pad weather appears | Pad visible but no weather → use it only for the dish (coverage), not launches |
| R28 | **Compute revenue lower than planned** (duty, pass fraction or prices worse than `[E2]`) | M | M | Measure from the revenue counter and `link_tier`; re-run `plan_math.py bus` with catalog numbers; the payback table drives the Strategist | Realized $/tick < 70% of plan → re-rank lanes (C energy or D/E Tier 2) |
| R29 | **Prediction ranges are poorly calibrated** | M | M | Register forecasts before the outcome from locked calibration and seeded runs | Inspect the calibration error and link incident reviews to misses |
| R30 | **Restart recovery duplicates actions or exceeds 30 s** | M | H | Reuse idempotency keys, recheck fencing, and enforce drill guards | Require three clean consecutive runs before marking restart recovery verified |
| R31 | **Readiness evidence runs on the dispatch path** | M | M | Precompute dispersions while waiting for weather | Defer optional presentation work and retain all gates |
| R32 | **Kit drags flight 1** (ascent at kit mass, site program or cost not ready) | M | H | Kit go/no-go at payload qualification (G2 + G3 at kit mass; site program through 4 autonomy runs; kit ≤ 40% of cash); `admin mission drop-kit` | Any criterion fails → fly without the kit; kit on flight 2 |
| R33 | **Lunar probe distracts from revenue** | M | M | Only after first revenue; four gates (`10` §4.1); departure search 100–250 ticks, not 3 | Any gate fails or no departure after core verification → skip |
| R34 | **Two live dispatchers** (four laptops with the token) | M | H | `DISPATCH_ENABLED=0` everywhere except S1's laptop, then Azure after lease handover; single-revision mode on Azure | A second lease holder on `/status` → stop it; check `.env` files |
| R35 | **Metered-state trap**: polling `/v1/company/state` costs $145k–$1.45M per minute; compact pulls $7.9k–$262k per minute | M | H | WS ingest; at most one compact pull per 32 ticks (world cache) | Metering line on `/status` rising → find the poller |
| R36 | **Debt-spiral trap**: holding the $2.5M credit line costs $375/tick ($22.5k/min): $3.42M simple / $7.19M compounding for 2.5 hours | M | H | Draw only for positive carry (asset $/tick > 0.00015 × principal); auto-repay | Any draw → the Strategist must cite the carry |
| R37 | **Stand-loop trap**: HITL at quota burns about $192k/min | L | M | R8 spend cap; stand calls only inside `qualify_program` | R8 block count rising → stop the loop |
| R38 | **Weather-override trap**: overriding `scrub` risks the vehicle and kit (1.65× shear + lightning) | L | H | Never send `weather_override`; launch on `caution` only under R6 v2 | — |
| R39 | **Unmanaged-site trap**: a latched `step_site` (VmError or latch → full draw) wrecks an asset in 4 ticks (−28%/tick; NEV 1.10× → 0.05×) | M | H | Official FDIR template, qualified on 4 autonomy-stand runs before launch | Health < 0.8 → duty shed (R8 row above) |
| R40 | **Leaving compute too early**: at base prices compute pays $15.50/kW-tick vs beamed $4.15 (3.74×); energy wins only near Q/Q_cap ≈ 4.2 | M | M | Stay in compute; rotate only on measured realized price | Realized price < energy equivalent for 30+ ticks → re-rank lanes |

## 2. Validation questions

Confirm the configured match horizon and tick rate with `/v1/health`. Record interface differences in the contract and run a targeted test when the documentation is ambiguous.

### Simulator mechanics

9. Is the $1M credit line inside the $4M or on top of it?
10. Starter max-Q: 52 kPa default or 54 kPa (quickstart)? We'll read `max_q_limit_pa` from telemetry, but confirm.
11. Earth radius: 6,371 km (physics table) or about 6,378 km (implied by 465.1 m/s)? What will `body_radius_m` report?
12. Earth rotation per tick: 129.6° (24 h) or 129.955° (sidereal, as the formula implies)?
13. Booster recovery: is `booster_script` simulated from the separation state (only computed after SECO)?
14. If our ingestor misses more than 16 ticks, can we recover an `action_receipt` or `flight_playback` by ID or idempotency key?
15. If `step()` times out or errors mid-burn, does the server hold the last command or set throttle 0?

### Economy and backend

16. Who issues RFPs (the sim or teams)? How often do new ones appear?
17. How are revenue assets appraised in NEV (build cost? market value?). Does a spent upper stage in orbit count as off-Earth infrastructure?
18. Do our Earth spot buys move public prices for other teams (path-independent impact suggests not)?
19. Do compute and beamed-energy revenue require `high_gain_pass` each tick?
20. Which Durable workflow examples cover simulator-like waits, retries, and checkpoint recovery?
21. Which messaging, handoff, review, policy and trace APIs does Durable expose? Is its gateway compatible with the Anthropic SDK?

### Contract details

23. Where do our secondary pads, and their live weather, appear (`whoami`, `/v1/company/state`, or the catalog)?
24. What do `rot_vel_ms` and `v_rel_tangential_ms` mean in the flight VM telemetry: surface speed, or the in-plane component?
25. What `outcome` strings does `flight_playback` use for failures, and what does the flight stand return (trace sample keys, events)?
26. Does the autonomy stand return any `outcome` other than `survived`?
27. Does the hosted MCP expose any action-sending tool? (The portal lists only "14 inspection tools". We plan to send manual actions only with `curl` and `dev:` keys.)
28. What is the maximum length of an `idempotency_key`, and how long are keys remembered?

### Payload and mission assurance

29. Does the flight stand response carry point values (apoapsis, periapsis, max-Q) we can grade predictions against, and in which fields?
30. After `deploy_kit`, does the second stage stay a controllable assembly with its `fuel_t`, able to `launch_transit` (lunar probe)?
31. What are the Moon (and EML/SEL) node ids in `/v1/catalog`?
32. Can `deploy_kit`, `bind_site_autonomy` and `set_policy` go in one batch, and do actions run in order within a tick?
33. What do a compute kit's mass, cost and build time come to on the catalog, and can several kits share one launch?
34. How long are idempotency keys remembered (ticks or minutes)? A Kill It resend must still return `deduplicated: true`.
35. Can the pre-built starter be insured, or only `build_assembly` builds (kits)?
36. What is the Durable SDK surface (package, workflow and gateway calls, trace viewer)? It decides `DURABLE_WORKFLOW_MODE`.
37. Which hosted MCP tools exist by name, and are they all read-only? Any tool that stands, qualifies, launches, trades, submits or uploads goes on our deny list.
38. Do fueled vehicles lose propellant to boil-off while waiting on the pad?
