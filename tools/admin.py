"""Admin CLI: talks only to the daemon's localhost admin route (research/13 section 3.5, research/10 section 2.1 step 3).

  python -m tools.admin approvals list [--all]
  python -m tools.admin approvals approve <id> | deny <id>
  python -m tools.admin mission start --kind orbit_demo|compute_sat|power_sat --dest <node> --az <deg>
                                      --payload none|compute_kit|power_kit [--kit-blueprint <bp>] [--kit-label <label>]
                                      [--kit-cost-usd <insured>] [--vehicle-cost-usd <quote>]
                                      [--vehicle-blueprint <bp>] [--spaceport <id>]
  python -m tools.admin mission drop-kit <mission_id>
  python -m tools.admin halt on|off
  python -m tools.admin policy set <name> <value>

Never talks to the sim. On Azure: az containerapp exec ... --command "python -m tools.admin ...".
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import httpx


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m tools.admin")
    sub = p.add_subparsers(dest="cmd", required=True)

    ap = sub.add_parser("approvals").add_subparsers(dest="op", required=True)
    ls = ap.add_parser("list")
    ls.add_argument("--all", action="store_true")
    for op in ("approve", "deny"):
        ap.add_parser(op).add_argument("approval_id")

    mp = sub.add_parser("mission").add_subparsers(dest="op", required=True)
    st = mp.add_parser("start")
    st.add_argument("--kind", required=True, choices=["orbit_demo", "compute_sat", "power_sat"])
    st.add_argument("--dest", required=True)
    st.add_argument("--az", required=True, type=float)
    st.add_argument("--payload", default="none", choices=["none", "compute_kit", "power_kit"])
    st.add_argument("--kit-cost-usd", type=float, help="Total insured build quote at this port")
    st.add_argument("--vehicle-cost-usd", type=float, help="Total replacement vehicle quote at this port")
    st.add_argument("--kit-blueprint")
    st.add_argument("--kit-label")
    st.add_argument("--vehicle-blueprint")
    st.add_argument("--spaceport")
    st.add_argument("--accept-orbit-risk", default=None, metavar="REASON",
                    help="launch even though the destination's LIVE collision risk is >= the limit; "
                         "the reason is printed and stored with the request")
    st.add_argument("--repair-parts-t", type=float, default=0.0,
                    help="structural_parts (t) bought on Earth and carried as launch cargo so the kit's "
                         "auto_repair can out-repair debris wear (kit + parts <= 13.5 t)")
    mp.add_parser("drop-kit").add_argument("mission_id")

    sub.add_parser("halt").add_argument("state", choices=["on", "off"])

    pp = sub.add_parser("policy").add_subparsers(dest="op", required=True)
    ps = pp.add_parser("set")
    ps.add_argument("name")
    ps.add_argument("value", type=float)
    return p


def request(args: argparse.Namespace) -> tuple[str, str, dict | None, dict | None]:
    """(method, path, json body, query params) for the parsed command."""
    if args.cmd == "approvals":
        if args.op == "list":
            return "GET", "/admin/approvals", None, {"status": "" if args.all else "pending"}
        return "POST", f"/admin/approvals/{args.approval_id}/{args.op}", {"decided_by": "human"}, None
    if args.cmd == "mission":
        if args.op == "start":
            body = {"kind": args.kind, "dest": args.dest, "az": args.az, "payload": args.payload,
                    "kit_cost_usd": args.kit_cost_usd, "vehicle_cost_usd": args.vehicle_cost_usd,
                    "kit_blueprint": args.kit_blueprint, "kit_label": args.kit_label,
                    "vehicle_blueprint": args.vehicle_blueprint, "spaceport": args.spaceport,
                    "repair_parts_t": args.repair_parts_t}
            return "POST", "/admin/missions", body, None
        return "POST", f"/admin/missions/{args.mission_id}/drop-kit", None, None
    if args.cmd == "halt":
        return "POST", f"/admin/halt/{args.state}", None, None
    return "POST", "/admin/policy", {"name": args.name, "value": args.value}, None


ORBIT_RISK_LIMIT_PCT = 30.0
# Why 30%: LM-H-1-0 (100% at sso_polar) lost ~2.7% health/tick and died; the second kit died there too and
# shattered in a Kessler cascade (sso_polar debris 87 t -> 1,400 t). The kessler_debris stand at 38% kept
# health 1.0 for 72 ticks. Risk moves fast (leo_equatorial 43% -> 95% in ~4,700 ticks), so it is read live.


def live_orbit_risk(dest: str, sim: httpx.Client | None = None) -> tuple[float | None, float | None]:
    """(collision_risk_pct, orbital_debris_t) for a node from the live public catalog, or (None, None)."""
    base = os.environ.get("SPACERACE_API_URL")
    if not base and sim is None:
        return None, None
    c = sim or httpx.Client(base_url=base, timeout=20.0)
    try:
        cat = c.get("/v1/catalog", headers={"Accept-Encoding": "gzip"}).json()
    except (httpx.HTTPError, ValueError):
        return None, None
    nodes = cat.get("nodes") or {}
    node = nodes.get(dest) if isinstance(nodes, dict) else next((n for n in nodes if n.get("id") == dest), None)
    if not node:
        return None, None
    return node.get("collision_risk_pct"), node.get("orbital_debris_t")


def orbit_gate(args, sim: httpx.Client | None = None) -> str | None:
    """None if the launch may proceed, else the refusal message. Applies to kit launches only."""
    if args.cmd != "mission" or args.op != "start" or args.payload == "none":
        return None
    if sim is None and not os.environ.get("SPACERACE_API_URL"):
        print("orbit_check skipped: SPACERACE_API_URL not set (offline/test)", file=sys.stderr)
        return None
    risk, debris = live_orbit_risk(args.dest, sim)
    if risk is None:
        return None if args.accept_orbit_risk else (
            f"refused: could not read the live collision risk for {args.dest}; retry, or pass "
            f"--accept-orbit-risk \"<reason>\" to launch blind")
    if risk >= ORBIT_RISK_LIMIT_PCT and not args.accept_orbit_risk:
        return (f"refused: {args.dest} live collision risk {risk:.1f}% (debris {debris or 0:.1f} t) >= "
                f"{ORBIT_RISK_LIMIT_PCT:.0f}%. Two kits died at sso_polar this way. Pick a lower-risk orbit, or pass "
                f"--accept-orbit-risk \"<reason>\"")
    print(json.dumps({"orbit_check": {"dest": args.dest, "collision_risk_pct": risk, "orbital_debris_t": debris,
                                      "limit_pct": ORBIT_RISK_LIMIT_PCT, "override": args.accept_orbit_risk}}),
          file=sys.stderr)
    return None


def main(argv: list[str] | None = None, client: httpx.Client | None = None, sim: httpx.Client | None = None) -> int:
    args = parser().parse_args(argv)
    refusal = orbit_gate(args, sim)
    if refusal:
        print(refusal, file=sys.stderr)
        return 3
    method, path, body, params = request(args)
    listen = os.environ.get("ADMIN_LISTEN", "127.0.0.1:8081")
    http = client or httpx.Client(base_url=f"http://{listen}", timeout=10.0)
    try:
        r = http.request(method, path, json=body, params=params)
    except httpx.ConnectError:
        print(f"daemon admin route not reachable on {listen}: is the daemon running?", file=sys.stderr)
        return 2
    try:
        out = r.json()
    except ValueError:
        out = {"text": r.text}
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
