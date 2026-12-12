# Contract changes

One line per change. Format: `date time · who · change · contract home`.

## Phase 0a bootstrap (2026-12-12, S1)

- 10:30 huddle items (research/10 top table), recorded as agreed in the plan; confirm or strike at the huddle:
  - `qualify submit`, `program:<hash>` subjects, `'program'` in `reviews.subject_kind`, spawn rule `rv:program:<hash>:1` · research/13 §7.1 · in schema
  - Twin library `ground_segment/twin/api.py` imported in-process; `twin_runs`, `predictions` and their counters insert-only from any process · research/13 §3.5, §10.1
  - `DURABLE_WORKFLOW_MODE` + `DURABLE_GATEWAY_MODE`; workflows are reducers · research/13 §6 · in .env.example and config.py
  - `requirements.txt` and `wheels/` in the repo root · research/13 §12 · done
  - Admin CLI by 11:45; R3 deadline 120 ticks, calibration locks 900 · research/13 §8.1
  - `DISPATCH_ENABLED` (default 0) · research/13 §2 · in .env.example and config.py
  - PLANNED guard: program released **or qualifying** · research/13 §7.2
  - Supervisor serves 8080 and mounts S4's router · research/13 §11 · Phase 0b stub done
  - `fencing_token` on `batches` and `stand_runs`; `lease` on `/status` · research/13 §3.4.3, §11 · in schema
  - Prompt sync after every deploy · research/14 §10
  - `predictions`, `go_polls`, `chaos_drills`, `cache_miss_reason`, `forecast_json`, counters `PR`/`GP`/`KD`, `r6_caution_go = 0` · research/13 §3.4.3, §3.4.4, §8.1 · in schema and seed
  - The grader runs inside the `twin` loop; `admin mission drop-kit` · research/10 §4, §2.1
  - Site program before the site twin exists: G1/G2 rows with `basis: official_template` · research/10 §4
- Bootstrap amendments a–e (research/10 §0 item 3) were already present in research/13 §3.4; no edits needed.
- `COMPANY_NAME` added to the daemon allowlist, following research/13 §2 (the research/10 §0 brief omitted it; research/13 wins).
- Planning docs live at `research/` (as research/10 §0 now says); the market plan is `research/market-plan.md`.
- Offline simulator specs go in `./simulator-specs/` (gitignored), per research/10 §0.
- `requirements.txt` pins are what PyPI resolved on 2026-12-12; no Friday wheel pins were in the repo. Replace if the vendor folder differs.
- tests/test_bootstrap.py passes on SQLite and on local Postgres 16 (Homebrew). `docker build --platform linux/amd64` image boots all six children with /healthz ok.
- `schema.sql` regenerated from this repo's research/13; table SQL and policy seed are identical to the earlier copy (only comments changed).

## Team split (2026-12-12)

- 2026-12-12 10:45 · Rishabh · Five workstreams. S4 is now Economy and markets (pricer, kit, trading desk; Dhruva). New S5 is Mission Control and assurance (`web/`, `world/`, `pricer/grader.py`, `flight_sw/site_fdir.py`; AVemmos). The trading desk moves from S1 to S4. Path owners are in TEAM.md; commit rules in CLAUDE.md · TEAM.md, research/06 §3, research/10 §8–§9, research/13 §0
- 2026-12-12 · Dhruva (S4) · PROPOSED: autonomy levels for R3 and the Tier 2 gate, infra-first desk rules · research/13 §8.1 R3, research/06 §7 · docs/proposals/R3-autonomy.md. Needs S1 to add the `autonomy_level` seed row and call `desk/autonomy.decide()` from the daemon.
- 2026-12-12 · Dhruva (S4) · Desk RFP floor margin 0.15 to match plan_math (was 0.10); tests/pricer/test_pricer_consistency.py keeps desk and economy formulas equal.
- 2026-12-12 · Rishabh (S3) · Agent runtime landed (`ground_segment/agents/`: cards, pricing, spawner, gateway, router, digest, worker). Confirmed from the pinned SDK (anthropic 1.17.0), resolving research/14 [CONFIRM] tags: `diagnostics`, `fallbacks` and `output_config` are typed parameters of `beta.messages.stream/create` (no `extra_body`); every `usage.iterations[]` entry carries its own `model`; cache-miss types are `model_changed`, `system_changed`, `tools_changed`, `messages_changed`, `previous_message_not_found`, `unavailable`. Router rejection layers: `router:R2`, `router:semantic`, `router:forecast_check` (C8), `router:ref_check` (C5), `router:claims_check`. With no `ANTHROPIC_API_KEY` the agents child runs zero workers (spawner and deterministic captions only) · research/14 §1.1.1, §1.3, §7; research/10 §5
- 2026-12-12 · Rishabh (S3) · Prompt cards v1 (strategist.directive, engineer.flight, engineer.calibration, reviewer, narrator) in `prompts/`, pinned in `prompts/ACTIVE`; `python -m tools.prompt_release --sync-from-repo --activate-pinned` loads them (needs `COMPANY_NAME` or `--company`; the name is still TBD). CP2 live smoke on a scratch DB: the 2nd strategist.directive call read the 5,959-token prefix from cache (cost $0.114 → $0.056). The live API accepted `fallbacks: "default"` + the server-side-fallback beta + `diagnostics` on Fable 5.2, and `thinking: disabled` + effort low on Haiku 5.5 · research/14 §1.1, §10, §11; research/10 §5
- 2026-12-12 · AVemmos (S5) · /status `healthy` before the daemon exists: while no `lease` row has ever been written, healthy = `last_packet_age_s < 10` only, and `lease` reads `{holder: "", fencing_token: 0, expires_in_s: 0}` (§11 requires the object, so it is never null). Once the daemon writes the row, an expired lease makes /status unhealthy as §11 says. `last_packet_age_s` = now − max(`stream_packets.received_ms`) in the current epoch (S1 handoff: ticks are 2.5 s live) · research/13 §11, research/06 CP1
- 2026-12-12 · Blar (S2) · PROPOSED: first-flight destination `sso_polar` at azimuth −15° (was `leo_return` at 45°). Home is `earth_esrange` (67.893°N, corridor −15°..95°), so direct ascent can't go below ~68° inclination; `leo_return` would cost a 2,168 m/s plane change versus 269 m/s for `sso_polar`. Twin G2 50/50 at kit mass 9.25 t. Also: twin max-Q default is now 52 kPa (PHYSICS_SPEC v18.4) · research/05 §6, §12; research/06 §6 · docs/proposals/destination-sso-polar.md
- 2026-12-12 · Rishabh (S3) · Contract clarification for standup: research/14 §5.1 caps engineers at 10 seeds per `twin_run`, but §3.3 step 4 asks for "the failing seed plus seeds 1 to 10" and the router requires a green run of ≥ 11 seeds, so no patch could pass. The tool layer allows engineers 11 seeds per call (Reviewer stays at 5). Also: the Strategist digest's D-S4 lists `qualifying` as well as `released` flight programs, because the card and the PLANNED guard accept "released or qualifying". Engineer tools, patch/calibration/review writers and the fix loop are in; `site_twin_run` and `twin_replay` return a tool error until the twin library has them (S2) · research/14 §3.3, §3.1, §5.1; research/13 §7.2
- 2026-12-12 · Dhruva (S4) · Second-dish payback rows use the fleet's real duty (GEO 0.61 / LEO 0.43) instead of 1.0, and add `second_pad_dish_n4`..`n6` (additive) so R16 has a row for a LEO fleet. New read-only `ground_segment/pricer/priorities.py` ranks GEO-first and the pre-ordered second dish; proposed digest + Strategist card edits in docs/proposals/strategist-geo-and-dish.md (needs Rishabh) · research/13 §9.2
- 2026-12-12 11:43 · Catherine (S1) · CP1 SIGNED OFF (S1 side; /status by AVemmos). Supervisor with `SUPERVISOR_CHILDREN=ingest,daemon`, `DISPATCH_ENABLED=0`, local SQLite, live stream epoch 7. (1) packets rising: telemetry_pulse 21 → 25, max(seq) 1197 → 1201 over 10 s; (2) `/status`: healthy true, last_seq 1203 → 1205, last_packet_age_s 2.2 / 0.2, lease held (fencing 1), no secrets in the body; (3) `kill -9` ingest → supervisor restart after 1 s, resumed from cursor (7, 1208) with no reset; gap query = 0 over seq 1177–1217 (41 packets, 0 duplicates). Cash flat at $3,992,615.91 across ticks 1016–1056: the stream ingest costs $0. Only the two first-boot gap rows (epoch_reset, evicted) exist · research/06 §6.1 CP1, research/10 §1
