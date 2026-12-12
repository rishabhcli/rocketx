# 09 · Review of market-plan.md

The [market plan](market-plan.md) proposes a supporting desk for trades, service listings, and RFP bids. Treat custody and reliable export revenue as prerequisites for expanding the desk.

## What it gets right (keep)

- **Ground rule:** win through information, speed, pricing and reliability; no sabotage, spoofing, collusion or bug exploitation. Apply the simulator market constraints.
- **Mechanics are accurate against the spec:** the once-per-tick uniform-price clearing per (node, commodity), the 0.5% fee, custody, self-trade block, 1.07× Earth ask before `k` and the regional multiplier, the 0.50× scrap haircut, NEV 1.10×/0.05×, and the uneven cap growth numbers (zero-g 3.6×, metals 3.2×, energy/compute 1.4×) all match `physics §6`.
- **A deterministic pricer computes reservation prices; the model only chooses among approved actions.**
- **"Propellant already in orbit is worth ground price plus avoided launch cost."** This is the single most useful pricing idea in the doc. It sets the price of anything we deliver to an orbital hub.
- **The RFP bid floor accounts for the 10% bond and the 35%-of-ceiling floor.**
- **Capital discipline, the kill switch, after-the-fact trade scoring, and the anti-poach defense** (verify inbound claims; a rival's urgent discount request is an attack until proven otherwise). The defense section lines up with our prompt-injection posture in `04` §5.1.

## Issues to fix

### 1. Trading is not the engine; exports are

Per `02` §2, one healthy Earth-built compute cluster plausibly earns about $813–$1,190 **per tick** with one ground dish, and up to about $1,800 with two (calc `[E2]`). Trading edges in thin books, after 0.5% fees, are an order of magnitude smaller in a limited operating horizon. **Keep the trading book small and opportunistic until revenue assets are online.** Tighten the plan's limit from "20% of liquid cash" to **10% until the first revenue asset is earning**.

### 2. Most rival-reaction plays rely on data we can't see

Plays 1, 2 and 7 and the reaction table ("rival scrub or crash", "rival undercuts our tariff", launch cadence) assume the scout can watch rivals' launches, scrubs and crashes. Team tokens can't read the broadcast plane (`/v1/broadcast/*`, `/ws/broadcast` return **403**). Our stream carries only *our* company's packets. What we *can* observe about rivals:

| Observable | Source |
| --- | --- |
| NEV rank and score | `/v1/leaderboard` (rivals' rows redacted) |
| Resting orders and the 16-tick trade tape | `/v1/market/orderbook` |
| RFP bid counts (not amounts while open); settled results | `/v1/rfps` |
| Service listings and tariffs | `/v1/p2p/listings`, `public_utilities` |
| Public broadcasts | `/v1/comms` (16-tick window, so archive it) |
| Export market crowding | `/v1/market/macro` (Q_world vs Q_cap) |
| Weather at other ports | Not exposed per port beyond the catalog's `base_clear_weather_prob`; our home weather only |

**Fix:** rewrite the reaction table around these signals. For example, "listing price drops and NEV rank falls for counterparty X" means a possible distressed seller. Drop triggers that can't be detected. Watching the live broadcast stream for rival crashes and trading on that is a manual human edge and a gray area; don't automate it.

### 3. Custody gates almost every P2P play

The P2P book requires physical custody **at the node**. Until we own inventory at an orbital hub, we can't sell there, and buying there only makes sense if we have a use at that node. Early in the day the only feasible market moves are:

- **RFP bids** our launcher can satisfy.
- **Service listings**: `software_license` (no custody needed beyond the program), `launch_rideshare`, `set_earth_pad_tariff`.
- **Earth spot** buys for our own use.

### 4. Endgame advice needs a carve-out

"Convert to scored value early … selling into strength" is right for **stockpiles**, which are appraised conservatively, and for **non-exports**, which are scrapped at 0.50×. It's wrong for **healthy off-Earth infrastructure**, which counts at **1.10×**. Liquidating or neglecting it loses the markup or worse. **Endgame rule:** sell inventory, cancel orders, repay debt, and *keep infrastructure healthy and in place*.

### 5. Mechanics reference

Use the [simulator reference](../resources/official-portal-offline.md#white-box-physics) for the mechanics behind the trading assumptions.

## Smaller notes

- **Supply denial:** the plan rightly says not to bulk-buy before confirming whether our Earth buys move others' prices. The physics text ("path-independent impact on our own order size") strongly suggests they don't. It's a self-tax. Keep that play off unless the experiment in `02` §6 proves otherwise.
- **Information protection:** "stagger sizes, avoid predictable timing" is cheap to implement in the daemon (jitter order size ±10%, randomize the tick within a window). Keep it.
- **Consortium plays** (play 5, "take the leg nobody can fly"): good fit for our planned strength, reliable launch. **[Tier 2]** Hand them to the Deals pricer as a `deal` workflow (`13` §7.6) with the quarantine rules (`14` §4.3).
- **Insurance** isn't in the market plan. The pricer now carries the 17.8% breakeven rule from `02` §5 (`13` §9.1, `[E5]`).

## How the desk fits the swarm (phased)

| Phase | When | Plays enabled | Capital |
| --- | --- | --- | --- |
| **0 Observe** (Tier 1) | From first connection | Archive orderbook/macro/RFP/listings/comms every few ticks (`13` §3.4.2); feed digests to the Strategist; quarantine DMs | $0 |
| **1 Services** (Tier 2) | **Only if idle after core operations are stable** (demoted, below), after 2 clean flights | A 10-minute manual software-license listing at the floor price below, plus a truthful `send_comms`; rideshare, pad tariff and RFP bids within pricer bands only if still idle | Bonds only (10% of bid) |
| **2 Custody trading** | **Only if idle after core operations are stable**, and once we hold inventory at a hub | Reservation-priced P2P orders at that hub; sell surplus; buy for use | ≤ 10% of liquid cash, ≤ 5% per (node, commodity) |
| **3 Distress liquidity** | **Only if idle after core operations are stable**, and once revenue is online | Plays 1 and 6 using observable distress signals (issue 2) | ≤ 20% of liquid cash, as originally planned |

The agent roles map cleanly: the plan's **Scout** is our ingestor + world cache + Narrator digests; its **Pricer** and **Executor** live in the deterministic core (pricer + daemon); its **Trader** is the Tier 2 Deals pricer; its **Counterparty red team** is the Reviewer agent plus the policy engine (R3, R14) and canaries C3–C4. The desk itself is the infrastructure Tier 2 brief (`10` §10, T2-g). The desk writes only batches (`post_market_order`); `fills` (ingest) and `orders` (world) stay with their owners (`13` §3.5).

### Rollout and limits (`15` §8)

Keep the trading desk behind core revenue and qualification work. Enable listings, rideshare, and RFPs only when capacity and verified custody allow.
- **Licensing price floor: ≥ $100k–200k per license** (`software_license` or `blueprint_license`), or sell only to teams outside the top ~5 by NEV. Everyone flies the same starter, so a licensee that reaches orbit sooner adds compute supply and pushes down the price our clusters earn: one extra licensee cluster costs us $6.7/tick with one of our clusters, $13.1 with two and $25.3 with four. That is **$24k–$91k per hour** of their acceleration, or $47k–$177k over 7,000 ticks if they would never have flown otherwise. `[CONFIRM]` whether a licensee can read or re-license the source.
- **`allow_all_transfers` stays false.** `set_trusted_peers` (portal action table) authorizes direct physical transfers; we never set `allow_all_transfers: true`, and `trusted_companies` stays empty unless a human adds a named counterparty for a signed deal. R3 blocks any transfer to a company outside the allowlist, so a hostile DM can't move our assets (canary C4).
