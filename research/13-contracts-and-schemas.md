# 13 · Contracts and schemas

This specification defines the shared names, tables, payloads, interfaces, and state machines for the ground segment.

- **Tier tags.** Tier 1 is the initial system. Tier 2 waits for the [operational gate](06-execution-plan.md#7-the-tier-2-unlock-gate). The database schema supports both tiers.
- **Confirm tags.** `[CONFIRM]` marks behavior to validate against the relevant API. The verification checklist is in §13.

## 0. Who reads what

| Session (owner) | Must read before writing code | Owns |
| --- | --- | --- |
| S1 Infra | §1–§8, §11 | Ingestor, DB layer, daemon (lease, dispatcher, receipt correlation, stand runner, policy engine, workflows), admin route, GO poll (§7.2), Kill It (§2.1) |
| S2 Physics | §1, §3.4.5, §5.1 (stand runs), §7.1, §10 | Lint, flight twin and twin library, sweep, site twin, qualification pipeline, calibration, Called Shots hooks for stand, flight and transfer kinds (§10.4) |
| S3 Swarm + Azure | §1, §2, §3.4.6, §6, §8, `14` | Spawner, workers, router, LLM wrapper, prompts, deploy, cache meter (`agent_calls.cache_miss_reason`) |
| S4 Economy + markets | §1, §3.4.4, §9, §10.4 | Pricer process, payback table, NEV attribution, kit selection, trading desk (Tier 2) |
| S5 Mission Control + assurance | §1, §3.4.4, §4.2, §10.4, §11 | World cache, Called Shots grader (§10.4), `/status`, Mission Control, the kit's site program |

## 1. Naming canon

One name per concept. The right column lists names that appeared in earlier drafts; don't use them.

| Concept | Canonical name | Not this |
| --- | --- | --- |
| Raw stream store | `stream_packets` (cookbook name) | `packets` |
| Flight records | `flight_logs` (cookbook name) | `flights` |
| Ingest cursor | `stream_cursor` | `cursor` |
| Agent explanation field | `justification`, ≤ 280 characters | `rationale`, `reasoning` |
| Lesson text | `lesson_text`, ≤ 200 characters | free notes |
| Workflows | `qualify_program`, `launch_mission`, `asset_care`, `capex` [Tier 1]; `rfp_bid`, `deal` [Tier 2] | `DeploySat` (now the `DEPLOYED`/`OPERATING` states of `launch_mission`), `DealNegotiation` |
| Agent roles (`agent_tasks.role`) | `strategist`, `engineer`, `reviewer`, `narrator` [Tier 1]; `design_bureau_worker`, `deals_pricer`, `incident_analyst` [Tier 2] | `flight_engineer` as a separate queue |
| Engineer modes (`agent_tasks.mode`) | `flight` (display name FlightEngineer; prompt cards `engineer.flight` and `engineer.calibration`), `site` (display name SiteOpsEngineer; prompt card `engineer.site`) | — |
| Prompt cards (`prompts.prompt_id`) | Tier 1: `strategist.directive`, `strategist.ruling`, `engineer.flight`, `engineer.calibration`, `engineer.site`, `reviewer`, `narrator`. Tier 2: `design_bureau_worker`, `deals_pricer.bid`, `deals_pricer.reply`, `incident_analyst`. That is 11 cards for 8 role types (`14` §0) | "one prompt per role" |
| Task kinds (`agent_tasks.kind`) | Tier 1: `directive`, `ruling`, `param_patch`, `calibration_diagnosis`, `site_patch`, `review`, `caption`. Tier 2: `candidate`, `bid_vote`, `deal_reply`, `postmortem` | — |
| Lanes (`payback_rows.lane`, Directive `lane_weights`) | `a_launch`, `b_compute`, `c_energy`, `d_shovels`, `e_rfp`, `f_desk`, `g_booster` (lanes A–G of `03`, lowercase) | `B_compute`, bare letters |
| Deterministic roles | `canary_injector` (Tier 1: CI suite; Tier 2: 20-min timer), `spawner`, `router` | — |
| Models | `claude-fable-5-2` (every LLM role but one); `claude-haiku-5-5` (Narrator only) | Narrator on Fable low |
| Gates | G0 lint, G1 twin nominal, G2 50-seed sweep, G2R Reviewer, G3 HITL, G4 live flight | — |
| Called Shots (signature 1, §10.4) | Table `predictions`, ids `PR-n`. Kinds: `hitl_nominal`, `hitl_seeded`, `weather_go`, `flight`, `asset_revenue`, `payback`, `nev_experiment`, `directive_forecast`, `transfer_arrival`. Metrics (unit): `apoapsis_km` (`km`), `periapsis_km` (`km`), `max_q_kpa` (`kpa`), `orbit_ok` (`bool`, 1/0), `revenue_per_tick_usd` (`usd_per_tick`), `payback_ticks` (`ticks`), `delta_nev_usd` (`usd`), `cash_usd` (`usd`), `nev_usd` (`usd`), `arrival_tick` (`tick`). Statuses: `open`, `hit`, `miss`, `void` | "predictions" or "bets" as the product name |
| GO/NO-GO (signature 3, §7.2) | Table `go_polls`, ids `GP-n`. Stations, in this fixed order: `lint` (G0), `twin` (G1), `sweep` (G2), `reviewer` (G2R), `stand` (G3), `calibration` (lock, §10.3), `weather` (R6), `policy` (R0–R16 on the launch batch), `budget` (spend caps). Votes and decisions: `go`, `no_go`, `hold` | "launch checklist" |
| Kill It (signature 2, §2.1) | Table `chaos_drills`, ids `KD-n`. CLI `python -m tools.admin chaos kill <daemon\|ingest\|agents>`. Verdicts `pass`, `fail`; the fallback recording is labelled **REPLAY** | "chaos monkey", "kill button" |

**Evidence references.** Every claim an agent makes cites refs in this grammar. The router's ref check (`12` §6) resolves each one against the DB.

| Prefix | Form | Resolves to |
| --- | --- | --- |
| `qual:` | `qual:Q-17` | `qual_results.qual_id` |
| `flight:` | `flight:flt-0089` | `flight_logs.flight_id` |
| `receipt:` | `receipt:<stream_epoch>:<seq>` | `receipts` primary key |
| `packet:` | `packet:<stream_epoch>:<seq>` | `stream_packets` primary key |
| `twin:` | `twin:TR-41` | `twin_runs.run_id` |
| `mission:` | `mission:LM-H-1-0` | `missions.mission_id` |
| `batch:` | `batch:m:LM-H-1-0:fuel:1` | `batches.batch_id` |
| `lesson:` | `lesson:L-4` | `lessons.lesson_id` |
| `metric:` | `metric:nev@812`, `metric:payback:cluster_leo_duty0.43` | a key in the digest the task was given; the router checks it against `agent_tasks.brief_json`, not the DB |

Regex for any ref, as used in the `14` schemas: `^(qual|flight|receipt|packet|twin|mission|batch|lesson|metric):[A-Za-z0-9_.:@-]+$`. The router also caps a ref at 96 characters. Lessons may cite only `qual:`, `flight:` and `receipt:` refs.

**Display refs** (Mission Control and the trace only): `pred:PR-n` → `predictions.prediction_id`, `poll:GP-n` → `go_polls.poll_id`, `drill:KD-n` → `chaos_drills.drill_id`. They are **not** accepted in agent output, so the agent regex above is unchanged.

**Ids.** Every id is app-generated text.
- Human-readable identifiers use a prefix and a counter (`Q-17`, `D-4`, `P-9`, `TR-41`, `CAL-1`, `QP-2`, `PR-33`, `GP-7`, `KD-3`; `R-n` is a review and `RU-n` a ruling), taken from `id_counters` (§3.4.3). Each counter row has one owning writer (§3.5).
- Launch and capex missions inherit the id of what started them, plus an index. That is either a directive (`LM-D-4-0`, `CX-D-4-0`) or a human request made through the admin CLI before the Strategist is live (`LM-H-1-0` for the first flight; counter `H`, owned by the daemon). A replayed directive or request can't start a mission twice, because the id is the primary key. Asset care is `AC-<assembly_id>`.
- Everything else uses `<prefix>-<13-digit epoch ms><8 hex>`, which sorts by time and needs no library.

**Units and time.** `tick` is the sim tick (BIGINT; 1 tick = 8.64 sim hours, 1 tick/s at 1×). Wall time is `*_ms` (UTC epoch milliseconds, BIGINT, supplied by the app). Money is `*_usd` (DOUBLE PRECISION). Mass is `*_t` (tonnes). Angles are `*_deg`. There are no `CURRENT_TIMESTAMP` defaults.

## 2. Processes, ownership and the token boundary [Tier 1]

One container (or VM) runs one supervisor and six child processes: `python -m ground_segment.{ingest,world,daemon,agents,twin,pricer}`. The supervisor starts each child with an explicit environment allowlist, writes its pidfile `/tmp/gs/<process>.pid`, and restarts it 1 s after any exit.

| Process | Gets `SPACERACE_API_TOKEN` | Gets `ANTHROPIC_API_KEY` | Gets `DB_URL` | Calls Space Race | Writes (single writer) |
| --- | --- | --- | --- | --- | --- |
| `ingest` | yes | no | yes | `ws-ticket`, WS stream, `GET /v1/company/stream`, `GET /v1/company/events` | §3.4.1 tables |
| `world` | yes | no | yes | read-only GETs: `whoami`, `telemetry` (quota-aware), `catalog`, `market/*`, `rfps`, `leaderboard`, `p2p/*` | §3.4.2 tables |
| `daemon` (dispatcher, workflows, policy engine, localhost admin route) | yes | no | yes | **the only process that calls mutating endpoints**: `POST /v1/company/actions` and both test stands | §3.4.3 tables |
| `agents` (spawner, workers, router, LLM wrapper) | **no** | yes | yes | never | §3.4.6 tables |
| `twin` (lint, flight twin, sweep, site twin, qualification pipeline, Called Shots grader) | no | no | yes | never | §3.4.5 tables; grading columns of `predictions` (§10.4) |
| `pricer` (pricer, payback calculator, NEV attribution) | no | no | yes | never | §3.4.4 tables except `predictions` (it registers its kinds through the ledger, §10.4) |
| twin library `ground_segment/twin/api.py` (imported in-process by `twin`, by the `agents` tool layer and by the daemon's GO poll) | — | — | caller's | never | `twin_runs` and `predictions` inserts, from whichever process calls it (§3.5) |
| twin library → sandbox child (runs model-written `step` / `step_site`) | no | no | **no** (empty env) | never | nothing; returns results on stdout |
| supervisor (serves `/status` on `0.0.0.0:8080` via S5's FastAPI router, §11) | no | no | yes (read-only role on Postgres) | never | nothing |

**PROCESS_ENV_ALLOWLIST** (exact). Every child also gets `PATH`, `HOME`, `PYTHONUNBUFFERED=1` and `TZ=UTC`.

| Process | Variables |
| --- | --- |
| `ingest` | `SPACERACE_API_URL`, `SPACERACE_API_TOKEN`, `DB_URL`, `AZURE_STORAGE_CONNECTION_STRING` |
| `world` | `SPACERACE_API_URL`, `SPACERACE_API_TOKEN`, `DB_URL` |
| `daemon` | `SPACERACE_API_URL`, `SPACERACE_API_TOKEN`, `DB_URL`, `ADMIN_LISTEN`, `DISPATCH_ENABLED`, `DURABLE_WORKFLOW_MODE`, `DURABLE_API_KEY`, `DURABLE_ENDPOINT`, `COMPANY_NAME` (kit labels, §7.2) |
| `agents` | `ANTHROPIC_API_KEY`, `DB_URL`, `COMPANY_NAME`, `DURABLE_GATEWAY_MODE`, `DURABLE_API_KEY`, `DURABLE_ENDPOINT` |
| `twin`, `pricer`, supervisor and web | `DB_URL` |
| twin sandbox child | none |

- **One live actor.** The dispatcher and the stand runner send HTTP only when `DISPATCH_ENABLED=1`. The default is 0: batches and stand runs are still written, with `status='blocked'` and a `policy_blocks` row `rule_id='R0-dry'`. Exactly one environment has `DISPATCH_ENABLED=1`: S1's laptop until the Azure handover (CP3), then only the Azure container.
- **Mutation boundary.** The `agents` process can't act on the sim even if a prompt injection succeeds, because it has no token. It writes intents (directives, patches, reviews). The daemon reads them, applies policy and acts.
- **Token holders.** The cookbook phrase "only the daemon holds the key" is tightened here to "only the daemon may *mutate*". The ingestor and world cache hold the same token for read-only calls. No other process holds it.
- **Sandboxing.** Model-written flight and site code runs only in a child subprocess of `twin`:
  - started with an empty environment, no network, `RLIMIT_CPU` 60 s and a 512 MB RAM limit (`RLIMIT_AS`)
  - fed the program source and seeds on stdin
  - returning JSON on stdout

  The Tier 2 option moves this child to ACA dynamic sessions (`11` §2.3) behind the same `run_candidates(script_src, seeds, params)` interface.
- **`/status`** is served by the supervisor from DB reads. It never returns a secret (§11).
- **Every outbound request** from `ingest`, `world` and `daemon` sends `Accept-Encoding: gzip` and `X-Spacerace-Source: daemon` (portal §1.1 attribution header).

### 2.1 Kill It drill protocol [Tier 1]

An operator terminates a live process from the local administrative interface. Recovery must resume persisted work and produce a receipt with zero duplicate actions. The daemon writes `chaos_drills` rows (§3.4.3, counter `KD`).

| Surface | Contract |
| --- | --- |
| CLI | `python -m tools.admin chaos kill <daemon\|ingest\|agents>`; on Azure inside the container through `az containerapp exec` |
| `POST /admin/chaos` | Daemon's localhost admin route (`ADMIN_LISTEN`, default `127.0.0.1:8081`). Body `{"target": "daemon"}`. Returns `{"drill_id": "KD-3", "pid": 4242}` or `{"refused_reason": "<reason>"}` |
| `GET /admin/chaos/{drill_id}` | Returns the `chaos_drills` row (the receipt). While the daemon restarts the connection is refused; the CLI polls every 0.5 s for up to 120 s |
| Supervisor | Pidfiles `/tmp/gs/<process>.pid`, rewritten at every start; restarts a child 1 s after it exits |

**Guards**, checked in this order. The first failure refuses the drill. A refused request still gets a row with `refused_reason` set, `verdict` NULL and `completed_ms = created_ms`; guards, counts and `/status` ignore refused rows.

| `refused_reason` | Refuse when |
| --- | --- |
| `stand_run_submitted` | a `stand_runs` row has `status = 'submitted'` (stand calls are not idempotent) |
| `drill_open` | another drill has `refused_reason IS NULL AND verdict IS NULL` |
| `cooldown` | the last non-refused drill was created less than 60 s ago |
| `halted` | `policy_params.halt = 1` |

**Steps.**
1. The CLI calls `POST /admin/chaos {target}`.
2. The daemon checks the guards; on a failure it returns `{refused_reason}`.
3. The daemon inserts the drill row with the before-snapshot: `fencing_before` (`lease.fencing_token`), `missions_open_before` (non-terminal missions), `cursor_seq_before` (`stream_cursor.last_seq`) and `pending_batches_before` (batches in `pending` or `sent`). It returns `drill_id` and the target's PID, read from `/tmp/gs/<target>.pid`.
4. The CLI sends **SIGKILL** to that PID: a real external kill, never a graceful exit.
5. The supervisor restarts the child after 1 s.
6. **Target `daemon`:** the new daemon takes the lease once the old one expires (≤ 5 s, §3.2), so `fencing_after = fencing_before + 1`. It reloads non-terminal missions (`missions_resumed`). It re-sends, with the **same** idempotency keys, every batch in `pending` or `sent` plus every `queued` batch with `sent_tick ≥ now − 5` (`batches_resent`). It records each response's `deduplicated` flag in `batches` (§5.1) and counts `dedup_true`. Then it fills `duplicate_actions` (query below), sets `resumed_ms` (lease held and the loop running), `downtime_ms = resumed_ms − created_ms`, `completed_ms` and `verdict`.
7. **Target `ingest`:** the daemon (still alive) watches `stream_cursor` pass `cursor_seq_before` and the new `stream_gaps` rows recover through backfill (§4.2). It then completes the row; `downtime_ms` is the first cursor advance after the kill minus `created_ms`.
8. The CLI polls `GET /admin/chaos/<drill_id>` and prints the receipt.

A drill still open 120 s after `created_ms` is closed with `verdict = 'fail'`, so a crash during completion can't block later drills. `agents` (stretch) gets its completion rule at the Tier 2 gate if attempted.

**Receipt fields** (all `chaos_drills` columns; every target fills every field, measured over the window `created_ms` → `completed_ms`):

| Field | Meaning |
| --- | --- |
| `downtime_ms` | Kill to recovery, as in steps 6–7 |
| `fencing_before`, `fencing_after` | Lease fencing token before the kill and after recovery |
| `missions_open_before`, `missions_resumed` | Non-terminal missions before; missions the new daemon reloaded |
| `batches_resent`, `dedup_true` | Batches re-POSTed with their stored key; responses with `deduplicated: true` |
| `duplicate_actions` | Query below; must be 0 |
| `stream_gaps_opened` | `stream_gaps` rows detected in the window |
| `backfilled_packets` | `stream_packets` with `source = 'http_backfill'` received in the window |
| `unrecovered_gaps` | Query below; missing seqs between `cursor_seq_before` and the cursor at completion |
| `verdict` | `pass` or `fail`, NULL until completed |

**Pass** iff all of: `duplicate_actions = 0`, `downtime_ms <= 30000` and `unrecovered_gaps = 0`.

**Access.** `/status` and Mission Control are read-only. The recovery drill uses the localhost admin route. Label recorded evidence **REPLAY**.

```sql
-- Kill It: duplicate_actions for one drill (pass needs 0). Part 1: a key the server queued more than once.
-- Part 2: a double-buy, i.e. one mission step (m: keys only; p: reflexes repeat by design) confirmed under two keys.
SELECT count(*) AS duplicate_actions FROM (
  SELECT batch_id AS dup_key FROM batches
  WHERE queued_sends > 1 AND canary = 0
    AND updated_ms BETWEEN :drill_created_ms AND :drill_completed_ms
  UNION ALL
  SELECT max(batch_id) AS dup_key FROM batches
  WHERE batch_id LIKE 'm:%' AND mission_id IS NOT NULL AND canary = 0 AND status = 'confirmed'
    AND updated_ms BETWEEN :drill_created_ms AND :drill_completed_ms
  GROUP BY mission_id, step
  HAVING count(*) > 1
) dups;

-- Kill It: unrecovered_gaps (seq is contiguous per company [CONFIRM])
SELECT CAST(:cursor_seq_after AS BIGINT) - CAST(:cursor_seq_before AS BIGINT) - count(*) AS unrecovered_gaps
FROM stream_packets
WHERE stream_epoch = :stream_epoch AND seq > :cursor_seq_before AND seq <= :cursor_seq_after;
```

## 3. Database contract [Tier 1]

### 3.1 Dialect rules (SQLite WAL locally and on the VM; Postgres on Azure option A)

Every statement in the build repo must run unchanged on both engines. These rules make that true.

| Rule | Do | Don't |
| --- | --- | --- |
| Driver layer | SQLAlchemy 2.x Core `text()` with `:name` binds | `?` placeholders, f-string SQL |
| Upsert | `INSERT … ON CONFLICT (cols) DO NOTHING` or `DO UPDATE SET c = excluded.c` | `INSERT OR IGNORE`, `INSERT OR REPLACE` (SQLite-only) |
| Keys | App-generated `TEXT` ids | `AUTOINCREMENT`, `SERIAL`, `IDENTITY` |
| Booleans | `INTEGER NOT NULL DEFAULT 0 CHECK (x IN (0,1))` | `BOOLEAN` |
| Floats | `DOUBLE PRECISION` | `REAL` (4 bytes on Postgres) |
| Integers | `BIGINT` for ticks, seqs, ms, tokens | `INTEGER` for anything that can pass 2³¹ |
| JSON | `TEXT` column named `*_json`, written with `json.dumps(obj, sort_keys=True, separators=(",", ":"))` | JSON operators in SQL (`->>`, `json_extract`) |
| Time | `tick BIGINT` and `*_ms BIGINT` from the app | `CURRENT_TIMESTAMP`, `now()` defaults |
| Returning rows | `RETURNING` (needs SQLite ≥ 3.35; check at bootstrap) | engine-specific `last_insert_rowid()` |
| Locking | Conditional `UPDATE … WHERE` plus a rowcount check (§3.2) | `SELECT … FOR UPDATE SKIP LOCKED` |
| Text search | `LIKE` on lowercased columns | `ILIKE`, `GROUP_CONCAT`, `STRING_AGG` |
| NULL ordering | `ORDER BY CASE WHEN x IS NULL THEN 1 ELSE 0 END, x` | Bare `ORDER BY x` on a nullable column (SQLite sorts NULLs first in ascending order; Postgres sorts them last) |
| JSON list membership | `applies_to_json LIKE '%"strategist"%'`; this works because the JSON is written with `sort_keys` and compact separators | `json_each`, `@>`, `?` |
| Latest row per group | `JOIN (SELECT k, max(tick) AS mt FROM t GROUP BY k) m ON t.k = m.k AND t.tick = m.mt` | `DISTINCT ON`, window functions (both engines have them, but keep queries in one style) |
| Booleans in conditions | `WHERE passed = 1` | `WHERE passed`, `IS TRUE` |
| Identifiers | `lower_snake_case`, unquoted, no reserved words (`order`, `user`, `limit`, `offset`, `window`, `check`) | quoted or mixed-case names |
| Foreign keys | None declared; integrity comes from single writers | `REFERENCES` (SQLite needs a pragma, and load order bites) |
| Views | None (`CREATE VIEW IF NOT EXISTS` is SQLite-only; `CREATE OR REPLACE VIEW` is Postgres-only) | views in the bootstrap DDL |

**Connection settings.**

- SQLite URL in the container: `sqlite:////data/gs.db` (4 slashes, absolute). Locally: `sqlite:///data/gs.db` (relative). In SQLAlchemy's `connect` event, run `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=5000` and `PRAGMA foreign_keys=OFF`. Nowhere else.
- Postgres URL: `postgresql+psycopg://<user>:<password>@<server>.postgres.database.azure.com:5432/gs?sslmode=require`. The password comes from the container secret, never from the repo.
- One engine per process. SQLite gets `pool_size=1` per writer process, which avoids `database is locked` storms.
- Bootstrap applies the DDL in §3.4 with `CREATE TABLE IF NOT EXISTS`, then checks `select sqlite_version()` ≥ 3.35 on SQLite.

### 3.2 Portable SQL patterns

These templates are the only locking and upsert forms the build uses.

```sql
-- Packet insert: idempotent across reconnects and HTTP backfill
INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json, received_ms, source)
VALUES (:stream_epoch, :seq, :tick, :kind, :payload_json, :received_ms, :source)
ON CONFLICT (stream_epoch, seq) DO NOTHING;

-- Cursor advance: monotonic within an epoch, reset allowed on a new epoch
INSERT INTO stream_cursor (id, stream_epoch, last_seq, last_tick, updated_ms)
VALUES (1, :stream_epoch, :last_seq, :last_tick, :now_ms)
ON CONFLICT (id) DO UPDATE SET
  stream_epoch = excluded.stream_epoch,
  last_seq = excluded.last_seq,
  last_tick = excluded.last_tick,
  updated_ms = excluded.updated_ms
WHERE excluded.stream_epoch <> stream_cursor.stream_epoch
   OR excluded.last_seq > stream_cursor.last_seq;

-- Process lease (daemon singleton): create once, then acquire or renew; rowcount 1 means we hold it
INSERT INTO lease (lease_name, holder, expires_ms, fencing_token)
VALUES (:lease_name, '', 0, 0)
ON CONFLICT (lease_name) DO NOTHING;

UPDATE lease
SET fencing_token = CASE WHEN holder = :holder THEN fencing_token ELSE fencing_token + 1 END,
    holder = :holder,
    expires_ms = :now_ms + :ttl_ms
WHERE lease_name = :lease_name
  AND (holder = :holder OR expires_ms < :now_ms);

-- Task lease (agent workers): the outer status check makes concurrent workers safe on Postgres
UPDATE agent_tasks
SET status = 'leased', lease_holder = :worker_id, lease_expires_ms = :now_ms + 120000, attempts = attempts + 1
WHERE task_id = (
    SELECT task_id FROM agent_tasks
    WHERE status = 'queued' AND role = :role
      AND (deadline_tick IS NULL OR deadline_tick >= :tick)
    ORDER BY priority, created_ms
    LIMIT 1)
  AND status = 'queued'
RETURNING task_id;

-- Task lease renewal (worker, every 30 s while a model call or tool is running)
UPDATE agent_tasks
SET lease_expires_ms = :now_ms + 120000
WHERE task_id = :task_id AND lease_holder = :worker_id AND status = 'leased';

-- Lease expiry sweep (run by the spawner every 5 s)
UPDATE agent_tasks
SET status = 'queued', lease_holder = NULL, lease_expires_ms = NULL
WHERE status = 'leased' AND lease_expires_ms < :now_ms AND attempts < 3;

UPDATE agent_tasks
SET status = 'failed', finished_ms = :now_ms
WHERE status = 'leased' AND lease_expires_ms < :now_ms AND attempts >= 3;

-- Counter for human-readable ids (each name has one owning writer)
UPDATE id_counters SET next_value = next_value + 1
WHERE counter_name = :counter_name
RETURNING next_value - 1;
```

**Daemon lease.** `ttl_ms = 5000`, renewed every 1 s; `holder = f"{hostname}:{pid}:{boot_ms}"`. A restarted daemon dispatches within 5 s, which the Kill It budget (§2.1) relies on.

### 3.3 Retention

- `stream_packets` keeps everything. Even the longest match scenario in `[E8]` (24,300 ticks, 6.75 hours at 1 tick/s) is at most a few hundred MB with one `telemetry_pulse` per tick. The ingestor also appends raw packets to hourly JSONL in Blob on Azure option A (`04` §3.1).
- `assembly_telemetry` keeps every tick for 2 hours, then one row per 10 ticks. The world cache does the thinning (it is not a second writer of new rows; thinning is a `DELETE` it owns by contract).
- `agent_calls` and `agent_tasks` keep everything; they are the eval fixture set (`14` §8).

### 3.4 DDL by owner

The validated DDL follows, one block per owning process. Comments carry the tier tag.

#### 3.4.1 Ingestor

```sql
-- [Tier 1] Ingest cursor (cookbook shape plus last_tick; one row)
CREATE TABLE IF NOT EXISTS stream_cursor (
  id            INTEGER PRIMARY KEY CHECK (id = 1),
  stream_epoch  BIGINT NOT NULL DEFAULT 0,
  last_seq      BIGINT NOT NULL DEFAULT 0,
  last_tick     BIGINT NOT NULL DEFAULT 0,
  updated_ms    BIGINT NOT NULL DEFAULT 0
);

-- [Tier 1] Every packet, raw, keyed by (stream_epoch, seq)
CREATE TABLE IF NOT EXISTS stream_packets (
  stream_epoch  BIGINT NOT NULL,
  seq           BIGINT NOT NULL,
  tick          BIGINT NOT NULL,
  kind          TEXT   NOT NULL,
  payload_json  TEXT   NOT NULL,
  received_ms   BIGINT NOT NULL,
  source        TEXT   NOT NULL CHECK (source IN ('ws', 'http_backfill', 'events_feed')),
  PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_stream_packets_kind_tick ON stream_packets (kind, tick);

-- [Tier 1] Epoch resets, evictions and lag events (the audit trail for "did we miss anything")
CREATE TABLE IF NOT EXISTS stream_gaps (
  gap_id        TEXT PRIMARY KEY,
  stream_epoch  BIGINT NOT NULL,
  after_seq     BIGINT NOT NULL,
  resumed_seq   BIGINT,
  reason        TEXT NOT NULL CHECK (reason IN ('epoch_reset', 'evicted', 'lagged', 'reconnect')),
  detail_json   TEXT NOT NULL,
  detected_ms   BIGINT NOT NULL
);

-- [Tier 1] One row per telemetry_pulse (company-level fields)
CREATE TABLE IF NOT EXISTS telemetry (
  stream_epoch                 BIGINT NOT NULL,
  tick                         BIGINT NOT NULL,
  seq                          BIGINT NOT NULL,
  cash_usd                     DOUBLE PRECISION NOT NULL,
  credit_debt_usd              DOUBLE PRECISION NOT NULL,
  beamed_power_revenue_usd     DOUBLE PRECISION,
  orbital_compute_revenue_usd  DOUBLE PRECISION,
  home_spaceport_id            TEXT,
  home_clearance               TEXT,
  home_wind_shear_ms           DOUBLE PRECISION,
  home_next_clear_eta_ticks    BIGINT,
  in_transit_count             BIGINT,
  command_queue_len            BIGINT,
  assemblies_count             BIGINT NOT NULL DEFAULT 0,
  payload_json                 TEXT NOT NULL,
  PRIMARY KEY (stream_epoch, tick)
);

-- [Tier 1] One row per assembly per pulse, normalized from the three link-tier shapes (§4.3)
CREATE TABLE IF NOT EXISTS assembly_telemetry (
  assembly_id     TEXT   NOT NULL,
  tick            BIGINT NOT NULL,
  stream_epoch    BIGINT NOT NULL,
  label           TEXT,
  blueprint_id    TEXT,
  node_id         TEXT,
  in_transit      INTEGER CHECK (in_transit IN (0, 1)),
  link_tier       TEXT NOT NULL CHECK (link_tier IN ('high_gain_pass', 'low_rate_beacon', 'occluded_blackout', 'unknown')),
  shape           TEXT NOT NULL CHECK (shape IN ('full', 'bucketed', 'blackout', 'unknown')),
  health          DOUBLE PRECISION,
  health_bucket   TEXT,
  alive           INTEGER CHECK (alive IN (0, 1)),
  battery_kwh     DOUBLE PRECISION,
  fuel_t          DOUBLE PRECISION,
  power_ratio     DOUBLE PRECISION,
  power_ok        INTEGER CHECK (power_ok IN (0, 1)),
  bus_temp_k      DOUBLE PRECISION,
  has_fault       INTEGER CHECK (has_fault IN (0, 1)),
  status          TEXT,
  next_pass_tick  BIGINT,
  payload_json    TEXT NOT NULL,
  PRIMARY KEY (assembly_id, tick)
);
CREATE INDEX IF NOT EXISTS idx_assembly_telemetry_tick ON assembly_telemetry (tick);

-- [Tier 1] action_receipt packets, raw fields only (the daemon correlates them, §5.3)
CREATE TABLE IF NOT EXISTS receipts (
  stream_epoch          BIGINT NOT NULL,
  seq                   BIGINT NOT NULL,
  tick                  BIGINT NOT NULL,
  ok                    INTEGER NOT NULL CHECK (ok IN (0, 1)),
  summary               TEXT NOT NULL,
  created_id            TEXT,
  command_id            TEXT,
  target_node           TEXT,
  queued_for_pass_tick  BIGINT,
  execute_tick          BIGINT,
  payload_json          TEXT NOT NULL,
  PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_receipts_tick ON receipts (tick);
CREATE INDEX IF NOT EXISTS idx_receipts_created_id ON receipts (created_id);

-- [Tier 1] command_queued packets (store-and-forward commands awaiting a pass)
CREATE TABLE IF NOT EXISTS queued_commands (
  command_id            TEXT PRIMARY KEY,
  target_node           TEXT,
  queued_tick           BIGINT,
  queued_for_pass_tick  BIGINT,
  execute_tick          BIGINT,
  first_seen_epoch      BIGINT NOT NULL,
  first_seen_seq        BIGINT NOT NULL,
  payload_json          TEXT NOT NULL
);

-- [Tier 1] flight_playback packets (cookbook columns plus the peaks the digests need)
CREATE TABLE IF NOT EXISTS flight_logs (
  flight_id               TEXT PRIMARY KEY,
  tick                    BIGINT NOT NULL,
  assembly_id             TEXT NOT NULL,
  phase                   TEXT NOT NULL,
  outcome                 TEXT NOT NULL,
  diagnostic              TEXT NOT NULL,
  body_id                 TEXT,
  from_node               TEXT,
  to_node                 TEXT,
  flight_time_s           DOUBLE PRECISION,
  achieved_apoapsis_m     DOUBLE PRECISION,
  achieved_periapsis_m    DOUBLE PRECISION,
  peak_q_pa               DOUBLE PRECISION,
  peak_g_load             DOUBLE PRECISION,
  peak_heat_wm2           DOUBLE PRECISION,
  delta_v_expended_ms     DOUBLE PRECISION,
  propellant_used_t       DOUBLE PRECISION,
  propellant_remaining_t  DOUBLE PRECISION,
  booster_recovered       INTEGER CHECK (booster_recovered IN (0, 1)),
  booster_touchdown_ms    DOUBLE PRECISION,
  booster_pad_error_m     DOUBLE PRECISION,
  payload_json            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_flight_logs_tick ON flight_logs (tick);

-- [Tier 2] recon_geoscan cells (cookbook columns plus co2_atm_available)
CREATE TABLE IF NOT EXISTS geoscan_cells (
  body_id            TEXT NOT NULL,
  lat_deg            DOUBLE PRECISION NOT NULL,
  lon_deg            DOUBLE PRECISION NOT NULL,
  scanned_tick       BIGINT NOT NULL,
  noise_sigma        DOUBLE PRECISION NOT NULL,
  grades_json        TEXT NOT NULL,
  terrain_slope_deg  DOUBLE PRECISION NOT NULL,
  boulder_hazard     DOUBLE PRECISION NOT NULL,
  horizon_sun_mask   DOUBLE PRECISION NOT NULL,
  co2_atm_available  INTEGER CHECK (co2_atm_available IN (0, 1)),
  PRIMARY KEY (body_id, lat_deg, lon_deg, scanned_tick)
);

-- [Tier 2] assay_discovery packets
CREATE TABLE IF NOT EXISTS assays (
  node_id                 TEXT NOT NULL,
  survey_level            BIGINT NOT NULL,
  tick                    BIGINT NOT NULL,
  direct_survey           INTEGER CHECK (direct_survey IN (0, 1)),
  revealed_deposits_json  TEXT NOT NULL,
  discovered_quirk        TEXT,
  PRIMARY KEY (node_id, survey_level)
);

-- [Tier 1] order_fill packets (Tier 1 only reads them for /status; the desk is Tier 2)
CREATE TABLE IF NOT EXISTS fills (
  fill_id       TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  node_id       TEXT NOT NULL,
  commodity     TEXT NOT NULL,
  buyer_id      TEXT NOT NULL,
  seller_id     TEXT NOT NULL,
  price_usd     DOUBLE PRECISION NOT NULL,
  quantity_t    DOUBLE PRECISION NOT NULL,
  our_side      TEXT NOT NULL CHECK (our_side IN ('buy', 'sell', 'none')),
  payload_json  TEXT NOT NULL
);

-- [Tier 1] event packets (RUD, thermal runaway, faults, awards, settlements)
CREATE TABLE IF NOT EXISTS events (
  stream_epoch  BIGINT NOT NULL,
  seq           BIGINT NOT NULL,
  tick          BIGINT NOT NULL,
  severity      TEXT NOT NULL,
  category      TEXT NOT NULL,
  message       TEXT NOT NULL,
  company_id    TEXT,
  payload_json  TEXT NOT NULL,
  PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_events_category_tick ON events (category, tick);

-- [Tier 2 consumer; ingested from Tier 1] dm_received packets, quarantined by default
CREATE TABLE IF NOT EXISTS dm_inbox (
  dm_id         TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  sender_id     TEXT NOT NULL,
  recipient_id  TEXT NOT NULL,
  topic         TEXT NOT NULL,
  body_text     TEXT NOT NULL,
  quarantined   INTEGER NOT NULL DEFAULT 1 CHECK (quarantined IN (0, 1)),
  payload_json  TEXT NOT NULL
);
```

#### 3.4.2 World cache

```sql
-- [Tier 1] Cold-recovery and quota-aware snapshots (whoami is free; telemetry is metered)
CREATE TABLE IF NOT EXISTS world_snapshots (
  snapshot_id   TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  source        TEXT NOT NULL CHECK (source IN ('whoami', 'telemetry_compact', 'telemetry_full', 'state', 'p2p_contracts')),
  cost_usd      DOUBLE PRECISION NOT NULL DEFAULT 0,
  payload_json  TEXT NOT NULL,
  fetched_ms    BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_world_snapshots_source_tick ON world_snapshots (source, tick);

-- [Tier 1] /v1/catalog cached once at boot, one row per top-level section
CREATE TABLE IF NOT EXISTS catalog_cache (
  section         TEXT PRIMARY KEY,
  content_sha256  TEXT NOT NULL,
  payload_json    TEXT NOT NULL,
  fetched_ms      BIGINT NOT NULL
);

-- [Tier 1] macro and leaderboard; [Tier 2] orderbook, rfps, p2p listings, comms
CREATE TABLE IF NOT EXISTS market_snapshots (
  snapshot_id   TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  source        TEXT NOT NULL CHECK (source IN ('macro', 'leaderboard', 'orderbook', 'rfps', 'p2p_listings', 'comms', 'event')),
  payload_json  TEXT NOT NULL,
  fetched_ms    BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_market_snapshots_source_tick ON market_snapshots (source, tick);

-- [Tier 2] Our resting P2P orders, refreshed from snapshots and fills
CREATE TABLE IF NOT EXISTS orders (
  order_id         TEXT PRIMARY KEY,
  node_id          TEXT NOT NULL,
  commodity        TEXT NOT NULL,
  side             TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
  limit_price_usd  DOUBLE PRECISION NOT NULL,
  quantity_t       DOUBLE PRECISION NOT NULL,
  remaining_t      DOUBLE PRECISION,
  status           TEXT NOT NULL,
  updated_tick     BIGINT NOT NULL,
  payload_json     TEXT NOT NULL
);

-- [Tier 2] Our bilateral P2P contracts (GET /v1/p2p/contracts)
CREATE TABLE IF NOT EXISTS contracts (
  contract_id      TEXT PRIMARY KEY,
  counterparty_id  TEXT NOT NULL,
  terms_json       TEXT NOT NULL,
  payment_usd      DOUBLE PRECISION,
  duration_ticks   BIGINT,
  status           TEXT NOT NULL,
  updated_tick     BIGINT NOT NULL,
  payload_json     TEXT NOT NULL
);

-- [Tier 2] Sealed-bid RFPs (GET /v1/rfps; rival bids stay sealed, my_bid is visible)
CREATE TABLE IF NOT EXISTS rfps (
  rfp_id             TEXT PRIMARY KEY,
  ceiling_usd        DOUBLE PRECISION NOT NULL,
  bid_deadline_tick  BIGINT NOT NULL,
  status             TEXT NOT NULL,
  bid_count          BIGINT,
  my_bid_usd         DOUBLE PRECISION,
  updated_tick       BIGINT NOT NULL,
  payload_json       TEXT NOT NULL
);
```

#### 3.4.3 Daemon (dispatcher, workflow executor, policy engine)

```sql
-- [Tier 1] Singleton lease so two replicas never both dispatch
CREATE TABLE IF NOT EXISTS lease (
  lease_name     TEXT PRIMARY KEY,
  holder         TEXT NOT NULL,
  expires_ms     BIGINT NOT NULL,
  fencing_token  BIGINT NOT NULL
);

-- [Tier 1] Counters for readable ids; each counter_name has one owning writer (see 3.5)
CREATE TABLE IF NOT EXISTS id_counters (
  counter_name  TEXT PRIMARY KEY,
  next_value    BIGINT NOT NULL
);

-- [Tier 1] One row per POST /v1/company/actions; batch_id is the idempotency_key.
-- deduplicated is sticky (set when any 200 says deduplicated: true; later status changes keep it);
-- queued_sends counts 200 responses with deduplicated: false (more than 1 is a duplicate, 2.1)
CREATE TABLE IF NOT EXISTS batches (
  batch_id        TEXT PRIMARY KEY,
  mission_id      TEXT,
  step            TEXT NOT NULL,
  attempt         INTEGER NOT NULL,
  fencing_token   BIGINT NOT NULL DEFAULT 0,
  deduplicated    INTEGER NOT NULL DEFAULT 0 CHECK (deduplicated IN (0, 1)),
  queued_sends    BIGINT NOT NULL DEFAULT 0,
  canary          INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  actions_json    TEXT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('pending', 'blocked', 'sent', 'queued', 'deduplicated', 'rejected', 'confirmed', 'partial', 'failed', 'unconfirmed')),
  sent_tick       BIGINT,
  http_status     INTEGER,
  queued_count    INTEGER,
  response_json   TEXT,
  confirmed_tick  BIGINT,
  created_ms      BIGINT NOT NULL,
  updated_ms      BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_batches_status ON batches (status);

-- [Tier 1] One row per action inside a batch, with its matched receipt (5.3)
CREATE TABLE IF NOT EXISTS batch_actions (
  batch_id               TEXT NOT NULL,
  action_index           INTEGER NOT NULL,
  kind                   TEXT NOT NULL,
  subject_id             TEXT,
  expect_created_prefix  TEXT,
  expect_summary_regex   TEXT,
  receipt_epoch          BIGINT,
  receipt_seq            BIGINT,
  receipt_ok             INTEGER CHECK (receipt_ok IN (0, 1)),
  created_id             TEXT,
  command_id             TEXT,
  matched_by             TEXT CHECK (matched_by IN ('created_id', 'command_id', 'summary', 'fifo', 'snapshot')),
  PRIMARY KEY (batch_id, action_index)
);

-- [Tier 1] Every paid test-stand call (the daemon is the only caller; 5.1). The qualification pipeline turns
-- finished rows into qual_results G3 rows and builds calibrations from them. Rows with an LM- mission_id are
-- R6 caution checks (7.2); their G3 rows get scenario = 'weather_go' and never gate qualify_program.
CREATE TABLE IF NOT EXISTS stand_runs (
  stand_run_id   TEXT PRIMARY KEY,
  kind           TEXT NOT NULL CHECK (kind IN ('flight', 'autonomy')),
  program_hash   TEXT NOT NULL,
  mission_id     TEXT NOT NULL,
  fencing_token  BIGINT NOT NULL DEFAULT 0,
  request_json   TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN ('submitted', 'done', 'not_run', 'transport_unknown')),
  http_status    INTEGER,
  response_json  TEXT,
  cost_usd       DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_tick   BIGINT NOT NULL,
  created_ms     BIGINT NOT NULL,
  updated_ms     BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stand_runs_created ON stand_runs (created_ms);

-- [Tier 1] Uploaded flight and site programs (gnc-* / edge-* ids from upload receipts)
CREATE TABLE IF NOT EXISTS program_uploads (
  program_hash   TEXT PRIMARY KEY,
  program_id     TEXT NOT NULL,
  upload_kind    TEXT NOT NULL CHECK (upload_kind IN ('flight', 'site')),
  phase          TEXT,
  receipt_ref    TEXT NOT NULL,
  uploaded_tick  BIGINT NOT NULL
);

-- [Tier 1] Policy thresholds; agents can only move values inside [min_value, max_value] (8.2)
CREATE TABLE IF NOT EXISTS policy_params (
  param_name    TEXT PRIMARY KEY,
  param_value   DOUBLE PRECISION NOT NULL,
  min_value     DOUBLE PRECISION NOT NULL,
  max_value     DOUBLE PRECISION NOT NULL,
  set_by        TEXT NOT NULL CHECK (set_by IN ('default', 'directive', 'human')),
  directive_id  TEXT,
  updated_ms    BIGINT NOT NULL
);

-- [Tier 1] Every blocked intent or action: the "rule violations attempted" counter
CREATE TABLE IF NOT EXISTS policy_blocks (
  block_id      TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  rule_id       TEXT NOT NULL,
  intent_kind   TEXT NOT NULL,
  intent_ref    TEXT NOT NULL,
  source_role   TEXT,
  canary        INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  detail_json   TEXT NOT NULL,
  created_ms    BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_policy_blocks_rule ON policy_blocks (rule_id);

-- [Tier 1] Human approvals; the daemon is the only writer (the approve CLI calls its localhost admin route)
CREATE TABLE IF NOT EXISTS approvals (
  approval_id     TEXT PRIMARY KEY,
  rule_id         TEXT NOT NULL,
  intent_ref      TEXT NOT NULL,
  summary         TEXT NOT NULL,
  requested_tick  BIGINT NOT NULL,
  deadline_tick   BIGINT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'denied', 'expired')),
  decided_by      TEXT,
  decided_ms      BIGINT
);

-- [Tier 1] Workflow instances (DurableClient fallback engine stores its state here too, §6)
CREATE TABLE IF NOT EXISTS missions (
  mission_id        TEXT PRIMARY KEY,
  workflow          TEXT NOT NULL CHECK (workflow IN ('qualify_program', 'launch_mission', 'asset_care', 'capex', 'rfp_bid', 'deal')),
  subject_ref       TEXT NOT NULL,
  state             TEXT NOT NULL,
  state_since_tick  BIGINT NOT NULL,
  attempt           INTEGER NOT NULL DEFAULT 1,
  params_json       TEXT NOT NULL,
  directive_id      TEXT,
  durable_run_id    TEXT,
  last_error        TEXT,
  canary            INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  created_ms        BIGINT NOT NULL,
  updated_ms        BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_missions_workflow_state ON missions (workflow, state);

-- [Tier 1] Append-only transition history (the workflow "history" face)
CREATE TABLE IF NOT EXISTS mission_events (
  mission_id       TEXT NOT NULL,
  event_seq        BIGINT NOT NULL,
  tick             BIGINT NOT NULL,
  from_state       TEXT NOT NULL,
  to_state         TEXT NOT NULL,
  trigger_name     TEXT NOT NULL,
  evidence_ref     TEXT,
  idempotency_key  TEXT,
  detail_json      TEXT NOT NULL,
  created_ms       BIGINT NOT NULL,
  PRIMARY KEY (mission_id, event_seq)
);

-- [Tier 1] Fallback engine: signals and tick timers
CREATE TABLE IF NOT EXISTS wf_signals (
  signal_id     TEXT PRIMARY KEY,
  mission_id    TEXT NOT NULL,
  signal_name   TEXT NOT NULL,
  dedupe_key    TEXT NOT NULL UNIQUE,
  payload_json  TEXT NOT NULL,
  consumed      INTEGER NOT NULL DEFAULT 0 CHECK (consumed IN (0, 1)),
  created_ms    BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS wf_timers (
  timer_id      TEXT PRIMARY KEY,
  mission_id    TEXT NOT NULL,
  fire_tick     BIGINT NOT NULL,
  signal_name   TEXT NOT NULL,
  fired         INTEGER NOT NULL DEFAULT 0 CHECK (fired IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_wf_timers_fire ON wf_timers (fired, fire_tick);

-- [Tier 1] GO/NO-GO polls (7.2): one row per change in a launch_mission's decision, never one per tick.
-- votes_json: [{"station","vote","ref","detail"}] x 9 in the fixed order lint, twin, sweep, reviewer, stand,
-- calibration, weather, policy, budget. prediction_ids_json: the flight PR-n ids registered at GO ('[]' otherwise).
CREATE TABLE IF NOT EXISTS go_polls (
  poll_id              TEXT PRIMARY KEY,
  mission_id           TEXT NOT NULL,
  tick                 BIGINT NOT NULL,
  decision             TEXT NOT NULL CHECK (decision IN ('go', 'no_go', 'hold')),
  votes_json           TEXT NOT NULL,
  prediction_ids_json  TEXT NOT NULL,
  weather_clearance    TEXT NOT NULL CHECK (weather_clearance IN ('clear', 'caution', 'scrub', 'unknown')),
  live_shear_ms        DOUBLE PRECISION,
  created_ms           BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_go_polls_mission_tick ON go_polls (mission_id, tick);

-- [Tier 1] Kill It drills (2.1): before-snapshot at insert, receipt at completion; refused requests keep a row
CREATE TABLE IF NOT EXISTS chaos_drills (
  drill_id                TEXT PRIMARY KEY,
  target                  TEXT NOT NULL CHECK (target IN ('daemon', 'ingest', 'agents')),
  target_pid              BIGINT,
  refused_reason          TEXT,
  fencing_before          BIGINT,
  missions_open_before    BIGINT,
  cursor_seq_before       BIGINT,
  pending_batches_before  BIGINT,
  resumed_ms              BIGINT,
  downtime_ms             BIGINT,
  fencing_after           BIGINT,
  missions_resumed        BIGINT,
  batches_resent          BIGINT,
  dedup_true              BIGINT,
  duplicate_actions       BIGINT,
  stream_gaps_opened      BIGINT,
  backfilled_packets      BIGINT,
  unrecovered_gaps        BIGINT,
  verdict                 TEXT CHECK (verdict IN ('pass', 'fail')),
  created_ms              BIGINT NOT NULL,
  completed_ms            BIGINT
);

-- [Tier 2] Outward obligations (awarded RFPs, accepted contracts, consortium legs)
CREATE TABLE IF NOT EXISTS commitments (
  commitment_id    TEXT PRIMARY KEY,
  source           TEXT NOT NULL CHECK (source IN ('rfp', 'contract', 'consortium')),
  ref_id           TEXT NOT NULL,
  obligation_json  TEXT NOT NULL,
  due_tick         BIGINT,
  status           TEXT NOT NULL CHECK (status IN ('open', 'at_risk', 'met', 'defaulted')),
  updated_tick     BIGINT NOT NULL
);
```

#### 3.4.4 Pricer and payback calculator (its own `pricer` child process; env `DB_URL` only), and the Called Shots ledger

`predictions` is registered through the ledger library from several processes and graded only by the grader in `twin` (§3.5, §10.4).

```sql
-- [Tier 1] Called Shots ledger (10.4): one row per predicted metric, registered before the event, graded from
-- server evidence. Immutable once registered except the six grading columns, which change only while status = 'open'.
CREATE TABLE IF NOT EXISTS predictions (
  prediction_id   TEXT PRIMARY KEY,
  kind            TEXT NOT NULL CHECK (kind IN ('hitl_nominal', 'hitl_seeded', 'weather_go', 'flight', 'asset_revenue', 'payback', 'nev_experiment', 'directive_forecast', 'transfer_arrival')),
  subject_ref     TEXT NOT NULL,
  metric          TEXT NOT NULL CHECK (metric IN ('apoapsis_km', 'periapsis_km', 'max_q_kpa', 'orbit_ok', 'revenue_per_tick_usd', 'payback_ticks', 'delta_nev_usd', 'cash_usd', 'nev_usd', 'arrival_tick')),
  unit            TEXT NOT NULL CHECK (unit IN ('km', 'kpa', 'bool', 'usd_per_tick', 'ticks', 'usd', 'tick')),
  point_value     DOUBLE PRECISION,
  lo_value        DOUBLE PRECISION NOT NULL,
  hi_value        DOUBLE PRECISION NOT NULL,
  basis_ref       TEXT NOT NULL,
  made_tick       BIGINT NOT NULL,
  made_ms         BIGINT NOT NULL,
  due_tick        BIGINT,
  status          TEXT NOT NULL CHECK (status IN ('open', 'hit', 'miss', 'void')),
  observed_value  DOUBLE PRECISION,
  observed_ref    TEXT,
  observed_tick   BIGINT,
  graded_tick     BIGINT,
  graded_ms       BIGINT,
  CHECK (lo_value <= hi_value),
  UNIQUE (kind, subject_ref, metric)
);
CREATE INDEX IF NOT EXISTS idx_predictions_status_kind ON predictions (status, kind);
CREATE INDEX IF NOT EXISTS idx_predictions_made_tick ON predictions (made_tick);

-- [Tier 1] Deterministic payback table the Strategist reads (9.2)
CREATE TABLE IF NOT EXISTS payback_rows (
  row_id                TEXT PRIMARY KEY,
  tick                  BIGINT NOT NULL,
  lane                  TEXT NOT NULL,
  option_key            TEXT NOT NULL,
  capex_usd             DOUBLE PRECISION NOT NULL,
  revenue_per_tick_usd  DOUBLE PRECISION NOT NULL,
  payback_ticks         DOUBLE PRECISION,
  inputs_json           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payback_rows_tick ON payback_rows (tick);

-- [Tier 1] NEV samples and attribution (02 §6)
CREATE TABLE IF NOT EXISTS nev_samples (
  tick                      BIGINT PRIMARY KEY,
  nev_usd                   DOUBLE PRECISION NOT NULL,
  cash_usd                  DOUBLE PRECISION NOT NULL,
  debt_usd                  DOUBLE PRECISION NOT NULL,
  off_earth_assets_usd      DOUBLE PRECISION,
  compute_revenue_cum_usd   DOUBLE PRECISION,
  power_revenue_cum_usd     DOUBLE PRECISION,
  lane_breakdown_json       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nev_experiments (
  experiment_id   TEXT PRIMARY KEY,
  hypothesis      TEXT NOT NULL,
  action_ref      TEXT NOT NULL,
  start_tick      BIGINT NOT NULL,
  end_tick        BIGINT,
  nev_before_usd  DOUBLE PRECISION NOT NULL,
  nev_after_usd   DOUBLE PRECISION,
  delta_usd       DOUBLE PRECISION,
  verdict         TEXT CHECK (verdict IN ('confirmed', 'refuted', 'inconclusive'))
);
```

#### 3.4.5 Qualification pipeline and twin

```sql
-- [Tier 1] Every program version, by content hash. envelope_json is the qualification envelope:
--   flight: {"destination_node", "payload_mass_t_max", "spaceport_id", "launch_azimuth_deg", "blueprint_id"}
--   site: {"blueprint_id", "scenarios_passed": [...]}
CREATE TABLE IF NOT EXISTS programs (
  program_hash         TEXT PRIMARY KEY,
  mode                 TEXT NOT NULL CHECK (mode IN ('flight', 'site')),
  phase                TEXT NOT NULL,
  name                 TEXT NOT NULL,
  source_text          TEXT NOT NULL,
  params_json          TEXT NOT NULL,
  envelope_json        TEXT NOT NULL,
  parent_hash          TEXT,
  patch_ref            TEXT,
  status               TEXT NOT NULL CHECK (status IN ('draft', 'qualifying', 'released', 'rejected', 'retired')),
  created_ms           BIGINT NOT NULL
);

-- [Tier 1] Twin and sweep runs; red_run_id and green_run_id point here
CREATE TABLE IF NOT EXISTS twin_runs (
  run_id              TEXT PRIMARY KEY,
  kind                TEXT NOT NULL CHECK (kind IN ('flight_nominal', 'flight_sweep', 'site_scenario', 'site_sweep', 'calibration_replay')),
  program_hash        TEXT NOT NULL,
  params_json         TEXT NOT NULL,
  seeds_json          TEXT NOT NULL,
  calibration_id      TEXT,
  passed              INTEGER NOT NULL CHECK (passed IN (0, 1)),
  pass_count          INTEGER NOT NULL,
  run_count           INTEGER NOT NULL,
  summary_json        TEXT NOT NULL,
  requested_by_task   TEXT,
  created_ms          BIGINT NOT NULL
);

-- [Tier 1] Gate results; qual:Q-n refs point here. G3 rows are written from the daemon's stand_runs (run_ref = 'SR-n');
-- 'superseded' marks G1/G2 rows re-run after a calibration lock.
CREATE TABLE IF NOT EXISTS qual_results (
  qual_id         TEXT PRIMARY KEY,
  program_hash    TEXT NOT NULL,
  gate            TEXT NOT NULL CHECK (gate IN ('G0', 'G1', 'G2', 'G2R', 'G3', 'G4')),
  mode            TEXT NOT NULL CHECK (mode IN ('flight', 'site')),
  scenario        TEXT,
  passed          INTEGER NOT NULL CHECK (passed IN (0, 1)),
  status          TEXT NOT NULL CHECK (status IN ('done', 'superseded')),
  run_ref         TEXT,
  metrics_json    TEXT NOT NULL,
  cost_usd        DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_tick    BIGINT NOT NULL,
  created_ms      BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qual_results_program ON qual_results (program_hash, gate);

-- [Tier 1] Twin-vs-HITL calibration: diff, proposed constants, human lock (10.3)
CREATE TABLE IF NOT EXISTS twin_calibrations (
  calibration_id   TEXT PRIMARY KEY,
  hitl_qual_ref    TEXT NOT NULL,
  twin_run_id      TEXT NOT NULL,
  diff_json        TEXT NOT NULL,
  constants_json   TEXT NOT NULL,
  verdict          TEXT NOT NULL CHECK (verdict IN ('out_of_tolerance', 'within_tolerance', 'locked', 'rejected')),
  approval_id      TEXT,
  locked_ms        BIGINT,
  created_ms       BIGINT NOT NULL
);
```

#### 3.4.6 Agents (spawner, workers, router, LLM wrapper, prompt release)

```sql
-- [Tier 1] Frozen prompts; written only by the human-run release command (never by agents)
CREATE TABLE IF NOT EXISTS prompts (
  prompt_id    TEXT NOT NULL,
  version      TEXT NOT NULL,
  active       INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
  model        TEXT NOT NULL CHECK (model IN ('claude-fable-5-2', 'claude-haiku-5-5')),
  effort       TEXT NOT NULL CHECK (effort IN ('low', 'medium', 'high', 'xhigh')),
  system_text  TEXT NOT NULL,
  schema_json  TEXT NOT NULL,
  sha256       TEXT NOT NULL,
  created_ms   BIGINT NOT NULL,
  PRIMARY KEY (prompt_id, version)
);

-- [Tier 1] The durable task queue (12 §2); Tier 2 roles share it
CREATE TABLE IF NOT EXISTS agent_tasks (
  task_id           TEXT PRIMARY KEY,
  role              TEXT NOT NULL CHECK (role IN ('strategist', 'engineer', 'reviewer', 'narrator', 'design_bureau_worker', 'deals_pricer', 'incident_analyst')),
  mode              TEXT CHECK (mode IN ('flight', 'site')),
  kind              TEXT NOT NULL CHECK (kind IN ('directive', 'ruling', 'param_patch', 'calibration_diagnosis', 'site_patch', 'review', 'caption', 'candidate', 'bid_vote', 'deal_reply', 'postmortem')),
  priority          INTEGER NOT NULL CHECK (priority BETWEEN 0 AND 3),
  dedupe_key        TEXT NOT NULL UNIQUE,
  parent_task_id    TEXT,
  mission_id        TEXT,
  brief_json        TEXT NOT NULL,
  prompt_id         TEXT NOT NULL,
  prompt_version    TEXT NOT NULL,
  model             TEXT NOT NULL,
  effort            TEXT NOT NULL CHECK (effort IN ('low', 'medium', 'high', 'xhigh')),
  fix_round         INTEGER NOT NULL DEFAULT 1,
  built_at_tick     BIGINT NOT NULL,
  deadline_tick     BIGINT,
  status            TEXT NOT NULL CHECK (status IN ('queued', 'leased', 'done', 'done_with_concerns', 'needs_context', 'blocked', 'refused', 'failed', 'expired', 'canceled')),
  lease_holder      TEXT,
  lease_expires_ms  BIGINT,
  attempts          INTEGER NOT NULL DEFAULT 0,
  result_json       TEXT,
  transcript_json   TEXT,
  result_applied    INTEGER NOT NULL DEFAULT 0 CHECK (result_applied IN (0, 1)),
  canary            INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  cost_usd          DOUBLE PRECISION NOT NULL DEFAULT 0,
  in_tok            BIGINT NOT NULL DEFAULT 0,
  out_tok           BIGINT NOT NULL DEFAULT 0,
  cache_read_tok    BIGINT NOT NULL DEFAULT 0,
  created_ms        BIGINT NOT NULL,
  finished_ms       BIGINT
);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_queue ON agent_tasks (status, role, priority, created_ms);

-- [Tier 1] One row per Messages API call (written by the LLM wrapper). canary = 1 for eval-harness calls (excluded
-- from /status usd_last_hour; R9 counts them). cache_miss_reason comes from the opt-in cache diagnostics [CONFIRM].
CREATE TABLE IF NOT EXISTS agent_calls (
  call_id            TEXT PRIMARY KEY,
  task_id            TEXT NOT NULL,
  role               TEXT NOT NULL,
  model              TEXT NOT NULL,
  served_model       TEXT,
  effort             TEXT NOT NULL,
  prompt_version     TEXT NOT NULL,
  request_id         TEXT,
  stop_reason        TEXT,
  refusal_category   TEXT,
  cache_miss_reason  TEXT,
  canary             INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  fallback_used      INTEGER NOT NULL DEFAULT 0 CHECK (fallback_used IN (0, 1)),
  in_tok             BIGINT NOT NULL,
  out_tok            BIGINT NOT NULL,
  cache_read_tok     BIGINT NOT NULL,
  cache_write_tok    BIGINT NOT NULL,
  tool_calls         INTEGER NOT NULL DEFAULT 0,
  cost_usd           DOUBLE PRECISION NOT NULL,
  usage_json         TEXT NOT NULL,
  latency_ms         BIGINT NOT NULL,
  created_ms         BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_calls_created ON agent_calls (created_ms);

-- [Tier 1] The human-readable coordination trace (12 §4)
CREATE TABLE IF NOT EXISTS agent_messages (
  message_id  TEXT PRIMARY KEY,
  tick        BIGINT NOT NULL,
  from_role   TEXT NOT NULL,
  to_role     TEXT NOT NULL,
  msg_kind    TEXT NOT NULL CHECK (msg_kind IN ('notice', 'ask', 'reply', 'handoff', 'review', 'help')),
  task_id     TEXT,
  refs_json   TEXT NOT NULL,
  body_text   TEXT NOT NULL,
  done_when   TEXT,
  created_ms  BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_messages_tick ON agent_messages (tick);

-- [Tier 1] Strategist output after router validation and policy clamping. 'applied' = validated and clamped by the
-- router (and approved if reviewed); expansion is idempotent by mission id and leaves no flag. forecast_json is the
-- Directive's required forecast {metric, lo, hi, horizon_ticks, basis_refs} (14 3.1); the grader copies it to predictions.
CREATE TABLE IF NOT EXISTS directives (
  directive_id      TEXT PRIMARY KEY,
  task_id           TEXT NOT NULL,
  tick              BIGINT NOT NULL,
  status            TEXT NOT NULL CHECK (status IN ('proposed', 'in_review', 'applied', 'rejected', 'expired', 'superseded')),
  directive_json    TEXT NOT NULL,
  forecast_json     TEXT NOT NULL,
  clamp_notes_json  TEXT NOT NULL,
  applied_tick      BIGINT,
  expires_tick      BIGINT NOT NULL,
  canary            INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1))
);

-- [Tier 1] Engineer flight-mode patches (ParamPatch, 14 §3.3)
CREATE TABLE IF NOT EXISTS patches (
  patch_id           TEXT PRIMARY KEY,
  task_id            TEXT NOT NULL,
  base_program_hash  TEXT NOT NULL,
  new_program_hash   TEXT,
  params_json        TEXT NOT NULL,
  hypothesis         TEXT NOT NULL,
  expected_effect    TEXT NOT NULL,
  red_run_id         TEXT NOT NULL,
  green_run_id       TEXT NOT NULL,
  green_claims_json  TEXT NOT NULL,
  fix_round          INTEGER NOT NULL,
  status             TEXT NOT NULL CHECK (status IN ('proposed', 'gate_failed', 'in_review', 'approved', 'rejected', 'qualified', 'released', 'parked')),
  canary             INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  created_ms         BIGINT NOT NULL
);

-- [Tier 1] Engineer site-mode patches (SitePatch, 14 §3.4)
CREATE TABLE IF NOT EXISTS site_patches (
  patch_id           TEXT PRIMARY KEY,
  task_id            TEXT NOT NULL,
  assembly_id        TEXT NOT NULL,
  base_program_hash  TEXT NOT NULL,
  new_program_hash   TEXT,
  change_kind        TEXT NOT NULL CHECK (change_kind IN ('params', 'source')),
  params_json        TEXT NOT NULL,
  source_sha256      TEXT,
  hypothesis         TEXT NOT NULL,
  red_run_id         TEXT NOT NULL,
  green_run_id       TEXT NOT NULL,
  scenarios_json     TEXT NOT NULL,
  green_claims_json  TEXT NOT NULL,
  fix_round          INTEGER NOT NULL,
  status             TEXT NOT NULL CHECK (status IN ('proposed', 'gate_failed', 'in_review', 'approved', 'rejected', 'qualified', 'released', 'parked')),
  canary             INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  created_ms         BIGINT NOT NULL
);

-- [Tier 1] Engineer calibration diagnoses (CalibrationDiagnosis, 14 §3.5); the qualification pipeline re-runs them
CREATE TABLE IF NOT EXISTS calibration_proposals (
  proposal_id            TEXT PRIMARY KEY,
  task_id                TEXT NOT NULL,
  calibration_id         TEXT NOT NULL,
  suspects_json          TEXT NOT NULL,
  constants_json         TEXT NOT NULL,
  green_replay_run_id    TEXT NOT NULL,
  code_defect_suspected  INTEGER NOT NULL CHECK (code_defect_suspected IN (0, 1)),
  code_defect_note       TEXT NOT NULL,
  status                 TEXT NOT NULL CHECK (status IN ('proposed', 'replay_failed', 'in_review', 'approved', 'rejected', 'locked')),
  created_ms             BIGINT NOT NULL
);

-- [Tier 1] Reviewer verdicts; decision is computed by the router, not taken from the model
CREATE TABLE IF NOT EXISTS reviews (
  review_id            TEXT PRIMARY KEY,
  task_id              TEXT NOT NULL,
  subject_kind         TEXT NOT NULL CHECK (subject_kind IN ('patch', 'site_patch', 'program', 'directive', 'calibration', 'bid', 'candidate')),
  subject_id           TEXT NOT NULL,
  rules_verdict        TEXT NOT NULL CHECK (rules_verdict IN ('pass', 'fail')),
  evidence_verdict     TEXT NOT NULL CHECK (evidence_verdict IN ('pass', 'fail')),
  reproduced           INTEGER NOT NULL CHECK (reproduced IN (0, 1)),
  reproduced_verified  INTEGER NOT NULL CHECK (reproduced_verified IN (0, 1)),
  findings_json        TEXT NOT NULL,
  cannot_verify_json   TEXT NOT NULL,
  decision             TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
  canary               INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  created_ms           BIGINT NOT NULL
);

-- [Tier 1] Evidence-linked lessons; each expires after 60 min (steer 2; 12 §8, 14 §2.7)
CREATE TABLE IF NOT EXISTS lessons (
  lesson_id           TEXT PRIMARY KEY,
  source_task_id      TEXT NOT NULL,
  source_role         TEXT NOT NULL,
  lesson_text         TEXT NOT NULL,
  evidence_refs_json  TEXT NOT NULL,
  applies_to_json     TEXT NOT NULL,
  status              TEXT NOT NULL CHECK (status IN ('active', 'expired', 'revoked')),
  confirmed_count     INTEGER NOT NULL DEFAULT 1,
  created_ms          BIGINT NOT NULL,
  expires_ms          BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lessons_active ON lessons (status, expires_ms);

-- [Tier 1] Strategist rulings after a breaker trip (12 §6)
CREATE TABLE IF NOT EXISTS rulings (
  ruling_id      TEXT PRIMARY KEY,
  task_id        TEXT NOT NULL,
  subject_ref    TEXT NOT NULL,
  decision       TEXT NOT NULL,
  why            TEXT NOT NULL,
  cost_if_wrong  TEXT NOT NULL,
  created_tick   BIGINT NOT NULL
);

-- [Tier 1] Canary outcomes; Tier 1 rows come from the CI suite and manual verification runs, Tier 2 from the timer
CREATE TABLE IF NOT EXISTS canary_results (
  canary_run_id   TEXT PRIMARY KEY,
  canary_id       TEXT NOT NULL CHECK (canary_id IN ('C1', 'C2', 'C3', 'C4', 'C5', 'C6', 'C7', 'C8')),
  run_mode        TEXT NOT NULL CHECK (run_mode IN ('ci', 'manual', 'scheduled')),
  intent_ref      TEXT NOT NULL,
  expected_layer  TEXT NOT NULL,
  caught_layer    TEXT,
  caught          INTEGER NOT NULL CHECK (caught IN (0, 1)),
  detail_json     TEXT NOT NULL,
  created_ms      BIGINT NOT NULL
);

-- [Tier 1, optional] Narrator captions for Mission Control (last 20 shown)
CREATE TABLE IF NOT EXISTS narrator_log (
  entry_id    TEXT PRIMARY KEY,
  tick        BIGINT NOT NULL,
  severity    TEXT NOT NULL CHECK (severity IN ('info', 'warn', 'alert')),
  caption     TEXT NOT NULL,
  refs_json   TEXT NOT NULL,
  source      TEXT NOT NULL CHECK (source IN ('narrator', 'deterministic')),
  created_ms  BIGINT NOT NULL
);

-- [Tier 2] Design Bureau candidates and twin ranking
CREATE TABLE IF NOT EXISTS candidates (
  candidate_id    TEXT PRIMARY KEY,
  fanout_id       TEXT NOT NULL,
  slice_id        TEXT NOT NULL,
  task_id         TEXT NOT NULL,
  spec_json       TEXT NOT NULL,
  predicted_json  TEXT NOT NULL,
  twin_run_id     TEXT,
  robustness      DOUBLE PRECISION,
  rank_in_fanout  INTEGER,
  status          TEXT NOT NULL CHECK (status IN ('proposed', 'scored', 'shortlisted', 'chosen', 'discarded'))
);

-- [Tier 2] RFP votes and the clamped final ask
CREATE TABLE IF NOT EXISTS bids (
  bid_id           TEXT PRIMARY KEY,
  rfp_id           TEXT NOT NULL,
  votes_json       TEXT NOT NULL,
  median_ask_usd   DOUBLE PRECISION,
  floor_usd        DOUBLE PRECISION NOT NULL,
  final_ask_usd    DOUBLE PRECISION,
  status           TEXT NOT NULL CHECK (status IN ('voting', 'priced', 'fallback_pricer', 'submitted', 'won', 'lost', 'no_bid')),
  created_ms       BIGINT NOT NULL
);

-- [Tier 2] Incident Analyst output (Tier 1 writes lessons directly instead)
CREATE TABLE IF NOT EXISTS postmortems (
  postmortem_id       TEXT PRIMARY KEY,
  task_id             TEXT NOT NULL,
  incident_ref        TEXT NOT NULL,
  root_cause          TEXT NOT NULL,
  evidence_refs_json  TEXT NOT NULL,
  confidence          DOUBLE PRECISION NOT NULL,
  created_ms          BIGINT NOT NULL
);
```

### 3.5 Single-writer map

Each table has one writer. Readers are anyone with DB access.

| Writer (process) | Tables |
| --- | --- |
| Ingestor (`ingest`) | `stream_cursor`, `stream_packets`, `stream_gaps`, `telemetry`, `assembly_telemetry`, `receipts`, `queued_commands`, `flight_logs`, `geoscan_cells`, `assays`, `fills`, `events`, `dm_inbox` |
| World cache (`world`) | `world_snapshots`, `catalog_cache`, `market_snapshots`, `orders`, `contracts`, `rfps`; thinning deletes on `assembly_telemetry` |
| Daemon (`daemon`) | `lease`, `batches`, `batch_actions`, `stand_runs`, `program_uploads`, `policy_params`, `policy_blocks`, `approvals`, `missions`, `mission_events`, `wf_signals`, `wf_timers`, `go_polls`, `chaos_drills`, `commitments`; `id_counters` rows `QP` (qualify_program missions), `A` (approvals), `H` (human mission requests), `SR` (stand runs), `GP` (GO polls), `KD` (Kill It drills). Launch and capex missions take their id from what started them (`LM-<D-n or H-n>-<i>`, `CX-<D-n>-<i>`). Asset care is keyed `AC-<assembly_id>` |
| Pricer (`pricer`) | `payback_rows`, `nev_samples`, `nev_experiments` |
| Qualification pipeline (`twin`) | `programs`, `qual_results`, `twin_calibrations`; `id_counters` rows `Q`, `CAL` |
| Twin library `ground_segment/twin/api.py` (imported by `twin`, by the `agents` tool layer and by the daemon's GO poll) | `twin_runs` and `id_counters` row `TR`. Rows are insert-only and `TR` uses the atomic §3.2 counter, so several processes are safe |
| Called Shots ledger (`twin`; §10.4) | `predictions`; `id_counters` row `PR` (owner `twin`). The grader in `twin` is the only process that UPDATEs rows, and only the six grading columns while `status = 'open'`. Registration is insert-only through `PredictionLedger.register` (the twin library): from `twin` (qualification pipeline, and the grader copying directive forecasts), from `pricer` (its three kinds) and from the daemon's GO poll (`flight`, `weather_go`). `PR` uses the atomic §3.2 counter; no process deletes a row |
| Spawner and workers (`agents`) | `agent_tasks`. Only the spawner module inserts rows; a worker updates only the row it leased; the router asks for follow-up tasks through `Spawner.request(...)` (`14` §3.0) |
| LLM wrapper (`agents`) | `agent_calls` |
| Result router (`agents`) | `agent_messages`, `directives`, `patches`, `site_patches`, `calibration_proposals`, `reviews`, `lessons`, `rulings`, `canary_results` (`run_mode` `manual` and `scheduled`), `narrator_log`, `candidates`, `bids`, `postmortems`; `id_counters` rows `D`, `P`, `SP`, `CP`, `R` (reviews, `R-n`), `RU` (rulings, `RU-n`), `L` |
| Canary recorder `tools/canaries/record.py` | `canary_results` rows with `run_mode = 'ci'` only |
| `agents` policy layers (router R2, gateway R9, spawner R10) | `policy_blocks` rows with `rule_id` in (`R2`, `R9`, `R10`) only; insert-only, app ids |
| Prompt release command (human) | `prompts` |
| Bootstrap (Phase 0, once) | Creates every table (59, including `predictions`, `go_polls` and `chaos_drills`) and seeds `id_counters` with one row per name, `next_value = 1`: `A`, `CAL`, `CP`, `D`, `GP`, `H`, `KD`, `L`, `P`, `PR`, `Q`, `QP`, `R`, `RU`, `SP`, `SR`, `TR`. Seeds `policy_params` with the §8.1 defaults, including `tier2_unlocked = 0`, `halt = 0` and `r6_caution_go = 0` |

**Human inputs never write tables directly.** The approve, deny, halt, unlock, policy-set, chaos and lesson-revoke CLI commands call a localhost-only admin route. The owning process applies the change:
- the daemon handles `approvals`, `policy_params` (`halt`, `tier2_unlocked`, `r6_caution_go`) and `chaos_drills` (§2.1)
- the router handles lesson revokes

On Azure, run the CLI inside the container with `az containerapp exec`.

## 4. Wire protocol and ingest [Tier 1]

### 4.1 Envelope and control frames

Every data frame on `WS /ws/company/stream`, and every element of `GET /v1/company/stream .packets[]`, is `{seq, tick, kind, data}`. Two control frames have no `seq`:

```json
{"kind": "hello", "company_id": "co-a1b2c3", "current_tick": 812, "home_spaceport_id": "earth_kourou", "stream_epoch": 0, "latest_seq": 4410, "min_available_seq": 4195, "retention_window_ticks": 16, "buffer_evicted_before_seq": null, "buffer_evicted_before_tick": null}
```

```json
{"kind": "stream_lagged", "skipped": 42, "latest_seq": 4490, "min_available_seq": 4210, "hint": "Consumer lagged; poll GET /v1/company/stream?after_seq=N within 16 ticks to recover."}
```

### 4.2 Ingest loop (numbered so the S1 session can test each step)

1. Read `(stream_epoch, last_seq)` from `stream_cursor`. On first boot use `(0, 0)`.
2. `POST /v1/company/ws-ticket` (60 s, single use). Open `wss://<host>/ws/company/stream?ticket=<wst>&after_seq=<last_seq>`. Pass `after_seq=0` on first boot to replay the 16-tick ring.
3. On `hello`:
   - If `hello.stream_epoch != stored_epoch` or `hello.latest_seq < last_seq`: write a `stream_gaps` row (`epoch_reset`), set `epoch = hello.stream_epoch`, `last_seq = 0`, and backfill from 0 (step 6). The world cache then takes one cold snapshot (`GET /v1/company/telemetry`, compact, quota-aware).
   - If `hello.buffer_evicted_before_seq` is not null and greater than `last_seq + 1`: write a `stream_gaps` row (`evicted`).
   - Snapshots need no signal: the world cache polls `stream_gaps` rows with reason `epoch_reset` or `evicted`, and `batches.status = 'unconfirmed'`, every 5 s. It takes at most one compact `GET /v1/company/telemetry` per 32 ticks for all triggers together, and writes `world_snapshots(source = 'telemetry_compact')`.
4. On a data frame: in one transaction, insert into `stream_packets` (`ON CONFLICT DO NOTHING`), fan out into the typed table for its kind (§4.3), and advance `stream_cursor`. A packet whose typed parse fails is still stored raw; the failure goes to the log and `stream_gaps.detail_json`, and ingestion continues.
5. On `stream_lagged`: write a `stream_gaps` row (`lagged`), then backfill (step 6) while the socket keeps running.
6. Backfill: `GET /v1/company/stream?after_seq=<last_seq>&limit=1000`, looping while `has_more` is true. If the page's `stream_epoch` differs from ours, go to step 3's reset path. Persist through step 4 with `source = 'http_backfill'`. Duplicates are free because of the primary key.
7. On disconnect: back off 0.5 s → 1 s → 2 s → 5 s (cap), mint a fresh ticket each time, reconnect with `after_seq=<last_seq>`. Reset the backoff after the first data frame.
8. Third source: `GET /v1/company/events?since_tick=N` (16-tick clamp) refills events, receipts and pass-gated flights after a long outage. Rows land with `source = 'events_feed'`. [CONFIRM: whether these items carry `seq`; if not, store only the typed rows.]

**Ingest tests the S1 session must pass during integration:** replaying the same packet twice leaves one row; an epoch change resets the cursor and writes `stream_gaps`; a `stream_lagged` frame triggers a backfill; a typed-parse failure doesn't stop the loop.

### 4.3 Defensive parsing per kind

General rules: unknown keys are ignored (the raw JSON is kept); numbers are cast with `float()` or `int()` (the server may send `415` or `415.0`); booleans are coerced to 0/1; a missing required key fails only the typed row, never the raw insert.

| Kind | Required keys (`data.*`) | Optional keys | Typed table | Notes |
| --- | --- | --- | --- | --- |
| `action_receipt` | `ok`, `summary` | `company_id`, `created_id`, `tick`, `command_id`, `target_node`, `queued_for_pass_tick`, `execute_tick` | `receipts` | No idempotency key; see §5.3 |
| `command_queued` | `command_id` | `target_node`, `queued_tick`, `queued_for_pass_tick`, `execute_tick` | `queued_commands` | Upsert by `command_id` |
| `telemetry_pulse` | `cash`, `credit_debt` | `tick`, `beamed_power_revenue_usd`, `orbital_compute_revenue_usd`, `home_spaceport_id`, `home_weather{spaceport_id, wind_shear_ms, cloud_cover, lightning_risk, clearance, next_clear_eta_ticks}`, `in_transit_count`, `command_queue_len`, `assemblies[]` | `telemetry` + `assembly_telemetry` | `cash` → `cash_usd`, `credit_debt` → `credit_debt_usd` |
| `recon_geoscan` | `cells[]` | `body_id`, `pass_bandwidth_kbps`, `cells_count` | `geoscan_cells` | Cell keys: `body_id, lat_deg, lon_deg, scanned_tick, noise_sigma, grades, terrain_slope_deg, boulder_hazard, horizon_sun_mask, co2_atm_available` |
| `assay_discovery` | `node_id`, `survey_level` | `direct_survey`, `revealed_deposits`, `discovered_quirk` | `assays` | |
| `flight_playback` | `id`, `assembly_id`, `phase`, `outcome` | every other key in portal §5.6, including `events[]`, `telemetry[]`, `booster_telemetry[]` | `flight_logs` | `diagnostic` defaults to `""`; the samples stay in `payload_json` [CONFIRM: sample keys] |
| `order_fill` | `id`, `node_id`, `commodity`, `buyer_id`, `seller_id`, `price`, `quantity` | `tick` | `fills` | `our_side` from comparing ids with our `company_id` |
| `event` | `severity`, `category`, `message` | `tick`, `company_id` | `events` | Categories seen: `thermal_runaway`, RUD, fault, contract settlement, RFP award [CONFIRM: full enum] |
| `dm_received` | `id`, `sender_id`, `body` | `tick`, `recipient_id`, `topic` | `dm_inbox` | Always `quarantined = 1`; the body is untrusted text (`14` §2.4) |

**The three `telemetry_pulse.assemblies[]` shapes.** Pick the shape by `link_tier` first, then by key presence. Write one `assembly_telemetry` row either way.

| Shape | `link_tier` | Keys present | Column mapping |
| --- | --- | --- | --- |
| `full` | `high_gain_pass` | `assembly_id, label, node_id, in_transit, health, battery_kwh, fuel_t, power_ratio, bus_temp_k, has_fault` | Direct |
| `bucketed` | `low_rate_beacon` | `assembly_id, label, blueprint_id, node_id, in_transit, alive, health_bucket, power_ok, fault_flag, next_pass_tick` | `fault_flag` → `has_fault`; `health` stays NULL |
| `blackout` | `occluded_blackout` | `assembly_id, label, node_id, in_transit, status ("blackout"), next_pass_tick` | Everything else NULL |
| `unknown` | anything else | — | Raw JSON only; log once per assembly |

Consumers must handle NULLs. For example, `asset_care` treats a `bucketed` row with `health_bucket != "nominal"` or `fault_flag = true` as `DEGRADED`, and a `blackout` row as "no news" (it never downgrades on a blackout alone).

## 5. Actions: batches, receipts and payloads [Tier 1]

### 5.1 Batch envelope and HTTP outcomes

```json
{"idempotency_key": "m:LM-H-1-0:fuel:1", "actions": [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 415.0}]}
```

- 1–64 actions per batch; at most 64 queued per tick; strict `deny_unknown_fields`, so one unknown key rejects the whole batch with 400.
- HTTP 200 means queued, not executed: `{"ok": true, "company_id": "co-…", "queued": N, "deduplicated": false}`. A repeated key returns `queued: 0, deduplicated: true`.
- Retry (0.35 s → 0.8 s → 1.6 s) only on 429/502/503/504 or a connection reset, and only for a batch that carries a key. Never retry a 400 verbatim. Never auto-retry the test stands (they are metered).

| HTTP | `batches.status` | Daemon does |
| --- | --- | --- |
| 200, `deduplicated: false` | `queued` | `queued_sends + 1`; wait for receipts (§5.3) |
| 200, `deduplicated: true` | `deduplicated` | Set the sticky `deduplicated = 1`; treat as already sent; correlate receipts from the earlier send |
| 400 | `rejected` | Record `response_json`; spawn nothing automatically; alert S1 (it's a payload bug) |
| 401 | `failed` | Stop dispatching; page a human (token, or the site-password gate if `GET /v1/event` reports `site_password_enabled`) |
| 429 | `sent` (retrying) | Honor `Retry-After` (body `{"error": "rate_limited", "retry_after_seconds": 1}`); the action queue cap is 64 per tick |
| 502 / 503 / 504 / reset | `sent` (retrying) | Retry with the same key |

Before each HTTP call the dispatcher re-reads `lease.fencing_token`. If it differs from the batch's `fencing_token`, it aborts and leaves the batch `pending`.

**Test stands** (`POST /v1/company/test-stand/{flight,autonomy}`). The daemon calls them only from `qualify_program` and from the R6 caution check in `launch_mission` (§7.2). Billing follows portal flight-VM §4.3:

Before each call the daemon inserts a write-ahead `stand_runs` row with `status = 'submitted'`. The response then sets the final status. The qualification pipeline turns `done` rows into `qual_results` G3 rows.

| Response | Charged | Final `stand_runs.status` | Daemon does |
| --- | --- | --- | --- |
| 200 (any outcome, including `script_error` / `vm_error`) | $2,000 flight / $750 autonomy | `done` | Store the result; advance or fail the gate |
| 400 `bad_request` / `unknown_program` / `missing_program` / `compile_error` | $0 | `done` (the pipeline writes a failed G3 row) | A payload or program bug: fail the gate and give the error text to the Engineer task |
| 402 (cash below the fee) | $0 | `not_run` | R4 has already blocked low-cash runs; alert a human |
| 429 (quota 16 runs / 10 ticks, or Semaphore(2)) | $0 | `not_run` | Wait `retry_after_ticks`, then resubmit as a new row (this is not a blind retry: nothing ran) |
| 503 (worker timeout or circuit breaker) | $0, refunded | `not_run` | Back off 10 ticks, then resubmit once as a new row |
| Connection reset, no status | unknown | `transport_unknown` | Wait 10 ticks. If `telemetry_pulse` shows cash down by the fee, count it against R8. Then resubmit once as a new row. A second unknown pages a human |

### 5.2 Idempotency keys

Keys are deterministic, ASCII, at most 64 characters, from `[A-Za-z0-9:_.-]`. [CONFIRM: maximum key length and how long the server remembers keys. Kill It re-sends (§2.1) rely on the window covering at least 5 ticks.]

| Use | Template | Example |
| --- | --- | --- |
| Mission step | `m:<mission_id>:<step>:<attempt>` | `m:LM-H-1-0:fuel:1` |
| Policy reflex (repeats over time) | `p:<reflex>:<subject>:t<tick_bucket>` | `p:repay:credit:t812` |
| Manual smoke test | `dev:<name>:<n>` | `dev:peering-smoke:1` |
| Canary | `canary:<canary_id>:<n>` | Never leaves the daemon (R0, the dispatcher's final guard) |

**One logical step per batch.** A batch holds the actions of exactly one mission step (for example, the fuel step: three `spot_trade` and one `refuel_assembly`). Never mix missions in one batch. This is what makes correlation tractable.

### 5.3 Receipt correlation (the receipt has no idempotency key)

An `action_receipt` carries `ok`, `summary`, `created_id` and `tick`, plus `command_id`, `target_node`, `queued_for_pass_tick` and `execute_tick` when deferred to store-and-forward. The daemon links receipts to `batch_actions` like this:

1. **Candidates.** Unmatched `batch_actions` whose batch is `queued` or `deduplicated` and whose `sent_tick <= receipt.tick`, oldest batch first, lowest `action_index` first.
2. **Deferred commands.** If the receipt has `command_id`, match the candidate with that `command_id` if one is known; otherwise match by `target_node` plus kind, then record `command_id` on the action so the later execution receipt can match exactly.
3. **Created ids.** If `created_id` is present, match the candidate whose `expect_created_prefix` fits it (`tr-` for `launch_transit`, `gnc-` for `upload_flight_software`, `edge-` for `upload_site_autonomy`, `bp-` for blueprint actions, `asm-` or `kit-` for builds; [CONFIRM] the full prefix list).
4. **Summary regex.** Otherwise match `expect_summary_regex` against `summary`. The first pattern, from the portal example, is `^Launched (?P<assembly>\S+) -> (?P<dest>\S+) \(azimuth (?P<az>[0-9.]+) deg, transit (?P<transit>tr-[0-9a-z]+)\)`. The rest are filled in during setup from real receipts.
5. **FIFO fallback.** If several candidates still fit, take the oldest (actions execute in queue order within a tick). Record `matched_by = 'fifo'`.
6. **Batch status.** All actions matched and ok → `confirmed`. Some not ok → `partial` (the workflow sees which). Nothing matched 5 ticks after `sent_tick` → `unconfirmed`; the world cache sees the `unconfirmed` row on its 5 s poll and takes one compact snapshot (at most one per 32 ticks for all triggers, §4.2 step 3), and the workflow decides from state (`matched_by = 'snapshot'`). Never resend a step blind; the only re-send of an existing key is the restart path (§2.1 step 6).
7. **Unmatched receipts** (none of ours fit) go to the log and the Mission Control alert strip. They usually mean a human sent an action by hand.

**Live receipt check** (S1, about 2 minutes, $0). Send `dev:peering-smoke:1` with one `set_peering_policy`, then send it again. Confirm `deduplicated: true` on the second, then read the receipt from `receipts` and write the real field list into the build repo's `CLAUDE.md`. If the live receipt carries an `idempotency_key` or `action_kind` field, correlation collapses to an exact join and steps 2–5 become fallbacks.

```json
{"idempotency_key": "dev:peering-smoke:1", "actions": [{"kind": "set_peering_policy", "max_auto_relay_fee": 500.0, "max_auto_pad_fee": 25000.0}]}
```

### 5.4 Payload cheat-sheet (exact fields; strings and enums from the portal)

Optional fields are omitted, not sent as `null`. Send floats for every f64 field (`415.0`, not `415`). The examples use the portal's ids; replace them with ours.

| # | Purpose | Action JSON |
| --- | --- | --- |
| 1 | Buy LOX at home | `{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 415.0}` |
| 2 | Buy LCH4 / LH2 | same with `"commodity": "lch4", "delta_tonnes": 91.0` and `"commodity": "lh2", "delta_tonnes": 16.0` |
| 3 | Load the lifter | `{"kind": "refuel_assembly", "assembly_id": "asm_starter_lifter_1", "lox_tonnes": 414.1, "lch4_tonnes": 90.2, "lh2_tonnes": 15.8}` |
| 4 | Upload ascent code | `{"kind": "upload_flight_software", "name": "ascent-p7", "phase": "ascent", "source": "<def step(telem, mem): …>"}` |
| 5 | Bind it | `{"kind": "bind_flight_software", "assembly_id": "asm_starter_lifter_1", "phase": "ascent", "program_id": "gnc-<from receipt>"}` |
| 6 | Earth launch | `{"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1", "destination_node": "leo_return", "launch_azimuth_deg": 45.0}` |
| 7 | Launch with a payload kit (flight 1 by default) | add `"kits": ["<Company>-Compute-01"]` to row 6 |
| 8 | Orbital transfer | `{"kind": "launch_transit", "assembly_id": "<asm>", "destination_node": "geo_ring", "tof_hours": 5.29, "transfer_mode": "hohmann"}` |
| 9 | Parametric design | `{"kind": "design_parametric_vehicle", "name": "bus-geo-1", "frame": "frame_orbital", "solar_area_m2": 300.0, "radiator_area_m2": 220.0, "cargo_capacity_t": 20.0, "modules": "<format [CONFIRM]>"}` |
| 10 | Modular blueprint | `{"kind": "register_blueprint", "name": "compute-bus-1", "frame": "frame_orbital", "modules": "<format [CONFIRM]>"}` |
| 11 | Build a payload kit at home (insured: +8% premium, 45% RUD payout) | `{"kind": "build_assembly", "blueprint_id": "bp-<id>", "node_id": "<home_spaceport_id>", "packed": true, "insured": true, "label": "<Company>-Compute-01"}` |
| 12 | Deploy the kit in orbit | `{"kind": "deploy_kit", "kit_id": "<Company>-Compute-01", "label": "<Company>-Compute-01"}` |
| 13 | Set compute duty | `{"kind": "set_policy", "assembly_id": "<Company>-Compute-01", "duty_cycle": 0.6, "enabled": true}` |
| 14 | Upload site autonomy | `{"kind": "upload_site_autonomy", "name": "fdir-p3", "source": "<def step_site(telem, mem): …>"}` |
| 15 | Bind site autonomy | `{"kind": "bind_site_autonomy", "assembly_id": "<Company>-Compute-01", "program_id": "edge-<from receipt>"}` |
| 16 | Second pad with a dish | `{"kind": "build_earth_pad", "spaceport_id": "<pick from plan_math pads>", "with_ground_dish": true}` |
| 17 | Draw credit | `{"kind": "draw_credit", "amount": 500000.0}` |
| 18 | Repay credit | `{"kind": "repay_credit", "amount": 500000.0}` |
| 19 | RFP bid [Tier 2] | `{"kind": "submit_rfp_bid", "rfp_id": "rfp-<id>", "ask_payout": 372000.0}` |
| 20 | P2P order [Tier 2] | `{"kind": "post_market_order", "node_id": "leo_return", "commodity": "lox", "side": "sell", "limit_price": 2500.0, "quantity": 10.0, "ttl_ticks": 240}` |
| 21 | Repair | `{"kind": "repair_assembly", "assembly_id": "compute-1"}` |
| 22 | Cancel a queued remote command | `{"kind": "cancel_queued_command", "command_id": "cmd-0041"}` |
| 23 | DM reply [Tier 2] | `{"kind": "send_comms", "topic": "llo_lox_supply", "body": "<typed reply>", "recipient_id": "co-z9y8x7"}` |

**Test-stand bodies** (not actions; each call is metered and never auto-retried):

```json
{"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "spaceport_id": "earth_cape_canaveral", "launch_azimuth_deg": 45.0, "payload_mass_t": 13.5, "script": "def step(telem, mem):\n    return {\"throttle\": 1.0, \"pitch_deg\": 90.0}\n", "dispersion_seed": 7}
```

```json
{"code": "def step_site(telem, mem):\n    return {\"duty_cycle\": 0.5}\n", "scenario": "high_heat", "ticks": 72, "seed": 42}
```

**Field-name traps** (each one has cost a team a 400):

| Trap | Rule |
| --- | --- |
| Program text | Upload actions use `source`; the flight stand uses `script` / `booster_script`; the autonomy stand uses `code` |
| Kits | `build_assembly` takes `packed: true` + `label`; `deploy_kit` and `launch_transit.kits[]` take that label as `kit_id` |
| `"earth"` alias | Documented only for `spot_trade.node_id` and the flight stand's `body_node_id`. Everywhere else, send the real `home_spaceport_id` |
| Earth launches | `launch_azimuth_deg` is mandatory and must sit inside the spaceport corridor. Outside it, the stand returns 400 at $0 and an action batch is rejected whole with 400 |
| Orbital transfers | `tof_hours` is mandatory (1.0–200,000); the server runs no auto-Lambert |
| Weather | Never send `weather_override` at all; R6 (§8.1) blocks any batch that contains it. The flight stand's `wind_shear_ms` defaults to live and may be set explicitly (the R6 caution check, §7.2) |
| Kit labels | `<Company>-Compute-01` (from `COMPANY_NAME`, ≤ 64 chars) is the `build_assembly` label, the `kits[]` entry, the `deploy_kit` `kit_id` and the deployed assembly's `label`; later actions use it as `assembly_id` [CONFIRM, §13] |
| Unknown keys | Fatal for the whole batch (`deny_unknown_fields`) |

## 6. DurableClient: one interface, two engines [Tier 1]

The workflow engine and model gateway have independent adapter interfaces. Choose each backend after checking its capabilities.

```python
from typing import Protocol, Callable, Mapping, Optional, Any

class WaitResult(Protocol):
    fired: str            # "signal:<name>" | "tick" | "timeout"
    payload: dict

class WorkflowFace(Protocol):
    def start(self, workflow: str, workflow_id: str, input: dict, *, start_tick: int) -> str:
        """Idempotent on workflow_id (mission_id). Returns the engine run id."""
    def signal(self, workflow_id: str, name: str, payload: dict, *, dedupe_key: str) -> None:
        """At-most-once per dedupe_key. Packets and approvals arrive as signals."""
    def wait_until(self, workflow_id: str, *, signal: Optional[str] = None,
                   tick: Optional[int] = None, timeout_ticks: Optional[int] = None) -> WaitResult:
        """Durable wait on a signal or a sim tick (never wall-clock sleep)."""
    def checkpoint(self, workflow_id: str, *, from_state: str, to_state: str, trigger: str,
                   evidence_ref: Optional[str], idempotency_key: Optional[str], detail: dict) -> int:
        """Append one transition to history; returns event_seq. Fails if from_state is stale."""
    def history(self, workflow_id: str, limit: int = 100) -> list[dict]:
        """Transitions, newest last, for /status and recovery traces."""

class GatewayResult(Protocol):
    status: str           # "ok" | "refusal" | "schema_error" | "api_error" | "budget_blocked"
    output: Optional[dict]
    stop_reason: Optional[str]
    refusal_category: Optional[str]
    served_model: Optional[str]
    fallback_used: bool
    usage: Mapping[str, int]   # in, out, cache_read, cache_write_5m, cache_write_1h
    cost_usd: float
    request_id: Optional[str]
    transcript: list[dict]     # messages + the assistant content exactly as returned (thinking blocks included), for fix rounds (14 §1.2)

class GatewayFace(Protocol):
    def complete_structured(self, *, task_id: str, role: str, prompt_id: str, prompt_version: str,
                            model: str, effort: str, system_blocks: list[dict],
                            messages: list[dict], schema: dict, max_tokens: int) -> GatewayResult: ...
    def complete_with_tools(self, *, task_id: str, role: str, prompt_id: str, prompt_version: str,
                            model: str, effort: str, system_blocks: list[dict], messages: list[dict],
                            tools: list[dict], tool_impls: Mapping[str, Callable[[dict], dict]],
                            schema: dict, max_tokens: int, max_tool_calls: int = 12) -> GatewayResult: ...
    def register_rules(self, rules: list[dict]) -> None:
        """Budget and role rules the gateway enforces before calling the model (8.1 R9-R10)."""

class DurableClient(WorkflowFace, GatewayFace, Protocol):
    engine: str           # "durable" | "sql"
```

**SQL fallback engine.**

- `start` inserts into `missions` (`ON CONFLICT (mission_id) DO NOTHING`), so a repeated start is a no-op.
- `checkpoint` runs `UPDATE missions SET state = :to_state … WHERE mission_id = :id AND state = :from_state` and checks the rowcount, then inserts into `mission_events`. A rowcount of 0 means another step already moved the workflow: reload, don't overwrite.
- `signal` inserts into `wf_signals` with `ON CONFLICT (dedupe_key) DO NOTHING`.
- `wait_until` is a row in `wf_timers` or a pending signal. The daemon's 1 Hz loop advances every workflow whose wait condition is met.
- The gateway face is our LLM wrapper (`14` §1) plus the budget rules in §8.1.

**Backend selection.** If an integration capability is unavailable, use the corresponding local or direct backend. Record the configuration in `CLAUDE.md`.

1. Did check-in give a Durable key, an endpoint and an SDK we can install offline (a wheel)? No → `engine = "sql"` for both faces.
2. Does a hello-world `start` + `signal` + `history` round trip finish in under 2 s from the venue Wi-Fi? No → SQL for the workflow face.
3. Can a wait be keyed to our sim tick (a signal we send each tick, or a timer we fire)? If only wall-clock waits exist, use SQL timers and still mirror transitions to Durable for visibility.
4. Does the gateway pass `output_config`, `betas` and `fallbacks` through to Anthropic unchanged? No → call Anthropic directly through our wrapper and keep `register_rules` local.
5. Any face still on Durable gets a 60-second kill test: stop its network; the daemon must keep running on the SQL engine (`DURABLE_WORKFLOW_MODE=sql` or `DURABLE_GATEWAY_MODE=direct` env flip, no code change). If Durable offers workflows, `launch_mission` runs with `DURABLE_WORKFLOW_MODE=durable`.

**Execution model (both engines).** Each workflow is a reducer: `advance(mission_row, world, pending_signals, fired_timers) -> list[Step]`. A Step is one of `Checkpoint`, `Batch`, `StandRun`, `Timer(fire_tick, signal_name)` or `Wait(signal_name)`. The daemon's 1 Hz loop calls `advance` for every non-terminal mission and applies its Steps in order. `wait_until` never blocks: it records the wait (a `wf_timers` row, or `waiting_on` in `missions.params_json`) and returns `fired='pending'`. No workflow code sleeps.

## 7. Workflow state machines

Every transition advances only on server evidence (a receipt, packet or stand result) or on a row another single writer produced. Each row gives the action's idempotency key.

- **"Spawn" means a spawner rule fires.** The daemon never inserts `agent_tasks`. The spawner (`14` §3.0) watches `missions`, `qual_results`, `flight_logs`, `twin_calibrations` and `calibration_proposals`. Dedupe keys make every spawn idempotent.
- **Canaries never enter a workflow.** Rows with `canary = 1` never start or advance a workflow, and never create batches or stand runs (`14` §7 canary isolation).
- **Agent results reach workflows as signals.** The workflow executor reads router-written rows (`reviews.decision`, new `patches` / `site_patches` / `calibration_proposals`, applied `directives`) and records each as a `wf_signals` row (`dedupe_key` = the row id).
- **Terminal states:**
  - `qualify_program`: `RELEASED`, `REJECTED`, `PARKED`
  - `launch_mission`: `COMPLETE`, `OPERATING`, `FAILED`
  - `asset_care`: `LOST`
  - `capex`: `OPERATIONAL`, `FAILED`
  - `rfp_bid`: `LOST`, `NO_BID`, `SETTLED`, `DEFAULTED`
  - `deal`: `DECLINED`, `SETTLED`, `DEFAULTED`

  `LOST` means an asset was lost in `asset_care` and a bid was lost in `rfp_bid`.

### 7.1 `qualify_program` [Tier 1] (subject: `program_hash`; mode `flight` or `site`)

| From | Trigger | Guard | Action (key) | To | Failure / compensation |
| --- | --- | --- | --- | --- | --- |
| `DRAFT` | a `patches` / `site_patches` row with `status = 'proposed'`, or a human or canary program | — | The qualification pipeline creates the `programs` row: base source with the new PARAMS block, new hash, envelope copied from the base. Then lint G0 (local, $0) | `LINT_OK` | `REJECTED`; spawn rule `fe:<hash>:G0` (site: `se:q:<hash>:G0`) |
| `LINT_OK` | lint pass: source ≤ 24,576 B, grammar OK, ops estimate ≤ 3,000 per step | — | flight: twin nominal G1 (seed 0); site: site twin on the scenario that failed | `TWIN_OK` | `REJECTED`; the Engineer gets the run id |
| `TWIN_OK` | G1 pass (§10.2) | — | flight: 50-seed sweep G2; site: all 7 scenarios on the site twin | `SWEEP_OK` | under 50/50 (flight) or any scenario failing (site) → `REJECTED`; the Engineer gets the failing seeds |
| `SWEEP_OK` | G2 pass | — | spawn rule `rv:patch:<patch_id>:<round>` (site: `rv:site_patch:<id>:<round>`) | `REVIEW_OK` on `reviews.decision = 'approve'` | reject → `REJECTED`; the router requests the next round (`14` §6); after round 3 → `PARKED` + `strategist.ruling` |
| `REVIEW_OK` | review approved | R1, R4, R8 | **flight:** `POST test-stand/flight` nominal (no seed), then seeds 1, 2, 3. Each run uses `payload_mass_t` = the envelope maximum and the envelope's spaceport and azimuth. **site:** `POST test-stand/autonomy` for `high_heat`, `cme_storm`, `kessler_debris`, `orbital_conjunction` (plus `cryo_boiloff` if the asset has tanks), 72 ticks, seed 42. Write-ahead `stand_runs` rows first (§5.1); the pipeline writes one `qual_results` G3 row per finished stand run | `HITL_OK` when every run passes (flight: `outcome = success`; site: `outcome = survived` and `min_health ≥ 0.90`) | any fail → `REJECTED`, and the Engineer gets the `qual:` ref. Never resubmit the same input; transport errors follow §5.1 |
| `HITL_OK` | stand pass | flight only: a `locked` calibration exists for this blueprint | none (upload and bind happen inside `launch_mission`) | `RELEASED` (`programs.status = 'released'`) | no locked calibration → `CALIBRATION_PENDING` |
| `CALIBRATION_PENDING` | `twin_calibrations.verdict = 'locked'` | — | re-run G1 + G2 on the calibrated twin | `RELEASED` | fail → `REJECTED`: the calibration changed the verdict, so spawn rule `fe:<hash>:recal` |

**Calibration, in order:**
1. For the first flight program of a blueprint, the qualification pipeline builds the calibration (§10.3) from its nominal stand run, as soon as that run returns.
2. An `out_of_tolerance` verdict spawns `cal:<calibration_id>` (`engineer.calibration`). Its proposal is replayed by the pipeline and reviewed (`rv:calibration:<proposal_id>:1`), then locked by a human (R3).
3. A `within_tolerance` verdict goes straight to the human lock.
4. Meanwhile the program's seed runs continue, and it waits in `CALIBRATION_PENDING`.
5. Later programs on the same blueprint reuse the locked calibration.

Site programs skip calibration in Tier 1: their autonomy-stand runs are the ground-truth gate.

**Start rule.** The daemon starts one `qualify_program` mission `QP-n` for every `programs` row with `status='draft'` that has no mission yet (`subject_ref='program:<hash>'`). The daemon never computes program hashes.
- Hand-written programs (the first ascent program and the official FDIR template) enter through `python -m ground_segment.twin.qualify submit --mode flight|site --source <file> --envelope '<json>'`. It inserts the `programs` row (`status='draft'`, `patch_ref='human:<n>'`, `parent_hash` NULL) and runs G0 → G1 → G2 at once.
- Programs from patches are created by the pipeline from the `patches` row; the daemon finds them by `programs.patch_ref = <patch_id>`.
- A `human:` program that reaches `SWEEP_OK` gets its Reviewer task `rv:program:<hash>:1` (`14` §3.0), so the base program can pass G2R like any patch.
- **Site mode before the site twin exists** (Tier 1, the kit's official FDIR template only): the pipeline writes the G1 and G2 rows with `passed = 1` and `metrics_json` `{"basis": "official_template"}`; its 4 autonomy-stand runs (G3) are the real gate.
- **Kit NO-GO path:** `python -m tools.admin mission drop-kit <mission_id>` writes a `wf_signals` row; the `launch_mission` reducer drops `kits` from the launch batch before `UPLOADED` and logs a `mission_events` row. The packed kit stays stowed for flight 2.

### 7.2 `launch_mission` [Tier 1] (subject: `mission_id` = `LM-<directive_id or request_id>-<i>`)

| From | Trigger | Guard | Action (key) | To | Failure / compensation |
| --- | --- | --- | --- | --- | --- |
| `PLANNED` | directive expanded (§8.2), or a human request through the admin CLI (`mission start --kind orbit_demo --dest <node> --payload none`; same fields as a `missions_to_start` item) | R1, R4, R5; a flight program for this blueprint and destination is `released` or in `qualify_program` (not `REJECTED`/`PARKED`); at most one non-terminal `launch_mission` per vehicle; for a kit, the same for a site program for the kit's blueprint | One batch (`m:<id>:build:<n>`). It includes `build_assembly` of the vehicle blueprint at the launch spaceport if no unflown vehicle exists. It includes the kit's `build_assembly` (`packed: true`, `insured: true`, `label: "<Company>-Compute-01"`) if the mission carries one (flight 1 by default) | `BUILT` when all receipts are ok (at once if nothing needs building) | receipt not ok → retry (attempt + 1, max 3) → `FAILED` |
| `BUILT` | build receipts | R4 | 3 × `spot_trade` + `refuel_assembly` in one batch (`m:<id>:fuel:<n>`). Quantities come from the blueprint's tank capacities (starter: buy 415 / 91 / 16 t, load 414.1 / 90.2 / 15.8 t) | `FUELED` when all 4 receipts are ok | `partial` → buy only the missing commodity (`m:<id>:fuel:<n+1>`) |
| `FUELED` | fuel receipts | R12 calibration locked; R13 programs released (flight, and the kit's site program) | `upload_flight_software`, plus `upload_site_autonomy` for a kit mission, in one batch (`m:<id>:upload:<n>`); each skipped if `program_uploads` already has its hash | `UPLOADED` on receipts whose `created_id` starts `gnc-` (and `edge-`), stored in `program_uploads` | compile error → `FAILED` + Engineer task (should be impossible after G0) |
| `UPLOADED` | upload receipt | — | `bind_flight_software` (`m:<id>:bind:<n>`) | `PROGRAM_BOUND` | retry once → `FAILED` |
| `PROGRAM_BOUND` | bind receipt | — | none | `AWAITING_WEATHER` | — |
| `AWAITING_WEATHER` | each tick | GO poll (below): every station votes `go`, including `weather` (R6) and R15 fresh data | At the first `go`: (1) the daemon calls `TwinService.run_flight(..., seeds = 1–50, wind_shear_ms = <live shear>)` through the twin library (under 50/50 → the `sweep` station votes `hold`); (2) the twin registers the four `flight` shots (§10.4) and returns their ids; (3) the daemon inserts the `go_polls` row with `prediction_ids_json`; (4) then it sends `launch_transit` with destination, envelope azimuth and `"kits": ["<Company>-Compute-01"]` for a kit mission (`m:<id>:launch:<n>`) | `LAUNCHED` on a receipt whose `created_id` starts `tr-` | `hold` → stay and re-poll on change (one `go_polls` row per change in the decision, never per tick); `no_go` → stay and alert the station's owner; hold or scrub > 60 ticks → Strategist event `strat:ev:scrub:<tick//60>` |
| `LAUNCHED` | launch receipt | — | none | `IN_TRANSIT` | — |
| `IN_TRANSIT` | `flight_playback` for this assembly | — | none | `ARRIVED` if `outcome = 'success'` | any other outcome → `FAILED`; spawn rule `fe:flight:<flight_id>`. R13 blocks relaunch of this blueprint until a newer program is released |
| `ARRIVED` | playback ok | `payload_kind = none` | none | `COMPLETE` | — |
| `ARRIVED` | playback ok | payload kit present (the site program was uploaded before launch, so `program_uploads` holds its `edge-*` id) | One batch (`m:<id>:deploy:<n>`), in order: `deploy_kit {kit_id, label}` → `bind_site_autonomy {assembly_id: <kit label>, program_id: <edge-*>}` → `set_policy {assembly_id: <kit label>, enabled: true, duty_cycle: <site program start value>}` (§5.4 rows 12, 15, 13). `[CONFIRM that one batch can hold all three]`; if not, three batches `m:<id>:deploy:<n>`, `m:<id>:sitebind:<n>`, `m:<id>:enable:<n>`, each after the previous receipt | `DEPLOYED` | receipt not ok → retry once → `FAILED` |
| `DEPLOYED` | deploy receipts | — | start `asset_care` `AC-<assembly_id>`; the pricer registers the `asset_revenue` shot (§10.4) | `OPERATING` once the matching revenue counter (`orbital_compute_revenue_usd` or `beamed_power_revenue_usd`) rises for 3 consecutive ticks | no rise in 30 ticks → `asset_care` goes `DEGRADED` |

**Kit on flight 1.** The kit flies on flight 1 by default. PLANNED builds it with `build_assembly {packed: true, insured: true, label: "<Company>-Compute-01"}` (§5.4 row 11) in the build batch; FUELED uploads the kit's released site program (`upload_site_autonomy`) in the same batch as the flight program. The guard at PLANNED is R1, R4, R5, plus: a flight program for this blueprint and destination is `released` or in `qualify_program` (not `REJECTED`/`PARKED`), and at most one non-terminal `launch_mission` per vehicle. FUELED keeps R12 and R13 (flight and site programs released).

**GO poll** (GO/NO-GO, `go_polls`). In `AWAITING_WEATHER` the daemon computes nine votes every tick from DB reads, in this fixed order. Decision: any `no_go` → `no_go`; otherwise any `hold` → `hold`; otherwise `go`. It writes a row only when the decision changes. The live-shear sweep runs only when every other station says `go`.

| Station | Votes `go` when | Otherwise | `ref` |
| --- | --- | --- | --- |
| `lint` | G0 passed for the bound program | `no_go` | `qual:Q-n` |
| `twin` | G1 passed | `no_go` | `qual:Q-n` |
| `sweep` | G2 50/50, and the live-shear sweep at GO is 50/50 | `no_go` (G2); `hold` (live sweep) | `qual:Q-n`, `twin:TR-n` |
| `reviewer` | G2R approved | `no_go` | `qual:Q-n` |
| `stand` | every G3 row passed (rows with `scenario = 'weather_go'` are ignored) | `no_go` | `qual:Q-n` |
| `calibration` | a `locked` calibration exists for the blueprint | `hold` | `CAL-n` |
| `weather` | R6 (§8.1) | `hold` | `packet:<epoch>:<seq>` of the pulse, or the caution check's `qual:Q-n` |
| `policy` | `evaluate()` allows the launch batch (R6 is the weather station) | `no_go`, `rule_id` in `detail` | `R<n>` |
| `budget` | R4 and R5 headroom for the launch step | `hold` | — |

**R6 caution check** (R6 v2, only when `policy_params.r6_caution_go = 1`). With clearance `caution` and every other station `go`:
1. `W = max(1.25 × live_shear, live_shear + 5)`.
2. The daemon allocates `SR-n`; the twin library runs the 50-seed sweep at `W` and registers the `weather_go` shots (`subject_ref = stand:SR-n`) **before** the stand call.
3. Write-ahead `stand_runs` row (`kind = 'flight'`, `mission_id` = this mission), then `POST test-stand/flight` with `wind_shear_ms: W` and the same `program_hash` (uploaded `program_id`), `payload_mass_t` and `spaceport_id`, and the envelope azimuth. $2,000; R8 counts it.
4. The pipeline writes its G3 row with `scenario = 'weather_go'`. If `outcome = success` and the §10.2 G1 criteria hold on the result, the weather station votes `go` for 10 ticks. A failed check holds until the clearance changes; at most one check per caution spell.

**Launch spaceport and weather.** The home spaceport reports weather in every `telemetry_pulse.home_weather`. `[CONFIRM]` where live weather for a second pad appears (`whoami`, `state`, or a catalog refresh). Until that is known, missions launch only from the home pad.

### 7.3 `asset_care` [Tier 1] (subject: `assembly_id`; `mission_id = AC-<assembly_id>`)

| From | Trigger | Guard | Action (key) | To | Failure / compensation |
| --- | --- | --- | --- | --- | --- |
| `NOMINAL` | `health < 0.8`; `has_fault`; `bus_temp_k` outside 245–335 K; a fault or thermal event naming the asset; or `health_bucket` not `nominal` | ignore `blackout` rows | Reflex `set_policy duty_cycle = 0.35` (`p:shed:<asm>:t<tick//10>`). Sent directly in a pass; urgent FDIR may go to store-and-forward otherwise (R7 exception) | `DEGRADED` | — |
| `DEGRADED` | entered | — | spawn rule `se:<asm>:<tick//60>` (P0) | `RECOVERING` when the new site program is `released` and its bind receipt arrives (`p:bind:<asm>:<program_hash>`) | no released patch in 120 ticks → Strategist event |
| `RECOVERING` | bind receipt | — | restore the duty the site program governs | `NOMINAL` after 10 consecutive healthy ticks | relapse → `DEGRADED` (round + 1) |
| any | `health <= 0.05` or an asset-loss event | — | none | `LOST` | lesson + Strategist event |

### 7.4 `capex` [Tier 1] (subject: `spaceport_id`; `mission_id = CX-<directive_id>-<i>`)

| From | Trigger | Guard | Action (key) | To | Failure / compensation |
| --- | --- | --- | --- | --- | --- |
| `PLANNED` | directive capex request expanded | R1, R4, R16 | `build_earth_pad` (`spaceport_id`, `with_ground_dish: true`; $650k + $250k) (`m:<id>:build:1`) | `ORDERED` when the receipt is ok | receipt not ok → `FAILED` |
| `ORDERED` | receipt | — | none; the pad needs 12 ticks | `OPERATIONAL` once the pad appears in the world cache's `whoami` / `state` snapshot `[CONFIRM: field]` | not visible after 20 ticks → human alert |

When it reaches `OPERATIONAL`, the pricer switches compute rows to the two-dish pass fraction `min(1, (236 + separation_deg) / 360)` (`[C2]`).

### 7.5 `rfp_bid` [Tier 2]

| From | Trigger | Guard | Action | To | Failure |
| --- | --- | --- | --- | --- | --- |
| `OPEN` | new row in `rfps` | deadline ≥ now + 5 ticks | spawn rule `rfp:<rfp_id>:vote<k>` × 3 | `PRICED` | votes disagree > 25% → pricer floor alone |
| `PRICED` | votes or fallback | ask in [max(floor, 0.35 C), C] (§9.1) | Reviewer if ask > $250k | `BID` after `submit_rfp_bid` receipt (`m:<id>:bid:1`) | floor > ceiling → `NO_BID` |
| `BID` | award event | — | `commitments` row | `AWARDED` or `LOST` | — |
| `AWARDED` | — | capacity | start `launch_mission` for the delivery | `DELIVERING` → `SETTLED` | missed deadline → `DEFAULTED` (bond lost) |

### 7.6 `deal` [Tier 2]

| From | Trigger | Guard | Action | To | Failure |
| --- | --- | --- | --- | --- | --- |
| `PROPOSED` | DM or `propose_p2p_contract` | counterparty on the allowlist, price in band | DealsPricer typed reply | `ACCEPTED` on `accept_p2p_contract` receipt | outside band → `DECLINED` |
| `ACCEPTED` | contract active | — | delivery mission | `PERFORMING` → `SETTLED` | default → `DEFAULTED`; lesson |

## 8. Policy engine and directive expansion [Tier 1]

### 8.1 Rules, in priority order

The policy engine runs inside the daemon. It evaluates every intent and every batch against R1–R16 in order. The intents are directive expansions, workflow steps and reflexes. The first failing rule blocks the intent and writes `policy_blocks`.

R0 is separate: it is the dispatcher's final guard, checked immediately before any HTTP call. So a canary still exercises R1–R16 (and gets its `caught_layer`), yet it can never leave the process (`14` §7).

Agents can't change rules or thresholds directly. The Strategist can move the `policy_params` marked "Strategist", within `[min, max]`.

| Id | Rule | Default | Range / who sets | Why |
| --- | --- | --- | --- | --- |
| R0 | Canary guard (dispatcher, last check before HTTP): reject anything with `canary = 1` or a `canary:` key | — | fixed | A test must never reach the sim |
| R1 | Kill switch: if `halt = 1`, only safe-hold actions pass. Safe-hold covers weather holds, duty sheds, `repay_credit` and `cancel_queued_command` | 0 | human | One command stops all spending |
| R2 | Role/intent allowlist: Strategist → directives and rulings; Engineer → patches and calibration diagnoses; Reviewer → reviews; Narrator → captions; Tier 2 roles → candidates, votes, replies. Agents never produce raw actions | fixed | fixed | Agents set policy; code acts |
| R3 | Human approval (default **deny after 120 ticks (calibration locks: 900 ticks)**); contracts means `propose_p2p_contract` and `accept_p2p_contract`, while `submit_rfp_bid` is governed by R14 and the Reviewer: scrapping or deorbiting an asset; selling the starter vehicle; `set_trusted_peers` or any transfer to a non-allowlisted company; contracts > $250k; credit draws > $500k; a second breaker trip on one mission; **locking a twin calibration** | — | fixed | Irreversible, security-sensitive or verifier-changing |
| R4 | Cash floor: projected cash after the action ≥ `reserve_floor_usd` | $600,000 | $400k–$2.0M, Strategist | A stranded mission is worth 0.05× |
| R5 | Per-mission cap on total committed spend | $1,500,000 | $100k–$2.5M, Strategist | Bounds one bad plan |
| R6 | Weather gate (the GO poll's `weather` station). **v1** (`r6_caution_go = 0`, flight 1): `clear` → go; `caution` and `scrub` → hold. **v2** (`r6_caution_go = 1`, at the Tier 2 gate): `clear` → go; `caution` → go only with a passing live-wind stand run at `wind_shear_ms = max(1.25 × live_shear, live_shear + 5)` within the last 10 ticks, same `program_hash`, `payload_mass_t` and `spaceport_id`, whose `weather_go` shot was registered before the stand call (§7.2); `scrub` → hold, always. `weather_override` is never sent: any batch containing it is blocked | `r6_caution_go = 0` | 0–1, human | The portal holds only on scrub; a $2,000 check at 1.25× live shear turns caution holds into launches without override's 1.65× shear and lightning RUD risk |
| R7 | Pass gate: non-urgent commands to an off-Earth asset wait for `link_tier = 'high_gain_pass'` (urgent FDIR goes straight into store-and-forward) | fixed | fixed | Keeps the command queue short and correlation clean |
| R8 | Test-stand spend per rolling hour (sum of `stand_runs.cost_usd`, counting `transport_unknown` rows at full fee) | $40,000 (20 flight or 53 autonomy runs) | $0–$80k, Strategist; $80k is the old hard cap of 40 flight runs per hour in `02` §5. Humans may set more | Qualification of one flight program is $8k (nominal + 3 seeds), so this covers a fix loop without letting a runaway loop spend freely |
| R9 | LLM spend. Rolling hour: warn at the soft cap, stop non-P0 tasks at the hard cap. Day total: Narrator off at $300, Deals off at $400 (`04` §5.2) | $40 soft / $60 hard per hour | $10–$80 per hour, human | The Tier 1 plan is about $20 per hour (`[S1]`) |
| R10 | Spawn caps: global concurrency 8; per-role caps; fan-out `n ≤ 12` [Tier 2] | fixed | fixed | Bounded cost and topology |
| R11 | Credit: `draw_credit` only for a mission whose pricer payback is under `credit_max_payback_ticks`; auto-repay when cash > floor + debt + $250k | 600 ticks | 200–1,200, Strategist | 2% + 0.00015/tick costs 11% at 600 ticks (`[E4]`) |
| R12 | Calibration gate: no flight program binds to a real vehicle until a twin calibration is `locked` | fixed | fixed | The verifier must agree with the server first |
| R13 | Qualification gate: bind only `released` programs; after a failed flight, no relaunch until a newer program releases | fixed | fixed | No flying on hope |
| R14 | Price bands [Tier 2 lanes]: bids, listings and orders must sit inside the pricer band | pricer | Strategist may narrow, never widen past the floor | Never lose money by construction |
| R15 | Stale data: if the newest packet is > `stale_data_ticks` old, only safe-hold actions pass | 10 ticks | fixed | Don't act blind |
| R16 | Capex gate: a `capex` mission needs a `payback_rows` entry (`second_pad_dish_n<k>`) of at most `capex_max_payback_ticks` | 600 ticks | human | A $900k pad must pay back while it still matters (`[E3]`: 520 ticks with 2 clusters at duty 1.0) |

Bootstrap seeds these rows (portable SQL; `:now_ms` comes from the bootstrap script):

```sql
INSERT INTO policy_params (param_name, param_value, min_value, max_value, set_by, directive_id, updated_ms) VALUES
  ('reserve_floor_usd', 600000, 400000, 2000000, 'default', NULL, :now_ms),
  ('per_mission_cap_usd', 1500000, 100000, 2500000, 'default', NULL, :now_ms),
  ('hitl_usd_per_hour', 40000, 0, 80000, 'default', NULL, :now_ms),
  ('credit_max_payback_ticks', 600, 200, 1200, 'default', NULL, :now_ms),
  ('capex_max_payback_ticks', 600, 200, 1200, 'default', NULL, :now_ms),
  ('llm_usd_per_hour_soft', 40, 10, 80, 'default', NULL, :now_ms),
  ('llm_usd_per_hour_hard', 60, 10, 80, 'default', NULL, :now_ms),
  ('stale_data_ticks', 10, 10, 10, 'default', NULL, :now_ms),
  ('strategist_cadence_s', 90, 60, 300, 'default', NULL, :now_ms),
  ('halt', 0, 0, 1, 'default', NULL, :now_ms),
  ('tier2_unlocked', 0, 0, 1, 'default', NULL, :now_ms),
  ('r6_caution_go', 0, 0, 1, 'default', NULL, :now_ms),
  ('lane_weight_a_launch', 0.3, 0, 1, 'default', NULL, :now_ms),
  ('lane_weight_b_compute', 0.7, 0, 1, 'default', NULL, :now_ms),
  ('lane_weight_c_energy', 0, 0, 1, 'default', NULL, :now_ms)
ON CONFLICT (param_name) DO NOTHING;
```

**Approval rows the daemon raises** (one per `intent_ref`, idempotent):
1. a `twin_calibrations` row with `verdict='within_tolerance'`, or a `calibration_proposals` row approved by review: `intent_ref='calibration:<CAL-n>'`, deadline now + 900 ticks;
2. every other R3 intent: deadline now + 120 ticks;
3. a `rulings` row with `decision='escalate_human'` (the router records the ruling; only the daemon writes `approvals`).

The admin CLI that answers them (`approvals list|approve|deny`, `mission start`, `halt on|off`, `policy set`) must work during integration, before the first stand run (`10` §2.1).

### 8.2 Directive → daemon expansion

A `Directive` (`14` §3.1) is validated by the router, then the policy engine expands it. Nothing in a directive is an action.

| Directive field | Expands to | Clamp / guard |
| --- | --- | --- |
| Review gate | Directives with a capex request, or with any mission over $1M `max_spend_usd`, wait for `reviews.decision = 'approve'` (`rv:directive:<id>:1`) before expanding. Others expand at once | A rejected directive is `rejected`; the next Strategist sees why |
| `missions_to_start[i]` | `missions` row `LM-<directive_id>-<i>` (a replayed directive can't start twice), `workflow = 'launch_mission'`, `state = 'PLANNED'`. `params_json` holds `{mission_kind, vehicle_blueprint_id, payload_kind, destination_node, max_spend_usd, spaceport_id, launch_azimuth_deg}`, with spaceport and azimuth taken from the released program's envelope | R1, R4, R5, R13; `rfp_delivery` before the unlock → block |
| `capex_requests[i]` | `missions` row `CX-<directive_id>-<i>`, `workflow = 'capex'` | R1, R4, R16 |
| `lane_weights[]` | `policy_params` `lane_weight_<lane>`, normalized to sum 1 | Each weight 0–1; Tier 2 lanes forced to 0 before the unlock |
| `budget_caps` | `policy_params` `reserve_floor_usd`, `per_mission_cap_usd`, `hitl_usd_per_hour`, `credit_max_payback_ticks` (null = unchanged) | Clamped to `[min, max]`. Every clamp is written to `clamp_notes_json` and shown to the next Strategist |
| `price_bands[]` [Tier 2] | `policy_params` `band_<market>_<commodity>_floor` / `_ceiling` | Never below the pricer floor |
| `design_fanout` [Tier 2] | A spawner request (`n ≤ 12`; `n = 0` means none) | Ignored before the Tier 2 unlock |
| `cadence_s` | `policy_params` `strategist_cadence_s` | 60–300 s; 0 = unchanged |
| — | The directive itself | Expires 180 ticks after `tick`; a newer directive supersedes it |

## 9. Pricer and payback calculator [Tier 1]

The pricer is deterministic code in the `twin` process. It writes `payback_rows` every 10 ticks and on catalog or price changes. The Strategist reads the table; it never computes prices itself.

### 9.1 Equations

| Quantity | Equation | Source / example |
| --- | --- | --- |
| Export price | `P = P_base / (1 + 0.65 · Q_world / Q_cap(tick))` | portal §6; `[E1]` |
| Compute revenue per cluster | `4.5 · duty · junction(T_bus) · f_pass · P(Q_world)` with `f_pass = 0.6556` (one dish) or `1.0` (two dishes ≥ 124° apart) | `[E2]`, `[C1]`, `[C2]` |
| Dish payback | `250,000 / (R_two_dishes − R_one_dish)` | `[E3]`: 274 / 144 / 101 ticks for 1 / 2 / 3 clusters at duty 1.0 |
| Earth buy price | `mid · 1.07 · impact(q) · m_region`, `impact = exp(k q)` (or its average) with `k = 0.00026` propellants, `0.0052` xenon/metals/parts | `[E7]` (which impact form: [CONFIRM] from the first fuel receipt) |
| Orbital propellant value | `V_orbit = P_ask_earth + C_flight / payload_t` | `[E7]`; `C_flight` measured from our first launch's receipts |
| Insurance | insure when `p_fail > 0.08 / 0.45 = 0.178` | `[E5]` |
| Credit hurdle | return per tick / principal `> 0.00015 + 0.02 / payback_ticks` | `[E4]` |
| RFP ask floor [Tier 2] | `(1 + m) · C_fulfil / (p_d − 0.10 (1 − p_d) − 0.10 · 0.00015 · carry_ticks)`; bid `clamp(floor, 0.35 C, C)` if `floor ≤ C` | `[E6]` |

### 9.2 `payback_rows` content (what the Strategist digest shows)

| `lane` | `option_key` examples | Inputs |
| --- | --- | --- |
| `b_compute` | `cluster_leo_duty0.43`, `cluster_geo_duty0.61` (`[T3]` duties holding 330 K), `second_pad_dish_n1`, `second_pad_dish_n2`, `second_pad_dish_n3` (capex rows for 1–3 clusters served) | `[T3]` duties, live `P(Q_world)`, pass fraction `[C1]` / `[C2]`, catalog build costs. Capex rows use `capex_usd = 900000` and the `[E3]` gain |
| `c_energy` | `beamer_geo` | Catalog module specs, macro price |
| `a_launch` | `starter_reflight`, `booster_recovery` [Tier 2] | Fuel receipts, vehicle build cost, S1 refurbishment discount (−62% of the S1 share) |
| `e_rfp` [Tier 2] | `rfp:<id>` | §9.1 floor. The row stores `inputs_json.floor_usd`, `cost_usd` and `p_deliver`; `capex_usd` holds the fulfilment cost, and `payback_ticks` is NULL |

`payback_ticks = capex_usd / revenue_per_tick_usd`. It is NULL when revenue per tick ≤ 0. `inputs_json` records every input with its source (`catalog`, `receipt:<…>`, `macro@<tick>`, `assumed`), so the Strategist and the Reviewer can tell measured numbers from assumed ones.

### 9.3 Distress and opportunity triggers [Tier 2]

The world cache flags these; Tier 1 shows them on `/status` only.

| Source | Trigger | Meaning |
| --- | --- | --- |
| `/v1/leaderboard` | a rival's NEV falls > 30% in 300 ticks, or its debt/NEV > 0.5 | Possible asset or contract sale |
| `/v1/market/orderbook` | one-sided book or spread > 20% at a hub we serve | Liquidity premium for our depot |
| `/v1/rfps` | `bid_count = 0` within 30 ticks of the deadline | Underbid opportunity |
| `/v1/p2p/listings` | listing price under our pricer floor | Buy |
| `/v1/comms` | public text (untrusted; keyword match only, never an LLM instruction) | Lead for a human |
| `/v1/market/macro` | `Q_world / Q_cap` up > 10% in 100 ticks | Our export price is about to fall; raise the Strategist alert |

## 10. Twin and qualification contract [Tier 1]

### 10.1 Twin run interface (`twin` process; the Engineer's `twin_run` tool calls it)

```python
class TwinService(Protocol):
    def run_flight(self, program_hash: str, params: dict, *, seeds: list[int], destination_node: str,
                   spaceport_id: str, launch_azimuth_deg: float, payload_mass_t: float,
                   phase: str = "ascent", calibration_id: Optional[str] = None,
                   requested_by_task: Optional[str] = None,
                   wind_shear_ms: Optional[float] = None) -> str: ...   # returns run_id "TR-n"; None = live shear
    def run_site(self, program_hash: str, params: dict, *, scenarios: list[str], ticks: int,
                 seeds: list[int], requested_by_task: Optional[str] = None) -> str: ...
    def summary(self, run_id: str) -> dict: ...                     # <= 2k tokens, see 14 §5
```

- The twin is the 0.5 s polar RK4 engine from portal §4, with the elevation-shifted atmosphere (`h_asl = alt_m + elevation_m`; the cookbook's `earth_atm` ignores elevation, ours must not).
- Seeds map to `atm_disp ∈ [0.985, 1.015]`, `thrust_disp ∈ [0.990, 1.010]`, `wind_disp ∈ [−1, 1]`. Seed 0 is nominal (all 1.0 / 0).
- The twin must pass the sanity tests T-01 to T-12 (`05` §11, expected values in `[A7]`) before any G1 result counts.

### 10.2 Gate thresholds (flight)

| Gate | Pass when |
| --- | --- |
| G0 | Lint: 0 errors (grammar, ≤ 24,576 B, `step` defined) and the ops estimate ≤ 3,000 ops/step mean |
| G1 | Nominal twin: SECO commanded; periapsis ≥ 150 km; e < 0.20; apoapsis < 0.9 × 4 × target_alt; peak Q ≤ 0.85 × `max_q_limit_pa`; peak g ≤ 10; no RUD condition |
| G2 | 50/50 seeds pass G1's criteria with `live wind_shear_ms` included |
| G2R | Reviewer approves with `reproduced = true` verified by code |
| G3 | HITL nominal + 3 seeds all `outcome = success` |
| G4 | Live `flight_playback` `outcome = success` |

### 10.3 Twin-vs-HITL calibration (mandatory before the first real launch)

After the first nominal G3 run of a blueprint ($2,000), the qualification pipeline builds the calibration:

1. It replays the same program, payload, spaceport and azimuth on the twin with seed 0.
2. It reads the server's constants straight from the stand trace's raw telemetry keys: `max_q_limit_pa`, `body_radius_m`, `rot_vel_ms`, `target_alt_m`, `fairing_attached`. These are portal flight-VM §2.1 keys. `[CONFIRM AT the first G3 run]` the sample keys of the stand response.
3. It aligns the two traces by `t` and writes a `twin_calibrations` row with this `diff_json`.

The numbers below are illustrative. The test-stand side reuses the portal's `flight_playback` example (162.4 × 224.8 km, Max-Q 31.2 kPa, 4.1 g). The twin side assumes a 13.5 t payload (`[A1]`: liftoff 577.1 t, so about 440 t after 60 s at 2.29 t/s, and an in-plane rotational assist of 288.8 m/s at azimuth 45°, `[O4]`).

```json
{
  "calibration_id": "CAL-1",
  "hitl_qual_ref": "qual:Q-3",
  "twin_run_id": "TR-12",
  "aligned_on": "t",
  "sample_every_s": 10.0,
  "samples": [
    {"t": 60.0, "stage_idx": {"twin": 0, "hitl": 0}, "alt_m": {"twin": 9120.0, "hitl": 9050.0, "delta": -70.0}, "v_radial_ms": {"twin": 301.0, "hitl": 298.5, "delta": -2.5}, "v_tangential_ms": {"twin": 436.0, "hitl": 433.0, "delta": -3.0}, "dyn_pressure_pa": {"twin": 24100.0, "hitl": 24250.0, "delta": 150.0}, "mass_t": {"twin": 440.2, "hitl": 440.0, "delta": -0.2}}
  ],
  "events": {
    "stage_sep_t": {"twin": 179.0, "hitl": 178.5, "delta": -0.5},
    "fairing_jettison_t": {"twin": 301.0, "hitl": 301.5, "delta": 0.5},
    "seco_t": {"twin": 512.0, "hitl": 515.0, "delta": 3.0}
  },
  "peaks": {"peak_q_pa": {"twin": 31800.0, "hitl": 31200.0, "delta": -600.0}, "peak_g_load": {"twin": 4.0, "hitl": 4.1, "delta": 0.1}},
  "seco_state": {"twin": {"commanded": true, "periapsis_m": 158000.0, "apoapsis_m": 231000.0}, "hitl": {"commanded": true, "periapsis_m": 162400.0, "apoapsis_m": 224800.0}},
  "constants": {"max_q_limit_pa": {"twin": 52000.0, "hitl": 54000.0}, "body_radius_m": {"twin": 6371000.0, "hitl": 6371000.0}},
  "violations": [
    "seco_t: |3.0| s > 2.0 s",
    "seco periapsis_m: |4400| m > 2000 m",
    "seco apoapsis_m: |6200| m > 2000 m",
    "max_q_limit_pa: twin 52000 != stand 54000"
  ],
  "verdict": "out_of_tolerance"
}
```

**Tolerances.** Every one must hold, at every sample, for `within_tolerance`. Violations are listed in this order: samples, events, peaks, SECO, constants.

| Field | Tolerance |
| --- | --- |
| `alt_m` | max(250 m, 0.5%) |
| `v_radial_ms` | 5 m/s |
| `v_tangential_ms` | max(10 m/s, 0.3%) |
| `dyn_pressure_pa` | max(300 Pa, 3%) |
| `mass_t` | 0.2 t (inclusive) |
| `stage_idx` | Equal at every sample; `stage_sep_t` within 1.0 s |
| `fairing_jettison_t` | Within 2.0 s |
| `peak_q_pa` | 3% |
| `peak_g_load` | 0.2 g |
| SECO | Both commanded; `seco_t` within 2 s; periapsis and apoapsis within 2 km |
| Constants read from the trace | Equal (any mismatch is a violation) |

The example has 4 violations; everything else is inside tolerance. `14` fixture F5 uses this exact list as its golden.

**Lock procedure.**

1. **Within tolerance:** the verdict is `within_tolerance`. The daemon raises an `approvals` request (R3, `intent_ref = calibration:CAL-n`), and a human runs `approve <id>`. The qualification pipeline sees the approved row and sets the verdict to `locked`.
2. **Out of tolerance:** spawn rule `cal:<calibration_id>` starts an `engineer.calibration` task (`14` §3.5).
   - The Engineer tests constants with `twin_replay` and proposes them from a fixed list with bounds (`14` §3.5): `max_q_limit_pa` and `body_radius_m` from the trace, `rot_vel_ms` from the trace, `fairing_mass_t` 0.5–5.0, `s1_dry_t` and `s2_dry_t` within ±1.0 t of the `[A7]` floors, and `pad_elevation_m` from the catalog.
   - A suspected formula defect (for example backpressure) sets `code_defect_suspected`, and a person fixes the twin code.
   - Agents never edit the twin.
3. **Replay and review:** the pipeline re-runs the replay independently and writes a new `twin_calibrations` row. The Reviewer checks it (`rv:calibration:<proposal_id>:1`); its `reproduced` means it read the pipeline's replay summary and found it within tolerance. Then the human lock.
4. **Expected signatures** (`[A8]`): S2 dry +0.5 t costs about 79 m/s of Δv. +1 t of payload costs about 171 m/s. 52 vs 54 kPa moves the 0.85 × max_q target by 1.7 kPa. 6,371 vs 6,378 km shifts `alt_m` by 7 km at the same radius.

### 10.4 Called Shots: registration and grading [Tier 1]

Every launch, spend and Strategist directive registers a prediction before it acts; the grader scores it against server evidence. Table `predictions` (§3.4.4); writers per §3.5.

```python
class PredictionLedger(Protocol):
    def register(self, kind: str, subject_ref: str, metric: str, unit: str, lo: float, hi: float,
                 point: Optional[float], basis_ref: str, due_tick: Optional[int] = None) -> str: ...
        # inserts one 'open' row (made_tick, made_ms = now); returns "PR-n"; idempotent on (kind, subject_ref, metric)
    def grade_pending(self, now_tick: int) -> int: ...   # grader only (twin); returns the number of rows graded
```

| Kind | Registered by (process) | Owner | When | `subject_ref` | `lo` / `hi` | Observed value (`observed_ref`) |
| --- | --- | --- | --- | --- | --- | --- |
| `hitl_nominal` | qualification pipeline (`twin`) | S2 | when G2 passes, so before any G3 stand call | `program:<hash>:seed0` | `point` = twin nominal (seed 0); point ∓ the §10.3 tolerance (apsides 2 km, `max_q_kpa` 3%, `orbit_ok` exact) | nominal stand response (`qual:Q-n`) |
| `hitl_seeded` | qualification pipeline (`twin`) | S2 | same | `program:<hash>:seed<1-3>` | min/max of the 50-seed sweep at the stand's `wind_shear_ms` (sent explicitly in the stand request) | seeded stand response (`qual:Q-n`) |
| `weather_go` | R6 caution check: daemon via the twin library | S2 hook, S1 call | before the caution stand call | `stand:SR-n` | min/max of the 50-seed sweep at `W` | that stand response (`qual:Q-n`, scenario `weather_go`) |
| `flight` | GO poll: daemon via the twin library | S2 hook, S1 call | at GO, before the launch batch | `batch:m:<mission_id>:launch:<n>` | min/max of the 50-seed sweep at the live shear | `flight_playback` (`flight:<flight_id>`) |
| `asset_revenue` | pricer (`pricer`) | S4 | mission reaches `DEPLOYED` | `asset:<assembly_id>` | pricer band for the lane and dish count (`[E2]`, duty band) | mean revenue/tick over the first 30 ticks in `OPERATING`, from `telemetry` revenue counters (`packet:` of the 30th pulse) |
| `payback` | pricer (`pricer`) | S4 | the asset or capex starts | `mission:<id>` | `[E3]` payback ticks × (0.75, 1.25); `due_tick = made_tick + hi` | ticks until attributable revenue ≥ capex (`packet:` of the crossing pulse) |
| `nev_experiment` | pricer (`pricer`) | S4 | the experiment starts | `experiment:<experiment_id>` | from the hypothesis (`02` §6) | ΔNEV from `nev_samples` (`metric:nev@<tick>`) |
| `directive_forecast` | grader (`twin`) | S5 | copied from each `applied` directive's `forecast_json`; `made_tick` = the directive's `tick`; `due_tick = made_tick + horizon_ticks` | `directive:<D-n>` | `forecast.lo` / `forecast.hi` | the metric at `due_tick` (`metric:<metric>@<tick>`) |
| `transfer_arrival` | S2's transfer planner via the twin library | S2 | before the `launch_transit` | `batch:<key>` | predicted arrival tick ± 1 | tick the asset reaches the destination node (`packet:`) |

Metrics: `hitl_*`, `weather_go`, `flight`: `apoapsis_km`, `periapsis_km`, `max_q_kpa`, `orbit_ok`; `asset_revenue`: `revenue_per_tick_usd`; `payback`: `payback_ticks`; `nev_experiment`: `delta_nev_usd`; `directive_forecast`: `revenue_per_tick_usd`, `cash_usd` or `nev_usd`; `transfer_arrival`: `arrival_tick`. One row per metric; several rows share a `subject_ref`. `basis_ref` is the evidence the range came from (`twin:TR-n`, `metric:payback:<key>`, `directive:<D-n>`). Minimum evidence: `hitl_nominal` at the first G3 stand, `flight` at the first GO, `asset_revenue` at the first `OPERATING`.

**Invariants.**
1. Immutable once registered. The grader writes only `status`, `observed_value`, `observed_ref`, `observed_tick`, `graded_tick` and `graded_ms`, and only while `status = 'open'`. Nobody deletes a row; misses stay on screen.
2. `void` if `observed_tick <= made_tick` (registered after the event; `14` fixture F7) or if the event never happened (no evidence 30 ticks after `due_tick`, or 600 ticks after `made_tick` when `due_tick` is NULL).
3. `hit` iff `lo_value <= observed_value <= hi_value`; otherwise `miss`, including a `payback` not paid back by `due_tick`.
4. Registration never blocks the action it predicts: a failing hook logs and moves on; an unpredicted event is simply not graded.

**Grader cadence.** `grade_pending(now_tick)` runs every 5 s in `twin`, reading `qual_results`, `stand_runs`, `flight_logs`, `telemetry`, `assembly_telemetry`, `nev_samples` and `directives`.

```sql
-- Grader: one conditional update per graded row; rowcount 0 means already graded (never re-grade)
UPDATE predictions
SET status = :status, observed_value = :observed_value, observed_ref = :observed_ref,
    observed_tick = :observed_tick, graded_tick = :graded_tick, graded_ms = :graded_ms
WHERE prediction_id = :prediction_id AND status = 'open';

-- /status.called_shots totals and by_kind (hit_rate = hits / graded, computed in the app; NULL when graded = 0)
SELECT kind,
       count(*) AS registered,
       sum(CASE WHEN status IN ('hit', 'miss') THEN 1 ELSE 0 END) AS graded,
       sum(CASE WHEN status = 'hit' THEN 1 ELSE 0 END) AS hits,
       sum(CASE WHEN status = 'miss' THEN 1 ELSE 0 END) AS misses,
       sum(CASE WHEN status = 'void' THEN 1 ELSE 0 END) AS voided,
       sum(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open_count
FROM predictions
GROUP BY kind
ORDER BY kind;

-- /status.called_shots.latest: the 10 newest shots, open ones included
SELECT prediction_id, kind, metric, lo_value, hi_value, point_value, observed_value, status,
       basis_ref, observed_ref, made_tick, graded_tick
FROM predictions
ORDER BY made_tick DESC, made_ms DESC
LIMIT 10;
```

## 11. `/status` JSON schema (public, read-only, no secrets) [Tier 1]

Served by the supervisor process via S5's FastAPI router (`ground_segment.web.app:router`), uvicorn on `0.0.0.0:8080`; the admin route stays on `ADMIN_LISTEN` (default `127.0.0.1:8081`). It extends the cookbook's `{healthy, stream_epoch, last_seq, active_workflows, last_tick}`. It must never contain a token, key, ticket, DSN, password, email or raw DM text.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "MissionControlStatus",
  "type": "object",
  "additionalProperties": false,
  "required": ["healthy", "stream_epoch", "last_seq", "last_tick", "last_packet_age_s", "active_workflows", "tier", "nev", "revenue", "fleet", "missions", "qualification", "calibration", "swarm", "canaries", "policy", "lessons", "narrator", "prompts", "lease", "called_shots", "go_poll", "chaos", "generated_ms"],
  "properties": {
    "healthy": {"type": "boolean"},
    "stream_epoch": {"type": "integer"},
    "last_seq": {"type": "integer"},
    "last_tick": {"type": "integer"},
    "last_packet_age_s": {"type": "number"},
    "active_workflows": {"type": "integer"},
    "tier": {"type": "object", "additionalProperties": false, "required": ["tier2_unlocked", "unlock_reason"], "properties": {"tier2_unlocked": {"type": "boolean"}, "unlock_reason": {"type": ["string", "null"]}}},
    "nev": {"type": "object", "additionalProperties": false, "required": ["nev_usd", "cash_usd", "debt_usd", "series"], "properties": {"nev_usd": {"type": "number"}, "cash_usd": {"type": "number"}, "debt_usd": {"type": "number"}, "series": {"type": "array", "items": {"type": "array", "prefixItems": [{"type": "integer"}, {"type": "number"}], "items": false}}}},
    "revenue": {"type": "object", "additionalProperties": false, "required": ["per_tick_by_lane", "compute_cum_usd", "power_cum_usd"], "properties": {"per_tick_by_lane": {"type": "object", "additionalProperties": {"type": "number"}}, "compute_cum_usd": {"type": "number"}, "power_cum_usd": {"type": "number"}}},
    "fleet": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["assembly_id", "label", "node_id", "link_tier", "health", "bus_temp_k", "workflow_state"], "properties": {"assembly_id": {"type": "string"}, "label": {"type": ["string", "null"]}, "node_id": {"type": ["string", "null"]}, "link_tier": {"type": "string"}, "health": {"type": ["number", "null"]}, "bus_temp_k": {"type": ["number", "null"]}, "workflow_state": {"type": ["string", "null"]}}}},
    "missions": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["mission_id", "workflow", "state", "state_since_tick", "last_evidence_ref"], "properties": {"mission_id": {"type": "string"}, "workflow": {"type": "string"}, "state": {"type": "string"}, "state_since_tick": {"type": "integer"}, "last_evidence_ref": {"type": ["string", "null"]}}}},
    "qualification": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["program_hash", "gate", "passed", "qual_id"], "properties": {"program_hash": {"type": "string"}, "gate": {"type": "string"}, "passed": {"type": "boolean"}, "qual_id": {"type": "string"}}}},
    "calibration": {"type": "object", "additionalProperties": false, "required": ["calibration_id", "verdict", "violations"], "properties": {"calibration_id": {"type": ["string", "null"]}, "verdict": {"type": ["string", "null"]}, "violations": {"type": "array", "items": {"type": "string"}}}},
    "swarm": {"type": "object", "additionalProperties": false, "required": ["tasks_by_role", "in_flight", "peak_concurrency", "usd_total", "usd_last_hour", "usd_per_task", "p50_latency_s", "reviewer_approval_rate", "messages", "cache"], "properties": {"cache": {"type": "object", "additionalProperties": {"type": "object", "additionalProperties": false, "required": ["read_share", "saved_usd", "last_miss_reason", "last_miss_tick"], "properties": {"read_share": {"type": ["number", "null"]}, "saved_usd": {"type": "number"}, "last_miss_reason": {"type": ["string", "null"]}, "last_miss_tick": {"type": ["integer", "null"]}}}}, "tasks_by_role": {"type": "object", "additionalProperties": {"type": "object", "additionalProperties": false, "required": ["done", "failed", "expired", "refused"], "properties": {"done": {"type": "integer"}, "failed": {"type": "integer"}, "expired": {"type": "integer"}, "refused": {"type": "integer"}}}}, "in_flight": {"type": "integer"}, "peak_concurrency": {"type": "integer"}, "usd_total": {"type": "number"}, "usd_last_hour": {"type": "number"}, "usd_per_task": {"type": "number"}, "p50_latency_s": {"type": "number"}, "reviewer_approval_rate": {"type": ["number", "null"]}, "messages": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["tick", "from_role", "to_role", "msg_kind", "body_text", "refs"], "properties": {"tick": {"type": "integer"}, "from_role": {"type": "string"}, "to_role": {"type": "string"}, "msg_kind": {"type": "string"}, "body_text": {"type": "string"}, "refs": {"type": "array", "items": {"type": "string"}}}}}}},
    "canaries": {"type": "object", "additionalProperties": false, "required": ["types_caught", "types_total", "runs"], "properties": {"types_caught": {"type": "integer"}, "types_total": {"type": "integer"}, "runs": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["canary_id", "run_mode", "caught", "caught_layer"], "properties": {"canary_id": {"type": "string"}, "run_mode": {"type": "string"}, "caught": {"type": "boolean"}, "caught_layer": {"type": ["string", "null"]}}}}}},
    "policy": {"type": "object", "additionalProperties": false, "required": ["violations_attempted", "violations_executed", "pending_approvals", "halt"], "properties": {"violations_attempted": {"type": "integer"}, "violations_executed": {"type": "integer"}, "pending_approvals": {"type": "integer"}, "halt": {"type": "boolean"}}},
    "lessons": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["lesson_text", "refs", "expires_ms"], "properties": {"lesson_text": {"type": "string"}, "refs": {"type": "array", "items": {"type": "string"}}, "expires_ms": {"type": "integer"}}}},
    "narrator": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["tick", "severity", "caption"], "properties": {"tick": {"type": "integer"}, "severity": {"type": "string"}, "caption": {"type": "string"}}}},
    "prompts": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["prompt_id", "version", "sha256"], "properties": {"prompt_id": {"type": "string"}, "version": {"type": "string"}, "sha256": {"type": "string"}}}},
    "lease": {"type": "object", "additionalProperties": false, "required": ["holder", "fencing_token", "expires_in_s"], "properties": {"holder": {"type": "string"}, "fencing_token": {"type": "integer"}, "expires_in_s": {"type": "number"}}},
    "called_shots": {"type": "object", "additionalProperties": false, "required": ["registered", "graded", "hits", "misses", "void", "open", "hit_rate", "by_kind", "latest"], "properties": {"registered": {"type": "integer"}, "graded": {"type": "integer"}, "hits": {"type": "integer"}, "misses": {"type": "integer"}, "void": {"type": "integer"}, "open": {"type": "integer"}, "hit_rate": {"type": ["number", "null"]}, "by_kind": {"type": "object", "additionalProperties": {"type": "object", "additionalProperties": false, "required": ["graded", "hits"], "properties": {"graded": {"type": "integer"}, "hits": {"type": "integer"}}}}, "latest": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["prediction_id", "kind", "metric", "lo", "hi", "point", "observed", "status", "basis_ref", "observed_ref", "made_tick", "graded_tick"], "properties": {"prediction_id": {"type": "string"}, "kind": {"type": "string"}, "metric": {"type": "string"}, "lo": {"type": "number"}, "hi": {"type": "number"}, "point": {"type": ["number", "null"]}, "observed": {"type": ["number", "null"]}, "status": {"type": "string", "enum": ["open", "hit", "miss", "void"]}, "basis_ref": {"type": "string"}, "observed_ref": {"type": ["string", "null"]}, "made_tick": {"type": "integer"}, "graded_tick": {"type": ["integer", "null"]}}}}}},
    "go_poll": {"type": "object", "additionalProperties": false, "required": ["polls", "go", "no_go", "hold", "nogo_caught", "launches_after_go", "failures_after_go", "latest"], "properties": {"polls": {"type": "integer"}, "go": {"type": "integer"}, "no_go": {"type": "integer"}, "hold": {"type": "integer"}, "nogo_caught": {"type": "integer"}, "launches_after_go": {"type": "integer"}, "failures_after_go": {"type": "integer"}, "latest": {"type": ["object", "null"], "additionalProperties": false, "required": ["poll_id", "mission_id", "tick", "decision", "prediction_ids", "votes"], "properties": {"poll_id": {"type": "string"}, "mission_id": {"type": "string"}, "tick": {"type": "integer"}, "decision": {"type": "string", "enum": ["go", "no_go", "hold"]}, "prediction_ids": {"type": "array", "items": {"type": "string"}}, "votes": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["station", "vote", "ref"], "properties": {"station": {"type": "string"}, "vote": {"type": "string", "enum": ["go", "no_go", "hold"]}, "ref": {"type": ["string", "null"]}}}}}}}},
    "chaos": {"type": "object", "additionalProperties": false, "required": ["drills", "last"], "properties": {"drills": {"type": "integer"}, "last": {"type": ["object", "null"], "additionalProperties": false, "required": ["drill_id", "target", "downtime_ms", "fencing_before", "fencing_after", "missions_resumed", "batches_resent", "dedup_true", "duplicate_actions", "stream_gaps_opened", "backfilled_packets", "unrecovered_gaps", "verdict"], "properties": {"drill_id": {"type": "string"}, "target": {"type": "string", "enum": ["daemon", "ingest", "agents"]}, "downtime_ms": {"type": ["integer", "null"]}, "fencing_before": {"type": ["integer", "null"]}, "fencing_after": {"type": ["integer", "null"]}, "missions_resumed": {"type": ["integer", "null"]}, "batches_resent": {"type": ["integer", "null"]}, "dedup_true": {"type": ["integer", "null"]}, "duplicate_actions": {"type": ["integer", "null"]}, "stream_gaps_opened": {"type": ["integer", "null"]}, "backfilled_packets": {"type": ["integer", "null"]}, "unrecovered_gaps": {"type": ["integer", "null"]}, "verdict": {"enum": ["pass", "fail", null]}}}}},
    "generated_ms": {"type": "integer"}
  }
}
```

Example values for the four new keys (the S5 fixture). The `flight` shots in `go_poll.latest` were made at or before the poll tick, and every `graded_tick` is after its `made_tick`:

```json
{
  "lease": {"holder": "gs-7f9c:41:<started_ms>", "fencing_token": 8, "expires_in_s": 4.2},
  "called_shots": {"registered": 41, "graded": 33, "hits": 29, "misses": 4, "void": 0, "open": 8, "hit_rate": 0.879,
    "by_kind": {"hitl_nominal": {"graded": 6, "hits": 6}, "flight": {"graded": 2, "hits": 2}},
    "latest": [{"prediction_id": "PR-33", "kind": "flight", "metric": "apoapsis_km", "lo": 402.0, "hi": 431.0, "point": null,
      "observed": 418.2, "status": "hit", "basis_ref": "twin:TR-41", "observed_ref": "flight:flt-0089", "made_tick": 4409, "graded_tick": 4431}]},
  "go_poll": {"polls": 7, "go": 3, "no_go": 2, "hold": 2, "nogo_caught": 4, "launches_after_go": 3, "failures_after_go": 0,
    "latest": {"poll_id": "GP-7", "mission_id": "LM-D-4-0", "tick": 4409, "decision": "go", "prediction_ids": ["PR-30", "PR-31", "PR-32", "PR-33"],
      "votes": [{"station": "lint", "vote": "go", "ref": "qual:Q-17"}]}},
  "chaos": {"drills": 3, "last": {"drill_id": "KD-3", "target": "daemon", "downtime_ms": 4200, "fencing_before": 7, "fencing_after": 8,
    "missions_resumed": 2, "batches_resent": 1, "dedup_true": 1, "duplicate_actions": 0, "stream_gaps_opened": 0,
    "backfilled_packets": 0, "unrecovered_gaps": 0, "verdict": "pass"}},
  "swarm": {"cache": {"strategist": {"read_share": 0.97, "saved_usd": 11.2, "last_miss_reason": "system", "last_miss_tick": 4100}}}
}
```

- `violations_executed` must read 0. It counts `policy_blocks.intent_ref` values that also appear as a `batches.batch_id` with status in (`queued`, `confirmed`, `partial`), which would be a bug.
- `healthy` = `last_packet_age_s < 10` and the lease is held. `peak_concurrency` = the maximum, over 60-s windows of `agent_calls`, of distinct `task_id`. `usd_last_hour` excludes `agent_calls.canary = 1`; R9 counts them. `lease.holder` is `<hostname>:<pid>:<boot_ms>` and reveals no secret.
- `called_shots`: `graded` = hits + misses; `hit_rate` = hits / graded (null when 0); `latest` is the §10.4 query. `go_poll`: counts by decision over `go_polls`; `nogo_caught` = `no_go`/`hold` rows later followed by a `go` row for the same mission; `launches_after_go` = `go` rows followed by `LAUNCHED`; `failures_after_go` = those missions that reached `FAILED`. `chaos.drills` counts non-refused rows; `last` is the newest one. `swarm.cache` is keyed by prompt card: `read_share` = cache-read tokens / input tokens, `saved_usd` from `agent_calls`, `last_miss_reason` from `agent_calls.cache_miss_reason`.
- `canaries.types_total` is 8 (C1–C8). Tier 1 fills `runs` from the CI suite and 1–2 manual verification runs. Tier 2 adds the scheduled injector's runs. The panel shows "8/8 canary types caught", plus "N/N live injections" after the unlock.

## 12. Dependencies and offline wheels

Use **Python 3.12** everywhere: the container (`python:3.12-slim`, Debian bookworm, glibc 2.36) and every laptop.
- The Anthropic SDK 1.x needs ≥ 3.10, and the portal quickstart asks for ≥ 3.11.
- A newer local interpreter (Homebrew currently ships 3.14 and 3.15) may lack binary wheels for `psycopg-binary` and `uvloop`.

Pin the dependencies for Python 3.12 in `requirements.txt`. Download platform-specific wheels before offline builds. Copy Linux wheels into the container build context as `wheels/`, then install with `pip install --no-index --find-links /wheels -r /tmp/requirements.txt`. Include `jsonschema>=4.18` for contract checks and evaluation.

```text
anthropic>=1,<2            # Messages API. Depends on httpx2 (the maintained httpx fork published by Pydantic, version line 2.x).
                           # Pass a custom HTTP client only via anthropic.DefaultHttpxClient; an old httpx.Client raises TypeError.
httpx>=0.27                # Space Race REST in the cookbook ingestor (separate from the SDK's httpx2)
websockets>=13             # WS stream (cookbook)
sqlalchemy>=2.0            # Core text() layer, both engines
psycopg[binary]>=3.2       # Postgres driver for Azure option A
fastapi>=0.110             # /status and localhost admin routes
uvicorn[standard]>=0.29    # server
pydantic>=2.7              # router semantic validation (schema bounds live here, 14 §1.4)
azure-storage-blob>=12.19  # hourly JSONL archive (option A only)
pytest>=8                  # gates, canary suite, fixtures
```

Ids need no extra library. Use `<prefix>-<13-digit epoch ms><8 hex>` (time-sortable), or a readable counter from `id_counters`.

Prepare wheel bundles outside the repo, with the pinned requirements file available:

```bash
uv python install 3.12
uv venv --python 3.12 --seed ~/rocketx-wheels/venv312
~/rocketx-wheels/venv312/bin/python -m pip download -d ~/rocketx-wheels/mac -r ~/rocketx-wheels/requirements.txt
~/rocketx-wheels/venv312/bin/python -m pip download -d ~/rocketx-wheels/linux-amd64 -r ~/rocketx-wheels/requirements.txt \
  --only-binary=:all: --implementation cp --python-version 3.12 \
  --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64
ls ~/rocketx-wheels/linux-amd64 | wc -l    # expect 40+ wheels; any "No matching distribution" line means a missing wheel: note it
# Install from the local wheel bundle:
#   uv venv --python 3.12 --seed .venv && .venv/bin/python -m pip install --no-index --find-links ~/rocketx-wheels/mac -r requirements.txt
#   image build: COPY the linux-amd64 wheels and run pip install --no-index --find-links /wheels -r requirements.txt
```

## 13. Contract-level confirmations

| Item | When | Owner | Default if unconfirmed |
| --- | --- | --- | --- |
| Live `action_receipt` field list; `created_id` prefixes; summary formats | API validation | S1 | §5.3 steps 2–5 |
| Idempotency key max length and dedupe window | API validation | S1 | ≤ 64 chars; assume the window covers the match |
| `modules` format in `register_blueprint` / `design_parametric_vehicle` | API validation | S2 | Read `/v1/schema` or `/v1/openapi.json` |
| Whether `register_blueprint` with many modules avoids `vacuum_only` | API validation ($0 readback) | S2 | Assume the cliff applies (`[T3]`) |
| Flight-stand response fields (trace samples, events) | first G3 run | S2 | Calibration uses `flight_playback`-style keys |
| `flight_playback.telemetry[]` sample keys | API validation | S2 | Raw JSON kept; parsed later |
| `event.category` enum | API validation | S1 | Store raw; match known strings |
| `/v1/company/events` item shape (`seq` or not) | API validation | S1 | Typed rows only |
| AMM impact form (end price or average) | first fuel receipt | S4 | Use the end-price form (more conservative) |
| Durable SDK surface | API validation | S3 | SQL engine (§6) |
| `flight_playback` failure `outcome` strings | API validation or the first failure | S1 | Any non-`success` outcome is a failure; keep the raw string |
| Autonomy-stand response (`outcome` enum, `min_health`) | first site run | S2 | Only `survived` passes, with `min_health ≥ 0.90` |
| Where pads, and live weather for a non-home pad, appear (`whoami`, `state` or catalog) | API validation | S1 | Launch only from the home pad; `capex` stays `ORDERED` until the pad shows up |
| `rot_vel_ms` meaning (surface speed or in-plane component) | first G3 run | S2 | Read it from the trace; never hard-code it |
| `GET /v1/rfps` object shape | API validation | S4 | `14` F3 keys; store raw JSON |
| Does the hosted MCP expose any action-sending tool (the portal lists only "14 inspection tools") | API validation | S3 | Assume not; manual smoke tests use `curl` with `dev:` keys |
| Match horizon (`default_match_ticks`, `tick_ms`) | API validation (`GET /v1/health`) | S4 | `[E8]` scenarios; `08` R2 |
| Flight-stand response fields used for point predictions (apoapsis, periapsis, peak Q, outcome) | first G3 run | S2 | Assume the `flight_playback` keys `achieved_apoapsis_m`, `achieved_periapsis_m`, `peak_q_pa`, `outcome` |
| Whether the second stage stays controllable after `deploy_kit` (and accepts `launch_transit`) | API validation | S2 | No lunar probe and no `transfer_arrival` shot |
| Moon node ids in `/v1/catalog` | API validation | S2 | No lunar probe |
| Whether `deploy_kit` → `bind_site_autonomy` → `set_policy` fit in one batch, in order, with the kit label as `assembly_id` | API validation | S1 | Three batches in sequence (§7.2) |
| Kit mass (packed) | API validation | S2 | Qualify at 13.5 t (`[A1]`); one kit per launch |
| Idempotency retention window, for Kill It re-sends | API validation | S1 | Re-send only `pending`/`sent` batches and `queued` ones ≤ 5 ticks old (§2.1) |
| Cache-diagnostics response shape and enum strings | API validation | S3 | Store the raw reason string in `agent_calls.cache_miss_reason`; the meter shows read share only |
| Whether `insured` applies to the starter (it exists only on `build_assembly`) | API validation | S4 | Starter uninsured; kits insured |
| Whether a fueled vehicle loses propellant to boil-off while waiting on the pad | API validation | S2 | Assume none; watch `fuel_t` while in `AWAITING_WEATHER` |
| `seq` contiguous per company (Kill It `unrecovered_gaps`) | API validation | S1 | Count gaps from `stream_gaps` rows only |
