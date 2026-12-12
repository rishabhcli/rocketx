# 11 · Claude, Azure, and Durable integration patterns

The reference architecture uses the Anthropic API for model-backed tasks, Azure for persistent hosting, and a provider-neutral workflow interface. The [resource index](../resources/08-resource-index.md) points to simulator cookbooks. Verify model availability, subscription eligibility, and the Durable API interface before selecting a provider path.

## 1. Claude: patterns to adopt, with settings

### 1.1 Plan big, execute small (Managed Agents cookbook)

- **The pattern:** a frontier orchestrator with **no tools** plans and synthesizes. Cheap workers do the token-heavy reading and send back distilled reports. In the cookbook's runs, "84–98% of input tokens billed at the worker rate."
- **Two warnings from the authors:**
  - "Delegation has a floor cost."
  - Splitting work into more, narrower briefs "raised our bill instead of lowering it."
- **For us:** this is already our shape. The Strategist is the planner: no tools, digests only (`14` §3.1). Engineers act on failures and its directives. **Don't add agents to look more swarm-like.**
  - **Tier 1 includes 3 core roles plus an optional Narrator** (Strategist; Engineer in flight, site and calibration modes; Reviewer). Tier 2 adds Design Bureau, Deals and Incident Analyst after first revenue. That makes 8 role types in all (`12` §3).
- **Worker model :**
  - **Narrator: Haiku 5.5** (`claude-haiku-5-5`) at effort `low` with `thinking: {"type": "disabled"}`, at $0.10/$0.50 per MTok, about $0.10 for the modeled run (`[S1]`). It only captions our own event digest. Deterministic captions run when it is off.
  - **Tier 2 Deals and Design Bureau:** Fable 5.2 at `low`. The prompting guide calls `low` right for "intelligent and fast subagents."
- **Budget guard:** the cookbook sets `budget={"type":"limit","max_list_cost":{...}}` on each session. Our equivalent is the cost ledger plus per-agent kill thresholds (`04` §5.2). Show it on Mission Control.

### 1.2 Outcome grader (verify-with-outcome-grader cookbook) → our Reviewer

- **The pattern:** a separate, stateless grader rereads the artifact against a rubric after each writer turn, and it "can't see the writer's reasoning." The loop ends `satisfied`, `max_iterations_reached` (default 3, max 20) or `failed`.
- **Rules to copy into the Reviewer:**
  - "The default failure mode is a grader that approves everything." Every rubric line must demand **evidence**: a receipt id, a packet seq, a qualification-run id, or a twin result hash. A pleasing summary doesn't count.
  - Write rubric items as checkable bars, e.g. "states the peak Q and the seed it came from; peak Q ≤ 0.85 × max_q." Avoid vague ones like "ascent looks safe."
  - Add explicit "Do NOT" lines for shortcuts, e.g. "Do NOT accept the author's description of the sweep. Read `qual_results` for the cited run id."
  - Keep a **no-fire list**: no style nits, no pre-existing issues, nothing outside the intent's scope.
  - If the same failure repeats, the loop isn't converging. Stop and escalate to the human lead after 2 identical rejections.
- **Implementation:**
  - Default: a Messages call with fresh context and structured output `Review{rules_verdict, evidence_verdict, findings[{severity, claim, ref}], cannot_verify[], reproduced, reproduction_run_id, justification}` (`14` §3.6). It replaces the earlier `{approve, violations, missing_evidence, reproduced}` draft.
  - **The router computes approve or reject** from the two verdicts, the findings, and a reproduction that code verified (the run exists, belongs to this review, passed, and used seeds the author did not). We keep full control, and it's cheap: about $0.13 per review.
  - Optional: the Managed Agents `user.define_outcome` version (beta header `managed-agents-2026-04-01`; events `span.outcome_evaluation_start` / `span.outcome_evaluation_end`). Use it only once the revenue loop is running.

### 1.3 Zero-call verification first (Durable research + Jesse's ethos)

Order of trust for any change or intent:

1. **Compiled checks, no model call:**
   - schema validation
   - the policy engine (allowlist, caps, reserve floor, price bands)
   - VM lint
   - twin run
   - **end-state agreement across the 50-seed sweep**: all seeds reach orbit with peri inside the band. This is exactly Durable's "end-state agreement" idea applied to flight code.
2. **Server ground truth:** a HITL stand result, an `action_receipt`, a `flight_playback`.
3. **LLM Reviewer:** only for what code cannot evaluate. Is the hypothesis consistent with the trace? Does the directive match the stated strategy? Does a deal reply leak anything?

On the table this becomes one sentence: *"Our agents are graded by code first and by Claude second. That's Durable's zero-call verification result, and it's why our Reviewer's approval rate means something."*

### 1.4 Context engineering (context-engineering-tools cookbook)

- **Most of our agents are single-shot calls on fresh digests,** so compaction isn't needed. Keep it that way. A digest is aggregates and top-k rows, never raw packet dumps.
- **The looping cards are `engineer.*`, `reviewer` and (Tier 2) `incident_analyst`.** They query traces and gate results, run the twin, then propose or grade. Their settings (`14` §1.1.1 is the contract):
  - **Cache the growing loop:** top-level automatic caching `"cache_control": {"type": "ephemeral"}` (5 min) plus the explicit 1 h marker on the frozen system prefix. Longer TTL first, so the order is valid. Without it every tool turn re-bills the loop as uncached input.
  - **No tool-result clearing in Tier 1.** The cost guide calls context editing "a context-window tool, not a savings lever": each clear rewrites the cached tail. Our loops stay far below the window (≤ 12 tool calls, ≤ 2k tokens per result).
  - Documented option only if a measured loop passes **150k input tokens**: `clear_tool_uses_20250919` with trigger 150,000, keep 4 tool uses, `clear_at_least` 30,000, beta header `context-management-2025-06-27`. There is no `exclude_tools`, because we don't use the memory tool.
- **Narrow DB tools** for any looping agent: the ten strict tools of `14` §5 (`trace_summary`, `qual_results`, `metric_series`, `top_events`, `asset_status`, `twin_run`, `site_twin_run`, `twin_run_summary`, `twin_diff`, `twin_replay`). Each returns ≤ 2k tokens. The cookbook's baseline was 96% file reads by volume, and narrow tools are what prevent that.
- **Memory tool** (`memory_20250818`): **not used**. Memory between tasks is only evidence-linked `lessons` rows (≤ 200 characters, citing `qual:`, `flight:` or `receipt:`, expiring after 60 minutes). The router writes them and injects them into the named cards' digests (`14` §2.7). The calibration constants live in `twin_calibrations`, not in notes.

### 1.5 Dynamic workflows: for building, not the runtime loop

- **What it is:** Claude Code's `Workflow` tool runs a JS orchestration script (`agent()`, `parallel()`, `pipeline()`, `phase()`). Up to 16 concurrent agents by default. Results are cached on relaunch, and saved workflows go in `.claude/workflows/`. The cookbook's example run cost $0.60, with an estimated $2–$4.
- **Use it during the build:**
  - adversarially review the ascent controller (verify, then skeptic)
  - fan out analysis of a failed sweep across seeds
  - generate unit tests for the policy engine
- **Settings:**
  - Cap concurrency with `CLAUDE_CODE_WORKFLOW_MAX_CONCURRENT_AGENTS`.
  - Put `stallMs` on slow agents.
  - Workflows count against plan usage.
  - Workflows aren't available in `claude -p` or the Agent SDK without an allow rule.
- **Skip it at runtime.** The same goes for Managed Agents workflow runs: beta, not ZDR-eligible, "an idle by itself doesn't mean that the work is done," no event replay on reconnect. Our live loop needs bounded latency and our own state.

### 1.6 Fable 5.2 prompting rules: checklist for every system prompt

| Rule (from the Fable 5.2 prompting guide) | Apply as |
| --- | --- |
| Set effort explicitly. `high` for agentic work, `medium` for everyday, `low` for fast subagents. Above `high`, gains are "uneven." | Strategist **high** (180 calls, $52.69 over 4 h, `[S1]`). Engineers **high**, with `xhigh` only for fix round 3, set by the per-message effort message `{"role": "system", "content": [], "output_config": {"effort": "xhigh"}}` (beta `mid-conversation-output-config-2026-07-01`) after round 3's first user turn; top-level effort stays `high` (`14` §1.1.1). If the beta is rejected, every round runs at `high`. Reviewer **medium**. Tier 2 Deals and Bureau **low**. Narrator **Haiku 5.5 low**, thinking off. Full table in `14` §1.1. |
| "Effort has little effect on the length of assistant turn responses." Set length in the prompt. | Each prompt states its lengths (`justification` ≤ 280 characters, lessons ≤ 200, captions ≤ 240 and at most 2 sentences). The router enforces them, because structured outputs can't (`14` §1.4). |
| "The model treats an instruction that contains 'never' as absolute." Write exceptions and reasons explicitly. | Constitution rules now carry a reason and a scope (`04` §5.3). List the actions that **don't** need approval. |
| Don't show the model a token budget. Remove "answer without deliberating." Don't ask it to "write out its reasoning in the response," which can trigger a `reasoning_extraction` refusal. | Our schemas ask for `cited_refs[]` and a one- or two-sentence **justification**, never step-by-step reasoning. The cost ledger stays in code. Agents see spend only as facts in the Strategist digest, which not as a budget to plan against. |
| It "sometimes ends a turn before the work is done" at low/medium | Not a problem for single-shot structured outputs. The looping cards (engineers, Reviewer) get the guide's full `# Finishing work` block verbatim (`14` §2.5), and readable output gets `# Communicating clearly` (`14` §2.6). |
| "Write for an intelligent but low-context reader." | Narrator and Reviewer prompts, for readable operational summaries. |
| Keep history append-only. Changing top-level `effort` mid-conversation can invalidate the cache. Per-message effort (beta) doesn't. | Each agent uses a frozen system prefix plus a volatile digest after the last cache breakpoint. Never edit history in place. Never change top-level effort between requests of one card; use the per-message form (row above). Never move or remove a per-message effort message once sent: that invalidates later thinking blocks. |
| Refusal categories include `cyber`, `general_harms` and others. Benign work can trip them. | `fallbacks: "default"` with beta `server-side-fallback-2026-07-01` on the first-party API. Check `stop_reason` before parsing. A refusal is logged as a Reviewer-visible event, not a crash. |
| Subagents "can account for a large part of what a session costs." | Our agents don't spawn subagents. The topology is fixed in code. |

## 2. Azure: what we can and can't use

### 2.1 Deployment budget

Size the runtime for one small Container Apps replica or VM, a persistent relational store, and packet storage. Verify the subscription's credit balance and quotas before deployment, and use a cost alert. Estimate the runtime model spend separately with the planning calculator and reconcile it against the call ledger.

### 2.2 Service responsibilities

- Container Apps or a VM runs the ingestor, dispatcher, agent workers, and read-only status endpoint.
- PostgreSQL stores packets, receipts, missions, and agent calls.
- Blob Storage archives raw JSONL packets for replay.
- Log Analytics captures process health and error logs.
- Isolated workers can run model-proposed flight code without access to simulator credentials.

### 2.3 Isolated execution of Claude-written flight code ([Tier 2] stretch; Tier 1 uses the secret-free sandbox subprocess, `13` §2)

**Why it isn't decoration:** the Engineer agent changes PARAMS (and, only when a ruling allows, `step()` source), and our twin and sweep execute the resulting programs. Running model-written code inside the daemon's container breaks our own single-owner, least-privilege rule. The container holds the API token. Isolation is the principled fix, and it doubles as horizontal scale for sweeps.

| Option | How | Fit |
| --- | --- | --- |
| **Local subprocess pool** (default) | The twin library's sandbox child (`multiprocessing`): empty environment, so it **never sees a secret**; no network; CPU-time limit and timeout. The library is imported in-process by `twin` and `agents` (`13` §2, §3.5) | Zero setup. Ship this first. |
| **ACA dynamic sessions (code interpreter)** | Create a session pool, then `POST https://<REGION>.dynamicsessions.io/subscriptions/<SUB>/resourceGroups/<RG>/sessionPools/<POOL>/executions?api-version=2025-10-02-preview&identifier=<SESSION_ID>` with `{"properties":{"codeInputType":"inline","executionType":"synchronous","code":"..."}}`. Read stdout/stderr, or upload and download files in `/mnt/data` (128 MB limit). Auth is an Entra token with `aud=https://dynamicsessions.io`, and the identity needs **both** the "Azure ContainerApps Session Executor" **and** "Contributor" roles on the pool. Sessions send **no logs to Log Analytics**, so our backend logs the metrics returned in each response's headers with the run `[CONFIRM: header names]`. 220 s per execution. NumPy is preinstalled. | **Best fit** for "50 short runs → JSON." Upload `twin.py` once per session, then one POST per seed batch. The API version is preview-tagged, so verify the pool-creation command in the Learn "session pools" page at the time. |
| **ACA Sandboxes** (GA) | `curl -fsSL https://aka.ms/aca-cli-install \| sh`, then `aca sandboxgroup create -g hack-rg --name sr-sbx --location westus3 -s "$SUBSCRIPTION_ID" --set-config`, `aca doctor`, `aca sandbox create --disk ubuntu --label name=twin-1`, `aca sandbox exec -l name=twin-1 -c "python3 run_batch.py"`, `aca sandbox delete -l name=twin-1 --yes` | More control (snapshots, egress policy, suspend/resume). More setup. Python availability on the `ubuntu` disk is unverified. Needs the "Container Apps SandboxGroup Data Owner" role. |

**Interface:** `run_candidates(script_src, seeds, params) -> [SeedResult]` with backends `local` and `aca_sessions`. Switch with an env var.

**When to evaluate the isolated cloud backend:** first orbit and revenue are verified, and the local backend has passed qualification.


### 2.4 Deployment rules that protect the one ingestor and the one daemon (`15` §7)

| Rule | Setting | Why |
| --- | --- | --- |
| **Single-revision mode; never traffic-split** | `az containerapp revision set-mode -g $RG -n $APP --mode single`. No `--traffic-weight`, no blue/green | Two active revisions mean two ingestors on the stream and two daemons competing for the lease. During a rolling deploy the old and new replica overlap briefly; the daemon lease with fencing (`13` §3.2) lets only one dispatch, and the dispatcher re-reads the fencing token before every HTTP call |
| **One live actor** | `DISPATCH_ENABLED=0` everywhere except one environment: S1's laptop until the Azure handover, then only the Azure container (`13` §2) | The lease only excludes daemons that share a database; a laptop on its own SQLite file is a second actor |
| **Key Vault references pin the secret version** (if used) | Reference `…/secrets/<name>/<version>`, never the unversioned URI | An unversioned reference refreshes within 30 minutes and restarts the revision, which would drop the WebSocket ingestor mid-match |
| **Prompts reach Azure** | After each deploy that changes `prompts/`: `az containerapp exec -g $RG -n $APP --command "python -m tools.prompt_release --sync-from-repo --activate-pinned"` (`14` §10) | Azure Postgres starts with no prompts, so the swarm there is silently dead until synced |
| **Optional OpenTelemetry export** | Claude SDK spans exported through the Azure Monitor OpenTelemetry distribution | Track latency and cost per card in Application Insights |

Write the revision rule into `06` §9 as well (W3 owns it).

## 3. Durable: what the public material tells us

### 3.1 Facts

- **Products:**
  - the **Nenya harness**, a desktop app plus agent harness that works with Claude Code, Codex, Cursor and VS Code
  - the **Durable Intelligence API**, which routes "your agents' model calls … through our API with one key" (GPT, Claude, Gemini on your keys) and claims "under 30 ms at p95"
  - the Console at `platform.durableintel.com`
- **Nenya's four parts:** Correct, Remember, Repair, and **"Non-bypassable rules"**. Real-world actions pass through a boundary the agent "can't remove or rewrite."
- **"Rules, commitments and the state of the work, held for the whole job."** Commitments are tracked promises ("stays tracked until it's met").
- **Messaging, from the npm README** (Nenya's `message` tool, sent as MCP JSON-RPC `tools/call` to a local "Edge" endpoint):

  ```
  nenya message reviewer ask "Review the retry change" --ref mr:42 --done-when "a verdict on mr:42"
  nenya message builder review "parse() drops the last line" --verdict fix --reproduced --ref check:unit
  ```

  - Kinds: `notice`, `ask`, `reply`, `handoff`, `review`, `help` (plus `list`).
  - Addresses: a teammate's name or role, `lead`, `swarm`, `nenya`.
  - Text is capped at 1,200 characters.
  - A malformed message (unknown kind, a verdict outside a review, a reply with no thread, a bad ref form) is refused **before** sending.
- **Research (Oct 2026):**
  - *Evidence-Gated Recursion*: admit results "only on hard evidence"
  - *Zero-Call Verification*: end-state agreement beats model-based graders
  - *Weak-to-Strong Memory Transfer Is Negative*: memory from an older model hurt its stronger successor
  - *Dawn of Durable Intelligence*: 97.6% of runs had no hard-rule breaks, versus 18.4% for a leading framework

### 3.2 Design changes this suggests

1. **A typed agent message bus (new table `agent_messages`):**
   - Fields: `{id, thread_id, from_role, to (role | lead | swarm), kind (notice|ask|reply|handoff|review|help), text ≤ 1200, refs[], done_when, verdict?, reproduced?, created_tick}`.
   - Ref forms follow the canonical grammar in `13` §1: `qual:Q-n`, `flight:flt-…`, `receipt:<epoch>:<seq>`, `packet:<epoch>:<seq>`, `twin:TR-n`, `mission:<id>`, `batch:<key>`, `lesson:L-n` and `metric:<digest key>`. The earlier `receipt:<batch_id>` and `file:` forms are retired, because a receipt has no batch id (`13` §5.3).
   - Validate before insert (unknown kind → reject), the same way Nenya refuses before sending.
   - The Reviewer may set `reproduced: true` only if it re-ran the check, and the daemon verifies the referenced run exists.
   - Record handoff, reproduction, review verdict, and qualification references in the trace.
2. **Commitments as first-class state (new table `commitments`):**
   - Covers RFP deliveries, contract legs, debt repayment, and "asset X has a qualified `step_site`."
   - Each has a due tick, status, and owner workflow.
   - Policy rule: no new discretionary risk while any commitment is `at_risk`.
   - Mission Control shows "open commitments / at risk."
4. **If the Swarm API has message, handoff or commitment primitives, map ours onto them one-to-one.** Our tables become a cache or mirror. If it only has workflows, keep our bus in the DB and run `launch_mission` on the Durable engine (§3.3). Either way the `DurableClient` adapter in `04` §3.4 absorbs the difference.
5. **Don't carry stale memory forward.** Per *Weak-to-Strong Memory Transfer*, don't paste notes written by older models or prior runs into agent prompts. Agent context comes from live DB digests only.

### 3.3 Durable engine for `launch_mission` (`15` §7, `13` §6)

**Env names.** `DURABLE_WORKFLOW_MODE=sql|durable` and `DURABLE_GATEWAY_MODE=direct|durable` replace the single `DURABLE_MODE` everywhere (`13` §6). Record the backend selection in CLAUDE.md: "Durable: DURABLE_WORKFLOW_MODE=<sql|durable>, DURABLE_GATEWAY_MODE=<direct|durable>".

| Backend capability | Setting | Verification |
| --- | --- | --- |
| Durable offers workflows | `DURABLE_WORKFLOW_MODE=durable` for `launch_mission`. Other workflows may use SQL. | Verify wait, resume, and recovery evidence. |
| Durable offers no workflows, or its SDK isn't usable during setup | `DURABLE_WORKFLOW_MODE=sql` plus the **`durable_mirror`** (`10` §2.1 item 5): if `DURABLE_API_KEY` is set, `checkpoint()` also posts `{mission_id, event_seq, from_state, to_state, trigger, evidence_ref, idempotency_key}` to Durable, best effort and asynchronous, never blocking the loop, and stores the Durable run id in `missions.durable_run_id`. Owner S1, file `ground_segment/daemon/durable_mirror.py`, after CP3. `[CONFIRM]` the API call shape | A Durable trace of every `launch_mission` transition, even though the SQL engine executes it |

**Both modes:**
- Every transition cites its evidence: the `receipt:<epoch>:<seq>` or `packet:<epoch>:<seq>` ref that justified it (or `qual:`/`flight:` for gates and outcomes), as `evidence_ref` on the `mission_events` row and in the Durable step or mirror payload.
- Workflows are reducers (`advance(mission_row, world, pending_signals, fired_timers) -> list[Step]`); `wait_until` never blocks (`13` §6). The Durable adapter maps those Steps onto Durable's primitives, so the two engines can't diverge.
- The GO poll step and the `flight` called shot at GO are part of `launch_mission` (`13` §7.2), so the Durable trace shows the GO/NO-GO decision with its prediction ids.
- The Kill It drill (`13` §2.1) is the recovery proof: after the SIGKILL, the trace shows the workflow resuming with the same idempotency keys.
