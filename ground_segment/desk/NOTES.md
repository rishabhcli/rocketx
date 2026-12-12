# Trading desk: how it fits the Space Race environment

Spec: `research/market-plan.md`. Review: `research/09`. This file lists what the v2 pass changed after checking the desk against `resources/` (portal archive, API reference) and `research/` (contracts 13, prompts 14, swarm 12, Called Shots 15, economics 02). 

## What changed and why

| Gap in v1 | Source | v2 behaviour |
| --- | --- | --- |
| `order_fill` has no `order_id`, only `buyer_id` / `seller_id` | Protocol ICD 5.7 | `fills.attribute()` infers our side from the company id and matches our resting orders FIFO on (node, commodity, side), honouring the limit |
| Off-Earth actions outside a high-gain pass go to `command_queued` and run ticks later | Protocol 2; policy R7 | `Context.link_ok`: orders at an off-Earth node are proposed only during a pass. Earth nodes are always reachable |
| The desk acted on stale data | R15 (10 ticks) | `Snapshots.data_tick`: if the data is older than 10 ticks, nothing new is sent; escalations still surface |
| Reserve floor was $500k | R4 default $600k | `DeskConfig.reserve_floor_usd = 600_000` |
| Halt still allowed stale cancels only | R1 safe-hold; `research/02` 7 | Halt and endgame cancel **every** resting order, so escrow returns to cash; no new buys or RFP bids |
| No endgame | `research/02` 7, `research/09` issue 4 | `match_end_tick` (from `/v1/health` `default_match_ticks`): last 20% = cancel all, no buys, sell exports down; infrastructure is never touched |
| Trading isn't the engine; exports are | `research/09` issue 1 | New every-tick play `scheduled()`: sells provenance-backed exports held at an Earth spaceport via `spot_trade`, sized so our own tonnes don't push `P(Q_world + q)` below the floor |
| RFP bids ignored the Deals agent design | `research/12` (3 votes, median, band clamp) | `pricer.combine_votes()`: median of Claude votes clamped to [max(floor, 35% C), C]; >25% spread → floor held and escalated |
| No Called Shots | `research/15`; `13` 10.4 `PredictionLedger.register` | Each sent order or export returns a `shots` row: `desk_fill` (uniform price in [limit, best opposing quote]) or `desk_export` (price after vs before our tonnes). Grade it against `order_fill` / revenue |
| Inbound DMs not handled | `research/14` 4.3, canary C4 | `dm_signals()` → always an escalation; the body is carried as `untrusted_body`, never parsed into an action |
| Licensing had no floor | `research/09` licensing note | `risk.check_listing()`: `software_license` ≥ $150k |
| Leaderboard parser guessed a flat shape | Protocol 3.1 `{tick, leaderboard: [{rank, score: {...}}]}` | Parser reads the nested `score` |
| No per-tick action cap | Actions 1 (64 per batch and per tick) | Cancels and new actions together stay ≤ 64 per tick |
| Desk could emit Earth buys | Mission fuel belongs to the daemon | `spot_trade` from the desk must be a sale (`delta_tonnes < 0`) |

## Still open (CONFIRM at 10:30, needs live data)

- JSON field names for orderbook, RFPs, listings and macro (`snapshots.py`, marked CONFIRM). Check `/v1/schema`.
- Does `Q_world` include our own sale in the same tick? The export sizing assumes yes (conservative).
- Endgame scoring cutoff tick and whether the match clock resets before scored play.
- Do our Earth buys move other teams' prices? (`research/02` 6 experiment 6). Until then, no supply-denial play.

## Wiring (once Phase 0 exists)

| Desk input | Comes from (single writer, `13` 3.5) |
| --- | --- |
| `Snapshots.*` | `market_snapshots` (world) |
| `our_orders` | `orders` (world) |
| order fills | `fills` (ingest), then `fills.attribute()` |
| `dm_rows` | `dm_inbox` (ingest, quarantined) |
| `link_ok`, `custody`, `export_holdings` | `assembly_telemetry` / world cache |
| `bands`, `export_floors`, `rfp_costs` | pricer (`payback_rows`, R14 bands in `policy_params`) |
| `cfg.killed`, `cfg.tier2_unlocked` | `policy_params.halt`, `tier2_unlocked` |

| Desk output | Goes to |
| --- | --- |
| `batches` | daemon `batches` (only the daemon dispatches) |
| `shots` | `PredictionLedger.register(**shot)` |
| `escalations` | Reviewer / human approval queue |
| `trace` | `/status` and the judge trace |

## Guardrails: aggressive, but never at the build's expense (Dec 12)

The direct worst case was already small (a fully stranded $400k book at 0.5× scrap is about $200k). The bigger risk was the desk competing with missions for cash, the launch vehicle and API capacity: one minute of a cluster's revenue is $49k–$108k, so a few minutes of mission delay costs more than the desk can earn all day.

| # | Guardrail | Code |
| --- | --- | --- |
| 1 | Budget from **free cash** = cash − debt − reserve − remaining mission budgets (`Book.committed_usd`). Book share by stage: **0%** before the first revenue asset, **10%** with one, **20%** with two or more (`Book.revenue_assets`). Pair cap 5% of free cash. Selling held stock and export sales are always allowed | `risk.check_order`, `Book.free_cash`, `DeskConfig.book_frac_by_stage` |
| 2 | RFPs: at most **2 open**, a **free vehicle** required (`Context.vehicle_free`), bonds + delivery cost ≤ **25% of free cash** | `risk.check_rfp` |
| 3 | **Drawdown stop**: desk P&L ≤ −$100k cancels every resting order, stops new trades and escalates for a human reset. Export sales keep running | `risk.desk_stopped`, `desk.tick` |
| 4 | **Action budget**: ≤ 8 desk actions per tick (of 64). If the daemon has a mission batch waiting (`mission_pending=True`), the desk sends nothing that tick | `DeskConfig.max_actions_per_tick`, `desk.tick` |
| 5 | **One combined cash rule**: cash − cost − debt − mission budgets ≥ reserve | `risk._cash_after` |

Inputs the daemon must supply: `committed_usd` (sum of `max_spend_usd` minus spent over non-terminal `missions`), `revenue_assets` (healthy assets with revenue in the last N ticks), `desk_pnl_usd` (scorer), `open_rfps` / `rfp_commitments_usd` (`commitments` rows with source 'rfp' and status open/at_risk), `vehicle_free`, `mission_pending` (any `batches` row for an `m:` key in `pending`).

## Inputs are wired (Dec 12)

`ground_segment/desk/inputs.py` builds every desk input from the shared DB (read-only); its docstring maps each input to its table and owner. Still open with the owners:
- **Catherine (S1):** run the desk (`inputs.load` → `desk.tick`) inside the daemon, or as a supervisor child that hands its batches to the daemon. The desk must not write `batches` itself (single writer). Mission budgets need `params_json.max_spend_usd` and `spent_usd` on `launch_mission` / `capex` rows; RFP commitments need `obligation_json.bond_usd` and `delivery_cost_usd`.
- **AVemmos (S5):** `market_snapshots` sources `orderbook`, `rfps`, `p2p_listings`, `macro`, `leaderboard`, and a `state` / `telemetry_full` snapshot whose `inventories` gives custody [CONFIRM field].
