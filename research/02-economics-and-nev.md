# 02 · Economics and net enterprise value

Net enterprise value (NEV) is the simulator’s measure of a company’s financial position. Figures marked **(spec)** come from the [simulator reference](../resources/official-portal-offline.md). Figures marked **(calc)** come from [the planning calculator](calc/plan_math.py). Verify planning inputs against the live simulator catalog and telemetry.

## 1. The formula, read as an accountant

> NEV = liquid cash + escrowed cash + appraised active off-Earth infrastructure (1.10× active; 0.05× at or below 5% health) + active fleets, stowed kits, recovered boosters and secondary Earth pads + conservative hub stockpiles − credit debt **(spec, physics §6)**

Every dollar we spend falls into one of five buckets:

| Bucket | What's in it | Effect on NEV | Rule |
| --- | --- | --- | --- |
| **Burned** | Propellant we fly, HITL fees ($2,000 flight / $750 autonomy), spot spread (1.07× mid), AMM impact, 0.5% clearing fees, credit fees and interest, over-quota state snapshots ($150 to $25,000), lost vehicles | Pure loss | Spend only when it buys revenue, an asset or information worth more than its cost |
| **Converted** | Cash builds of assemblies, kits, secondary pads, recovered boosters | **Not automatically neutral.** Cash builds are scaled by the spaceport's `manufacturing_cost_mult`. If appraisal values an asset at base cost, a build at a multiplier below 1 is accretive and above 1 dilutive (up to +10–37% per kit at a cheap port) `[CONFIRM: how appraisal values assets]` | Fine to do early, but it ties up cash. NEV experiment 3 (§6) measures the ratio |
| **Accretive** | Healthy active off-Earth infrastructure | **+10% on top of appraisal** while health is above 5% | The biggest NEV lever we control directly |
| **Revenue** | Earth exports (compute, beamed energy, zero-g, rare metals), RFP payouts, P2P contracts, tariffs, software licenses | Adds cash every tick | The compounding engine |
| **Destroyed** | Wrecks (0.05×), stockpiles marked down by "conservative" appraisal, non-exports scrapped at 0.50× | Large loss | Keep FDIR strong and inventory light |

Three consequences follow:

1. **Getting infrastructure off-Earth and keeping it alive adds NEV before it earns a cent.** If appraisal tracks build cost, a $1M asset delivered to orbit and kept healthy shows as $1.1M. That 10% markup roughly covers the launch's burn on a good day. Confirm by reading `physical_off_earth_assets_value` from `whoami` before and after the first deployment.
2. **Wrecks are catastrophic.** A healthy $1M station counts $1.1M. The same station at 5% health counts $50k. Insurance pays 45% on RUD, which doesn't close that gap, and it exists only on new builds (`build_assembly` `insured?`). Site-autonomy FDIR is a scoring item, not polish.
3. **Debt is fine only for very short bridges.** See §4.

## 2. Revenue engines: the per-tick math

The match runs at 1 tick per second. A revenue stream that starts **one real minute earlier** earns **60 more ticks**. The time value of getting the first revenue asset online is enormous.

Earth export price: `P = P_base / (1 + 0.65 × Q_world / Q_cap(tick))` **(spec)**. Q_world counts **everyone's** supply, so the first mover gets the best price and the curve falls for everyone as rivals join.

### Orbital compute ($620/PFLOP-tick base, Q_cap 90 → about 128)

One `compute_cluster` is 4.5 PFLOPs nominal on a 180 kWe draw **(spec)**. The thermal junction factor is 1.0 between 218 and 335 K, derates linearly to 385 K, and is zero outside that range. Output is also capped by the high-gain-pass downlink: `min(raw, pass_bandwidth_kbps / 1200)`.

**Nominal ceiling.** This table assumes duty 1.0 and a downlink on every tick (`[E1]`):

| World supply Q (PFLOP/tick) | Price | One cluster per tick, nominal | Over 10,000 ticks, nominal |
| --- | --- | --- | --- |
| 4.5 (we're alone) | $600 | $2,702 | ~$27M |
| 22.5 (5 clusters worldwide) | $533 | $2,400 | ~$24M |
| 90 (20 clusters, at cap) | $376 | $1,691 | ~$17M |
| 180 (oversupplied) | $270 | $1,213 | ~$12M |

**What an Earth-built cluster actually earns** (calc `[E2]`, `[T3]`, `[C1]`, `[C2]`; we're alone). Revenue = PFLOPs × duty × junction × pass fraction × price.
- One dish sees a target 65.56% of ticks.
- Two dishes at least 124° apart see it 100% of the time.
- A bus at the `vacuum_only` cliff (solar ≤ 300 m², radiator ≤ 220 m²) sustains duty 0.449 in LEO and 0.66 in GEO.

| Orbit and duty | One dish | Two dishes |
| --- | --- | --- |
| LEO, duty 0.449 (power-limited) | **$813/tick** | $1,235/tick |
| GEO, duty 0.66 (thermal-limited) | **$1,190/tick** | $1,803/tick |
| Duty 1.0 (vacuum-built bus only) | $1,791/tick | $2,702/tick |
| Duty 1.0, two dishes, 22.5 PFLOPs of rival supply | — | $2,335/tick |

**(calc)** Even the LEO, one-dish case earns about $813 per tick, roughly $1.6M over 2,000 ticks. A healthy cluster still out-earns its own cost quickly; launch cadence, downlink and duty decide by how much.

**Caveats to measure on the day:**
- the share of ticks with `high_gain_pass` (compare `link_tier` with the `[C1]` prediction)
- how revenue settles (watch `orbital_compute_revenue_usd` tick up in `telemetry_pulse`)
- the solar and radiator kW per m² from `/v1/catalog` (`[T3]` ASSUMED 0.408 and 0.469)
- module costs

Re-run `plan_math.py bus` with the catalog numbers during integration (`05` §8).

### Beamed energy ($480/MWh base, Q_cap 115 → about 161)

The `solar_power_transmitter` beams continuously in MWh/tick, scaled by orbital coupling (GEO 1.00, MEO/SSO 0.88, LEO 0.62) and eclipse flux **(spec)**. GEO is also sunlit 96 to 99.5% of the time, against about 66% in LEO.

A rough comparison per kW of generation: 180 kW beamed from GEO is about 1.55 MWh/tick, or roughly $750/tick at the base price. The same 180 kW running a compute cluster earns about $2,700/tick. **On published numbers, compute earns about 3.6× more per kW than beaming.** Beaming's advantages are that it is the other crowded-early market (so it diversifies our price risk) and that GEO assets have very high sunlight. Check the transmitter's real MWh/tick in the catalog before believing this ratio.

### Zero-g manufacturing ($175k/t ZBLAN index; Q_cap 62 → about 223 t, 3.6× growth)

This needs undisturbed microgravity (the hint is the non-hub `leo_freeflyer` node at 560 km, 28.5°), a reentry capsule, and provenance-backed physical return to Earth. It pays very well per tonne and has the most room late in the match. It's harder: you need a working `atmospheric_reentry` program and a return logistics chain. **This is a second-half lane** once launch and reentry are proven.

### Rare metals ($105k/t PGMs; Q_cap 135 → about 432 t)

This needs off-Earth mining (lunar, NEA or Psyche), refining, and return. It's the deepest supply chain. It only makes sense via a consortium or after everything else works. Note that the transit times are short in real time: Earth to Mars Hohmann is about 720 ticks, or **12 minutes** (calc).

### Why the API hints at compute and energy first

`whoami` and every `telemetry_pulse` carry exactly two revenue counters: `beamed_power_revenue_usd` and `orbital_compute_revenue_usd` **(spec, protocol §3.2, §5.3)**. The designers built observability for those two lanes specifically. Read that as the intended first revenue path. Neither one needs a return trip, so revenue starts the tick the asset turns on.

### Crowding dynamics

| Export | Cap growth over the match | Implication |
| --- | --- | --- |
| Beamed energy | 115 → 161 (1.4×) | Crowds early, stays crowded |
| Orbital compute | 90 → 128 (1.4×) | Crowds early, stays crowded; **first-mover lane** |
| Zero-g | 62 → 223 (3.6×) | Room grows; good late-game rotation target |
| Rare metals | 135 → 432 (3.2×) | Room grows; deepest supply chain |

With about 40 teams, if 20 clusters' worth of compute arrives, price falls about 37%. The swarm should **re-rank lanes every few minutes on measured realized price, not on base price**, and route new capacity to the least crowded lane we can actually supply. That's the job of the Strategist agent's lane-rotation rule (see `04-swarm-architecture.md`).

## 3. Cost side: what a revenue satellite costs us

We can't compute this until `/v1/catalog` is live (module dry mass, build cost, spaceport cost multipliers and spot prices are all in it). The Economy owner should have this calculator spreadsheet-ready during integration:

```
payback_ticks = (vehicle_build + propellant_load × 1.07 × spot_mid × port_mult
                 + payload_build + HITL_runs × 2000 + insurance_premium)
                / expected_revenue_per_tick(lane, Q_world_now, uptime)
NEV_delta_on_arrival ≈ 0.10 × appraised(payload)  −  burned(propellant, fees)
```

**Decision rule:** keep building revenue satellites while `payback_ticks < ticks_remaining / 3` and the lane's realized price stays above marginal cost. If payback is a few hundred ticks, which is plausible from the numbers in §2, **launch cadence is the bottleneck, not cash.** That changes the plan to:

- **A second Earth pad with a ground dish.** $650k plus $250k for the dish, operational in 12 ticks **(spec)**. Secondary pads count in NEV, so the pad is close to NEV-neutral while it doubles cadence and spreads weather risk across two of the 18 storm fronts.
  - **The dish's own payback** is the stronger argument (calc `[E3]`, duty 1.0, no rivals). It closes the one-dish coverage gap (65.56% → 100% at ≥ 124° separation, `[C2]`):

    | Clusters served | Dish payback | Pad + dish payback |
    | --- | --- | --- |
    | 1 | 274 ticks | 988 ticks |
    | 2 | 144 ticks | 520 ticks |
    | 3 | 101 ticks | 365 ticks |

    At the realistic duty 0.66, the dish payback is 408 / 211 / 146 ticks.
  - **The rule (R16, `13` §8.1):** a capex mission needs a payback row ≤ 600 ticks. In practice, order the pad + dish once **two** clusters are flying or committed.
  - **Site pick:** `plan_math.py pads --home <id> --catalog <catalog.json>` ranks candidates by coverage, then margin past 124°, then weather, then cost.
  - `[CONFIRM]` where a second pad's live weather appears (`13` §13).
- **Booster recovery.** A matching recovered booster cuts the **Stage 1 share** of a rebuild by 62%, and recovered boosters count in NEV **(spec)**.
- **A standard payload bus.** One qualified blueprint reused for every satellite, so each launch needs no new flight software or FDIR qualification.

### 3.1 The revenue kit flies on flight 1 (estimates; `05` §8, `15` §6)

The kit rides the first launch when it meets the readiness gate. Every figure below is an **estimate** from `[E2]`-style arithmetic at about $813/tick (LEO, one dish); replace them with the catalog's kit cost and the measured revenue from the simulation.

| Item | Estimate | How |
| --- | --- | --- |
| Earlier revenue, undiscounted | **+$2.2M to +$3.7M** | Revenue starts 45–75 min earlier than on flight 2: 45 × 60 × $813 = $2.20M; 75 min = $3.66M |
| Risk-adjusted, kit insured | **+$0.88M to +$1.57M** (45 min; `[K1]`) | Expected loss = p_fail × 0.55 × K + 0.08 × K, because the 8% premium is paid at build whatever happens. A $1M kit at p_fail 0.20: loss $190k, net +$1.57M. A $2M kit at p_fail 0.35: loss $545k, net +$0.88M. At 75 min: +$1.83M to +$2.74M. Break-even p_fail: 0.77 ($1M kit), 0.62 ($2M kit) |
| Extra cost | Kit build (converted, not burned) + 8% premium (burned) + 4 autonomy-stand runs ($3,000) | The site program is the official FDIR template (`05` §9) |

- **Build:** `build_assembly` with `packed: true`, `insured: true` and `label: "<Company>-Compute-01"`.
- **On arrival:** one batch `deploy_kit` → `bind_site_autonomy` → `set_policy` `[CONFIRM: whether all three can share one batch]`.
- **Payload readiness check.** Fly a unladen qualification flight instead only if (a) the ascent at kit mass hasn't passed G2/G3, (b) the kit's site program hasn't passed autonomy-stand qualification, or (c) the kit costs more than 40% of cash.
Register the `asset_revenue` prediction at `OPERATING`, then confirm revenue from simulator observations.

## 4. Credit: when debt is worth it

`draw_credit` charges a 2% origination fee plus 0.00015 per tick, and debt is subtracted from NEV **(spec)**. The line is $1.0M, rising to $2.5M after first Earth orbit. The quickstart says "includes" and `/sim` says "plus", so whether the line sits inside or on top of the $4M is unresolved. Verify against the starting company balance.

| Hold time at 1× | Simple cost | If interest compounds |
| --- | --- | --- |
| 10 min (600 ticks) | 11% | 11.6% |
| 30 min (1,800 ticks) | 29% | 33.6% |
| 60 min (3,600 ticks) | 56% | 75% |
| 2 h (7,200 ticks) | 110% | 200% |

**(calc)** Our rule: **draw only to pull a measured-payback revenue asset forward, and only when payback is under about 600 ticks. Auto-repay from revenue the moment cash is above the reserve floor.** Never draw to speculate. The daemon enforces the repayment, not an agent.

## 5. Risk pricing rules for the policy engine

| Decision | Rule | Why |
| --- | --- | --- |
| Insure a build? | Insurance exists **only on `build_assembly`** (`insured?`: +8% premium, 45% RUD payout). The pre-built starter is probably uninsurable `[CONFIRM]`; kits and new builds can be insured. Insure when estimated failure probability is above **17.8%** (= 8% premium / 45% payout): the flight-1 kit yes; after three or more clean flights of the same blueprint, no. | Premium is 8% of value; RUD payout is 45% **(spec)** |
| Launch through a scrub? | **Never** set `weather_override` | 1.65× wind shear plus lightning RUD risk **(spec)**. Wait it out. `next_clear_eta_ticks` tells us how long. |
| HITL before a flight? | Always for a new blueprint or program version: one nominal run plus seeds 1–3 ($8,000 per qualification, G3 in `05` §5). The first nominal run also builds the twin calibration (`13` §10.3) | $2,000 is about 0.05% of starting cash. A lost vehicle costs far more. HITL is cheap insurance; the server limits are concurrency 2 and 16 runs per 10 ticks |
| Full state pull? | At most one per 32 ticks (free); cold start or gap recovery only | Over-quota pulls cost $2,500 to $25,000 **(spec)** |
| Hold inventory? | Only inventory with a scheduled use within about 200 ticks | Stockpiles appraise conservatively; scrap pays 0.50× |
| Spot-buy on Earth? | Only for goods we'll use or export; a round trip loses at least 7% | 1.07× ask plus impact `k` |
| Overdraw HITL during a crunch? | Policy R8: $40k per rolling hour (20 flight runs) by default; the Strategist may raise it to $80k (40 runs, the old hard cap); beyond that a human sets it | Protects against a runaway agent loop |

### 5.1 Traps the crowd will fall into (with numbers; also in `08`)

| Trap | What it costs | Our guard |
| --- | --- | --- |
| **Polling state** every tick (MCP or chat loops) | Full `/v1/company/state` pulls: **$145k–$1.45M per minute**; compact pulls $7.9k–$262k per minute | WebSocket ingest; at most one compact pull per 32 ticks (`13` §4.2) |
| **Debt spiral:** draw the $2.5M post-orbit line and hold it | $375/tick = $22.5k/min. Held for 2.5 hours: **$3.42M simple / $7.19M compounding** | Draw only for positive carry (an asset's $/tick > 0.00015 × principal); auto-repay above the floor (§4) |
| **Test-stand loops** | **$192k per minute** at quota | R8 spend cap ($40k per rolling hour by default) |
| **Weather override** | 1.65× wind shear plus lightning risk on the only vehicle | Never sent; `scrub` always holds (`13` §8.1 R6) |
| **Unmanaged site programs** | A healthy asset at 1.10× becomes a 0.05× wreck | A bound, qualified `step_site` before deploy (constitution rule 5) |
| **Leaving compute too early** ("the lane is crowded") | At base prices compute pays $15.50 per kW-tick against beamed energy's $4.15: **3.74× per kW**. Energy only wins once Q/Q_cap ≈ 4.2 (about 380 PFLOP/tick) | Stay in compute; rotate only on the measured realized price in the payback table (`14` §3.1) |

## 6. NEV attribution experiments (Economy owner, first hour)

The docs leave appraisal factors open. Measure them with cheap controlled actions. Each experiment becomes a `nev_experiments` row (hypothesis, action ref, NEV before and after, verdict; `13` §3.4.4), and a summary line goes in `resources/07-live-notes.md`:

1. Starting snapshot: `whoami` (cash, NEV, `physical_off_earth_assets_value`) and our own row on `/v1/leaderboard` with the bearer token (it unredacts cash, debt and revenue breakdown).
2. Buy the fuel: NEV change versus cash change shows how propellant held in tanks is appraised.
3. Build one cheap kit or blueprint assembly on Earth: shows the appraisal ratio for fleets and kits.
4. After first orbit: does the spent upper stage in LEO count as off-Earth infrastructure? Note the credit line changing to $2.5M.
5. First revenue asset: per-tick change of the revenue counter, and `physical_off_earth_assets_value` relative to build cost.
6. Check whether our Earth spot buys move public prices for others (`/v1/catalog` `spot_prices_by_hub` before and after a small buy). This settles MARKET_PLAN's open question about denying supply.

**Each experiment is a called shot** (`13` §10.4, `15` §3). Before the action, the pricer (S4) registers a `predictions` row of kind `nev_experiment`, metric `delta_nev_usd`:
- `lo`/`hi` come from the experiment's hypothesis: the predicted ΔNEV ± 5% of the spend. Example for experiment 2: if tank propellant is appraised at mid, buying $200k of fuel moves NEV by about −7% of spend (spread and fees), so the band is [−$24k, −$4k].
- The observed value is ΔNEV from `nev_samples` across the action; `observed_ref` is the action's `receipt:` ref.
- The grader marks it `hit`, `miss` or `void`. A miss is useful: it corrects the appraisal ratio that the payback table uses, and the Called Shots panel shows it.

These six numbers turn the strategy from guesses into a measured model. They're also the strongest "Claude grounded in real data" story: the Strategist's digest carries the measured appraisal ratios and the payback table built from them (`14` §3.1), not the docs' estimates.

## 7. Endgame (last ~20% of the match)

- Stop committing capital to anything whose payback exceeds the remaining ticks.
- Keep every active asset above 5% health. Run the autonomy-FDIR checks harder, not softer.
- Repay all debt. Stop all speculative orders and cancel resting orders so escrow returns to cash. Escrow counts in NEV either way; cancelling just removes fill risk.
- Sell inventory without a use into strength. Don't hold stockpiles that will be appraised "conservatively."
- Confirm the configured simulation horizon from `/v1/health` before selecting payback and credit limits.
