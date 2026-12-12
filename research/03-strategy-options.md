# 03 · Launch and revenue strategy options

Compare options by expected NEV, time to first return, capital requirements, and implementation risk. The [economics model](02-economics-and-nev.md) estimates return by lane. The [market plan](market-plan.md) covers trades and services.

| Lane | Role in the portfolio |
| --- | --- |
| A · First orbit | Required for repeatable launches and the expanded credit line |
| B · Orbital compute | Primary revenue path once power, cooling, and downlink qualify |
| C · Beamed energy | Alternative when measured export margins favor it |
| D · Services | Optional revenue from licensing, rideshare, and pad tariffs |
| E · RFPs | Optional sealed bids when pricing and delivery can be verified |
| F · Trading | Small supporting book when custody and liquidity are available |
| G · Booster recovery | Cost reduction after repeatable ascent |
| H · LEO infrastructure | Evaluate when traffic can support utility tariffs |
| I · Zero-g manufacturing | Longer-horizon option that requires return capability |
| J · Lunar probe | Gated reuse of a spent second stage after first revenue |
| K · Rare-metal industry | High-capital option for an established supply chain |
| L · Consortium | Coordination option when typed agreement and custody checks are available |

## Lane notes

### A. First orbit and a repeatable launch: the gate to everything

Nothing earns until something flies. The credit line rises to $2.5M after first Earth orbit. The starter lifter (13.5 t LEO class, methalox S1 + hydrolox S2) is free, but losing it means a cash rebuild.

**Edge:** a test-driven flight software factory (local 0.5 s RK4 twin, 50-seed dispersion suite, HITL sign-off) that generalizes to *any* vehicle we design. See `05`. **Target:** first orbit, with the kit, after flight and payload qualification.


### B. Orbital compute constellation: the main money

Why it's the primary lane:

- It needs **no return trip**; revenue starts when the cluster switches on.
- On spec numbers, one Earth-built cluster earns about **$813 per tick in LEO or $1,190 in GEO with one ground dish**, and $1,235 / $1,803 with two (calc `[E2]`, `[T3]`). The headline $2,702 needs full duty, which only a vacuum-built bus can run.
- Even the LEO, one-dish case is about $1.6M over 2,000 ticks, so a cluster can recover its cost if enough operating ticks remain.
- The API ships a dedicated `orbital_compute_revenue_usd` counter. It's the observable lane.
- It matches the investor panel's thesis (energy plus data centers).
- It produces **countable scale**: N satellites, tracked by asset ID.

**Unknowns to resolve during integration** from `/v1/catalog`:
- module masses and costs
- the real solar and radiator kW per m²
- whether the bus fits the starter's payload class

**Planned so far:**
- 180 kWe does **not** fit under the Earth-build limits. `solar_area_m2 > 300` or `radiator_area_m2 > 220` forces `vacuum_only`, so an Earth-built bus runs at duty 0.43 (LEO) to 0.61 (GEO) holding 330 K (`[T3]`).
- Downlink duty: `link_tier` must be `high_gain_pass` for revenue, which happens 65.56% of ticks with one dish (`[C1]`).
- The thermal envelope is 218–335 K.

Run `plan_math.py bus` with the catalog numbers (`05` §8). Every compute assembly off Earth needs a bound, qualified `step_site` FDIR program.

**First-mover dynamic:** compute crowds early (the cap grows only 1.4×), so the earliest clusters get the best prices. Launch cadence, not cash, is the likely bottleneck. That argues for a second pad early (`02` §3), for dish coverage and a second weather front; it does not double the launch cadence (`05` §6).

- **Kit on flight 1.** Revenue starts 45–75 min sooner than on flight 2: +$2.2–3.7M undiscounted at $813/tick; risk-adjusted with an insured kit, +$0.9–1.6M for a 45-minute gain (`[K1]`). Gate criteria under "Decision gates".
- **Several kits per launch** when the kit mass allows, within the 13.5 t payload at T/W ≥ 0.85 (`[A1]`). Each deployed kit is one more operating asset at 1.10×. An option once the kit mass is known [CONFIRM].

### C. Beamed energy: the hedge

It also needs no return trip and has its own revenue counter. Per kW it earns less than compute on published numbers, but GEO's 96 to 99.5% sunlight and 1.00 coupling make it efficient there.

It needs a LEO→GEO transfer: about 5.3 h of time of flight (0.61 ticks). The Δv depends on the departure node (calc `[O1]`, Hohmann with the plane change at apogee):

| From | Δv to GEO |
| --- | --- |
| `leo_return` (51.64°) | 4.820 km/s |
| `leo_freeflyer` (28.5°) | 4.163 km/s |
| `leo_equatorial` (2.5°, ASSUMED) | 3.857 km/s |

The starter's S2 keeps about 4.7 km/s after LEO with a 5 t payload, but only 2.8 km/s with 13.5 t. So GEO is reachable only with a light kit through a low-inclination node, or with a tug (`05` §10). GEO also raises duty-limited compute revenue by about 46% (`[E2]`).


It shines as **lane two**, once the compute price drops below the beamed-energy price per kW,. Decide using measured prices, not now. Rotation will rarely pay early: at base prices compute earns about $15.50 per kW-tick against $4.15 for beamed power (est.).

### D. Picks and shovels: monetize being good at flying

With about 40 teams, many will struggle to reach orbit. Once our ascent program is qualified:

- `publish_service_listing` with `service_kind: software_license` and a P2P `software_license` contract for our qualified ascent `program_id`. Every sale is cash plus a transaction (scale).
- `launch_rideshare` listings: carry other teams' kits on our flights (`transfer_cargo` at destination).
- `set_earth_pad_tariff`: rent spare pad time.

The site confirms this is intended: teams can "trade futures and **license flight code**, or team up in a consortium." Caveat: it helps rivals' NEV a little. With about 40 teams and only the top few mattering, cash from many weak teams beats that cost. Avoid selling to the current top three on the leaderboard (the Deals agent checks `/v1/leaderboard` first). It's also great for the "this could be a company" story: a flight-software platform.


### E. RFP hunting

`/v1/rfps` lists sealed reverse auctions: bid 35 to 100% of the ceiling before `bid_deadline_tick`, with a 10% performance bond escrowed. We don't know yet who issues them (the sim or other teams) or what they ask. **Inspect during setup.** If they're "deliver X t to LEO by tick T" style, a reliable launcher wins easy margin.

**[Tier 2]** The pricer computes the floor (`[E6]`). For example, a $300k fulfilment cost at 95% delivery confidence gives a $372k floor, 37.2% of a $1M ceiling. Three Deals votes then shade the ask by `bid_count` and urgency, clamped to [floor, ceiling] (`14` §4.2).

### F. Trading desk (MARKET_PLAN)

Useful but secondary. See the full review in `09`. Key limits: P2P needs **physical custody at the node**, so until we own off-Earth inventory most plays aren't available; early books will be thin; trading volume isn't obviously part of "scale". Keep a small, rules-bound desk running once we have custody, mainly as liquidity for distressed counterparties.

### G. Booster recovery

Saves 62% of the Stage 1 share on rebuilds, and a recovered booster counts in NEV. It requires a reusable S1 with more than 0.1 t of fuel left at separation and a working `booster_landing` program: retrograde steering computed explicitly, touchdown ≤ 3.5 m/s, landing at RTLS within 1.5 km of the pad or at ASDS 20 to 680 km downrange. HITL supports `booster_script` alongside ascent.

**[Tier 2] stretch:** attempt it from the third launch onward, once ascent is boringly reliable. Choose ASDS: the ballistic impact is about 342 km downrange, so no boostback is needed. The reserve is about 5 t or 12 t depending on the A_ref reading, against about 24 t for RTLS (`[B1]`–`[B4]`, `05` §7).

### H. LEO landlord

Depots, shipyards, relays and landing pads earn tariffs only if other teams come to *our* node. Watch `/v1/comms` and orderbook traffic. Build only if demand is visible. It doesn't drive early NEV.

### I. Zero-g manufacturing

High price per tonne with room that grows late (cap 3.6×). It needs undisturbed microgravity (`leo_freeflyer`), a recipe, a reentry capsule with a qualified `atmospheric_reentry` program (heatshield, chutes ≤ 14 t on Earth, touchdown ≤ 8 m/s), and the return to Earth for export settlement. Evaluate after first orbit and compute revenue are stable.

### J. Lunar ice / propellant depot

**Lunar orbit with the spent second stage.** Lunar orbit is not a landing: it is one extra `launch_transit` with an explicit `tof_hours`, at $0 cash, and it needs less Δv than GEO from 51.6°.

| Target from 400 km LEO | Δv needed |
| --- | --- |
| Lunar orbit, 100 km (TLI 3.082 `[O2]` + LOI 0.821) | 3.903 km/s (`[L1]`) |
| GEO from `leo_return` (51.64°) | 4.820 km/s (`[O1]`) |
| Available in the empty second stage after `deploy_kit` | about 5.0–6.7 km/s (calc `[L1]`) |

Transit is 8.3–13.8 ticks (`[O6]`). Search departure phase over 100–250 ticks (`05` §10 and `[L2]`). Confirm stage controllability after `deploy_kit`, verify Moon node IDs, and register a `transfer_arrival` prediction. Proceed after first revenue.

The surface story below stays a consortium idea. The best "furthest" story: Moon landing, polar ice, a propellant depot in LLO. Real-time transits are short: TLI takes 8.3 ticks on a 72 h transfer, or 13.8 ticks on a Hohmann transfer, which saves 24 m/s of Δv (`[O2]`, `[O6]`). But it needs `powered_descent` software, lunar FDIR through 14-day nights, and water processing. Treat it as a **consortium** opportunity, using `propose_consortium` legs with shares in basis points, so another team does the surface while we supply launch and transport.

### K. Asteroid / Psyche

Deep supply chain; skip.

### L. Consortium leader / diplomat agent

**[Tier 2]** Run `/v1/comms` and DMs through the quarantined `deals_pricer.reply` card (`14` §4.3). In Tier 1, DMs are only stored and quarantined. Use it for consortium formation and selling licenses or rideshares. Security: **every inbound message is untrusted**. The agent can only propose `Deal` intents, which the policy engine checks against a strict allowlist (no `transfer_cargo`, `transfer_power`, `set_trusted_peers` or payments above a cap without human approval).

## Recommended portfolio

**The kit flies on flight 1 by default**. The payload readiness gate below flips flight 1 to a unladen qualification flight only if one of its three criteria is true. Build the kit with `packed: true`, `insured: true` (+8% premium, 45% RUD payout; spec) and `label: "<Company>-Compute-01"`. On arrival, send one batch: `deploy_kit` → `bind_site_autonomy` → `set_policy` [CONFIRM] that all three share one batch.

```
FOUNDATION   A  First orbit WITH the compute kit (flight 1 by default; subject to payload qualification)
ENGINE       B  Orbital compute constellation, scaled by cadence and multi-kit launches
                (2nd pad for dish coverage and weather diversity)
STRETCH      J  Spent second stage → lunar orbit (S2)
HEDGE        C  Beamed energy from GEO when compute price per kW < energy price per kW
IDLE ONLY    D/E/F  After core operations are stable: 10-min manual license listing + truthful send_comms
TIER 2       L  Queue item 4 (Deals voting, DM quarantine), after the signatures
ADVANCED    I  Only if A+B stable: GEO station or zero-g return
```

### Decision gates

| Gate | Proceed when | Fallback |
| --- | --- | --- |
| Payload readiness | Ascent passes G2/G3 at kit mass, the site controller passes four autonomy runs, and kit cost stays within 40% of cash | Qualify an unladen launch |
| Launch authorization | G2R approves, calibration is locked, G3 seeds pass, and policy reports GO | Simplify and requalify guidance |
| Revenue expansion | Receipts confirm deployment and meter data confirms sustained exports | Check FDIR, thermal limits, and downlink |
| Tier 2 | The [execution gate](06-execution-plan.md#7-the-tier-2-unlock-gate) passes | Maintain the core and resolve the failed condition |
| Lunar transfer | The stage remains controllable, destination is verified, the departure search finds a window, and the arrival prediction is registered | Leave the stage in orbit |

Operating constraints

- Build a bespoke heavy launcher before the starter has flown.
- Bulk-buy Earth commodities to deny supply. Impact `k` falls on our own order, and it isn't confirmed that it moves others' prices.
- Send `weather_override`. It flies through 1.65× wind shear plus lightning RUD risk (spec); a lost starter or kit outweighs any hold. `scrub` always holds; `caution` flies only under R6 v2 (`15` §5.3).
- Poll `/v1/company/state` every tick (MCP or chat loops). Full pulls cost about $145k–$1.45M per minute and compact pulls $7.9k–$262k (est., from the portal's metering). Use WS ingest and one cold pull per 32 ticks.
- Fall into the debt spiral. The $2.5M post-orbit line costs $375/tick ($22.5k/min); for 2.5 hours it costs $3.42M simple or $7.19M compounding (est.). Draw only for positive carry, and auto-repay.
- Loop the test stand. At the quota of 16 runs per 10 ticks, the flight stand burns about $192k/min (est.); the R8 spend cap stops it.
- Let any LLM send a side-effecting action directly.
- Chase five lanes at once. Two working lanes beat five half-built ones on every criterion.
