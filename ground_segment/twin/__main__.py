"""python -m ground_segment.twin: the twin process (research/10 §4 item 2).

Every second: the qualification pipeline pass (stand_runs -> G3 rows, calibrations, proposal re-runs, locks).
Every 5 s: S5's grader, ground_segment.pricer.grader.grade_once(engine). A failure in either is logged and the
loop goes on; only an unexpected fatal error exits non-zero so the supervisor restarts us.
"""
from __future__ import annotations

import logging
import sys
import time

log = logging.getLogger("twin")

PIPELINE_EVERY_S = 1.0
GRADER_EVERY_S = 5.0


def _grade(engine) -> None:
    try:
        from ground_segment.pricer.grader import grade_once   # S5 owns the module
        n = grade_once(engine)
        if n:
            log.info("grader: %d prediction(s) graded", n)
    except Exception:
        log.exception("grader pass failed (the twin loop continues)")


def _pipeline() -> None:
    try:
        from .qualify import pipeline_once
        out = pipeline_once()
        if any(out[k] for k in ("programs", "patch_gates", "g3", "g4", "calibrations", "reruns", "locked", "errors")):
            log.info("pipeline: %s", out)
    except Exception:
        log.exception("qualification pipeline pass failed (the twin loop continues)")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s twin %(levelname)s %(message)s")
    from .store import engine_for
    try:
        engine = engine_for(None)
        next_grade = 0.0
        while True:
            _pipeline()
            now = time.monotonic()
            if now >= next_grade:
                _grade(engine)
                next_grade = now + GRADER_EVERY_S
            time.sleep(PIPELINE_EVERY_S)
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # fatal: exit non-zero so the supervisor restarts us
        print(f"twin fatal: {e!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
