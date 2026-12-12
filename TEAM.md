# Team and ownership

Five people, five workstreams, and no shared code paths. Phase 0 is on `main` (`8121162`): the schema and DB layer, config, the supervisor and process stubs, the Dockerfile and the trading desk. Everyone now builds in their own paths on top of it.

| Person | GitHub | Workstream | Brief | Next up | Signs off |
| --- | --- | --- | --- | --- | --- |
| Catherine | `catou88` | S1 · Infrastructure | [`10` §1–§2](research/10-build-briefs.md#1-infrastructure-and-ingestion) | Ingestor, then the daemon | CP1, CP3, CP4, CP5 |
| Blar | `blar-tw` | S2 · Flight (the rocket sim) | [`10` §3–§4](research/10-build-briefs.md#3-physics-lint-flight-twin-sweep-ascent-controller-s2) | Twin, sweep and the ascent controller | CP4, CP5 |
| Rishabh | `rishabhcli` | S3 · Agents and cloud; operator | [`10` §5–§7](research/10-build-briefs.md#5-swarm-runtime-s3) | Agent runtime, then the Azure deploy (CP2) | CP2, CP3, CP4, Tier 2 gate |
| Dhruva | `dhruvauppaluri` | S4 · Economy and markets; the pitch | [`10` §8](research/10-build-briefs.md#8-economy-pricer-kit-called-shots-registration-s4) | Kit data and the pricer process | Kit decision, NEV experiments |
| AVemmos | `AVemmos` | S5 · Mission Control and assurance | [`10` §9](research/10-build-briefs.md#9-assurance-world-cache-site-program-grader-status-and-mission-control-s5) | `/status` v0 for CP1 | CP1 |

The checkpoints are defined in the [execution plan](research/06-execution-plan.md#61-checkpoints). Commit rules are in [CLAUDE.md](CLAUDE.md#collaboration-and-commits).

## Who owns which path

Write only your own paths. To change someone else's file, ask its owner. A one-line change, such as a dependency or an env var, can go in a commit of its own with a `docs/CHANGES.md` line, and you tell the owner when it is pushed.

| Path | Owner |
| --- | --- |
| `ground_segment/common/` (DB layer, `schema.sql`, config and env allowlists), `ground_segment/supervisor.py`, `ground_segment/__init__.py`, `flight_sw/__init__.py`, `tools/__init__.py` | Catherine |
| `ground_segment/ingest/`, `ground_segment/daemon/`, `tools/admin.py` | Catherine |
| `Dockerfile`, `.dockerignore`, `Makefile`, `requirements.txt`, `pyproject.toml`, `.env.example`, `.gitignore`, `tools/setup_mac.sh`, `tools/extract_schema.py` | Catherine |
| `tests/test_bootstrap.py`, `tests/daemon/`, `tests/ingest/` | Catherine |
| `ground_segment/twin/`, `flight_sw/ascent_param.py`, `tools/lint_vm.py` | Blar |
| `tests/test_twin_sanity.py`, `tests/twin/` | Blar |
| `ground_segment/agents/`, `prompts/`, `tools/prompt_release.py`, `tools/canaries/`, `tools/swarm_eval.py`, `deploy/` | Rishabh |
| `tests/agents/` | Rishabh |
| `ground_segment/pricer/` (except `grader.py`), `ground_segment/desk/` | Dhruva |
| `tests/test_desk.py`, `tests/pricer/` | Dhruva |
| `ground_segment/web/`, `ground_segment/world/`, `ground_segment/pricer/grader.py`, `flight_sw/site_fdir.py` | AVemmos |
| `tests/web/`, `tests/world/`, `tests/grader/` | AVemmos |
| `CLAUDE.md`, `TEAM.md`, `README.md`, `research/`, `resources/` | Everyone; agree changes at standup first |
| `docs/CHANGES.md` | Everyone; append your line at the bottom |

The schema is generated from `research/13` §3.4 by `python -m tools.extract_schema`. A table change is a contract change: agree it at standup, edit `research/13`, and Catherine regenerates `schema.sql`.

## S1 · Infrastructure: Catherine

- Ingestor first (`10` §1): stream packets into the DB, then resume from the cursor and backfill gaps. With AVemmos's `/status` v0, this is CP1.
- The daemon (`10` §2.1): lease, dispatcher, receipt correlation, stand runner, policy engine, workflows and the admin CLI.
- Finish the supervisor (`10` §2.2). Your laptop is the only `DISPATCH_ENABLED=1` environment until the CP3 lease handover to Azure.
- After CP5: Kill It, R6 v2 and the transfer mission kind (`10` §2.3).

## S2 · Flight: Blar

- Linter, local RK4 twin, sweep and the parametric ascent controller (`10` §3).
- Qualification pipeline (G0–G3), test stands, calibration, and the Called Shots hooks for stand, flight and transfer predictions (`10` §4).
- Add the `grade_once` call to the twin loop; AVemmos owns the grader it calls.
- Read the first flight's playback and run the fix loop if it fails. Tier 2: lunar probe and booster recovery.

## S3 · Agents and cloud: Rishabh

- Spawner, workers, router, LLM wrapper and the Tier 1 roles: Strategist, Engineer, Reviewer and Narrator (`10` §5–§6).
- Canaries C1–C8 and the recorder; the Azure deploy and the prompt sync after every deploy (`10` §7).
- **Operator:** register the company once, keep the token out of git, and share it with teammates by hand (`06` §4). Run the CP3 lease handover with Catherine. Turn on Tier 2 only when every condition in `06` §7 holds.

## S4 · Economy and markets: Dhruva

- Kit data and blueprint, the mass and cost table, and the kit readiness decision (`admin mission drop-kit` on NO-GO).
- Pricer process: payback rows, `nev_samples`, NEV experiments, export prices, and the `asset_revenue`, `payback` and `nev_experiment` predictions.
- The trading desk (`ground_segment/desk/`, Tier 2), plus the [market plan](research/market-plan.md) and its [review](research/09-market-plan-review.md), RFP pricing bands and the licensing lane. Keep trading small until a revenue asset is earning.
- **The pitch:** tell the demo story from evidence, not claims. Use NEV growth and the first credited revenue, one end-to-end trace (`07` §2), Called Shots with misses visible, and the Kill It replay. Agree the demo panels with AVemmos by first flight. Pitch work never delays a gate (`08` R31).

## S5 · Mission Control and assurance: AVemmos

- `/status` v0 for CP1, then the full `13` §11 schema.
- World cache: catalog, `whoami`, macro, and compact snapshots after stream gaps.
- The kit's site program (FDIR): lint, submit, review, and four autonomy-stand runs that Catherine's stand runner flies.
- The Called Shots grader, Mission Control, and its evidence panels: GO/NO-GO, Called Shots and Recovery.

## Handoffs

| From | To | What | When |
| --- | --- | --- | --- |
| Catherine and AVemmos | everyone | Packets in the DB and `/status` v0 | CP1 |
| Dhruva | Blar | Kit mass, for the sweep at kit mass | During integration |
| Dhruva | AVemmos | Kit blueprint and destination node, for the site program envelope | During integration |
| AVemmos | Dhruva | Four passing site autonomy runs, for the kit readiness check | Before payload qualification (CP4) |
| Catherine | AVemmos | Stand runner for the autonomy stands | Before payload qualification (CP4) |
| Blar | AVemmos | `grade_once` called from the twin loop | After first-flight integration |
| Catherine and Rishabh | everyone | Lease handover: Azure becomes the only actor | CP3 |
| Catherine and AVemmos | Dhruva | Desk inputs: `fills` and `dm_inbox` (ingest); `market_snapshots` and `orders` (world cache) | Before the desk runs (Tier 2) |
| Catherine | Dhruva | The desk as a supervisor child, with its env allowlist entry | Before the desk runs (Tier 2) |
