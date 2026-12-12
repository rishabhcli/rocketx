"""python -m ground_segment.pricer             -> run the pricer loop (supervisor child; env DB_URL only)
python -m ground_segment.pricer once        -> one pass, print counts
python -m ground_segment.pricer experiment start <n> --spend <usd> --action <ref> --tick <tick>
                                            -> start NEV experiment n (2-6) before its action
python -m ground_segment.pricer kit --catalog <file.json | live> --cash <usd> [--company X]
                                            -> kit table + the register_blueprint curl to run by hand
python -m ground_segment.pricer economy     -> live money and resources JSON (what the Economy panel shows)
"""
import argparse
import json
import sys
import time

from ..common import db
from . import process


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ground_segment.pricer")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("once")
    sub.add_parser("economy")
    quote = sub.add_parser("quote", help="record an operator quote backed by a recent fuel receipt")
    quote.add_argument("--receipt", required=True)
    quote.add_argument("--destination", required=True)
    for name in ("fuel", "vehicle", "fees"):
        quote.add_argument(f"--{name}-usd", type=float, required=True)
    ex = sub.add_parser("experiment")
    ex.add_argument("action", choices=["start"])
    ex.add_argument("n", type=int, choices=[2, 3, 4, 5, 6])
    ex.add_argument("--spend", type=float, required=True)
    ex.add_argument("--action-ref", "--action", dest="action_ref", required=True)
    ex.add_argument("--tick", type=int, required=True)
    kp = sub.add_parser("kit")
    kp.add_argument("--catalog", required=True, help="path to catalog.json, or 'live' for $SPACERACE_API_URL/v1/catalog")
    kp.add_argument("--cash", type=float, default=None)
    kp.add_argument("--company", default=None)
    kp.add_argument("--destination", default="leo_return")
    kp.add_argument("--comms", type=int, default=0)
    kp.add_argument("--modules-format", choices=["list", "counts", "objects"], default="list")
    args = ap.parse_args(argv)

    if args.cmd == "kit":
        return _kit(args)

    engine = db.get_engine("pricer")
    state = process.State()
    if args.cmd == "economy":
        from . import economy
        with engine.begin() as conn:
            print(json.dumps(economy.economy(conn), indent=2, default=str))
        return 0
    if args.cmd == "once":
        print(json.dumps(process.step(engine, state)))
        return 0
    if args.cmd == "quote":
        from .opportunities import record_quote
        with engine.begin() as conn:
            result = record_quote(conn, args.receipt, args.destination, args.fuel_usd, args.vehicle_usd, args.fees_usd)
            if result is None:
                print("Missing current company, matched fuel receipt or valid quote components", file=sys.stderr)
                return 1
            print(json.dumps(result))
        return 0
    if args.cmd == "experiment":
        shot = process.start_experiment(engine, args.n, args.action_ref, args.spend, args.tick)
        if shot is None:
            print("no fresh company NEV observation for the start tick", file=sys.stderr)
            return 1
        print(json.dumps({"started": f"NX-{args.n}", "shot": shot, "registered": process.shots.register(shot, engine)}))
        return 0
    try:
        while True:
            out = process.step(engine, state)
            if any(out.values()):
                print(json.dumps({"event": "pricer_step", **out}), flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # fatal: exit non-zero so the supervisor restarts us
        print(f"pricer fatal: {e!r}", file=sys.stderr)
        return 1


def _kit(args) -> int:
    import os
    from . import kit
    if args.catalog == "live":
        import httpx   # public endpoint, no token (portal: GET /v1/catalog)
        catalog = httpx.get(os.environ["SPACERACE_API_URL"].rstrip("/") + "/v1/catalog",
                            headers={"Accept-Encoding": "gzip"}, timeout=30).json()
    else:
        with open(args.catalog) as f:
            catalog = json.load(f)
    specs = kit.parse_modules(catalog)
    counts = kit.size_counts(specs, comms=args.comms)
    markup = float((((catalog.get("economy") or {}).get("company") or {}).get("earth_import_markup")) or 1.0)
    home = os.environ.get("HOME_SPACEPORT", "earth_esrange")
    ports = catalog.get("earth_spaceports") or []
    mult = next((float(sp.get("manufacturing_cost_mult") or 1) for sp in (ports.values() if isinstance(ports, dict)
                 else ports) if isinstance(sp, dict) and sp.get("id") == home), 1.0)
    p = kit.plan(specs, counts, cash_usd=args.cash, cost_mult=markup * mult)
    company = args.company or os.environ.get("COMPANY_NAME") or "<Company>"
    print(kit.table(p, company, args.destination))
    print()
    print("# Register the blueprint ($0). Check the modules format in /v1/schema first, then run:")
    print(kit.register_curl(kit.blueprint_action(counts, modules_format=args.modules_format)))
    return 0 if not p.missing else 2


if __name__ == "__main__":
    sys.exit(main())
