# Policy parameters a directive can move
The digest shows the live values (D-S6). These are the bounds. The router clamps a value outside them and shows the clamp in the next digest.

| Directive field | Parameter | Default | Bounds |
| --- | --- | --- | --- |
| `budget_caps.reserve_floor_usd` | `reserve_floor_usd` | 600,000 | 400,000–2,000,000 |
| `budget_caps.per_mission_cap_usd` | `per_mission_cap_usd` | 1,500,000 | 100,000–2,500,000 |
| `budget_caps.hitl_usd_per_hour` | `hitl_usd_per_hour` (paid test-stand spend per rolling hour) | 40,000 | 0–80,000 |
| `budget_caps.credit_max_payback_ticks` | `credit_max_payback_ticks` | 600 | 200–1,200 |
| `cadence_s` | `strategist_cadence_s` | 90 | 60–300; 0 means unchanged |
| `lane_weights` | `lane_weight_<lane>` | a_launch 0.3, b_compute 0.7, c_energy 0 | each 0–1, normalized to sum 1 |

People set the others: `capex_max_payback_ticks` (600), the LLM spend caps, `halt`, `tier2_unlocked` and `r6_caution_go`. `stale_data_ticks` is fixed at 10.

A directive with a capex request, or with any mission whose `max_spend_usd` is over $1,000,000, waits for a Reviewer approval before it expands. Other directives expand at once. A directive expires 180 ticks after it is made, and a newer directive replaces it.
