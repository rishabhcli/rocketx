"""Lesson merging and expiry (research/14 §2.7): the router is the single writer of `lessons`."""
import json

from sqlalchemy import text

from agents_fixtures import T0_MS, make_engine
from ground_segment.agents.router import LESSON_TTL_MS, Router
from ground_segment.agents.spawner import Spawner

TASK = {"task_id": "AT-1", "role": "strategist"}
ENG_TASK = {"task_id": "AT-2", "role": "engineer"}


def _lesson(text_, refs=("qual:Q-1",), applies=("strategist",)):
    return {"lesson_text": text_, "evidence_refs": list(refs), "applies_to": list(applies)}


def _rows(c):
    return [dict(r._mapping) for r in c.execute(text(
        "SELECT lesson_id, lesson_text, status, confirmed_count, created_ms, expires_ms, evidence_refs_json, "
        "applies_to_json FROM lessons ORDER BY lesson_id"))]


def test_duplicate_in_first_60_chars_confirms_instead_of_adding(tmp_path):
    eng, router = make_engine(tmp_path), Router(Spawner())
    base = "Max-Q margin is thin on ascent-v2; keep throttle bucket at 72% through 11 km."
    with eng.begin() as c:
        first = router._write_lessons(c, TASK, [_lesson(base)], T0_MS)
        later = T0_MS + 600_000
        again = router._write_lessons(c, ENG_TASK, [_lesson(base.upper()[:60] + " (seen again on SR-5)",
                                                            refs=("flight:F-2",), applies=("engineer.flight",))],
                                      later)
        rows = _rows(c)
    assert again == first and len(rows) == 1
    r = rows[0]
    assert r["confirmed_count"] == 2
    assert r["expires_ms"] == later + LESSON_TTL_MS and r["created_ms"] == T0_MS
    assert r["lesson_text"] == base  # the first wording is kept
    assert json.loads(r["applies_to_json"]) == ["strategist", "engineer.flight"]  # no audience is dropped
    assert json.loads(r["evidence_refs_json"]) == ["qual:Q-1", "flight:F-2"]


def test_different_text_expired_or_revoked_lessons_are_not_merged(tmp_path):
    eng, router = make_engine(tmp_path), Router(Spawner())
    with eng.begin() as c:
        router._write_lessons(c, TASK, [_lesson("Stand SR-3 shows periapsis margin of 20 km over the twin.")], T0_MS)
        router._write_lessons(c, TASK, [_lesson("Pad dish payback measured at 520 ticks, not 212.")], T0_MS)
        c.execute(text("UPDATE lessons SET status = 'revoked' WHERE lesson_id = 'L-2'"))
        router._write_lessons(c, TASK, [_lesson("Pad dish payback measured at 520 ticks, not 212.")], T0_MS + 1)
        late = T0_MS + LESSON_TTL_MS + 1  # L-1 is past expiry even though housekeeping has not run yet
        router._write_lessons(c, TASK, [_lesson("Stand SR-3 shows periapsis margin of 20 km over the twin.")], late)
        rows = _rows(c)
    assert [r["lesson_id"] for r in rows] == ["L-1", "L-2", "L-3", "L-4"]
    assert all(r["confirmed_count"] == 1 for r in rows)


def test_two_identical_lessons_in_one_task_merge(tmp_path):
    eng, router = make_engine(tmp_path), Router(Spawner())
    with eng.begin() as c:
        ids = router._write_lessons(c, TASK, [_lesson("Weather holds cost 40 ticks per launch window today."),
                                              _lesson("weather holds cost 40 ticks per launch window today.")],
                                    T0_MS)
        rows = _rows(c)
    assert ids == ["L-1", "L-1"] and len(rows) == 1 and rows[0]["confirmed_count"] == 2


def test_housekeeping_marks_past_due_lessons_expired(tmp_path):
    eng, router = make_engine(tmp_path), Router(Spawner())
    with eng.begin() as c:
        router._write_lessons(c, TASK, [_lesson("Old lesson about stage separation timing at 154 s.")], T0_MS)
        router._write_lessons(c, TASK, [_lesson("Fresh lesson about the reserve floor holding at $600k.")],
                              T0_MS + 1_000_000)
        c.execute(text("UPDATE lessons SET status = 'revoked' WHERE lesson_id = 'L-2'"))
        router._write_lessons(c, TASK, [_lesson("Newest lesson about pad turnaround of 90 ticks.")],
                              T0_MS + 2_000_000)
        router.housekeeping_5s(c, tick=950, at_ms=T0_MS + LESSON_TTL_MS + 10)
        status = {r["lesson_id"]: r["status"] for r in _rows(c)}
    assert status == {"L-1": "expired", "L-2": "revoked", "L-3": "active"}
