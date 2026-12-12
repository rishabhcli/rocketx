# Demo panels and the pitch (S4 · Dhruva, with S5 · AVemmos)

**Status:** draft to agree with AVemmos **by first flight** (TEAM.md handoff). S5 builds the screens in `ground_segment/web/`; S4 owns the numbers and the story. Pitch work never delays a gate (`08` R31).

**Rule for every panel:** show evidence, not claims. Each number links to its source (`packet:`, `receipt:`, `flight:`, `metric:nev@<tick>`, `pred:PR-n`), shows its `as_of` tick, and goes grey when its data is more than 10 ticks old (R15). A replay is labelled **REPLAY**.

## Live money and resources (refresh every 1 s)

All of this comes from one read-only call per refresh: `ground_segment.pricer.economy.economy(conn)` (CLI: `python -m ground_segment.pricer economy`). The `/status` contract fields come from `status_nev(conn)` and `status_revenue(conn)`, which are schema-checked in `tests/pricer/test_pricer_economy.py`.

| Panel | Shows | Source fields |
| --- | --- | --- |
| **1 · NEV** (hero) | Big NEV number, change since start ($ and %), sparkline of the last 300 ticks with cash beneath it | `money.nev_usd`, `nev_change_usd`, `nev_change_pct`; `series.nev`, `series.cash` |
| **2 · Cash position** | Cash, debt, reserve floor, money committed to missions, escrow (orders + RFP bonds), **free cash**, net burn per tick and **runway to the reserve**. Turns amber when runway < 600 ticks, red when free cash < 0 | `money.*` |
| **3 · Revenue** | $/tick by lane now and over 30 ticks, cumulative revenue, and a **"first credited revenue"** marker at the first tick a lane counter rises (link to that `packet:`) | `revenue.per_tick_by_lane`, `avg_30_ticks_by_lane`, `cum_usd`; `/status.revenue` |
| **4 · Resources** | One row per asset: node, link tier, health, fuel (t), battery (kWh), bus temperature, fault, `as_of` tick. Totals row. Inventories by node and commodity | `resources.fleet`, `resources.totals`, `resources.inventories` |
| **5 · Spend** | Cash spent since start split into test stands, state-pull overage, P2P fees and other; **real dollars** for LLM (total and last hour) shown separately, never added to sim dollars | `spend.*`, `real_usd.*` |
| **6 · Payback and decisions** | Payback table (option, capex, $/tick, ticks to payback, input sources marked measured or assumed); kit GO/NO-GO with its reasons; NEV experiments with verdicts | `payback`, `nev_experiments`; kit table from `python -m ground_segment.pricer kit` |
| **7 · Desk** (after the Tier 2 unlock) | Open orders, fills, stage (0/10/20% of free cash), drawdown vs the −$100k stop, RFPs open (max 2) | `desk.*`; guardrail state from `ground_segment/desk` |

## Evidence panels (research/07 §5, S5 owns)

| Panel | Economy tie-in (S4) |
| --- | --- |
| **Called Shots** | Our kinds: `asset_revenue` (first OPERATING), `payback` (each capex), `nev_experiment` (each experiment). **Misses stay visible**: a miss corrects the appraisal ratio in the payback table, so show the corrected row next to it |
| **GO/NO-GO** | The `budget` station vote comes from R4/R5 and the kit cash check (insured kit ≤ 40% of cash) |
| **Recovery** (Kill It) | Show cash before and after the kill: **money moved once** |
| **Swarm** | LLM spend by role next to panel 5's real-dollar line |
| **End-to-end trace** (research/07 §2) | One trace: `packet:` (telemetry) → Strategist digest (shows our payback rows and export prices) → directive → policy check (R4 cash floor, R14 band) → workflow transition → `batch:` → `receipt:` → the NEV change in panel 1 |

## The 60-second pitch (from evidence on screen)

1. **"We run a space company, hands-off."** Panel 1: NEV now and since start. *(5 s)*
2. **"It earns."** Panel 3: the first credited revenue marker, its `packet:` ref, $/tick now. *(10 s)*
3. **"It calls its shots."** Called Shots: the `asset_revenue` prediction made before deploy, the observed value, hit or miss. Point at a miss and the correction it caused. *(15 s)*
4. **"Claude decides; code checks; the server proves it."** End-to-end trace: one packet to Claude to policy to receipt to NEV. *(15 s)*
5. **"Kill it."** The judge presses Enter: Recovery shows `duplicate_actions = 0` and cash moved once (panel 2). *(10 s)*
6. **"And it can't go broke."** Panel 2: reserve floor, free cash, runway; the desk trades only out of free cash, after missions. *(5 s)*

Backup if the network drops: the saved best-run screenshot (by 14:30) plus the recorded Kill It, labelled **REPLAY**.

## To agree with AVemmos

- [ ] Panels 1–3 for the demo; 4–7 as second screens
- [ ] `/economy` route in `web/` that returns `economy(conn)` (read-only, no secrets; the test checks for tokens)
- [ ] Amber and red thresholds for panel 2
- [ ] Where the kit table and NEV experiment verdicts live on screen
