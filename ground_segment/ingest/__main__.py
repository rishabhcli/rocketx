"""python -m ground_segment.ingest: stream packets into the DB (research/10 section 1)."""
import logging
import sys

from ground_segment.common import config, db


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format='{"ts":"%(asctime)s","process":"ingest","level":"%(levelname)s","msg":"%(message)s"}')
    url, token = config.get("SPACERACE_API_URL"), config.get("SPACERACE_API_TOKEN")
    if not url or not token:
        print("ingest fatal: SPACERACE_API_URL and SPACERACE_API_TOKEN are required", file=sys.stderr)
        return 1
    try:
        from ground_segment.ingest.client import run
        engine = db.get_engine("ingest")
        db.apply_schema(engine)   # idempotent CREATE IF NOT EXISTS; the supervisor normally did it already
        run(engine, url, token)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # fatal: exit non-zero so the supervisor restarts us
        print(f"ingest fatal: {e!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
