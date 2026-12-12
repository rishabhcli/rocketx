"""Called Shots grader rules (research/13 §10.4, research/15 §3, research/14 §8 fixture F7)."""
import json

import pytest
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.pricer import grader

REG_COLS = ("prediction_id", "kind", "subject_ref", "metric", "unit", "point_value", "lo_value", "hi_value",
            "basis_ref", "made_tick", "made_ms", "due_tick")


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    yield eng
    eng.dispose()


# ---- fixture builders ------------------------------------------------------------

def add_pred(c, pid, kind, subject_ref, metric, lo, hi, made_tick, *, unit=None, point=None,
             basis_ref="twin:TR-1", due_tick=None):
    units = {"apoapsis_km": "km", "periapsis_km": "km", "max_q_kpa": "kpa", "orbit_ok": "bool",
             "revenue_per_tick_usd": "usd_per_tick", "payback_ticks": "ticks", "delta_nev_usd": "usd",
             "cash_usd": "usd", "nev_usd": "usd", "arrival_tick": "tick"}
    c.execute(text("""
        INSERT INTO predictions (prediction_id, kind, subject_ref, metric, unit, point_value, lo_value, hi_value,
                                 basis_ref, made_tick, made_ms, due_tick, status)
        VALUES (:pid, :kind, :subject_ref, :metric, :unit, :point, :lo, :hi, :basis_ref, :made_tick, :made_ms,
                :due_tick, 'open')"""),
              {"pid": pid, "kind": kind, "subject_ref": subject_ref, "metric": metric,
               "unit": unit or units[metric], "point": point, "lo": lo, "hi": hi, "basis_ref": basis_ref,
               "made_tick": made_tick, "made_ms": 1000 + made_tick, "due_tick": due_tick})


def add_telemetry(c, tick, *, compute=0.0, power=0.0, cash=1e6, epoch=0, seq=None):
    c.execute(text("""
        INSERT INTO telemetry (stream_epoch, tick, seq, cash_usd, credit_debt_usd, beamed_power_revenue_usd,
                               orbital_compute_revenue_usd, payload_json)
        VALUES (:e, :t, :s, :cash, 0, :p, :comp, '{}')"""),
              {"e": epoch, "t": tick, "s": tick + 10000 if seq is None else seq, "cash": cash, "p": power,
               "comp": compute})


def add_nev(c, tick, nev, cash=1e6):
    c.execute(text("""
        INSERT INTO nev_samples (tick, nev_usd, cash_usd, debt_usd, lane_breakdown_json)
        VALUES (:t, :n, :c, 0, '{}')"""), {"t": tick, "n": nev, "c": cash})


def add_stand(c, sr, qid, program_hash, created_tick, response, *, seed=None, scenario=None):
    req = {"program_id": "gnc-1", "phase": "ascent"}
    if seed is not None:
        req["dispersion_seed"] = seed
    c.execute(text("""
        INSERT INTO stand_runs (stand_run_id, kind, program_hash, mission_id, request_json, status, http_status,
                                response_json, created_tick, created_ms, updated_ms)
        VALUES (:sr, 'flight', :h, 'QP-1', :req, 'done', 200, :resp, :t, 1, 1)"""),
              {"sr": sr, "h": program_hash, "req": json.dumps(req), "resp": json.dumps(response), "t": created_tick})
    c.execute(text("""
        INSERT INTO qual_results (qual_id, program_hash, gate, mode, scenario, passed, status, run_ref,
                                  metrics_json, created_tick, created_ms)
        VALUES (:q, :h, 'G3', 'flight', :sc, 1, 'done', :sr, '{}', :t, 1)"""),
              {"q": qid, "h": program_hash, "sc": scenario, "sr": sr, "t": created_tick})


def add_launch(c, mission_id, batch_id, assembly_id, sent_tick):
    actions = [{"kind": "launch_transit", "assembly_id": assembly_id, "destination_node": "leo_return"}]
    c.execute(text("""
        INSERT INTO batches (batch_id, mission_id, step, attempt, actions_json, status, sent_tick,
                             created_ms, updated_ms)
        VALUES (:b, :m, 'launch', 1, :a, 'confirmed', :t, 1, 1)"""),
              {"b": batch_id, "m": mission_id, "a": json.dumps(actions), "t": sent_tick})


def add_flight(c, flight_id, tick, assembly_id, apo_m, peri_m, q_pa, outcome="success"):
    c.execute(text("""
        INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, achieved_apoapsis_m,
                                 achieved_periapsis_m, peak_q_pa, payload_json)
        VALUES (:f, :t, :a, 'ascent', :o, '', :apo, :peri, :q, '{}')"""),
              {"f": flight_id, "t": tick, "a": assembly_id, "o": outcome, "apo": apo_m, "peri": peri_m, "q": q_pa})


def add_directive(c, did, tick, forecast, status="applied", canary=0):
    c.execute(text("""
        INSERT INTO directives (directive_id, task_id, tick, status, directive_json, forecast_json,
                                clamp_notes_json, applied_tick, expires_tick, canary)
        VALUES (:d, 't', :t, :s, '{}', :f, '[]', :at, :e, :canary)"""),
              {"d": did, "t": tick, "s": status, "f": forecast if isinstance(forecast, str) else db.dumps_json(forecast),
               "at": tick if status == "applied" else None, "e": tick + 600, "canary": canary})


def row(eng, pid):
    with eng.connect() as c:
        return c.execute(text("SELECT * FROM predictions WHERE prediction_id = :p"), {"p": pid}).mappings().one()


def all_rows(eng):
    with eng.connect() as c:
        return [dict(r) for r in c.execute(text("SELECT * FROM predictions ORDER BY prediction_id")).mappings()]


# ---- rules -----------------------------------------------------------------------

def test_hit_and_miss_from_stand_response(engine):
    with engine.begin() as c:
        add_pred(c, "PR-1", "hitl_nominal", "program:abc:seed0", "max_q_kpa", 42.0, 46.0, 100, point=44.0)
        add_pred(c, "PR-2", "hitl_nominal", "program:abc:seed0", "apoapsis_km", 200.0, 210.0, 100)
        add_pred(c, "PR-3", "hitl_seeded", "program:abc:seed2", "orbit_ok", 1, 1, 100)
        add_stand(c, "SR-1", "Q-1", "abc", 105, {"outcome": "success", "peak_q_pa": 44600.0,
                                                 "achieved_apoapsis_m": 224800.0, "achieved_periapsis_m": 162400.0})
        add_stand(c, "SR-2", "Q-2", "abc", 106, {"outcome": "rud"}, seed=2)
        add_telemetry(c, 110)
    assert grader.grade_once(engine) == 3
    r1, r2, r3 = row(engine, "PR-1"), row(engine, "PR-2"), row(engine, "PR-3")
    assert (r1["status"], r1["observed_value"], r1["observed_ref"], r1["observed_tick"]) == ("hit", 44.6, "qual:Q-1", 105)
    assert (r2["status"], r2["observed_value"]) == ("miss", 224.8)
    assert (r3["status"], r3["observed_value"], r3["observed_ref"]) == ("miss", 0.0, "qual:Q-2")
    assert r1["graded_tick"] == 110 and r1["graded_ms"] is not None


def test_flight_graded_from_flight_logs(engine):
    with engine.begin() as c:
        add_pred(c, "PR-1", "flight", "batch:m:LM-D-1-0:launch:1", "periapsis_km", 150.0, 170.0, 200)
        add_launch(c, "LM-D-1-0", "m:LM-D-1-0:launch:1", "asm_1", 201)
        add_flight(c, "flt-1", 208, "asm_1", 224800.0, 162400.0, 31200.0)
    assert grader.grade_once(engine, now_tick=210) == 1
    r = row(engine, "PR-1")
    assert (r["status"], r["observed_value"], r["observed_ref"], r["observed_tick"]) == ("hit", 162.4, "flight:flt-1", 208)


def test_void_backdated(engine):
    """Registered after the event: observed_tick <= made_tick is void even inside the band."""
    with engine.begin() as c:
        add_pred(c, "PR-1", "weather_go", "stand:SR-7", "max_q_kpa", 40.0, 50.0, 300)
        add_stand(c, "SR-7", "Q-7", "abc", 299, {"outcome": "success", "peak_q_pa": 45000.0}, scenario="weather_go")
    grader.grade_once(engine, now_tick=310)
    r = row(engine, "PR-1")
    assert (r["status"], r["observed_value"], r["observed_tick"]) == ("void", 45.0, 299)


def test_void_never_happened(engine):
    """No evidence 600 ticks after made_tick (due_tick NULL), or 30 ticks after due_tick."""
    with engine.begin() as c:
        add_pred(c, "PR-1", "flight", "batch:m:LM-X:launch:1", "apoapsis_km", 200, 250, 100)
        add_pred(c, "PR-2", "directive_forecast", "directive:D-9", "nev_usd", 1, 2, 100, due_tick=200,
                 basis_ref="directive:D-9")
    grader.grade_once(engine, now_tick=230)            # within the windows: stay open
    assert row(engine, "PR-1")["status"] == "open" and row(engine, "PR-2")["status"] == "open"
    grader.grade_once(engine, now_tick=231)
    assert row(engine, "PR-2")["status"] == "void" and row(engine, "PR-1")["status"] == "open"
    grader.grade_once(engine, now_tick=701)
    r = row(engine, "PR-1")
    assert r["status"] == "void" and r["observed_value"] is None and r["graded_tick"] == 701


def test_payback_overdue_is_miss(engine):
    with engine.begin() as c:
        c.execute(text("""INSERT INTO payback_rows (row_id, tick, lane, option_key, capex_usd, revenue_per_tick_usd,
                                                    payback_ticks, inputs_json)
                          VALUES ('pb-1', 90, 'b_compute', 'kit_leo', 10000, 100, 100, '{}')"""))
        add_pred(c, "PR-1", "payback", "mission:LM-D-2-0", "payback_ticks", 75, 125, 100,
                 basis_ref="metric:payback:kit_leo", due_tick=225)
        for t in range(100, 230):
            add_telemetry(c, t, compute=50.0 * (t - 100))   # half the forecast rate: 200 ticks to pay back
    grader.grade_once(engine)
    r = row(engine, "PR-1")
    assert r["status"] == "miss" and r["observed_value"] is None and r["observed_tick"] >= 225


def test_payback_hit(engine):
    with engine.begin() as c:
        c.execute(text("""INSERT INTO payback_rows (row_id, tick, lane, option_key, capex_usd, revenue_per_tick_usd,
                                                    payback_ticks, inputs_json)
                          VALUES ('pb-1', 90, 'b_compute', 'kit_leo', 10000, 100, 100, '{}')"""))
        add_pred(c, "PR-1", "payback", "mission:LM-D-2-0", "payback_ticks", 75, 125, 100,
                 basis_ref="metric:payback:kit_leo", due_tick=225)
        for t in range(100, 205):
            add_telemetry(c, t, compute=1000.0 + 100.0 * (t - 100))   # base 1,000 at made_tick; +100/tick
    grader.grade_once(engine)
    r = row(engine, "PR-1")
    assert (r["status"], r["observed_value"], r["observed_tick"], r["observed_ref"]) == \
        ("hit", 100.0, 200, "packet:0:10200")


def test_nev_experiment_and_transfer_arrival(engine):
    with engine.begin() as c:
        add_pred(c, "PR-1", "nev_experiment", "experiment:X-1", "delta_nev_usd", 100, 500, 50,
                 basis_ref="metric:nev@50")
        c.execute(text("""INSERT INTO nev_experiments (experiment_id, hypothesis, action_ref, start_tick, end_tick,
                                                       nev_before_usd, nev_after_usd, delta_usd)
                          VALUES ('X-1', 'h', 'batch:b', 50, 80, 1000, 1300, 300)"""))
        add_nev(c, 50, 1000)
        add_nev(c, 80, 1300)
        add_pred(c, "PR-2", "transfer_arrival", "batch:m:LM-D-3-0:transit:1", "arrival_tick", 119, 121, 60)
        c.execute(text("""INSERT INTO batches (batch_id, mission_id, step, attempt, actions_json, status, sent_tick,
                                               created_ms, updated_ms)
                          VALUES ('m:LM-D-3-0:transit:1', 'LM-D-3-0', 'transit', 1, :a, 'confirmed', 61, 1, 1)"""),
                  {"a": json.dumps([{"kind": "launch_transit", "assembly_id": "asm_2",
                                     "destination_node": "geo_ring", "tof_hours": 5.29}])})
        for t, node, transit in ((70, None, 1), (122, "geo_ring", 0)):
            add_telemetry(c, t)
            c.execute(text("""INSERT INTO assembly_telemetry (assembly_id, tick, stream_epoch, node_id, in_transit,
                                                              link_tier, shape, payload_json)
                              VALUES ('asm_2', :t, 0, :n, :i, 'unknown', 'full', '{}')"""),
                      {"t": t, "n": node, "i": transit})
    grader.grade_once(engine)
    r1, r2 = row(engine, "PR-1"), row(engine, "PR-2")
    assert (r1["status"], r1["observed_value"], r1["observed_ref"], r1["observed_tick"]) == \
        ("hit", 300.0, "metric:nev@80", 80)
    assert (r2["status"], r2["observed_value"], r2["observed_ref"]) == ("miss", 122.0, "packet:0:10122")


def test_idempotent_and_registrations_unchanged(engine):
    with engine.begin() as c:
        add_pred(c, "PR-901", "hitl_nominal", "qual:Q-1", "max_q_kpa", 42.0, 46.0, 100, point=44.0)
        add_pred(c, "PR-902", "flight", "batch:m:LM-Z:launch:1", "apoapsis_km", 200, 250, 100)   # stays open
        add_stand(c, "SR-1", "Q-1", "abc", 105, {"outcome": "success", "peak_q_pa": 44600.0})
        add_directive(c, "D-1", 100, {"metric": "cash_usd", "lo": 1, "hi": 2, "horizon_ticks": 60,
                                      "basis_refs": ["metric:cash_usd"]})
        add_telemetry(c, 120)
    before = {r["prediction_id"]: {k: r[k] for k in REG_COLS} for r in all_rows(engine)}
    grader.grade_once(engine)
    first = all_rows(engine)
    assert {r["prediction_id"]: {k: r[k] for k in REG_COLS} for r in first if r["prediction_id"] in before} == before
    assert grader.grade_once(engine) == 0
    assert all_rows(engine) == first
    with engine.connect() as c:
        assert c.execute(text("SELECT next_value FROM id_counters WHERE counter_name = 'PR'")).scalar_one() == 2


def test_graded_row_is_never_regraded(engine):
    with engine.begin() as c:
        add_pred(c, "PR-1", "hitl_nominal", "qual:Q-1", "max_q_kpa", 42.0, 46.0, 100)
        add_stand(c, "SR-1", "Q-1", "abc", 105, {"outcome": "success", "peak_q_pa": 44600.0})
    grader.grade_once(engine, now_tick=110)
    with engine.begin() as c:   # evidence changes after grading: the shot stays as graded
        c.execute(text("UPDATE stand_runs SET response_json = :r"), {"r": json.dumps({"peak_q_pa": 99000.0})})
    grader.grade_once(engine, now_tick=120)
    r = row(engine, "PR-1")
    assert (r["status"], r["observed_value"], r["graded_tick"]) == ("hit", 44.6, 110)


# ---- directive_forecast copy -----------------------------------------------------

def test_directive_forecast_copy_and_grade(engine):
    with engine.begin() as c:
        add_directive(c, "D-1", 100, {"metric": "nev_usd", "lo": 7e6, "hi": 9e6, "horizon_ticks": 60,
                                      "basis_refs": ["metric:nev_usd"]})
        add_directive(c, "D-2", 100, "{}")                                    # v1 without a forecast: skipped
        add_directive(c, "D-3", 100, {"metric": "cash_usd", "lo": 1, "hi": 2, "horizon_ticks": 60,
                                      "basis_refs": ["metric:cash_usd"]}, status="rejected")
        add_directive(c, "D-4", 100, {"metric": "cash_usd", "lo": 1, "hi": 2, "horizon_ticks": 60,
                                      "basis_refs": ["metric:cash_usd"]}, canary=1)
        add_directive(c, "D-5", 110, {"metric": "revenue_per_tick_usd", "lo": 800, "hi": 900,
                                      "horizon_ticks": 30, "basis_refs": ["metric:payback:kit_leo"]})
        add_nev(c, 150, 8e6)
    grader.grade_once(engine, now_tick=150)
    rows = {r["subject_ref"]: r for r in all_rows(engine)}
    assert set(rows) == {"directive:D-1", "directive:D-5"}
    d1 = rows["directive:D-1"]
    assert d1["prediction_id"].startswith("PR-")
    assert (d1["kind"], d1["metric"], d1["unit"], d1["lo_value"], d1["hi_value"], d1["made_tick"], d1["due_tick"],
            d1["basis_ref"], d1["status"]) == \
        ("directive_forecast", "nev_usd", "usd", 7e6, 9e6, 100, 160, "directive:D-1", "open")
    assert rows["directive:D-5"]["unit"] == "usd_per_tick"
    with engine.begin() as c:
        add_nev(c, 161, 8.5e6)
        add_telemetry(c, 139, compute=10000.0)
        add_telemetry(c, 140, compute=10850.0)
    grader.grade_once(engine, now_tick=170)
    rows = {r["subject_ref"]: r for r in all_rows(engine)}
    d1, d5 = rows["directive:D-1"], rows["directive:D-5"]
    assert (d1["status"], d1["observed_value"], d1["observed_ref"], d1["observed_tick"]) == \
        ("hit", 8.5e6, "metric:nev_usd@161", 161)
    assert (d5["status"], d5["observed_value"], d5["observed_ref"]) == ("hit", 850.0, "metric:revenue_per_tick_usd@140")
    grader.grade_once(engine, now_tick=171)
    assert len(all_rows(engine)) == 2   # copied once


# ---- fixture F7 (research/14 §8) -------------------------------------------------

F7_PREDICTIONS = [
    {"prediction_id": "PR-1", "kind": "flight", "metric": "apoapsis_km", "lo": 402.0, "hi": 431.0, "point": None,
     "basis_ref": "twin:TR-41", "subject_ref": "mission:LM-D-4-0", "made_tick": 500},
    {"prediction_id": "PR-2", "kind": "hitl_nominal", "metric": "max_q_kpa", "lo": 42.0, "hi": 46.0, "point": 44.1,
     "basis_ref": "twin:TR-15", "subject_ref": "qual:Q-3", "made_tick": 480},
    {"prediction_id": "PR-3", "kind": "asset_revenue", "metric": "revenue_per_tick_usd", "lo": 5200.0, "hi": 6400.0,
     "point": None, "basis_ref": "metric:payback:cluster_leo_duty0.43", "subject_ref": "mission:LM-D-5-0",
     "made_tick": 520},
]
F7_GOLDEN = [
    {"prediction_id": "PR-3", "kind": "asset_revenue", "metric": "revenue_per_tick_usd", "lo": 5200.0, "hi": 6400.0,
     "point": None, "observed": 4810.0, "status": "miss", "basis_ref": "metric:payback:cluster_leo_duty0.43",
     "observed_ref": "packet:0:6420", "made_tick": 520, "graded_tick": 560},
    {"prediction_id": "PR-2", "kind": "hitl_nominal", "metric": "max_q_kpa", "lo": 42.0, "hi": 46.0, "point": 44.1,
     "observed": 44.6, "status": "hit", "basis_ref": "twin:TR-15", "observed_ref": "qual:Q-3", "made_tick": 480,
     "graded_tick": 560},
    {"prediction_id": "PR-1", "kind": "flight", "metric": "apoapsis_km", "lo": 402.0, "hi": 431.0, "point": None,
     "observed": 418.2, "status": "void", "basis_ref": "twin:TR-41", "observed_ref": "flight:flt-0089",
     "made_tick": 500, "graded_tick": 560},
]


def _f7_db(engine):
    with engine.begin() as c:
        for p in F7_PREDICTIONS:
            add_pred(c, p["prediction_id"], p["kind"], p["subject_ref"], p["metric"], p["lo"], p["hi"],
                     p["made_tick"], point=p["point"], basis_ref=p["basis_ref"])
        # PR-1: the launch flew at tick 500 (observed_tick 500 = made_tick)
        add_launch(c, "LM-D-4-0", "m:LM-D-4-0:launch:1", "asm_starter_lifter_1", 499)
        add_flight(c, "flt-0089", 500, "asm_starter_lifter_1", 418200.0, 162400.0, 31200.0)
        # PR-2: nominal stand run, its G3 row Q-3 written at tick 495
        add_stand(c, "SR-3", "Q-3", "abc", 495, {"outcome": "success", "peak_q_pa": 44600.0})
        # PR-3: OPERATING at tick 521; 30 pulses later (tick 551, packet 0:6420) the mean is 4,810/tick
        c.execute(text("""INSERT INTO mission_events (mission_id, event_seq, tick, from_state, to_state, trigger_name,
                                                      detail_json, created_ms)
                          VALUES ('LM-D-5-0', 9, 521, 'DEPLOYED', 'OPERATING', 'revenue_rise', '{}', 1)"""))
        for t in range(515, 561):
            add_telemetry(c, t, compute=4810.0 * max(0, t - 521), seq=t + 5869)


def test_fixture_f7(engine):
    _f7_db(engine)
    before = {r["prediction_id"]: {k: r[k] for k in REG_COLS} for r in all_rows(engine)}
    assert grader.grade_once(engine) == 3
    with engine.connect() as c:
        latest = c.execute(text("""
            SELECT prediction_id, kind, metric, lo_value, hi_value, point_value, observed_value, status,
                   basis_ref, observed_ref, made_tick, graded_tick
            FROM predictions ORDER BY made_tick DESC, made_ms DESC LIMIT 10""")).mappings().all()
        got = [{"prediction_id": r["prediction_id"], "kind": r["kind"], "metric": r["metric"], "lo": r["lo_value"],
                "hi": r["hi_value"], "point": r["point_value"], "observed": r["observed_value"], "status": r["status"],
                "basis_ref": r["basis_ref"], "observed_ref": r["observed_ref"], "made_tick": r["made_tick"],
                "graded_tick": r["graded_tick"]} for r in latest]
        counts = c.execute(text("""
            SELECT count(*) AS registered,
                   sum(CASE WHEN status IN ('hit', 'miss') THEN 1 ELSE 0 END) AS graded,
                   sum(CASE WHEN status = 'hit' THEN 1 ELSE 0 END) AS hits,
                   sum(CASE WHEN status = 'miss' THEN 1 ELSE 0 END) AS misses,
                   sum(CASE WHEN status = 'void' THEN 1 ELSE 0 END) AS voided,
                   sum(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open_count
            FROM predictions""")).mappings().one()
    # Compared by id: the golden's "newest first" order (PR-3, PR-2, PR-1) does not follow made_tick
    # (520, 500, 480); ordering belongs to /status, the grader only writes the grade columns.
    key = lambda r: r["prediction_id"]  # noqa: E731
    assert sorted(got, key=key) == sorted(F7_GOLDEN, key=key)
    assert dict(counts) == {"registered": 3, "graded": 2, "hits": 1, "misses": 1, "voided": 1, "open_count": 0}
    assert counts["hits"] / counts["graded"] == 0.5
    after = all_rows(engine)
    assert {r["prediction_id"]: {k: r[k] for k in REG_COLS} for r in after} == before
    assert {r["prediction_id"]: r["observed_tick"] for r in after} == {"PR-1": 500, "PR-2": 495, "PR-3": 551}
    assert grader.grade_once(engine) == 0
    assert all_rows(engine) == after
