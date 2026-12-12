"""The twin LIBRARY (research/10 §3 item 5; research/13 §10.1). Imported in-process by the twin process,
S3's tool layer and the daemon at GO. No HTTP, no queue. Callers use a thread executor.

    run_flight(program_hash, params, *, seeds, destination_node, spaceport_id, launch_azimuth_deg, payload_mass_t,
               phase="ascent", calibration_id=None, requested_by_task=None, wind_shear_ms=None) -> "TR-n"
    run_site(program_hash, params, *, scenarios, ticks=24, seeds=None, requested_by_task=None) -> "TR-n"
    summary(run_id) -> the research/14 §5.3 dict
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .flight_twin import FlightConfig
from .params import program_hash as hash_source, render_source
from .physics import DEFAULT_CAL, EARTH_NODES, Calibration
# PredictionLedger lives in .ledger. It is not re-exported here yet: pricer/shots.py treats an import from api
# as "the ledger exists" and its tests still expect it missing (S4 switches the import; docs/CHANGES.md).
from .ledger import register_sweep_shots
from .store import TwinRunStore
from .sweep import run_seeds, summarize

CATALOG_CANDIDATES = ("simulator-specs/catalog.json", "spacerace-docs/catalog.json")
_SPACEPORT_OVERRIDES: dict[str, dict] = {}
_CALIBRATIONS: dict[str, Calibration] = {}


class TwinInputError(ValueError):
    pass


def register_spaceport(spaceport_id: str, *, lat_deg: float, elevation_m: float, min_azimuth_deg: float,
                       max_azimuth_deg: float) -> None:
    """For tests and for a world cache that already holds the catalog."""
    _SPACEPORT_OVERRIDES[spaceport_id] = dict(id=spaceport_id, lat_deg=lat_deg, elevation_m=elevation_m,
                                              min_azimuth_deg=min_azimuth_deg, max_azimuth_deg=max_azimuth_deg)


def register_calibration(cal: Calibration) -> None:
    if not cal.calibration_id:
        raise TwinInputError("calibration needs a calibration_id")
    _CALIBRATIONS[cal.calibration_id] = cal


def spaceport(spaceport_id: str) -> dict:
    if spaceport_id in _SPACEPORT_OVERRIDES:
        return _SPACEPORT_OVERRIDES[spaceport_id]
    paths = [os.environ["SPACERACE_CATALOG"]] if os.environ.get("SPACERACE_CATALOG") else list(CATALOG_CANDIDATES)
    for p in paths:
        if Path(p).exists():
            data = json.loads(Path(p).read_text(encoding="utf-8"))
            for port in data.get("earth_spaceports", []):
                if port.get("id") == spaceport_id:
                    return port
            raise TwinInputError(f"spaceport {spaceport_id!r} not in {p}")
    raise TwinInputError(f"no catalog found ({', '.join(paths)}); download /v1/catalog or register_spaceport()")


def _calibration(calibration_id: str | None) -> Calibration:
    if calibration_id is None:
        return DEFAULT_CAL
    if calibration_id not in _CALIBRATIONS:
        raise TwinInputError(f"unknown calibration {calibration_id!r}")
    return _CALIBRATIONS[calibration_id]


def run_flight(program_hash: str, params: dict, *, seeds: list[int], destination_node: str, spaceport_id: str,
               launch_azimuth_deg: float, payload_mass_t: float, phase: str = "ascent",
               calibration_id: str | None = None, requested_by_task: str | None = None,
               wind_shear_ms: float | None = None, db_url: str | None = None, base_source: str | None = None) -> str:
    if phase != "ascent":
        raise TwinInputError(f"phase {phase!r} not supported by the twin yet (ascent only in Tier 1)")
    if not seeds:
        raise TwinInputError("seeds must not be empty")
    if destination_node not in EARTH_NODES:
        raise TwinInputError(f"destination_node {destination_node!r} is not an Earth shell")
    if not 0.0 <= payload_mass_t <= 5000.0:
        raise TwinInputError("payload_mass_t outside 0..5000")
    port = spaceport(spaceport_id)
    if not port["min_azimuth_deg"] <= launch_azimuth_deg <= port["max_azimuth_deg"]:
        raise TwinInputError(f"launch_azimuth_deg {launch_azimuth_deg} outside "
                             f"[{port['min_azimuth_deg']}, {port['max_azimuth_deg']}] at {spaceport_id}")
    source = render_source(params, base_source)
    actual_hash = hash_source(source)
    if program_hash and program_hash != actual_hash:
        raise TwinInputError(f"program_hash {program_hash} does not match the rendered source {actual_hash}")
    cal = _calibration(calibration_id)
    cfg = FlightConfig(payload_t=payload_mass_t, lat_deg=port["lat_deg"], azimuth_deg=launch_azimuth_deg,
                       elevation_m=port.get("elevation_m", 0.0), target_alt_m=EARTH_NODES[destination_node][0],
                       wind_shear_ms=wind_shear_ms)
    results = run_seeds(source, cfg, list(seeds), cal)
    kind = "flight_nominal" if list(seeds) == [0] else "flight_sweep"
    summary = summarize(results, run_id=None, kind=kind, program_hash=actual_hash, calibration_id=calibration_id)
    summary["inputs"] = {"destination_node": destination_node, "spaceport_id": spaceport_id,
                         "launch_azimuth_deg": launch_azimuth_deg, "payload_mass_t": payload_mass_t,
                         "wind_shear_ms": wind_shear_ms if wind_shear_ms is not None else cal.nominal_wind_shear_ms}
    return TwinRunStore(db_url).insert(kind=kind, program_hash=actual_hash, params=params, seeds=list(seeds),
                                       calibration_id=calibration_id, summary=summary,
                                       requested_by_task=requested_by_task)


def run_site(program_hash: str, params: dict | None, *, scenarios: list[str], ticks: int = 24,
             seeds: list[int] | None = None, requested_by_task: str | None = None,
             db_url: str | None = None, base_source: str | None = None) -> str:
    from . import site_sim
    seed_list = list(seeds) if seeds else [42]
    try:
        actual_hash, used_params, summary = site_sim.run_site(
            program_hash, params, scenarios=list(scenarios), ticks=int(ticks), seeds=seed_list,
            base_source=base_source)
    except ValueError as e:
        raise TwinInputError(str(e)) from None
    return TwinRunStore(db_url).insert(kind=summary["kind"], program_hash=actual_hash, params=used_params,
                                       seeds=seed_list, calibration_id=None, summary=summary,
                                       requested_by_task=requested_by_task)


def summary(run_id: str, db_url: str | None = None) -> dict:
    row = TwinRunStore(db_url).get(run_id)
    if row is None:
        raise TwinInputError(f"unknown run {run_id}")
    return row


def twin_replay(calibration_id: str, constants: dict, *, requested_by_task: str | None = None,
                db_url: str | None = None) -> dict:
    """Engineer tool (research/14 §5.2): replay a calibration's stand case with candidate constants.
    Writes one twin_runs row (kind calibration_replay); returns {run_id, verdict, within_tolerance, violations, ...}."""
    from .calibrate import CalibrationError, twin_replay as _replay
    try:
        return _replay(calibration_id, constants, requested_by_task=requested_by_task, db_url=db_url)
    except CalibrationError as e:
        raise TwinInputError(str(e)) from None


def register_flight_shots(run_id: str, batch_ref: str, db_url: str | None = None) -> list[str]:
    """GO poll (research/13 §10.4): after run_flight(..., seeds=0..50, wind_shear_ms=live), register the `flight`
    called shots on subject batch:m:<mission_id>:launch:<n>. Returns the PR ids ([] if registration failed)."""
    return register_sweep_shots("flight", batch_ref, run_id, db_url)


def register_weather_go_shots(run_id: str, stand_ref: str, db_url: str | None = None) -> list[str]:
    """R6 caution check: register `weather_go` on subject stand:SR-n from the sweep at the caution shear."""
    return register_sweep_shots("weather_go", stand_ref, run_id, db_url)


def caution_shear_ms(live_shear_ms: float) -> float:
    """The R6 caution stand's wind_shear_ms: max(1.25 x live, live + 5) (research/05 §6)."""
    return max(1.25 * live_shear_ms, live_shear_ms + 5.0)
