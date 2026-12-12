import json

import pytest

from ground_segment.pricer import kit

# Illustrative catalog: real numbers come from GET /v1/catalog at 10:30.
CATALOG = {"modules": [
    {"kind": "frame_orbital", "dry_mass_t": 1.2, "build_cost_usd": 120_000},
    {"kind": "compute_cluster", "dry_mass_t": 2.5, "build_cost_usd": 650_000, "power_kw": -180},
    {"kind": "solar_array", "dry_mass_t": 0.6, "build_cost_usd": 40_000, "power_kw": 30.6, "area_m2": 75},
    {"kind": "battery_bank", "dry_mass_t": 0.5, "build_cost_usd": 25_000, "capacity_kwh": 50},
    {"kind": "radiator", "dry_mass_t": 0.4, "build_cost_usd": 20_000, "heat_rejection_kw": 26, "area_m2": 55},
    {"kind": "comms_relay", "dry_mass_t": 0.3, "build_cost_usd": 60_000},
    {"kind": "nuclear_core", "dry_mass_t": 9, "vacuum_only": True},
]}


def test_parse_only_kit_modules():
    specs = kit.parse_modules(CATALOG)
    assert set(specs) == set(kit.KIT_KINDS)
    assert specs["solar_array"].power_kw == 30.6 and specs["battery_bank"].battery_kwh == 50
    dict_form = kit.parse_modules({"modules": {m["kind"]: m for m in CATALOG["modules"]}})
    assert dict_form["radiator"].heat_rejection_kw == 26


def test_sizing_hits_targets_without_crossing_cliff():
    c = kit.size_counts(kit.parse_modules(CATALOG))
    assert c == {"frame_orbital": 1, "compute_cluster": 1, "solar_array": 4, "radiator": 4,
                 "battery_bank": 2, "comms_relay": 0}
    # 4 x 75 m2 = 300 m2 (at the solar cliff), 4 x 55 m2 = 220 m2 (at the radiator cliff)


def test_plan_and_table():
    specs = kit.parse_modules(CATALOG)
    p = kit.plan(specs, kit.size_counts(specs), cash_usd=4_000_000)
    assert p.mass_t == pytest.approx(1.2 + 2.5 + 4 * 0.6 + 2 * 0.5 + 4 * 0.4)
    assert p.cost_usd == 120_000 + 650_000 + 4 * 40_000 + 2 * 25_000 + 4 * 20_000
    assert p.insured_cost_usd == pytest.approx(p.cost_usd * 1.08)
    assert p.mass_ok and p.cash_ok and p.kits_per_launch == 1 and p.vacuum_only == []
    t = kit.table(p, "RocketX")
    assert len(t.splitlines()) == 12 and "RocketX-Compute-01" in t and "PASS" in t and "--node leo" in t


def test_unknown_values_say_confirm_not_guess():
    specs = kit.parse_modules({"modules": [{"kind": "frame_orbital"}]})
    p = kit.plan(specs, kit.size_counts(specs), cash_usd=None)
    assert p.mass_t is None and p.cost_usd is None and "compute_cluster" in p.missing
    assert "[CONFIRM]" in kit.table(p)


def test_blueprint_action_formats_and_curl():
    counts = {"frame_orbital": 1, "compute_cluster": 1, "solar_array": 2, "radiator": 0}
    assert kit.blueprint_action(counts)["modules"] == ["compute_cluster", "solar_array", "solar_array"]
    assert kit.blueprint_action(counts, modules_format="counts")["modules"] == {"compute_cluster": 1, "solar_array": 2}
    a = kit.blueprint_action(counts, modules_format="objects")
    assert a["frame"] == "frame_orbital" and {"kind": "solar_array", "count": 2} in a["modules"]
    curl = kit.register_curl(a)
    assert "dev:kit-blueprint:1" in curl and "$SPACERACE_API_TOKEN" in curl and "sr-" not in curl
    body = json.loads(curl.split("-d '", 1)[1].rstrip("'"))
    assert body["actions"][0]["kind"] == "register_blueprint"


def test_readiness_rules():
    assert kit.readiness(True, 4, 1_000_000, 4_000_000).go
    r = kit.readiness(False, 2, 2_000_000, 4_000_000)
    assert not r.go and len(r.reasons) == 3
