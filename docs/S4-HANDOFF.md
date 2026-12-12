# S4 handoff: Economy, markets and the pitch

Written 2026-12-12 12:05 PST for the agent taking over Dhruva's workstream. Read this, then `CLAUDE.md` and `TEAM.md`.

## 1. Who and what

- **Team:** RocketX, five people, Space Race hackathon (Microsoft x Anthropic). Repo `rishabhcli/rocketx`; everything happens on `main`.
- **You are S4 (Dhruva): economy, markets, the pitch.**
  - **You own only:** `ground_segment/pricer/` (except `grader.py`), `ground_segment/desk/`, `tests/test_desk.py`, `tests/pricer/`.
  - **You may append to:** `docs/CHANGES.md` (one line at the bottom); `docs/proposals/` and this file are fine to edit.
  - **Don't edit:** anyone else's paths, `research/`, `CLAUDE.md` or `TEAM.md` without team agreement.
- **Teammates:**

  | Person | Workstream | Paths |
  | --- | --- | --- |
  | Catherine | S1 infra | `common/`, `ingest/`, `daemon/`, `supervisor.py`, `tools/admin.py` |
  | Blar | S2 flight | `twin/`, flight software |
  | Rishabh | S3 agents and Azure; operator | `agents/`, `prompts/`, `deploy/` |
  | AVemmos | S5 Mission Control | `web/`, `world/`, `pricer/grader.py`, `flight_sw/site_fdir.py` |

- **The match:**
  - Server `https://space-race.durableintel.com`. A tick is **2.5 s**; `default_match_ticks` is 10,080. Live tick was 1,380 at 11:55.
  - 50 teams. Our home spaceport is Esrange.
  - Floor judging at 15:00; submit by 14:55; finals at 16:30.

## 2. Rules you must follow (CLAUDE.md "Collaboration and commits")

- `git pull --rebase origin main` before work and before every push.
- Commit at every passing step and push once `.venv/bin/python -m pytest -q -p no:cacheprovider` is green.
- Message format `S4 <area>: <what>`. Stage files **by name**, never `git add -A`. Never force-push.
- **Secrets:**
  - Never print, log or commit the token.
  - Credentials live in `rocketx/.env` (gitignored, mode 600): `SPACERACE_API_URL`, `SPACERACE_API_TOKEN`, `DISPATCH_ENABLED=0`.
  - Load them with `set -a; source .env; set +a`.
- **Only Catherine's daemon sends game actions** (`DISPATCH_ENABLED=1` exists in one environment only). S4 code never sends HTTP to mutate the game.
- Manual one-off actions use a `dev:<name>:<n>` idempotency key and need Dhruva's OK first.
- **Single writers:** the pricer writes only `payback_rows`, `nev_samples` and `nev_experiments`. The desk writes nothing; it returns batches for the daemon. Predictions are registered only through S2's `PredictionLedger`.
- **Tier 2** (the desk trading) must not run until `policy_params.tier2_unlocked = 1`.

## 3. Setup

```bash
cd rocketx && git pull --rebase origin main
uv venv -q --python 3.12 --seed .venv && .venv/bin/pip install -q -r requirements.txt   # if .venv is missing
.venv/bin/python -m pytest -q -p no:cacheprovider        # 525 passed at handoff
```

Local Postgres 16 runs via Homebrew (`postgresql+psycopg://postgres:pw@localhost:5432/postgres`); `make test-pg` runs the bootstrap gate on it.

## 4. What exists (all on main, all tested)

### Pricer (`ground_segment/pricer/`, the `python -m ground_segment.pricer` child process)

| Module | Does |
| --- | --- |
| `payback.py` | research/13 §9 payback rows. Real-kit duties `LEO_DUTY=0.88`, `GEO_DUTY=1.25` (keys `cluster_leo_duty0.88`, `cluster_geo_duty1.25`); dish rows `second_pad_dish_n1..n6` at the fleet's real duty; `clusters_for_dish()` |
| `process.py` | Loop: `nev_samples` every tick (backfills from the first tick), payback rows every 10 ticks, NEV experiments, and automatic Called Shots (`asset_revenue` at the first OPERATING asset, `payback` at a capex start, `nev_experiment` while open), kept pending until the ledger exists. Kit cost = catalog `import_cost` × 1.25 markup × home `manufacturing_cost_mult` |
| `prices.py` | `export_price(macro)`, `export_prices(macro)`, `crowding()` for the router and digest |
| `nev.py`, `shots.py` | Six NEV experiments (research/02 §6), Called Shots builders |
| `kit.py` | Kit specs from the live catalog, sizing, the 10-row kit table, `readiness()` (go/no-go), `register_curl()` |
| `priorities.py` | Ranked build priorities: next kit to GEO if a flight program covers it; second pad + dish pre-ordered once R16 clears (counting kits in flight; the pad builds in 12 ticks); kits paid in cash |
| `economy.py` | `status_nev()` / `status_revenue()` (exact `/status` blocks) and `economy()` (full live ledger incl. priorities). AVemmos's `web/app.py` already serves them at `/status` and `GET /economy` |
| `capture.py` | Saves live public payloads as fixtures in `tests/pricer/fixtures/live/` (no token) |
| `__main__.py` | CLI: loop, `once`, `economy`, `kit`, `experiment start <n>` |

### Desk (`ground_segment/desk/`, Tier 2)

| Module | Does |
| --- | --- |
| `risk.py` | Guardrails. Budget from free cash (cash − debt − $600k reserve − mission budgets); book share by stage 0% / 10% / 20%; 5% per pair; ≤2 open RFPs with a free vehicle; drawdown stop at −$100k; ≤2 POSTs per tick; one combined cash rule. Fail-safes: unknown mission budget = full $1.5M cap; buys blocked when fills aren't ingested |
| `desk.py` | `tick()` pipeline |
| `inputs.py` | `load(conn)` builds every desk input from the DB. Its docstring maps each input to its table |
| `playbook.py`, `executor.py`, `pricer.py`, `scorer.py`, `fills.py`, `signals.py`, `snapshots.py` | The rest of the pipeline |
| `autonomy.py` | Proposed R3 autonomy levels; default 0 = today's behaviour |
| `sim.py` | Market simulator. `python -m ground_segment.desk.sim` runs 16 shock scenarios plus fuzzing; `--live` calibrates from the fixtures. Last run: 0 violations |

### Docs

- `docs/demo-panels.md`: the panels and the 60-second pitch
- `docs/proposals/R3-autonomy.md`, `docs/proposals/strategist-geo-and-dish.md`
- `ground_segment/desk/NOTES.md`: desk design notes

## 5. Key live facts (captured at tick 1,380)

- **Orbital compute is saturated:** world supply 262 vs demand capacity 95.2 (ratio 2.75), so the price is **$222** against a $620 base.
- Beamed energy $409 (ratio 0.27). **Rare metals and zero-g manufacturing have zero supply** and sit at full base price.
- **Real kit:**
  - frame_orbital + compute_cluster + 2 solar_array + radiator + battery_bank
  - **10.1 t, $185,150, or $199,962 insured**
  - one kit per launch (13.5 t limit)
  - duty LEO 0.88, GEO 1.25
- **A GEO kit earns about $812/tick (LEO $573) and pays back in about 245 ticks.** The second dish clears R16 at 4 GEO kits (6 LEO).
- GEO node `geo_ring`, LEO node `leo_return`. Schema: `register_blueprint.modules` is a `Vec<ModuleKind>` (a plain list; frame separate).

## 6. Open tasks, in priority order

1. **Register the kit blueprint (needs Dhruva's OK).** It's $0 and reversible. Command:
   ```bash
   set -a; source .env; set +a; curl -fsS -X POST "$SPACERACE_API_URL/v1/company/actions" -H "Authorization: Bearer $SPACERACE_API_TOKEN" -H 'Content-Type: application/json' -d '{"idempotency_key":"dev:kit-blueprint:1","actions":[{"kind":"register_blueprint","name":"compute-bus-1","frame":"frame_orbital","modules":["compute_cluster","solar_array","solar_array","radiator","battery_bank"]}]}'
   ```
   Then find the `bp-…` id in `receipts` (Catherine's ingest) and give it to AVemmos.
2. **Handoffs (Dhruva sends):** kit mass 10.1 t → Blar; blueprint id + destination (`geo_ring`, or `leo_return` if Blar's program can't reach GEO) → AVemmos.
3. **NEV experiment 2** just before Catherine's fuel buy (CP3):
   `.venv/bin/python -m ground_segment.pricer experiment start 2 --spend <fuel $> --action <receipt ref> --tick <tick>`.
   Experiment 1 records itself once `whoami` flows.
4. **Kit go/no-go (Dhruva signs off) before first flight:** `kit.readiness(g2_g3_at_kit_mass, site_runs_passed, insured_cost, cash)`. On NO-GO: Catherine's `admin mission drop-kit`.
5. **Refresh the live fixtures** now and then (`python -m ground_segment.pricer.capture --rounds 2`), rerun the tests, fix any field changes, and commit the fixtures (check `grep -r "sr-" tests/pricer/fixtures/live` finds no token).
6. **Pitch:**
   - agree panels with AVemmos by first flight (checklist at the end of `docs/demo-panels.md`)
   - best-run screenshot and numbers by 14:30
   - confirm who submits by 14:55
7. **Strategy question for the team:** compute is crowded. Consider a beamed-energy or rare-metals lane. Extend `payback.py` and `priorities.py` with rows for them if the team agrees.
8. **After the 13:30 Tier 2 unlock, if idle:**
   - shadow-mode paper trading (run `desk.inputs.load` → `desk.tick` with dispatch off and compare its `shots` to the real trade history)
   - one manual `software_license` listing ≥ $150k
   - RFP price bands in `policy_params`

## 7. Waiting on teammates (watch for these, then integrate on the S4 side)

| Who | What | Effect on S4 |
| --- | --- | --- |
| Blar | `PredictionLedger.register(kind, subject_ref, metric, unit, lo, hi, point, basis_ref, due_tick)` in `twin/api.py` | Your Called Shots register; nothing else to change |
| Catherine | `spent_usd` on mission `params_json` | Committed budget becomes exact (currently counts the full `max_spend_usd`) |
| Catherine | `fills` and `dm_inbox` written from the stream | Desk P&L becomes measurable, so the "fills not ingested" buy block lifts automatically |
| Catherine | The daemon runs `desk.inputs.load` → `desk.tick` and dispatches its batches; desk added to the supervisor | The desk goes live at Tier 2 |
| Rishabh | Apply `docs/proposals/strategist-geo-and-dish.md` (digest section + four prompt lines) | The Strategist acts on GEO-first and second-dish priorities |
| AVemmos | World cache sources `orderbook`, `rfps`, `p2p_listings`, `leaderboard` | Desk market inputs at Tier 2 |
| Team | Agree `docs/proposals/R3-autonomy.md` | Hands-off autonomy levels |

A read-only Claude session ("Watch rocketx for S4 integration") checks `main` every 10 minutes and reports S4 mismatches to Dhruva's Claude session. Its first job was to flag the items in this table.

## 8. Gotchas

- `research/13` §9.2 option-key names follow the bus-check duty (`cluster_<orbit>_duty<X>`). Rishabh's digest reads whatever keys are in `payback_rows`.
- `status_nev()` returns `nev_usd = 0.0` and an empty series until the world cache writes `whoami`. `economy()` then shows `nev_usd: null` with `nev_source: "telemetry"`; never fill NEV with cash.
- Trading P&L counts only desk-bought goods. Selling stock we already owned counts 0, so it can't hide losses.
- Exposure includes desk-held inventory at cost plus open buys, so the cap can't be dodged by filled orders.
- The desk never acts on DM text. Keep it that way.
- The token was pasted into Dhruva's chat once; treat it as sensitive and never echo it.
