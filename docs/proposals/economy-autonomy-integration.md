# Autonomous economy integration

S4 exposes read-only compute opportunities and desk input checks. First flight uses compute kit `bp-38059` at `sso_polar`. Routine spending remains cash-funded and subordinate to flight.

## S1 and S5 evidence

- Complete launch arrival, kit deployment, and asset care using the existing persisted workflows. Correlate receipts and confirm the matching assembly and credited lane revenue before reporting an asset operating.
- Supply a fresh, complete starter-flight cost basis to S4. The reader accepts `inputs_json.launch_quote` on a current `starter_reflight` payback row. Include `destination_node`, `spaceport_id`, `fuel_usd`, `vehicle_usd`, `fees_usd`, and a verified `source` in `receipt:<epoch>:<seq>` form. Use explicit zeroes only for known zero charges. S4 owns the row. Until there is a producer for the cost basis, the catalog fuel estimate is visible and the spend stays on hold.
- Expand approved capex directives to `CX-<directive_id>-<i>`, validate R1/R4/R16, and reserve the purchase before dispatch. Have S5 confirm the operational pad and dish and the observed coverage before S4 uses the second dish in a forecast. Carry the exact payback option key and register the forecast before dispatch.
- Implement repayment and the existing R11 checks in S1. Make cash available to market activity only after covering the reserve, outstanding mission spend, and undelivered RFP costs. The RFP adapter must account for the winning bid's delivery reservation from bid submission through settlement, including outstanding bids with no award yet.
- Feed the desk fresh order books, listings, RFPs, leaderboard, custody and fill data. Systems without reconciled receipts should hold new orders for that exposure. Call `desk.inputs.evaluate_tick(conn, our_company=..., match_end_tick=...)` only under the active daemon lease and the existing Tier 2 gate. Set `rfp_fulfillment_ready` only after the RFP delivery loop passes settlement tests. Persist proposals and forecasts before dispatch with their original idempotency keys. Stage exports and P2P first, then RFPs when fulfillment and settlement work end to end, then allowlisted deals. Keep untrusted DMs out of action inputs.

## S3 and S5 consumers

- Read `ground_segment.pricer.opportunities.compute_options(conn)` for explicit destination, qualification hashes, cost components, evidence age, estimated marginal revenue, payback, and holds. The same data is in `GET /economy` under `compute_opportunities`. Use only eligible options for spend proposals, with the existing Reviewer gates. The daemon must independently recheck before dispatch.
- Preserve existing Mission Control fields. Render the additive desk exposure and P&L fields and the economic decision trace from forecast to batch and receipt. Distinguish measured P&L from unavailable P&L. Leave unqualified revenue lanes out of the executable candidate list.
- The planned pad and dish priorities remain planning guidance until the daemon can enforce R16 and confirm the new pad in world state. Keep subsequent acquisitions closed until the single-kit cash, receipts, and revenue path is verified.

## Acceptance

Replay the approved compute mission and one qualifying capex purchase through restart, then one Tier 2 order through fill and marked P&L. Confirm that no action spends below the cushion and no receipt moves money twice. Repeat in read-only shadow before exercising the live gates. Keep the operator's Tier 2 unlock and existing live game action rules.
