"""G0 must reject what the live server rejects (stand SR-1, tick 3347: 400 compile_error "line 35: unexpected token
Comma in expression") and what only our twin provides (telem["body_mu_m3_s2"] is not a live telem key)."""
from pathlib import Path

from tools.lint_vm import g0_check, lint_vm_text

ROOT = Path(__file__).resolve().parents[2]


def test_tuples_are_not_in_the_vm_grammar():
    src = "def f(x):\n    return x, x\n\ndef step(telem, mem):\n    a, b = f(1.0)\n    return {'throttle': a}\n"
    errs = lint_vm_text(src, "step")
    assert any("Line 2" in e and "tuple" in e for e in errs), errs
    assert any("Line 5" in e and "tuple" in e for e in errs), errs


def test_flight_telem_keys_must_be_live_keys():
    src = "def step(telem, mem):\n    mu = telem['body_mu_m3_s2']\n    g = telem.get('local_g_ms2', 9.8)\n" \
          "    return {'throttle': mu * g * telem['r_m']}\n"
    errs = g0_check(src, "flight")["errors"]
    assert any("body_mu_m3_s2" in e for e in errs), errs
    assert not any("local_g_ms2" in e or "r_m" in e for e in errs), errs


def test_site_telem_keys_allow_commodity_prefixes():
    src = "def step_site(telem, mem):\n    x = telem['inv_lox'] + telem['dep_water_ice'] + telem['battery_pct']\n" \
          "    return {'duty_cycle': telem['bogus_key'] + x}\n"
    errs = g0_check(src, "site")["errors"]
    assert [e for e in errs if "telem" in e] == ["Line 3: telem['bogus_key'] is not a live site telem key"], errs


def test_flight_and_site_programs_pass_live_g0():
    assert g0_check((ROOT / "flight_sw" / "ascent_param.py").read_text(), "flight")["errors"] == []
    assert g0_check((ROOT / "flight_sw" / "site_fdir.py").read_text(), "site")["errors"] == []
