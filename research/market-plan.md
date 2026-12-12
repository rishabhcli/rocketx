# Market plan

## Operating decision for 12 December

Prioritize a single qualified SSO compute deployment. The first-flight planning estimate on the existing Esrange starter is **$301,362**. Keep credit and speculative inventory purchases disabled. Treat power and additional ground coverage as scenarios until the settlement checks in the [economy runbook](../docs/economy-checks.md) pass. The playbooks below describe possible trades after the evidence and execution gates clear.

Use simulator market signals to value inventory, price services, and evaluate contracts. Book trades only within deterministic inventory, cash, and custody constraints. The [simulator physics reference](../resources/official-portal-offline.md#white-box-physics) documents the economic model.

### Mechanics that shape the strategy

The P2P book clears **once per tick** at one volume-maximizing uniform price
per node and commodity, charges **0.5%**, requires physical custody, and blocks
self-trades. This is an auction, not a continuous orderbook: the edge is
bidding your true reservation price with correct size, every tick, without
emotion. A model proposes quotes; the daemon gates and manages them, cancels
stale orders, and enforces hard inventory and cash limits plus a kill switch.
[Market mechanics](../resources/official-portal-offline.md#white-box-physics)

Earth spot buys pay an ask spread and **path-independent impact on our own
order size**: `k=0.00026` for chemical propellants and `k=0.0052` for xenon,
metals, and parts, plus the regional multiplier. Whether our buys move future
prices for other teams is **CONFIRM**: make one small controlled buy
and compare public prices. Do not bulk buy to deny supply before this is known;
on current mechanics that likely only taxes ourselves. Non-export goods sold
back to Earth receive **0.50x scrap value**, and stockpiles are conservatively
appraised in NEV. Hoarding is costly. [Spot and NEV](../resources/official-portal-offline.md#white-box-physics)

Earth has four separate export-demand curves (beamed energy, orbital compute,
zero-g manufacturing, rare metals) with
`P = P_base / (1 + 0.65 x Q_world / Q_cap(tick))`; capacity grows over the
match. Enter the least crowded feasible export first and rotate when realized
price falls below margin. Watch `GET /v1/market/macro` rather than
extrapolating a stale price. [Export curves](../resources/official-portal-offline.md#white-box-physics)

Real off-Earth scarcity comes from deployed infrastructure: there are no
computer-run vendors beyond Earth. Prioritize a first useful depot, landing
pad, or shipyard at a contested node, then publish a profitable
`set_utility_tariff`. Rent spare Earth launch capacity via
`set_earth_pad_tariff`; price sealed demand with `submit_rfp_bid`; license
proven flight code as `software_license`; use `propose_consortium` when a
supply chain needs another team. First deployment offers commercial timing,
**not guaranteed exclusivity**. [Economy overview](../resources/official-portal-offline.md#simulation);
[actions](../resources/official-portal-offline.md#48-actions-and-markets)

### Corrections checked against the physics doc

- **Earth buys fill at 1.07x mid** (the spread) *before* the size impact `k` and the regional spaceport multiplier. A round trip through Earth loses at least 7%, and much more if the goods end up scrapped at 0.5x. Buy on Earth only for goods we will use or export.
- **Export capacity grows unevenly.** Zero-g manufacturing goes from 62 t to about 223 t (3.6x) and rare metals from 135 t to about 432 t (3.2x). Beamed energy (115 t to 161 t) and orbital compute (90 t to 128 t) grow only about 1.4x. Energy and compute crowd early; zero-g and metals have room late. "Least crowded first" applies only to exports we can actually supply: exports must be provenance-backed and physically returned to Earth, and zero-g goods also need undisturbed microgravity plus reentry.
- **NEV favors healthy infrastructure.** Active off-Earth infrastructure counts at **1.10x** its appraised value, but only **0.05x** once its health is at or below 5%. Credit-line debt is subtracted. A depot is worth more than its tariffs, keeping it healthy is a source of asset value, and the 45% insurance payout does not come close to covering a wreck.
- **Every node and commodity has its own order book,** each clearing at the price that maximizes traded volume, with self-trades blocked. Bids must target the right node; an imbalance at one hub does not carry over to another.

### Trade evaluation

- Every message has a cost. Quote only where expected edge clears fees, spread, and impact. Thin markets are where per-message costs eat the edge.
- Bid the true reservation price and never chase.
- Score every trade after the fact and update the price bands from the results.

### The trading desk

- **Scout (daemon + cheap model):** watches auction clears, RFPs, tariffs,
  queues, weather, launches, scrubs, crashes, and macro export prices every
  tick. Emits events, not opinions. This is where the 16-tick archive pays.
- **Pricer (deterministic):** reservation prices from the ledger. Sell floor =
  marginal cost + slot opportunity cost + expected failure/penalty + carrying
  cost + minimum margin. Buy ceiling = value in use at that location and time
  minus transport, delay risk, and a safety haircut. Propellant already in
  orbit is worth ground price plus avoided launch cost; price it that way.
  Contract bid floor = direct cost + expected penalty + working capital cost
  + margin; for `submit_rfp_bid`, account for the 10% performance-bond escrow
  and the 35%-of-ceiling bid floor. It is a sealed reverse auction: bid 35%-100%
  of the ceiling before `bid_deadline_tick`. Shade above the floor by competitor
  count, urgency, and cost advantage.
- **Trader (agent):** chooses among pricer-approved actions, sizes positions,
  bundles legs, times entries, inside bands set by the orchestrator.
- **Counterparty red team:** default risk, penalty exposure, correlated
  failure, stranded-inventory risk. Veto above size thresholds.
- **Executor (deterministic):** idempotent submission, read-back reconcile,
  exposure limits in code.

Capital discipline: a trading book separate from build capital. Until live
constants prove otherwise: at most 20% of liquid cash in open trading
inventory, at most 5% in any single counterparty or commodity-location pair, a
hard reserve floor trading can never touch, and no debt-funded speculation
(debt reduces NEV and interest runs per tick). Position size scales with
measured edge, capped so one bad fill cannot kill a build track. Every trade
is scored after the fact: realized price versus reservation, slippage, fees,
forecast versus actual. Reflection updates the bands.

### Market opportunities

1. **Be the liquidity when others are forced.** Scrubs, crashes, and deadline
   crunches create forced buyers and sellers. Keep cash and capacity reserve
   plus precomputed emergency price cards so the daemon can quote in one tick.
   Rivals' bad luck becomes our order flow. Most reliable play in the book.
2. **Capture overflow and failure demand.** Scout detects a rival scrub, crash,
   or long queue; trader immediately offers a bundled replacement (launch plus
   transfer plus return) with a reliability guarantee priced above standard
   but below the customer's deadline penalty. First credible quote wins
   distress demand.
3. **Enter the least crowded export, rotate on price.** The four demand curves
   reward whoever reads `Q_world / Q_cap` and moves first, then leaves before
   crowding crushes margin. This is competitive trading Earth's demand from slower teams.
4. **Undercut on total cost, not headline price.** Bundle legs rivals sell
   separately, absorb a penalty clause they refuse, use backhaul capacity on
   returning vehicles whose marginal cost is near zero. Structural edge, not
   a fee war.
5. **Take the leg nobody can fly.** In multi-leg and consortium deals, bid hard
   for the piece matching our unique asset (return, assembly, power, compute,
   a tug already in the right orbit) and become the indispensable
   subcontractor collecting margin from the prime.
6. **Buy stranded commodities, sell rescues.** Misplaced propellant, unsold
   metals, and unused service capacity can be worth little to their owner and
   much to whoever holds the complementary asset. Price between stranded value
   and our value in use; capture most of the spread because the archive spotted
   it first.
7. **Information competitive trading from the archive.** Infer rival cost curves from
   bids, accepted tariffs, vehicle choices, and launch cadence. Bid just
   inside their floor on contracts we want; stop bidding up contracts they
   need more. Spot cash-stressed teams (discounting, dumping inventory,
   missing fees) and be their liquidity provider at our price. Protect our
   own information: stagger sizes, avoid predictable timing, never reveal
   deadlines or reserves.
8. **Reserve scarce capacity before the crowd prices it.** Second pad, depot
   space at transfer nodes, assembly time, bought early while queues are
   empty, diversified across ports so one weather front cannot strand us.
   Sell surplus via tariffs; keep schedule certainty rivals lack.
9. **Standardize, then toll.** Publish docking, propellant, power, and data
   interfaces early and make them easy to adopt. Switching costs trade future
   flow without another price cut. Price tolls for total profit, not maximum
   fee; excessive tolls trigger bypass and self-build.
10. **Endgame conversion trade.** In the final stretch, convert to scored
    value early and keep cash to buy distressed commodities or services via
    the P2P book or service listings (CONFIRM).
    Remember stockpiles appraise conservatively and scrap pays 0.50x: the
    winning endgame is usually selling into strength, not holding inventory.
    Exact timing depends on the award formula and `default_match_ticks`,
    both CONFIRM.

### Reaction rules: if this, then the swarm does that

Agents execute pre-approved plays inside bands and escalate only outside them.
The daemon handles the 1 Hz layer; agents wake on the events that matter.

| Trigger (scout detects) | Immediate response | Escalate when |
|---|---|---|
| Rival scrub or crash | Offer overflow capacity and rescue at emergency price card | Guarantee or penalty above cap |
| Pad/depot queue spike | Raise tariffs, sell reserved surplus, re-route own missions | Own flagship would miss its window |
| Auction price below value-in-use minus haircut | Bid reservation price, size to position cap, staged | Fill would breach inventory/location cap |
| Price above replacement cost plus margin | Sell down to operating minimum, reprice tariffs up | Selling would strand a committed mission |
| Export price falls below margin | Rotate to least crowded feasible export | All four exports below margin (pivot to tariffs/contracts) |
| New RFP posted | Pricer floor, shade by competitor count/urgency, red-team penalty check | Bid above size threshold or penalty uncapped |
| Rival undercuts our tariff | Do not match blindly; bundle, guarantee, or cede low-margin flow | Below our marginal cost for many ticks: investigate distress or bug, do not chase |
| Counterparty misses payment/delivery | Freeze exposure, invoke terms, switch to fallback supplier | Exposure above single-counterparty cap |
| Weather closes primary port | Shift to pre-reserved alternate capacity, sell freed slots later | All capacity correlated and closed |
| Blackout or stale telemetry | Widen reservation bands, cut size, freeze irreversible trades | State cannot reconcile after blackout |
| Own vehicle fails | Crash diagnosis from archive, workhorse absorbs missions, flagship gate re-evaluated | Failure mode correlated across fleet |
| Cash below reserve floor | Trading book liquidates to minimum, wildcard pauses, orchestrator reallocates | Breach would force selling build assets |
| Match end approaching | Execute conversion schedule, stop long-payback commitments | Scoring interpretation changes |

### Keep moving forward, and counterparty and inventory controls

Trading funds and de-risks the build tracks; it never becomes the mission.
Every blocked path has a priced substitute in the ledger (alternate pad, buy
in orbit, rent lift, sell to a different export), so a block becomes a price
decision, not a stall. Make-versus-buy is recomputed at each wake-up: rent
while traffic is low, build and toll when fees paid exceed ownership cost.
Losses trigger reallocation, not doubling down.

Assume rivals run the same playbook. Lock critical supply via P2P contracts or
service listings, power subscriptions (`subscribe_power_grid`), or consortium
legs (`propose_consortium` / `claim_consortium_leg`), with fallback suppliers.
Keep reserve cash and spare capacity so we are never the forced seller.
Conceal margins, deadlines, and inventory stress. Verify
every inbound claim against ledger and simulator before acting; a rival's
urgent discount request is an attack until proven otherwise. Diversify
counterparties, ports, and components so no single defection stops the company.
