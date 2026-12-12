# 06 · Ground segment execution plan

## 0. Milestones

Establish ingestion and read-only status first. Verify a single actor can advance a persisted mission, then qualify the starter vehicle and deploy the first payload. Use the [build briefs](10-build-briefs.md) alongside the [contracts](13-contracts-and-schemas.md).

## 1. Environment prerequisites

Prepare Python 3.12, a container runtime, API credentials, and persistent database storage. Verify the Azure subscription, resource group, providers, billing alerts, and deployment identity before provisioning. See the [environment setup](../resources/03-environment-setup.md).

## 2. API and provider review

Verify the simulator interface documents and actual match configuration. Check the workflow and gateway capabilities exposed by the Durable integration. Record the selected backend for each interface and the reason for any fallback.

## 3. Ownership

| Workstream | Scope |
| --- | --- |
| S1 · Infrastructure | Schema bootstrap, ingestor, supervisor, dispatcher, lease, workflow, policy and admin CLI |
| S2 · Flight | Linter, local twin, controller, qualification, test stands and calibration |
| S3 · Agents and cloud | Runtime, prompts, router, canaries and deployment |
| S4 · Economy and markets | Pricer, payload (kit) selection, NEV experiments, trading desk and the pitch |
| S5 · Mission Control and assurance | World cache, `/status`, Mission Control, prediction grader and the kit's site program |

[TEAM.md](../TEAM.md) names each workstream's owner and the paths it owns. Coordinate shared schema or interface changes in the contract before merging dependent work.

## 4. Simulator connection

A designated operator performs enrollment once and verifies connection details. Record redacted results in the operational notes.

```bash
export SPACERACE_API_URL="https://<MATCH_SERVER_FROM_DISCORD>"
# 1. Register ONCE (one person), or use a token the organizers issue (portal step 01). Never retry register.
#    Save the whole response (it holds the only copy of the token) to a private file outside any repo.
umask 077
curl -sS -X POST -H "Content-Type: application/json" -w 'HTTP %{http_code}\n' \
  -d '{"name": "<COMPANY>", "email": "<team contact email>", "members": ["<OPERATOR>"], "passcode": "<ENROLLMENT_PASSCODE>"}' \
  "$SPACERACE_API_URL/v1/register" -o ~/.spacerace-register.json
#    HTTP 4xx: nothing was created; read the file, fix the cause (passcode, name), then resend.
#    No status (connection reset): do NOT resend; ask the organizers whether the company exists.
jq '{company_id, home_spaceport_id, starting_cash}' ~/.spacerace-register.json      # prints no token
export SPACERACE_API_TOKEN="$(jq -r .token ~/.spacerace-register.json)"
umask 022    # back to the normal file mode for everything else in this shell
#    Share the token with teammates by hand into their .env (chmod 600), never into git, chat or screenshots
# 2. Identity, cash and the azimuth corridor ($0)
curl -fsSL -H "Authorization: Bearer $SPACERACE_API_TOKEN" "$SPACERACE_API_URL/v1/company/whoami" \
  | jq '{company_id, cash_usd, home_spaceport_id, home_spaceport, stream_latest_seq}'
# 3. Match horizon and clock (08 R2): the strategy depends on these
curl -fsSL "$SPACERACE_API_URL/v1/health" | jq '{tick, default_match_ticks, tick_ms, paused, registration_locked, companies}'
curl -fsSL "$SPACERACE_API_URL/v1/event" | jq '{starting_cash, sim_hours_per_tick, retention_window_ticks, registration_mode, site_password_enabled}'
# 4. Claude Code: hosted MCP (development and inspection only), then the offline ICD bundle into ./simulator-specs/
claude mcp add --transport http spacerace "$SPACERACE_API_URL/mcp" --header "Authorization: Bearer $SPACERACE_API_TOKEN"
claude mcp list
#    Then run /mcp in one session and list the spacerace tools. Deny every tool that isn't a pure read (any name containing
#    stand, test, qualif, action, launch, trade, submit or upload) in .claude/settings.local.json as mcp__spacerace__<tool>.
#    Record the tool list in the operational notes. [CONFIRM] the tool names.
mkdir -p simulator-specs && (cd simulator-specs && curl -fsSL "$SPACERACE_API_URL/sdk/quickstart.sh" | sh)
```

Step 5 is the **ICD diff** (3 minutes). The sentinels below are the constants our plan rests on. A sentinel with no matching file means that doc changed. Open it, then record the change in the operational notes and tell the owning session.

```bash
cd simulator-specs && ls -la && shasum -a 256 * > ../simulator-specs-sha256.txt
for s in "10,080" "129.6" "52,000" "14,000" "280" "6,371" "24,576" "4,000" "deny_unknown_fields" "after_seq" "retention_window_ticks" "0.00015" "1.10" "vacuum_only" "max_q_limit_pa"; do
  printf '%-24s %s\n' "$s" "$(grep -l -F -- "$s" * 2>/dev/null | tr '\n' ' ')"
done
curl -fsSL --compressed "$SPACERACE_API_URL/v1/catalog" > catalog.json && jq 'keys' catalog.json
```

**Initial interface checks** (read-only where available):

| Session | Check | Proof to paste in the operational notes |
| --- | --- | --- |
| S1 | Dedupe smoke (`13` §5.3), from a second terminal: `curl` `POST /v1/company/actions` twice with `dev:peering-smoke:1`, then `curl -s -H "Authorization: Bearer $SPACERACE_API_TOKEN" "$SPACERACE_API_URL/v1/company/stream?after_seq=<whoami.stream_latest_seq before the send>&limit=50" \| jq '.packets[] \| select(.kind=="action_receipt") \| .data \| keys'` | The second response shows `"deduplicated": true`; the real `action_receipt` field list (in the operational notes, not CLAUDE.md) |
| S2 | Corridor and azimuth: `python3 research/calc/plan_math.py azimuth --lat <lat_deg> --min-az <min> --max-az <max> --inc leo_return=<deg> --inc leo_freeflyer=<deg>`, with the inclinations taken from the catalog's `orbital_elements`. Pick the destination node and azimuth. Then the catalog: `jq` the modules for `compute_cluster`, `solar_array`, `radiator`, `battery_bank`, `frame_orbital`, and the `modules` format in `/v1/schema` | Destination + azimuth tuple (the Cape reproduces `(45.0, 288.83, 3.95)`); module masses and costs; the `vacuum_only` limits as served |
| S3 | Anthropic smoke: one raw `curl https://api.anthropic.com/v1/messages` each to `claude-haiku-5-5` and `claude-fable-5-2` (`max_tokens` 16) | Both return 200: key, model access and Fable's org requirement proven. The `agent_calls` rows come in `10` §5 |
| S4 | Starting snapshot: `whoami` NEV fields; our row on `/v1/leaderboard` with the bearer; `/v1/rfps`; `/v1/market/macro` | The NEV baseline for experiment 1 (`02` §6) |
| S5 | World cache inputs: `/v1/health` and `whoami` (the fields `/status` shows), then ONE compact `curl -s -H "Authorization: Bearer $SPACERACE_API_TOKEN" "$SPACERACE_API_URL/v1/company/telemetry" \| jq 'keys'` (rate-limited; the world cache's snapshot source, `10` §9) | The compact snapshot's top-level keys |

## 5. Phase 0 bootstrap

Merge the shared database layer, schema, policy defaults, and process configuration before dependent integration work. Start with fixture-backed tests on SQLite and PostgreSQL. Add a supervisor stub and status route before wiring the live stream. See [§0 of the build briefs](10-build-briefs.md#0-phase-0-bootstrap-gate).

## 6. Tier 1 integration

One company, one vehicle, one mission, end to end on Azure; every hop is a DB row with an id: `telemetry_pulse` → `stream_packets` + `telemetry` → Strategist directive → router → `directives` → daemon expansion → policy engine → `launch_mission` (SQL engine, Durable if available) → batch `m:<mission>:fuel:1` → 4 × `action_receipt` → `receipts` → `FUELED` → cash drops in the next `telemetry` → `/status` on Azure. The flight then extends the same mission to `COMPLETE`.

### 6.1 Checkpoints

| Checkpoint | Owner | Acceptance (command → observable) |
| --- | --- | --- |
| CP0 contract on `main` | S1 | `pytest -q tests/test_bootstrap.py` → `N passed`, then the same with `PG_TEST_URL=postgresql+psycopg://postgres:pw@localhost:5433/postgres` → `N passed` |
| CP1 packets → DB → `/status` v0, local (S1's laptop is the only `DISPATCH_ENABLED=1`) | S1, S5 | `SELECT kind, count(*), max(seq) FROM stream_packets GROUP BY kind;` twice 10 s apart → rising; `curl -s localhost:8080/status \| jq '{healthy,last_seq,last_packet_age_s}'` → `true`, rising, `< 3`; `kill -9` ingest → restart, gap query → `0` |
| CP2 the same on Azure, dispatch off | S3 | From a phone: `curl -fsS https://$FQDN/status \| jq '{healthy,last_seq,last_packet_age_s}'` twice → `last_seq` rises; `az containerapp logs show -g $RG -n $APP --tail 30` → ingest start line; 2nd Strategist `agent_calls` row has `cache_read_tok > 0` (local) |
| CP3 a directive (or `admin mission start`) → `FUELED`; money moves once | S1, S3 | `.missions[]` → `FUELED` with `receipt:` evidence; `m:LM-…:fuel:1 \| confirmed` with 4 matched `batch_actions`; `.policy.violations_executed = 0`; `kill -9` daemon + resend → `"deduplicated": true`, cash dropped once; handover → `/status.lease.holder` is Azure |
| CP4 Qualification and policy verification | S2, S3, S1 | `[.qualification[] \| select(.gate=="G3")]` → 1 row passed; `.calibration` → `CAL-1` + verdict; `approvals list` (via `az containerapp exec`) → `calibration:CAL-1`; `.swarm.tasks_by_role.strategist.done ≥ 3`; first `hitl_nominal` rows in `predictions` |
| CP5 first flight after the payload decision | S2, S1 | `.missions[] \| select(.mission_id\|startswith("LM-"))` → `COMPLETE`/`OPERATING`, `flight:` evidence; a `go_polls` row with `prediction_ids_json` before the launch; `.canaries.types_caught ≥ 4` (8 for the Tier 2 gate) |
| Tier 2 gate | all | §7 |

### 6.2 Integration order

1. Build minimal ingestion, the supervisor, fixture-backed status checks, the twin, and the agent runtime.
2. Verify the stream and status locally. Deploy the same processes with dispatch disabled.
3. Add the lease, dispatcher, admin CLI, and fuel workflow. Verify replayed actions deduplicate, then hand the actuation lease to Azure.
4. Qualify ascent and site programs. Register nominal predictions before the flight stand call, lock calibration, and run canaries against the active router.
5. Launch after clearance. Persist the readiness poll and flight prediction before the launch. Verify arrival, payload deployment, and credited revenue.

### 6.3 Launch and revenue prerequisites

Carry the kit when ascent at kit mass passes G2 and G3 nominal, the site program passes four autonomy runs, and the kit costs at most 40% of available cash. The operator can invoke `admin mission drop-kit` to proceed with an unladen first launch. Record a flight prediction at GO and an asset revenue prediction at `OPERATING`.

Defer optional narration, experimental agents, and additional market lanes when qualification or integration is blocked. Keep the Reviewer, reference and claims checks, calibration lock, and canaries active.

## 7. The Tier 2 unlock gate

Tier 2 unlocks only when **all** of these hold:

| # | Condition | Evidence |
| --- | --- | --- |
| 1 | First orbit achieved | `flight_playback` `outcome = success` (`flight:` id) |
| 2 | At least one revenue asset `OPERATING`, its counter rising for 30+ consecutive ticks | `telemetry` revenue counters; `asset_care` state |
| 3 | Canary CI 8/8 green on the current `main` (C7 via the eval harness; C8 is the router's forecast check) | `canary_results` rows with `run_mode='ci'` on **Azure**, written by `tools.canaries.record` through `az containerapp exec` |
| 4 | LLM spend ≤ $40 in the last hour, and no open P0 incident | `/status` swarm panel |
| 5 | An operator confirms the results and enables Tier 2 | `admin policy set tier2_unlocked 1`; verify `/status.tier` |

If a condition fails, stay in Tier 1 and resolve the blocker before enabling additional roles.

## 8. After the unlock

Complete the prediction grader, launch readiness view, restart verification, and R6 caution-policy checks. Keep the existing launch rules until the new evidence path is verified. Expand in this order based on remaining capacity:

1. Analyze prediction misses.
2. Add Design Bureau fan-out.
3. Add pricing votes and quarantined deal responses.
4. Schedule canary runs.
5. Evaluate additional revenue lanes and the lunar probe after their dependencies pass.

## 9. Azure deployment runbooks

**Shared variables.** Use a deployment-specific suffix. Never commit real values.

```bash
RG=rocketx-rg; LOC=$(az group show -n $RG --query location -o tsv)
SUFFIX=<4 lowercase letters or digits>
ACR=srgs${SUFFIX}; PG=srgs-pg-${SUFFIX}; SA=srgs${SUFFIX}; ENV=srgs-env; APP=srgs-app
PG_PASS="Gs$(openssl rand -hex 12)X9"     # upper + lower + digits, nothing that needs URL encoding
```

### Option A: Container Apps + PostgreSQL Flexible + Blob (default)

Provision the database and runtime while wiring the local integration. Add packet archive storage after ingestion is working.

```bash
az postgres flexible-server create -g $RG -n $PG -l $LOC --tier Burstable --sku-name Standard_B1ms \
  --storage-size 32 --version 16 --admin-user gsadmin --admin-password "$PG_PASS" --public-access 0.0.0.0 --yes
az postgres flexible-server db create -g $RG -s $PG -n gs
az acr create -g $RG -n $ACR --sku Basic --admin-enabled true
az storage account create -g $RG -n $SA -l $LOC --sku Standard_LRS
az containerapp env create -g $RG -n $ENV -l $LOC
export DB_URL="postgresql+psycopg://gsadmin:${PG_PASS}@${PG}.postgres.database.azure.com:5432/gs?sslmode=require"
```

`--public-access 0.0.0.0` lets Azure services, including Container Apps, reach the server.

The **first deploy is at CP2**, from the team repo root at a commit on `main`, with `DISPATCH_ENABLED=0`. Redeploy at each checkpoint:

```bash
TAG=$(git rev-parse --short HEAD)
rsync -a ~/rocketx-wheels/linux-amd64/ ./wheels/   # gitignored; must be inside the build context
docker build --platform linux/amd64 -t $ACR.azurecr.io/gs:$TAG.
az acr login -n $ACR && docker push $ACR.azurecr.io/gs:$TAG
az containerapp create -g $RG -n $APP --environment $ENV --image $ACR.azurecr.io/gs:$TAG \
  --registry-server $ACR.azurecr.io --registry-username $ACR \
  --registry-password "$(az acr credential show -n $ACR --query 'passwords[0].value' -o tsv)" \
  --revisions-mode single --ingress external --target-port 8080 --min-replicas 1 --max-replicas 1 --cpu 1.0 --memory 2.0Gi \
  --secrets spacerace-token="$SPACERACE_API_TOKEN" anthropic-key="$ANTHROPIC_API_KEY" db-url="$DB_URL" \
  --env-vars SPACERACE_API_URL="$SPACERACE_API_URL" SPACERACE_API_TOKEN=secretref:spacerace-token \
             ANTHROPIC_API_KEY=secretref:anthropic-key DB_URL=secretref:db-url \
             DURABLE_WORKFLOW_MODE=sql DURABLE_GATEWAY_MODE=direct DISPATCH_ENABLED=0 COMPANY_NAME="<COMPANY>"
FQDN=$(az containerapp show -g $RG -n $APP --query properties.configuration.ingress.fqdn -o tsv)
az containerapp exec -g $RG -n $APP --command "python -m tools.prompt_release --sync-from-repo --activate-pinned"   # after EVERY deploy
curl -fsS "https://$FQDN/status" | jq '{healthy, stream_epoch, last_seq, last_packet_age_s, tier}'
az containerapp logs show -g $RG -n $APP --follow          # Inspect application logs
# redeploy:  docker build/push a new TAG, then
az containerapp update -g $RG -n $APP --image $ACR.azurecr.io/gs:$TAG   # then the prompt sync again
# admin CLI inside the container (approvals, halt, unlock; the admin route is localhost-only):
az containerapp exec -g $RG -n $APP --command "python -m tools.admin approvals list"
# Kill It (operator-only local admin interface):
az containerapp exec -g $RG -n $APP --command "python -m tools.admin chaos kill daemon"
```

- **Lease handover (CP3).** Restart the laptop with `DISPATCH_ENABLED=0`, then `az containerapp update -g $RG -n $APP --set-env-vars DISPATCH_ENABLED=1`. Never point a laptop daemon at a separate database with dispatch on.
- **Single-revision mode, always.** Never traffic-split: two active revisions mean two ingestors and two daemons. The lease with fencing covers the brief overlap of a rolling deploy.
- Web binds `0.0.0.0:8080`; `ADMIN_LISTEN` defaults to `127.0.0.1:8081`.
- **Don't** put SQLite on an Azure Files volume, because WAL is unsafe on network filesystems (`04` §4).

### Option B: one Ubuntu VM + docker compose + SQLite WAL

Use it if Option A is blocked for more than 20 minutes:

```bash
az vm create -g $RG -n srgs-vm --image Ubuntu2204 --size Standard_B2s --admin-username azureuser --generate-ssh-keys --public-ip-sku Standard
az vm open-port -g $RG -n srgs-vm --port 8080
# on the VM: install docker + compose plugin from apt, clone the team repo (HTTPS + a short-lived token),
# write .env (chmod 600), then: docker compose up -d && curl -fsS localhost:8080/status
```

SQLite lives on the VM's local managed disk at `sqlite:////data/gs.db`. The Blob archive still uses Option A's storage account.

### Option C: a laptop actor (degraded; last resort)

Use it if both A and B are blocked for more than 40 minutes.
- One laptop runs the whole supervisor on SQLite WAL and holds the lease. It is plugged in, on a stable network, with sleep disabled.
- Azure keeps only the Blob archive. Mission Control runs from the laptop.
- Keep fixing A or B in parallel. When Azure comes up, hand the lease over.
- **Never run two actors.** The lease makes that impossible unless someone deletes the row by hand.

### Tier 2 only: ACA dynamic sessions (isolation for model-written flight code)

```bash
az containerapp sessionpool create -g $RG -n srgs-pool -l $LOC --container-type PythonLTS --max-sessions 10 --network-status EgressDisabled
az containerapp sessionpool show -g $RG -n srgs-pool --query properties.poolManagementEndpoint -o tsv
az containerapp identity assign -g $RG -n $APP --system-assigned
# grant that identity BOTH "Azure ContainerApps Session Executor" and "Contributor" on the pool (az role assignment create --role ... --scope <pool id>)
# sessions send no logs to Log Analytics: log the metrics in the response headers
```

`[CONFIRM]`: session pools in our region, and the executions API version (`11` §2.3). Defer the cloud worker path if the session pool is unavailable.

## 10. Change control

- Deploy from a tested main branch. Require observed acceptance output before declaring an integration milestone complete.
- Record the IDs of receipts, qualification runs, missions, and flight playback in operational notes.
- Track cloud and model usage from the cost ledger and capacity alerts.

## 11. Implementation workflow

Read the build brief and the shared contract for each subsystem. Start from a short plan and a failing acceptance test. Flight work starts with the twin sanity suite and the dispersion cases. Use the hosted simulator MCP for inspection.

## 12. Recovery and scope decisions

| Trigger | Response |
| --- | --- |
| Shared schema or DB layer is blocked | Build against fixtures while resolving the contract. |
| Cloud deployment is blocked | Use the VM or local path while preserving one actor and a persistent event log. |
| Calibration or HITL fails | Review residuals, simplify the guidance where needed, and rerun G1–G3 before binding the program. |
| First flight fails | Diagnose the playback, qualify the corrected controller, and keep Tier 2 locked. |
| Payload fails readiness or cost checks | Drop the kit from the first launch and qualify it for a later flight. |
| Revenue asset stays below plan | Inspect power, thermal state, and downlink before committing the next launch. |
| A restart drill duplicates an action | Resolve receipt correlation and idempotency before expanding scope. |
| Prediction grader or readiness view is unavailable | Inspect calibration evidence and stored poll rows. Keep the launch gates active. |
