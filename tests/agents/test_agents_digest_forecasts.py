"""Strategist digest D-S12: the Strategist's own graded forecasts (its calibration track record)."""
from sqlalchemy import text

from agents_fixtures import T0_MS, add_telemetry, make_engine, release_prompt, set_tick, tasks
from ground_segment.agents import digest
from ground_segment.agents.spawner import Spawner


def _setup(tmp_path, tick=812):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        release_prompt(c, "strategist.directive", system_text="ROLE CARD + CONSTITUTION v1")
        set_tick(c, tick)
        add_telemetry(c, tick, cash=1_000_000.0)
    return eng


def _pred(c, pid, directive, status, lo, hi, observed=None, made=500, due=620, graded=None, kind="directive_forecast",
          metric="cash_usd", unit="usd"):
    c.execute(text("""INSERT INTO predictions (prediction_id, kind, subject_ref, metric, unit, point_value, lo_value,
                      hi_value, basis_ref, made_tick, made_ms, due_tick, status, observed_value, observed_tick,
                      graded_tick) VALUES (:p, :k, :s, :m, :u, NULL, :lo, :hi, :s, :made, 1, :due, :st, :obs,
                      :ot, :gt)"""),
              {"p": pid, "k": kind, "s": f"directive:{directive}", "m": metric, "u": unit, "lo": lo, "hi": hi,
               "made": made, "due": due, "st": status, "obs": observed, "ot": graded, "gt": graded})


def _digest(eng):
    with eng.begin() as c:
        Spawner().request(c, "strategist.directive", "strat:t9", {"task": "Go."}, tick=812)
        return digest.build(c, tasks(c)[0], tick=812, epoch=1, at_ms=T0_MS)


def test_graded_forecasts_section_shows_hits_misses_and_hit_rate(tmp_path):
    eng = _setup(tmp_path)
    with eng.begin() as c:
        _pred(c, "PR-1", "D-1", "hit", 800000, 1200000, observed=950000, made=400, due=520, graded=520)
        _pred(c, "PR-2", "D-2", "miss", 800000, 1200000, observed=1350000, made=450, due=570, graded=570)
        _pred(c, "PR-3", "D-3", "miss", 5200, 6400, observed=4810, made=480, due=600, graded=600,
              metric="revenue_per_tick_usd", unit="usd_per_tick")
        _pred(c, "PR-4", "D-4", "void", 1, 2, made=490, due=610, graded=610)
        _pred(c, "PR-5", "D-5", "open", 900000, 1100000, made=700, due=820)
        _pred(c, "PR-6", "x", "miss", 1, 2, observed=3, graded=600, kind="payback",
              metric="payback_ticks", unit="ticks")  # not the Strategist's: excluded
    txt = _digest(eng)
    assert "## your graded forecasts (D-S12)" in txt
    sec = txt.split("## your graded forecasts (D-S12)")[1].split("\n## ")[0]
    assert "graded 3: 1 hit, 2 miss (hit rate 33%, target about 80%); 1 void; 1 open, next due tick 820" in sec
    assert "D-3 revenue_per_tick_usd band [5200, 6400] observed 4810 at tick 600: miss, below lo by 390" in sec
    assert "D-2 cash_usd band [800000, 1200000] observed 1350000 at tick 570: miss, above hi by 150000" in sec
    assert "D-1 cash_usd band [800000, 1200000] observed 950000 at tick 520: hit" in sec
    assert sec.index("D-3 ") < sec.index("D-2 ") < sec.index("D-1 ")  # newest first
    assert "PR-" not in txt and "pred:" not in txt  # display refs never reach agent input
    assert "payback_ticks" not in sec


def test_graded_forecasts_section_is_none_without_predictions(tmp_path):
    txt = _digest(_setup(tmp_path))
    sec = txt.split("## your graded forecasts (D-S12)")[1].split("\n## ")[0]
    assert sec.strip() == "none"
