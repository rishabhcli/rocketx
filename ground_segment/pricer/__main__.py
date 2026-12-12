"""python -m ground_segment.pricer             -> run the pricer loop (supervisor child; env DB_URL only)
python -m ground_segment.pricer once        -> one pass, print counts
python -m ground_segment.pricer experiment start <n> --spend <usd> --action <ref> --tick <tick>
                                            -> start NEV experiment n (2-6) before its action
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
    ex = sub.add_parser("experiment")
    ex.add_argument("action", choices=["start"])
    ex.add_argument("n", type=int, choices=[2, 3, 4, 5, 6])
    ex.add_argument("--spend", type=float, required=True)
    ex.add_argument("--action-ref", "--action", dest="action_ref", required=True)
    ex.add_argument("--tick", type=int, required=True)
    args = ap.parse_args(argv)

    engine = db.get_engine("pricer")
    state = process.State()
    if args.cmd == "once":
        print(json.dumps(process.step(engine, state)))
        return 0
    if args.cmd == "experiment":
        shot = process.start_experiment(engine, args.n, args.action_ref, args.spend, args.tick)
        if shot is None:
            print("no nev_samples yet; start the pricer loop first", file=sys.stderr)
            return 1
        print(json.dumps({"started": f"NX-{args.n}", "shot": shot, "registered": process.shots.register(shot)}))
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


if __name__ == "__main__":
    sys.exit(main())
