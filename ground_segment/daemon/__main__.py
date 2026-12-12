"""python -m ground_segment.daemon: lease, receipt correlation, dispatcher, admin route (research/10 section 2.1)."""
import logging
import sys

from ground_segment.common import config, db


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format='{"ts":"%(asctime)s","process":"daemon","level":"%(levelname)s","msg":"%(message)s"}')
    try:
        from ground_segment.daemon.loop import build, serve_admin
        engine = db.get_engine("daemon")
        db.apply_schema(engine)
        db.seed(engine)
        dispatch = config.dispatch_enabled()
        logging.getLogger("daemon").info("daemon start dispatch_enabled=%s", dispatch)
        serve_admin(engine, config.get("ADMIN_LISTEN"))
        build(engine, config.get("SPACERACE_API_URL"), config.get("SPACERACE_API_TOKEN"), dispatch).run_forever()
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # fatal: exit non-zero so the supervisor restarts us
        print(f"daemon fatal: {e!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
