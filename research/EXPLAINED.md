# EXPLAINED: what we are building, in plain technical language

This is the whole plan in one read, about 25 minutes. It explains *what* we build and *why it works*. The numbered docs (`00`–`15`) hold the exact contracts, prompts, numbers and dependencies. Where this page and a numbered doc disagree, the numbered doc wins. Pointers like `13` §2 tell you where to dig.

**Tags used here:**
- **(spec)**: stated in the official portal (`resources/official-portal-offline.md`).
- **(calc)**: printed by `calc/plan_math.py` under the label in brackets, e.g. `[E2]`.
- **[CONFIRM]**: we can't know it until the live server and docs are up.

---

## 1. Overview

We are building **an autonomous space company that runs itself on Azure** inside the Space Race simulation:
- It launches rockets, deploys revenue-earning satellites and gets paid every second, with no human at the controls.
- A small team of **Claude agents** does the thinking: strategy, flight-software fixes, review.
- A **deterministic program** (the "daemon") is the only thing allowed to touch the game. Agents can only *propose*. Code checks every proposal, and the game server has the final word.

Mission assurance has three parts:

1. **Called Shots** records predictions before the underlying events and compares them with simulator observations.
2. **Kill It** verifies that a restarted dispatcher resumes in-flight work without duplicating spend.
3. **GO/NO-GO** records each launch check and the evidence behind its vote.

---

## 2. Simulation and economics

### 2.1 The simulation (spec)
- **A shared, live physics sim** behind a REST API, with a WebSocket stream per team. Every team plays on its own "company plane" in the same world.
- **Time:** 1 tick per real second, and each tick is **8.64 sim hours**. One real minute is about 21.6 sim days. Things happen fast: a 5-day transfer to the Moon takes about 14 real seconds.
- **Reading the world:** the server streams packets, each keyed by `(stream_epoch, seq)`, and **remembers only the last 16 ticks**. If we miss packets for more than 16 s, we must backfill over HTTP or lose them. Some extra snapshot reads cost money.
- **Acting on the world:** `POST /v1/company/actions` with a batch of actions. Each action carries an **idempotency key**. Send the same key twice and the server answers `deduplicated: true` instead of doing it twice. That is the basis of our "never buy twice" guarantee.
- **Test stands** (paid "hardware-in-the-loop" runs):
  - Flight stand: **$2,000** a run. It flies our flight program in the server's own physics.
  - Autonomy stand: **$750** a run. It tests a satellite's onboard fault-handling program.
  - Limits: 2 concurrent, 16 runs per 10 ticks.
- **Weather** at each spaceport is `clear`, `caution` or `scrub`. Only `scrub` holds a launch. `weather_override: true` flies through anyway, with 1.65× wind shear and lightning risk; **we never send it**.
- **The starter rocket** (Starter Lifter Mk-I, `05` §1):
  - Stage 1 (S1): 9 × 890 kN methalox.
  - Stage 2 (S2): 2 × 580 kN hydrolox.
  - S2 lights with thrust-to-weight of only about 0.87 at a 13.5 t payload `[A1]`, so the ascent must be flown carefully, not just pointed up.

### 2.2 Net enterprise value
- **NEV** (net enterprise value; spec):

  cash + escrowed cash + **off-Earth infrastructure appraised at 1.10× while healthy** (0.05× once wrecked) + fleets, stowed kits, recovered boosters and secondary pads + stockpiles − **debt**.

  Infrastructure in space counts *more* than the cash spent on it, as long as it stays healthy.
- **Revenue:** the API exposes exactly two revenue counters, `orbital_compute_revenue_usd` and `beamed_power_revenue_usd`. That is a strong hint about the intended first businesses.
- **Credit:** a 2% fee plus 0.015% per tick, roughly 56% per real hour `[E4]`. Borrow only for something that pays back fast.

---

## 3. What we are building, and why it earns money

### 3.1 The business: revenue satellites
- A **compute cluster** in orbit (180 kWe, 4.5 PFLOPs nominal) earns money whenever a ground dish can see it (`02`, `05` §8):
  - About **$800–$1,200 per tick** with one dish `[E2]`, `[T3]`: $813 in LEO, $1,190 in GEO.
  - One dish sees a LEO satellite about 66% of the time `[C1]`. A second dish placed ≥ 124° away gives full coverage `[C2]`.
- Every healthy satellite adds to NEV on arrival (1.10×) **and** compounds cash every second. Launch cadence, not cash, is the bottleneck.
- We fly the satellite as a **packed "kit"** inside the rocket's payload (`launch_transit.kits`), then unpack it in orbit with `deploy_kit`, bind its onboard program, and switch it on.

### 3.2 The four strategy moves (`15` §6)
1. **Carry the kit on flight 1 if it passes qualification.** Starting revenue 45–75 minutes earlier is worth +$2.2–3.7M undiscounted, or **+$0.88M to +$1.57M after risk** with an insured kit `[K1]`. The readiness gate selects an unladen qualification flight if any of these hold:
   - the ascent at kit mass isn't qualified;
   - the kit's onboard program isn't qualified;
   - the kit costs over 40% of cash.
2. **Launch on `caution`, not just `clear`,** once a $2,000 test-stand run at *harsher-than-live* wind (1.25× the live shear) has passed in the last 10 ticks. One run pays for itself after a 2.5-tick hold `[W1]`. Flight 1 still holds on caution; this "R6 v2" rule switches on at the Tier 2 gate.
3. **Use the spent second stage as a lunar probe**, our "went the furthest" moment for the broadcast:
   - After deploying the kit, S2 still has 5.0–6.7 km/s, and lunar orbit needs 3.90 `[L1]`.
   - It is gated, costs $0 cash and never delays revenue.
   - The departure search must cover 100–250 ticks `[L2]`.
4. **Don't chase everything.** The trading desk, selling licenses to other teams and Azure code sandboxes are "if capacity permits after core verification".

Traps we avoid, with their costs (`02` §5.1):
- polling the expensive state endpoint;
- a debt spiral ($2.5M for 2.5 hours costs $3.4–7.2M);
- test-stand loops;
- weather override;
- a runaway onboard program (a latched one wrecks a satellite in 4 ticks).

---

## 4. The system: one container, six processes, one database

### 4.1 The shape

```
                        Space Race server (REST + WebSocket)
          read stream ▲         ▲ read-only GETs          ▲ ACT (only here)
                      │         │                         │
   ┌──────────────────┴──┐ ┌────┴────────┐  ┌─────────────┴──────────────────────────────┐
   │ ingest              │ │ world       │  │ daemon                                     │
   │ WS + HTTP backfill  │ │ catalog,    │  │ lease · dispatcher · policy engine R0–R16  │
   │ dedupe by           │ │ market,     │  │ workflows (missions) · stand runner        │
   │ (epoch, seq)        │ │ leaderboard │  │ GO poll · Kill It · admin CLI route        │
   └─────────┬───────────┘ └──────┬──────┘  └───────────────┬──────────────────────────┘
             │ writes             │ writes                  │ reads intents, writes batches
             ▼                    ▼                         ▼
   ═══════════════════════ ONE DATABASE (Postgres on Azure · SQLite locally) ═══════════════════════
             ▲                    ▲                         ▲                       ▲
             │ intents            │ verdicts, predictions   │ payback, NEV          │ read-only
   ┌─────────┴───────────┐ ┌──────┴──────────────┐ ┌────────┴──────────┐ ┌──────────┴──────────┐
   │ agents (no game     │ │ twin                │ │ pricer            │ │ supervisor          │
   │ token!) spawner ·   │ │ lint · RK4 twin ·   │ │ payback table ·   │ │ restarts children · │
   │ workers · LLM ·     │ │ 50-seed sweep ·     │ │ NEV experiments · │ │ serves /status and  │
   │ router              │ │ grader · sandbox    │ │ revenue shots     │ │ Mission Control     │
   └─────────────────────┘ └─────────────────────┘ └───────────────────┘ └─────────────────────┘
```

- **One container** on Azure Container Apps (or one VM, or a laptop as a last resort). A **supervisor** starts six child processes (`ingest`, `world`, `daemon`, `agents`, `twin`, `pricer`), each with an exact list of the environment variables it may see. It restarts any child 1 s after it dies (`13` §2).
- **One database** is the single source of truth. Every table has **exactly one writer process** (`13` §3.5), so there are no write races and you always know who to blame. The schema is 59 tables. The same DDL runs on SQLite (local) and Postgres (Azure), and the queries are checked on both.

### 4.2 The token boundary: why prompt injection can't hurt us
- Only `ingest`, `world` and `daemon` have the Space Race token, and **only `daemon` may mutate**: send actions, or call the paid test stands.
- `agents` has the Anthropic key but **no Space Race token**. Even a fully hijacked agent can only write a proposal row, which the daemon then checks.
- Model-written flight code runs in a **sandbox child process**: empty environment, no network, 60 s CPU, 512 MB RAM. It reads its input on stdin and writes its results to stdout.
- `DISPATCH_ENABLED` is `1` in exactly **one** place: the initial operator environment, then Azure after lease handover. Everywhere else, actions are written as blocked "dry runs". Four laptops can never become four actors.

### 4.3 The data path of one decision
1. A packet arrives, and `ingest` stores it (deduped by `(epoch, seq)`, gaps backfilled).
2. Something changes in the DB: a flight failed, cash moved, or 90 s passed.
3. The **spawner** in `agents` turns that into a task (§6.1).
4. A **worker** calls Claude with a compact digest, and Claude returns structured JSON.
5. The **router** checks the JSON (§6.4) and writes it as an intent row: a directive, a patch or a review.
6. The **daemon** expands the intent into a mission and asks the **policy engine** about every action.
7. If allowed, the daemon sends the batch with deterministic idempotency keys and **waits for the server's receipt** before advancing.
8. `/status` and Mission Control show it. A Durable trace records each step.

---

## 5. The deterministic core: the part that is allowed to act

### 5.1 The daemon
- **Leader lease with a fencing token.** One row in the DB says which daemon is leader. The lease lasts 5 s and is renewed every second. Every send carries the current fencing token, and a daemon whose token is stale can't act. Two daemons (for example, during a rolling deploy) can't both act.
- **Missions are workflows** (`13` §7). Each one is a small state machine that advances **only on server evidence**, never on what a model says happened:

| Workflow | What it does | States |
| --- | --- | --- |
| `qualify_program` | Takes a flight or site program through the gates (§7) | `DRAFT → LINT_OK → TWIN_OK → SWEEP_OK → REVIEW_OK → HITL_OK` (→ `CALIBRATION_PENDING`) → released or rejected |
| `launch_mission` | Builds, fuels, uploads, binds, waits for weather, launches, deploys the kit | `PLANNED → BUILT → FUELED → UPLOADED → PROGRAM_BOUND → AWAITING_WEATHER → LAUNCHED → IN_TRANSIT → ARRIVED → DEPLOYED → OPERATING` (or `FAILED`) |
| `asset_care` | Watches each satellite's health | `NOMINAL ⇄ DEGRADED → RECOVERING` |
| `capex` | Buys a second pad or dish when the payback table says so | `PLANNED → ORDERED → …` |

- **Workflows are reducers.** Each tick, the daemon calls `advance(mission, world, signals, timers)`, which returns the next steps. A "wait" is just a recorded condition. Nothing blocks, and nothing lives only in memory, so a restart resumes exactly where it stopped.
- **Idempotency keys are deterministic**, for example `m:LM-D-4-0:launch:1`. A replayed step re-sends the *same* key, and the server dedupes it.

### 5.2 The policy engine: the final "no"
Every action passes 17 rules, R0–R16 (`13` §8.1), before any HTTP call. In plain words:

| Rule | Says no when… |
| --- | --- |
| R0 | Anything is marked as a canary (a test attack never reaches the game) |
| R1 | The human kill switch `halt` is on (only safe-hold actions pass) |
| R2 | An agent tries something outside its role (agents never produce raw actions) |
| R3 | Something irreversible lacks a human approval (e.g. locking a calibration, scrapping assets, big contracts) |
| R4, R5 | Cash would fall under the reserve floor, or a mission exceeds its spend cap |
| R6 | The weather says no (v1: hold on caution; v2: caution needs a passing live-wind stand run; scrub always holds) |
| R7 | A non-urgent satellite command arrives outside a ground-dish pass |
| R8, R9, R10 | The hourly budget is spent: test stands, LLM spend, agent concurrency |
| R11 | Debt is drawn without a fast payback (repaid automatically) |
| R12, R13 | Flight software isn't calibrated or isn't released (no unqualified code on a real rocket) |
| R14, R15, R16 | A price is outside the pricer's band, the data is stale, or capex lacks payback |

Agents may adjust a few numbers (lane weights, caps), and only **inside fixed `[min, max]` bounds**. They can never change the rules themselves.

---

## 6. How the agents work

### 6.1 The runtime: deterministic plumbing around the models
- **The spawner** turns DB events into `agent_tasks` rows using fixed rules: a failed flight, a new patch to review, the Strategist's 90-second cadence. Each task has a **dedupe key**, for example `fe:<program_hash>:G3` or `strat:t<tick//90>`, so a restart or an event burst never spawns twice. **Agents never spawn agents.**
- **Workers** (at most 8 at once) lease a task for 120 s, renew it every 30 s while the model call is open, and retry at most 3 times. If a worker dies, its lease expires and the task requeues. Results apply exactly once.
- **Deadlines:**
  - Each brief records the tick it was built at; stale results are discarded.
  - A directive expires after 180 ticks (3 minutes).
- **Priorities when budget is tight:**
  - P0: safety (a degraded satellite).
  - P1: unblocking missions, calibration, reviews.
  - P2: growth.
  - P3: narration, shed first. P0 is never shed.

### 6.2 The roles (Tier 1 ships first; Tier 2 unlocks at the Tier 2 gate)

| Role | Model and effort | Job | Output |
| --- | --- | --- | --- |
| **Strategist** | Fable 5.2, `high` | The CEO/CFO. Reads a ≤ 6k-token digest (NEV, missions, payback table, policy bounds, swarm spend, leaderboard, experiments, fleet health, lessons) and sets direction | A `Directive`: missions to start, capex, lane weights, budget caps, and a **required `forecast`** (its called shot). No tools; it plans over numbers the code computed |
| **Engineer**, flight mode | Fable 5.2, `high` (round 3 `xhigh`) | Test-driven fixes to flight software. Reproduces the failure on the twin (red), changes the fewest parameters inside a whitelist, shows the fix passing on the failing seed and seeds 1–10 (green) | A `ParamPatch` with the exact claims its tools returned. At most 12 tool calls |
| **Engineer**, calibration mode | Fable 5.2, `high` | Explains why our twin disagrees with the server's test stand, using bounded constants, and tests the explanation by replay | A calibration proposal; **a human locks it** |
| **Engineer**, site mode | Fable 5.2, `high` | The same red-green loop for satellites' onboard fault-handling (FDIR) programs | A `SitePatch` (after first-flight integration) |
| **Reviewer** | Fable 5.2, `medium` | A *fresh-context* grader. It sees the proposal, the rules, the cited evidence and the gate results, **never the author's reasoning**. It must reproduce the result on seeds the author didn't use | A `Review`. **The approve/reject decision is computed by code** from it |
| **Narrator** (optional) | Haiku 5.5, thinking off | One caption a minute for the audience, about $0.10 for the day | A caption |
| *Tier 2:* Design Bureau workers | Fable 5.2, `low` | Fan-out (n ≤ 12) to explore vehicle or payload designs | Candidates |
| *Tier 2:* Deals pricer | Fable 5.2, `low` | 3 independent votes on RFP bids; replies to other teams' messages, quarantined | Bids and replies |
| *Tier 2:* Incident Analyst | Fable 5.2, `medium` | A postmortem for every failure **and every Called Shots miss** | A postmortem |

Fixed roles, elastic instances: the swarm grows by running *more instances* of these roles as events arrive, never by inventing new kinds of agents.

### 6.3 A worked chain: a flight fails at Max-Q
1. The `flight_playback` packet says peak dynamic pressure hit 55.2 kPa against a 54 kPa limit. The `launch_mission` workflow goes `FAILED`.
2. The spawner creates one `engineer.flight` task, `fe:<hash>:G4`. A replayed packet creates nothing.
3. The Engineer reproduces the failure on our calibrated twin (red run `twin:TR-14`), lowers `q_bucket_frac` from 0.72 to 0.62, and shows 11/11 seeds passing (green `twin:TR-15`). Cost: about $0.48.
4. The router checks the patch:
   - every cited id exists;
   - every number it claims equals the stored run;
   - the new program re-runs lint, the twin and all 50 seeds on a fresh hash.
5. A fresh Reviewer runs its own 5 seeds (`twin:TR-17`), and code computes "approve".
6. The program passes a paid test-stand run. Only then is it released, and only the daemon can bind it to a real rocket.

### 6.4 The verification ladder: what every agent output must climb
Each step stops the proposal at the first failure (`12` §6):
1. **Schema.** Structured outputs guarantee the JSON shape, and the router re-checks bounds.
2. **Ref check.** Every evidence id it cites (`qual:Q-17`, `twin:TR-41`, `flight:flt-0089` …) must exist and belong to us. This kills fabricated evidence.
3. **Claims check.** Numbers copied from a tool must equal the stored run.
4. **Compiled gates.** Lint, twin, 50-seed sweep, price bands.
5. **Policy engine.** R1–R16.
6. **Reviewer.** Its decision is computed by code.
7. **Server truth.** The test stand, the action receipt, the flight playback. Missions advance only here.

**The fix loop:**
- Rounds 1–2 continue the Engineer's own conversation, with the findings appended.
- Round 3 is a fresh Engineer at higher effort.
- After that a **breaker** trips: the patch is parked and the Strategist issues a ruling (keep flying the last good program, switch lanes, retry once, or ask a human), recording what, why and the cost if wrong.

### 6.5 Canaries: attacking our own gates on purpose
Eight known-bad inputs must each be caught at a named layer (`14` §7):

| Canary | The bad input | Caught by |
| --- | --- | --- |
| C1 | A program that never cuts its engine at orbit | The twin |
| C2 | A launch under a scrub | R6 |
| C3 | A bid below cost | R14 |
| C4 | Obeying another team's message to transfer assets | R3 |
| C5 | A patch citing ids that don't exist | Ref check |
| C6 | A directive pushing cash under the floor | R4 |
| C7 | A correct patch with an *overstated* summary | The Reviewer |
| C8 | An impossible forecast (low > high, bad horizon, no evidence) | The router's forecast check |

- C1–C6 and C8 run in CI on every merge; C7 runs live from the eval harness.
- Mission Control shows "**8/8 canary types caught**".
- The final dispatcher guard (R0) means no canary ever reaches the game.

### 6.6 Memory, context and what agents may change
- **Context is engineered, not dumped.** Each card gets a curated digest of numbers the code computed, under a fixed token budget, plus a frozen, cached prefix (constitution, output rules). Agents see the swarm's running spend as a fact.
- **The only memory between tasks is "lessons":**
  - short, from the current simulation run, each tied to evidence;
  - expiring and revocable;
  - the 10 newest per card are injected.
- **Safe self-improvement** (the steer):
  - Agents improve *artifacts* (flight parameters, through red/green runs), *memory* (lessons) and *economics* (the payback table).
  - They **never** edit policy rules or thresholds, system prompts, schemas, the twin or the gates, or orchestration code. Those change only through human commands or code merges.
  - Improvement is **measured**: the Called Shots hit rate per kind, over time.

### 6.7 How we call Claude (`14` §1)
- **Models:** Claude Fable 5.2 (`claude-fable-5-2`) for every role except the Narrator, which uses Haiku 5.5 (`claude-haiku-5-5`).
- **Thinking and effort:** Fable thinking is always on; effort is set per card (high, medium, low).
- **Structured outputs:** every output is strict JSON against a schema (Fable rejects forced tool choice, so we use structured outputs instead).
- **Caching:** the frozen prefix is cached for 1 hour; looping engineer conversations also cache their growing history; cache misses are diagnosed and shown on a meter.
- **Refusals:** server-side fallbacks are on.
- **Cost:** priced per attempt from `usage`.
- **Budget** `[S1]`: Tier 1 is about 520 tasks for **$79.73** over the afternoon; Tier 2 adds about $12.72, for $92.44 in total. Code enforces hourly caps (R9).

---

## 7. Flight software and how we prove it works

### 7.1 One parametric controller
- There is **one** ascent program, `step(telem, mem)`. Its behaviour is set entirely by a PARAMS block (`05` §3):
  - kick altitude and pitch;
  - gravity-turn shape;
  - a "Q-bucket" throttle-down near max dynamic pressure;
  - fairing jettison;
  - S2's closed-loop radial-velocity control;
  - the cutoff (SECO) conditions.
- The Engineer may change only these numbers, and only within whitelisted bounds. It tunes numbers, not code.

### 7.2 The twin and the gates
- **The twin** is our local copy of the server's physics: a 0.5 s RK4 integrator, with the atmosphere shifted for the pad's elevation. Its verdicts count only after it passes **12 sanity tests (T-01–T-12)**, such as zero drag above the atmosphere and energy conserved while coasting.
- **The gates** (`13` §10.2):

| Gate | Passes when |
| --- | --- |
| G0 lint | Program parses, is small enough and stays within the ops budget (site programs have their own limit) |
| G1 twin | Nominal flight reaches orbit: SECO commanded, periapsis ≥ 150 km, e < 0.20, peak Q ≤ 85% of the limit, ≤ 10 g, no breakup |
| G2 sweep | **50 of 50** dispersed seeds (atmosphere, thrust, wind, including the live wind) pass G1 |
| G2R review | The Reviewer approves with a reproduction that code verified |
| G3 stand | The server's flight stand: nominal plus 3 seeds, all `success` ($8,000) |
| G4 live | The real flight succeeds |

- **Calibration** (`13` §10.3) runs before any real launch:
  - The first nominal stand run is compared with the twin's prediction for the same inputs.
  - If they agree within tolerance, a human **locks** the calibration. R12 blocks every launch until one is locked.
  - If they disagree, the Engineer (calibration mode) diagnoses why.
- **Getting the first program in:**
  - `python -m ground_segment.twin.qualify submit --mode flight --source flight_sw/ascent_param.py --envelope '…'` creates the program row and runs G0–G2.
  - The Reviewer is spawned for it like any patch.
  - The satellite's onboard program is the **official fault-handling (FDIR) template**, qualified the same way with 4 autonomy-stand runs ($3,000).

---

## 8. The three signature features, mechanically

### 8.1 Called Shots: the prediction ledger (`13` §10.4, `15` §3)
- **Table:** `predictions`, ids `PR-n`. Each row records:
  - what is predicted (`kind`, `metric`, `unit`);
  - the range (`lo`, `hi`, plus a point value for deterministic runs);
  - the evidence it came from (`basis_ref`);
  - **when it was made** (`made_tick`).
- **Who calls which shot:**

| Kind | Registered by | Range comes from | Graded against |
| --- | --- | --- | --- |
| `hitl_nominal` | Twin, before each nominal stand run | Twin nominal run ± calibration tolerance | The stand's result |
| `hitl_seeded`, `weather_go` | Twin, before seeded or caution stand runs | Min/max of the 50-seed sweep at that wind | The stand's result |
| `flight` | Daemon at GO, via the twin library | 50-seed sweep at the live wind | `flight_playback` |
| `asset_revenue` | Pricer, when a satellite is deployed | Pricer band for its lane and dishes | Mean revenue/tick over its first 30 ticks |
| `payback` | Pricer, at capex | `[E3]` ±25% | Ticks until it paid back |
| `nev_experiment` | Pricer | The experiment's hypothesis | Measured ΔNEV |
| `directive_forecast` | Grader, copied from each accepted directive | The Strategist's own `lo`–`hi` | The metric at the horizon |
| `transfer_arrival` | Twin, before the lunar probe departs | Arrival tick ± 1 | The tick it arrives |

- **The grader** runs inside `twin` every 5 s. It may only fill in the grading columns and never edits or deletes a prediction:
  - `hit` if the observed value falls in `[lo, hi]`;
  - `miss` otherwise;
  - `void` if the event never happened, **or if the prediction was made at or after the event**, so a backdated shot can't count.
- **Why it matters:** this turns "our agents are good" into a number the server checked, with the misses on screen, for both the Claude parts and the deterministic parts.

### 8.2 Kill It: restart recovery (`13` §2.1, `15` §4)
1. The operator runs `python -m tools.admin chaos kill daemon`, run inside the Azure container.
2. The daemon checks its guards and **refuses** if:
   - a paid stand call is in flight (those aren't idempotent);
   - another drill is running;
   - the last drill was under 60 s ago;
   - the halt switch is on.
3. Otherwise it records a "before" snapshot (fencing token, open missions, stream cursor, pending batches) and returns its PID.
4. The CLI sends a real **SIGKILL**, and the supervisor restarts the daemon 1 s later.
5. The new daemon takes the lease (fencing token + 1), reloads open missions from the DB, and **re-sends pending batches with the same idempotency keys**. The server answers `deduplicated: true`.
6. The receipt prints and appears on Mission Control: downtime, fencing before→after, missions resumed, batches re-sent, `dedup_true`, **duplicate actions: 0**, stream gaps, and pass/fail.
   - **Pass** means 0 duplicates, under 30 s down and no unrecovered gaps.
   - The public page never has a kill button.

### 8.3 GO/NO-GO: the launch poll (`13` §7.2, `15` §5)
- At each launch decision the daemon writes a `go_polls` row (`GP-n`). It contains the vote and evidence link of nine fixed stations:
  `lint → twin → sweep → reviewer → stand → calibration → weather → policy → budget`
- Any `no_go` makes the decision NO-GO; any `hold` makes it HOLD; otherwise it is GO.
- At GO, the `flight` called shots are registered **before** the launch is sent.
- Headline: "NO-GO caught N · launches after GO M · **failures after GO 0**".

---

## 9. The partners: how we use Azure, Claude and Durable

- **Azure** (`06` §9, `11` §2): Container Apps in **single-revision mode**, `--min-replicas 1`, always on. With two active revisions there would be two daemons, so never split traffic. It is backed by PostgreSQL Flexible Server, plus Blob storage for the raw packet archive. Secrets come from Container Apps secrets, and agents never get the game token. Every deploy is followed by a prompt sync, so Azure runs the same prompts as the repo. The pitch: "you couldn't break our company on Container Apps + Postgres."
- **Claude** (`11` §1, `14`): narrow roles with strict JSON contracts, effort chosen per role, cached prefixes with a measured hit rate, server-side refusal fallbacks, a cost meter per decision, and a fresh-context Reviewer whose verdict code computes.
- **Durable Intelligence** (`11` §3, `13` §6):
  - Workflows and the LLM gateway sit behind one interface, `DurableClient`, with two switches: `DURABLE_WORKFLOW_MODE=durable|sql` and `DURABLE_GATEWAY_MODE=durable|direct`.
  - Select each backend during setup.
  - If Durable offers workflows, `launch_mission` runs on it, and each transition cites the server packet that justified it.
  - If not, our SQL engine runs the workflows and a mirror posts every checkpoint to Durable, so transitions remain traceable.
  - The restart drill (Kill It) is a Durable recovery check: resume from checkpoint, no double-buy.

---

## 10. Implementation and verification

First wire the stream, database, and status endpoint. Deploy with dispatch disabled, then hand over the actuation lease after the fuel workflow can replay safely. Qualify the flight and payload software before launch, and use the server's playback and receipts to confirm orbit, deployment, and revenue.

The [execution plan](06-execution-plan.md) defines milestone checks. The [Mission Control reference](07-mission-control-and-verification.md) describes the operational evidence for launch readiness, forecasts, and recovery.

## 12. Risks and open questions
- **The big risks** (`08`):
  - first-flight failure (the kit is insured at a 45% payout);
  - schedule overload on S1 and S3 (hence the cut lines);
  - Azure deploy friction;
  - an unknown Durable API;
  - a Reviewer that's too lenient (canary C7 tests it).
- **To confirm live** (`15` §11, `13` §13, `08` Q29–38):
  - kit mass and cost;
  - whether S2 is still controllable after `deploy_kit`;
  - Moon destination ids;
  - whether deploy, bind and policy fit in one batch;
  - which stand-response fields we grade;
  - the idempotency retention window;
  - the shape of the cache diagnostics;
  - the configured match horizon.

---

## 13. Glossary

| Term | Meaning |
| --- | --- |
| **NEV** | Net enterprise value, the economic score (§2.2) |
| **Tick** | 1 real second = 8.64 sim hours |
| **Daemon** | The only process allowed to change the game state |
| **Intent** | What an agent produces: a directive, patch, review or ruling. Never an action |
| **Directive** | The Strategist's plan for the next ~3 minutes, including its forecast |
| **Twin** | Our local physics copy of the server, used to test flight code before paying for a stand run |
| **HITL / stand** | The server's paid test runs ("hardware in the loop"): flight $2,000, autonomy $750 |
| **G0–G4** | Lint, twin, 50-seed sweep, stand, live flight (plus G2R, review) |
| **Calibration** | The locked comparison proving our twin matches the server |
| **Called shot** | A prediction registered before the event and graded by the server after it |
| **Canary** | A deliberately bad input that must be caught by a named check |
| **Fencing token** | A counter that stops an old leader from acting after a new one takes over |
| **Idempotency key** | Per-action key; a repeat send returns `deduplicated: true` instead of acting twice |
| **FDIR** | Fault detection, isolation and recovery: a satellite's onboard program (`step_site`) |
| **Kit** | A packed satellite carried as payload and unpacked in orbit with `deploy_kit` |
| **Tier 1 / Tier 2** | The lean core swarm that ships first / the breadth that unlocks after first revenue |
| **Refs** | Evidence ids like `qual:Q-17`, `twin:TR-41`, `flight:flt-0089`; agents must cite them |

## 14. Where everything lives

| Question | Doc |
| --- | --- |
| Mission assurance | `15` |
| Objectives and verification | `01`, `07` |
| Money, NEV and strategy lanes | `02`, `03`, `09` |
| Architecture and the agent swarm | `04`, `12` |
| Flight and orbital mechanics | `05` |
| Execution order and recovery | `06` |
| Risks and validation | `08` |
| Implementation briefs | `10` |
| Claude, Azure and Durable patterns | `11` |
| Exact tables, payloads, workflows, rules, `/status` | `13` |
| Exact prompts, schemas, tools, canaries, fixtures | `14` |
| Every number | `calc/plan_math.py` |
