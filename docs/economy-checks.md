# Economy checks

## What the team can decide now

Model the registered 10.1 t SSO compute kit first. A historical replay of 86 public observations between ticks 1,789 and 1,875 on 12 December gave $860.23 per tick at 88% duty and 65.56% coverage. At that rate, an asset lost after 200 ticks would leave about $129,317 unrecovered before any insurance proceeds. These figures are simulator dollars. The replay is historical and does not establish actual settlement.

| First deployment at Esrange | Basis | Estimate |
|---|---|---:|
| Insured compute kit | Registered bill of materials, local markup and insurance | $199,962 |
| Starter fuel | Local midprices and average price impact | $90,399.91 |
| Initial qualification | Four flight and four autonomy trials | $11,000 |
| Total | Existing starter, before repairs, replacement and operating costs | **$301,361.91** |

Average estimated cash recovery was about 350 earning ticks at full uptime or 438 at 80% uptime. The site controller caps duty at 1. At 2.5 seconds per tick the 600-tick planning target takes 25 minutes. Model energy from delivered, billable MWh after losses. Under a 2 MWh assumption, power led in 49 of 86 observations. No settlement or repeat cost has been demonstrated by this replay.

## Reading Mission Control

- The first-flight panel shows estimated cash recovery, 80% uptime and the cash balance after 200 ticks relative to the initial cost. The live opportunity list separately requires released programs and a complete current quote. Missing or invalid market data holds spending. The scheduled end is tick 10,080 for this match.
- Free cash deducts debt, reserve, remaining mission budgets and open RFP delivery costs. Escrow is shown separately because the cash balance already reflects holds. Missing budget amounts reserve the policy cap. Explicit cost fields on successful build and fuel receipts replace the corresponding estimate. Missing charges stay unpriced. The residual can include escrow, conversions, settlements and other cash movements.
- The opening cash minus NEV gap is a baseline. Later experiments need a raw company observation before the action and a different one at least five ticks after the matching receipt or complete batch. Earnings and known fees are removed. A concurrent successful action, a fill or an unusable counter makes the result inconclusive.
- Use the read-only command `python -m ground_segment.pricer economy` with the configured database to inspect `money`, `spend`, `market_watch`, `second_dish` and `compute_opportunities`.

## Before spending

1. The daemon checks the full mission budget, builds, fuel, active commitments and reserve. It uses the conservative end-of-order fuel price for spending checks. A missing build estimate holds the request. A human can supply an insured kit price and a vehicle price with the admin options `--kit-cost-usd` and `--vehicle-cost-usd`. A partial build or nonempty tanks require reconciliation. Failed loading alone may retry loading, and a successful purchase is never deliberately repeated.
2. To record an operator estimate in the pricer database, use `python -m ground_segment.pricer quote --receipt receipt:EPOCH:SEQ --destination NODE --fuel-usd FUEL --vehicle-usd VEHICLE --fees-usd FEES`. Supply actual numbers and an ingested successful fuel purchase within the last ten ticks. The receipt anchors the quote. It does not verify the operator's other amounts. The command records evidence only. Without a previous fuel receipt the automated compute option stays on hold. A first operator-managed deployment follows the existing admin workflow.
3. Require the deployed kit at the specified destination and three consecutive increases in its lane's revenue counter. Before expansion require 50 complete ticks in one stream epoch, healthy assets and positive compute income backed by net cash growth after debt increases and power proceeds. A replacement vehicle quote is still required. Company counters cannot attribute income to individual kits in a multi-kit fleet.
4. A pad requires an approved directive, at least 124° separation, a current row for the exact operating fleet and enough incremental revenue to repay $900,000 including 12 construction ticks. At 600 ticks that means $1,530.61 per tick. Compare actual compute support, fees and coverage under peering before approval. An order waits for explicit evidence of an operational dish on the account. After 20 ticks without evidence the daemon records a policy alert.
5. For the desk, check remaining quantity and bid deadline. No speculative buys or RFP proposals run by default. Preserve the $150,000 license floor. Treat asks as offers. Export quantities are capped by both custody and off-Earth provenance.

## Verification boundaries

The world cache reads public markets independently. The local tests use synthetic company evidence for `earth_pads[].operational`, `with_ground_dish`, `off_earth_provenance` and explicit receipt `cost_usd`. The live response formats for these fields still need confirmation. Absent fields prevent the relevant confirmation or leave the amount unreconciled. The historical $13,423 residual needs original account records. No live orders, software releases, launches or credit draws are part of the offline verification.


## Automatic compute purchase decision

The downside estimate applies 80% uptime and the highest observed world supply relative to demand capacity in the past 600 ticks. It requires at least 30 ticks of recent observations. Deduct 110% of total quoted costs, limit earning time to 600 ticks and allow 30 ticks for setup before the scheduled match end. These are planning choices. They do not model loss of the vehicle or guarantee a return.

The first-flight scenario uses the currently owned starter and the last-tonne fuel price. The $40 external pass assumption is for comparison only. A listing is insufficient evidence of delivered coverage. The cash check gives no credit to the scenario. An unknown or maximum collision indicator, a missing calibration or a stale catalog prevents automatic purchases. The indicator is not a measured probability of loss.

The daemon pins the receipt, programs, port, payload, vehicle and costs. It rechecks them before a new build or fuel order and at first dispatch. A held order needs reconciliation before resuming. Previously sent orders retain their original idempotency keys. These checks apply to automated compute missions. Operator missions still require separate approval and the normal flight readiness checks. The first automated quote needs a confirmed fuel purchase, so a new account cannot bootstrap from a price estimate.
