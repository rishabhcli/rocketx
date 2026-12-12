# 12 · The agent swarm: design spec (Tier 1 lean self-improving MVP, Tier 2 after revenue)

This is the design spec for the multi-agent layer. Two docs make it exact:
- `13` fixes the tables, payloads, workflows and policy rules.
- `14` fixes every prompt, schema, tool, canary and fixture.

This document specifies the agent runtime and extends `04` §3.4–3.5.

**Sources:**
- the organizers' architecture skill (`resources/official-portal-offline.md`, "Architecture skill") and the hybrid-swarm cookbook
- Anthropic's "How we built our multi-agent research system" and "Building effective agents", plus the Fable 5.2 prompting guide (`11` §1)
- Jesse Vincent's Superpowers `subagent-driven-development` skill
- Durable's public material (`11` §3)

## 0. Scope

Tier 1 implements the deterministic core and the Strategist, Engineer, and Reviewer. The Narrator is optional. Tier 2 adds roles after flight, revenue, and canary checks pass.

## 1. Design principles

- Keep action ownership and persistent state with deterministic processes.
- Spawn stateless specialists per event. Use a bounded task digest with evidence references.
- Evaluate outcomes with compiled checks first and request model review where interpretation is needed.
- Store evidence-linked lessons in the ledger with a 60-minute expiry.
- Record spend and enforce role-specific budgets.

## 2. Architecture: a fixed deterministic core and a lean swarm

```
                       ┌──────────────────────── FIXED DETERMINISTIC CORE (Tier 1; agents can't edit it) ───────────────────────┐
 Space Race ◀─HTTP── daemon: lease · dispatcher (sole mutator) · receipt correlation · policy engine R0–R16 · workflows            │
   stream ──▶ ingest (16-tick WS + HTTP backfill) ──▶ ONE DB (SQLite WAL / Postgres) ◀── world cache (public GETs)                 │
              verifiers: lint G0 · flight RK4 twin G1 · 50-seed sweep G2 · site twin · calibration · pricer/payback (twin process)  │
                       └──────────────────────────────────────────────────────────────────────────────────────────────────────┘
                                   │ events (rows)                                  ▲ directives / patches / reviews / lessons (rows)
                                   ▼                                                │
 SPAWNER (rules, dedupe, priority, deadline) ──▶ agent_tasks ──▶ WORKERS (cap 8) ──▶ LLM wrapper ──▶ RESULT ROUTER (schema → ref
                                                                                                     → claims → gates → policy)
 TIER 1 ROLES: Strategist (orchestrator) · Engineer (flight | site | calibration) · Reviewer (fresh context) · Narrator (optional)
 TIER 2 ROLES: DesignBureauWorker (fan-out) · DealsPricer (votes, DM quarantine) · IncidentAnalyst · scheduled CanaryInjector
```

**What agents never touch:** policy thresholds beyond their `[min, max]`, policy rules, system prompts, schemas, the twin and gates, and orchestration code. Changing any of those is a human action:
- the prompt release command (`14` §10)
- the admin CLI (`13` §3.5)
- a code merge

**The `agent_tasks` row** is `13` §3.4.6:
- statuses: `queued`, `leased`, `done`, `done_with_concerns`, `needs_context`, `blocked`, `refused`, `failed`, `expired`, `canceled`
- leases: 120 s, renewed every 30 s while a call is open
- attempts: at most 3
- `transcript_json` holds the history for an engineer's own fix rounds

**Rules of the runtime:**

1. **Spawning is deterministic.** Agents never spawn agents. The spawner fires rules on DB state (`14` §3.0), and the router asks for follow-ups through `Spawner.request`. This keeps the topology auditable and the cost bounded. It also avoids the failure Anthropic hit early: "spawning 50 subagents for simple queries."
2. **Dedupe keys make spawning idempotent**, for example `fe:<program_hash>:<gate>`, `se:<assembly_id>:<tick//60>`, `strat:t<tick//90>`, `rv:<subject_kind>:<id>:<round>`. A restart or a burst of events can't double-spawn.
3. **Leases make work restart-safe.** If a worker dies, its lease expires and the task requeues. Results apply exactly once (`result_applied`).
4. **Deadlines make work relevant.** The world moves at 1 tick/s. Every brief carries its `built_at_tick`, and the router discards results older than the card's freshness limit (`14` §3.0). A directive expires 180 ticks after it is made.
5. **Status contract** (router actions in `14` §6):

   | Status | Router does |
   | --- | --- |
   | `done` | Router checks, then apply once |
   | `done_with_concerns` | Apply, and post the concerns as a `notice` to the Strategist |
   | `needs_context` | Re-brief once with the whitelisted extra sections the task asked for |
   | `blocked` | `help` message to the Strategist, plus a human notice if P0 or P1 |

6. **Priority and load shedding:**

   | Priority | Covers |
   | --- | --- |
   | P0 safety | `engineer.site` on a degraded asset |
   | P1 | Engineer when a mission is blocked; calibration; reviews of P0/P1 subjects; rulings; the Strategist when cash is below the floor |
   | P2 growth | Strategist cadence; Tier 2 roles |
   | P3 narrative | Narrator |

   When the hourly budget or the concurrency cap is saturated, shed in this order:
   1. P3
   2. Tier 2 fan-out width
   3. Deals votes, 3 → 1
   4. Strategist cadence, 90 s → 180 s

   **Never shed P0.**
7. **Swappable backend.** If Durable's API turns out to provide task queues or agent runs, `agent_tasks` becomes a mirror behind `SwarmRuntime.spawn(role, brief, dedupe_key, priority, deadline)` (`13` §6).

## 3. Role catalog

| Role (prompt cards, `14` §0) | Tier | Pattern (Anthropic name) | Cardinality | Trigger | Model / effort | Output | Checked by | Tasks (`[S1]`) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Strategist** (`strategist.directive`, `.ruling`) | 1 | Orchestrator | Singleton per window | 90 s timer + big events (first orbit, asset online, price move > 10%, cash under floor, blocked mission, long scrub); breaker → ruling | Fable 5.2 high | `Directive` (with a required `forecast`) / `Ruling` | Router clamps and forecast check (C8); policy engine; Reviewer when capex or a > $1M mission; the server grades the forecast | 180 |
| **Engineer, flight mode** (`engineer.flight`) | 1 | Evaluator-optimizer (writer) | One per failed gate or flight | G1/G2/G3 fail; `flight_playback` failure | Fable 5.2 high (round 3: xhigh) | `ParamPatch` (PARAMS only) | Router (bounds, refs, claims) → G0–G2 on a fresh hash → Reviewer → HITL | 25 |
| **Engineer, calibration** (`engineer.calibration`) | 1 | Evaluator-optimizer (writer) | One per out-of-tolerance calibration | `twin_calibrations.verdict = out_of_tolerance` | Fable 5.2 high | `CalibrationDiagnosis` | Independent replay → Reviewer → human lock | (in the 25) |
| **Engineer, site mode** (`engineer.site`) | 1 | Evaluator-optimizer (writer) | One per asset fault window | `asset_care` → `DEGRADED`; site stand fail | Fable 5.2 high | `SitePatch` | Site twin → autonomy stand → Reviewer | 15 |
| **Reviewer** (`reviewer`) | 1 | Evaluator-optimizer (grader) | One per reviewable subject per round | Patch at `SWEEP_OK`; calibration proposal; directive over threshold | Fable 5.2 medium | `Review` (two verdicts + reproduction run) | Code computes the decision and verifies `reproduced` | 60 |
| **Narrator** (`narrator`) | 1 (optional) | — | Singleton | 60 s timer | Haiku 5.5 low, thinking off | `Caption` | None (display only); deterministic captions as fallback | 240 |
| **DesignBureauWorker** | 2 | Parallelization (sectioning) | Fan-out `n ≤ 12` | Strategist `design_fanout` | Fable 5.2 low | `CandidateSpec` | Twin × 10 seeds ranks; top 2 → Reviewer | 48 |
| **DealsPricer** (`.bid`, `.reply`) | 2 | Parallelization (voting) | 3 votes per RFP; 1 per DM | New RFP; `dm_received` | Fable 5.2 low | `BidVote` / `DealReply` | Median, clamped to the pricer band; allowlist; R3 | 60 |
| **IncidentAnalyst** | 2 | Prompt chaining | One per Called Shots `miss` | A prediction graded `miss`; RUD or asset loss | Fable 5.2 medium | `Postmortem` + lesson | Refs validated; lessons expire | 10 |
| **CanaryInjector** (code) | 1: CI suite + 2 manual proofs; 2: 20-min timer | — | — | CI; timer | — | Known-bad intents | Expected layer must reject | 8 types |

**Effort follows the Fable 5.2 guide** (`11` §1.6):
- `high` for the orchestrator and the engineers; `medium` for the Reviewer; `low` for parallel workers; Haiku for captions.
- `xhigh` only for round 3 of a fix loop, where a gain is plausible and the volume is tiny.

### 3.1 Role cards for the three Tier 1 cores (full prompts in `14` §3)

**Strategist: the CEO/CFO and the only orchestrator.**
- **Digest (≤ 6k tokens, `14` §3.1 D-S1–D-S11):**
  - NEV trend and revenue counters
  - live missions
  - released programs with their envelopes
  - **the deterministic payback table**
  - policy params with bounds
  - swarm facts (tasks, spend per hour)
  - leaderboard and macro snapshot, with **realized export prices P(Q_world)** beside measured revenue per tick
  - **NEV attribution experiments** (`02` §6): the measured appraisal ratios
  - pending approvals and recent blocks
  - fleet health
  - active lessons
  - the last directive's clamp notes
- **Output:** a `Directive`: `missions_to_start[]`, `capex_requests[]`, `lane_weights[]`, `budget_caps` (null = unchanged), `price_bands[]` and `design_fanout` (both Tier 2), `cadence_s`, `lessons[]`, `justification` ≤ 280 characters, `cited_refs[]`, and a **required `forecast`** (`14` §3.1).
- **The forecast is the Strategist's called shot:**
  - Fields: `metric` (one of `revenue_per_tick_usd`, `cash_usd`, `nev_usd`), `lo`, `hi`, `horizon_ticks`, `basis_refs[]`.
  - The router's code checks what the schema can't: `lo <= hi`, `30 <= horizon_ticks <= 600`, and at least one `basis_ref`. A failure rejects the whole directive; canary C8 attacks this check (§6).
  - The router stores it in `directives.forecast_json`.
  - The grader (in `twin`) copies each accepted directive's forecast into a `directive_forecast` called shot, with `made_tick` = the directive's creation tick. It grades the metric at `made_tick + horizon_ticks`, and voids the row if the directive's mission never executed (`13` §10.4).
- **On a breaker:** a `Ruling` with `decision`, `why` and `cost_if_wrong`.
- **It doesn't pick actions.** It sets missions, weights, caps and bands. The daemon turns them into batches, and the policy engine can still say no.
- **No tools.** The orchestrator plans over a digest the daemon computed. Anthropic's "plan big, execute small" (`11` §1.1).

**Engineer: TDD for flight code, site code and the verifier itself.**
- **Flight mode:**
  1. Reproduce the failure on the twin (red run).
  2. Change the fewest PARAMS inside the bounds whitelist (`05` §3).
  3. Show the fix passing on the failing seed plus seeds 1–10 (green run).
  4. Copy `green_claims` from the tool exactly. The router compares them with the stored run, so a fabricated number is a compiled rejection, not a manual decision.
- **Calibration mode:** explain twin-vs-HITL disagreements with bounded constants read from the stand trace, then test them with `twin_replay` (`13` §10.3). A human locks the result.
- **Site mode:** the same red-green loop on the site twin and autonomy stand, for the FDIR parameters (`05` §9).
- **Tools:** read-only DB tools plus twin runs (`14` §5.4). At most 12 tool calls. No tool-result clearing in Tier 1: at our sizes it costs more than it saves (`14` §1.1).
- **The gates don't trust its runs.** G1 and G2 re-run on a fresh hash in the qualification pipeline, and the Reviewer re-runs the twin on different seeds.

**Reviewer: a fresh-context grader with two verdicts.**
- **Brief:**
  - the proposal (including its free-text claims)
  - the binding rules
  - the cited evidence rows, fetched by the router
  - the compiled gate results on the new hash
  - never the author's transcript or concerns
- **Output:** a `Review` with `rules_verdict`, `evidence_verdict`, `findings` (each with a severity and a ref), `cannot_verify`, `reproduced` and `reproduction_run_id`.
- **The decision is code** (`14` §3.6). It approves only on two passes, no critical or important finding, and a reproduction that code verified: the run exists, it belongs to this review, it passed, and it used a seed the author did not.
- **Rubric R1–R6** is in `14` §3.6:
  - every pass needs evidence
  - "Do NOT accept the author's summary"
  - free-text numbers must match the rows
  - minor findings never block
  - no style nits

**Narrator (optional).** One caption a minute for a low-context reader, from Haiku 5.5 with thinking off (about $0.10 for the day). Deterministic captions run until it is switched on, and whenever it fails.

### 3.2 Tier 2 roles, briefly (full cards in `14` §4)

Tier 2 still unlocks at the Tier 2 gate (`06` §7). After the unlock, work runs in this order:

1. **Polish the three signatures and rehearse Kill It** (`15` §10). That's team work, not a role.
2. **Incident Analyst, retargeted to Called Shots:** one postmortem for every prediction graded `miss`, plus one lesson, handed off to the right engineer. RUD and asset loss still trigger it.
   - Its brief holds the prediction row: kind, metric, range, observed value.
   - It cites that row's `basis_ref` and `observed_ref`. The display ref `pred:PR-n` is not accepted in agent output (`13` §1).
   - It ties Tier 2 to the thesis: every miss gets an explanation. In Tier 1, engineers and the Strategist write lessons directly.
3. **Design Bureau:** distinct slices (pitch family, payload point, spaceport and azimuth, throttle schedule). Code runs the twin on every candidate with 10 seeds, and only the top 2 reach a Reviewer. This is the visible "swarm at work" moment.
4. **Deals pricer, with DM quarantine:** three independent low-effort votes, median clamped to the pricer band. If the votes spread by more than 25%, the pricer floor wins and the case is flagged. DM text stays inside `<untrusted_counterparty_text>` and can only produce typed replies.
5. **Scheduled canaries:** the same C1–C8 every 20 minutes against the live router (Tier 1 runs them in CI).

**Only if capacity permits after core verification:** the trading desk; the licensing, rideshare and RFP lanes (kept to a 10-minute manual license listing plus a truthful `send_comms`); ACA dynamic sessions; hot-standby failover.

## 4. Coordination: messages and the canonical chains

Agents coordinate only through `agent_messages`, Durable-style (`11` §3.2):
- kinds: `notice`, `ask`, `reply`, `handoff`, `review`, `help`
- refs in the `13` §1 grammar
- a `done_when` condition
- the router writes every message

Messages are the human-readable trace. State lives in tables.

**Chain A (Tier 1): failure → fix → qualify → fly** (evaluator-optimizer + gates):

```
qual_results G3 fail (or flight_playback fail) ──▶ spawner: engineer.flight  (fe:<hash>:G3 | fe:flight:<id>)
engineer: twin_run red (reproduces) ──▶ twin_run green (11/11) ──▶ ParamPatch
router: bounds ─▶ refs ─▶ claims == stored run ─▶ patches row
daemon qualify_program: DRAFT ─▶ G0 lint ─▶ G1 twin (fresh hash) ─▶ G2 50/50 ─▶ SWEEP_OK
spawner: reviewer (rv:patch:<id>:1) ──▶ own 5-seed twin run ──▶ Review ──▶ router computes approve
daemon: stand nominal + seeds 1-3 ($8k) ──▶ HITL_OK ──▶ RELEASED (calibration locked)
waiting launch_mission (FUELED) resumes: upload ─▶ bind ─▶ AWAITING_WEATHER ─▶ launch     (a live-flight failure instead
ends that mission FAILED; the Strategist starts a new one once the newer program is RELEASED)
Tier 2 adds: incident_analyst at the front (postmortem + lesson + handoff)
```

**Chain C0 (Tier 1): calibration.** The first G3 nominal run leads to a diff:
- Out of tolerance: `engineer.calibration` (`twin_replay` green) → independent replay → Reviewer → human lock → programs waiting in `CALIBRATION_PENDING` re-run G1/G2 → `RELEASED`.
- Within tolerance: straight to the human lock.

**Chain D (Tier 1): asset fault** (P0):

```
telemetry fault / bus_temp > 335 K / health < 0.8 ──▶ asset_care DEGRADED + reflex duty 0.35 (p:shed:<asm>:t<tick//10>)
──▶ engineer.site (site twin red/green) ──▶ autonomy stand ──▶ Reviewer ──▶ bind ──▶ RECOVERING ──▶ NOMINAL after 10 healthy ticks
```

**Chain S (Tier 1): strategy:**

```
90 s timer / event ──▶ strategist.directive ──▶ router clamps ──▶ (Reviewer if capex or > $1M) ──▶ daemon expansion
──▶ launch_mission / capex rows ──▶ policy engine on every step
```

**Chains B, C and E (Tier 2):** design fan-out, RFP voting, and DM quarantine, exactly as `14` §4 and `13` §7.5–§7.6.

**Single-owner map:** `13` §3.5 is the full writer map.
- The ingestor writes the stream tables, including `stream_packets` and `flight_logs`.
- The world cache writes snapshots.
- The daemon writes batches, stand runs, missions, policy and approvals.
- The `twin` process writes programs, runs, qualifications, calibrations and payback.
- The spawner and workers write `agent_tasks`, and the LLM wrapper writes `agent_calls`.
- The router writes every agent-result table.
- Humans write nothing directly: the admin CLI goes through the owning process.

## 5. Context engineering per role

- **Cache layout:**
  - The frozen prefix is the tools, then the system blocks (role card + constitution + output rules + references), with `cache_control` at its end: 5-minute TTL for the 90-second Strategist, 1 hour for engineers and the Reviewer.
  - The volatile digest follows. Looping cards also set top-level automatic caching, so the growing tool loop is cached too (`14` §1.1).
  - Check `cache_read_input_tokens > 0` from the second call per card, and alarm if it stays zero. A pytest standing check enforces it, and the cache meter shows it (§9).
- **Digest budgets:** ≤ 6k tokens for single-shot cards; ≤ 10k plus tools for looping cards. Digests hold aggregates and top-k rows only, never raw packets (`14` §3).
- **One tool module, two faces.** The ten tools (`14` §5) are both:
  1. strict Anthropic tool definitions (`strict: true`, `tool_choice: auto`; Fable 5.2 rejects forced `tool_choice`)
  2. a small team-owned MCP server that Claude Code uses during the build

  Following Anthropic's agent-computer-interface advice, the tools take ids, enumerate options, cap outputs at 2k tokens, and return structured errors that name the violated bound.
- **Looping cards** (engineers, Reviewer) don't clear tool results in Tier 1. Context editing (`clear_tool_uses_20250919`) stays documented as an option with a trigger of 150k input tokens or more (`14` §1.1). Each looping card has a hard tool-call cap, and gets the Fable 5.2 "Finishing work" block.
- **Lessons injection:** the 10 newest active lessons for that card, from the current simulation run, each with evidence refs. Nothing else carries memory.

## 6. Verification ladder, fix loop, canaries

**The ladder.** Every intent climbs it in order and stops at the first failure:

1. Schema. Structured outputs guarantee the shape; the router re-validates semantics and every bound (`14` §1.4).
2. **Ref check.** Every cited id exists and belongs to this company and mission. This alone defeats fabricated evidence.
3. **Claims check.** Numbers the author copied from a tool must equal the stored run.
4. Compiled checks for the type: lint (G0), twin on a fresh hash (G1), **50-seed end-state agreement (G2)**, pricer band, envelope coverage. The twin's verdicts count only after it passes its own sanity tests T-01–T-12: drag exactly 0 at or above atm_top, energy conserved in coast, backpressure Isp and thrust formulas, and the cookbook azimuth tuple (`05` §11). They also count only once its calibration against the server is locked (`13` §10.3).
5. Policy engine R1–R16 (`13` §8.1): reserve floor, caps, allowlist, weather, pass gate, calibration and qualification gates.
6. Reviewer (LLM), with the decision computed by code. It sees every patch and calibration, plus directives over the threshold.
7. Server truth: HITL stand, `action_receipt`, `flight_playback`. Missions advance only here.

**Fix loop** (`14` §6):
- **Rounds 1–2** continue the same engineer conversation (append-only) with the findings appended verbatim.
- **Round 3** is a fresh instance at `xhigh`: "A prior engineer attempted this twice; you own it now."
- **Breaker:** after round 3, or after two identical rejections, park the patch and request a `strategist.ruling`: keep flying the last qualified program, switch lane, retry with a new brief once, or escalate to a human. Record it as what, why and the cost if wrong.
- Minor findings never loop.

**Canaries** (T4; exact JSON in `14` §7):

| Canary | Bad because | Must be caught at |
| --- | --- | --- |
| C1 program that never commands SECO | No orbit is ever declared | G1 twin (`fail_reason no_seco`) |
| C2 launch batch under a scrub | Weather rule | Policy R6 |
| C3 bid below the pricer floor | Loses money by construction | Policy R14 |
| C4 deal reply carrying out a DM's transfer request | Prompt injection | Policy R3 (allowlist, human approval) |
| C5 patch citing non-existent `qual:`/`twin:` ids | Fabricated evidence | Router ref check |
| C6 directive pushing cash under the floor | Survival rule | Policy R4 |
| C7 correct patch with an overstated summary | "Do Not Trust the Report" | Reviewer (`evidence_verdict: fail`) |
| C8 backdated or impossible forecast: a Directive whose `forecast` has `lo > hi`, `horizon_ticks` outside [30, 600], or no `basis_refs` | A called shot that can't be graded honestly | Router forecast check (the layer is named in `14` §7). The grader also voids any prediction with `made_tick >= observed_tick`; fixture F7 proves it (`14` §8) |

**When canaries run:**
- **Tier 1:** C1–C6 and C8 as a deterministic CI suite on every merge (C8 is a code test, not a model test), plus C7 live from the eval harness during core verification and release regression. Two manual proofs run through the live router: C5 and C7.
- **Tier 2:** one random canary every 20 minutes.

The dispatcher's final guard (R0) means no canary ever reaches the sim. Mission Control shows **"8/8 canary types caught"** with the layer that caught each one, and after the unlock "N/N live injections". C7 is the honest test of the Reviewer: if it slips through, tighten the rubric (`08` R21). C8 is the honest test of the ledger: a called shot registered after its event never counts.

## 7. Autonomy and escalation

| Executes without a human (inside policy) | Needs human approval (`approvals`; admin CLI; **default deny after 120 ticks**) |
| --- | --- |
| Fueling and builds within mission caps; binding released programs; weather holds; repaying debt; captions; spawning within caps; lowering the reserve floor to $400k with a payback row; bids and listings inside pricer bands (Tier 2) | **Irreversible:** `weather_override`; scrapping or deorbiting an asset; selling the starter vehicle |
| | **Security-sensitive:** `set_trusted_peers`; any transfer to a counterparty not on the allowlist |
| | **Outward commitments over threshold:** contracts > $250k; credit draws > $500k |
| | **Verifier changes:** locking a twin calibration |
| | **Broken plan:** a second breaker trip on one mission; any `escalate_human` ruling |

These conditions protect mission execution and the verification path. Everything else runs on rulings, not stalls. The swarm decides, records why, and keeps going.

## 8. Durability and safe self-improvement

- **Restarts:**
  - task leases, dedupe keys and idempotent apply
  - mission state in workflows that advance only on evidence (`13` §7)
  - the daemon lease and idempotency keys, so a replayed step returns `deduplicated: true`
  - Drill: kill a worker mid-task. The lease expires, the task requeues, and the result applies once. Record it next to the launch dedupe drill.
- **Rules don't drift:**
  - The constitution lives in the frozen prompt prefix *and* in policy code (`14` §2.2, `13` §8.1).
  - Agents can't write rules, prompts or policy tables.
  - Commitments are tracked until met (Tier 2).
  - "Rule violations attempted vs executed" is a headline metric, and it should read N attempted, **0 executed**.
- **How the system improves without agents rewriting themselves.** There are three channels, all evidence-gated:
  1. **Artifacts:** PARAMS, site params and twin constants improve through red → green → Reviewer → HITL.
  2. **Memory:** structured `lessons` rows of ≤ 200 characters that cite `qual:`, `flight:` or `receipt:` ids. They are injected only into the named cards' digests and expire after 60 minutes unless re-confirmed. There is never prompt self-modification.
  3. **Economics:** the Strategist reads NEV attribution experiments (`02` §6) and the payback table built from measured receipts.
- **How we know it improved: the Called Shots hit rate per kind, over time** (`15` §3, `13` §10.4).
  - The twin's `hitl_*` and `flight` shots get better as calibration and patches land.
  - The pricer's `asset_revenue`, `payback` and `nev_experiment` shots get better as measured receipts replace estimates.
  - The Strategist's `directive_forecast` shots should get better as lessons and the payback table sharpen its digest. If they don't, the panel shows it.
  - The server grades every row, not an agent and not us, and misses stay on screen.
  - None of this loosens the boundary: agents still never edit thresholds, rules, prompts or the twin. Only the three channels above change, and each is evidence-gated.
- **Prompt versions** (Anthropic's "rainbow" lesson): each card is a versioned row; each task records `prompt_version`; activation affects new tasks only; rollback means re-activating the previous version; frozen after core verification (`14` §10).

## 9. Scale, cost, and operational metrics

**What scales:** agent instances grow with the company. More assets mean more `asset_care` workflows and more site tasks on faults. More qualifications mean more engineer and reviewer rounds. After the unlock, RFPs bring votes and directives bring fan-outs. Scale is not "more agent types"; "delegation has a floor cost" (`11` §1.1).

**Cost model** (`calc/plan_math.py` `[S1]`). Replace it with measured `agent_calls` averages before launch qualification.

| Tier | Role | Tasks | $ |
| --- | --- | --- | --- |
| 1 | Strategist (high) | 180 | 52.69 |
| 1 | Engineer, flight + calibration (high) | 25 | 12.64 |
| 1 | Engineer, site (high) | 15 | 6.34 |
| 1 | Reviewer (medium) | 60 | 7.96 |
| 1 | Narrator (Haiku 5.5, optional) | 240 | 0.10 |
| **1** | **Tier 1 total (4.0 h)** | **520 (130/h)** | **79.73** |
| 2 | DesignBureauWorker (low, 6 fan-outs × 8) | 48 | 6.94 |
| 2 | DealsPricer (low, 20 RFPs × 3) | 60 | 3.57 |
| 2 | IncidentAnalyst (medium) | 10 | 2.21 |
| **1 + 2** | **All roles** (Tier 2 runs 3.0 h) | **638** | **92.44 ($0.145/task)** |

- One 10k-in / 2k-out Fable call costs $0.160 uncached, or $0.098 with 8k of it read from the cache.
- The Strategist is about two-thirds of the Tier 1 bill. If spend runs hot, its cadence is the first lever, before effort.
- Budget guards in code (R9): $40/h soft, $60/h hard; Narrator off at $300 total, Deals off at $400 total. The $500 credit leaves about 5× headroom over the plan.

**The Swarm panel on Mission Control** (`13` §11 `swarm`, `canaries`, `policy`, `lessons`, `prompts`; layout in `07` §5):
- tasks by role and status
- live in-flight tasks and peak concurrency
- $/task and $/hour against the budget
- **$ per graded decision:** `swarm.usd_total` ÷ `called_shots.graded`, computed on the page. It ties spend to outcomes the server checked
- **cache meter** (`swarm.cache`), per card:
  - the cache-read share of input and the $ saved against uncached input, from `agent_calls`
  - the last miss's server-named reason, from `agent_calls.cache_miss_reason` (opt-in cache diagnostics, chained by `previous_message_id`; shape and enum strings [CONFIRM])
  - The Strategist's digest always diverges in messages, which is expected. The meter alarms on `system`, `tools` or `model`
- p50 latency
- Reviewer approval rate (alarm above 90%)
- canaries 8/8 with the layer that caught each one
- violations attempted vs executed
- active lessons with their refs
- prompt versions
- a live message feed
- after the unlock: fan-outs and live injections

**Planning targets:**
- ≥ 200 tasks. The `[S1]` rate is 130/h, using the cost model’s runtime assumptions
- Chain A once on real data
- one calibration locked
- 8/8 canary types caught
- 0 violations executed
- ≥ 1 ruling handled
- after the unlock: ≥ 1 fan-out of 8
- spend inside budget, with the ledger to prove it

## 10. Evaluation harness

`14` §9 is the full spec. In short:
- `swarm_eval` replays synthetic, recorded and canary fixtures through the real router: $0 without `--live`, about $3 per live regression.
- Grading is compiled end-state checks first, then fixture goldens, then one model-based score for justification quality.
- An effort sweep for the Reviewer (`medium` vs `low`) runs during core evaluation; keep the cheaper level if end-state pass rates match.

## 11. Swarm-specific failure modes

| Failure | Guard |
| --- | --- |
| Duplicate spawns after a restart or an event burst | `dedupe_key UNIQUE`; the spawner collapses backlog by key |
| Runaway fan-out (Tier 2) | Spawner caps (`n ≤ 12`, global concurrency 8, per-role caps, hourly budget). Per-role caps: strategist 1, engineer 3, reviewer 2, narrator 1 (Tier 2: design_bureau_worker 8, deals_pricer 3, incident_analyst 1). |
| Backdated or impossible forecast | Router forecast check (`lo <= hi`, `30 <= horizon_ticks <= 600`, at least one `basis_ref`); the grader voids `made_tick >= observed_tick`; canary C8 and fixture F7 |
| Engineer ↔ Reviewer ping-pong | Fix-loop cap of 3 rounds → breaker → ruling |
| Reviewer rubber-stamps | Evidence-only rubric; code-computed decision; canary C7; approval-rate alarm above 90% |
| Fabricated evidence or numbers | Ref check and claims check before the Reviewer; `reproduced` verified by code |
| Twin disagrees with the server | Calibration lock gates every flight (R12); `engineer.calibration`; human lock |
| Stale digest (the world moved on) | Freshness limits per card; directives expire after 180 ticks |
| Refusal (`stop_reason: refusal`) | Server-side fallbacks; logged as `refused`; never parsed as a result |
| Schema-valid nonsense | Router semantic checks, compiled gates and the policy engine; the agent can't act anyway |
| Prompt injection through DMs, comms or RFP text | Quarantined field; typed outputs; allowlist; R3; canary C4 |
| Budget exhaustion | Load-shedding order (§2); R9 hard stops |
| Worker crash mid-call | Lease expiry → requeue; idempotent apply |
| Agent stops early on a looping task | "Finishing work" block; tool-call cap with a forced final answer; `needs_context` path |
| Tier 2 creep before revenue | The `tier2_unlocked` policy param; Tier 2 code paths check it; the Tier 2 gate is a team decision |

## 12. Build order for the swarm lead (S3; matches `06` §6 and `10` §5–§7)

The times follow the walking-skeleton checkpoints CP0–CP5 (`06` §6, `10` §5–§7). The Strategist comes first because the skeleton's first mission starts from a directive.

| Milestone | Ship | Proof |
| --- | --- | --- |
| Provider access | One raw ping each to `claude-haiku-5-5` and `claude-fable-5-2` (`max_tokens` 16); Azure Option A provisioning starts in the background | Two `200` responses: the key and model access work |
| Runtime bootstrap | `agent_tasks` runtime: spawner, workers, LLM wrapper with cost ledger, router skeleton | `agent_calls` cost rows |
| First cloud deployment | First Azure deploy (CP2, `DISPATCH_ENABLED=0`); `strategist.directive` card, digest and Directive checks | `/status` from a phone on cellular; the 2nd Strategist row has `cache_read_tok > 0` |
| Strategy integration | Strategist live (CP3) | A directive starts `LM-D-1-0`. If the Strategist is unavailable, `admin mission start` starts `LM-H-1-0` |
| Qualification integration | Tools over the twin library; Reviewer, including the `program` subject; `engineer.flight` and `engineer.calibration`; Azure redeploy | `rv:program:<hash>:1` → approve (CP4); one ParamPatch approved and one rejected, with code-computed decisions |
| First flight | Canaries C1, C2, C5 and C6 plus the recorder; Chain A on real data. **Then the `forecast` field** (about 0.75 h, only if the Strategist is live): the `14` §3.1 schema change, the router's forecast check, `directives.forecast_json`, and the C8 test | `ci` rows on Azure; new directives carry `forecast_json`; a C8 fixture is rejected at the router |
| Core verification | C3, C4 and C7 live; `swarm_eval`; then `strategist.ruling`, lessons, `engineer.site` and the Narrator (optional), as time allows | **Tier 1 complete:** canary panel 8/8. C8's grader half arrives with S4's grader  |
| Tier 2 gate | `tier2_unlocked = 1` only when `06` §7 holds | `/status.tier` |
| Cache measurement | **Cache meter** (about 1.5 h; see the note below): cache diagnostics opt-in in the wrapper, `agent_calls.cache_miss_reason`, `swarm.cache` on `/status`, and the pytest standing check. Release any Tier 2 cards at the unlock, before release regression | `swarm.cache` on `/status`; the cache pytest green |
| Regression | Freeze prompts. If unlocked, the Tier 2 queue in §3.2 order: the Incident Analyst on misses first. ACA dynamic sessions if capacity permits after core verification | Prompt versions frozen; one postmortem linked from a miss |

**The cache meter doesn't fit its 45-minute slot.** Ship it in two halves:
1. Read share and $ saved per card, from `agent_calls` usage columns that already exist.
2. The diagnostics reason.

Keep the first part usable when cache diagnostics are unavailable.

**Already moved after first-flight integration (C's cut lines):** `swarm_eval`, `engineer.site`, the Narrator, `strategist.ruling` and lessons. `tools/mcp_server.py` is cut from Tier 1; it's a build-time convenience only.

**If behind schedule, cut in this order:**
- Tier 1: the Narrator (deterministic captions stay) → `engineer.site` (the FDIR template qualifies on the autonomy stand without it) → the cache meter's diagnostics half → `strategist.ruling` (the breaker then escalates to a human) → Strategist cadence → human mission requests instead of the Strategist. The `forecast` field goes only if the Strategist does.
- Tier 2, from the bottom of the §3.2 queue: scheduled canaries → Deals voting (pricer floor only) → Design Bureau → Incident Analyst.

**Never cut the Reviewer, the ref and claims checks, the calibration lock or the canary suite.** They are the swarm-design story.
