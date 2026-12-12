# Space Race: sim and API quick reference

The simulator hosts the world and physics. The ground segment supplies the ground service, event history, decision logic, and onboard controllers. The docs describe no built-in autopilot or trajectory solver.

## Starting position

| Item | Published baseline |
| --- | --- |
| Clock | 1 tick per second at 1×; each tick represents 8.64 simulated hours. |
| Match length | Generic spec: 10,080 ticks (about 10 sim years, 2h 48m at 1×). Check the actual `/v1/health` for the configured horizon. |
| Cash and credit | $4M cash, $1M Venture Credit line, rising to $2.5M after first Earth orbit. Debt reduces NEV. |
| Home port | One pad and 150 Mbps dish, assigned from 50 Earth spaceports. Get its weather and launch azimuth limits from `whoami`. |
| Starter vehicle | Dry `asm_starter_lifter_1`, blueprint `bp_starter_lifter_mk1`, 13.5 t LEO class, empty flight VM. Stage 1 is methalox; stage 2 is hydrolox. |
| First-orbit fuel | Quickstart buys 415 t LOX, 91 t LCH4 and 16 t LH2. Its refuel action loads 414.1, 90.2 and 15.8 t respectively. RP-1 is not the starter's fuel. |
| Retention | Last 16 ticks only, about 16 real seconds at 1×. Log packets yourself from the first connection. |

## Calls worth bookmarking

| What | Endpoint or path |
| --- | --- |
| Check server and match | `GET /v1/health`, `GET /v1/event` |
| Team identity, cash, launch corridor | `GET /v1/company/whoami` |
| Catalog and ephemeris | `GET /v1/catalog` |
| Types and tool schemas | `GET /v1/openapi.json`, `GET /v1/schema`, `POST /mcp` for interactive inspection |
| Mint a single-use 60 s ticket | `POST /v1/company/ws-ticket` using the team bearer token |
| Live stream | `WS /ws/company/stream?ticket=<ticket>&after_seq=<cursor>` |
| Recover missed packets | `GET /v1/company/stream?after_seq=<cursor>&limit=1000` |
| Cold state | `GET /v1/company/telemetry` (default compact) or full `GET /v1/company/state` if needed; snapshots don't restore lost event history. |
| Actuate | `POST /v1/company/actions` (1 to 64 typed actions in a batch, strict fields, deterministic `idempotency_key`) |
| Test stands | `POST /v1/company/test-stand/flight` is $2,000/run; `POST /v1/company/test-stand/autonomy` is $750/run, in sim dollars. |
| Economy | `GET /v1/market/macro`, `GET /v1/market/orderbook`, `GET /v1/rfps`, `GET /v1/p2p/listings`, `GET /v1/leaderboard` |

## Don't lose the stream

- On first boot connect with `after_seq=0`. Atomically persist packets and cursor keyed by `(stream_epoch, seq)` in SQLite WAL or PostgreSQL.
- Inspect `hello` for epoch and cursor changes. If the epoch changes or the live cursor is lower than the stored cursor, log the reset, do one cold state resync and replay from zero.
- For `stream_lagged` or a reconnect, use the HTTP cursor feed promptly, page until `has_more` is false, and deduplicate. If retention has already evicted a gap, log it; a cold snapshot won't bring back traces.
- Reconnect with a **new** single-use ticket and the last persisted sequence. The official guide uses capped backoff. Use state snapshots sparingly; excess calls can cost sim money.
- An HTTP 200 on an action means **queued**. Wait for `action_receipt` to confirm the outcome. For off-Earth targets `command_queued` may arrive first while a high-gain pass is pending. Avoid blind retries on registration or paid test stands.
- Persist `flight_playback`, `action_receipt`, `telemetry_pulse`, `event`, `order_fill`, `recon_geoscan` and `assay_discovery` when they arrive. Some traces and scans only downlink at a high-gain pass.

## First orbit

1. Load the official specs and `[min_azimuth_deg, max_azimuth_deg]` for your port. Check weather before submitting a launch.
2. Lint the onboard `step(telem, mem)` controller and run local 0.5 s RK4 dispersion tests. The sim demands explicit pitch, staging, and second-engine cutoff (SECO). Use a flight HITL run as a final check after local tests pass.
3. Use the [official Quickstart step 5](https://mntnview-hack.durableintel.com/quickstart) for the fuel and refuel actions. Upload and bind your tested ascent program, choose a valid azimuth, then submit `launch_transit` to `leo_return` as shown in the quickstart. Its example azimuth is a placeholder for your port, not a universal value.
4. Confirm receipts and downlinked flight playback before booking the mission as a success. For orbital transfers calculate explicit `tof_hours` from catalog ephemerides; the server doesn't solve Lambert for you.

The Python-subset VM allows `import math` and bounded state, with no I/O or external imports. Use `== None` where you would use `is None` in normal Python. Flight entry point is `step(telem, mem)` at the 0.5 s integrator step. Off-Earth industrial installations need `step_site(telem, mem)` at each sim tick. Check the VM spec for the budgets, telemetry keys, actuators and latching behavior.

## NEV and the market

NEV adds liquid cash, escrow, off-Earth infrastructure, fleets, kits, recovered boosters, secondary pads and hub stockpiles, then subtracts debt. Active infrastructure is appraised at 1.10×; wrecks at or below 5% health are appraised at 0.05×. Recovering a matching booster can reduce the **Stage 1 share** of a replacement build by 62%.

Earth export prices fall with world supply. Base prices: $480/MWh beamed energy, $620/PFLOP-tick orbital compute, $175,000/t zero-g manufacturing (ZBLAN index), and $105,000/t rare metals (PGM index). Check live demand and delivery costs before picking a lane. The P2P market needs physical custody at the node and charges 0.5% on clearing. A bid or listing is only a plan until a fill, credited export, or paid contract shows up.

Read the [wire protocol](https://mntnview-hack.durableintel.com/docs/protocol) first for API behavior, then the [action reference](https://mntnview-hack.durableintel.com/docs/actions), [white-box physics](https://mntnview-hack.durableintel.com/docs/physics), and [flight VM/HITL](https://mntnview-hack.durableintel.com/docs/flight-vm). All are in the [offline technical reference](official-portal-offline.md).
