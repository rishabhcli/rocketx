"""G0 lint and a G1 nominal flight of the base ascent controller."""
from pathlib import Path

from tools.lint_vm import g0_check
from ground_segment.twin.vm import load_program
from ground_segment.twin.flight_twin import FlightConfig, g1_check, simulate

ROOT = Path(__file__).resolve().parents[1]
ASCENT = (ROOT / "flight_sw" / "ascent_param.py").read_text(encoding="utf-8")

SITE_2000_OPS = """
def step_site(telem, mem):
    x = 0.0
    for i in range(300):
        x += i * 2.0 + 1.0
    return {"duty_cycle": 1.0}
"""


def test_ascent_controller_passes_g0():
    res = g0_check(ASCENT, "flight")
    assert res["passed"], res["errors"]
    assert res["ops_estimate"] <= 3000


def test_lint_rejects_forbidden_grammar():
    bad = "import os\ndef step(telem, mem):\n    if telem is None:\n        return {}\n    f = lambda x: x\n    return {}\n"
    errs = g0_check(bad, "flight")["errors"]
    assert any("import" in e for e in errs)
    assert any("is not" in e or "== None" in e for e in errs)
    assert any("Lambda" in e for e in errs)


def test_site_threshold_rejects_2000_op_step_site():
    site = g0_check(SITE_2000_OPS, "site")
    assert 1800 < site["ops_estimate"] <= 3000
    assert not site["passed"]
    # the same loop is within the flight budget
    as_flight = g0_check(SITE_2000_OPS.replace("step_site", "step"), "flight")
    assert as_flight["passed"], as_flight["errors"]


def test_g1_nominal_pass_at_0t_and_13_5t():
    step = load_program(ASCENT)
    for payload in (0.0, 13.5):
        res = simulate(step, FlightConfig(payload_t=payload, lat_deg=28.57, azimuth_deg=90.0))
        ok, reason = g1_check(res, 0.0)
        assert ok, (payload, reason, res.detail)


def test_canary_c1_program_without_seco_fails_no_seco():
    no_seco = ASCENT.replace('        mem["seco"] = True\n        return {"throttle": 0.0, "pitch_deg": 0.0}\n', "        pass\n")
    no_seco = no_seco.replace('    if mem.get("seco", False):\n        return {"throttle": 0.0, "pitch_deg": 0.0}\n', "")
    assert no_seco != ASCENT
    res = simulate(load_program(no_seco), FlightConfig(payload_t=0.0))
    assert res.outcome == "fail"
    assert res.fail_reason == "no_seco", (res.fail_reason, res.detail)
