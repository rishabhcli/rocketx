"""python -m ground_segment.pricer  (Phase 0b stub: loops forever; real logic lands in its brief)."""
import sys
import time


def main() -> int:
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # fatal: exit non-zero so the supervisor restarts us
        print(f"pricer fatal: {e!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
