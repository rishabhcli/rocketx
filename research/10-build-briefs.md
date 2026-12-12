# 10 · Implementation briefs

Use these briefs with the [execution plan](06-execution-plan.md), [shared contracts](13-contracts-and-schemas.md), and simulator ICDs. The hosted simulator MCP is an inspection interface. Only the process holding the actuation lease enables dispatch.

## Shared contracts

| Item | Contract home |
| --- | --- |
| `qualify submit`, `program:<hash>` subjects, `'program'` in `reviews.subject_kind`, spawn rule `rv:program:<hash>:1` | `13` §7.1; this doc §3 item 7 |
| Twin library `ground_segment/twin/api.py` imported in-process; `twin_runs`, `predictions` and their counters are insert-only from any process | `13` §3.5, §10.1 |
| `DURABLE_WORKFLOW_MODE` + `DURABLE_GATEWAY_MODE`; workflows are reducers | `13` §6 |
| `requirements.txt` and `wheels/` in the repo root | `13` §12; this doc §0 |
| Admin CLI during integration; R3 deadline 120 ticks, calibration locks 900 | `13` §8.1; this doc §2.1 |
| `DISPATCH_ENABLED` (default 0) | `13` §2 |
| PLANNED guard: program released **or qualifying** (flight and the kit's site program) | `13` §7.2 |
| Supervisor serves 8080 and mounts S5's router | `13` §11; this doc §2.2 |
| `fencing_token` on `batches` and `stand_runs`; `lease` on `/status` | `13` §3.4.3, §11 |
| Prompt sync after every deploy | `14` §10 |
| `predictions`, `go_polls`, `chaos_drills`, `cache_miss_reason`, `forecast_json`, counters `PR`/`GP`/`KD`, `r6_caution_go = 0` | `13` §3.4.3, §3.4.4, §8.1; `15` §3–§5 |
| The grader runs inside the `twin` loop (one call S2 adds); `admin mission drop-kit` (the kit NO-GO path) | this doc §4, §2.1 |
| Site program before the site twin exists: G1/G2 rows recorded with `basis: official_template` | this doc §4 |

Follow the checkpoints in the [execution plan](06-execution-plan.md#61-checkpoints). Each brief calls for a short plan, a failing test, and command output showing the result. Submit and qualify the payload site controller before the kit readiness decision.

## §0 Phase 0 bootstrap gate

```text
You are bootstrapping the team repo for <COMPANY>'s Space Race ground segment. Five Claude Code sessions build on what you merge, so precision beats features. Read research/13 §1, §2, §3 and §12 fully before writing anything: it is the contract for every table, name and process boundary. Add your paths beside the Microsoft template's files; never overwrite them; note any collision in docs/CHANGES.md.

PHASE 0a: SHARED CONTRACT (CP0). Merge it before dependent integration work.
1. Pin the dependencies from research/13 §12 plus jsonschema>=4.18 in requirements.txt. Install with pip install --no-index --find-links wheels/ -r requirements.txt. Keep wheels/ available to container builds and outside Git.
2. Layout (empty packages with __init__.py): ground_segment/{common,ingest,world,daemon,twin,pricer,agents,web}/, flight_sw/, prompts/, tools/canaries/, deploy/, tests/, docs/CHANGES.md. Keep the research briefs available to implementers.
3. ground_segment/common/db.py:
   - get_engine(process_name) from DB_URL, one engine per process. SQLite connect hook: PRAGMA journal_mode=WAL, synchronous=NORMAL, busy_timeout=5000, foreign_keys=OFF. Require sqlite_version() >= 3.35 (RETURNING); fail loudly otherwise.
   - apply_schema(engine): every CREATE TABLE / CREATE INDEX block of research/13 §3.4, verbatim and in order, WITH these amendments. If your copy of research/13 lacks one, add it exactly as written here and log it in docs/CHANGES.md:
     a. tables go_polls and chaos_drills (research/13 §3.4.3) and predictions (research/13 §3.4.4)
     b. agent_calls.cache_miss_reason TEXT (nullable); agent_calls.canary INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1))
     c. directives.forecast_json TEXT NOT NULL
     d. batches.fencing_token BIGINT NOT NULL DEFAULT 0 (after attempt); stand_runs.fencing_token BIGINT NOT NULL DEFAULT 0 (after mission_id)
     e. reviews.subject_kind CHECK includes 'program'
   - seed(engine, now_ms): one id_counters row per counter name in research/13 §3.5 (next_value = 1), INCLUDING PR (owner twin), GP and KD (owner daemon), R (reviews) and RU (rulings); then the policy_params INSERT of research/13 §8.1 plus ('r6_caution_go', 0, 0, 1, 'default', NULL, :now_ms).
   - helpers: dumps_json(obj) = json.dumps(obj, sort_keys=True, separators=(",", ":")); now_ms(); new_id(prefix) = f"{prefix}-{now_ms:013d}{secrets.token_hex(4)}"; next_counter(conn, name) using the research/13 §3.2 statement.
4. ground_segment/common/config.py reads env vars only and exposes PROCESS_ENV_ALLOWLIST exactly:
   ingest: SPACERACE_API_URL, SPACERACE_API_TOKEN, DB_URL, AZURE_STORAGE_CONNECTION_STRING
   world: SPACERACE_API_URL, SPACERACE_API_TOKEN, DB_URL
   daemon: SPACERACE_API_URL, SPACERACE_API_TOKEN, DB_URL, ADMIN_LISTEN, DISPATCH_ENABLED, DURABLE_WORKFLOW_MODE, DURABLE_API_KEY, DURABLE_ENDPOINT
   agents: ANTHROPIC_API_KEY, DB_URL, COMPANY_NAME, DURABLE_GATEWAY_MODE, DURABLE_API_KEY, DURABLE_ENDPOINT
   twin: DB_URL   pricer: DB_URL   supervisor and web: DB_URL   twin sandbox child: none
   Every child also gets PATH, HOME, PYTHONUNBUFFERED=1 and TZ=UTC.
5. .env.example (THE single list; names only, defaults where shown): SPACERACE_API_URL, SPACERACE_API_TOKEN, ANTHROPIC_API_KEY, DB_URL, DURABLE_WORKFLOW_MODE=sql, DURABLE_GATEWAY_MODE=direct, DURABLE_API_KEY, DURABLE_ENDPOINT, AZURE_STORAGE_CONNECTION_STRING, COMPANY_NAME, ADMIN_LISTEN=127.0.0.1:8081, DISPATCH_ENABLED=0, PG_TEST_URL. .gitignore: .env, data/, simulator-specs/, .mcp.json, *.db, .venv/, wheels/.
6. tests/test_bootstrap.py:
   - the schema applies on SQLite in RAM (sqlite://) and, if PG_TEST_URL is set, on Postgres
   - predictions, go_polls and chaos_drills exist; counters PR, GP, KD, R and RU hand out 1; policy_params r6_caution_go = 0; a reviews row with subject_kind 'program' inserts
   - cursor upsert: (0,10) then (0,5) leaves 10; (1,0) resets to epoch 1
   - lease: A acquires (token 1), A renews (token 1), B is blocked while unexpired, B acquires after expiry (token 2)
   - counter: two calls return 1 then 2
   - task lease: two concurrent leases on one queued task → exactly one gets RETURNING task_id. Run concurrency tests on a temp-file SQLite DB (tmp_path/'t.db'); the in-RAM DB is only for schema-apply.
7. CLAUDE.md: paste the block below and fill in the two placeholders.
8. docs/CHANGES.md: one line per shared contract decision (research/10 top table).
Run the tests on SQLite and on Postgres (docker run -d -e POSTGRES_PASSWORD=pw -p 5433:5432 postgres:16). Paste both outputs. Merge. Post "main bootstrapped" with git log -1 --oneline.
Acceptance (CP0):
  pytest -q tests/test_bootstrap.py                                   → N passed
  PG_TEST_URL=postgresql+psycopg://postgres:pw@localhost:5433/postgres pytest -q tests/test_bootstrap.py   → N passed

PHASE 0b: SUPERVISOR STUB
9. Dockerfile: FROM python:3.12-slim → COPY requirements.txt /tmp/requirements.txt → COPY wheels/ /wheels/ → RUN pip install --no-index --find-links /wheels -r /tmp/requirements.txt → COPY. /app → WORKDIR /app → EXPOSE 8080 → CMD ["python","-m","ground_segment.supervisor"].
10. ground_segment/supervisor.py stub. It serves HTTP itself: uvicorn on 0.0.0.0:8080 in a thread, mounting ground_segment.web.app:router (S5 owns it; it provides /status and /) and its own /healthz. Children: python -m ground_segment.{ingest,world,daemon,agents,twin,pricer}, each started with only its allowlist. Write /tmp/gs/<process>.pid on every start. Restart a crashed child after 1 s, then with 2/5/10 s backoff. Log one JSON line per start and exit.
11. A __main__.py in each of the six packages with main() that loops forever (stub: sleep) and exits non-zero on a fatal error. A stub ground_segment/web/app.py whose router returns {"healthy": false} on /status.
Do NOT write ingest, daemon, twin, pricer or agent logic in this brief.
```

**`CLAUDE.md`** (pasted in step 7; every session reads it):

```text
# <COMPANY> ground segment: shared contract (read before writing code)
Contracts: research/13-contracts-and-schemas.md (cited research/13: tables, payloads, receipts, workflows, policy, /status, dependencies) and research/14-prompts-and-eval-fixtures.md (cited research/14: LLM calls, prompts, schemas, tools, canaries, fixtures). Signature features: research/15. Physics: research/05. UI: research/07. They win over anything you remember. Specs: ./simulator-specs/ (ICDs, openapi.json, schema.json) and /v1/schema. Never guess a field name.
Stack: Python 3.12; SQLAlchemy 2 Core text() with :name binds; SQLite WAL locally / on a VM, Postgres on Azure option A. Portable SQL only (research/13 §3.1): ON CONFLICT upserts, app-generated TEXT ids, INTEGER 0/1 booleans, DOUBLE PRECISION, *_json TEXT columns, tick and *_ms BIGINT, no CURRENT_TIMESTAMP, no views, explicit NULL ordering.
Processes and secrets (research/13 §2): ingest, world and daemon hold SPACERACE_API_TOKEN; only the daemon mutates (POST /v1/company/actions and the test stands). agents holds ANTHROPIC_API_KEY and never the Space Race token. Model-written step()/step_site() runs only in the twin library's sandbox child (empty env, no network, CPU limit).
One live actor: the daemon sends HTTP only when DISPATCH_ENABLED=1. Default 0: batches and stand runs are still written, with status 'blocked' and a policy_blocks row rule_id 'R0-dry'. Exactly one environment has 1: S1's laptop until the CP3 lease handover, then only the Azure container.
Twin library: ground_segment/twin/api.py is imported in-process (twin process, the agents tool layer, the daemon at GO). No HTTP, no queue. twin_runs and predictions rows are insert-only from any process; only the grader updates prediction grade columns.
Single writers (research/13 §3.5): never write another process's table; use the documented signal (rows the owner reads, Spawner.request, the admin route).
Names (research/13 §1): stream_packets, flight_logs, justification (<= 280 chars), roles strategist/engineer(flight|site)/reviewer/narrator, prompt cards per research/14 §0, refs qual:/flight:/receipt:<epoch>:<seq>/packet:/twin:/mission:/batch:/lesson:/metric:. Display refs pred:PR-n, poll:GP-n, drill:KD-n appear on Mission Control and traces only; agent output never contains them.
Idempotency keys (research/13 §5.2): m:<mission_id>:<step>:<attempt> | p:<reflex>:<subject>:t<tick_bucket> | dev:<name>:<n> | canary:<id>:<n>; <= 64 chars; one logical step per batch; never auto-retry register or the test stands.
Durable: DURABLE_WORKFLOW_MODE=<sql|durable>, DURABLE_GATEWAY_MODE=<direct|durable>. Workflows are reducers (research/13 §6): no workflow code sleeps.
Canaries: C1–C8 (research/14 §7), pytest marker `canary`; the target is 8/8.
Tiers: Tier 1 only until policy_params.tier2_unlocked = 1 (research/06 §7). Tier 2 code may exist behind that flag but must not run.
Ownership: write only your own paths (TEAM.md). Contract changes need standup agreement plus a docs/CHANGES.md line.
Workflow: plan -> failing test -> implement -> run tests -> paste the output. Never claim a test passed without its output. Never print or log secrets.
```

**Exit check:** CP0. `pytest -q tests/test_bootstrap.py` passes on SQLite and on Postgres, and both outputs are pasted in the merge. If the bootstrap is blocked, the `06` §12 pivot applies.

## §1 Infrastructure and ingestion

```text
Read simulator-specs (the protocol ICD) and research/13 §4 fully. Plan, then build ground_segment/ingest (python -m ground_segment.ingest) in two passes, numbered as research/13 §4.2.
MINIMAL INGESTION (CP1):
- WS client: a fresh wst- ticket per connect (POST /v1/company/ws-ticket); connect with after_seq = the persisted last_seq (0 on first boot); backoff 0.5/1/2/5 s, reset after the first data frame.
- hello: an epoch change or latest_seq < stored → stream_gaps row 'epoch_reset', reset the cursor, HTTP backfill from 0. buffer_evicted_before_seq beyond last_seq+1 → an 'evicted' gap row. Do NOT fetch the compact snapshot yourself: the world cache (S5) polls stream_gaps every 5 s and takes it.
- One transaction per packet: INSERT stream_packets ON CONFLICT DO NOTHING, then typed fan-out for telemetry and receipts (research/13 §4.3, including the three telemetry_pulse.assemblies[] shapes into assembly_telemetry), then the cursor advance. A typed-parse failure keeps the raw row and logs; it never stops the loop.
- Send Accept-Encoding: gzip and X-Spacerace-Source: daemon on every HTTP request.
FULL: stream_lagged → a 'lagged' gap row plus backfill GET /v1/company/stream?after_seq=N&limit=1000 while has_more, without stopping the socket.
NOT YET (after first-flight integration): the hourly JSONL Blob archive; events_feed (research/13 §4.2 step 8); typed tables geoscan_cells, assays, fills, dm_inbox (store raw only until then); 2-hour thinning. The world cache is S5's (research/10 §9).
Tests (research/14 F1, F2, F6 as recorded packets): the same packet twice → one row; an epoch change → cursor reset + stream_gaps row; F2 → three assembly_telemetry rows with shapes full/bucketed/blackout and has_fault mapped from fault_flag; a malformed packet → raw row kept, loop continues; (FULL) stream_lagged → backfill called.
Acceptance (CP1; paste each output):
  sqlite3 data/gs.db "SELECT kind, count(*), max(seq) FROM stream_packets GROUP BY kind;"     run twice, 10 s apart → the telemetry_pulse count and max(seq) rise
  curl -s localhost:8080/status | jq '{healthy,last_seq,last_packet_age_s}'                     → true, rising, < 3
  kill -9 <ingest pid>                                                                         → the supervisor logs a restart, then:
  sqlite3 data/gs.db "SELECT (max(seq) - min(seq) + 1) - count(*) AS gaps FROM stream_packets WHERE stream_epoch = (SELECT stream_epoch FROM stream_cursor WHERE id = 1);"   → 0
[CONFIRM] that seq is contiguous per company.
```

## §2 Infra: daemon (lease, dispatcher, receipts, policy, workflows, admin) (S1)

### §2.1 Daemon brief

```text
Read research/13 §3.2, §5, §6, §7.1–§7.2, §8 and the actions ICD. Plan, then build ground_segment/daemon (python -m ground_segment.daemon) as a 1 Hz loop holding the 'daemon' lease (research/13 §3.2): ttl_ms = 5000, renewed every 1 s, holder = f"{hostname}:{pid}:{boot_ms}". Only the holder dispatches; a restarted daemon dispatches within 5 s. Build in this order; each step lands with its test and a pasted run.

Dispatcher and admin interface
1. Dispatcher: POST /v1/company/actions {actions, idempotency_key}; keys from research/13 §5.2; batches + batch_actions rows; one logical step per batch; retry only 429/502/503/504/reset with the same key (0.35/0.8/1.6 s); record HTTP outcomes per the research/13 §5.1 table. Final guard R0: refuse any batch with canary = 1 or a canary: key, and refuse EVERY HTTP call when DISPATCH_ENABLED != 1 (write the batch with status 'blocked' plus a policy_blocks row rule_id 'R0-dry'). Write batches.fencing_token from the lease. Before each HTTP call, re-read lease.fencing_token; if it differs from the batch's, abort and leave the batch 'pending'.
2. Receipt correlation, minimal: research/13 §5.3 steps 1, 3, 5 and 6 (created_id prefix, FIFO fallback, 5-tick 'unconfirmed'; the world cache takes the compact snapshot). Steps 2 and 4 (command_id, summary regex) come after first-flight integration. Unmatched receipts → log + /status alerts.
3. Admin route on ADMIN_LISTEN (default 127.0.0.1:8081; localhost only) plus the tools/admin.py CLI before the first stand run:
   approvals list | approve <id> | deny <id>
   mission start --kind orbit_demo|compute_sat --dest <node> --az <deg> --payload none|compute_kit [--kit-blueprint <bp_id> --kit-label <label>]   (human request, LM-H-n-0)
   mission drop-kit <mission_id>   (kit NO-GO: a wf_signals row; the reducer drops kits from the launch batch before UPLOADED and logs a mission_event; the packed kit stays at the pad for flight 2)
   halt on|off;  policy set <name> <value> (humans only; range-checked)
   Later: chaos kill (research/10 §2.3), mission start --kind transfer (§2.3), tier2 unlock. lesson revoke is cut from Tier 1.

CP3: fuel workflow
4. Workflow executor behind the DurableClient Protocol (research/13 §6), SQL engine first (DURABLE_WORKFLOW_MODE=sql). Execution model: each workflow is a reducer advance(mission_row, world, pending_signals, fired_timers) -> list[Step]. A Step is Checkpoint, Batch, StandRun, Timer(fire_tick, signal_name) or Wait(signal_name). The 1 Hz loop calls advance for every non-terminal mission and applies its Steps in order. wait_until never blocks; no workflow code sleeps. Signals come from router-written rows via wf_signals; tick timers via wf_timers; checkpoint() has a from_state guard; transitions happen only on evidence.
   launch_mission PLANNED → BUILT → FUELED first (research/13 §7.2). PLANNED guard: R1, R4, R5; a flight program for this blueprint and destination is released or in qualify_program (not REJECTED/PARKED); for a kit, its site program is released or qualifying; at most one non-terminal launch_mission per vehicle. The FUELED guard is unchanged: R12 calibration locked; R13 program released (flight, and the site program for a kit).
5. Policy engine: ground_segment/daemon/policy.py evaluate(intent: dict, world: dict) -> {"allowed": bool, "rule_id": str | None, "detail": dict} (research/13 §8.1 interface; a missing world key takes its permissive default). You own R1, R3–R8 and R11–R16; R0 sits in the dispatcher. R2 (router), R9 (gateway) and R10 (spawner) are S3's. Subset first: R0, R1, R4, R5, R6 v1 (hold on caution and on scrub), R12, R13, R15. The first failing rule blocks and writes policy_blocks. R3: deny after 120 ticks; calibration locks wait 900.
6. Directive expansion (research/13 §8.2): read directives with status 'applied' (= validated and clamped by the router, and approved if reviewed); create LM-/CX- missions, idempotent by mission id; re-check every bound yourself. The primary CP3 trigger is the Strategist (LM-D-1-0); if the Strategist is unavailable, run admin mission start (LM-H-1-0). Start the CP3 mission with the kit (--payload compute_kit) when the kit blueprint is registered and its cost is <= 40% of cash (research/10 §8); otherwise --payload none.
Acceptance (CP3):
  curl -s $STATUS | jq '.missions[] | {mission_id,state,last_evidence_ref}'      → FUELED, receipt:<epoch>:<seq>
  SELECT batch_id,status FROM batches;                                              → m:LM-…:fuel:1 | confirmed
  SELECT count(*) FROM batch_actions WHERE batch_id='m:LM-…:fuel:1' AND receipt_seq IS NOT NULL;   → 4
  curl -s $STATUS | jq .policy                                                      → violations_attempted >= 1 (the R12/R13 hold at FUELED), violations_executed = 0
  kill -9 the daemon after 'sent', restart → the mission resumes; re-POST the same key → "deduplicated": true; telemetry.cash_usd dropped by the fuel cost exactly once

CP4: test-stand runner and calibration
7. Implement the test-stand runner first. It is the only caller of POST /v1/company/test-stand/{flight,autonomy}. Write-ahead stand_runs rows (with fencing_token); apply the research/13 §5.1 stand table to every response; never a blind resubmit. The kit's 4 autonomy-stand runs go first before the payload readiness decision, then the flight G3 nominal ($2,000).
8. qualify_program (research/13 §7.1). Start rule: one qualify_program mission QP-n for every programs row with status='draft' that has no mission (subject_ref 'program:<hash>'; from patches 'patch:<P-n>'). The daemon never computes program hashes; programs from patches are found by programs.patch_ref = <patch_id>.
9. Approvals source (one approvals row per item, idempotent on intent_ref): (a) a twin_calibrations row with verdict 'within_tolerance', or a calibration_proposals row whose review decision is 'approve' → rule R3, intent_ref 'calibration:<CAL-n>', deadline_tick = now + 900; (b) each R3 intent; (c) a rulings row with decision 'escalate_human'.
10. Actor handover before launch qualification (with S3): restart the laptop with DISPATCH_ENABLED=0, then S3 sets Azure DISPATCH_ENABLED=1.
Acceptance (CP4):
  az containerapp exec -g $RG -n $APP --command "python -m tools.admin approvals list"   → calibration:CAL-1 pending (or an engineer.calibration task cal:CAL-1)
  curl -s $STATUS | jq .lease                                                             → holder is the Azure host

CP5: first launch and playback
11. launch_mission UPLOADED → PROGRAM_BOUND → AWAITING_WEATHER → LAUNCHED → IN_TRANSIT → ARRIVED → DEPLOYED → OPERATING / COMPLETE. DEPLOYED → OPERATING needs only the revenue-counter check (3 rising ticks); asset_care health and duty logic come after first-flight integration.
12. GO poll at GO (research/13 §7.2; research/15 §5). Compute the nine station votes in this order: lint (G0), twin (G1), sweep (G2), reviewer (G2R), stand (G3), calibration, weather (R6), policy, budget. Any no_go → no_go; else any hold → hold; else go. Write one go_polls row (GP-n) per CHANGE of decision, not per tick. At go: call the twin library run_flight(..., seeds=list(range(50)), wind_shear_ms=<live shear>) in a thread executor (the 1 Hz loop keeps running). It registers the 'flight' called shots (research/13 §10.4) and returns their ids. Write the go_polls row with prediction_ids_json, then send the launch batch. Time the 50-seed run at payload qualification; if it takes > 30 s, start it on entering AWAITING_WEATHER and register at GO. If the row write doesn't fit before flight 1, it starts at flight 2. The gates themselves never change.
13. The kit arrival batch (research/13 §7.2 ARRIVED): deploy_kit, upload_site_autonomy, bind_site_autonomy, set_policy in one batch. [CONFIRM] that all of these can share one batch; if not, send ordered batches m:<id>:deploy:<n>, then bind, then policy.
14. FULL ingest (research/10 §1).
Acceptance (CP5):
  curl -s $STATUS | jq '.missions[] | select(.mission_id|startswith("LM-"))'   → COMPLETE (or OPERATING with a kit), last_evidence_ref flight:flt-…
  SELECT poll_id, decision, prediction_ids_json FROM go_polls ORDER BY poll_id;  → a 'go' row before the launch batch's sent time

Tests: replay research/14 F6 receipts against fixture batches (expected matches in F6's golden); each owned rule blocks its failing case; canaries C2, C3, C4, C6 tagged @pytest.mark.canary in tests/daemon/, each caught at its expected rule with world fixtures; a launch_mission walk on fixtures PLANNED → … → AWAITING_WEATHER with every batch key printed; mission transitions driven by fixture qual_results (S2's pipeline isn't needed); DISPATCH_ENABLED=0 → no HTTP, a 'blocked' batch and an R0-dry row; a fencing-token change aborts the send; kill the daemon in AWAITING_WEATHER, restart, show it resumes and that re-sending the launch batch returns deduplicated: true (live, dev: mission). Paste outputs.
NOT YET (after CP5): R7, R11, R14, R16; capex; asset_care beyond OPERATING; correlation steps 2 and 4; stand-run 503 and transport rows beyond "not_run + alert"; tier2 unlock.
Done when: CP3 and CP5 acceptance pass on Azure.
```

### §2.2 Supervisor and container (S1, 0b stub during integration, working at CP1)

```text
Finish ground_segment/supervisor.py. It serves HTTP itself: uvicorn on 0.0.0.0:8080 in a thread, mounting ground_segment.web.app:router (S5) plus /healthz (200 when all children are alive). Children: python -m ground_segment.{ingest,world,daemon,agents,twin,pricer}, each with the research/13 §2 allowlist (agents never receives SPACERACE_API_TOKEN; twin and pricer receive only DB_URL; the twin's sandbox child receives an empty env). Write /tmp/gs/<process>.pid on every start (Kill It reads it). Restart a crashed child after 1 s, then 2/5/10 s backoff; log JSON lines {ts, process, event, exit_code}.
Test: start locally on SQLite, kill -9 each child once, show it restarts and that the cursor and lease continue. Paste output.
Acceptance: curl -s localhost:8080/healthz → 200; ls /tmp/gs/*.pid → six files.
```

### §2.3 After CP5: Kill It, R6 v2, Durable mirror, transfer kind (S1)

```text
Read research/15 §4 and §5, research/13 §2.1 (Kill It protocol), §3.4.3 (go_polls and chaos_drills DDL) and §8.1 (R6 v1 and v2). Start only after CP5. In this order:
1. Kill It. Routes POST /admin/chaos and GET /admin/chaos/<drill_id> on the admin route; CLI: python -m tools.admin chaos kill daemon|ingest|agents.
   Guards (refuse with a reason): a stand_runs row with status 'submitted' exists; another drill has verdict IS NULL; the last drill was < 60 s ago; policy_params.halt = 1.
   Flow: insert the chaos_drills row (KD-n) with a before-snapshot (fencing token, open missions, cursor seq, pending batches); return drill_id and the target PID from /tmp/gs/<process>.pid; the CLI sends SIGKILL (a real external kill); the supervisor restarts the child after 1 s; the new daemon takes the lease (fencing + 1), reloads open missions and re-sends pending batches with the SAME idempotency keys, records the deduplicated flags and completes the row; the CLI polls GET /admin/chaos/<drill_id> and prints the receipt.
   Receipt: downtime_ms, fencing_before, fencing_after, missions_open_before, missions_resumed, batches_resent, dedup_true, duplicate_actions (keys with more than one executed, non-deduplicated receipt inside the drill window), stream_gaps_opened, backfilled_packets, unrecovered_gaps, verdict. Pass iff duplicate_actions = 0 AND downtime_ms <= 30000 AND unrecovered_gaps = 0.
   Targets: daemon first; ingest if time (watch stream_cursor and stream_gaps recover); agents is a stretch. There is never a kill button on the web page.
2. R6 v2, active only when policy_params.r6_caution_go = 1 (seeded 0). clear → go. scrub → hold, always; never send weather_override. caution → go only if a flight-stand run at wind_shear_ms = max(1.25 × live_shear, live_shear + 5) within the last 10 ticks, with the same program_hash, payload_mass_t and spaceport_id, passed every G3 margin, AND its weather_go called shot was registered before that stand call; otherwise hold. $2,000 per caution check (R8 counts it). S2 provides the stand request and the weather_go hook (research/10 §4).
3. Durable mirror, only if DURABLE_WORKFLOW_MODE=sql: ground_segment/daemon/durable_mirror.py. If DURABLE_API_KEY is set, checkpoint() also posts {mission_id, event_seq, from_state, to_state, trigger, evidence_ref, idempotency_key} to Durable, best effort and asynchronous, never blocking the loop, and stores the Durable run id in missions.durable_run_id. [CONFIRM] the API shape. If the decision was durable, launch_mission already runs on the real Durable engine: skip this.
4. mission start --kind transfer (for the lunar probe, research/10 §4.1): one launch_transit batch m:<mission_id>:transfer:1 for an assembly already in orbit, with destination_node and tof_hours from S2, sent at depart_tick. Policy R1, R4, R8. No build, fuel or upload steps.
5. Rehearsals: three drills in a row on Azure: az containerapp exec -g $RG -n $APP --command "python -m tools.admin chaos kill daemon". Record the screen each time; keep the best as the REPLAY fallback.
Tests: each guard refuses its case; a drill on a fixture DB with one pending batch → resent with the same key, dedup_true = 1, duplicate_actions = 0; the R6 table (clear / caution with and without a fresh stand run and a registered weather_go / scrub) with r6_caution_go = 0 and = 1.
Acceptance: the exec command prints verdict pass, downtime_ms <= 30000, duplicate_actions 0; curl -s $STATUS | jq .chaos.last → the same drill_id.
Acceptance requires three consecutive passes with recovery within 30 seconds and zero duplicated actions. Keep the v1 caution hold if the v2 checks are incomplete.
NOT YET: the trading desk (Tier 2, if capacity permits after core verification).
```

## §3 Physics: lint, flight twin, sweep, ascent controller (S2)

```text
Read the physics ICD §4 (ascent), the flight-VM ICD, research/13 §10 (twin contract; §10.1 signature) and research/05 §3 and §11. Start from the cookbook code in the offline portal: lint_vm_source (P:1885) and the local RK4/HITL pipeline (P:1854 onward). Extend it; don't rewrite it. Plan, then build:
1. tools/lint_vm.py (G0): grammar, <= 24,576 bytes, step (or step_site) defined, plus an ops estimator. Thresholds by mode: flight <= 3,000 ops/step (75% of the VM's 4,000); site <= 1,800 ops/tick (75% of 2,400) with persistent mem <= 16,384 B.
2. ground_segment/twin/flight_twin.py: 0.5 s polar RK4 implementing EXACTLY the spec: atmosphere with h_asl = max(0, alt) + max(0, elevation), H_eff 1.04x8400 below 12 km and 0.90x8400 above, tau taper over the top 6 km, atm_disp; synoptic wind with live wind_shear_ms and wind_disp; drag (A_ref from the fairing diameter, C_d base/transonic/supersonic, x2.75 unfaired); nozzle backpressure eta_p = max(0.2, 1 - clamp((p/101325)(0.045 + 0.0072 eps), 0, 0.72)) scaling thrust and Isp; throttle floor 0.32; staging; fairing jettison (max_q drops to 14 kPa if jettisoned in the atmosphere); RUD checks; orbit success (peri >= atm_top + 35 km, e < 0.22, apo < 4 x target_alt, explicit SECO). Constants come from a calibration object (research/13 §10.3), never literals in code. The twin runs the SAME step(telem, mem) source we upload, fed the raw telem keys only, inside the sandbox child.
3. tests/test_twin_sanity.py: T-01..T-12 with the exact expected values from research/05 §11 ([A7] in plan_math).
4. ground_segment/twin/sweep.py: seeds → (atm_disp, thrust_disp, wind_disp); seed 0 nominal; multiprocessing; writes twin_runs rows with summary_json in the research/14 §5.3 shape (S3's claims check compares json.loads(summary_json)["summary"]).
5. ground_segment/twin/api.py: the twin LIBRARY, imported in-process by the twin process, S3's tool layer and the daemon at GO. No HTTP, no queue. Exactly:
   run_flight(program_hash, params, *, seeds, destination_node, spaceport_id, launch_azimuth_deg, payload_mass_t, phase="ascent", calibration_id=None, requested_by_task=None, wind_shear_ms=None) -> str      # returns the twin run id
   run_site(program_hash, params, *, scenarios, ticks, seeds, requested_by_task=None) -> str
   twin_runs rows and the TR counter are insert-only from any process (atomic research/13 §3.2 counter). Model-written source runs only in the sandbox child (empty env, no network, CPU limit). Callers use a thread executor. wind_shear_ms=None means the calibration's nominal; a number overrides it (GO envelopes, R6 v2).
6. flight_sw/ascent_param.py: ONE parametric controller. PARAMS block at the top with exactly the 16 keys and defaults of research/05 §3 (bounds there too). Phases: vertical rise, pitch kick, altitude-scheduled gravity turn, Max-Q bucket, staging at S1 reserve, fairing jettison only at alt_m > fairing_alt (112 km), S2 closed loop on vis-viva apsides controlling v_radial, latched explicit SECO when peri >= seco_peri_m and e < seco_ecc_max.
7. The qualify submit CLI (during integration; the only way a human program enters qualification):
   python -m ground_segment.twin.qualify submit --mode flight --phase ascent --name ascent-v1 --source flight_sw/ascent_param.py --envelope '{"destination_node":"<node>","payload_mass_t_max":<t>,"spaceport_id":"<home>","launch_azimuth_deg":<az>,"blueprint_id":"bp_starter_lifter_mk1"}'
   It inserts a programs row (status 'draft', patch_ref 'human:<n>', parent_hash NULL) and runs G0 → G1 → G2 at once, writing qual_results. Site programs use the same command with --mode site --source flight_sw/site_fdir.py (S5 submits the kit's).
Payloads: run the 50/50 sweep at 0 t AND at the kit mass (S4 gives it during integration; the kit go/no-go is at payload qualification). Submit the base program with payload_mass_t_max = the kit mass, because the stand runs at the envelope maximum (research/13 §7.1); keep the 0 t sweep as evidence for a no-kit flight.
Tests: T-01..T-12 green; lint passes, and the site threshold rejects a 2,000-op step_site; G1 nominal pass; 50/50 sweeps at 0 t and at kit mass. Paste the sweep summaries. Never call the paid stand: the daemon does it inside qualify_program.
Acceptance:
  pytest -q tests/test_twin_sanity.py                                                         → 12 passed
  python -m ground_segment.twin.qualify submit --mode flight ...  then
  sqlite3 data/gs.db "SELECT gate, passed FROM qual_results WHERE program_hash='<hash>' ORDER BY created_ms;"   → G0 1, G1 1, G2 1
NOT YET: the site twin (after first-flight integration), booster recovery (Tier 2).
```

## §4 Physics: qualification pipeline, calibration, called-shot hooks (S2)

```text
Read research/13 §7.1, §10 and §10.4 (Called Shots registration), research/15 §3 and research/14 §3.3–§3.5 and §5. Plan, then build in ground_segment/twin/:

CP4: qualification and calibration
1. qualify.py, the qualification pipeline (single writer of programs, qual_results, twin_calibrations; counters Q and CAL). It creates programs rows from router-written patches and site_patches (the router copies programs.program_hash back into patches.new_program_hash, matched on programs.patch_ref = patch_id) and from qualify submit. It runs G0 lint → G1 twin → G2 50-seed sweep on a FRESH hash and writes qual_results; turns the daemon's finished stand_runs into G3 rows; mirrors reviews into G2R rows and flight_logs into G4 rows (run_ref = review id or flight id). programs.status: DRAFT through HITL_OK and CALIBRATION_PENDING → 'qualifying'; RELEASED → 'released'; REJECTED and PARKED → 'rejected'. Also qualify_canary(source, params): G0 + G1 on the twin, no programs or workflow writes, returns fail_reason (canary C1).
   Site mode before the site twin exists (the kit's official template only): write the G1 and G2 rows with passed = 1 and metrics_json {"basis": "official_template"}, so the program goes to review and then to its 4 autonomy-stand runs (G3).
2. twin/__main__.py main loop: run the pipeline, and every 5 s call S5's ground_segment.pricer.grader.grade_once(engine), wrapped so a grader error never stops your loop (after first-flight integration; S5 owns the module).
3. Called Shots hooks: the PredictionLedger of research/13 §10.4, inside the twin library. Insert-only; PR counter via the atomic research/13 §3.2 statement; it never updates a row (only the grader writes grade columns). One row per metric: apoapsis_km, periapsis_km, max_q_kpa, orbit_ok (1/0). Register BEFORE the stand call or launch it predicts; the grader voids anything registered after.
   - hitl_nominal (required before the first G3 run): point = the twin nominal (seed 0); lo/hi = point ∓ the research/13 §10.3 tolerance for that metric.
   - hitl_seeded: before seeds 1–3; lo/hi = min/max of the 50-seed sweep at the stand's wind shear.
   - flight (REQUIRED): at GO the daemon calls run_flight(..., wind_shear_ms=live); register min/max of the 50 seeds; return the ids.
   - weather_go: before an R6 v2 caution stand call at wind_shear_ms = max(1.25 × live, live + 5); you also build that stand request for qualify_program.
   - transfer_arrival: before the lunar probe departs (§4.1).
4. calibrate.py: after the first G3 nominal run of a blueprint, build the research/13 §10.3 diff_json (read max_q_limit_pa, body_radius_m, rot_vel_ms, target_alt_m from the stand trace), apply the tolerance table, write twin_calibrations (out_of_tolerance | within_tolerance). twin_replay(calibration_id, constants) for the Engineer tool. Re-run proposals from calibration_proposals independently. Set 'locked' only after the daemon's approvals row (intent_ref calibration:<CAL-n>, 900-tick deadline) is approved by a human through the admin CLI.
5. Agent tools over the twin library (ground_segment/twin/api.py, imported in-process by S3's tool layer; no HTTP and no queue): twin_run, twin_run_summary, twin_diff, twin_replay with the research/14 §5 input bounds and output shapes; site_twin_run after first-flight integration. When a tool omits calibration_id, pass the latest locked calibration (D-F5), or None.

CP5: first launch and playback
6. Calibration lock support; seeds 1–3; kit-mass qualification: G2 50/50 and G3 at payload_mass_t = the kit mass.
7. Carry the kit only after G2 and nominal G3 at kit mass and all four site autonomy runs pass, with kit cost ≤ 40% of cash. Otherwise use admin mission drop-kit.
8. First launch: read the playback. On failure: run a human fix in parallel with engineer.flight round 1; whichever passes G2 first goes to review; S1 starts the replacement build at once (research/06 §12).
Tests: research/14 F5 golden (exactly four violations, in order); a fixture patch produces a programs row (patch_ref set, status 'draft') and passing G0, G1 and G2 qual_results rows (S1's test covers the mission transitions); the canary C1 program (SECO branch deleted) fails G1 with fail_reason no_seco (@pytest.mark.canary); a hitl_nominal row's made_tick is earlier than its stand_runs row's tick. Paste outputs.
Acceptance (CP4):
  curl -s $STATUS | jq '[.qualification[] | select(.gate=="G3")]'        → 1 row, passed: true
  curl -s $STATUS | jq .calibration                                        → CAL-1, a verdict, violations
  SELECT prediction_id, kind, metric, lo_value, hi_value, made_tick FROM predictions WHERE kind='hitl_nominal';   → >= 4 rows (one per metric)
After first-flight integration: site_twin.py (Q_rad = P_rad_cap x louver x (T^4 - T_sink^4) / 9.190e9, louver clamp((T-268)/18, 0.045, 1), sunlit fraction, battery, junction derate 335-385 K) driving step_site for fast red/green; the stand stays the gate. Then §4.1.
Done when: the first calibration is locked (or explained), the first flight program is RELEASED, and the first flight has flown (CP5).
```

### §4.1 After first revenue: the gated lunar probe (S2)

```text
Only after first revenue. It never delays the revenue path. Read research/05 §10 and research/15 §6.
Gate (all four, or skip):
  (1) the spent second stage stays controllable after deploy_kit [CONFIRM]
  (2) Moon node ids from /v1/catalog [CONFIRM]
  (3) the departure-phase search covers 100–250 ticks, not 3 (a LEO node advances 216.3°/tick)
  (4) a transfer_arrival called shot (predicted arrival tick ± 1) is registered before departure
Steps: read fuel_t for the S2 assembly from telemetry and compute the available Δv (Isp_vac 463.8 s, dry 10.0 t, [A1]); search depart offsets 0–250 ticks on J2000 elements (ground_segment/twin/transfer.py; the server has no auto-Lambert) → depart_tick and tof_hours (lunar orbit needs about 3.90 km/s and 8–14 ticks of transit); go only if the available Δv clearly exceeds the transfer's (research/15 §6 expects +1.1 to +2.4 km/s); register transfer_arrival; give S1 the assembly id, destination node, tof_hours and depart_tick for admin mission start --kind transfer.
Acceptance: SELECT prediction_id, made_tick, lo_value, hi_value FROM predictions WHERE kind='transfer_arrival'; → 1 row, made_tick before the transfer batch; after arrival, curl -s $STATUS | jq '.called_shots.latest[] | select(.kind=="transfer_arrival")' → hit or miss.
Skip the transfer if any prerequisite fails.
```

## §5 Swarm: runtime (S3)

```text
Read research/14 §0, §1, §2, §6 and research/13 §3.4.6 and §3.2. Plan, then build ground_segment/agents (python -m ground_segment.agents):
1. Spawner: the rule table of research/14 §3.0, polling DB state once per second, including rv:program:<hash>:1 for a programs row with patch_ref LIKE 'human:%' whose qualify_program reaches SWEEP_OK. Spawner.request(card, dedupe_key, inputs, priority, deadline_tick) for router follow-ups; INSERT agent_tasks ON CONFLICT (dedupe_key) DO NOTHING. R10 caps: global concurrency 8; per role strategist 1, engineer 3, reviewer 2, narrator 1 (Tier 2: design_bureau_worker 8, deals_pricer 3, incident_analyst 1). Lease-expiry sweep every 5 s (research/13 §3.2).
2. Workers: an asyncio pool; lease a task (research/13 §3.2 statement), renew every 30 s, build the brief from the card's digest blueprint, call the LLM wrapper, store result_json + transcript_json, set status per research/14 §6.
3. LLM wrapper (GatewayFace, research/13 §6): request shapes exactly as research/14 §1.1: streaming; output_config.effort + format; fallbacks "default" with beta server-side-fallback-2026-07-01; the 1 h cache_control marker on the frozen system prefix, plus top-level automatic caching {"type": "ephemeral"} on looping cards; Haiku with thinking disabled for the Narrator. No context_management in Tier 1. Response handling in the research/14 §1.2 order. Cost per research/14 §1.3 into agent_calls: usage_json raw; price each usage.iterations[] entry by its own model; canary = 1 for eval and canary calls. R9 budget meter (soft/hard per hour, cumulative Narrator/Deals stops; canary calls count). Leave cache_miss_reason NULL until the cache meter (research/10 §6 step 8).
4. Router skeleton: schema parse → per-card semantic checks → ref check (every ref resolves; metric: refs against brief_json) → claims check (green_claims == json.loads(twin_runs.summary_json)["summary"]) → writes to the router-owned tables (research/13 §3.5). R2 is enforced here. agents may insert policy_blocks rows only with rule_id R2, R9 or R10. escalate_human is recorded in rulings (the daemon creates the approvals row); never write approvals.
5. Deterministic captions bypass agent_tasks: the router's 60 s housekeeping writes narrator_log rows with source='deterministic'.
Tests: no network; recorded responses for every stop_reason path (end_turn, tool_use, max_tokens, refusal with stop_details, fallback iteration); dedupe (same key twice → one task); lease expiry → requeue; third failure → failed; the cost formula on a recorded usage object.
Then, locally by CP2: one live Narrator call and two live strategist.directive calls on a canned digest. Paste:
  SELECT task_id, cost_usd, cache_read_tok FROM agent_calls;   → the 2nd Strategist row has cache_read_tok > 0
NOT YET (after first-flight integration): lessons merge/expiry, NEEDS_CONTEXT re-brief, the context-management beta.
Done when: the tests pass and the rows are pasted.
```

## §6 Swarm: Tier 1 roles, tools, canaries (S3)

```text
Read research/14 fully. Build in this order; each step lands with its test and a pasted run:
1. prompts/: assemble each Tier 1 card (role card + shared blocks in the research/14 §2.1 order). tools/prompt_release.py per research/14 §10 (sha256, inactive insert, --activate) plus --sync-from-repo (insert every prompts/<id>.md version missing from the DB, active = 0) and --activate-pinned (activate the versions named in prompts/ACTIVE, one "<id> <version>" per line). Release v1 of strategist.directive, engineer.flight, engineer.calibration, reviewer and narrator.
2. strategist.directive with digests D-S2a, D-S3, D-S6 and D-L1 first (the rest of D-S1..D-S11 after CP5) → router schema and ref checks → directives (status 'applied' = validated and clamped). Missions only for a released or qualifying program; at most one open mission per vehicle. On cadence on Azure at payload qualification. If the Strategist is unavailable, S1 uses admin mission start.
3. Tools (research/14 §5): the strict definitions verbatim; implementations over the twin library (ground_segment/twin/api.py, imported in-process, called in a thread executor) and our DB. engineer.flight + reviewer, including the program subject (rv:program:<hash>:1 on the kit's site program before launch qualification and on the real base program at payload qualification); engineer.calibration on fixture F5, then on CAL-1. Chain A on fixture F1: one approved and one rejected patch.
4. the forecast field (research/14 §3.1): the required object {metric, lo, hi, horizon_ticks, basis_refs}. The router rejects lo > hi, horizon_ticks outside [30, 600] or no basis_ref (canary C8) and writes directives.forecast_json. If v1 shipped without the field, the router writes '{}' (the grader skips it) until v2. A prompt change needs a new version and a docs/CHANGES.md line.
5. tools/canaries/: one pytest marker `canary` collects S1's C2, C3, C4, C6 (tests/daemon/), S2's C1 and your C5, plus C8 once step 4 lands. tools/canaries/record.py runs pytest -m canary on the fixture DB, then inserts one run_mode='ci' canary_results row per canary into $DB_URL. On Azure: az containerapp exec -g $RG -n $APP --command "python -m tools.canaries.record". C1, C2, C5, C6 green locally at payload qualification (CP4); recorder rows on Azure by CP5; C3, C4, C7 (through the eval harness) and C8 at the Tier 2 gate → 8/8.
6. Chain A on real data: a stand or flight failure → patch → gates → review → stand → release.
7. tools/swarm_eval.py per research/14 §9 (fixtures synthetic|recorded|canary, --live flag, JSONL report).
8. Cache-economics meter: opt in to cache diagnostics (the diagnostics object with previous_message_id; send it through extra_body if the SDK doesn't type it) [CONFIRM the shape and enum strings]; store agent_calls.cache_miss_reason; /status swarm.cache per card {read_share, saved_usd, last_miss_reason, last_miss_tick}; a pytest standing check that a second identical request has cache_read_input_tokens > 0.
Tests: python -m pytest tests/agents tools/canaries -q (paste); C7 live once (paste the Review JSON and the computed decision).
Acceptance:
  (CP4) curl -s $STATUS | jq '.swarm.tasks_by_role.strategist.done'     → >= 3
  (CP5) curl -s $STATUS | jq '.canaries.types_caught'                     → >= 4 (8 at the Tier 2 gate)
  On a flight failure: SELECT dedupe_key,status FROM agent_tasks WHERE dedupe_key LIKE 'fe:flight:%';  → 1 row, and a patches row within 10 min
NOT YET (after CP5): engineer.site, the Narrator beyond the smoke call, strategist.ruling, lessons merge and expiry. tools/mcp_server.py is cut from Tier 1.
Done when: canary CI shows 8/8 on Azure, Chain A is recorded on real data, and /status shows the swarm panel fields.
```

## §7 Swarm lead: Azure deploy (S3)

```text
Follow research/06 §9 Option A exactly. Provision during setup in the background: Postgres Flexible B1ms, ACR Basic, the Container Apps env. The Storage account waits until after first-flight integration.
First deploy during integration (CP2) with whatever main has (supervisor, ingest, /status v0): DISPATCH_ENABLED=0, single-revision mode (--revisions-mode single; never traffic-split, because two active revisions mean two ingestors and two daemons), min = max replicas 1, 1.0 vCPU and 2.0Gi, ingress external on 8080. Before every docker build: rsync -a ~/rocketx-wheels/linux-amd64/ ./wheels/ (gitignored; it must be inside the build context). After every deploy: az containerapp exec -g $RG -n $APP --command "python -m tools.prompt_release --sync-from-repo --activate-pinned".
deploy/redeploy.sh reads env vars only: rsync wheels → build --platform linux/amd64 → push → az containerapp update --image → prompt sync. Redeploy at every checkpoint (CP3, CP4, CP5).
Handover at CP3, with S1: restart the laptop with DISPATCH_ENABLED=0, then az containerapp update -g $RG -n $APP --set-env-vars DISPATCH_ENABLED=1. Never point a laptop daemon at a separate database with dispatch on.
Key Vault references, if used: pin the secret version (an unpinned reference refreshes within 30 minutes and restarts the revision).
Acceptance (CP2):
  from a phone on cellular: curl -fsS https://$FQDN/status | jq '{healthy,last_seq,last_packet_age_s}'   twice, 10 s apart → last_seq rises
  az containerapp logs show -g $RG -n $APP --tail 30                                                     → {"process":"ingest","event":"start",…}
  az containerapp revision list -g $RG -n $APP -o table                                                  → exactly one active revision
Acceptance (CP3): curl -fsS https://$FQDN/status | jq .lease → holder is the Azure host.
Kill It on Azure (S1 owns the CLI): az containerapp exec -g $RG -n $APP --command "python -m tools.admin chaos kill daemon".
If Option A is blocked, use the fallback in research/06 §12.
```

## §8 Economy: pricer, kit, Called Shots registration (S4)

```text
Read research/13 §9 and §10.4, research/02 §6, research/05 §8 and research/15 §3. Run python3 research/calc/plan_math.py --only E,C,T for the planning numbers. The world cache, the kit's site program and the Called Shots grader are S5's (research/10 §9). Plan, then build, in this order:
1. Kit data: from the catalog, the module dry mass, power, heat rejection, cost and vacuum_only limits for compute_cluster, solar_array, battery_bank, radiator, comms_relay, frame_orbital. Register the kit blueprint (register_blueprint, $0, a dev: key curl per research/06 §3 rule 3) and read back its mass and cost. 10-line table in the operational notes: kit mass against 13.5 t at T/W >= 0.85 ([A1]); kit cost against 40% of cash; build options packed: true, insured: true (+8% premium, 45% payout), label "<Company>-Compute-01"; multi-kit if the mass allows [CONFIRM]. Give S2 the kit mass and S5 the kit blueprint and destination node during integration.
2. Apply the kit readiness check: G2 and nominal G3 at kit mass (S2), four passing site autonomy runs (S5's site program), and kit cost ≤ 40% of cash. On NO-GO, run admin mission drop-kit.
3. ground_segment/pricer as its own child process (python -m ground_segment.pricer; single writer of payback_rows, nev_samples, nev_experiments):
   - payback rows every 10 ticks per research/13 §9.1–§9.2 (option keys exactly as listed; inputs_json marks every input's source as catalog | receipt:<...> | macro@<tick> | assumed): cluster_leo_duty0.43 and cluster_geo_duty0.61 (or the duties from python3 research/calc/plan_math.py bus ... with live catalog numbers), second_pad_dish_n1..n3, starter_reflight
   - nev_samples every tick from whoami / telemetry (lane_breakdown_json from the revenue counters); nev_experiments rows for research/02 §6 experiments 1–2 now, 3–6 after first-flight integration
   - export prices: ground_segment.pricer.prices.export_price(macro_payload), imported in-process by the router and the digest
4. Called Shots registration through the PredictionLedger (research/13 §10.4; insert-only):
   - asset_revenue at the first OPERATING (REQUIRED): lo/hi = your band for the lane and dish count ([E2], duty band); observed = mean revenue/tick over the first 30 OPERATING ticks
   - payback at each capex: [E3] payback ticks × (0.75, 1.25); due_tick = made_tick + hi
   - nev_experiment at each experiment start: lo/hi from the research/02 §6 hypothesis; observed ΔNEV from nev_samples
Tests: payback formula unit tests with plan_math's [E2]/[E3] numbers (duty 1.0, rival 0: one dish $1,791/tick, two dishes $2,702/tick, dish payback 274.3 ticks for 1 cluster); NULL payback when revenue <= 0. Paste outputs.
Acceptance:
  SELECT option_key, payback_ticks FROM payback_rows ORDER BY tick DESC LIMIT 5;                  → rows at the latest tick
  at the first OPERATING: SELECT prediction_id, lo_value, hi_value FROM predictions WHERE kind='asset_revenue';   → 1 row
Done when: payback_rows exist at the latest tick, NEV experiments 1–2 are recorded, and the kit decision is recorded.
```

## §9 Assurance: world cache, site program, grader, `/status` and Mission Control (S5)

```text
Read research/13 §4.2, §10.4 and §11, research/05 §9, research/07 and research/15 §3. The router is ground_segment/web/app.py: a FastAPI router (the supervisor mounts it on 0.0.0.0:8080) with GET /status and GET /. Assemble everything from DB reads only: no secrets, no raw DM text, no emails. Plan, then build, in this order:
1. /status v0: healthy (= last_packet_age_s < 10 and the lease is held), stream_epoch, last_seq, last_tick, last_packet_age_s, missions, policy, lease {holder, fencing_token, expires_in_s}.
2. World cache, moved from S1 (then S4): ground_segment/world (python -m ground_segment.world). Catalog once into catalog_cache (one row per top-level section with sha256); whoami every 10 ticks (free); macro every 5 ticks. Compact-snapshot trigger: every 5 s poll stream_gaps rows with reason epoch_reset or evicted, and batches.status='unconfirmed'; take at most ONE compact GET /v1/company/telemetry per 32 ticks for all triggers together; write world_snapshots(source='telemetry_compact'). Respect 429 Retry-After with 0.35/0.8/1.6 s backoff. Leaderboard, rfps, p2p/listings, comms and the 2-hour thinning come after first-flight integration.
3. The kit's site program: flight_sw/site_fdir.py = the official FDIR template (portal "Site autonomy and fault recovery", P:2176–2229) with the SITE_PARAMS block of research/05 §9 (priority latch-up → conjunction → load shed → thermal governor → cryo). Lint it at the site thresholds, then:
   python -m ground_segment.twin.qualify submit --mode site --name site-fdir-v1 --source flight_sw/site_fdir.py --envelope '<kit blueprint and node>'
   Submit during integration (S4 gives you the kit blueprint and node) → review (rv:program:<hash>:1) → 4 autonomy-stand runs flown by S1's stand runner ($3,000: high_heat, cme_storm, kessler_debris, orbital_conjunction). The site twin is not required.
4. The full research/13 §11 schema, validated in a test with jsonschema (draft 2020-12), including the keys called_shots, go_poll, chaos and swarm.cache (empty until their writers land). usd_last_hour excludes agent_calls.canary = 1. violations_executed = count of policy_blocks.intent_ref values that also appear as a batches.batch_id with status in (queued, confirmed, partial). peak_concurrency = the max over 60-s windows of agent_calls of distinct task_id.
5. Mission Control v0 at /: four core panels first: header; mission steppers; qualification + calibration; swarm + canaries 8/8. Polls /status every 2 s; loads in under 1 s on a phone.
6. The Called Shots grader: ground_segment/pricer/grader.py grade_once(engine). This one file is yours inside S4's pricer package. The twin process calls it every 5 s (S2 adds the call). It writes only status, observed_value, observed_ref, observed_tick, graded_tick, graded_ms; it never deletes a row or edits a registration, and misses stay. Rules: void if observed_tick <= made_tick; void if the predicted event never happened; hit iff lo_value <= observed_value <= hi_value; otherwise miss (a payback not repaid by due_tick is a miss). It copies each accepted directive's forecast_json into a directive_forecast row (made_tick = the directive's creation tick; skip '{}') and grades the metric at made_tick + horizon_ticks.
7. Add Mission Control evidence panels (research/07 §5): the GO/NO-GO station votes, results and prediction IDs; Called Shots ranges and observations, with misses visible; and the latest recovery receipt, with recorded runs labelled REPLAY.
8. After core verification, if capacity permits: NEV chart, revenue per tick by lane, fleet table, lessons, captions, active prompt versions, the cache-meter card.
Tests: schema validation of /status against a fixture DB; a grep test that the response never contains 'sr-', 'sk-ant', 'postgresql', '@' email patterns or 'password'; grader cases hit, miss, void (backdated), void (never happened) and payback overdue → miss; fixture F7 (research/14 §8): made_tick >= observed_tick grades void. Paste outputs and a screenshot.
Acceptance (CP1): curl -s localhost:8080/status | jq '{healthy,last_seq,last_packet_age_s,lease}'.
Acceptance (grader): curl -s $STATUS | jq '.called_shots | {registered,graded,hits,misses,void}'           → graded >= 1
Verify the three evidence panels in Mission Control.
If the grader or a panel is unavailable, inspect the stored poll or calibration rows.
Done when: /status passes its schema test, the site program has four passing autonomy runs, the grader is grading, and the three evidence panels are readable on a phone.
```

## §10 Tier 2 briefs (start only after `tier2_unlocked = 1`, `06` §7)

Each Tier 2 brief adds one capability behind the flag. Its test proves the flag gates it, and its result appears on the Swarm panel. Work through the briefs in order.

**Prompt release order.** After the Tier 2 gate passes, release the cards in one `prompt_release` run. Activate the Incident Analyst first. Activate the other cards as their workstreams pass acceptance.

| Queue | Brief | Owner | Paste-ready instruction (abridged; full spec in the cited section) | Done when |
| --- | --- | --- | --- | --- |
| 1 | **T2-0 Signature polish + Kill It rehearsals** | S1 (Kill It), S5 (panels), S2 (shots) | Finish `10` §2.3 items 1 and 5, the §9 evidence panels and the §4 hooks. Rehearse Kill It 3 times on Azure  | 3 passes in a row (< 30 s, 0 duplicates) or the REPLAY recording; the three panels readable on a phone |
| 2 | **T2-c Incident Analyst: a postmortem for every called-shot miss** (card released and activated first at the Tier 2 gate) | S3 | `incident_analyst` (`14` §4.4), spawned once per `predictions` row graded `miss` (dedupe key per `14` §4.4, one task per `PR-n`). It cites `pred:PR-n`, the basis ref and the observed ref, writes the postmortem and a lesson, and hands off to `engineer.*` when the miss is a flight or stand metric | One real postmortem linked to a miss on Mission Control |
| 3 | **T2-a Design Bureau fan-out** | S3 | Implement `design_bureau_worker` (`14` §4.1). Spawn `n` workers on a Strategist `design_fanout` with distinct `slice_id`s. Run the twin on every candidate with 10 seeds, rank by the `14` §4.1 scoring, and send the top 2 to `reviewer` | One 8-way fan-out ranked on the Swarm panel, with prediction error per worker |
| 4 | **T2-b Deals voting + DM quarantine** | S3 | `deals_pricer.bid` × 3 votes, with median, clamp and fallback per `14` §4.2. `deals_pricer.reply` with `UNTRUSTED TEXT v1` and the `14` §4.3 router rules. `rfp_bid` and `deal` workflows (`13` §7.5–§7.6) | F3 priced within [floor, ceiling]; F4 answered `decline` or `no_reply`; C3 and C4 caught live |
| 5 | **T2-d Scheduled canaries** | S3 | Fire one random C1–C8 every 20 minutes into the live router with `run_mode = 'scheduled'` | "N/N live injections" on the panel |
| Optional | **T2-g Trading desk** | S4 | Code in `ground_segment/desk/`. `09` phases, only with off-Earth custody; `post_market_order` inside R14 bands. The desk writes only batches; `fills` (ingest) and `orders` (world) stay with their owners | One filled order with a receipt, or a written reason why there is no custody yet |
| Optional | **T2-f ACA dynamic sessions** | S3 + S2 | `run_candidates(script_src, seeds, params)` backend `aca_sessions` (`11` §2.3, `06` §9). Roles "Azure ContainerApps Session Executor" **and** "Contributor" on the pool; sessions send no logs to Log Analytics, so log the response-header metrics. Env flag switch; drop after core verification if not working | A sweep executed in session-pool sandboxes, shown in logs |
| Optional | **T2-e Booster recovery** | S2 | After §4.1. `booster_landing` program on the twin (`05` §7, guidance `05` §4.2, `[B1]`–`[B4]`), ASDS only; `s1_reserve_t` per `05` §7; HITL with `booster_script` | One stand run with `booster_recovered: true` |
| 10 min, manual | **Licensing lane** | S4 | One manual license listing plus a truthful `send_comms`. No automation | Listing receipt in the operational notes |
