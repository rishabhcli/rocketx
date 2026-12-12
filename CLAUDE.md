# <COMPANY> ground segment: shared contract (read before writing code)
<!-- Placeholders to fill at the 10:30 huddle: company name (line above) and the Durable decision (below). -->
Contracts: research/13-contracts-and-schemas.md (cited research/13: tables, payloads, receipts, workflows, policy, /status, dependencies) and research/14-prompts-and-eval-fixtures.md (cited research/14: LLM calls, prompts, schemas, tools, canaries, fixtures). Signature features: research/15. Physics: research/05. UI: research/07. They win over anything you remember. Specs: ./simulator-specs/ (ICDs, openapi.json, schema.json) and /v1/schema. Never guess a field name.
Stack: Python 3.12; SQLAlchemy 2 Core text() with :name binds; SQLite WAL locally / on a VM, Postgres on Azure option A. Portable SQL only (research/13 §3.1): ON CONFLICT upserts, app-generated TEXT ids, INTEGER 0/1 booleans, DOUBLE PRECISION, *_json TEXT columns, tick and *_ms BIGINT, no CURRENT_TIMESTAMP, no views, explicit NULL ordering.
DB layer: ground_segment/common/db.py (get_engine, apply_schema, seed, dumps_json, now_ms, new_id, next_counter, advance_cursor, acquire_lease, lease_task). The DDL is ground_segment/common/schema.sql, generated from research/13 §3.4 by `python -m tools.extract_schema`; never hand-edit it.
Processes and secrets (research/13 §2): ingest, world and daemon hold SPACERACE_API_TOKEN; only the daemon mutates (POST /v1/company/actions and the test stands). agents holds ANTHROPIC_API_KEY and never the Space Race token. Model-written step()/step_site() runs only in the twin library's sandbox child (empty env, no network, CPU limit). Env allowlists: ground_segment/common/config.py PROCESS_ENV_ALLOWLIST.
One live actor: the daemon sends HTTP only when DISPATCH_ENABLED=1. Default 0: batches and stand runs are still written, with status 'blocked' and a policy_blocks row rule_id 'R0-dry'. Exactly one environment has 1: S1's laptop until the CP3 lease handover, then only the Azure container.
Twin library: ground_segment/twin/api.py is imported in-process (twin process, the agents tool layer, the daemon at GO). No HTTP, no queue. twin_runs and predictions rows are insert-only from any process; only the grader updates prediction grade columns.
Single writers (research/13 §3.5): never write another process's table; use the documented signal (rows the owner reads, Spawner.request, the admin route).
Names (research/13 §1): stream_packets, flight_logs, justification (<= 280 chars), roles strategist/engineer(flight|site)/reviewer/narrator, prompt cards per research/14 §0, refs qual:/flight:/receipt:<epoch>:<seq>/packet:/twin:/mission:/batch:/lesson:/metric:. Display refs pred:PR-n, poll:GP-n, drill:KD-n appear on Mission Control and traces only; agent output never contains them.
Idempotency keys (research/13 §5.2): m:<mission_id>:<step>:<attempt> | p:<reflex>:<subject>:t<tick_bucket> | dev:<name>:<n> | canary:<id>:<n>; <= 64 chars; one logical step per batch; never auto-retry register or the test stands.
Durable: DURABLE_WORKFLOW_MODE=<sql|durable>, DURABLE_GATEWAY_MODE=<direct|durable> (defaults in .env.example: sql / direct; record the team's Durable decision in docs/CHANGES.md). Workflows are reducers (research/13 §6): no workflow code sleeps.
Canaries: C1–C8 (research/14 §7), pytest marker `canary`; the target is 8/8.
Tiers: Tier 1 only until policy_params.tier2_unlocked = 1 (research/06 §7). Tier 2 code may exist behind that flag but must not run. (ground_segment/desk/ is Tier 2: it refuses to act while tier2_unlocked = 0.)
Ownership: TEAM.md maps each person and workstream (S1–S5) to the paths it owns. Write only your own paths; ask the owner for anything else. Contract changes need standup agreement plus a docs/CHANGES.md line.
Workflow: plan -> failing test -> implement -> run tests -> paste the output -> commit and push. Never claim a test passed without its output. Never print or log secrets.
Setup: python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt (offline: --no-index --find-links wheels/). Tests: .venv/bin/python -m pytest -q

## Collaboration and commits

Five people push to `main` at the same time. Small, frequent commits in separate paths rebase cleanly; a big afternoon commit does not.

- Start every session with `git pull --rebase origin main`, and run it again before every push.
- Commit at every working step: a passing test, a stub that runs, a fixed bug. Keep no more than about 30 minutes of work uncommitted.
- Push right after committing, once `make test` passes, so teammates build on current code. Never push a red `main`.
- Claude sessions: commit and push after each step that passes its tests, without waiting to be asked, then say what you pushed.
- One logical change per commit, inside your own paths. Stage files by name (`git add <path>`), never `git add -A` or `git add .`.
- Commit message: `S<n> <area>: <what changed>`, for example `S2 twin: add seeded RK4 sweep`.
- Give test files names that are unique across folders, prefixed with your area (`tests/daemon/test_daemon_lease.py`). Pytest's default import mode fails on duplicate test file names.
- Never force-push `main` or rewrite pushed commits. If a rebase conflicts in a file you don't own, stop and ask its owner instead of resolving it yourself.
- Use a branch only for risky work, and merge it to `main` within the hour.
- Never commit `.env`, tokens, keys, `data/` or `*.db`.
