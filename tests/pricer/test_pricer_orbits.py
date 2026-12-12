"""Live destination selector: reachability (azimuth corridor, stage delta-v) x survivability (live risk)."""
import pytest

from ground_segment.pricer import orbits

PORTS = [
    {"id": "earth_esrange", "lat_deg": 67.893, "min_azimuth_deg": -15.0, "max_azimuth_deg": 95.0},
    {"id": "earth_kourou", "lat_deg": 5.236, "min_azimuth_deg": 30.0, "max_azimuth_deg": 120.0},
]


def cat(**risk):
    base = {"sso_polar": 100.0, "leo_return": 68.7, "leo_freeflyer": 81.1, "leo_equatorial": 72.9,
            "meo_ring": 12.5, "geo_ring": 60.2}
    base.update(risk)
    return {"earth_spaceports": PORTS,
            "nodes": {k: {"collision_risk_pct": v, "orbital_debris_t": 1.0} for k, v in base.items()}}


def test_stage_delta_v_matches_the_flight_research():
    assert orbits.stage_dv_kms(0.0) == pytest.approx(5.0, abs=0.05)      # research/05: empty S2 ~5.0 km/s
    assert orbits.stage_dv_kms(5.0) == pytest.approx(3.86, abs=0.05)     # 5 t kit aboard ~3.856 km/s
    assert orbits.stage_dv_kms(10.1) == pytest.approx(3.10, abs=0.05)


def test_hohmann_numbers():
    dv, tof = orbits.hohmann_kms(600_000, 20_200_000, 0.0)
    assert dv == pytest.approx(3.33, abs=0.02) and tof == pytest.approx(3.0, abs=0.1)


def test_esrange_only_reaches_polar():
    lo, hi = orbits.min_inclination(67.893, -15.0, 95.0)
    assert lo > 67.0
    r = {(c.spaceport, c.node): c for c in orbits.rank(cat(), 10.1)}
    assert r[("earth_esrange", "leo_freeflyer")].status == "out_of_reach"
    assert r[("earth_esrange", "sso_polar")].status == "too_risky"


def test_live_situation_has_no_safe_destination():
    """tick 6318: every LEO 69-100%, MEO safe but 3.33 km/s > ~3.10 with the 10.1 t kit."""
    assert orbits.best(cat(), 10.1) is None
    meo = next(c for c in orbits.rank(cat(), 10.1) if c.spaceport == "earth_kourou" and c.node == "meo_ring")
    assert meo.status == "out_of_reach" and meo.dv_need_kms > meo.dv_have_kms


def test_lighter_kit_is_only_marginal_and_a_calm_leo_is_ok():
    meo = next(c for c in orbits.rank(cat(), 8.1) if c.spaceport == "earth_kourou" and c.node == "meo_ring")
    assert meo.status == "marginal"                       # inside the estimate margin: never 'ok'
    b = orbits.best(cat(leo_freeflyer=18.0), 10.1)
    assert b and (b.spaceport, b.node, b.route) == ("earth_kourou", "leo_freeflyer", "direct")
    assert 60 < b.launch_az_deg < 64


def test_priorities_lead_with_live_launch_safety(tmp_path):
    import json
    from sqlalchemy import text
    from ground_segment.common import db
    from ground_segment.pricer import priorities
    eng = db.make_engine(f"sqlite:///{tmp_path / 's.db'}")
    db.bootstrap(eng)
    c0 = cat()
    with eng.begin() as c:
        for sec in ("nodes", "earth_spaceports"):
            c.execute(text("INSERT INTO catalog_cache (section, content_sha256, payload_json, fetched_ms) "
                           "VALUES (:s, 'x', :p, 1)"), {"s": sec, "p": json.dumps(c0[sec])})
        hold = priorities.launch_safety(c)
        assert hold["action"].startswith("HOLD kit launches") and "meo_ring" in hold["why"]
        c.execute(text("UPDATE catalog_cache SET payload_json = :p WHERE section = 'nodes'"),
                  {"p": json.dumps(cat(leo_freeflyer=18.0)["nodes"])})
        ok = priorities.launch_safety(c)
    assert ok["action"].startswith("Safe kit target: leo_freeflyer from earth_kourou")
