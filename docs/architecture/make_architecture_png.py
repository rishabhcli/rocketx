"""Draw a simple RocketX architecture diagram as SVG, then PNG (macOS Quick Look + ImageMagick crop).

Run: python3 docs/architecture/make_architecture_png.py   ->  docs/architecture/architecture.svg / .png
Sources: ground_segment/supervisor.py (processes), ground_segment/agents/cards.py (models, effort).
No third-party Python packages. ImageMagick's own SVG renderer cannot load fonts here, so Quick Look renders it.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from xml.sax.saxutils import escape

W = 2000
FONT = "Helvetica"
INK, MUTED, LINE, PURPLE = "#1f2328", "#57606a", "#8c959f", "#8250df"
C = {  # fill, stroke
    "ext": ("#f6f8fa", "#8c959f"), "azure": ("#eef6ff", "#0969da"), "proc": ("#ffffff", "#0969da"),
    "agent": ("#fbf7ff", PURPLE), "card": ("#ffffff", PURPLE), "tier2": ("#f6f8fa", "#afb8c1"),
    "db": ("#fff8e6", "#bf8700"), "loop": ("#effaf3", "#1a7f37"), "danger": ("#fff1f0", "#cf222e"),
}
out: list[str] = []


def rect(x, y, w, h, kind, r=10, dash=False):
    f, s = C[kind]
    d = ' stroke-dasharray="8 6"' if dash else ""
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{f}" stroke="{s}" stroke-width="2"{d}/>')


def text(x, y, s, size=16, weight="normal", color=INK):
    out.append(f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" font-weight="{weight}" '
               f'fill="{color}">{escape(s)}</text>')


def box(x, y, w, h, kind, title, rows=(), title_color=INK, dash=False, size=16):
    rect(x, y, w, h, kind, dash=dash)
    text(x + 16, y + 30, title, 19, "bold", title_color)
    for i, s in enumerate(rows):
        text(x + 16, y + 56 + i * 23, s, size, color=MUTED if kind == "tier2" else INK)


def arrow(x1, y1, x2, y2, label=None, color=LINE, both=False, lx=None, ly=None):
    out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="2.5"/>')
    for ax, ay, bx, by in [(x1, y1, x2, y2)] + ([(x2, y2, x1, y1)] if both else []):
        dx, dy = bx - ax, by - ay
        n = max((dx * dx + dy * dy) ** 0.5, 1)
        ux, uy, px, py = dx / n, dy / n, -dy / n, dx / n
        out.append(f'<polygon points="{bx},{by} {bx - 13 * ux + 6 * px:.1f},{by - 13 * uy + 6 * py:.1f} '
                   f'{bx - 13 * ux - 6 * px:.1f},{by - 13 * uy - 6 * py:.1f}" fill="{color}"/>')
    if label:
        text(lx if lx is not None else x1 + 10, ly if ly is not None else min(y1, y2) + 24, label, 14, color=MUTED)


# ---- title ----------------------------------------------------------------------------------------------
text(40, 52, "RocketX ground segment", 32, "bold")
text(40, 82, "Only the daemon acts in the game. The AI agents only write plans and patches.", 18, color=MUTED)

# ---- outside systems ------------------------------------------------------------------------------------
box(40, 110, 820, 80, "ext", "Space Race game", ["telemetry in, actions out"])
box(880, 110, 300, 80, "ext", "Durable", ["workflow checkpoints"])
box(1200, 110, 360, 80, "ext", "Anthropic API", ["Claude models"])
box(1580, 110, 380, 80, "ext", "Operators", ["CLI + Mission Control"])

# ---- Azure container ------------------------------------------------------------------------------------
rect(40, 230, 1920, 650, "azure", r=14)
for x, w, name, role in [(60, 250, "ingest", "reads the game stream"), (330, 250, "world", "catalog + markets"),
                         (600, 380, "daemon", "the only process that acts"), (1000, 280, "twin", "flight simulator"),
                         (1300, 280, "pricer", "costs + forecast grading"), (1600, 340, "web", "dashboards")]:
    box(x, 260, w, 80, "proc", name, [role])

arrow(185, 190, 185, 260, "stream", both=False)
arrow(455, 190, 455, 260, "catalog")
arrow(700, 260, 700, 190, "actions")
arrow(920, 190, 920, 260, "checkpoints", both=True)
arrow(1290, 190, 1290, 380, "Claude", color=PURPLE, both=True, lx=1300, ly=212)
arrow(1770, 190, 1770, 260, "control / view", both=True)

# ---- agents ---------------------------------------------------------------------------------------------
AX, AY = 60, 380
rect(AX, AY, 1340, 480, "agent", r=12)
text(AX + 18, AY + 34, "AI agents", 22, "bold", PURPLE)
steps = ["spawner", "task queue", "workers", "gateway", "router"]
for i, s in enumerate(steps):
    x = AX + 20 + i * 262
    rect(x, AY + 52, 230, 46, "card", r=8)
    text(x + 16, AY + 82, s, 17, "bold")
    if i < len(steps) - 1:
        arrow(x + 230, AY + 75, x + 262, AY + 75)

cards = [("Strategist", "fable-5-2 · high", "plans missions, forecasts"),
         ("Strategist ruling", "fable-5-2 · high", "breaks deadlocks"),
         ("Flight engineer", "fable-5-2 · high", "tunes rocket guidance"),
         ("Site engineer", "fable-5-2 · high", "tunes kit autonomy"),
         ("Calibration engineer", "fable-5-2 · high", "fixes the simulator"),
         ("Reviewer", "fable-5-2 · medium", "approves changes"),
         ("Narrator", "haiku-5-5 · low", "writes status captions")]
for i, (name, model, role) in enumerate(cards):
    x, y = AX + 20 + (i % 4) * 327, AY + 118 + (i // 4) * 112
    rect(x, y, 310, 98, "card")
    text(x + 16, y + 30, name, 19, "bold", PURPLE)
    text(x + 16, y + 56, model, 16, color=MUTED)
    text(x + 16, y + 80, role, 16)
x, y = AX + 20 + 3 * 327, AY + 118 + 112
rect(x, y, 310, 98, "tier2", dash=True)
text(x + 16, y + 30, "Tier 2 (locked)", 19, "bold", MUTED)
text(x + 16, y + 56, "fable-5-2", 16, color=MUTED)
text(x + 16, y + 80, "design, deals, incidents", 16, color=MUTED)

box(AX + 20, AY + 352, 1300, 110, "loop", "Self-improvement", [
    "Lessons from real results, shared for 60 minutes  ·  Graded forecasts shown to the Strategist",
    "Simulator recalibrated from real flights  ·  Every change re-tested before it flies"], title_color="#1a7f37")

arrow(1140, 340, 1140, 380, both=True)
text(1150, 366, "in-process", 13, color=MUTED)

# ---- right column ---------------------------------------------------------------------------------------
box(1420, 380, 520, 130, "proc", "Flight software", ["ascent-v2: rocket guidance", "site-fdir-v4: kit autonomy",
                                                     "runs on board"])
box(1420, 530, 520, 130, "db", "Postgres", ["shared state for every process", "one writer per table",
                                            "processes signal by writing rows"])
box(1420, 680, 520, 180, "danger", "Live result", ["4/4 rockets reached orbit", "3 kits lost to debris at sso_polar",
                                                   "safer orbits out of reach at 10.1 t"])

# ---- legend ---------------------------------------------------------------------------------------------
lx, ly = 40, 925
for kind, label in [("ext", "outside system"), ("proc", "process"), ("agent", "AI agent"), ("loop", "self-improvement"),
                    ("db", "database"), ("danger", "outcome")]:
    rect(lx, ly - 17, 26, 20, kind, r=4)
    text(lx + 36, ly, label, 15, color=MUTED)
    lx += 220
HEIGHT = ly + 30

# ---- render ---------------------------------------------------------------------------------------------
# Square canvas: Quick Look scales a non-square SVG by its short side and cuts the long one.
svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{W}" viewBox="0 0 {W} {W}">'
       f'<rect width="{W}" height="{W}" fill="#ffffff"/>' + "".join(out) + "</svg>")
here = Path(__file__).resolve().parent
(here / "architecture.svg").write_text(svg)
scale_w = int(W * 1.5)
subprocess.run(["qlmanage", "-t", "-s", str(scale_w), "-o", str(here), str(here / "architecture.svg")],
               check=True, capture_output=True)
thumb = here / "architecture.svg.png"
subprocess.run(["magick", str(thumb), "-crop", f"{scale_w}x{int(HEIGHT * 1.5)}+0+0", "+repage",
                str(here / "architecture.png")], check=True)
thumb.unlink()
print(here / "architecture.png")
