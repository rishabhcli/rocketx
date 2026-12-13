"""Live destination selector: reachability (azimuth corridor, node planes, measured stage fuel) x live risk."""
import pytest

from ground_segment.pricer import orbits

PORTS = [
    {"id": "earth_esrange", "lat_deg": 67.893, "min_azimuth_deg": -15.0, "max_azimuth_deg": 95.0},
    {"id": "earth_kourou", "lat_deg": 5.236, "min_azimuth_deg": 30.0, "max_azimuth_deg": 120.0},
]

# Live /v1/catalog orbital_elements at tick 6712 (a km, inclination and ascending node in degrees).
ELEMENTS = {
    "leo_equatorial": {"a": 6778.0, "e": 0.0004, "inc_deg": 2.5, "lon_asc_node_deg": 18.0},
    "leo_return": {"a": 6778.0, "e": 0.0006, "inc_deg": 51.64, "lon_asc_node_deg": 112.0},
    "leo_freeflyer": {"a": 6938.0, "e": 0.0012, "inc_deg": 28.5, "lon_asc_node_deg": 148.0},
    "sso_polar": {"a": 6998.0, "e": 0.0008, "inc_deg": 97.6, "lon_asc_node_deg": 78.0},
    "meo_ring": {"a": 26578.0, "e": 0.001, "inc_deg": 55.0, "lon_asc_node_deg": 45.0},
    "geo_ring": {"a": 42164.0, "e": 0.0002, "inc_deg": 0.2, "lon_asc_node_deg": 0.0},
}


def cat(elements=None, **risk):
    base = {"sso_polar": 100.0, "leo_return": 68.7, "leo_freeflyer": 81.1, "leo_equatorial": 72.9,
            "meo_ring": 12.5, "geo_ring": 60.2}
    base.update(risk)
    els = dict(ELEMENTS, **(elements or {}))
    return {"earth_spaceports": PORTS,
            "nodes": {k: {"collision_risk_pct": v, "orbital_debris_t": 1.0, "orbital_elements": els[k]}
                      for k, v in base.items()}}


def test_stage_fuel_comes_from_our_measured_flights():
    """flt-42761 (kit dropped) 22.5 t; flt-45410/flt-46804 (10.1 t kit) 12.98/12.90 t; flt-51026 (13.4 t) 9.53 t."""
    assert orbits.s2_fuel_left_t(0.0) == pytest.approx(22.5, abs=0.6)
    assert orbits.s2_fuel_left_t(10.1) == pytest.approx(12.94, abs=0.4)
    assert orbits.s2_fuel_left_t(13.4) == pytest.approx(9.53, abs=0.4)
    assert orbits.s2_fuel_left_t(40.0) == 0.0                       # never negative
    assert orbits.stage_dv_kms(10.1) == pytest.approx(2.26, abs=0.1)   # not the 3.1 km/s research assumed
    assert orbits.stage_dv_kms(0.0) == pytest.approx(5.37, abs=0.15)


def test_hohmann_numbers():
    dv, tof = orbits.hohmann_kms(600_000, 20_200_000, 0.0)
    assert dv == pytest.approx(3.33, abs=0.02) and tof == pytest.approx(3.0, abs=0.1)


def test_plane_angle_uses_the_ascending_node_not_just_inclination():
    assert orbits.plane_angle_deg(ELEMENTS["leo_return"], ELEMENTS["meo_ring"]) == pytest.approx(52.63, abs=0.1)
    assert orbits.plane_angle_deg(ELEMENTS["sso_polar"], ELEMENTS["meo_ring"]) == pytest.approx(52.76, abs=0.1)
    same = dict(ELEMENTS["leo_return"])
    assert orbits.plane_angle_deg(same, same) == pytest.approx(0.0, abs=1e-6)
    turned = dict(same, lon_asc_node_deg=same["lon_asc_node_deg"] + 90.0)
    assert orbits.plane_angle_deg(same, turned) > 60.0             # same inclination, very different plane


def test_transfer_floor_is_hohmann_with_the_best_plane_change_split():
    coplanar = orbits.transfer_floor_kms(400_000, 20_200_000, 0.0)
    assert coplanar == pytest.approx(3.416, abs=0.01)
    floor = orbits.transfer_floor_kms(400_000, 20_200_000, 52.63)
    assert floor == pytest.approx(5.008, abs=0.02)
    all_at_apoapsis, _ = orbits.hohmann_kms(400_000, 20_200_000, 52.63)
    assert floor <= all_at_apoapsis + 1e-9


def test_esrange_only_reaches_polar():
    lo, hi = orbits.min_inclination(67.893, -15.0, 95.0)
    assert lo > 67.0
    r = {(c.spaceport, c.node): c for c in orbits.rank(cat(), 10.1)}
    assert r[("earth_esrange", "leo_freeflyer")].status == "out_of_reach"
    assert r[("earth_esrange", "sso_polar")].status == "too_risky"


def test_live_situation_has_no_safe_destination():
    """tick 6712: every LEO 32-100%; meo_ring is calm but ~52.6 deg off every LEO plane (~5 km/s)."""
    assert orbits.best(cat(), 10.1) is None
    meo = next(c for c in orbits.rank(cat(), 10.1) if c.spaceport == "earth_kourou" and c.node == "meo_ring")
    assert meo.status == "out_of_reach" and meo.dv_need_kms > 4.9 and meo.dv_have_kms < 2.5


def test_even_a_stripped_kit_cannot_reach_meo_ring():
    """6.25 t (frame + cluster + one solar array) was the lightest compute kit considered."""
    for c in orbits.rank(cat(leo_return=5.0, leo_equatorial=5.0, sso_polar=5.0, leo_freeflyer=5.0), 6.25):
        if c.node == "meo_ring":
            assert c.status == "out_of_reach", c


def test_a_transfer_parks_in_a_node_and_that_node_must_be_survivable():
    """A MEO node sharing leo_return's plane: the floor is the coplanar Hohmann, 3.42 km/s."""
    shared = {"meo_ring": dict(ELEMENTS["meo_ring"], inc_deg=51.64, lon_asc_node_deg=112.0)}
    risky = next(c for c in orbits.rank(cat(shared), 2.0)
                 if c.spaceport == "earth_kourou" and c.node == "meo_ring")
    assert risky.status == "too_risky" and risky.via == "leo_return" and "leo_return" in risky.reason
    calm = next(c for c in orbits.rank(cat(shared, leo_return=10.0), 2.0)
                if c.spaceport == "earth_kourou" and c.node == "meo_ring")
    assert calm.status == "ok" and calm.via == "leo_return" and calm.route == "transfer"
    assert calm.plane_deg == pytest.approx(0.0, abs=0.01)
    assert calm.dv_need_kms == pytest.approx(3.416 + orbits.PHASING_KMS, abs=0.02)
    heavy = next(c for c in orbits.rank(cat(shared, leo_return=10.0), 6.0)
                 if c.spaceport == "earth_kourou" and c.node == "meo_ring")
    assert heavy.status == "out_of_reach"


def test_a_transfer_inside_the_phasing_allowance_is_only_marginal():
    shared = {"meo_ring": dict(ELEMENTS["meo_ring"], inc_deg=51.64, lon_asc_node_deg=112.0)}
    need_floor = orbits.transfer_floor_kms(400_000, 20_200_000, 0.0)
    kit = 0.0
    while orbits.stage_dv_kms(kit) > need_floor + orbits.PHASING_KMS / 2:   # have sits inside the allowance
        kit += 0.05
    c = next(c for c in orbits.rank(cat(shared, leo_return=10.0), kit)
             if c.spaceport == "earth_kourou" and c.node == "meo_ring")
    assert c.status == "marginal"


def test_transfers_without_plane_data_are_never_ok():
    c0 = cat(leo_return=10.0)
    del c0["nodes"]["meo_ring"]["orbital_elements"]
    meo = next(c for c in orbits.rank(c0, 0.0) if c.spaceport == "earth_kourou" and c.node == "meo_ring")
    assert meo.status == "no_orbit_data"


def test_a_calm_leo_is_ok():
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
