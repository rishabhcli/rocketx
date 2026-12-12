# Space Race offline technical reference

[Resource index](08-resource-index.md). Technical excerpts and examples from the Space Race documentation. Each section links to its source.

- [Simulation](#simulation)
- [First Orbit Quickstart](#first-orbit-quickstart)
- [Docs and API](#docs-and-api)
- [Architecture skill](#architecture-skill)
- [Wire protocol and streaming](#wire-protocol-and-streaming)
- [48 actions and markets](#48-actions-and-markets)
- [White-box physics](#white-box-physics)
- [Flight VM and HITL](#flight-vm-and-hitl)
- [Cookbook index](#cookbook-index)
- [WebSocket ingestor and SQLite](#websocket-ingestor-and-sqlite)
- [Astrodynamics workbench](#astrodynamics-workbench)
- [Local RK4 and HITL pipeline](#local-rk4-and-hitl-pipeline)
- [Hybrid swarm architecture](#hybrid-swarm-architecture)
- [Site autonomy and fault recovery](#site-autonomy-and-fault-recovery)
- [Azure deployment runbook](#azure-deployment-runbook)

## Simulation

Online: <https://mntnview-hack.durableintel.com/sim>

THE SIMULATION
How Space Race works.

Space Race runs a shared physics simulation. Each ground segment operates one company through the simulator API.

First Orbit Quickstart
→
White-Box Physics Spec
HOW A MATCH RUNS
Each simulated match advances according to the server tick rate.

The match server moves forward one tick every second, or 8.64 simulated hours. As the simulation advances, planets line up for real launch windows, lunar sites cycle through 14-day nights, and market prices move as teams bring new supply online.

Instead of piloting rockets by hand, your backend holds open a WebSocket feed, saves telemetry to your own database, and sends JSON action batches over REST.

CLOCK RATE
1 tick per real second (8.64 simulated hours at 1.0x)
STARTING CASH
$4,000,000 plus a $1.0M credit line ($2.5M after first orbit)
HOME PAD
1 launch pad and a 150 Mbps dish at one of 50 real-world Earth spaceports
STARTER CRAFT
Dry Starter Lifter Mk-I on the pad with an empty onboard VM
SERVER MEMORY
Last 16 ticks retained in RAM; teams persist their own match logs
CONTROL PLANE
Live WebSocket stream plus POST /v1/company/actions
Six target Earth orbits between 400 km LEO and 35,786 km GEO, plus the Moon and Earth-Moon Lagrange halos.
J2000 solar system view out past Mars to Ceres, 16 Psyche, 4 Vesta, and Jupiter, including a live bolide impact on Ceres.

---

## First Orbit Quickstart

Online: <https://mntnview-hack.durableintel.com/quickstart>

TUTORIAL · QUICKSTART
First orbit in five steps.

Register your company, connect Claude Code over MCP, test an ascent script locally, and put your starter rocket in LEO.

Register Your Team
→
MCP Setup
BEFORE YOU START
Obtain the simulator API base URL and company token or enrollment passcode.
curl, jq, and Python 3.11+ installed on your machine
Claude Code CLI (claude), if using the hosted MCP integration
STEP 01
Register your team on the API

If enrollment is required, call POST /v1/register once and store the returned sr-... bearer token in a secret store.

If a preallocated sr-... company token is available, skip POST /v1/register, paste your token into the workbench, and check it with GET /v1/company/whoami.
BASH · 1. REGISTER YOUR COMPANY WITH THE ENROLLMENT PASSCODE
Copy
export SPACERACE_API_URL="https://<SIMULATOR_API_HOST>"

curl -fsSL -X POST -H "Content-Type: application/json" \
  -d '{
    "name": "Orbital Foundry",
    "email": "lead@team.dev",
    "members": ["Alice", "Bob", "Carol"],
    "passcode": "<EVENT_PASSCODE_FROM_DISCORD>"
  }' "$SPACERACE_API_URL/v1/register" | jq .
EXPECTED OUTPUT · POST /V1/REGISTER (SAVE THE SR-... TOKEN)
Copy
{
  "company_id": "co_49",
  "name": "Orbital Foundry",
  "members": ["Alice", "Bob", "Carol"],
  "token": "sr-a84f91c2...",
  "home_spaceport_id": "earth_cape_canaveral",
  "starting_cash": 4000000.0
}
TEAM CREDENTIAL WORKBENCH
STORED IN THIS BROWSER ONLY
Download .mcp.json ↓
BASH · 2. VERIFY YOUR TOKEN, CASH, AND SPACEPORT AZIMUTH CORRIDOR ($0)
Copy
curl -fsSL -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" \
  "$SPACERACE_API_URL/v1/company/whoami" | jq '{company_id, cash_usd, home_spaceport_id, home_spaceport, stream_latest_seq}'
EXPECTED OUTPUT · GET /V1/COMPANY/WHOAMI
Copy
{
  "company_id": "co_01",
  "cash_usd": 4000000.0,
  "home_spaceport_id": "earth_cape_canaveral",
  "home_spaceport": { "lat_deg": 28.57, "min_azimuth_deg": 35.0, "max_azimuth_deg": 120.0, "weather": "clear" },
  "stream_latest_seq": 12
}
STEP 02
Connect Space Race MCP to Claude Code

Attach Space Race HTTP MCP to Claude Code (or drop your downloaded .mcp.json into your gitignored repo root with the match URL filled in), check the connection, and download the offline docs into ./simulator-specs/.

Use hosted /mcp during development to read specs, inspect /v1/catalog, and run spot checks. Run continuous 1 s tick loops and WebSocket ingestion from your own ground service. See all 14 MCP tools.
BASH · 1. REGISTER HOSTED HTTP MCP IN CLAUDE CODE
Copy
claude mcp add --transport http spacerace "$SPACERACE_API_URL/mcp" \
  --header "Authorization: Bearer sr-YOUR-TEAM-TOKEN"
BASH · 2. VERIFY THE MCP CONNECTION
Copy
claude mcp list
EXPECTED OUTPUT · CLAUDE MCP LIST
Copy
spacerace: https://<MATCH_SERVER>/mcp (HTTP) - Connected
BASH · 3. DOWNLOAD ALL FIVE ICDS, OPENAPI.JSON, AND SCHEMA.JSON LOCALLY
Copy
export SPACERACE_API_URL="https://<SIMULATOR_API_HOST>"
export SPACERACE_API_TOKEN="sr-YOUR-TEAM-TOKEN"
curl -fsSL "$SPACERACE_API_URL/sdk/quickstart.sh" | sh
BASH · 4. USE MCP TOOLS AND THE ARCHITECTURE PROMPT IN CLAUDE CODE
Copy
# Inside Claude Code, use Space Race MCP for specs, live state checks, and planning:
# 1. Start the architecture prompt for your stack:
/mcp__spacerace__architect_ground_segment language=python storage=sqlite

# 2. Or ask Claude Code to call read_docs / get_catalog / get_company_whoami directly:
claude "Use the spacerace MCP tools get_company_whoami and get_catalog to inspect our home spaceport azimuth corridor, then call read_docs with doc='protocol' to verify the WebSocket cursor contract."
Which MCP tools to use during development (quick map)
STEP 03
Check your starting hardware

Each company starts on Earth with $4,000,000, one pad with a 150 Mbps dish, and a dry Starter Lifter Mk-I (asm_starter_lifter_1). Stage 1 burns methalox and Stage 2 burns hydrolox.

STARTING CASH
$4,000,000

Includes a $1.0M Venture Credit line ($2.5M after first Earth orbit).

STARTER ROCKET
asm_starter_lifter_1

Blueprint bp_starter_lifter_mk1 (13.5 t LEO class) with dry tanks and an empty VM.

HOME SPACEPORT
1 Pad + 150 Mbps Dish

Assigned from 50 global spaceports; check details with GET /v1/company/whoami.

FULL FUEL ORDER
415t LOX · 91t LCH4 · 16t LH2

Stage 1 burns methalox (410 t) and Stage 2 burns hydrolox (110 t). Buying RP-1 will not fuel this rocket.

Inspect Starter Lifter Mk-I stage breakdown and fairing limits
STEP 04
Build your ingestor and local RK4 sim

Point Claude Code at ./simulator-specs/ to write your persistent stream ingestor first and a local 0.5 s RK4 ascent simulator second.

Run your VM linter locally before paying for the HITL stand: python3 tools/lint_vm.py flight_sw/ascent_v1.py step should print OK.
BASH · GENERATE WEBSOCKET INGESTOR + SQLITE WAL
Copy
claude "Read ./simulator-specs/PROTOCOL_ICD.md. Build a Python WebSocket ingestor that mints 60s tickets from POST /v1/company/ws-ticket, stores all nine CompanyStreamPacket kinds in SQLite WAL keyed by (stream_epoch, seq), handles hello epoch resets and stream_lagged HTTP backfills, and exposes a query module."
BASH · GENERATE LOCAL 0.5 S RK4 SIMULATOR + VIS-VIVA SECO FLIGHT CODE
Copy
claude "Read ./simulator-specs/PHYSICS_SPEC.md and ./simulator-specs/FLIGHT_VM_SPEC.md. Build a local 0.5 s polar RK4 ascent simulator for bp_starter_lifter_mk1 (410t methalox S1 + 110t hydrolox S2, 54 kPa max Q), write a Python-subset step(telem, mem) ascent controller with explicit vis-viva SECO, and verify 100% pass across 50 dispersion seeds locally before calling the HITL stand."
STEP 05
Fuel up and launch to LEO

Once your ascent script passes local dispersion sweeps and a $2,000 HITL run on POST /v1/company/test-stand/flight, buy propellant, refuel, upload and bind your program, and launch inside your spaceport corridor.

HTTP 200 confirms the batch entered the queue. Execution outcome arrives in action_receipt on WS /ws/company/stream, followed by the 0.5 s trace in flight_playback.
BASH · BUY EXACT METHALOX + HYDROLOX LOAD AND REFUEL
Copy
curl -fsSL -X POST -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" -H "Content-Type: application/json" \
  -d '{
    "idempotency_key": "boot-01-fuel-starter",
    "actions": [
      {"kind": "spot_trade", "node_id": "earth", "commodity": "lox",  "delta_tonnes": 415.0},
      {"kind": "spot_trade", "node_id": "earth", "commodity": "lch4", "delta_tonnes": 91.0},
      {"kind": "spot_trade", "node_id": "earth", "commodity": "lh2",  "delta_tonnes": 16.0},
      {"kind": "refuel_assembly", "assembly_id": "asm_starter_lifter_1", "lox_tonnes": 414.1, "lch4_tonnes": 90.2, "lh2_tonnes": 15.8}
    ]
  }' "$SPACERACE_API_URL/v1/company/actions" | jq .
BASH · UPLOAD, BIND, AND LAUNCH TO LEO_RETURN
Copy
# Replace launch_azimuth_deg with a valid angle inside your home_spaceport [min_azimuth_deg, max_azimuth_deg]
curl -fsSL -X POST -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" -H "Content-Type: application/json" \
  -d '{
    "idempotency_key": "boot-02-launch-leo",
    "actions": [
      {"kind": "upload_flight_software", "name": "ascent_v1", "phase": "ascent", "source": "<YOUR_TESTED_STEP_SOURCE>"},
      {"kind": "bind_flight_software", "assembly_id": "asm_starter_lifter_1", "phase": "ascent", "program_id": "ascent_v1"},
      {"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1", "destination_node": "leo_return", "launch_azimuth_deg": 45.0}
    ]
  }' "$SPACERACE_API_URL/v1/company/actions" | jq .
EXPECTED OUTPUT · HTTP 200 QUEUED CONFIRMATION
Copy
{
  "ok": true,
  "company_id": "co_01",
  "queued": 3,
  "deduplicated": false
}
HOW-TO GUIDES
Ground-Segment Cookbooks →

Deploy the 16-tick ingestor on Azure, solve Lambert windows, and write off-Earth FDIR.

REFERENCE
Docs, Endpoints & SDKs →

Inspect all 22 endpoints, 48 actions, downloadable SDK clients, and failure modes.

TEAM LOGISTICS
Partner Resources →

Check your $1,200 partner credits, day-of check-in steps, and optional 4-track team split.

---

## Docs and API

Online: <https://mntnview-hack.durableintel.com/docs>

REFERENCE · API & WIRE PROTOCOL
Docs & Wire Protocol.

Generated from the Markdown ICDs shipped with the Space Race server. Expand any endpoint for curl, Python, and TypeScript examples, or filter the 48 actions below.

TUTORIAL
First Orbit Quickstart →
Five steps from API setup and MCP to LEO.
HOW-TO GUIDES
Six Reference Builds →
Ingestor, astrodynamics, RK4 twin, FDIR, swarm, and Azure.
EXPLANATION
How the Sim Works →
Clock rate, physics, player markets, and server limits.
REFERENCE
Specs, API & Actions ↓
Five ICDs, 22 endpoints, 48 actions, MCP, and SDKs below.
MODULAR INTERFACE CONTROL DOCUMENTS (5)
ALSO READABLE THROUGH MCP READ_DOCS
SKILL.MD
/SKILL.MD
Ground-Segment Architecture Skill

Server boundary rules, five required subsystems, $4M starting state, and recommended workflow.

PROTOCOL_ICD.MD
/DOCS/PROTOCOL
Wire Protocol, Streaming & Error ICD

Authentication, WebSocket reconnect state machine, all nine packet schemas, DSN metering, and HTTP status codes.

ACTIONS_REF.MD
/DOCS/ACTIONS
Complete 48-Action & Market Reference

Exact POST /v1/company/actions schemas, 27 modules, 18 commodities, StageSpec, P2pTerms, tariffs, and caps.

PHYSICS_SPEC.MD
/DOCS/PHYSICS
White-Box First-Principles Physics Spec

J2000 propagation, patched-conic Lambert, 50 spaceports, 0.5 s polar RK4, thermodynamics, Carnot cryo, Friis links, and NEV.

FLIGHT_VM_SPEC.MD
/DOCS/FLIGHT-VM
Onboard Python-Subset VM & HITL Stands

Deterministic VM grammar, raw step() and step_site() keys, and HITL qualification stand rules.

HTTP, WEBSOCKET & MCP ENDPOINTS (22)
USE THE SIMULATOR API BASE URL
All
Streaming & Telemetry
Actions & Qualification
Discovery & Public
MCP & Docs
curl
Python
TypeScript
Expand all
GET
/v1/company/whoami
BEARER SR-... · $0 (WAIT-FREE)
Returns company_id, cash_usd, NEV, retention_window_ticks (16), home_spaceport with live weather, and stream_latest_seq.
REQUEST · CURL
Copy
curl -fsSL -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" \
  "https://<MATCH_SERVER>/v1/company/whoami" | jq .
EXPECTED RESPONSE · JSON
Copy
{
  "company_id": "co_01",
  "name": "Orbital Foundry",
  "tick": 142,
  "cash_usd": 4000000.0,
  "net_economic_value": 4000000.0,
  "retention_window_ticks": 16,
  "home_spaceport_id": "earth_cape_canaveral",
  "home_spaceport": { "id": "earth_cape_canaveral", "lat_deg": 28.57, "min_azimuth_deg": 35.0, "max_azimuth_deg": 120.0, "weather": "clear" },
  "stream_latest_seq": 318
}
POST
/v1/company/ws-ticket
BEARER SR-... · $0
Mints a 60-second single-use ticket (wst-...) for upgrading WS /ws/company/stream without putting your bearer token in query strings.
WS
/ws/company/stream?ticket=wst-...&after_seq=N
SINGLE-USE TICKET · $0 (PRIMARY STREAM)
Primary live company stream (max 32 sockets per team). Sends a hello cursor frame, replays retained packets from the 16-tick buffer, then pushes all nine packet kinds.
GET
/v1/company/stream?after_seq=N&limit=200
BEARER SR-... · $0
Monotonic HTTP cursor gap recovery (limit 1 to 1000) over the 16-tick buffer. Returns stream_epoch, min_available_seq, latest_seq, has_more, and packets.
GET
/v1/company/events?since_tick=N
BEARER SR-... · $0
16-tick clamped HTTP catch-up feed of recent company alerts, messages, action receipts, and pass-windowed flights and scans.
GET
/v1/company/telemetry
BEARER SR-... · 2 COMPACT / 16T · 1 FULL / 32T
Cold-recovery pass-windowed state snapshot (?compact=1 default; ?compact=0 for full). Ephemeral scans, flights, receipts, and DMs are omitted.
GET
/v1/company/state
BEARER SR-... · 1 FULL / 32T ($2.5K TO $25K OVERAGE)
Full cold-recovery company snapshot (alias for /v1/company/telemetry?compact=0). Call once at bootstrap or after a gap exceeding 16 ticks.
POST
/v1/company/actions
BEARER SR-... · $0 (MAX 64/BATCH & 64/TICK)
Queues 1 to 64 schema-checked actions (strict deny_unknown_fields) for the next tick boundary. Include idempotency_key and confirm execution in action_receipt.
POST
/v1/company/test-stand/flight
BEARER SR-... · $2,000 / COMPLETED RUN
Stateless 0.5 s RK4 HITL Flight Stand (2 concurrent, 16 runs per 10 ticks). Compile, unknown program, or azimuth corridor errors return HTTP 400 at $0.
POST
/v1/company/test-stand/autonomy
BEARER SR-... · $750 / COMPLETED RUN
Stateless step_site(telem, mem) HITL Autonomy Stand across seven hazard scenarios (lunar_night, cme_storm, cryo_boiloff, silica_glaze, high_heat, kessler_debris, orbital_conjunction; 1 to 72 ticks).
GET
/v1/health
PUBLIC · $0 (WAIT-FREE)
Live server status: world_id, current tick, default_match_ticks, tick_ms, paused flag, registration_locked, and enrolled company count.
GET
/v1/event
PUBLIC · $0
Match metadata: starting_cash ($4M), sim_hours_per_tick (8.64 h), retention_window_ticks (16), registration_mode, and site_password_enabled.
POST
/v1/register
PUBLIC / EVENT PASSCODE · $0
Registers a company (up to 5 members) with the enrollment passcode and returns your bearer sr-... token and assigned home_spaceport_id.
GET
/v1/catalog
PUBLIC · $0 (CACHE ONCE)
Static solar system catalog: 50 earth_spaceports (lat/lon, azimuth corridors, cost multipliers), J2000 orbital_elements, 27 modules, recipes, and Earth spot prices.
GET
/v1/market/macro
PUBLIC · $0 (WAIT-FREE)
Earth export demand curves (beamed_energy, orbital_compute, zero_g_manufacturing, rare_metals) and batch clearing parameters.
GET
/v1/market/orderbook
PUBLIC · $0
Resting P2P limit orders (?node_id=&commodity=), 16-tick recent_trades tape, and macro_economy.
GET
/v1/rfps
OPTIONAL BEARER · $0
Open and settled sealed-bid procurement RFPs, active consortiums, and public_utilities (Bearer reveals caller my_bid while rival bids remain sealed).
GET
/v1/p2p/listings
OPTIONAL BEARER · $0
Commercial service listings (haulage, power_supply, refining, survey_intel, commodity_supply, launch_rideshare, depot_fuel, software_license).
GET
/v1/p2p/contracts
BEARER SR-... · $0
Caller proposed, active, completed, and defaulted bilateral P2P contracts.
GET
/v1/comms
PUBLIC · $0
16-tick public inter-company broadcast channel (?since_tick=N) for tariff notices and consortium proposals.
GET
/v1/leaderboard
OPTIONAL BEARER · $0
Live NEV rankings; passing Bearer unredacts your own company cash, credit debt, and macro revenue breakdown.
POST
/mcp
BEARER SR-... · $0 (DEV & INSPECTION)
Streamable HTTP MCP server for Claude Code exposing seven modular ICD resources, read_docs, architect_ground_segment, and 14 inspection tools.

---

## Architecture skill

Online: <https://mntnview-hack.durableintel.com/docs/skill>

← ALL DOCS
SKILL.MD
MATCH PATH: /SKILL.MD
Ground-Segment Architecture Skill

Server boundary rules, five required subsystems, $4M starting state, and recommended workflow.

1. DOCUMENTATION INDEX (INTERFACE CONTROL DOCUMENTS)
2. WHY TEAM-OWNED INFRASTRUCTURE IS MECHANICALLY REQUIRED
3. RECOMMENDED GROUND-SEGMENT ARCHITECTURE (5 SUBSYSTEMS TO BUILD)
4. STARTUP BASELINE & COMPETITION CADENCE

ANTI-AUTOPILOT CONTRACT (READ FIRST)

Space Race is a shared, deterministic, 1.0× real-scale solar system simulation (https://<MATCH_SERVER>). We own the simulation engine and raw wire protocol. Your team owns and operates every piece of company infrastructure.

Do NOT play Space Race via an interactive chat or tool-call loop.
Hosted /mcp is a development, inspection, and protocol-integration tool — NOT a live flight-operations runtime.
Your job (whether human engineer or coding agent assisting the team) is to architect, build, test, and run a standalone, persistent Ground Segment codebase against the REST + WebSocket API.
1. Documentation Index (Interface Control Documents)

This skill is the high-level architecture brief. Every wire schema, action contract, physical law, and onboard VM rule is documented in dedicated modular ICDs served live by the simulation server (and exposed as MCP resources):

DOCUMENT	LIVE HTTP ENDPOINT	MCP RESOURCE URI	PURPOSE
Builder's Skill (this file)	GET /SKILL.md (aliases /skill.md, /llms.txt)	spacerace://docs/skill	Architecture mandate, required Ground-Segment subsystems, and workflow
Wire Protocol & Streaming ICD	GET /docs/protocol	spacerace://docs/protocol	Auth, site gate, two-plane isolation, WS reconnect state machine, exact JSON schemas for every CompanyStreamPacket kind, rate limits, DSN metering, and error codes
48-Action & Market Reference	GET /docs/actions	spacerace://docs/actions	Complete request/receipt contracts for all 48 actions, vehicle specs, P2pTerms, tariffs, consortiums, explicit tof_hours / launch_azimuth_deg, and per-company caps
White-Box Physics Specification	GET /docs/physics	spacerace://docs/physics	J2000 Keplerian propagation, 3D patched-conic Lambert, 50 spaceports & weather, 0.5 s polar RK4 flight equations, thermodynamics, Carnot ZBO, 3-tier Friis comms, macro demand, and NEV scoring
Onboard VM & HITL Stand Spec	GET /docs/flight-vm	spacerace://docs/flight-vm	Deterministic Python-subset grammar, budgets, latching rules, raw step/step_site sensor & actuator keys, HITL test-stand schemas, and refund policy
OpenAPI 3.1 Specification	GET /v1/openapi.json	spacerace://schema/openapi	Machine-readable OpenAPI 3.1 spec for typed client generation in Python, TypeScript, Rust, Go, etc.
Full Action & Physics JSON Schema	GET /v1/schema (alias /v1/docs)	spacerace://schema/actions	Consolidated JSON schema of all 48 actions, enums, types, and VM contracts

Offline Docs Sync: Pull the complete ICD bundle + openapi.json + .mcp.json into ./simulator-specs/ with:

BASH
Copy
curl -fsSL "https://<MATCH_SERVER>/sdk/quickstart.sh?token=<YOUR_TEAM_TOKEN>" \
  | SPACERACE_API_TOKEN="<YOUR_TEAM_TOKEN>" sh
2. Why Team-Owned Infrastructure Is Mechanically Required

The simulation engine enforces hard physical and protocol boundaries so that teams without real software infrastructure cannot operate effectively:

16-Tick Ephemeral Stream Buffer (COMPANY_HISTORY_WINDOW_TICKS = 16):
action_receipt, command_queued, event, dm_received, order_fill, recon_geoscan, assay_discovery, flight_playback, and per-tick telemetry_pulse frames live only in the rolling 16-tick stream (WS /ws/company/stream and GET /v1/company/stream).
GET /v1/company/telemetry and GET /v1/company/state do not return geo_scans, recent_flights, recent_action_results, private_events, or dm_inbox — and full snapshots are strictly metered as cold-recovery resyncs (1 free full pull per 32 ticks, steep DSN tariff thereafter).
Consequence: Without a persistent WebSocket ingestor writing into your own database, your orbital mineral maps, flight telemetry traces, action receipts, and market history evaporate after 16 ticks.
Zero Server-Side Trajectory or Azimuth Solvers:
Every Earth surface launch (launch_transit from earth_*) requires explicit launch_azimuth_deg within the spaceport's range-safety corridor.
Every orbital or inter-body transfer (launch_transit between orbital/body nodes) requires explicit tof_hours. The server validates and executes your chosen transfer time via 3D patched-conic Lambert physics; it will not search windows or optimize TOF for you.
Consequence: Your team must build its own J2000 Keplerian ephemeris propagator and Lambert/porkchop transfer planner from /v1/catalog orbital elements.
Zero Flight Autopilots & Raw Onboard Sensors:
Every launch vehicle, reusable booster, lander, reentry capsule, docking chaser, and off-Earth industrial asset starts with a blank Python-subset onboard computer (step(telem, mem) / step_site(telem, mem)).
No auto-SECO: Ascent only succeeds when your flight software explicitly commands throttle = 0.0 inside a valid orbit.
No default retrograde pitch: Omitting pitch_deg on booster_landing or powered_descent holds neutral radial attitude (+90 deg), not retrograde.
Raw kinematic & propulsion sensors: telem does not pre-compute apoapsis_m, periapsis_m, stopping_dist_m, twr_local, max_accel_ms2, target_orb_vel_ms, or mars_retro_required. Your flight computer derives orbital elements (vis-viva), braking curves, and attitude commands onboard.
Metered HITL Qualification Stands: Flight qualification costs $2,000/run and site autonomy qualification costs $750/run (max 2 concurrent, 16 runs / 10 ticks).
Consequence: Building a local white-box RK4/thermal surrogate in your own repo saves hundreds of thousands of dollars in test-stand fees and lets you run Monte Carlo dispersion sweeps locally before paying for final HITL sign-off.
Real-Time Operational Tempo & 3-Tier Comms Constraints:
The shared world advances continuously (8.64 simulated hours per tick, typically 1.0 s wall-clock per tick across ~10 simulated years).
18 advecting synoptic storm fronts modulate 50 rotating Earth spaceports (clear | caution | scrub), ground-station dishes sweep +-118 deg pass cones (high_gain_pass | low_rate_beacon | occluded_blackout), batch P2P orderbooks clear every tick, and sealed-bid RFPs close on hard tick deadlines.
Consequence: Interactive human/LLM loops cannot react reliably at 1 tick/s across dozens of assemblies, pass windows, and markets. You need a deterministic fast-loop control daemon paired with a slower strategic/engineering loop.
3. Recommended Ground-Segment Architecture (5 Subsystems to Build)

Use any language and storage stack you prefer (Python, TypeScript, Rust, Go; SQLite, PostgreSQL, TimescaleDB, DuckDB). Structure your repository around five clean subsystems:

TEXT
Copy
  https://<MATCH_SERVER>  (Shared Authoritative Sim API + WSS)
       │                                                       ▲
       │ WSS /ws/company/stream (16-tick ring)                 │ POST /v1/company/actions
       │ GET /v1/catalog, /v1/market/*, /v1/rfps               │ POST /v1/company/test-stand/*
       ▼                                                       │
  ┌────────────────────────────────────────────────────────────────────────────┐
  │                        YOUR GROUND SEGMENT STACK                           │
  │                                                                            │
  │  1. Stream Ingestor & Persistent DB                                        │
  │     • Mints ws-ticket, tracks (stream_epoch, last_seq), backfills gaps     │
  │     • Persists packets, geo_scans, flight traces, receipts, market ticks   │
  │                                                                            │
  │  2. Astrodynamics & Local Physics Workbench                                │
  │     • J2000 Kepler propagator + Lambert / porkchop TOF & azimuth solver    │
  │     • Local 0.5 s RK4 + thermal/ZBO twin built from /docs/physics          │
  │                                                                            │
  │  3. Onboard Software Pipeline (GNC + FDIR)                                 │
  │     • Versioned step(telem, mem) & step_site(telem, mem) sources           │
  │     • Local dispersion tests -> metered HITL sign-off -> upload & bind     │
  │                                                                            │
  │  4. Deterministic Fast-Loop Control Plane (1 s cadence)                    │
  │     • Reads your DB, schedules weather/pass windows, refuels, dispatches,  │
  │       manages orderbook quotes & alerts with deterministic idempotency     │
  │                                                                            │
  │  5. Strategic / Multi-Agent Layer (Optional, Team-Owned)                   │
  │     • Queries YOUR database & solvers (optionally via your own internal    │
  │       MCP server) to design vehicles, bid RFPs, negotiate P2P contracts,   │
  │       and adjust control-plane policies                                    │
  └────────────────────────────────────────────────────────────────────────────┘
Subsystem Checklist
Client & Stream Ingestor (/docs/protocol, /v1/openapi.json):
Generate or write a typed HTTP/1.1 + WebSocket client with Authorization: Bearer <YOUR_TEAM_TOKEN> and Accept-Encoding: gzip.
Mint single-use tickets via POST /v1/company/ws-ticket, connect WS /ws/company/stream?ticket=...&after_seq=N, handle hello, stream_lagged, stream_epoch resets, and HTTP cursor backfill via GET /v1/company/stream.
Persist every packet idempotently keyed by (stream_epoch, seq) in your local DB. Never rely on polling /v1/company/state.
Astrodynamics & Local Surrogate (/docs/physics, /v1/catalog):
Ingest /v1/catalog once at startup (50 Earth spaceports, J2000 orbital_elements, 27 modules, recipes, economy parameters).
Implement J2000 Kepler propagation, Earth azimuth/inclination calculation (cos(inc) = cos(lat) * sin(az)), and a 3D patched-conic Lambert solver to select optimal departure windows and explicit tof_hours.
Implement a local 0.5 s RK4 flight & step_site thermal/cryo simulator matching /docs/physics so you iterate for $0 locally before qualifying on the HITL stands.
Onboard Flight & Edge Software (/docs/flight-vm):
Version-control your ascent, booster_landing, powered_descent, atmospheric_reentry, orbital_docking, and step_site Python-subset controllers.
Enforce the Python-subset grammar rules (== None instead of is, no try/lambda/class, bounded ops/memory) and verify explicit SECO, explicit attitude pitch, and raw vis-viva/braking calculations.
Deterministic Fast-Loop Execution Daemon (/docs/actions):
React to telemetry_pulse, action_receipt, command_queued, order_fill, event, and home_weather on every tick.
Always pass deterministic idempotency_key values on POST /v1/company/actions and treat HTTP 200 as queued, confirming execution via the subsequent action_receipt packet.
Never auto-retry metered POST /v1/company/test-stand/* requests on ambiguous transport resets.
Strategic & Economic Layer:
Track global market prices (/v1/market/macro, /v1/market/orderbook), sealed-bid RFPs (/v1/rfps), P2P service listings (/v1/p2p/listings), and public utility tariffs in your own analytics store.
Build your own internal dashboards, alerts, or team-owned MCP/agent tools on top of your database so strategic agents operate on full historical context without burning DSN fees or hitting the 16-tick eviction wall.
4. Startup Baseline & Competition Cadence
Starting State: $4,000,000 cash, $1,000,000 base Venture Credit line (expands to $2,500,000 after reaching Earth orbit), 0.0 t propellant, 1 operational Earth launch pad + 150 Mbps ground dish at your assigned home_spaceport_id (1 of 50 global spaceports), and 1 dry Starter Lifter Mk-I (asm_starter_lifter_1, blueprint bp_starter_lifter_mk1) with empty tanks and zero bound software.
Zero Hosted Crutches: No hosted blackboard, no hosted trajectory solver, no hosted state history beyond 16 ticks, and no pre-written controllers.
Two-Plane Isolation: Broadcast endpoints (/v1/broadcast/*, /ws/broadcast, /v1/admin/*) return 403 Forbidden to team tokens (sr-...).
Using /mcp Correctly During Development: Connect Claude Code or another MCP client to https://<MATCH_SERVER>/mcp (Authorization: Bearer <YOUR_TEAM_TOKEN>) to read these ICD resources, inspect /v1/catalog, check whoami, and run targeted qualification or smoke checks while building your codebase — then hand live operations over to your own persistent Ground Segment services.

Read this spec first. It defines what the server runs and what your team builds.

OTHER ICD SPECS
Wire Protocol & Stream →
48 Actions & Markets →
White-Box Physics →
Onboard VM & HITL →

---

## Wire protocol and streaming

Online: <https://mntnview-hack.durableintel.com/docs/protocol>

← ALL DOCS
PROTOCOL_ICD.MD
MATCH PATH: /DOCS/PROTOCOL
Wire Protocol, Streaming & Error ICD

Authentication, WebSocket reconnect state machine, all nine packet schemas, DSN metering, and HTTP status codes.

1. AUTHENTICATION, SITE PASSWORD GATE & TWO-PLANE SECURITY
2. HTTP TRANSPORT, COMPRESSION, RETRIES & IDEMPOTENCY
3. COMPLETE ENDPOINT REFERENCE
4. WEBSOCKET STREAM LIFECYCLE & RECONNECT STATE MACHINE
5. EXACT COMPANYSTREAMPACKET SCHEMAS
6. HTTP STATUS & ERROR CATALOG
Base URL: https://<MATCH_SERVER>
WebSocket Origin: wss://<MATCH_SERVER> (or ws:// on local dev)
Machine-Readable Specs: GET /v1/openapi.json (OpenAPI 3.1) · GET /v1/schema (Full JSON Schema)
Ephemeral Server Retention Window: COMPANY_HISTORY_WINDOW_TICKS = 16
1. Authentication, Site Password Gate & Two-Plane Security
1.1 Company Plane Credentials
Authenticate all company requests with:
HTTP
Copy
Authorization: Bearer sr-<your-team-token>

(Alternative header X-API-Key: sr-... is also accepted; WebSocket upgrades prefer single-use tickets ?ticket=wst-... minted via POST /v1/company/ws-ticket.)

Optional telemetry attribution header: X-Spacerace-Source: custom | daemon | mcp.
1.2 Site Password Gate (site_password_enabled)

When a deployment enables a preview/tournament site password (GET /v1/gate/status or GET /v1/event reports site_password_enabled: true), only /v1/health, /metrics, and /v1/gate/* bypass the gate. All other routes — including public docs and catalogs (/SKILL.md, /docs/*, /v1/openapi.json, /v1/schema, /v1/catalog, /v1/event, /v1/leaderboard, /v1/market/*) — return 401 Unauthorized unless authenticated via:

Authorization: Bearer sr-... or X-API-Key: sr-... or ?token=sr-...
An sr_gate cookie (POST /v1/gate/unlock), or ?gate=<password>.
1.3 Strict Two-Plane Security Boundary
Broadcast & Admin Plane (/v1/broadcast/*, /v1/spectator/snapshot, /ws/broadcast, /ws/spectator, /v1/admin/*): strictly restricted to Admin (SPACERACE_ADMIN_TOKEN) or Stage Pass (sr-watch-...). Any request carrying a team token (sr-...) receives 403 Forbidden.
JSON 404 Catch-All: Unmatched paths under /v1/*, /docs/*, and /sdk/* return JSON 404 {"error": "not_found", "path": "...", "hint": "..."}.
2. HTTP Transport, Compression, Retries & Idempotency
Protocol & Compression: HTTP/1.1 Keep-Alive and HTTP/2 are supported. Always send Accept-Encoding: gzip (or br) — /v1/catalog, /v1/schema, and /v1/company/state compress substantially.
Per-Tenant Rate Limiter: Requests are guarded by a per-company token bucket. Exceeding the sustained/burst ceiling returns 429 Too Many Requests with Retry-After: 1 and JSON {"error": "rate_limited", "retry_after_seconds": 1}.
Safe vs. Unsafe Retries:
Safe to retry (exponential backoff 0.35s -> 0.8s -> 1.6s on 429, 502, 503, 504, or connection resets): all GET endpoints, POST /v1/company/ws-ticket, and POST /v1/company/actions when carrying a deterministic idempotency_key.
NEVER blindly retry: POST /v1/company/actions without an idempotency_key, POST /v1/register, and metered POST /v1/company/test-stand/{flight,autonomy} (a transport reset after server receipt could double-submit or double-charge).
Async Action Enqueue Semantics: POST /v1/company/actions validates JSON and enqueues actions for the next tick boundary. HTTP 200 returns:
JSON
Copy
{"ok": true, "company_id": "co-...", "queued": 3, "deduplicated": false}

(Duplicate idempotency_key returns queued: 0, deduplicated: true.) Actual success or failure is emitted at execution time as an action_receipt packet on /ws/company/stream (or command_queued first if targeting an off-Earth node outside high_gain_pass).

3. Complete Endpoint Reference
3.1 Docs, Discovery & Public Market Data ($0)
METHOD & PATH	AUTH	DESCRIPTION
GET /SKILL.md (aliases /skill.md, /llms.txt)	Public (?token= opt.)	Ground-Segment architecture brief & documentation index.
GET /docs/protocol (alias /docs/protocol.md)	Public	This Wire Protocol, Streaming & Error ICD.
GET /docs/actions (alias /docs/actions.md)	Public	Complete 48-action, vehicle, tariff, P2P & market reference.
GET /docs/physics (alias /docs/physics.md)	Public	Complete white-box first-principles physics specification.
GET /docs/flight-vm (alias /docs/flight-vm.md)	Public	Python-subset VM grammar, raw telem, commands & HITL stands.
GET /v1/openapi.json	Public	Machine-readable OpenAPI 3.1.0 specification.
GET /v1/schema (alias /v1/docs)	Public	Consolidated JSON schema (48 actions, enums, types, VM spec).
GET /v1/health	Public	Wait-free {status, world_id, tick, default_match_ticks, tick_ms, paused, registration_locked, companies}.
GET /metrics	Public	Runtime tick & HITL latency histograms (JSON or Prometheus with Accept: text/plain).
GET /v1/event	Public	Match metadata (starting_cash, sim_hours_per_tick, retention_window_ticks: 16, registration_mode, site_password_enabled).
POST /v1/register	Public / Passcode	Enroll a company and mint sr-... token + assigned home_spaceport_id.
GET /v1/catalog (aliases /v1/world, /v1/public/catalog)	Public	Static 50 earth_spaceports, J2000 nodes & orbital_elements (strictly zero deposits/quirks/rival dynamic sites), 27 modules, processes/recipes, economy, spot_prices_by_hub, macro_economy, and the space_catalog.
GET /v1/market/macro	Public	Wait-free Earth civilizational demand curves (beamed_energy, orbital_compute, zero_g_manufacturing, rare_metals), batch_clearing_interval_ticks: 1, clearing_fee_bps: 50.
GET /v1/market/orderbook (alias /v1/p2p/orderbook)	Public	Resting P2P limit orders (?node_id=&commodity=), 16-tick recent_trades, and macro_economy.
GET /v1/rfps	Optional Bearer	Active/settled sealed-bid RFPs (rival bids redacted while open; shows bid_count + caller's my_bid), consortiums, and public_utilities.
GET /v1/p2p/listings	Optional Bearer	Commercial service listings (haulage, power_supply, refining, survey_intel, commodity_supply, launch_rideshare, depot_fuel, software_license).
GET /v1/comms	Public	16-tick public inter-company broadcast feed (?since_tick=N).
GET /v1/leaderboard	Optional Bearer	NEV rankings ({tick, leaderboard: [{rank, score: {...}}]}); Bearer unredacts your own row's cash/debt/revenue breakdown.
POST /mcp (alias /v1/mcp)	Bearer sr-...	Streamable HTTP MCP endpoint for dev/inspection & reading ICD resources (not a live operations runtime).
3.2 Company Plane, Streaming & Cold-Recovery Snapshots (Bearer sr-...)
METHOD & PATH	FEE / QUOTA	CONTRACT
GET /v1/company/whoami	$0	Wait-free handshake: {company_id, name, tick, cash_usd, net_economic_value, physical_off_earth_assets_value, beamed_power_revenue_usd, orbital_compute_revenue_usd, connected, retention_window_ticks: 16, home_spaceport_id, home_spaceport, stream_latest_seq}.
POST /v1/company/ws-ticket	$0	Mints a 60 s single-use {ok, ticket: "wst-...", expires_in_seconds: 60, scope: "team:<cid>"}.
WS /ws/company/stream?ticket=wst-...&after_seq=N	$0	Primary real-time data plane. Emits "hello" cursor frame, replays retained packets (seq > after_seq), then pushes live CompanyStreamPacket frames every tick. Max 32 sockets/team.
GET /v1/company/stream?after_seq=N&limit=200	$0	Monotonic HTTP cursor gap recovery (limit 1..=1000) over the 16-tick ring buffer. Returns {company_id, current_tick, stream_epoch, retention_window_ticks, min_available_seq, latest_seq, buffer_evicted_before_seq, buffer_evicted_before_tick, has_more, packets}.
GET /v1/company/telemetry (compact default; ?compact=0 full)	2 compact / 16t; 1 full / 32t	Cold-recovery state resync ONLY. Returns current 3-tier pass-gated assemblies, inventories, transits, blueprints, kits, pads, node_links, command_queue, orders, and contracts. Does NOT return ephemeral stream history (geo_scans, recent_flights, recent_action_results, private_events, dm_inbox are empty/omitted — ingest them from /ws/company/stream). Excess compact pulls cost $150–$5,000; excess full pulls (/v1/company/state or ?compact=0) cost $2,500–$25,000 (up to 90% off with active comms_relay bandwidth).
GET /v1/company/events?since_tick=N	$0	16-tick clamped catch-up feed of events, comms, action receipts, and pass-gated flights/scans.
GET /v1/p2p/contracts	$0	Caller's proposed, active, completed, and defaulted bilateral P2P contracts.
POST /v1/company/actions	$0	Enqueue 1..=64 typed actions (max 64 queued/tick) across 48 kinds (strict deny_unknown_fields).
POST /v1/company/test-stand/flight	$2,000/run	Stateless 0.5 s RK4 HITL Flight Qualification Stand (Semaphore(2)/team, 16 runs / 10 ticks). See /docs/flight-vm.
POST /v1/company/test-stand/autonomy	$750/run	Stateless step_site HITL Autonomy Qualification Stand (1..=72 ticks, shared quota). See /docs/flight-vm.
4. WebSocket Stream Lifecycle & Reconnect State Machine
4.1 Connection Sequence
Call POST /v1/company/ws-ticket with Authorization: Bearer sr-....
Open wss://<host>/ws/company/stream?ticket=wst-...&after_seq=<last_persisted_seq>.
Omit after_seq only if you want zero replay (live packets starting at seq > latest_seq).
Pass after_seq=0 on first boot to replay everything currently inside the 16-tick ring buffer.
The server always sends a hello control frame first (no seq field):
JSON
Copy
{
  "kind": "hello",
  "company_id": "co-a1b2c3",
  "current_tick": 812,
  "home_spaceport_id": "earth_kourou",
  "stream_epoch": 0,
  "latest_seq": 4410,
  "min_available_seq": 4195,
  "retention_window_ticks": 16,
  "buffer_evicted_before_seq": null,
  "buffer_evicted_before_tick": null
}
Epoch Reset & Gap Detection (Mandatory Ingestor Logic):
Persist (stream_epoch, last_seq) atomically in your DB alongside every packet.
If hello.stream_epoch != stored_epoch or hello.latest_seq < stored_seq: the server restarted or reset into a new epoch. Record the epoch transition, reset last_seq = 0, and re-bootstrap state via one cold-recovery snapshot (GET /v1/company/state) + stream replay from after_seq = 0.
If hello.buffer_evicted_before_seq is non-null: packets between stored_seq and buffer_evicted_before_seq were permanently evicted from server RAM. Log the gap and trigger a single cold-recovery state resync if needed.
Slow-Consumer Handling (stream_lagged):

If your WebSocket reader falls behind the server broadcast channel, the server sends:

JSON
Copy
{
  "kind": "stream_lagged",
  "skipped": 42,
  "latest_seq": 4490,
  "min_available_seq": 4210,
  "hint": "Consumer lagged; poll GET /v1/company/stream?after_seq=N within 16 ticks to recover."
}

Immediately backfill missed packets via GET /v1/company/stream?after_seq=<last_seq>&limit=1000 (looping while has_more == true) and deduplicate by (stream_epoch, seq).

Keepalive & Reconnect: Respond to WebSocket Ping frames (handled automatically by standard WS libraries). On disconnect, reconnect with capped exponential backoff (0.5s -> 1s -> 2s -> 5s), minting a fresh wst-... ticket each time and passing &after_seq=<last_seq>.
4.2 Minimal Connectivity Smoke Test (Raw CLI)
BASH
Copy
# 1. Verify credentials ($0)
curl -fsSL -H "Authorization: Bearer $SPACERACE_API_TOKEN" \
  "https://<MATCH_SERVER>/v1/company/whoami" | jq .

# 2. Mint 60s WS ticket & inspect live stream frames
TICKET=$(curl -fsSL -X POST -H "Authorization: Bearer $SPACERACE_API_TOKEN" \
  "https://<MATCH_SERVER>/v1/company/ws-ticket" | jq -r .ticket)
websocat "wss://<MATCH_SERVER>/ws/company/stream?ticket=${TICKET}&after_seq=0"
5. Exact CompanyStreamPacket Schemas

Every data frame on WS /ws/company/stream and every element in GET /v1/company/stream .packets[] uses this envelope:

JSON
Copy
{
  "seq": 4411,
  "tick": 813,
  "kind": "<packet_kind>",
  "data": { ... }
}
5.1 action_receipt

Emitted when a queued action executes (or immediately fails validation / enters the store-and-forward queue).

JSON
Copy
{
  "seq": 4411,
  "tick": 813,
  "kind": "action_receipt",
  "data": {
    "company_id": "co-a1b2c3",
    "ok": true,
    "summary": "Launched asm_starter_lifter_1 -> leo_return (azimuth 51.6 deg, transit tr-9f2a)",
    "created_id": "tr-9f2a",
    "tick": 813
  }
}

(When an off-Earth action is deferred into store-and-forward command_queue, data also includes "command_id", "target_node", "queued_for_pass_tick", and "execute_tick".)

5.2 command_queued

Emitted when a remote off-Earth action is queued in store-and-forward awaiting AOS pass lock (if not already annotated on action_receipt).

JSON
Copy
{
  "seq": 4412,
  "tick": 813,
  "kind": "command_queued",
  "data": {
    "command_id": "cmd-0041",
    "target_node": "shackleton_rim",
    "queued_tick": 813,
    "queued_for_pass_tick": 815,
    "execute_tick": 816
  }
}
5.3 telemetry_pulse

Emitted once per tick per company with cash, debt, macro revenue counters, home spaceport weather, transit/queue counts, and 3-tier pass-gated per-assembly telemetry.

JSON
Copy
{
  "seq": 4413,
  "tick": 813,
  "kind": "telemetry_pulse",
  "data": {
    "tick": 813,
    "cash": 3421850.5,
    "credit_debt": 0.0,
    "beamed_power_revenue_usd": 12480.0,
    "orbital_compute_revenue_usd": 0.0,
    "home_spaceport_id": "earth_kourou",
    "home_weather": {
      "spaceport_id": "earth_kourou",
      "wind_shear_ms": 11.4,
      "cloud_cover": 0.28,
      "lightning_risk": 0.04,
      "clearance": "clear",
      "next_clear_eta_ticks": 0
    },
    "in_transit_count": 2,
    "command_queue_len": 1,
    "assemblies": [
      {
        "assembly_id": "asm-001",
        "label": "LEO-Shipyard-1",
        "node_id": "leo_return",
        "in_transit": false,
        "link_tier": "high_gain_pass",
        "health": 0.99,
        "battery_kwh": 420.5,
        "fuel_t": 18.25,
        "power_ratio": 1.0,
        "bus_temp_k": 294.3,
        "has_fault": false
      },
      {
        "assembly_id": "asm-002",
        "label": "Luna-Rig-1",
        "blueprint_id": "bp-rig",
        "node_id": "shackleton_rim",
        "in_transit": false,
        "link_tier": "low_rate_beacon",
        "alive": true,
        "health_bucket": "nominal",
        "power_ok": true,
        "fault_flag": false,
        "next_pass_tick": 815
      },
      {
        "assembly_id": "asm-003",
        "label": "Farside-Miner",
        "node_id": "farside_relay",
        "in_transit": false,
        "link_tier": "occluded_blackout",
        "status": "blackout",
        "next_pass_tick": 821
      }
    ]
  }
}
5.4 recon_geoscan

Emitted when buffered scan_surface_swathe cells flush down during a Tier-1 high_gain_pass (budgeted by Friis pass_bandwidth_kbps). Not stored in /v1/company/telemetry — persist immediately.

JSON
Copy
{
  "seq": 4414,
  "tick": 813,
  "kind": "recon_geoscan",
  "data": {
    "body_id": "moon",
    "pass_bandwidth_kbps": 148200.0,
    "cells_count": 25,
    "cells": [
      {
        "body_id": "moon",
        "lat_deg": -89.4,
        "lon_deg": 122.0,
        "scanned_tick": 812,
        "noise_sigma": 0.08,
        "grades": {"water_ice": 0.062, "regolith": 0.91, "rare_earths": 0.004},
        "terrain_slope_deg": 6.4,
        "boulder_hazard": 0.14,
        "horizon_sun_mask": 0.86,
        "co2_atm_available": false
      }
    ]
  }
}
5.5 assay_discovery

Emitted when a node's survey_level advances and downlinks during a Tier-1 high_gain_pass.

JSON
Copy
{
  "seq": 4415,
  "tick": 813,
  "kind": "assay_discovery",
  "data": {
    "node_id": "shackleton_rim",
    "survey_level": 2,
    "direct_survey": true,
    "revealed_deposits": {"water_ice": 0.058, "regolith": 0.92},
    "discovered_quirk": "polar_perpetual_ridge"
  }
}
5.6 flight_playback

Emitted once a live RK4 flight (ascent, booster_landing, atmospheric_reentry, powered_descent, orbital_docking) downlinks over a Tier-1 high_gain_pass on either endpoint. Not stored in /v1/company/telemetry — persist immediately.

JSON
Copy
{
  "seq": 4416,
  "tick": 813,
  "kind": "flight_playback",
  "data": {
    "id": "flt-0089",
    "tick": 813,
    "company_id": "co-a1b2c3",
    "company_name": "Acme Aerospace",
    "assembly_id": "asm_starter_lifter_1",
    "assembly_label": "Starter Lifter Mk-I",
    "body_id": "earth",
    "from_node": "earth_kourou",
    "to_node": "leo_return",
    "phase": "ascent",
    "outcome": "success",
    "diagnostic": "Orbit achieved at T+476.5s: 162.4 x 224.8 km (Max-Q 31.2 kPa, peak 4.1g, Δv 9140 m/s)",
    "flight_time_s": 476.5,
    "peak_q_pa": 31200.0,
    "peak_mach": 24.3,
    "peak_g_load": 4.1,
    "peak_heat_wm2": 8400.0,
    "achieved_apoapsis_m": 224800.0,
    "achieved_periapsis_m": 162400.0,
    "booster_recovered": true,
    "booster_touchdown_ms": 1.9,
    "booster_pad_error_m": 820.0,
    "delta_v_expended_ms": 9140.0,
    "propellant_used_t": 491.2,
    "propellant_remaining_t": 28.8,
    "events": ["T+148.0s Stage 1 separation...", "T+476.5s SECO — Stable orbit achieved!"],
    "telemetry": [ ... ],
    "booster_telemetry": [ ... ]
  }
}
5.7 order_fill

Emitted in Stage 7 whenever your limit order fills in a per-tick uniform-price batch clearing.

JSON
Copy
{
  "seq": 4417,
  "tick": 813,
  "kind": "order_fill",
  "data": {
    "id": "trd-1024",
    "tick": 813,
    "node_id": "llo_depot",
    "commodity": "lox",
    "buyer_id": "co-a1b2c3",
    "seller_id": "co-z9y8x7",
    "price": 1280.0,
    "quantity": 12.5
  }
}
5.8 event

Company-targeted or private alert (deduplicated across global & private rings: thermal runaway, RUD, fault, contract settlement, RFP award, etc.).

JSON
Copy
{
  "seq": 4418,
  "tick": 813,
  "kind": "event",
  "data": {
    "tick": 813,
    "company_id": "co-a1b2c3",
    "severity": "warning",
    "category": "thermal_runaway",
    "message": "Assembly asm-004 at leo_return exceeded 395 K (402.1 K); hull damaged."
  }
}
5.9 dm_received

Private inter-company direct message delivered to your company.

JSON
Copy
{
  "seq": 4419,
  "tick": 813,
  "kind": "dm_received",
  "data": {
    "id": "msg-512",
    "tick": 813,
    "sender_id": "co-z9y8x7",
    "recipient_id": "co-a1b2c3",
    "topic": "llo_lox_supply",
    "body": "Offering 40t LOX at llo_depot for $1,150/t on bilateral contract."
  }
}
6. HTTP Status & Error Catalog
HTTP STATUS	TYPICAL CAUSES	CLIENT ACTION
200 OK	Request succeeded (for POST /v1/company/actions, means enqueued, not yet executed).	Process body; for actions, await action_receipt packet.
400 Bad Request	Malformed JSON, unknown action field (deny_unknown_fields), out-of-range numeric parameter, compile_error / unknown_program / missing_program on test stands ($0 charged).	Fix request payload or source syntax; do not retry verbatim.
401 Unauthorized	Missing/invalid Bearer sr-... token, expired WS ticket, or active site password gate.	Refresh credentials / mint a new WS ticket.
402 Payment Required	Cash below HITL qualification stand fee ($2,000 flight / $750 autonomy).	Check cash balance or use draw_credit.
403 Forbidden	Team token attempted to access Broadcast/Admin Plane (/v1/broadcast/*, /ws/broadcast, /v1/admin/*).	Never call Broadcast/Admin routes with team credentials.
404 Not Found	Unknown route under /v1/*, /docs/*, /sdk/*, or unknown company ID.	Check /v1/openapi.json or /v1/schema.
429 Too Many Requests	Per-tenant HTTP rate limit (retry_after_seconds), HITL quota (16 runs / 10 ticks, retry_after_ticks), HITL concurrency (Semaphore(2)), action queue cap (64/tick), or WS cap (32/team).	Respect Retry-After / retry_after_ticks with jittered backoff.
503 Service Unavailable	Stateless HITL worker timeout or circuit-breaker saturation ($0 auto-refunded).	Back off before submitting a fresh run.

Server memory holds 16 ticks of history. Key your storage table by (stream_epoch, seq).

OTHER ICD SPECS
Architecture Skill →
48 Actions & Markets →
White-Box Physics →
Onboard VM & HITL →

---

## 48 actions and markets

Online: <https://mntnview-hack.durableintel.com/docs/actions>

← ALL DOCS
ACTIONS_REF.MD
MATCH PATH: /DOCS/ACTIONS
Complete 48-Action & Market Reference

Exact POST /v1/company/actions schemas, 27 modules, 18 commodities, StageSpec, P2pTerms, tariffs, and caps.

1. PER-COMPANY & PER-ACTION CAPS
2. CANONICAL ENUMS
3. SHARED SUB-SCHEMAS
4. ALL 48 COMPANY ACTIONS BY DOMAIN

All company mutations execute asynchronously via POST /v1/company/actions:

JSON
Copy
{
  "actions": [ { "kind": "...", ... } ],
  "idempotency_key": "tick-813-launch-01"
}
Strict Validation (deny_unknown_fields): Unknown JSON fields inside any action reject the entire batch with 400 Bad Request.
Async Execution: HTTP 200 returns {"ok": true, "company_id", "queued": N, "deduplicated": false} (enqueue confirmation only). Each action runs at the next tick boundary and emits an action_receipt packet on WS /ws/company/stream (or command_queued first if targeting an off-Earth node outside Tier-1 high_gain_pass).
Always supply deterministic idempotency_keys so network retries cannot double-execute trades, builds, or launches.
1. Per-Company & Per-Action Caps
RESOURCE / ACTION LIMIT	CAP
Actions per POST /v1/company/actions batch / queued per tick	64 / 64 (400 / 429 above cap)
Single spot_trade quantity	abs(delta_tonnes) <= 500.0 t
Resting P2P post_market_orders	<= 32 per company, quantity <= 500.0 t per order
Assemblies / stowed PayloadKits / blueprints	512 / 60 / 80 per company
Flight software (step) / site autonomy (step_site) programs	48 / 32 per company
RK4 surface launches (launch_transit)	4 per company per tick
P2P service listings / open bilateral proposals / power subscriptions	24 / 16 / 16 per company
Concurrent company WebSockets	32 per company
2. Canonical Enums
18 Commodity values:

regolith, water_ice, lox, lh2, rp1, lch4, xenon, metals, silicon, rare_earths, refined_rare, structural_parts, avionics, thorium_isotopes, pgms, zero_g_semiconductors, zblan_fiber, zero_g_biopharma

27 ModuleKind values:
Frames (5): frame_static, frame_mobile, frame_orbital, frame_launcher, frame_shipyard (vacuum_only)
Power & Thermal (5): solar_array, nuclear_core (vacuum_only), battery_bank, radiator, power_beamer
Industry & Manufacturing (4): extractor, processor, fabricator, shipyard_core
Propulsion & Storage (7): thruster, heavy_booster, ntp_thruster (vacuum_only), ion_thruster (vacuum_only), cargo_bay, propellant_tank, heatshield
Sensors, Comms & Macro Infrastructure (6): sensor_suite, comms_relay, landing_pad, mass_driver, compute_cluster, solar_power_transmitter (see GET /v1/catalog for exact dry mass, power draw, heat rejection, vacuum_only flag, and build costs per module)
5 FlightPhase values: ascent, booster_landing, atmospheric_reentry, powered_descent, orbital_docking
5 PropellantType values: kerolox, methalox, hydrolox, lh2_ntp (vacuum_only), xenon_hall (vacuum_only)
3 TransferMode values: hohmann (alias lambert), fast_burn, low_energy
8 ServiceKind values: haulage, power_supply, refining, survey_intel, commodity_supply, launch_rideshare, depot_fuel, software_license
3. Shared Sub-Schemas
StageSpec (inside design_parametric_vehicle)
JSON
Copy
{
  "name": "Booster-S1",
  "propellant": "methalox",
  "propellant_mass_t": 410.0,
  "engine_count": 9,
  "thrust_per_engine_kn": 1100.0,
  "nozzle_expansion_ratio": 22.0,
  "reusable": true,
  "dry_mass_t": 0.0
}
propellant_mass_t: (0.1, 650.0] t on Stage 1; (0.1, 320.0] t on Stage 2+; (0.05, 240.0] t for xenon_hall.
engine_count: 1..=33 (chemical / lh2_ntp); 1..=12 (xenon_hall).
thrust_per_engine_kn: (0.05, 5000.0] kN (chemical / lh2_ntp), Stage 1 total <= 26,000 kN, Stage 2+ total <= 12,000 kN; (0.0, 0.05] kN (<= 50 N) for xenon_hall.
nozzle_expansion_ratio: 8.0..=120.0.
dry_mass_t: set 0.0 (or omit) to compute the exact physical dry-mass floor automatically (see /docs/physics).
FairingSpec & HeatshieldSpec
FairingSpec: {"diameter_m": f64 (<= 9.5 on Earth), "length_m": f64, "mass_t"?: f64, "max_q_pa"?: f64 (default 52000.0)}
HeatshieldSpec: {"diameter_m": f64 (0.0 = unshielded), "ablator_mass_t": f64, "lift_to_drag": f64 (0.0..=0.65), "has_chutes": bool}
UtilityTariff
JSON
Copy
{
  "public_access": true,
  "depot_price_per_t": {"lox": 1400.0, "lh2": 4800.0},
  "power_price_per_kwh": 0.85,
  "relay_price_per_cmd": 120.0,
  "pad_fee_per_landing": 4500.0,
  "shipyard_fee_per_t": 18000.0
}
6 P2pTerms Variants
{"kind": "commodity_delivery", "node_id": str, "commodity": Commodity, "quantity": f64}
{"kind": "haulage", "from_node": str, "to_node": str, "commodity": Commodity, "quantity": f64}
{"kind": "power_sla", "node_id": str, "min_kw": f64, "sustain_ticks": u64}
{"kind": "survey_data_transfer", "node_id": str}
{"kind": "software_license", "program_id": str}
{"kind": "blueprint_license", "blueprint_id": str}
ConsortiumLegSpec
JSON
Copy
{
  "description": "Deliver 12t refined_rare to earth",
  "kind": "commodity_delivery",
  "node_id": "earth",
  "commodity": "refined_rare",
  "quantity": 12.0,
  "min_kw": null,
  "min_bandwidth": null,
  "sustain_ticks": null,
  "share_bps": 5000,
  "assigned_company_id": null
}

(Leg kind enum: commodity_delivery | sustained_power | relay_coverage | body_survey; share_bps across all legs must sum to 10000.)

4. All 48 Company Actions by Domain
4.1 Vehicle & Blueprint Engineering (3)
KIND	REQUIRED FIELDS	OPTIONAL FIELDS & SEMANTICS
register_blueprint	name, frame, modules	Modular blueprint for stations, outposts, relays, shipyards, rigs, or orbital craft.
design_parametric_vehicle	name	frame? (default frame_launcher), stages? (Vec<StageSpec>), fairing?, heatshield?, modules?, solar_area_m2?, radiator_area_m2?, cargo_capacity_t?, vacuum_only?. vacuum_only is auto-enforced if cargo_capacity_t > 80, solar_area_m2 > 300, radiator_area_m2 > 220, frame == "frame_shipyard", or any nuclear/electric stage/module is present.
delete_blueprint	blueprint_id	Frees an unused blueprint slot (bp-* or name).
4.2 Onboard Flight & Edge Site Software (6)
KIND	REQUIRED FIELDS	OPTIONAL FIELDS & SEMANTICS
upload_flight_software	name, phase, source	Compiles def step(telem, mem): -> dict (<= 24,576 B) for one FlightPhase; returns gnc-*.
bind_flight_software	assembly_id, phase, program_id	Binds gnc-* (or program name) to assembly_id (or label) for phase.
delete_flight_software	program_id	Deletes an unused flight program.
upload_site_autonomy	name, source	Compiles def step_site(telem, mem): -> dict (<= 24,576 B); returns edge-*.
bind_site_autonomy	assembly_id, program_id	Binds edge-* (or name) to an assembly (mandatory for off-Earth active robotics/industry).
delete_site_autonomy	program_id	Deletes a site program and unbinds referencing assemblies.
4.3 Earth Spaceports & Store-and-Forward Queue (4)
KIND	REQUIRED FIELDS	OPTIONAL FIELDS & SEMANTICS
build_earth_pad	spaceport_id	with_ground_dish? (default false). $650,000 pad (12 ticks to operational) + $250,000 optional 150 Mbps ground dish, or upgrades an owned pad with a dish.
set_earth_pad_tariff	spaceport_id, public_access	launch_fee_usd?, dish_peering_fee_usd?. Publishes machine-payable commercial pad and dish peering rates.
earth_surface_transfer	from_spaceport, to_spaceport	cargo? ({commodity: tonnes}), assembly_id?. Great-circle rail/sea transit (2..=10 ticks at $0.08 / tonne-km), preserving off-Earth provenance.
cancel_queued_command	command_id	Cancels a pending cmd-* entry in command_queue prior to its queued_for_pass_tick uplink window.
4.4 Manufacturing, Fueling, Lifecycle & Docking (10)
KIND	REQUIRED FIELDS	OPTIONAL FIELDS & SEMANTICS
build_assembly	blueprint_id, node_id	use_local_fabrication? (false), label? (<= 64 chars), packed? (false), insured? (false; +8% premium, 45% RUD payout). Cash builds (use_local_fabrication: false) are restricted to Earth spaceports (scaled by manufacturing_cost_mult; matching stored RecoveredBoosterCore gives -62% strictly on Stage 1's share of build cost). packed: true produces a transportable PayloadKit (storable in rocket kits: [...]; label is stored and accepted as kit_id). Off-Earth builds require use_local_fabrication: true, an operational shipyard/fabricator, and local physical BOM ($0 cash fee).
deploy_kit	kit_id	label?. Unpacks a stowed PayloadKit (kit-* or label) into an active assembly at its current node.
repack_assembly	assembly_id	Repacks a healthy idle assembly into a transportable PayloadKit.
scrap_assembly	assembly_id	Disassembles an idle assembly (not in transit) into metals + structural_parts at its node (wrecks health <= 0.05 yield 0.35 * dry_mass metals).
repair_assembly	assembly_id	Restores assembly health ($0 cash using co-located structural_parts, or cash pad rate on Earth).
refuel_assembly	assembly_id	from_assembly_id?, lox_tonnes?, lh2_tonnes?, rp1_tonnes?, lch4_tonnes?, xenon_tonnes?. Loads propellant from co-located node inventory (or from_assembly_id) into onboard tanks.
transfer_propellant	from_assembly_id, to_assembly_id	to_company_id?, lox_tonnes?, lh2_tonnes?, rp1_tonnes?, lch4_tonnes?, xenon_tonnes?. Direct ship-to-ship transfer (own fleet or trusted peer).
dock_assemblies	primary_assembly_id, secondary_assembly_id	Mates two co-located idle assemblies. In orbit, runs mandatory 2D Clohessy-Wiltshire RK4 orbital_docking using bound orbital_docking flight software.
undock_assembly	assembly_id	Detaches the most recently docked child assembly.
commission_shipyard_build	shipyard_assembly_id, blueprint_id, max_fee_per_t	label?. Fabricates a blueprint at a rival's public orbital shipyard using your co-located BOM + $/t berth fee.
4.5 Astrogation, Mass Drivers, Prospecting & Policy (4)
KIND	REQUIRED FIELDS	OPTIONAL FIELDS & SEMANTICS
launch_transit	assembly_id, (destination_node or target_body + target_lat_deg + target_lon_deg)	Strict solver rules:
• Earth surface launches (earth_* -> LEO/SSO): require explicit launch_azimuth_deg inside the spaceport's [min_azimuth_deg, max_azimuth_deg] corridor (no server auto-azimuth).
• Orbital & inter-body transfers: require explicit tof_hours computed from J2000 /v1/catalog orbital elements (no server auto-Lambert solver).
• Optional fields: cargo?, kits?, transfer_mode? (hohmann | lambert | fast_burn | low_energy), entry_fpa_deg? (-89..-0.1), weather_override? (false holds safely on scrub; true launches through 1.65x shear + lightning RUD risk).
• Land Anywhere: supply target_body, target_lat_deg (-89.9..89.9), target_lon_deg (-180..180) to create/land at site:<body_id>:<lat>:<lon>.
fire_mass_driver	assembly_id, destination_node, cargo	Fires unpowered bulk cargo pods (<= 25 t per mass_driver module) from an airless low-g body into an orbital catch node using electrical energy (0.0 t chemical propellant).
scan_surface_swathe	assembly_id, body_id, center_lat_deg, center_lon_deg	radius_deg? (2.0..=25.0, default 12.0). Runs a powered sensor_suite pass, generating a 5×5 GeoScanCell grid that flushes down in recon_geoscan packets during high_gain_pass.
set_policy	assembly_id	duty_cycle? (0..1.5), recipe?, extract_target?, priority? (1..5), enabled?, power_beam_target_node?, power_beam_target_company?.
4.6 Markets, Credit & Sealed RFPs (6)
KIND	REQUIRED FIELDS	OPTIONAL FIELDS & SEMANTICS
spot_trade	node_id, commodity, delta_tonnes	Earth spaceport market ("earth" aliases home_spaceport_id; abs(delta_tonnes) <= 500 t). delta_tonnes > 0 buys terrestrial inputs at ask + AMM impact + regional multiplier; delta_tonnes < 0 sells physically returned provenance-backed space exports into Earth's 4 elastic demand curves (non-exports take a 0.50x scrap haircut).
post_market_order	node_id, commodity, side, limit_price, quantity	ttl_ticks? (1..=1000, default 240). side: buy | sell. Clears once per tick in Stage 7 at a single uniform price P* (50 bps fee, physical node custody, self-trade blocked).
cancel_market_order	order_id	Cancels resting order and refunds remaining escrow.
draw_credit	amount	Draws working capital ($1.0M base ceiling, $2.5M post-orbit; 2% origination fee + 0.00015/tick interest; debt subtracted from NEV).
repay_credit	amount	Repays Venture Credit principal.
submit_rfp_bid	rfp_id, ask_payout	Submits sealed reverse-auction bid (35%..100% of ceiling) before bid_deadline_tick; escrows 10% performance bond.
4.7 P2P Utilities, Contracts, Consortiums & Comms (15)
KIND	REQUIRED FIELDS	OPTIONAL FIELDS & SEMANTICS
set_utility_tariff	assembly_id, tariff	Publishes UtilityTariff on depot, power_beamer, comms_relay, landing_pad, or shipyard.
buy_depot_fuel	spacecraft_id, depot_assembly_id, propellant, max_unit_price	Atomically refuels spacecraft_id from a rival's co-located public fuel depot.
subscribe_power_grid	target_node, provider_assembly_id, max_kw, max_price_per_kwh	Subscribes a node's assemblies to a public wireless power_beamer (max_kw: 0 unsubscribes).
set_peering_policy	max_auto_relay_fee, max_auto_pad_fee	Fee ceilings for automatic public ground-dish/relay peering and landing-pad leases.
publish_service_listing	service_kind, node_id, unit_price, capacity, description	destination_node?. Lists commercial services on /v1/p2p/listings.
cancel_listing	listing_id	Removes an active listing.
propose_p2p_contract	counterparty_id, terms, payment, duration_ticks	Escrows payment and proposes bilateral P2pTerms contract.
accept_p2p_contract	contract_id	Accepts proposed contract as counterparty.
cancel_p2p_proposal	contract_id	Cancels unaccepted proposal and refunds escrow.
propose_consortium	title, legs	target_rfp_id?, sponsor_bounty?, duration_ticks? (default 1200). Multi-company contract with basis-point payout splits (sum(share_bps) == 10000).
claim_consortium_leg	consortium_id, leg_index	Claims an open or assigned partner leg.
set_trusted_peers	(none)	trusted_companies? (Vec<CompanyId>), allow_all_transfers? (bool). Authorizes direct physical transfers.
transfer_cargo	node_id, to_company_id, cargo	kits?. Transfers node inventory and/or stowed kits to to_company_id.
transfer_power	from_assembly_id, to_assembly_id, kwh	to_company_id?. Transfers battery energy between co-located assemblies.
send_comms	topic, body	recipient_id? (null/omitted broadcasts publicly to /v1/comms; CompanyId sends a private DM dm_received).

Unknown keys reject the entire batch with HTTP 400. HTTP 200 confirms enqueue only; read action_receipt for the result.

OTHER ICD SPECS
Architecture Skill →
Wire Protocol & Stream →
White-Box Physics →
Onboard VM & HITL →

---

## White-box physics

Online: <https://mntnview-hack.durableintel.com/docs/physics>

← ALL DOCS
PHYSICS_SPEC.MD
MATCH PATH: /DOCS/PHYSICS
White-Box First-Principles Physics Spec

J2000 propagation, patched-conic Lambert, 50 spaceports, 0.5 s polar RK4, thermodynamics, Carnot cryo, Friis links, and NEV.

1. FUNDAMENTAL CONSTANTS & TIME MODEL
2. 50 ROTATING EARTH SPACEPORTS, WEATHER & LAUNCH GEOMETRY
3. ASTRODYNAMICS, 3D KEPLERIAN PROPAGATION & PATCHED-CONIC LAMBERT
4. 0.5 S POLAR 2D RK4 FLIGHT ENGINE
5. THERMODYNAMICS, CRYOGENICS, INDUSTRIAL PRIMITIVES & COMMS
6. MARKET MECHANICS & NET ECONOMIC VALUE (NEV)

Space Race runs a deterministic IEEE-754 1.0× real-scale solar system simulation. All equations and constants below are exact so your team can build accurate local J2000 ephemeris propagators, Lambert transfer planners, RK4 flight twins, and thermodynamic surrogates in your own codebase.

1. Fundamental Constants & Time Model
Tick duration: sim_hours_per_tick = 8.64 h (0.36 simulated days, 31,104 s/tick).
Standard match horizon: 10,080 ticks (~10.0 simulated years).
Physical constants:
AU_KM = 149,597,870.7 km
LIGHT_SPEED_KMS = 299,792.458 km/s
G0_MS2 = 9.80665 m/s^2
MU_SUN = 1.32712440018e11 km^3/s^2
MU_EARTH = 398,600.4418 km^3/s^2 (3.986004418e14 m^3/s^2)
MU_MOON = 4,904.8695 km^3/s^2 (4.9048695e12 m^3/s^2)
MU_MARS = 42,828.37 km^3/s^2 (4.282837e13 m^3/s^2)
MU_JUPITER = 126,686,534.0 km^3/s^2
Earth sidereal rotation: 360 deg / 23.93447 h (129.6 deg/tick).
2. 50 Rotating Earth Spaceports, Weather & Launch Geometry

Each spaceport in GET /v1/catalog .earth_spaceports[] specifies (id, name, region, archetype, lat_deg, lon_deg, elevation_m, min_azimuth_deg, max_azimuth_deg, manufacturing_cost_mult, propellant_cost_mult, base_clear_weather_prob).

Azimuth & Rotational Assist:
launch_azimuth_deg (0 deg = North, 90 deg = due East, 180 deg = South) is mandatory on every Earth launch and must lie within [min_azimuth_deg, max_azimuth_deg].
Surface tangential rotational assist:

v_rot = 465.1 * cos(lat) * sin(az) (m/s)

Direct-ascent achieved orbital inclination:

cos(inc_achieved) = cos(lat) * sin(az)

Upper-stage plane-change penalty into target orbital shell inclination inc_target:

dv_plane = 2 * v_orb * sin(|inc_achieved - inc_target| / 2)

Earth Orbital Shells:
NODE ID	ALTITUDE (KM)	SEMI-MAJOR AXIS A (KM)	INCLINATION (DEG)	MARKET HUB
leo_equatorial	400	6,778	2.5	yes
leo_return	400	6,778	51.64	yes
leo_freeflyer	560	6,938	28.5	no
sso_polar	620	6,998	97.6	yes
meo_ring	20,200	26,578	55.0	yes
geo_ring	35,786	42,164	0.2	yes
Synoptic Weather: 18 deterministic advecting storm fronts compute live wind_shear_ms, cloud_cover, lightning_risk, next_clear_eta_ticks, and clearance (clear | caution | scrub). scrub aborts safely on the pad unless weather_override: true, which launches through 1.65x wind shear (>= 52 m/s) plus stochastic lightning RUD hazard.
3. Astrodynamics, 3D Keplerian Propagation & Patched-Conic Lambert
3D J2000 Keplerian State: For every orbital node in GET /v1/catalog .nodes[] with orbital_elements:
Mean anomaly: M(t) = M_0 + 2*pi * (t_hours / T_hours) where t_hours = tick * 8.64
Kepler's equation: E - e * sin(E) = M
Perifocal position: x_p = a * (cos(E) - e), y_p = a * sqrt(1 - e^2) * sin(E)
Rotated by (inc_deg, lon_asc_node_deg, arg_periapsis_deg) across hierarchical ParentBody frames (Sun, Earth, Moon, EarthMoonL1, EarthMoonL2, EarthMoonL4, EarthMoonL5, SunEarthL1, SunEarthL2, Mars, Jupiter).
Explicit tof_hours Requirement: All orbital and inter-body launch_transit actions require caller-computed tof_hours (1.0..=200000.0). The server evaluates the 3D patched-conic Lambert transfer at (depart_sim_hours, tof_hours) and computes ejection + capture burns.
Oberth Patched-Conic Burn: From circular parking orbit r_p (v_circ = sqrt(mu / r_p), v_esc = sqrt(2) * v_circ):

dv_oberth = sqrt(v_inf^2 + v_esc^2) - v_circ

Tsiolkovsky Rocket Equation:

dv = Isp_vac * 9.80665 * ln(m_0 / m_f) -> m_prop = m_0 * (1 - exp(-dv / (Isp_vac * 9.80665)))

Solar-Electric Propulsion (xenon_hall) Jet-Power Thrust Cap:

F_sep_kN = (2.0 * 0.65 * P_avail_kW) / (Isp_s * 9.80665)

Propellant Chemistry & Physical Stage Dry-Mass Floor
PROPELLANT	BASE VAC ISP (S)	TANK_MASS_FRAC	LOX_FRAC	FUEL COMMODITY	STOICHIOMETRIC SPLIT	GATE
kerolox	342.0	0.042	0.720	rp1	72.0% lox + 28.0% rp1	Atmospheric / Orbital
methalox	378.0	0.048	0.780	lch4	78.0% lox + 22.0% lch4	Atmospheric / Sabatier / Orbital
hydrolox	455.0	0.075	0.857	lh2	85.7% lox + 14.3% lh2	Atmospheric / Electrolysis / Orbital
lh2_ntp	880.0	0.115	0.000	lh2	100.0% lh2	vacuum_only
xenon_hall	2,900.0	0.110	0.000	xenon	100.0% xenon	vacuum_only
Physical Stage Dry-Mass Floor:

m_dry = max(0.6, m_prop * tank_mass_frac * (0.82 if vacuum_built else 1.0) + m_engines + 0.004 * (eps - 8) + m_reusable + 0.45)

m_engines: max(F_total_kN / 1150, 0.08 * N_eng) (chemical), 3.2 + F_total_kN / 95 (lh2_ntp), 0.8 + 0.45 * F_total_kN (xenon_hall).
m_reusable: min(4.5, 0.6 + 0.012 * m_prop) when reusable == true, else 0.0.
4. 0.5 s Polar 2D RK4 Flight Engine
4.1 Equations of Motion & Coordinate Conventions (dt = 0.5 s)
State (r, theta, v_r, v_t) with downrange_m = theta * R_body, pad initial state (R_body, 0, 0, v_rot):
dr/dt = v_r
d(theta)/dt = v_t / r - v_rot / R_body
dv_r/dt = (F_r + D_r) / m - mu / r^2 + v_t^2 / r
dv_t/dt = (F_t + D_t) / m - (v_r * v_t) / r
Thrust Vector & pitch_deg: F_r = F * sin(pitch_rad), F_t = F * cos(pitch_rad).
ascent: pitch_deg in [-90, 90] (+90 radial up, 0 horizontal prograde, -90 radial down; omitted defaults to +90).
booster_landing & powered_descent: pitch_deg in [-180, 180] (+90 radial up, 0 horizontal prograde, +/-180 horizontal retrograde, -90 radial down; omitted defaults to neutral +90, NOT retrograde).
Vis-Viva Orbital Elements (compute onboard from r_m, body_radius_m, body_mu_m3_s2, v_radial_ms, v_tangential_ms):
E = 0.5 * (v_r^2 + v_t^2) - mu / r, h = r * v_t
e = sqrt(max(0, 1 + 2 * E * h^2 / mu^2))
For E < 0: a = -mu / (2 * E), apoapsis_m = a * (1 + e) - R_body, periapsis_m = a * (1 - e) - R_body.
4.2 Atmosphere, Wind Shear, Drag & Nozzle Backpressure
Elevation-shifted barometric atmosphere: h_asl = max(0, alt_m) + max(0, elevation_m). For h_asl < atm_top_m:
H_eff = 1.04 * H_scale (h_asl < 12,000 m) else 0.90 * H_scale
tau = clamp((atm_top_m - h_asl) / 6000.0, 0.0, 1.0)
rho(h_asl) = rho_0 * exp(-h_asl / H_eff) * tau * atm_disp
p_amb(h_asl) = p_0 * exp(-h_asl / H_eff) * tau * atm_disp
T(h_asl) = max(190.0, temp0_k - 0.0055 * min(h_asl, 12000.0))
a_sound = max(180.0, sqrt(gamma_R * T(h_asl))) (gamma_R = 401.8 Earth, 250.0 Mars/Venus; airless 300.0 m/s).
Jet-stream & synoptic wind shear: (peak_alt_m, width_m, amp_ms) = Earth (11500, 4200, 26.0), Venus (18000, 6000, 38.0), Mars (9000, 4500, 14.0), z = (h_asl - peak_alt_m) / width_m:
With live_wind_shear_ms != 0: sign = -1 if wind_disp < -0.15 else +1, upper_fade = clamp((atm_top_m - h_asl) / 35000.0, 0.0, 1.0), v_wind = sign * live_wind_shear_ms * (0.32 + 0.68 * exp(-0.5 * z^2)) * upper_fade * (1.0 + 0.10 * wind_disp).
With live_wind_shear_ms == 0: v_wind = wind_disp * amp_ms * exp(-0.5 * z^2) (0 when unseeded).
Seeded dispersion samples: atm_disp in [0.985, 1.015], thrust_disp in [0.990, 1.010], wind_disp in [-1.0, 1.0].
Air-relative velocity, Q & AoA:
v_air_t = v_t - v_rot * (r / R_body) - v_wind(h_asl), v_air = hypot(v_r, v_air_t), M = v_air / a_sound, Q = 0.5 * rho * v_air^2.
fpa_rad = atan2(v_r, v_air_t) if v_air > 15.0 else pi / 2; aoa_rad = min(pi, |pitch_rad - fpa_rad|) if v_air > 40.0 else 0.0.
Ascent Drag: A_ref = pi * (max(1.0, D_fairing) / 2)^2 (16.0 m^2, f = 2.8 unfaired), f = clamp(L_fairing / D_fairing, 1.5, 12.0):
C_d_base = clamp(0.34 / sqrt(f), 0.14, 0.34)
C_d_trans = 0.28 * exp(-((M - 1.05) / 0.32)^2)
C_d_sup = 0.13 / sqrt(max(0.3, M^2 - 0.85)) (M > 1.25) else 0
C_d = (C_d_base + C_d_trans + C_d_sup) * (1.0 if fairing_attached else 2.75), D = 0.5 * rho * v_air^2 * C_d * A_ref.
Unfaired ascent heating: q_dot = k_SG * sqrt(rho / 1.5) * v_air^3.
Booster Recovery Drag: Constant C_d = 1.15, A_ref = clamp(6.5 + 0.045 * m_prop_s1_t, 7.0, 28.0) m^2, q_dot = k_SG * sqrt(rho / 2.0) * v_air^3, zero synoptic wind term.
Nozzle Backpressure (eps in [8, 120]) & Deep-Throttle Floor (0.32):
eps_norm = clamp(ln(eps / 8.0) / ln(15.0), 0.0, 1.0)
Isp_vac = Isp_base * (0.91 + 0.13 * eps_norm)
loss = clamp((p_amb / 101325.0) * (0.045 + 0.0072 * eps), 0.0, 0.72), eta_p = max(0.20, 1.0 - loss)
F_max = N_engines * F_vac_per_engine * eta_p * thrust_disp, Isp_eff = Isp_vac * eta_p
When throttle > 0: F = F_max * clamp(throttle, 0.32, 1.0) * (active_engines / engine_count), dm/dt = -F / (Isp_eff * 9.80665). Igniting vacuum_only propulsion (lh2_ntp, xenon_hall) at p_amb > 1,000 Pa causes rud_engine_atmospheric_block.
4.3 Regime Envelopes & Success Criteria
Ascent (ascent):
RUD limits: Q > max_q_limit_pa (default 52,000 Pa; drops to 14,000 Pa if fairing jettisoned in atmosphere), Q > 5,000 Pa and Q * sin(aoa_rad) > 0.30 * max_q_limit_pa, unfaired q_dot > 280,000 W/m^2, or axial load > 13.0 g.
Orbit insertion criteria: target_alt = max(target_alt_m, atm_top_m + (35 km if atm_top > 0 else 15 km)), min_safe_peri = atm_top_m + 35 km (atmospheric) or max(5 km, 0.45 * parking_alt_m) (airless). Succeeds only when periapsis_m >= min_safe_peri, e < 0.22, apoapsis_m < 4 * target_alt, AND your flight computer explicitly commands SECO (active_throttle < 0.01).
Booster Recovery (booster_landing):
Requires Stage 1 reusable: true, stage_sep with > 0.1 t remaining fuel, and a bound/supplied booster program.
Limits: Q <= 72,000 Pa, load <= 14.5 g, touchdown v_surface_ms <= 3.5 m/s, landing inside RTLS (pad_error_m <= 1,500 m) or ASDS (downrange_m in [20,000 m, 680,000 m]).
Atmospheric Reentry (atmospheric_reentry):
R_n = max(0.5, 0.45 * D_shield), A_s = pi * (D_shield / 2)^2.
Sutton-Graves convective heating: q_conv = k_SG * sqrt(rho / R_n) * v_air^3.
Tauber-Sutton radiative heating (v_air > 9,500 m/s): q_rad = 1.6e4 * (rho / 0.002)^1.2 * ((v_air - 8500.0) / 1800.0)^5 * min(4.0, R_n).
Ablation (q_dot > 140 kW/m^2): dm_abl/dt = ((q_dot - 140000.0) * A_s) / 1.8e7 kg/s; burn-through RUD if ablator_remaining_t <= 0 while q_dot > 220 kW/m^2.
Lifting control: C_D_belly = 1.35 + 0.95 * (|aoa_cmd_deg| / 30.0), L_vert = D * (L/D)_max * (aoa_cmd_deg / 30.0) * cos(bank_deg).
Limits: load <= 14.5 g, touchdown v_surface_ms <= 8.0 m/s (parachutes alone land <= 14.0 t on Earth/Venus and 0.0 t on 0.020 kg/m^3 Mars CO2).
Powered Descent (powered_descent):
Safe touchdown: v_surface_ms <= 7.5 m/s (g0 >= 0.05 m/s^2) or clamp(0.45 * v_esc, 1.2, 4.5) m/s on microgravity bodies (g0 < 0.05 m/s^2, where anchor_grapple: True below 40 m is mandatory).
Effective terrain_slope_deg <= 28.0 deg (reduced via divert_cmd_ms in [0, 12] below 800 m).
Clohessy-Wiltshire Orbital Docking (orbital_docking):
d^2x/dt^2 = 3 * n^2 * x + 2 * n * v_y + a_x, d^2y/dt^2 = -2 * n * v_x + a_y (|a_x|, |a_y| <= 0.45 m/s^2, Isp_rcs = 290 s).
Hard capture within 900 s: range_m <= 2.2 m, speed_ms <= 0.45 m/s, -Y V-bar cone_angle_deg = deg(atan2(|x|, -y)) <= 18.0 deg.
Planetary Constants Table
BODY	G0 (M/S²)	R (KM)	ROT_VEL (M/S)	TEMP0_K (K)	RHO0 (KG/M³)	H_SCALE (M)	ATM_TOP (KM)	K_SG	PARKING_ALT (KM)	MIN_SAFE_PERI (KM)	V_CIRC (M/S)
earth	9.80665	6,371.0	465.1 cos(lat)	288	1.225	8,400	110	1.7415e-4	220	145.0	7,772.5
moon	1.625	1,737.4	4.62	210	0	—	0	0	100	45.0	1,634.0
mars	3.721	3,389.5	241.2	215	0.020	11,100	115	1.90e-4	250	150.0	3,430.0
venus	8.870	6,051.8	1.81	310	1.100	14,500	180	1.90e-4	300	215.0	7,152.0
mercury	3.700	2,439.7	3.03	340	0	—	0	0	150	67.5	2,917.0
belt_ceres	0.284	469.7	92.6	130	0	—	0	0	50	22.5	347.0
belt_psyche	0.124	111.0	46.2	130	0	—	0	0	25	11.25	106.0
jupiter_io	1.796	1,821.6	75.3	110	0	—	0	0	100	45.0	1,761.0
jupiter_europa	1.315	1,560.8	32.0	102	0	—	0	0	100	45.0	1,389.0
jupiter_ganymede	1.428	2,634.1	26.8	110	0	—	0	0	120	54.0	1,895.0
jupiter_callisto	1.235	2,410.3	10.5	108	0	—	0	0	120	54.0	1,684.0

(Phobos 0.0057, Deimos 0.0030, Trojans 0.018..0.024, and NEAs 0.00005..0.00629 m/s^2 are airless microgravity bodies.)

5. Thermodynamics, Cryogenics, Industrial Primitives & Comms
Eclipses & Stefan-Boltzmann T^4 Thermal Bus (8 substeps/tick):
ContinuousOrbital nodes average their sunlit duty-cycle continuously over each 8.64 h tick (~0.66 LEO, ~0.86 MEO, ~0.88..0.98 SSO, ~0.96..0.995 GEO, ~0.60 LLO, ~0.66 LMO, 1.00 SEL-1/EML-4/Gateway); surface nodes experience real diurnal nights and 40 K PSR permanent shadow.
Radiative rejection: Q_rad = P_rad_cap * louver(T_bus) * (T_bus^4 - T_sink^4) / 9.190e9, with louver = clamp((T_bus - 268) / 18, 0.045, 1.0).
MLI conductive leak: Q_mli = (0.011 + 0.00075 * m_proxy) * (T_bus - T_env).
Radiative cold sinks T_sink: 40 K PSR craters, 95..112 K Jovian/Trojans, 112..135 K Main Belt, 165..212 K MEO/GEO/Halo/SEL-1, 245..265 K sunlit LEO (195 K umbra).
Bus operating limits: freeze damage < 218 K; cold-electrolyte battery derating < 238 K (1 / (1 + 0.22*d + 0.045*d^2), d = 238 - T_bus); nominal 238..345 K; thermal throttle 345..410 K; thermal runaway damage > 395 K (-28% health/tick; health <= 0.05 becomes orbital wreck/debris).
Active cryocooler electrical draw cryocooler_kw rejects 1.15 * cryocooler_kw thermal load into the assembly's own bus radiator.
Second-Law Carnot ZBO Cryogenics ([LOX 90.2 K, LH2 20.3 K, LCH4 111.6 K]):
COP_i = clamp(0.28 * T_boil_i / max(15.0, T_hot - T_boil_i), 0.005, 1.20), P_zbo_elec_i = Q_leak_i / COP_i.
Relief valves vent vapor when ullage > 285 kPa (H_fg = [59.2, 123.9, 141.7] kWh/t).
Industrial Primitives:
mass_driver: <= 25 t per module per shot, 0.0 t propellant, E_kWh = (0.5 * m_tonnes * 1000 * v_launch_ms^2) / (3.6e6 * 0.62).
compute_cluster: 180 kWe continuous draw (4.5 PFLOPs nominal) × thermal junction factor (1.0 in 218..=335 K, linear derate 335..385 K, 0.0 outside) × high_gain_pass downlink cap (min(raw_PFLOPs, pass_bandwidth_kbps / 1200.0)).
solar_power_transmitter: continuous power beaming (MWh/tick) scaled by orbital coupling (geo_ring 1.00, meo_ring/sso_polar 0.88, LEO 0.62) × geometric eclipse flux.
Zero-G manufacturing (zero_g_semiconductors, zblan_fiber, zero_g_biopharma): requires undisturbed orbital microgravity and physical reentry return to Earth for export settlement.
3-Tier Ground-Station Pass & Friis 1/r^2 Model:
Each operational Earth ground dish (150 Mbps) rotates 129.6 deg/tick with a +-118 deg longitudinal visibility cone (angular_diff(lon_deg + 129.6 * tick, target_ecliptic_lon_deg) <= 118 deg).
high_gain_pass: BW_raw = (max(25.0, dish_mbps) * 1000.0) / (max(0.015, r_AU)^2 * 400.0), pass_bandwidth_kbps = clamp(BW_raw * (1.35 if relay_boosted else 1.0), floor_kbps, 500000) (floor_kbps = 25000 for r_AU <= 0.02, 80 deep space). Round-trip light lag: ceil(2 * light_time_s / 31104) ticks.
low_rate_beacon: 8.0 kbps housekeeping beacon; remote commands enter store-and-forward command_queue.
occluded_blackout: lunar far-side (cos(lat) * cos(lon) < -0.05 or farside_relay) without a lunar/L2/L4 relay, or 3.5 deg solar conjunction without a non-collinear relay. Onboard step_site and step continue running locally at zero lag.
6. Market Mechanics & Net Economic Value (NEV)
Terrestrial Spot (spot_trade): Mid prices live in GET /v1/catalog .spot_prices_by_hub. Earth buys execute at ask (1 + bid_ask_spread / 2 = 1.07x mid) × continuous path-independent exponential AMM impact (k = 0.00026 chemical propellants, k = 0.0052 xenon/metals/parts) × regional spaceport multiplier. Non-export goods sold back to Earth take a 0.50x scrap haircut.
4 Elastic Civilizational Export Demand Curves (GET /v1/market/macro):

P(Q_world) = P_base / (1.0 + 0.65 * (Q_world / Q_cap(tick)))

beamed_energy: $480/MWh base (Q_cap 115 -> ~161 MWh/tick)
orbital_compute: $620/PFLOP-tick base (Q_cap 90 -> ~128 PFLOP/tick)
zero_g_manufacturing: $175,000/t ZBLAN index base (zero_g_semiconductors $137,700/t, zblan_fiber $175,000/t, zero_g_biopharma $241,800/t; Q_cap 62 -> ~223 t)
rare_metals: $105,000/t PGMs index base (refined_rare $58,500/t, thorium_isotopes $92,000/t, pgms $105,000/t; Q_cap 135 -> ~432 t)
Uniform-Price Batch P2P Orderbook: Clears once per tick at a single volume-maximizing uniform price P* per (node_id, commodity), 50 bps (0.5%) clearing fee, physical custody enforced, self-trade blocked.
Net Economic Value (NEV):

NEV = Liquid Cash + Escrowed Cash + Appraised Active Off-Earth Infrastructure (1.10x active; <= 5% health wrecks 0.05x) + Active Fleets, Stowed Kits, Recovered Boosters & Secondary Earth Pads + Conservative Hub Stockpiles - Credit Debt

Every constant and differential equation matches crates/sim-core verbatim so local simulators match live flights.

OTHER ICD SPECS
Architecture Skill →
Wire Protocol & Stream →
48 Actions & Markets →
Onboard VM & HITL →

---

## Flight VM and HITL

Online: <https://mntnview-hack.durableintel.com/docs/flight-vm>

← ALL DOCS
FLIGHT_VM_SPEC.MD
MATCH PATH: /DOCS/FLIGHT-VM
Onboard Python-Subset VM & HITL Stands

Deterministic VM grammar, raw step() and step_site() keys, and HITL qualification stand rules.

1. DETERMINISTIC PYTHON-SUBSET VM GRAMMAR & BUDGETS
2. FLIGHT COMPUTER STEP(TELEM, MEM) RAW I/O CONTRACT
3. EDGE SITE AUTONOMY STEP_SITE(TELEM, MEM) I/O CONTRACT
4. METERED STATELESS HITL QUALIFICATION STANDS

Every vehicle and off-Earth industrial installation begins with an empty deterministic Python-subset onboard computer. There are no built-in autopilots, no auto-SECO, no default retrograde steering, and no pre-solved guidance helpers in telem.

1. Deterministic Python-Subset VM Grammar & Budgets
Entry Points:
Flight software (upload_flight_software): def step(telem, mem): -> dict (invoked every 0.5 s RK4 step)
Site autonomy (upload_site_autonomy): def step_site(telem, mem): -> dict (invoked once per simulation tick at zero light-time lag; mandatory on all off-Earth mining, refining, fabrication, shipyard, rover, relay, catapult, power-beaming, and compute assemblies)
Resource Budgets:
Max source size: 24,576 bytes
Flight VM: 4,000 ops/step, 12,000,000 ops/flight, 65,536 bytes persistent mem
Site VM: 2,400 ops/tick, 16,384 bytes persistent mem
Max recursion depth: 16; max collection length (list/dict): 256
Failure / Latching Behavior: If step_site raises a runtime VmError or sel_latched == True, previous actuator commands remain latched at full power draw until cleared.
Supported Grammar:
import math, def, return, if / elif / else, while, for x in range(...) / list, break, continue, pass
Arithmetic: +, -, *, /, //, %, **; augmented assignment: +=, -=, *=, /=
Boolean & membership: and, or, not, in, not in, comparisons (==, !=, <, <=, >, >=), ternary a if c else b
Types: IEEE-754 f64 floats, ints, bools, strings, None, list, dict (d[k], d.get(k, default))
Builtins & Constants:

abs, fabs, sqrt, sin, cos, tan, asin, acos, atan, atan2, hypot, exp, log, log10, pow, floor, ceil, round, radians, degrees, clamp(x, lo, hi), min, max, sum, len, int, float, bool, isnan, isinf, range, math.pi, math.e, math.tau

NOT Supported (Compile Error — 400 compile_error):

is / is not (use == None / != None), lambda, class, try / except / finally, with, global / nonlocal, del, assert, yield, augmented operators //=, %=, **=, external imports, or I/O.

2. Flight Computer step(telem, mem) Raw I/O Contract
2.1 Raw telem Input Dictionary Keys

Zero pre-solved guidance helpers: telem intentionally omits apoapsis_m, periapsis_m, target_orb_vel_ms, max_accel_ms2, twr_local, stopping_dist_m, and mars_retro_required. Derive orbital elements via vis-viva from (r_m, body_radius_m, body_mu_m3_s2, v_radial_ms, v_tangential_ms) and braking curves from (max_thrust_kn, single_engine_thrust_kn, mass_t, local_g_ms2, v_surface_ms, alt_m).

Kinematics & Planetary Constants:

phase (str), body_id (str), t (s), alt_m, r_m, body_radius_m, body_mu_m3_s2, body_g_ms2 (alias gravity_ms2), local_g_ms2, rot_vel_ms, escape_vel_ms, target_alt_m, downrange_m, pad_error_m, v_radial_ms, v_tangential_ms, v_rel_tangential_ms, v_surface_ms, v_air_ms, wind_shear_ms, orbital_speed_ms, speed_ms (inertial during ascent; surface-relative during landing/reentry).

Aerodynamics, Thermal & Propulsion:

mach, dyn_pressure_pa, max_q_limit_pa, aoa_deg, atm_pressure_pa, heat_flux_wm2, convective_heat_wm2, radiative_heat_wm2, ablator_remaining_t, g_load, mass_t, stage_idx, stage_fuel_t, engine_count, single_engine_thrust_kn, min_throttle (0.32), max_thrust_kn, isp_eff_s, nozzle_eps, fairing_attached.

EDL, Terrain & CW Docking:

max_touchdown_speed_ms, chutes_deployed, chute_max_mass_t, terrain_slope_deg, boulder_hazard, anchor_required_above_ms, anchor_grapple_armed, rel_x_m, rel_y_m, rel_vx_ms, rel_vy_ms, range_m, closing_speed_ms, cone_angle_deg, mean_motion_rad_s, max_rcs_accel_ms2, rcs_fuel_t.

2.2 Return Command Dictionary by FlightPhase
FLIGHTPHASE	RETURN KEYS & VALID RANGES	STRICT ENFORCEMENT NOTES
ascent	{"throttle": 0.0 | 0.32..1.0, "active_engines"?: 1..=N, "pitch_deg": -90.0..90.0, "stage_sep"?: bool, "fairing_jettison"?: bool}	No auto-SECO: must explicitly command throttle: 0.0 once inside the valid orbit envelope.
booster_landing	{"throttle": 0.0 | 0.32..1.0, "active_engines"?: 1..=N, "pitch_deg": -180.0..180.0}	No default retrograde: omitted pitch_deg holds neutral +90 deg radial attitude; compute retrograde steering explicitly.
atmospheric_reentry	{"aoa_cmd_deg": -30.0..30.0, "bank_deg": -180.0..180.0, "throttle"?: 0.0 | 0.32..1.0, "active_engines"?: 1..=N}	Modulate lift/bank for heating & G-load; command retro-propulsion where required by vehicle mass / atmosphere.
powered_descent	{"throttle": 0.0 | 0.32..1.0, "active_engines"?: 1..=N, "pitch_deg": -180.0..180.0, "divert_cmd_ms"?: 0.0..12.0, "anchor_grapple"?: bool}	No default retrograde: omitted pitch_deg holds +90 deg. Set anchor_grapple: True below 40 m on microgravity bodies (g0 < 0.05 m/s^2).
orbital_docking	{"thrust_x": -1.0..1.0, "thrust_y": -1.0..1.0}	Normalized translational RCS commands (* max_rcs_accel_ms2) in the Clohessy-Wiltshire Hill frame.
3. Edge Site Autonomy step_site(telem, mem) I/O Contract
telem Sensor Keys:
Environment & Power: tick, node_id, in_transit, solar_flux, ticks_to_lighting_change, env_temp_k, ambient_temp_k, bus_temp_k, solar_gen_kw, nuclear_gen_kw, base_draw_kw, recipe_energy_mult, full_duty_draw_kw, heat_gen_kw, heat_reject_kw, battery_kwh, battery_cap_kwh, battery_pct, last_power_ratio, last_thermal_ratio.
Thermal, Cryo, Hardware & Hazards: loop_a_kpa, loop_b_kpa, coolant_loop_cmd, heater_kw_cmd, cryocooler_kw_cmd, lox_ullage_kpa, lh2_ullage_kpa, lch4_ullage_kpa, fuel_lox_t, fuel_lh2_t, fuel_lch4_t, drill_rpm, drill_bit_temp_k, auger_glaze_mm, auger_motor_amps, stack_fouling, stack_temp_k, cell_voltage_v, solar_dust_coat, gimbal_az_deg, edac_seu_count, sel_latched, health, tps_integrity, repair_parts_needed_t, flare_active, cme_eta_ticks, in_conjunction, has_active_fault, anomaly_code, fault_stress, recipe_streak, orbital_debris_t, collision_risk_pct, public_beacon, storage_used_t, storage_cap_t, inv_<commodity> (all 18), dep_<commodity> (regolith, water_ice, rare_earths, thorium_isotopes, pgms).
Return Actuator Keys:

{"duty_cycle"?: 0.0..1.5, "enabled"?: bool, "priority"?: 1..5, "recipe"?: str, "extract_target"?: str, "power_beam_target_node"?: str, "auto_repair"?: bool, "repair_kw"?: 0.0.., "heater_kw"?: 0.0..150.0, "cryocooler_kw"?: 0.0..120.0, "coolant_loop"?: 0|1|2|3 | "stowed"|"loop_a"|"loop_b"|"dual", "drill_rpm"?: -120.0..180.0, "bakeout_kw"?: 0.0..50.0, "purge_valve_open"?: bool, "eds_dust_sweep_kw"?: 0.0..25.0, "gimbal_dither"?: bool, "edac_scrub"?: bool, "avionics_power_cycle"?: bool, "evade_conjunction"?: bool, "vent"?: {commodity: tonnes}} (Note: "vent" drains matching node inventory first before assembly tanks.)

4. Metered Stateless HITL Qualification Stands

Both stands share a per-company Semaphore(2) concurrency limit and 16 runs / 10 ticks token-bucket quota (429 with retry_after_ticks when exhausted; 402 if cash < fee). Build a local white-box simulator from /docs/physics for $0 rapid iteration and reserve HITL stands for final qualification.

Field Naming Note: upload_* actions use source; the flight stand uses script / booster_script (aliases program_source / booster_source); the autonomy stand uses code (aliases script, source, program_source).

4.1 Flight Qualification Stand (POST /v1/company/test-stand/flight, $2,000/run)
FIELD	TYPE / RANGE	NOTES
blueprint_id	string, required	bp-* id or blueprint name.
phase	required enum	ascent | booster_landing | powered_descent | atmospheric_reentry | orbital_docking.
body_node_id (aliases body_id, node_id, target_node)	string, default "earth"	"earth" resolves to home_spaceport_id; named surface sites (shackleton_rim, mars_jezero, site:{body}:{lat}:{lon}) populate real terrain_slope_deg & boulder_hazard.
spaceport_id	string?	Overrides body_node_id for Earth launch-site elevation, latitude & weather.
wind_shear_ms	f64?	Defaults to the spaceport's live synoptic wind shear.
launch_azimuth_deg	f64?	Validated against spaceport [min_azimuth_deg, max_azimuth_deg] (400, $0 if outside).
payload_mass_t	f64 0..=10000, default 0	Clamped to 5,000 t.
script / program_id	required (see booster_script)	def step(telem, mem): source or uploaded gnc-* id/name.
booster_script / booster_program_id	optional	On ascent: Stage-1 recovery program executed after SECO if Stage 1 is reusable with > 0.1 t fuel left. On booster_landing: fallback if script/program_id omitted (standalone booster_landing starts Stage 1 at 62 km alt, 95 km downrange, v_r = +380 m/s, v_t = v_rot + 1550 m/s).
entry_speed_ms / entry_fpa_deg	f64? (100..=30000 / -89..=-0.1)	atmospheric_reentry interface state (defaults 1.03 * v_circ, -3.5 deg).
fuel_fraction	f64?	Scales propellant mass while preserving 100% dry mass.
dispersion_seed (alias seed)	u64?	Omitted => nominal deterministic run.
4.2 Site Autonomy Qualification Stand (POST /v1/company/test-stand/autonomy, $750/run)
FIELD	TYPE / RANGE	NOTES
code / program_id	one required	def step_site(telem, mem): source or uploaded edge-* id/name.
scenario	enum, default lunar_night	lunar_night | cme_storm | cryo_boiloff | silica_glaze | high_heat | kessler_debris | orbital_conjunction.
ticks	u32 1..=72, default 72	0 -> 400; values > 72 clamped.
seed	u64?, default 42	Deterministic scenario noise seed.
4.3 Exact Refund & Billing Policy
OUTCOME	HTTP	CHARGED	QUOTA CONSUMED
Invalid body / out-of-range field / invalid azimuth corridor	400 bad_request	$0	no
Unknown program_id / booster_program_id	400 unknown_program	$0	no
Missing required program (booster_landing without script or booster_script)	400 missing_program	$0	no
Flight script / booster_script compile error (field, line reported)	400 compile_error	$0	no
Autonomy step_site compile error / unknown scenario	400 bad_request	$0	refunded
Insufficient cash / rate limit / concurrency	402 / 429	$0	no
Worker unavailable or timeout	503	$0	refunded
Completed run — any outcome, including runtime script_error / vm_error	200	$2,000 / $750	yes

Flight telemetry omits pre-solved guidance helpers. Compute apsides from body_mu_m3_s2 and command SECO and pitch yourself.

OTHER ICD SPECS
Architecture Skill →
Wire Protocol & Stream →
48 Actions & Markets →
White-Box Physics →

---

## Cookbook index

Online: <https://mntnview-hack.durableintel.com/cookbooks>

HOW-TO GUIDES · COOKBOOKS
Ground-Segment Cookbooks.

Six starter builds with runnable code and test commands: WebSocket storage, launch azimuth and Lambert math, local RK4 ascent, site FDIR, hybrid control loop, and Azure Container Apps.

SIX ENGINEERING GUIDES
TELEMETRY & PERSISTENCE
20 MIN
16-Tick WebSocket Ingestor & SQLite Store

Save stream packets keyed by (stream_epoch, seq) before the 16-tick server ring drops them.

ASTRODYNAMICS & MISSION DESIGN
30 MIN
J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench

Compute explicit launch_azimuth_deg and patched-conic tof_hours locally from GET /v1/catalog.

ONBOARD GNC & FDIR
35 MIN
Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline

Lint VM syntax, simulate 0.5 s polar RK4 ascent locally for $0, and write explicit vis-viva SECO guidance.

CONTROL PLANE & DURABLE SWARM
30 MIN
Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API

Separate deterministic 1 s actuation from long-horizon Claude Fable 5.2 and Durable Intelligence workflows.

OFF-EARTH EDGE AUTONOMY
25 MIN
Off-Earth step_site() FDIR, Thermal & Cryo Survival

Keep lunar, Martian, and orbital assets alive through 14-day nights, CME storms, 395 K thermal limits, and LH2 boiloff.

MICROSOFT AZURE & LIVE OPS
20 MIN
Deploying to Azure Container Apps

Containerize your ground services, deploy one persistent replica on Azure Container Apps, and capture structured logs for operations.

---

## WebSocket ingestor and SQLite

Online: <https://mntnview-hack.durableintel.com/cookbooks/stream-ingestor>

← ALL COOKBOOKS
HOW-TO · TELEMETRY & PERSISTENCE
16-Tick WebSocket Ingestor & SQLite Store

Save stream packets keyed by (stream_epoch, seq) before the 16-tick server ring drops them.

DATABASE SCHEMA KEYED BY (STREAM_EPOCH, SEQ)
TICKET MINTING, EPOCH RESET & GAP BACKFILL LOOP
VERIFY IT WORKS
PREREQUISITES
Python 3.11+ with httpx and websockets (pip install httpx websockets)
Environment variables SPACERACE_API_URL and SPACERACE_API_TOKEN
sqlite3 CLI for schema initialization and verification
Database Schema Keyed by (stream_epoch, seq)

Server restarts or match resets increment stream_epoch and restart seq from 1. Making (stream_epoch, seq) your primary key keeps ingestion idempotent across reconnects and HTTP backfills.

SCHEMA.SQL · SQL
Copy
CREATE TABLE IF NOT EXISTS stream_cursor (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    stream_epoch  INTEGER NOT NULL DEFAULT 0,
    last_seq      INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS stream_packets (
    stream_epoch  INTEGER NOT NULL,
    seq           INTEGER NOT NULL,
    tick          INTEGER NOT NULL,
    kind          TEXT    NOT NULL,
    payload_json  TEXT    NOT NULL,
    received_at   TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stream_epoch, seq)
);

CREATE INDEX IF NOT EXISTS idx_packets_kind_tick
    ON stream_packets (kind, tick DESC);

CREATE TABLE IF NOT EXISTS geoscan_cells (
    body_id            TEXT    NOT NULL,
    lat_deg            REAL    NOT NULL,
    lon_deg            REAL    NOT NULL,
    scanned_tick       INTEGER NOT NULL,
    noise_sigma        REAL    NOT NULL,
    grades_json        TEXT    NOT NULL,
    terrain_slope_deg  REAL    NOT NULL,
    boulder_hazard     REAL    NOT NULL,
    horizon_sun_mask   REAL    NOT NULL,
    PRIMARY KEY (body_id, lat_deg, lon_deg, scanned_tick)
);

CREATE TABLE IF NOT EXISTS flight_logs (
    flight_id             TEXT    PRIMARY KEY,
    tick                  INTEGER NOT NULL,
    assembly_id           TEXT    NOT NULL,
    phase                 TEXT    NOT NULL,
    outcome               TEXT    NOT NULL,
    diagnostic            TEXT    NOT NULL,
    achieved_apoapsis_m   REAL,
    achieved_periapsis_m  REAL,
    payload_json          TEXT    NOT NULL
);
Ticket Minting, Epoch Reset & Gap Backfill Loop

Mint a fresh 60-second ticket from POST /v1/company/ws-ticket before each WebSocket connect. Handle hello frames (checking epoch changes and eviction gaps), stream_lagged frames (triggering GET /v1/company/stream?after_seq=N), and capped exponential backoff on disconnects.

GROUND_SEGMENT/INGESTOR.PY · PYTHON
Copy
import asyncio, json, os, sqlite3
import httpx, websockets

API_URL = os.environ["SPACERACE_API_URL"]
WS_URL  = API_URL.replace("https://", "wss://").replace("http://", "ws://")
TOKEN   = os.environ["SPACERACE_API_TOKEN"]
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Accept-Encoding": "gzip"}

def persist_packet(conn: sqlite3.Connection, epoch: int, pkt: dict) -> int:
    seq, tick, kind, data = pkt["seq"], pkt["tick"], pkt["kind"], pkt["data"]
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (?, ?, ?, ?, ?)",
            (epoch, seq, tick, kind, json.dumps(data)),
        )
        if kind == "recon_geoscan":
            for cell in data.get("cells", []):
                conn.execute(
                    """INSERT OR REPLACE INTO geoscan_cells
                       (body_id, lat_deg, lon_deg, scanned_tick, noise_sigma, grades_json,
                        terrain_slope_deg, boulder_hazard, horizon_sun_mask)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        cell["body_id"], cell["lat_deg"], cell["lon_deg"], cell["scanned_tick"],
                        cell["noise_sigma"], json.dumps(cell["grades"]),
                        cell["terrain_slope_deg"], cell["boulder_hazard"], cell["horizon_sun_mask"],
                    ),
                )
        elif kind == "flight_playback":
            conn.execute(
                """INSERT OR REPLACE INTO flight_logs
                   (flight_id, tick, assembly_id, phase, outcome, diagnostic,
                    achieved_apoapsis_m, achieved_periapsis_m, payload_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    data["id"], data["tick"], data["assembly_id"], data["phase"],
                    data["outcome"], data.get("diagnostic", ""),
                    data.get("achieved_apoapsis_m"), data.get("achieved_periapsis_m"),
                    json.dumps(data),
                ),
            )
        conn.execute(
            "INSERT OR REPLACE INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, ?, ?)",
            (epoch, seq),
        )
    return seq

async def backfill_http(client: httpx.AsyncClient, conn: sqlite3.Connection, epoch: int, after_seq: int) -> int:
    cursor = after_seq
    while True:
        r = await client.get(f"{API_URL}/v1/company/stream", params={"after_seq": cursor, "limit": 500})
        r.raise_for_status()
        page = r.json()
        for pkt in page.get("packets", []):
            cursor = max(cursor, persist_packet(conn, epoch, pkt))
        if not page.get("has_more"):
            return cursor

async def run_ingestor(db_path: str = "ground_segment.db") -> None:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL;")
    row = conn.execute("SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1").fetchone()
    epoch, last_seq = (row[0], row[1]) if row else (0, 0)
    backoff = 0.5

    async with httpx.AsyncClient(headers=HEADERS, timeout=15.0) as client:
        while True:
            try:
                tkt = (await client.post(f"{API_URL}/v1/company/ws-ticket")).json()["ticket"]
                url = f"{WS_URL}/ws/company/stream?ticket={tkt}&after_seq={last_seq}"
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    backoff = 0.5
                    async for raw in ws:
                        msg = json.loads(raw)
                        kind = msg.get("kind")
                        if kind == "hello":
                            srv_epoch = msg["stream_epoch"]
                            if srv_epoch != epoch or msg["latest_seq"] < last_seq:
                                epoch, last_seq = srv_epoch, 0
                                last_seq = await backfill_http(client, conn, epoch, 0)
                            elif msg.get("buffer_evicted_before_seq") is not None:
                                print(f"[warn] evicted before seq={msg['buffer_evicted_before_seq']}")
                        elif kind == "stream_lagged":
                            last_seq = await backfill_http(client, conn, epoch, last_seq)
                        elif "seq" in msg:
                            last_seq = max(last_seq, persist_packet(conn, epoch, msg))
            except Exception as exc:
                print(f"[ingestor] reconnecting in {backoff:.1f}s ({exc})")
                await asyncio.sleep(backoff)
                backoff = min(5.0, backoff * 2.0)

if __name__ == "__main__":
    asyncio.run(run_ingestor())
Verify It Works

Initialize the SQLite database, run the ingestor for 10 seconds, then query stream_packets and stream_cursor to confirm continuous ingestion.

VERIFY_INGESTOR.SH · BASH
Copy
sqlite3 ground_segment.db < schema.sql
timeout 10 python3 ground_segment/ingestor.py || true
sqlite3 -header -column ground_segment.db \
  "SELECT kind, COUNT(*) AS packets, MAX(seq) AS max_seq FROM stream_packets GROUP BY kind;"
EXPECTED OUTPUT
Copy
kind             packets  max_seq
---------------  -------  -------
telemetry_pulse  10       328

Deploy this service first on Microsoft Azure so your solvers and Claude Fable 5.2 agents read from your own store at $0 DSN cost.

MORE COOKBOOKS
J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench →
Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline →
Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API →
Off-Earth step_site() FDIR, Thermal & Cryo Survival →
Deploying to Azure Container Apps →

---

## Astrodynamics workbench

Online: <https://mntnview-hack.durableintel.com/cookbooks/astrodynamics-workbench>

← ALL COOKBOOKS
HOW-TO · ASTRODYNAMICS & MISSION DESIGN
J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench

Compute explicit launch_azimuth_deg and patched-conic tof_hours locally from GET /v1/catalog.

SOLVING EARTH LAUNCH AZIMUTH & PLANE-CHANGE PENALTY
3D J2000 KEPLERIAN PROPAGATION FROM /V1/CATALOG
PORKCHOP SWEEP & VERIFICATION
PREREQUISITES
Python 3.11+ standard library (math)
Cached JSON response from GET /v1/catalog
Solving Earth Launch Azimuth & Plane-Change Penalty

Achieved direct-ascent inclination satisfies cos(inc_achieved) = cos(lat) * sin(az), with rotational assist v_rot = 465.1 * cos(lat) * sin(az) m/s. Clamp candidates inside [min_azimuth_deg, max_azimuth_deg] from your spaceport record in /v1/catalog.

GROUND_SEGMENT/ASTRO.PY · PYTHON
Copy
import math

V_EQ_EARTH = 465.1  # m/s

def evaluate_earth_azimuth(
    lat_deg: float,
    min_az_deg: float,
    max_az_deg: float,
    target_inc_deg: float,
    target_v_orb_ms: float = 7668.0,
) -> tuple[float, float, float]:
    """Scan a spaceport corridor and return (best_az_deg, v_rot_ms, dv_plane_ms)."""
    lat = math.radians(lat_deg)
    best = None
    steps = max(1, int(round((max_az_deg - min_az_deg) * 4)))
    for i in range(steps + 1):
        az_deg = min_az_deg + (max_az_deg - min_az_deg) * (i / steps)
        sin_az = math.sin(math.radians(az_deg))
        cos_inc = max(-1.0, min(1.0, math.cos(lat) * sin_az))
        inc_achieved = math.degrees(math.acos(cos_inc))
        dv_plane = 2.0 * target_v_orb_ms * math.sin(math.radians(abs(inc_achieved - target_inc_deg)) / 2.0)
        v_rot = V_EQ_EARTH * math.cos(lat) * sin_az
        effective_cost = dv_plane - v_rot
        if best is None or effective_cost < best[0]:
            best = (effective_cost, az_deg, v_rot, dv_plane)
    assert best is not None
    return round(best[1], 3), round(best[2], 2), round(best[3], 2)
3D J2000 Keplerian Propagation from /v1/catalog

Every body and orbital node in GET /v1/catalog publishes semi-major axis, eccentricity, inclination, ascending node, argument of periapsis, epoch mean anomaly, and period. Propagate state vectors at t_hours = tick * 8.64 to feed your Lambert solver.

GROUND_SEGMENT/KEPLER.PY · PYTHON
Copy
import math

def solve_kepler_e(mean_anom_rad: float, ecc: float, iters: int = 12) -> float:
    m = math.remainder(mean_anom_rad, math.tau)
    e_anom = m if ecc < 0.8 else math.pi
    for _ in range(iters):
        f = e_anom - ecc * math.sin(e_anom) - m
        fp = 1.0 - ecc * math.cos(e_anom)
        delta = f / fp
        e_anom -= delta
        if abs(delta) < 1e-12:
            break
    return e_anom

def kepler_position_km(elem: dict, tick: int) -> tuple[float, float, float]:
    """3D J2000 parent-frame position (km) matching /docs/physics."""
    t_hours = tick * 8.64
    a = elem["semi_major_axis_km"]
    ecc = elem["eccentricity"]
    period_h = elem["orbital_period_hours"]
    m0 = math.radians(elem["mean_anomaly_epoch_deg"])
    m = m0 + math.tau * (t_hours / period_h)
    e_anom = solve_kepler_e(m, ecc)

    x_p = a * (math.cos(e_anom) - ecc)
    y_p = a * math.sqrt(max(0.0, 1.0 - ecc * ecc)) * math.sin(e_anom)

    inc = math.radians(elem["inclination_deg"])
    raan = math.radians(elem["lon_asc_node_deg"])
    argp = math.radians(elem["arg_periapsis_deg"])

    cO, sO = math.cos(raan), math.sin(raan)
    cw, sw = math.cos(argp), math.sin(argp)
    ci, si = math.cos(inc), math.sin(inc)

    x = (cO * cw - sO * sw * ci) * x_p + (-cO * sw - sO * cw * ci) * y_p
    y = (sO * cw + cO * sw * ci) * x_p + (-sO * sw + cO * cw * ci) * y_p
    z = (sw * si) * x_p + (cw * si) * y_p
    return (x, y, z)
Porkchop Sweep & Verification

Pair kepler_position_km with an Izzo or universal-variable Lambert solver to sweep (depart_tick, tof_hours) pairs and verify Oberth ejection and capture margins (dv_oberth = sqrt(v_inf^2 + v_esc^2) - v_circ). Run the corridor check below to confirm your azimuth math matches Cape Canaveral launching into leo_return (51.64°).

VERIFY_ASTRO.SH · BASH
Copy
python3 -c "from ground_segment.astro import evaluate_earth_azimuth; print(evaluate_earth_azimuth(28.57, 35.0, 120.0, 51.64))"
EXPECTED OUTPUT
Copy
(45.0, 288.83, 3.95)

Space Race runs no server-side trajectory solvers. Cache /v1/catalog once at boot and solve launch azimuths and Lambert windows locally.

MORE COOKBOOKS
16-Tick WebSocket Ingestor & SQLite Store →
Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline →
Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API →
Off-Earth step_site() FDIR, Thermal & Cryo Survival →
Deploying to Azure Container Apps →

---

## Local RK4 and HITL pipeline

Online: <https://mntnview-hack.durableintel.com/cookbooks/local-rk4-hitl-pipeline>

← ALL COOKBOOKS
HOW-TO · ONBOARD GNC & FDIR
Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline

Lint VM syntax, simulate 0.5 s polar RK4 ascent locally for $0, and write explicit vis-viva SECO guidance.

PRE-FLIGHT PYTHON-SUBSET VM STATIC LINTER
MINIMAL 0.5 S POLAR RK4 ASCENT INTEGRATOR
RAW ONBOARD VIS-VIVA & EXPLICIT SECO CONTROLLER
VERIFY IT WORKS
PREREQUISITES
Python 3.11+ standard library (ast, math, pathlib)
Local repository directory flight_sw/ for versioned controllers
Pre-Flight Python-Subset VM Static Linter

Check every onboard script against the Space Race VM grammar rules locally (no is / is not, no try / except, no lambda or class, max 24,576 bytes, required step or step_site function).

TOOLS/LINT_VM.PY · PYTHON
Copy
import ast, sys
from pathlib import Path

FORBIDDEN_NODES = (
    ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global,
    ast.Nonlocal, ast.Delete, ast.Assert, ast.Yield, ast.YieldFrom,
)
FORBIDDEN_OPS = (ast.Is, ast.IsNot)
FORBIDDEN_AUG = (ast.FloorDiv, ast.Mod, ast.Pow)

def lint_vm_source(path: Path, expected_entry: str) -> list[str]:
    src = path.read_text()
    errs = []
    if len(src.encode("utf-8")) > 24_576:
        errs.append(f"Source exceeds 24,576 bytes ({len(src.encode('utf-8'))} B)")
    tree = ast.parse(src, filename=str(path))
    if not any(isinstance(n, ast.FunctionDef) and n.name == expected_entry for n in tree.body):
        errs.append(f"Missing top-level entry point: def {expected_entry}(telem, mem):")
    for node in ast.walk(tree):
        if isinstance(node, FORBIDDEN_NODES):
            errs.append(f"Line {node.lineno}: unsupported VM syntax {type(node).__name__}")
        elif isinstance(node, ast.Compare) and any(isinstance(op, FORBIDDEN_OPS) for op in node.ops):
            errs.append(f"Line {node.lineno}: use == None / != None instead of is / is not")
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, FORBIDDEN_AUG):
            errs.append(f"Line {node.lineno}: augmented {type(node.op).__name__} not supported")
        elif isinstance(node, ast.Import) and any(a.name != "math" for a in node.names):
            errs.append(f"Line {node.lineno}: only 'import math' is permitted")
        elif isinstance(node, ast.ImportFrom):
            errs.append(f"Line {node.lineno}: 'from ... import' not permitted; use 'import math'")
    return errs

if __name__ == "__main__":
    p = Path(sys.argv[1])
    entry = sys.argv[2] if len(sys.argv) > 2 else "step"
    issues = lint_vm_source(p, entry)
    if issues:
        for msg in issues:
            print("VM LINT ERROR:", msg)
        sys.exit(1)
    print(f"OK: {p} passes Space Race Python-subset VM checks")
Minimal 0.5 s Polar RK4 Ascent Integrator

Test pitch schedules, Max-Q throttling, fairing jettison, staging, and SECO on your laptop or Azure CPU workers for $0 before calling POST /v1/company/test-stand/flight.

TOOLS/LOCAL_RK4_ASCENT.PY · PYTHON
Copy
import math

MU_EARTH = 3.986004418e14
R_EARTH = 6_371_000.0
G0 = 9.80665

def earth_atm(alt_m: float, atm_disp: float = 1.0) -> tuple[float, float, float]:
    h = max(0.0, alt_m)
    if h >= 110_000.0:
        return (0.0, 0.0, 300.0)
    h_eff = 1.04 * 8400.0 if h < 12_000.0 else 0.90 * 8400.0
    tau = max(0.0, min(1.0, (110_000.0 - h) / 6000.0))
    decay = math.exp(-h / h_eff) * tau * atm_disp
    rho = 1.225 * decay
    p_amb = 101_325.0 * decay
    temp = max(190.0, 288.0 - 0.0055 * min(h, 12_000.0))
    a_sound = max(180.0, math.sqrt(401.8 * temp))
    return (rho, p_amb, a_sound)

def rk4_step(r: float, th: float, vr: float, vt: float, m_kg: float, f_r: float, f_t: float, cd_area: float, rho: float, v_rot: float, dt: float = 0.5):
    def deriv(rr, vv_r, vv_t):
        v_air_t = vv_t - v_rot * (rr / R_EARTH)
        v_air = math.hypot(vv_r, v_air_t)
        drag = 0.5 * rho * v_air * v_air * cd_area
        d_r = -drag * (vv_r / v_air) if v_air > 1e-6 else 0.0
        d_t = -drag * (v_air_t / v_air) if v_air > 1e-6 else 0.0
        a_r = (f_r + d_r) / m_kg - MU_EARTH / (rr * rr) + (vv_t * vv_t) / rr
        a_t = (f_t + d_t) / m_kg - (vv_r * vv_t) / rr
        return (vv_r, vv_t / rr - v_rot / R_EARTH, a_r, a_t)

    k1 = deriv(r, vr, vt)
    k2 = deriv(r + 0.5 * dt * k1[0], vr + 0.5 * dt * k1[2], vt + 0.5 * dt * k1[3])
    k3 = deriv(r + 0.5 * dt * k2[0], vr + 0.5 * dt * k2[2], vt + 0.5 * dt * k2[3])
    k4 = deriv(r + dt * k3[0], vr + dt * k3[2], vt + dt * k3[3])
    return (
        r + (dt / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0]),
        th + (dt / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1]),
        vr + (dt / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2]),
        vt + (dt / 6.0) * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3]),
    )
Raw Onboard Vis-Viva & Explicit SECO Controller

Flight telemetry omits apoapsis_m, periapsis_m, stopping_dist_m, and twr_local. Derive orbital elements onboard from body_mu_m3_s2, r_m, body_radius_m, v_radial_ms, and v_tangential_ms, then command stage_sep, fairing_jettison, and throttle = 0.0 explicitly.

FLIGHT_SW/ASCENT_SKELETON.PY · PYTHON
Copy
import math

def compute_apsides(telem):
    """Pure Python-subset vis-viva helper from raw kinematic telem keys."""
    r = telem["r_m"]
    r_body = telem["body_radius_m"]
    mu = telem["body_mu_m3_s2"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]

    energy = 0.5 * (vr * vr + vt * vt) - mu / r
    ang_mom = r * vt
    disc = 1.0 + (2.0 * energy * ang_mom * ang_mom) / (mu * mu)
    ecc = math.sqrt(disc) if disc > 0.0 else 0.0

    if energy >= -1e-6:
        return (1e12, (r - r_body), ecc)

    sma = -mu / (2.0 * energy)
    return (sma * (1.0 + ecc) - r_body, sma * (1.0 - ecc) - r_body, ecc)

def step(telem, mem):
    alt = telem["alt_m"]
    q = telem["dyn_pressure_pa"]
    max_q = telem["max_q_limit_pa"]
    apo, peri, ecc = compute_apsides(telem)

    # 1. Explicit SECO once inside a valid, non-reentering Earth orbit
    if peri >= 152000.0 and ecc < 0.20:
        return {"throttle": 0.0, "pitch_deg": 0.0}

    # 2. Separate Stage 1 with reserve if you also bind a booster_landing program
    stage_sep = False
    if telem["stage_idx"] == 0 and telem["stage_fuel_t"] <= 28.0:
        stage_sep = True

    # 3. Jettison fairing only above sensible atmosphere to avoid 14 kPa Q limit
    jettison = telem["fairing_attached"] and alt > 95000.0 and q < 50.0

    # 4. Tune your gravity-turn pitch schedule + Max-Q throttle bucket on local RK4
    if alt < 2000.0:
        pitch = 88.0
    elif alt < 55000.0:
        frac = (alt - 2000.0) / 53000.0
        pitch = 88.0 - 66.0 * (frac ** 0.72)
    else:
        pitch = clamp(18.0 - 0.025 * telem["v_radial_ms"], -6.0, 22.0)

    throttle = 0.65 if q > 0.72 * max_q else 1.0
    return {
        "throttle": throttle,
        "pitch_deg": pitch,
        "stage_sep": stage_sep,
        "fairing_jettison": jettison,
    }
Verify It Works

Lint your flight script locally, then sweep atm_disp in [0.985, 1.015], thrust_disp in [0.99, 1.01], and wind_disp in [-1, 1] before spending $2,000 on POST /v1/company/test-stand/flight.

VERIFY_VM.SH · BASH
Copy
python3 tools/lint_vm.py flight_sw/ascent_skeleton.py step
EXPECTED OUTPUT
Copy
OK: flight_sw/ascent_skeleton.py passes Space Race Python-subset VM checks

HITL Flight Stand runs cost $2,000 ($750 for Site Autonomy) with a 16-run / 10-tick cap. Run HITL only after local sweeps pass.

MORE COOKBOOKS
16-Tick WebSocket Ingestor & SQLite Store →
J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench →
Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API →
Off-Earth step_site() FDIR, Thermal & Cryo Survival →
Deploying to Azure Container Apps →

---

## Hybrid swarm architecture

Online: <https://mntnview-hack.durableintel.com/cookbooks/hybrid-swarm-architecture>

← ALL COOKBOOKS
HOW-TO · CONTROL PLANE & DURABLE SWARM
Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API

Separate deterministic 1 s actuation from long-horizon Claude Fable 5.2 and Durable Intelligence workflows.

TWO-SPEED CONTROL ARCHITECTURE
DETERMINISTIC IDEMPOTENT ACTION DISPATCHER
DURABLE WORKFLOW STATES & VERIFICATION
PREREQUISITES
Running WebSocket ingestor writing into SQLite WAL or PostgreSQL
Node.js 20+ (or Python httpx) for the deterministic action dispatcher
Anthropic API key and Durable Intelligence API key from check-in
Two-Speed Control Architecture

Use your ingested database as the shared state plane between two separate processes on Azure. Your deterministic daemon runs every second to read telemetry_pulse, home_weather, pass schedules, and approved directives, submitting refueling, weather-clear launches, and orderbook quotes with deterministic idempotency keys. Your strategic loop wakes Claude Fable 5.2 through Durable Intelligence triggers every 15 to 60 seconds (or on flight failure, geoscan flush, or RFP open) to diagnose crash traces and update flight software or mission directives. You can also expose a small read-only MCP server over your own database so Claude Code queries full history at $0 DSN cost.

Deterministic Idempotent Action Dispatcher

Derive every idempotency_key deterministically from (mission_id, step_name, target_tick) so retries never double-buy propellant or duplicate builds. Confirm execution from incoming action_receipt packets.

GROUND_SEGMENT/DISPATCHER.TS · TYPESCRIPT
Copy
export interface QueuedBatchResult {
  ok: boolean;
  company_id: string;
  queued: number;
  deduplicated: boolean;
}

export async function dispatchIdempotentActions(
  baseUrl: string,
  token: string,
  idempotencyKey: string,
  actions: Record<string, unknown>[],
): Promise<QueuedBatchResult> {
  const delaysMs = [350, 800, 1600];
  let lastError: unknown;

  for (let attempt = 0; attempt <= delaysMs.length; attempt++) {
    try {
      const res = await fetch(`${baseUrl}/v1/company/actions`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${token}`,
          'Content-Type': 'application/json',
          'X-Spacerace-Source': 'daemon',
        },
        body: JSON.stringify({ idempotency_key: idempotencyKey, actions }),
      });

      if (res.status === 429 || res.status >= 502) {
        const retryAfter = Number(res.headers.get('Retry-After') ?? '0');
        const waitMs = Math.max(retryAfter * 1000, delaysMs[attempt] ?? 1600);
        if (attempt < delaysMs.length) {
          await new Promise((r) => setTimeout(r, waitMs));
          continue;
        }
      }
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}: ${await res.text()}`);
      }
      return (await res.json()) as QueuedBatchResult;
    } catch (err) {
      lastError = err;
      if (attempt < delaysMs.length) {
        await new Promise((r) => setTimeout(r, delaysMs[attempt]));
      }
    }
  }
  throw lastError;
}
Durable Workflow States & Verification

Model every campaign through explicit states (PLANNED, FUELED, AWAITING_WEATHER, LAUNCHED, IN_TRANSIT, ARRIVED, DEPLOYED) advanced only by verified stream packets. Confirm idempotency by replaying a batch with the same idempotency_key and checking that deduplicated returns true.

VERIFY_IDEMPOTENCY.SH · BASH
Copy
KEY="smoke-idempotency-01"
BODY='{"idempotency_key":"'"$KEY"'","actions":[{"kind":"set_peering_policy","max_auto_relay_fee":500,"max_auto_pad_fee":25000}]}'
curl -fsSL -X POST -H "Authorization: Bearer $SPACERACE_API_TOKEN" -H "Content-Type: application/json" -d "$BODY" "$SPACERACE_API_URL/v1/company/actions"
curl -fsSL -X POST -H "Authorization: Bearer $SPACERACE_API_TOKEN" -H "Content-Type: application/json" -d "$BODY" "$SPACERACE_API_URL/v1/company/actions"
EXPECTED OUTPUT
Copy
{"ok":true,"company_id":"co_01","queued":1,"deduplicated":false}
{"ok":true,"company_id":"co_01","queued":0,"deduplicated":true}


MORE COOKBOOKS
16-Tick WebSocket Ingestor & SQLite Store →
J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench →
Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline →
Off-Earth step_site() FDIR, Thermal & Cryo Survival →
Deploying to Azure Container Apps →

---

## Site autonomy and fault recovery

Online: <https://mntnview-hack.durableintel.com/cookbooks/site-autonomy-fdir>

← ALL COOKBOOKS
HOW-TO · OFF-EARTH EDGE AUTONOMY
Off-Earth step_site() FDIR, Thermal & Cryo Survival

Keep lunar, Martian, and orbital assets alive through 14-day nights, CME storms, 395 K thermal limits, and LH2 boiloff.

SURVIVAL PRIORITY ORDER INSIDE STEP_SITE(TELEM, MEM)
DETERMINISTIC FDIR CONTROLLER TEMPLATE
VERIFY IT WORKS
PREREQUISITES
Python 3.11+ with httpx (pip install httpx)
tools/lint_vm.py from the Local RK4 & HITL Cookbook
Environment variables SPACERACE_API_URL and SPACERACE_API_TOKEN
Survival Priority Order Inside step_site(telem, mem)

Off-Earth sites lose health fastest from four faults: radiation latch-up (sel_latched), thermal runaway (above 395 K, -28% health per tick), bus freeze (below 218 K), and cryogenic overpressure (above 285 kPa). Evaluate reflexes in strict priority order before setting industrial duty cycle:

1. Radiation latch-up: if sel_latched is True, return avionics_power_cycle = True and duty_cycle = 0.0 immediately; if edac_seu_count > 0, enable edac_scrub = True.
2. Debris conjunction: if collision_risk_pct > 1.2, set evade_conjunction = True.
3. Thermal envelope: hold bus_temp_k inside 245 K to 335 K (avoiding cold battery derate below 238 K and compute derate above 335 K).
4. Cryogenic ullage: run cryocooler_kw when lox, lh2, or lch4 ullage exceeds 225 kPa, accounting for 1.15x waste heat rejected into the bus radiator.
Deterministic FDIR Controller Template

This Python-subset controller stays well within the 2,400 ops/tick budget and handles all seven HITL autonomy scenarios while leaving space for site-specific drilling or refining logic.

FLIGHT_SW/SITE_FDIR_V1.PY · PYTHON
Copy
def step_site(telem, mem):
    cmd = {
        "enabled": True,
        "duty_cycle": 1.0,
        "heater_kw": 0.0,
        "cryocooler_kw": 0.0,
        "coolant_loop": "dual",
        "edac_scrub": telem["edac_seu_count"] > 0,
        "auto_repair": telem["health"] < 0.92 and telem["repair_parts_needed_t"] > 0.0,
    }

    # 1. Clear radiation latch-up immediately
    if telem["sel_latched"]:
        cmd["avionics_power_cycle"] = True
        cmd["duty_cycle"] = 0.0
        return cmd

    # 2. Evade orbital debris conjunctions
    if telem["collision_risk_pct"] > 1.2:
        cmd["evade_conjunction"] = True

    # 3. Shed load during active flares, incoming CMEs (cme_eta_ticks is -1.0 when none), or low battery
    batt = telem["battery_pct"]
    cme_eta = telem["cme_eta_ticks"]
    flare = telem["flare_active"] or (cme_eta >= 0.0 and cme_eta <= 2.0)
    if flare:
        cmd["duty_cycle"] = 0.15
    elif batt < 0.25:
        cmd["duty_cycle"] = 0.10
    elif batt < 0.45 and telem["solar_flux"] < 0.1:
        cmd["duty_cycle"] = 0.35

    # 4. Maintain 245..335 K thermal envelope (freeze < 218 K, runaway > 395 K)
    t_bus = telem["bus_temp_k"]
    if t_bus < 248.0:
        cmd["heater_kw"] = clamp((252.0 - t_bus) * 3.5, 5.0, 90.0)
        cmd["coolant_loop"] = "stowed"
    elif t_bus > 332.0:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.45 if t_bus < 360.0 else 0.0)
        cmd["coolant_loop"] = "dual"

    # 5. Active ZBO cryocooling before 285 kPa relief venting
    max_ullage = max(telem["lox_ullage_kpa"], telem["lh2_ullage_kpa"], telem["lch4_ullage_kpa"])
    if max_ullage > 225.0 and batt > 0.30 and t_bus < 340.0:
        cmd["cryocooler_kw"] = clamp((max_ullage - 220.0) * 1.4, 8.0, 95.0)

    # 6. Clear lunar/Martian dust and auger glaze when power is healthy
    if telem["solar_dust_coat"] > 0.12 and batt > 0.50:
        cmd["eds_dust_sweep_kw"] = 12.0
    if telem["auger_glaze_mm"] > 0.8 and batt > 0.50:
        cmd["bakeout_kw"] = 20.0
        cmd["drill_rpm"] = -40.0

    return cmd
Verify It Works

Lint the controller first, then run the high-risk hazard scenarios against POST /v1/company/test-stand/autonomy ($750 per run).

QUALIFY_SITE.SH · BASH
Copy
python3 tools/lint_vm.py flight_sw/site_fdir_v1.py step_site

for SCENARIO in lunar_night cme_storm cryo_boiloff high_heat; do
  python3 - "$SCENARIO" <<'PY'
import os, sys, httpx
src = open("flight_sw/site_fdir_v1.py").read()
r = httpx.post(
    f"{os.environ['SPACERACE_API_URL']}/v1/company/test-stand/autonomy",
    headers={"Authorization": f"Bearer {os.environ['SPACERACE_API_TOKEN']}"},
    json={"scenario": sys.argv[1], "ticks": 72, "code": src},
    timeout=30.0,
)
print(sys.argv[1], r.status_code, r.json().get("outcome"), r.json().get("min_health"))
PY
done
EXPECTED OUTPUT
Copy
OK: flight_sw/site_fdir_v1.py passes Space Race Python-subset VM checks
lunar_night 200 survived 0.98
cme_storm 200 survived 0.96
cryo_boiloff 200 survived 0.99
high_heat 200 survived 0.97

Off-Earth industrial assets execute step_site(telem, mem) locally with no light lag. A VmError or unhandled sel_latched freezes actuators at full draw.

MORE COOKBOOKS
16-Tick WebSocket Ingestor & SQLite Store →
J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench →
Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline →
Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API →
Deploying to Azure Container Apps →

---

## Azure deployment runbook

Online: <https://mntnview-hack.durableintel.com/cookbooks/azure-deployment-runbook>

← ALL COOKBOOKS
HOW-TO · MICROSOFT AZURE & LIVE OPS
Deploying to Azure Container Apps

Containerize your ground services, deploy one persistent replica on Azure Container Apps, and capture structured logs for operations.

MINIMAL MULTI-PROCESS CONTAINERFILE
BUILD IN ACR & DEPLOY TO AZURE CONTAINER APPS
VERIFY LIVE STATUS
PREREQUISITES
Azure CLI (az) signed in with deployment access
Environment variables SPACERACE_API_TOKEN, ANTHROPIC_API_KEY, and DURABLE_API_KEY
Working ground_segment/supervisor.py exposing GET /status on port 8080
Minimal Multi-Process Containerfile

Package your stream ingestor, 1 s control daemon, and Claude Fable 5.2 + Durable worker into one reproducible image with a lightweight HTTP /status handler.

DOCKERFILE · DOCKERFILE
Copy
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ground_segment/ ./ground_segment/
COPY flight_sw/ ./flight_sw/
ENV PYTHONUNBUFFERED=1
ENV DB_PATH=/data/ground_segment.db
VOLUME ["/data"]
EXPOSE 8080
CMD ["python3", "-m", "ground_segment.supervisor"]
Build in ACR & Deploy to Azure Container Apps

Ship a single always-on replica (--min-replicas 1 --max-replicas 1) so scale-to-zero never drops your WebSocket connection and two replicas never race on SQLite.

DEPLOY_AZURE.SH · BASH
Copy
RG="rg-team-ground-segment"
LOC="eastus2"
ACR="acrteamspacerace01"
ENV="cae-ground-segment"
APP="ground-segment"

az group create -n "$RG" -l "$LOC"
az acr create -g "$RG" -n "$ACR" --sku Basic --admin-enabled true
az acr build -r "$ACR" -t ground-segment:v1 .

az containerapp env create -g "$RG" -n "$ENV" -l "$LOC"
az containerapp create -g "$RG" -n "$APP" --environment "$ENV" \
  --image "$ACR.azurecr.io/ground-segment:v1" \
  --registry-server "$ACR.azurecr.io" \
  --min-replicas 1 --max-replicas 1 \
  --cpu 1.0 --memory 2.0Gi \
  --ingress external --target-port 8080 \
  --secrets \
    spacerace-token="$SPACERACE_API_TOKEN" \
    anthropic-key="$ANTHROPIC_API_KEY" \
    durable-key="$DURABLE_API_KEY" \
  --env-vars \
    SPACERACE_API_URL="$SPACERACE_API_URL" \
    SPACERACE_API_TOKEN=secretref:spacerace-token \
    ANTHROPIC_API_KEY=secretref:anthropic-key \
    DURABLE_API_KEY=secretref:durable-key
Verify live status

Fetch the Container App FQDN, check /status, and use az containerapp logs show --follow to inspect process health alongside workflow traces.

VERIFY_AZURE.SH · BASH
Copy
FQDN=$(az containerapp show -g "$RG" -n "$APP" --query properties.configuration.ingress.fqdn -o tsv)
curl -fsSL "https://$FQDN/status" | jq .
az containerapp logs show -g "$RG" -n "$APP" --follow
EXPECTED OUTPUT
Copy
{
  "healthy": true,
  "stream_epoch": 1,
  "last_seq": 412,
  "active_workflows": 3,
  "last_tick": 188
}

Pinning one replica on Microsoft Azure keeps your WebSocket ingestor and stream cursor alive after laptops close.

MORE COOKBOOKS
16-Tick WebSocket Ingestor & SQLite Store →
J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench →
Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline →
Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API →
Off-Earth step_site() FDIR, Thermal & Cryo Survival →

---
