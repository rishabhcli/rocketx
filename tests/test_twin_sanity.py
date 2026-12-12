"""Twin sanity tests T-01..T-12 (research/05 §11; expected values from research/calc/plan_math.py [A7]).

The twin's G1 verdicts count only while all twelve pass.
"""
import math

import pytest

from ground_segment.twin.physics import (DEFAULT_CAL, atmosphere, drag_coefficient, engine_output, eta_p,
                                         evaluate_earth_azimuth, fairing_geometry, isp_vac, apsides)
from ground_segment.twin.flight_twin import rk4_step

CAL = DEFAULT_CAL
R = CAL.body_radius_m
MU = CAL.mu


def rho(h):
    return atmosphere(h, 1.0, CAL)[0]


def test_t01_drag_exactly_zero_at_and_above_atm_top():
    assert rho(110_000.0) == 0.0
    assert rho(115_000.0) == 0.0


def test_t02_taper_above_104_km():
    assert rho(104_000.0) == pytest.approx(1.299316e-06, rel=1e-6)
    assert rho(108_000.0) == pytest.approx(2.551573e-07, rel=1e-6)


def test_t03_h_eff_switch_at_12_km():
    assert rho(11_999.0) == pytest.approx(0.310190, abs=5e-7)
    assert rho(12_001.0) == pytest.approx(0.250451, abs=5e-7)


def test_t04_vacuum_isp_from_eps():
    assert isp_vac(378.0, 16.0) == pytest.approx(356.5578, abs=5e-5)
    assert isp_vac(455.0, 78.0) == pytest.approx(463.7907, abs=5e-5)


def test_t05_backpressure_eta_p():
    assert eta_p(101_325.0, 16.0) == pytest.approx(0.8398, abs=5e-5)
    assert eta_p(101_325.0, 78.0) == pytest.approx(0.3934, abs=5e-5)
    assert eta_p(0.0, 16.0) == 1.0


def test_t06_thrust_and_isp_scale_together_mass_flow_unchanged():
    f_sl, mdot_sl, _, _ = engine_output(1.0, 101_325.0, 9, 890.0, 378.0, 16.0)
    _, mdot_vac, _, _ = engine_output(1.0, 0.0, 9, 890.0, 378.0, 16.0)
    assert f_sl / 1e3 == pytest.approx(6726.80, abs=5e-3)
    assert mdot_sl == pytest.approx(2290.77, abs=5e-3)
    assert mdot_vac == pytest.approx(mdot_sl, rel=1e-12)


def test_t07_throttle_floor():
    f_010 = engine_output(0.10, 0.0, 9, 890.0, 378.0, 16.0)[0]
    f_032 = engine_output(0.32, 0.0, 9, 890.0, 378.0, 16.0)[0]
    assert f_010 == f_032 > 0.0
    assert engine_output(0.0, 0.0, 9, 890.0, 378.0, 16.0)[0] == 0.0


def test_t08_dry_mass_floors():
    assert CAL.s1_dry == pytest.approx(31.6272, abs=5e-5)
    assert CAL.s2_dry == pytest.approx(9.9887, abs=5e-5)


def test_t09_fairing_drag():
    a_ref, f = fairing_geometry(True, CAL)
    assert a_ref == pytest.approx(18.096, abs=5e-4)
    assert f == pytest.approx(2.6042, abs=5e-5)
    assert drag_coefficient(0.0, True, CAL) - 0.28 * math.exp(-((0.0 - 1.05) / 0.32) ** 2) == pytest.approx(0.2107, abs=5e-5)
    assert drag_coefficient(0.5, True, CAL) == pytest.approx(0.2253, abs=5e-5)
    assert drag_coefficient(1.05, True, CAL) == pytest.approx(0.4907, abs=5e-5)
    assert drag_coefficient(2.0, True, CAL) == pytest.approx(0.2840, abs=5e-5)
    # unfaired: x2.75 on the unfaired geometry (A_ref 16.0 m^2, f 2.8)
    assert fairing_geometry(False, CAL) == (16.0, 2.8)
    base_unfaired = min(0.34, max(0.14, 0.34 / math.sqrt(2.8)))
    assert drag_coefficient(0.5, False, CAL) == pytest.approx(
        2.75 * (base_unfaired + 0.28 * math.exp(-((0.5 - 1.05) / 0.32) ** 2)), rel=1e-12)


def test_t10_vis_viva():
    # inputs are quoted to 1 mm/s, which moves the apsides by ~1.2 m
    apo, peri, e = apsides(6_771_000.0, 0.0, 7672.599, MU, R)
    assert apo == pytest.approx(400_000.0, abs=5.0)
    assert peri == pytest.approx(400_000.0, abs=5.0)
    assert e == pytest.approx(0.0, abs=1e-6)
    apo, peri, e = apsides(6_526_000.0, 0.0, 7886.965, MU, R)
    assert peri == pytest.approx(155_000.0, abs=5.0)
    assert apo == pytest.approx(400_000.0, abs=5.0)
    assert e == pytest.approx(0.018425, abs=5e-7)


def test_t11_energy_conserved_in_coast():
    r, th, vr, vt = R + 400_000.0, 0.0, 0.0, math.sqrt(MU / (R + 400_000.0))
    e0 = 0.5 * (vr * vr + vt * vt) - MU / r
    steps = round(2 * math.pi * math.sqrt(r ** 3 / MU) / 0.5)
    assert steps == 11090
    for _ in range(steps):
        assert rho(r - R) == 0.0
        r, th, vr, vt = rk4_step(r, th, vr, vt, 50_000.0, 0.0, 0.0, 0.0, 0.0, 408.5, 0.0, CAL)
    e1 = 0.5 * (vr * vr + vt * vt) - MU / r
    assert abs((e1 - e0) / e0) <= 1e-8


def test_t12_geometry_and_gravity():
    assert evaluate_earth_azimuth(28.57, 35.0, 120.0, 51.64) == (45.0, 288.83, 3.95)
    assert MU / R ** 2 == pytest.approx(9.8203, abs=5e-5)
    assert CAL.surface_g == pytest.approx(9.8203, abs=5e-5)
