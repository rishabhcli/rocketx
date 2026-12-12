"""S1 CP4: qualify_program walked end to end on fixture rows (research/13 section 7.1), as the brief's Tests ask:
fixture qual_results drive every transition, the pipeline's G3 rows (one per finished stand run) decide HITL_OK,
reviews arrive as wf_signals, and the locked calibration must be for the program's blueprint.

The twin pipeline is faked by writing the rows it owns (qual_results, twin_runs, twin_calibrations); the stand is
an httpx.MockTransport. Run with -s to see each state printed. Nothing reaches the sim.
"""
import json

import httpx
import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import stands
from ground_segment.daemon.dispatcher import Dispatcher
from ground_segment.daemon.loop import Daemon
from ground_segment.daemon.stands import StandRunner

FUTURE = db.now_ms() + 10**9          # packets "received" in the future keep R15 (stale data) quiet
BP = "bp_starter_lifter_mk1"
ENV = {"destination_node": "sso_polar", "payload_mass_t_max": 9.25, "spaceport_id": "earth_esrange",
       "launch_azimuth_deg": -15.0, "blueprint_id": BP}
SRC = "def step(t, m):\n    return {}\n"


class World:
    """The DB plus a fake stand and a fake qualification pipeline (the rows S2's twin process writes)."""

    def __init__(self, engine, stand=None, enabled=True):
        self.engine, self.seq, self.tick = engine, 1, 500
        self.stand = stand or (lambda req, body: httpx.Response(200, json=_ok(req)))
        self.calls = []
        self.g3_override = {}                       # label -> passed, to fake a pipeline verdict
        self.pipeline_on = True
        http = httpx.Client(base_url="https://sim.test", transport=httpx.MockTransport(self._handle))
        self.daemon = Daemon(engine, Dispatcher(engine, http, dispatch_enabled=enabled, sleep=lambda s: None), "me",
                             stand_runner=StandRunner(engine, http, dispatch_enabled=enabled))
        self.daemon.executor.dispatch_enabled = enabled
        with engine.begin() as c:
            c.execute(text("INSERT INTO telemetry (stream_epoch, tick, seq, cash_usd, credit_debt_usd, home_wind_shear_ms, "
                           "payload_json) VALUES (7, 500, 1, 3990000, 0, 11.0, '{}')"))
        self.advance(0)

    def _handle(self, req):
        body = json.loads(req.content)
        self.calls.append((req.url.path, body))
        return self.stand(req, body)

    def advance(self, n=1):
        self.seq += 1
        self.tick += n
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json, received_ms, source) "
                           "VALUES (7, :s, :t, 'telemetry_pulse', '{}', :r, 'ws')"), {"s": self.seq, "t": self.tick, "r": FUTURE})
            c.execute(text("""INSERT INTO telemetry (stream_epoch,tick,seq,cash_usd,credit_debt_usd,
                home_wind_shear_ms,payload_json)
                SELECT 7,:t,:s,cash_usd,credit_debt_usd,home_wind_shear_ms,'{}' FROM telemetry
                WHERE tick<:t ORDER BY tick DESC LIMIT 1 ON CONFLICT DO NOTHING"""), {"t": self.tick, "s": self.seq})
            db.advance_cursor(c, 7, self.seq, self.tick)

    def tick_once(self, n=1):
        for _ in range(n):
            self.pipeline_g3()
            self.daemon.tick_once()
            self.advance()

    # ---- the rows the twin pipeline owns --------------------------------------------------
    def program(self, h, mode="flight", env=ENV, patch_ref=None):
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json, envelope_json, "
                           "patch_ref, status, created_ms) VALUES (:h, :m, :ph, :h, :src, '{}', :e, :pr, 'draft', 1)"),
                      {"h": h, "m": mode, "ph": "ascent" if mode == "flight" else "site", "src": SRC,
                       "e": json.dumps(env), "pr": patch_ref})

    def qual(self, h, gate, passed=True, mode="flight", run_ref=None, at=None, scenario=None):
        with self.engine.begin() as c:
            qid = f"Q-{db.next_counter(c, 'Q')}"
            c.execute(text("INSERT INTO qual_results (qual_id, program_hash, gate, mode, scenario, passed, status, run_ref, "
                           "metrics_json, created_tick, created_ms) VALUES (:q, :h, :g, :m, :sc, :p, 'done', :r, '{}', :t, :at)"),
                      {"q": qid, "h": h, "g": gate, "m": mode, "sc": scenario, "p": int(passed), "r": run_ref,
                       "t": self.tick, "at": at or db.now_ms()})
        return qid

    def sweep(self, h, shear):
        """G2 with its twin_runs row, the way ground_segment/twin/api.py run_flight records the sweep's inputs."""
        with self.engine.begin() as c:
            rid = f"TR-{db.next_counter(c, 'TR')}"
            c.execute(text("INSERT INTO twin_runs (run_id, kind, program_hash, params_json, seeds_json, passed, pass_count, "
                           "run_count, summary_json, created_ms) VALUES (:r, 'flight_sweep', :h, '{}', '[]', 1, 50, 50, :s, 1)"),
                      {"r": rid, "h": h, "s": json.dumps({"inputs": {"wind_shear_ms": shear}})})
        return self.qual(h, "G2", run_ref=rid)

    def pipeline_g3(self):
        """One G3 row per finished stand run (run_ref = SR-n), judged on the stand response."""
        if not self.pipeline_on:
            return
        with self.engine.connect() as c:
            rows = c.execute(text("""SELECT s.*, p.mode FROM stand_runs s JOIN programs p ON p.program_hash = s.program_hash
                                     WHERE s.status = 'done' AND NOT EXISTS (SELECT 1 FROM qual_results q
                                       WHERE q.gate = 'G3' AND q.run_ref = s.stand_run_id)""")).mappings().all()
        for r in rows:
            label = json.loads(r["request_json"])["label"]
            passed = self.g3_override.get(label, stands.outcome_passed(r["kind"], dict(r)))
            self.qual(r["program_hash"], "G3", passed=bool(passed), mode=r["mode"], run_ref=r["stand_run_id"],
                      scenario=label)

    def calibration(self, cal_id, hitl_qual_ref, verdict="locked"):
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO twin_calibrations (calibration_id, hitl_qual_ref, twin_run_id, diff_json, "
                           "constants_json, verdict, locked_ms, created_ms) VALUES (:c, :q, 'TR-1', '{}', '{}', :v, :l, 1)"),
                      {"c": cal_id, "q": hitl_qual_ref, "v": verdict, "l": db.now_ms() if verdict == "locked" else None})

    # ---- the rows the router owns ---------------------------------------------------------
    def review(self, rid, kind, subject, decision="approve", canary=0):
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO reviews (review_id, task_id, subject_kind, subject_id, rules_verdict, evidence_verdict, "
                           "reproduced, reproduced_verified, findings_json, cannot_verify_json, decision, canary, created_ms) "
                           "VALUES (:r, 't', :k, :s, 'pass', 'pass', 1, 1, '[]', '[]', :d, :c, :t)"),
                      {"r": rid, "k": kind, "s": subject, "d": decision, "c": canary, "t": db.now_ms()})

    def patch(self, pid, status="in_review", canary=0, table="patches"):
        with self.engine.begin() as c:
            if table == "patches":
                c.execute(text("INSERT INTO patches (patch_id, task_id, base_program_hash, params_json, hypothesis, "
                               "expected_effect, red_run_id, green_run_id, green_claims_json, fix_round, status, canary, "
                               "created_ms) VALUES (:p, 't', 'sha256:base', '{}', 'h', 'e', 'TR-1', 'TR-2', '[]', 3, :s, :c, 1)"),
                          {"p": pid, "s": status, "c": canary})
            else:
                c.execute(text("INSERT INTO site_patches (patch_id, task_id, assembly_id, base_program_hash, change_kind, "
                               "params_json, hypothesis, red_run_id, green_run_id, scenarios_json, green_claims_json, "
                               "fix_round, status, canary, created_ms) VALUES (:p, 't', 'kit', 'sha256:base', 'params', '{}', "
                               "'h', 'TR-1', 'TR-2', '[]', '[]', 1, :s, :c, 1)"), {"p": pid, "s": status, "c": canary})

    # ---- reads -----------------------------------------------------------------------------
    def q(self, sql, **kw):
        with self.engine.connect() as c:
            return c.execute(text(sql), kw).fetchall()

    def state(self, mid="QP-1"):
        s = self.q("SELECT state FROM missions WHERE mission_id = :m", m=mid)[0][0]
        print(f"tick {self.tick}: {mid} {s}")
        return s

    def mid(self, h):
        return self.q("SELECT mission_id FROM missions WHERE subject_ref = :s", s=f"program:{h}")[0][0]

    def trail(self, mid="QP-1"):
        return [r[0] for r in self.q("SELECT to_state FROM mission_events WHERE mission_id = :m ORDER BY event_seq", m=mid)]


def _ok(req):
    return {"outcome": "survived", "min_health": 0.97} if req.url.path.endswith("/autonomy") else {"outcome": "success"}


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


def to_sweep_ok(w, h="sha256:asc", mode="flight", shear=6.5):
    """DRAFT -> LINT_OK -> TWIN_OK -> SWEEP_OK on fixture G0/G1/G2 rows, printing each state."""
    w.tick_once()
    assert w.state() == "DRAFT"
    w.qual(h, "G0", mode=mode)
    w.tick_once()
    assert w.state() == "LINT_OK"
    w.qual(h, "G1", mode=mode)
    w.tick_once()
    assert w.state() == "TWIN_OK"
    if mode == "flight":
        w.sweep(h, shear)
    else:
        w.qual(h, "G2", mode=mode)
    w.tick_once()
    assert w.state() == "SWEEP_OK"


def test_flight_walk_draft_to_released_on_fixture_rows(engine):
    w = World(engine)
    w.program("sha256:asc", patch_ref="human:1")
    to_sweep_ok(w)

    w.review("R-1", "program", "sha256:asc")              # the router writes the review; the daemon records a signal
    w.tick_once()
    assert w.state() == "REVIEW_OK"
    assert w.q("SELECT signal_name, dedupe_key, consumed FROM wf_signals") == [("review", "R-1", 1)]

    w.tick_once(6)
    bodies = [b for _, b in w.calls]
    assert [(b.get("dispersion_seed"), b.get("wind_shear_ms")) for b in bodies] == [
        (None, None), (1, 6.5), (2, 6.5), (3, 6.5)]          # nominal leaves shear to the server; seeds send the G2 sweep's
    assert all(b["payload_mass_t"] == 9.25 and b["spaceport_id"] == "earth_esrange" and b["launch_azimuth_deg"] == -15.0
               and b["script"] == SRC and b["blueprint_id"] == BP for b in bodies)
    assert w.state() == "CALIBRATION_PENDING"
    g3 = w.q("SELECT qual_id FROM qual_results WHERE gate = 'G3' ORDER BY created_ms, qual_id")
    ev = w.q("SELECT evidence_ref FROM mission_events WHERE to_state = 'HITL_OK'")
    assert ev == [(f"qual:{g3[-1][0]}",)]

    w.calibration("CAL-1", f"qual:{g3[0][0]}")            # the pipeline locks the calibration built from the nominal run
    w.tick_once()
    assert w.state() == "CALIBRATION_PENDING"             # waits for G1 + G2 re-run on the calibrated twin
    at = db.now_ms() + 1000
    w.qual("sha256:asc", "G1", at=at)
    w.qual("sha256:asc", "G2", at=at)
    w.tick_once()
    assert w.state() == "RELEASED"
    assert w.trail() == ["LINT_OK", "TWIN_OK", "SWEEP_OK", "REVIEW_OK", "HITL_OK", "CALIBRATION_PENDING", "RELEASED"]
    assert w.q("SELECT status FROM programs") == [("draft",)]   # programs.status is the pipeline's to write
    w.tick_once(3)
    assert len(w.calls) == 4


def test_seeded_runs_send_the_g2_sweep_wind_shear(engine):
    """research/13 10.4: hitl_seeded shots come from the G2 sweep, so seeds 1-3 must run at the sweep's shear."""
    w = World(engine)
    w.program("sha256:asc")
    to_sweep_ok(w, shear=6.5)
    w.qual("sha256:asc", "G2R")
    w.tick_once(6)
    assert [(b.get("dispersion_seed"), b.get("wind_shear_ms")) for _, b in w.calls] == [
        (None, None), (1, 6.5), (2, 6.5), (3, 6.5)]
    params = json.loads(w.q("SELECT params_json FROM missions")[0][0])
    assert params["seeded_wind_shear_ms"] == 6.5 and params["seeded_wind_shear_source"] == "g2_sweep"


def test_seeded_runs_fall_back_to_live_shear_without_a_recorded_sweep(engine):
    w = World(engine)                                      # live home_wind_shear_ms = 11.0
    w.program("sha256:asc")
    w.tick_once()
    for gate in ("G0", "G1", "G2", "G2R"):                 # G2 without a twin run: no recorded sweep shear
        w.qual("sha256:asc", gate)
    w.tick_once(9)
    assert [b.get("wind_shear_ms") for _, b in w.calls] == [None, 11.0, 11.0, 11.0]


def test_seeded_runs_hold_when_no_shear_is_known(engine):
    w = World(engine)
    with engine.begin() as c:
        c.execute(text("UPDATE telemetry SET home_wind_shear_ms = NULL"))
    w.program("sha256:asc")
    w.tick_once()
    for gate in ("G0", "G1", "G2", "G2R"):
        w.qual("sha256:asc", gate)
    w.tick_once(9)
    assert len(w.calls) == 1 and w.state() == "REVIEW_OK"  # the nominal ran; the seeds wait
    assert ("guard:wind_shear",) in w.q("SELECT rule_id FROM policy_blocks")

def test_locked_calibration_already_there_releases_at_hitl_ok(engine):
    w = World(engine)
    w.program("sha256:old")
    w.qual("sha256:old", "G3", run_ref="SR-0")            # an earlier program of the same blueprint
    w.calibration("CAL-1", "qual:Q-1")
    w.program("sha256:asc", patch_ref="human:2")
    w.tick_once()                                          # QP-1 (old) and QP-2 (asc) start
    for gate in ("G0", "G1"):
        w.qual("sha256:asc", gate)
    w.sweep("sha256:asc", 4.0)
    w.qual("sha256:asc", "G2R")   # the pipeline mirrors the approving review
    w.tick_once(12)
    assert w.state(w.mid("sha256:asc")) == "RELEASED"
    assert w.trail(w.mid("sha256:asc"))[-2:] == ["HITL_OK", "RELEASED"]


def test_calibration_for_another_blueprint_does_not_release(engine):
    w = World(engine)
    w.program("sha256:other", env={**ENV, "blueprint_id": "bp_heavy"})
    w.qual("sha256:other", "G3", run_ref="SR-0")
    w.calibration("CAL-1", "qual:Q-1")                     # locked, but for bp_heavy
    w.program("sha256:asc", patch_ref="human:2")
    w.tick_once()
    for gate in ("G0", "G1"):
        w.qual("sha256:asc", gate)
    w.sweep("sha256:asc", 4.0)
    w.qual("sha256:asc", "G2R")   # the pipeline mirrors the approving review
    w.tick_once(12)
    assert w.state(w.mid("sha256:asc")) == "CALIBRATION_PENDING"


def test_recalibrated_sweep_failure_rejects(engine):
    w = World(engine)
    w.program("sha256:asc")
    to_sweep_ok(w)
    w.qual("sha256:asc", "G2R")   # the pipeline mirrors the approving review
    w.tick_once(7)
    assert w.state() == "CALIBRATION_PENDING"
    first_g3 = w.q("SELECT qual_id FROM qual_results WHERE gate = 'G3' ORDER BY created_ms, qual_id")[0][0]
    w.calibration("CAL-1", f"qual:{first_g3}")
    at = db.now_ms() + 1000
    w.qual("sha256:asc", "G1", at=at)
    bad = w.qual("sha256:asc", "G2", passed=False, at=at)
    w.tick_once()
    assert w.state() == "REJECTED"
    assert w.q("SELECT evidence_ref FROM mission_events WHERE to_state = 'REJECTED'") == [(f"qual:{bad}",)]


def test_g3_failure_rejects_with_its_qual_ref_and_stops_spending(engine):
    w = World(engine)
    w.g3_override = {"seed2": False}
    w.program("sha256:asc")
    to_sweep_ok(w)
    w.qual("sha256:asc", "G2R")   # the pipeline mirrors the approving review
    w.tick_once(8)
    assert w.state() == "REJECTED"
    assert [b.get("dispersion_seed") for _, b in w.calls] == [None, 1, 2]     # seed 3 never ran
    bad = w.q("SELECT qual_id FROM qual_results WHERE gate = 'G3' AND passed = 0")[0][0]
    assert w.q("SELECT trigger_name, evidence_ref FROM mission_events WHERE to_state = 'REJECTED'") == [
        ("G3_fail", f"qual:{bad}")]


def test_pipeline_g3_row_is_the_verdict_not_the_daemons_read(engine):
    w = World(engine)
    w.g3_override = {"nominal": False}                    # the stand said success, the pipeline's G3 row says fail
    w.program("sha256:asc")
    to_sweep_ok(w)
    w.qual("sha256:asc", "G2R")   # the pipeline mirrors the approving review
    w.tick_once(4)
    assert w.state() == "REJECTED"


def test_unreadable_result_waits_for_the_pipeline_before_spending_more(engine):
    w = World(engine, stand=lambda req, body: httpx.Response(200, json={"result": {"status": "weird"}}))
    w.pipeline_on = False
    w.program("sha256:asc")
    to_sweep_ok(w)
    w.qual("sha256:asc", "G2R")   # the pipeline mirrors the approving review
    w.tick_once(5)
    assert len(w.calls) == 1 and w.state() == "REVIEW_OK"  # no G3 row yet and no readable pass: nothing more is spent
    sr = w.q("SELECT stand_run_id FROM stand_runs")[0][0]
    w.qual("sha256:asc", "G3", passed=True, run_ref=sr)    # the pipeline judges it a pass
    w.tick_once(2)
    assert len(w.calls) == 2


def test_site_walk_four_scenarios_to_released(engine):
    w = World(engine)
    w.program("sha256:fdir", mode="site", env={"blueprint_id": "bp-kit-1", "scenarios_passed": []},
              patch_ref="human:1")
    to_sweep_ok(w, "sha256:fdir", mode="site")
    w.qual("sha256:fdir", "G2R", mode="site")   # the pipeline mirrors the approving review
    w.tick_once(8)
    assert [b["scenario"] for _, b in w.calls] == ["high_heat", "cme_storm", "kessler_debris", "orbital_conjunction"]
    assert all(b == {"code": SRC, "scenario": b["scenario"], "ticks": 72, "seed": 42} for _, b in w.calls)
    assert w.state() == "RELEASED"                         # site programs skip calibration in Tier 1


def test_review_reject_rejects(engine):
    w = World(engine)
    w.program("sha256:asc", patch_ref="human:1")
    to_sweep_ok(w)
    w.review("R-9", "program", "sha256:asc", decision="approve", canary=1)   # a canary review is never a signal
    w.tick_once()
    assert w.state() == "SWEEP_OK" and w.q("SELECT count(*) FROM wf_signals") == [(0,)]
    w.review("R-1", "program", "sha256:asc", decision="reject")
    w.tick_once()
    assert w.state() == "REJECTED"
    assert w.q("SELECT trigger_name, evidence_ref FROM mission_events WHERE to_state = 'REJECTED'") == [
        ("review_reject", "R-1")]


def test_review_reject_of_a_parked_patch_parks(engine):
    w = World(engine)
    w.patch("P-3", status="parked")                        # the router parked it after round 3
    w.program("sha256:p3", patch_ref="P-3")
    w.tick_once()
    for gate in ("G0", "G1"):
        w.qual("sha256:p3", gate)
    w.sweep("sha256:p3", 4.0)
    w.tick_once(3)
    assert w.state() == "SWEEP_OK"
    w.review("R-2", "patch", "P-3", decision="reject")
    w.tick_once()
    assert w.state() == "PARKED"
    assert w.calls == []


def test_canary_programs_never_start_a_workflow(engine):
    w = World(engine)
    w.patch("P-7", canary=1)
    w.patch("SP-2", canary=1, table="site_patches")
    w.program("sha256:c5", patch_ref="P-7")
    w.program("sha256:c7", mode="site", env={}, patch_ref="SP-2")
    w.program("sha256:real", patch_ref="human:1")
    w.tick_once(3)
    assert w.q("SELECT mission_id, subject_ref FROM missions") == [("QP-1", "program:sha256:real")]
    assert w.q("SELECT count(*) FROM stand_runs") == [(0,)]


def test_unexpected_stand_status_holds_instead_of_resubmitting(engine):
    w = World(engine, stand=lambda req, body: httpx.Response(401, json={"error": "unauthorized"}))
    w.program("sha256:asc")
    to_sweep_ok(w)
    w.qual("sha256:asc", "G2R")   # the pipeline mirrors the approving review
    w.tick_once(15)
    assert len(w.calls) == 1 and w.state() == "REVIEW_OK"
    assert ("stand:http",) in w.q("SELECT rule_id FROM policy_blocks")


def test_ambiguous_result_is_never_blindly_resubmitted(engine):
    def reset(req, body):
        raise httpx.ConnectError("connection reset by peer")

    w = World(engine, stand=reset)
    w.program("sha256:asc")
    to_sweep_ok(w)
    w.qual("sha256:asc", "G2R")   # the pipeline mirrors the approving review
    w.tick_once(9)
    assert len(w.calls) == 1                               # nothing more inside the 10-tick wait (research/13 5.1)
    w.tick_once(30)
    assert len(w.calls) == 2                               # one resubmit as a NEW row, then a person must look
    assert w.q("SELECT stand_run_id, status FROM stand_runs ORDER BY created_ms, stand_run_id") == [
        ("SR-1", "transport_unknown"), ("SR-2", "transport_unknown")]
    assert ("stand:transport",) in w.q("SELECT rule_id FROM policy_blocks")


def test_r8_counts_stand_runs_requested_earlier_in_the_same_tick(engine):
    w = World(engine)
    with engine.begin() as c:
        c.execute(text("INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, request_json, status, "
                       "cost_usd, created_tick, created_ms, updated_ms) VALUES ('SR-0', 'flight', 'h', 'QP-0', '{}', "
                       "'done', 37000, 1, :t, :t)"), {"t": db.now_ms()})
    for h in ("sha256:a", "sha256:b"):
        w.program(h)
    w.tick_once()
    for h in ("sha256:a", "sha256:b"):
        w.qual(h, "G0")
        w.qual(h, "G1")
        w.sweep(h, 4.0)
    w.tick_once(3)
    w.qual("sha256:a", "G2R")   # the pipeline mirrors the approving review
    w.qual("sha256:b", "G2R")   # the pipeline mirrors the approving review
    w.tick_once()
    assert w.state("QP-1") == w.state("QP-2") == "REVIEW_OK"
    w.pipeline_on = False
    w.tick_once()                                          # both ask for a $2,000 nominal run in the same tick
    assert len(w.calls) == 1                               # 37k + 2k fits under 40k; the second 2k would not
    assert w.q("SELECT rule_id, intent_ref FROM policy_blocks") == [("R8", "mission:QP-2:stand:nominal")]
