"""Draw the RocketX ground-segment architecture as SVG, then PNG (macOS Quick Look + ImageMagick crop). No third-party Python packages.

Run: python3 docs/architecture/make_architecture_png.py   ->  docs/architecture/architecture.svg / .png
Sources: ground_segment/supervisor.py (children), ground_segment/agents/cards.py (models, effort, tokens),
ground_segment/agents/tools.py (TOOLSETS), CLAUDE.md and research/13-14 (data flow, single writers).
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from xml.sax.saxutils import escape

W, H = 2400, 1640
FONT = "Helvetica"
INK, MUTED, LINE = "#1f2328", "#57606a", "#8c959f"
C = {  # fill, stroke
    "ext": ("#f6f8fa", "#8c959f"), "azure": ("#eef6ff", "#0969da"), "proc": ("#ffffff", "#0969da"),
    "agent": ("#fbf7ff", "#8250df"), "card": ("#ffffff", "#8250df"), "tier2": ("#f6f8fa", "#afb8c1"),
    "db": ("#fff8e6", "#bf8700"), "loop": ("#effaf3", "#1a7f37"), "danger": ("#fff1f0", "#cf222e"),
}
out: list[str] = []


def rect(x, y, w, h, kind, r=10, dash=False, sw=2):
    f, s = C[kind]
    d = ' stroke-dasharray="8 6"' if dash else ""
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{f}" stroke="{s}" stroke-width="{sw}"{d}/>')


def text(x, y, s, size=15, weight="normal", color=INK, anchor="start"):
    out.append(f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" font-weight="{weight}" '
               f'fill="{color}" text-anchor="{anchor}">{escape(s)}</text>')


def lines(x, y, rows, size=14, gap=19, color=INK, weight="normal"):
    for i, s in enumerate(rows):
        text(x, y + i * gap, s, size, weight, color)


def arrow(x1, y1, x2, y2, label=None, color=LINE, lx=None, ly=None, both=False):
    out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="2.5"/>')
    for (ax, ay, bx, by) in ([(x1, y1, x2, y2)] + ([(x2, y2, x1, y1)] if both else [])):
        dx, dy = bx - ax, by - ay
        n = max((dx * dx + dy * dy) ** 0.5, 1)
        ux, uy = dx / n, dy / n
        px, py = -uy, ux
        p1 = (bx - 13 * ux + 6 * px, by - 13 * uy + 6 * py)
        p2 = (bx - 13 * ux - 6 * px, by - 13 * uy - 6 * py)
        out.append(f'<polygon points="{bx},{by} {p1[0]:.1f},{p1[1]:.1f} {p2[0]:.1f},{p2[1]:.1f}" fill="{color}"/>')
    if label:
        text(lx if lx is not None else (x1 + x2) / 2 + 8, ly if ly is not None else (y1 + y2) / 2 - 6,
             label, 13, "normal", MUTED)


def elbow(points, label=None, color=LINE, lx=0, ly=0):
    """Polyline with an arrowhead on the last segment (no SVG markers: Quick Look and ImageMagick differ)."""
    pts = " ".join(f"{x},{y}" for x, y in points)
    out.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.5"/>')
    (x1, y1), (x2, y2) = points[-2], points[-1]
    arrow(x1, y1, x2, y2, color=color)
    if label:
        text(lx, ly, label, 13, "normal", MUTED)


def box(x, y, w, h, kind, title, rows, title_size=17, row_size=14, dash=False):
    rect(x, y, w, h, kind, dash=dash)
    text(x + 14, y + 26, title, title_size, "bold")
    lines(x + 14, y + 50, rows, row_size)


# ---- title -----------------------------------------------------------------------------------------------
out.append(f'<rect width="{W}" height="{H}" fill="#ffffff"/>')
text(40, 52, "RocketX ground segment: architecture", 30, "bold")
text(40, 80, "Python 3.12 · SQLAlchemy Core · Postgres on Azure Container Apps (srgs-app, 1 replica) · "
     "one live actor: only the daemon sends actions (DISPATCH_ENABLED=1)", 16, color=MUTED)

# ---- external systems (top row) ----------------------------------------------------------------------------
box(40, 110, 1020, 120, "ext", "Space Race game server",
    ["REST /v1 (catalog, telemetry, actions, test stands)", "WS /ws/company/stream (16-tick history)",
     "Token: SPACERACE_API_TOKEN (ingest, world, daemon only)"])
box(1530, 110, 470, 120, "ext", "Anthropic API",
    ["claude-fable-5-2  (Strategist, Engineers, Reviewer, Tier 2)", "claude-haiku-5-5  (Narrator)",
     "Key: ANTHROPIC_API_KEY (agents process only)"])
box(1100, 110, 390, 120, "ext", "Durable Intelligence (MCP)",
    ["launch_mission: one undertaking per mission", "checkpoint per transition (di_cache_upsert)",
     "DURABLE_WORKFLOW_MODE = sql | durable"])
box(2040, 110, 320, 120, "ext", "Operators and team",
    ["tools.admin CLI (deploy/exec.sh)", "Mission Control: /status /why /ops",
     "redeploy.sh -> ACR -> containerapp"])

# ---- Azure container --------------------------------------------------------------------------------------
rect(30, 270, 2340, 1060, "azure", r=14)
text(1712, 302, "Azure Container App srgs-app · supervisor.py", 17, "bold", "#0969da")

# processes row
px = [(50, "ingest", ["WS stream -> stream_packets,", "telemetry, receipts, cursor", "gap recovery via /telemetry"]),
      (430, "world", ["catalog, leaderboard,", "market + whoami snapshots", "(world cache)"]),
      (810, "daemon  (sole mutator)", ["workflows: launch_mission, qualify_program,", "asset_care, capex (SQL reducers)",
                                       "policy R0-R16 · GO poll (9 stations)", "dispatch -> POST /v1/company/actions",
                                       "test stands (flight + autonomy)"]),
      (1290, "twin  (library)", ["flight RK4 twin, 50-seed sweep", "site twin (sandbox child: no env,", "no network, CPU limit)",
                                 "calibration CAL-n (locked: CAL-1)"]),
      (1700, "pricer", ["payback rows, compute opportunities", "economy, kit/vehicle quotes",
                        "grader: Called Shots (hit/miss/void)"]),
      (2080, "web", ["FastAPI: /status /why /ops", "Mission Control UI", "admin route (localhost)"])]
widths = {50: 350, 430: 350, 810: 450, 1290: 380, 1700: 350, 2080: 270}
for x, title, rows in px:
    box(x, 320, widths[x], 160, "proc", title, rows, 17, 14)

# ---- agents process (big panel) -----------------------------------------------------------------------------
AX, AY, AW, AH = 50, 510, 1640, 800
rect(AX, AY, AW, AH, "agent", r=12)
text(AX + 16, AY + 30, "agents process: LLM swarm (holds ANTHROPIC_API_KEY, never the Space Race token)", 19, "bold", "#8250df")

# pipeline strip
steps = [("spawner", ["rules every 1 s on DB state", "dedupe keys, priorities"]),
         ("agent_tasks", ["queue + leases (R10 caps:", "8 global, 1 strategist)"]),
         ("workers", ["digest.build (D-S1..S12, D-L1)", "prompt cards + caching"]),
         ("gateway", ["Anthropic Messages API", "fallbacks, cost meter"]),
         ("router", ["R2 schema, semantic, forecast,", "ref + claims checks; writer"])]
sx = AX + 16
for i, (t, r) in enumerate(steps):
    box(sx, AY + 50, 290, 92, "card", t, r, 16, 13)
    if i < len(steps) - 1:
        arrow(sx + 290, AY + 96, sx + 322, AY + 96)
    sx += 322

# cards grid
cards_t1 = [
    ("strategist.directive", "claude-fable-5-2 · effort high · 16k", "no tools · cadence ~90 s",
     "-> directives: missions, capex, price bands,", "    forecast (graded), lessons"),
    ("strategist.ruling", "claude-fable-5-2 · effort high · 16k", "no tools",
     "-> rulings: unblock a stuck fix loop", ""),
    ("engineer.flight", "claude-fable-5-2 · effort high · 32k", "tools: trace_summary, qual_results, metric_series,",
     "  twin_run, twin_run_summary", "-> param_patch (ascent PARAMS)"),
    ("engineer.site", "claude-fable-5-2 · effort high · 32k", "tools: asset_status, top_events, qual_results,",
     "  site_twin_run, twin_run_summary", "-> site_patch (SITE_PARAMS)"),
    ("engineer.calibration", "claude-fable-5-2 · effort high · 32k", "tools: twin_diff, trace_summary, twin_replay",
     "-> calibration_proposal", ""),
    ("reviewer", "claude-fable-5-2 · effort medium · 16k", "tools: qual_results, twin_run_summary,",
     "  trace_summary, twin_run, site_twin_run", "-> review (gate G2R)"),
    ("narrator", "claude-haiku-5-5 · effort low · 1k", "no tools, thinking off",
     "-> narrator_log captions", ""),
]
cards_t2 = [
    ("design_bureau_worker", "claude-fable-5-2 · low · 4k", "-> candidate designs"),
    ("deals_pricer.bid / .reply", "claude-fable-5-2 · low · 2k", "-> bid votes, deal replies"),
    ("incident_analyst", "claude-fable-5-2 · medium · 8k", "tools: trace_summary, top_events,"),
]
text(AX + 16, AY + 172, "Tier 1 prompt cards (active)", 16, "bold")
cw, ch = 395, 128
for i, c in enumerate(cards_t1):
    col, row = i % 4, i // 4
    x, y = AX + 16 + col * (cw + 12), AY + 184 + row * (ch + 12)
    rect(x, y, cw, ch, "card")
    text(x + 12, y + 24, c[0], 16, "bold", "#8250df")
    lines(x + 12, y + 46, [s for s in c[1:] if s], 13, 18)
text(AX + 16 + 3 * (cw + 12), AY + 184 + ch + 12 + 20, "Tier 2 cards (locked: tier2_unlocked = 0)", 15, "bold", MUTED)
for i, c in enumerate(cards_t2):
    x, y = AX + 16 + 3 * (cw + 12), AY + 184 + ch + 12 + 32 + i * 40
    rect(x, y, cw, 34, "tier2", r=6, dash=True)
    text(x + 10, y + 22, f"{c[0]}  ·  {c[1]}", 13, color=MUTED)

# self-improvement loop
LX, LY = AX + 16, AY + 500
box(LX, LY, 800, 284, "loop", "Self-improvement loop (within one run)", [
    "1. Lessons: <= 2 per task, cite qual:/flight:/receipt:, 60-min TTL;",
    "    duplicates merge (confirmed_count +1); expired by router housekeeping",
    "2. Called Shots: every directive forecast is graded by the pricer;",
    "    D-S12 shows the Strategist its own hit rate and misses",
    "3. Twin calibration: engineer.calibration proposes constants,",
    "    replayed + reviewed before the daemon trusts them",
    "4. Fix loop: failed gates -> engineer patch -> twin -> reviewer -> stands",
    "Prompts and code never change at runtime (released via prompt_release)"], 17, 14)
box(LX + 816, LY, 790, 284, "card", "Safety gates around agent output", [
    "Router rejects: schema errors, unresolved refs, bad forecasts (C8)",
    "Agents never call the game: they write rows the daemon reads",
    "Policy R0-R16 on every action: R0 dry-run, R1 halt, R4 cash floor,",
    "    R5 mission cap, R6 weather, R12/R13 program + calibration",
    "Programs fly only after G0 lint -> G1 twin -> G2 50-seed sweep",
    "    -> G2R review -> G3 paid stands -> RELEASED",
    "Canaries C1-C8 (pytest marker canary), target 8/8",
    "Model code runs only in the twin sandbox child"], 17, 14)

# ---- flight software (right of agents) ---------------------------------------------------------------------
box(1710, 510, 640, 250, "proc", "Flight software (flight_sw/, Python VM subset)", [
    "ascent_param.py  ascent-v2  (gnc-42739)  RELEASED",
    "    step(telem, mem): gravity turn, max-Q < 54 kPa, explicit SECO",
    "    envelope: Esrange, az -15, sso_polar, 10.1 t (sweep OK to 13.4 t)",
    "site_fdir.py  site-fdir-v4  (edge-45389)  RELEASED",
    "    step_site: latch-up, debris evade, duty governor, load shed,",
    "    thermal 245-335 K, cryo, auto_repair (< 0.92 health)",
    "Uploaded and bound by the daemon at launch / deploy_kit"], 17, 14)
box(1710, 780, 640, 160, "danger", "Live result (tick ~6150)", [
    "4/4 rockets reached orbit; 3 compute kits deployed at sso_polar",
    "sso_polar collision risk 100%: ~3% health/tick debris wear",
    "kits lost in 20-35 ticks; auto_repair had no co-located parts",
    "Safer orbits (geo_ring 14%) need > 3.8 km/s: out of reach at 10.1 t"], 17, 14)

# ---- database -----------------------------------------------------------------------------------------------
box(1710, 960, 640, 350, "db", "Postgres (Azure)  ·  SQLite locally", [
    "Single writer per table (research/13 §3.5):",
    "  ingest: stream_packets, telemetry, receipts, assembly_telemetry",
    "  world: catalog_cache, market/world snapshots",
    "  daemon: missions, batches, batch_actions, policy_blocks,",
    "          stand_runs, go_polls, approvals",
    "  twin: twin_runs, programs, qual_results, twin_calibrations",
    "  pricer: payback_rows, predictions (grades), nev_samples",
    "  agents: agent_tasks, directives, patches, reviews,",
    "          lessons, calibration_proposals, narrator_log",
    "Insert-only: twin_runs, predictions (grader updates grades)",
    "Signals between processes = rows the owner reads"], 17, 14)

# ---- arrows -------------------------------------------------------------------------------------------------
arrow(225, 230, 225, 320, "WS stream + REST", lx=235, ly=262)
arrow(605, 230, 605, 320, "catalog, markets, whoami", lx=615, ly=262)
arrow(1000, 320, 1000, 230, "actions, test stands", lx=1010, ly=262)
arrow(1685, 230, 1685, 510, "Messages API", color="#8250df", lx=1560, ly=262, both=True)
arrow(1200, 230, 1200, 320, "checkpoints", lx=1210, ly=262, both=True)
arrow(2215, 230, 2215, 320, "admin / view", lx=2225, ly=262, both=True)
arrow(1690, 1135, 1710, 1135, color="#bf8700", both=True)
arrow(1480, 480, 1480, 510, color=LINE, both=True)
text(1490, 500, "agents import twin in-process", 12, color=MUTED)

# legend
ly = 1360
text(40, ly, "Legend", 16, "bold")
items = [("ext", "external system"), ("proc", "process / program"), ("agent", "LLM agent layer"),
         ("tier2", "locked (Tier 2)"), ("loop", "self-improvement"), ("db", "database"), ("danger", "live outcome")]
lx = 120
for k, label in items:
    rect(lx, ly - 16, 26, 20, k, r=4, dash=(k == "tier2"))
    text(lx + 34, ly, label, 14, color=MUTED)
    lx += 205
text(40, ly + 40, "Arrows: data or control flow. Every process reads and writes Postgres; only the daemon "
     "sends game actions. Models and settings: ground_segment/agents/cards.py; tools: agents/tools.py TOOLSETS.",
     14, color=MUTED)
text(40, ly + 64, "Generated by docs/architecture/make_architecture_png.py from the repo at HEAD.", 13, color=MUTED)

# Square canvas: Quick Look scales a non-square SVG by its short side and cuts the long one.
svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{W}" '
       f'viewBox="0 0 {W} {W}"><rect width="{W}" height="{W}" fill="#ffffff"/>' + "".join(out) + "</svg>")
here = Path(__file__).resolve().parent
(here / "architecture.svg").write_text(svg)
# macOS Quick Look renders SVG with WebKit into a square, top-aligned thumbnail; crop it to the diagram's height.
# (ImageMagick's own SVG renderer cannot load fonts on this machine.)
scale_w = int(W * 1.5)
subprocess.run(["qlmanage", "-t", "-s", str(scale_w), "-o", str(here), str(here / "architecture.svg")],
               check=True, capture_output=True)
thumb = here / "architecture.svg.png"
subprocess.run(["magick", str(thumb), "-crop", f"{scale_w}x{int((ly + 90) * 1.5)}+0+0", "+repage",
                str(here / "architecture.png")], check=True)
thumb.unlink()
print(here / "architecture.png")
