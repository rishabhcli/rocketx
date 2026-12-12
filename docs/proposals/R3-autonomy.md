# Proposal: autonomy levels for R3 and the Tier 2 gate

**Status:** DRAFT, needs team agreement (contract change: research/13 §8.1, research/06 §7).
**Author:** Dhruva (S4). **Needs:** Catherine (S1: daemon policy engine, `policy_params` seed row), Rishabh (S3: Strategist rulings, Reviewer, operator), Blar (S2: calibration lock), AVemmos (S5: notifications on Mission Control).
**Code so far:** `ground_segment/desk/autonomy.py` (decision rules, used today only by the desk's drawdown restart; the desk defaults to level 0 = today's behaviour). Nothing in S1's paths is changed.

## Why

The goal is a swarm that runs hands-off. Today R3 waits for a human and **denies when nobody answers**. That's safe, but walk away and the company stalls: no calibration lock means no program can bind to a vehicle (R12), there's no Tier 2, no contracts, and no credit for growth assets.

Hands-off makes guardrails matter more. So this proposal keeps every hard limit, adds none that can loosen at runtime, and gives agents room to act creatively **inside** machine-checked bounds, with the rocket and space infrastructure always first in line for cash, vehicles and action slots.

## Design: hard floor, flexible envelope

| Layer | Who can change it | Examples |
| --- | --- | --- |
| **Hard floor** (never automatic, never widened at runtime) | Humans only, by contract change | the NEVER_AUTO list below; reserve floor min $400k; kill switch; `weather_override` never sent; transfers only to allowlisted teams |
| **Envelope** (machine-checked bounds) | Strategist inside `[min, max]` (existing R-rule ranges); humans for the ranges themselves | per-mission cap, HITL budget, price bands (R14), desk stage limits, RFP commitment cap |
| **Creative choice** (agents, no approval) | Strategist, Engineer, Deals, desk | which lane, which mission, which program patch, which RFP, which export to sell and when, buying mission supplies in orbit instead of launching them |

**Infra-first rule.** Every automatic money decision is ranked: (1) live missions and asset care, (2) revenue assets, (3) infrastructure that others pay to use, (4) trading. Code already in this repo:

- **Desk budget comes from free cash**, after debt, the reserve and remaining mission budgets.
- **The desk yields its action slots** while a mission batch is waiting.
- **A drawdown stops trading, never mission supply or export sales.**
- **Mission-supply buys** (`MissionNeed`): a live mission can buy propellant or parts on the P2P book when that beats launching them. Payment comes from that mission's own budget, so it works before first revenue.

## `policy_params.autonomy_level` (new row)

`('autonomy_level', 0, 0, 2, 'default', NULL, :now_ms)`. Set **by humans only** (`admin policy set autonomy_level N`); a directive can never change it.

| Level | Meaning |
| --- | --- |
| 0 MANUAL | Today's R3: human approval, deny on timeout |
| 1 BOUNDED | R3 intents that pass the machine checks below **plus the Reviewer** are approved automatically; anything outside the bounds is denied. Humans are notified, not waited on |
| 2 HANDS_OFF | Level 1, plus: Tier 2 unlocks itself when the gate holds, the desk restarts itself once after a drawdown cool-off, and Strategist `escalate_human` rulings auto-decline |

On adoption, Catherine adds the seed row and the daemon calls `autonomy.decide()` where it raises an approvals row. Every automatic answer still writes an `approvals` row with `decided_by = 'auto:L<level>:<intent>'`. That gives the trace and the judges one row per hands-off decision. No schema change is needed.

## Replacement text: research/13 §8.1, row R3

**Current:**
> R3 | Human approval (default deny after 120 ticks (calibration locks: 900 ticks)); contracts … scrapping or deorbiting an asset; selling the starter vehicle; `set_trusted_peers` or any transfer to a non-allowlisted company; contracts > $250k; credit draws > $500k; a second breaker trip on one mission; locking a twin calibration

**Proposed:**
> R3 | **Approval by autonomy level** (`desk/autonomy.py`, moved to `common/` on adoption). **Never automatic** (human only, deny after 120 ticks): `set_trusted_peers`; any transfer to a non-allowlisted company; scrapping or deorbiting an asset; selling the starter vehicle; any action triggered by another company's message text; locking an **out-of-tolerance** calibration. **Level 0:** everything else in this row also waits for a human (today's rule). **Level ≥ 1, automatic within bounds, else deny:** locking a `within_tolerance` calibration when the pipeline's independent replay reproduces it and the Reviewer approves; `propose_`/`accept_p2p_contract` ≤ $250k with an allowlisted counterparty, price inside the R14 band, desk guardrails passing and Reviewer approval (contracts > $250k: deny); credit draws ≤ $1M with pricer payback ≤ 600 ticks (R11) and auto-repay armed (> $1M: deny); a second breaker trip parks the mission (deny). Every automatic decision writes an `approvals` row with `decided_by = 'auto:L<n>:<intent>'`.

## Replacement text: research/06 §7, gate row 5

**Current:** `5 | An operator confirms the results and enables Tier 2 | admin policy set tier2_unlocked 1`

**Proposed:** `5 | Level < 2: an operator confirms and enables Tier 2. Level 2: the daemon sets tier2_unlocked = 1 when conditions 1–4 have held for 60 consecutive ticks, and sets it back to 0 on any open P0 incident or canary failure | admin policy set tier2_unlocked 1, or an approvals row decided_by = 'auto:L2:tier2_unlock'`

## Other changes in the same package

| Area | Change |
| --- | --- |
| Strategist rulings `escalate_human` | Level ≥ 1: auto-decline + notify (`auto:L1:strategist_escalation`) |
| Desk drawdown stop (−$100k from baseline) | Level 2: one automatic restart after a 300-tick cool-off at **half limits**; a second drawdown waits for a human |
| R6 v2 (caution-weather launches with a live-wind stand run) | Turned on by the Tier 2 gate at level 2 instead of by a human |
| Unknown or new R3 intents | Deny by default at every level |

## What hands-off still needs before we set level 2 (not in this change)

1. **A watchdog** for the cases a human catches today: 401 errors, a frozen stream, spend rising faster than planned. It should auto-halt (R1) and send a push notification.
2. **The canary injector on a timer**, so the gates keep proving themselves while nobody watches.
3. **The economy inputs below,** written by the economy owner.

## Economy interface (what the desk and autonomy rules read)

| Input | Producer | Must agree with |
| --- | --- | --- |
| Price bands `band_<market>_<commodity>_floor/_ceiling` | pricer → `policy_params` (R14) | `desk/pricer.sell_floor` / `buy_ceiling` (fee-adjusted) |
| `MissionNeed.max_price` | pricer: `V_orbit = ask_earth + C_flight / payload_t` ([E7]) | `desk/pricer.orbital_value` |
| RFP floor | pricer `e_rfp` payback row | `plan_math.rfp_ask_floor` (margin 0.15); checked by `tests/test_economy_consistency.py` |
| Export floors per commodity | pricer (unit cost + margin) | export curve `plan_math.export_price` (same test) |
| Credit payback for `credit_draw` | `payback_rows.payback_ticks` | R11 ≤ 600 |
| `committed_usd`, `revenue_assets`, `vehicle_free`, `mission_pending` | daemon (missions, asset_care, batches) | desk guardrails |

## To agree at standup

- [ ] Hard-floor list (NEVER_AUTO) complete?
- [ ] Bounds: contracts ≤ $250k, credit ≤ $1M at ≤ 600-tick payback, Tier 2 hold 60 ticks, desk cool-off 300 ticks
- [ ] Who may set `autonomy_level` (proposal: humans only, via the admin CLI)
- [ ] Target level for the 2:30 freeze (proposal: 1; level 2 only once the watchdog and timed canaries run)
