"""The pricer child process logic (python -m ground_segment.pricer). Env: DB_URL only.

Every loop:
  - one nev_samples row per new tick (whoami NEV + that tick's telemetry_pulse)
  - experiment 1 (starting snapshot) at the first sample
  - payback_rows every PAYBACK_EVERY ticks from macro + catalog (+ assumptions, labelled)
  - NEV experiments wait for receipts and a distinct post-settlement snapshot
  - pending Called Shots retry until the PredictionLedger exists
Nothing here calls the network or another process: inputs come from the DB.
"""
from __future__ import annotations

import re
import json
import math

from sqlalchemy import text
from ..common.db import policy_param
from . import costs
from dataclasses import dataclass, field

from sqlalchemy.engine import Engine

from . import kit, nev, payback, shots, store
from .prices import _curve

PAYBACK_EVERY = 10
SETTLE_TICKS = 5
_BAND = re.compile(r"band=\[(-?[0-9.]+),(-?[0-9.]+)\]")


@dataclass
class State:
    last_payback_tick: int | None = None
    pending_shots: list[dict] = field(default_factory=list)
    registered: set = field(default_factory=set)      # (kind, subject_ref) already in the ledger


def compute_assets(conn, tick):
    """Resolve each deployed compute kit once, even after handoff to asset care."""
    assets = {}
    for r in conn.execute(text("""
        SELECT workflow, subject_ref, params_json, state_since_tick FROM missions
        WHERE canary = 0 AND state = 'OPERATING' AND workflow IN ('launch_mission','asset_care')
        ORDER BY workflow DESC, mission_id""")):
        p = json.loads(r.params_json)
        launch = r.workflow == "launch_mission"
        if p.get("kit_dropped") or p.get("payload_kind", None if launch else "compute_kit") != "compute_kit":
            continue
        ref = p.get("kit_label") if launch else r.subject_ref
        if not ref:
            continue
        a = conn.execute(text("""
            SELECT assembly_id, blueprint_id, node_id, status, alive, health, tick FROM assembly_telemetry
            WHERE (assembly_id=:ref OR label=:ref) AND tick <= :t ORDER BY tick DESC LIMIT 1"""),
            {"ref": ref, "t": tick}).first()
        if a and (a.alive == 0 or a.health is not None and a.health <= 0.05 or str(a.status).lower() in ("wreck", "destroyed", "lost", "dead")
                  or a.blueprint_id and a.blueprint_id != costs.COMPUTE_BLUEPRINT):
            continue
        node = (a.node_id if a else None) or p.get("destination_node") or ""
        assets.setdefault(a.assembly_id if a else ref, (ref, node, r.state_since_tick))
    return assets


def _measure_fleet(conn, inp, assets, tick):
    """Require 30 consecutive link samples per kit and matching settled revenue endpoints."""
    if not assets or any(start > tick - 30 for _, _, start in assets.values()):
        return
    passes = 0
    for asm in assets:
        records = conn.execute(text("""
            SELECT tick, link_tier, alive, health, has_fault, power_ok, in_transit, blueprint_id
            FROM assembly_telemetry WHERE assembly_id=:a AND tick > :lo AND tick <= :hi ORDER BY tick"""),
            {"a": asm, "lo": tick - 30, "hi": tick}).all()
        if len(records) != 30 or any(r.link_tier == "unknown" or r.alive == 0 or r.has_fault or
                                    r.power_ok == 0 or r.in_transit or r.health is not None and r.health <= 0.05 for r in records):
            return
        if not any(r.alive != 0 and r.health and r.health > 0.05 and r.blueprint_id == costs.COMPUTE_BLUEPRINT
                   and r.link_tier == "high_gain_pass" for r in records):
            return
        passes += sum(r.link_tier == "high_gain_pass" for r in records)
    inp.coverage = passes / (30 * len(assets))
    delta = store.counter_growth(conn, tick - 30, tick)
    if delta is not None:
        inp.observed_compute_per_tick = delta[0] / 30


def payback_inputs(conn, tick: int) -> payback.Inputs:
    inp = payback.Inputs(max_age=int(policy_param(conn, "stale_data_ticks") or 10))
    m = store.latest_market(conn, "macro")
    if m:
        inp.macro_tick, macro = m
        for name, lane in (("orbital_compute", "compute"), ("beamed_energy", "energy")):
            curve = _curve(macro, name) or {}
            for key in ("q_world", "q_cap"):
                v = curve.get(key)
                if type(v) in (int, float) and math.isfinite(v):
                    setattr(inp, f"{key}_{lane}", v)
    assets = compute_assets(conn, tick)
    inp.cluster_duties = [payback.GEO_DUTY if "geo" in node else payback.LEO_DUTY
                          for _, node, _ in assets.values()] or None
    inp.our_clusters = len(assets)
    _measure_fleet(conn, inp, assets, tick)
    for raw, in conn.execute(text("""SELECT params_json FROM missions WHERE workflow='capex'
                                     AND canary=0 AND state='OPERATIONAL'""")):
        if json.loads(raw).get("kind") == "earth_pad_with_dish":
            inp.n_dishes = 2
    home = (store.whoami_at_or_before(conn, tick) or {}).get("home_spaceport_id")
    inp.cluster_capex_usd = costs.kit_quote(conn, home)
    inp.power_capex_usd = costs.kit_quote(conn, home, costs.POWER_BOM)
    if inp.cluster_capex_usd:
        prices = (store.catalog_section(conn, "spot_prices_by_hub") or {}).get(home) or {}
        inp.fuel_usd = costs.fuel_quote(prices)
        co = store.catalog_section(conn, "economy")["company"]
        flight = costs.positive(co.get("hitl_flight_fee_usd"))
        site = costs.positive(co.get("hitl_autonomy_fee_usd"))
        if flight and site:
            inp.qualification_usd = 4 * (flight + site)
    elif mods := store.catalog_section(conn, "modules"):
        # Partial catalog, indicative kit price only. No first-flight recovery until all costs are known.
        specs = kit.parse_modules({"modules": mods})
        inp.cluster_capex_usd = kit.plan(specs, kit.size_counts(specs), cost_mult=kit_cost_mult(conn)).insured_cost_usd
    return inp


def kit_cost_mult(conn) -> float:
    """Earth build cost = import_cost x earth_import_markup x home spaceport manufacturing_cost_mult
    (live catalog: 1.25 and Esrange 0.92). Readback after register_blueprint is the final word."""
    econ = store.catalog_section(conn, "economy") or {}
    markup = float(((econ.get("company") or {}).get("earth_import_markup")) or 1.0)
    home = None
    w = conn.execute(__import__("sqlalchemy").text(
        "SELECT payload_json FROM world_snapshots WHERE source = 'whoami' ORDER BY tick DESC LIMIT 1")).scalar()
    if w:
        home = (__import__("json").loads(w) or {}).get("home_spaceport_id")
    mult = 1.0
    ports = store.catalog_section(conn, "earth_spaceports") or []
    for sp in (ports.values() if isinstance(ports, dict) else ports):
        if isinstance(sp, dict) and sp.get("id") == home:
            mult = float(sp.get("manufacturing_cost_mult") or 1.0)
    return markup * mult


def start_experiment(engine: Engine, n: int, action_ref: str, spend_usd: float, tick: int) -> dict | None:
    """Start NEV experiment n before its action: nev_experiments row + a nev_experiment Called Shot."""
    exp = nev.EXPERIMENTS[n]
    lo, hi, point = exp.band(spend_usd)
    with engine.begin() as conn:
        observed = _observation(conn, tick)
        if not observed or tick - observed[0] > int(policy_param(conn, "stale_data_ticks") or 10):
            return None
        store.start_experiment(conn, nev.start_row(
            nev.Experiment(exp.n, f"{exp.hypothesis} | spend ${spend_usd:,.0f} band=[{lo:.2f},{hi:.2f}]",
                           exp.predicted_frac_of_spend, exp.band_frac_of_spend), action_ref, tick, observed[1]))
    shot = shots.nev_experiment(exp.experiment_id, lo, hi, point, tick)
    return shot


def due_shots(conn, tick: int) -> list[dict]:
    """The pricer's Called Shots that should exist now (research/13 §10.4), minus those already registered.

    asset_revenue: an asset_care mission is OPERATING (made at its first OPERATING tick; graded over 30 ticks).
    payback: a capex mission has started (band = latest payback row for its dish option x (0.75, 1.25)).
    nev_experiment: an experiment is open (band stored with it at start).
    """
    from sqlalchemy import text
    have = {(k, s) for k, s in conn.execute(text("SELECT kind, subject_ref FROM predictions"))}
    inp = payback_inputs(conn, tick)
    out = []
    assets = compute_assets(conn, tick)
    fresh = payback.valid_market(tick, inp)
    for ref, node, _ in assets.values():
        # Company counters cannot establish single-asset income after a second kit joins the lane.
        if len(assets) != 1 or not fresh or ("asset_revenue", f"asset:{ref}") in have:
            continue
        orbit = "geo" if "geo" in node else "leo"
        key = payback.GEO_KEY if orbit == "geo" else payback.SSO_KEY if node == "sso_polar" else payback.LEO_KEY
        duty = payback.GEO_DUTY if orbit == "geo" else payback.LEO_DUTY
        rivals = max(0.0, inp.q_world_compute - duty * payback.CLUSTER_PFLOPS * payback.coverage(inp))
        out.append(shots.asset_revenue(ref, orbit, inp.n_dishes, rivals, inp.q_cap_compute, key,
                                       coverage=payback.coverage(inp)))
    rows = conn.execute(text("SELECT mission_id, workflow, state, state_since_tick FROM missions "
                             "WHERE canary=0 AND workflow='capex' AND state IN ('ORDERED', 'BUILDING', 'OPERATIONAL')"))
    clusters = len(assets)
    for r in rows:
        if not fresh or clusters not in payback.DISH_ROW_CLUSTERS or ("payback", f"mission:{r.mission_id}") in have:
            continue
        key = f"second_pad_dish_n{clusters}"
        pb_ticks = conn.execute(text("SELECT payback_ticks FROM payback_rows WHERE option_key = :k "
                                     "AND tick BETWEEN :lo AND :hi ORDER BY tick DESC LIMIT 1"),
                                {"k": key, "lo": tick - inp.max_age, "hi": tick}).scalar()
        if pb_ticks:
            out.append(shots.payback_shot(r.mission_id, float(pb_ticks), int(r.state_since_tick), key))
    for e in store.open_experiments(conn):
        mm = _BAND.search(e["hypothesis"])
        subj = f"experiment:{e['experiment_id']}"
        if mm and ("nev_experiment", subj) not in have:
            lo, hi = float(mm.group(1)), float(mm.group(2))
            out.append(shots.nev_experiment(e["experiment_id"], lo, hi, (lo + hi) / 2, int(e["start_tick"])))
    return out


def _observation(conn, tick, *, after=False):
    """Read an actual whoami observation, never a carried-forward NEV sample."""
    relation, order = (">=", "ASC") if after else ("<=", "DESC")
    row = conn.execute(text(f"""SELECT tick, payload_json FROM world_snapshots WHERE source='whoami'
         AND tick {relation} :t ORDER BY tick {order}, fetched_ms DESC LIMIT 1"""), {"t": tick}).first()
    if row:
        sample = nev.build_sample(row.tick, json.loads(row.payload_json), None)
        if sample and math.isfinite(sample["nev_usd"]):
            return row.tick, sample["nev_usd"]
    return None


def _settle(conn, exp, top):
    """One isolated receipt or a complete batch, bracketed by distinct company observations."""
    band = _BAND.search(exp["hypothesis"])
    before = _observation(conn, exp["start_tick"])
    if not band or not before:
        return False
    ref = exp["action_ref"]
    match = re.fullmatch(r"receipt:(\d+):(\d+)", ref)
    if match:
        receipts = conn.execute(text("""SELECT tick, ok FROM receipts WHERE stream_epoch=:e AND seq=:s"""),
                                {"e": int(match[1]), "s": int(match[2])}).all()
    elif ref.startswith("batch:"):
        receipts = conn.execute(text("""SELECT r.tick, r.ok FROM batch_actions a LEFT JOIN receipts r
            ON a.receipt_epoch=r.stream_epoch AND a.receipt_seq=r.seq WHERE a.batch_id=:b"""),
            {"b": ref[6:]}).all()
    else:
        return False
    if not receipts or any(r.tick is None for r in receipts):
        return False
    last = max(r.tick for r in receipts)
    after = _observation(conn, max(exp["start_tick"] + SETTLE_TICKS, last + SETTLE_TICKS), after=True)
    if not after or after[0] > top:
        return False
    bounds = {"lo": before[0], "hi": after[0]}
    def during(table, col, expr, condition=""):
        return conn.execute(text(f"SELECT {expr} FROM {table} WHERE {col} > :lo AND {col} <= :hi {condition}"),
                            bounds).scalar() or 0
    growth = store.counter_growth(conn, before[0], after[0])
    clean = (before[1] == exp["nev_before_usd"] and all(r.ok and r.tick > before[0] and
             r.tick >= exp["start_tick"] for r in receipts) and growth is not None
             and during("receipts", "tick", "count(*)", "AND ok=1") == len(receipts)
             and not during("fills", "tick", "count(*)", "AND our_side IN ('buy','sell')"))
    delta, verdict = None, "inconclusive"
    if clean:
        fees = (during("stand_runs", "created_tick", "sum(cost_usd)") +
                during("world_snapshots", "tick", "sum(cost_usd)"))
        delta = after[1] - before[1] - sum(growth) + fees
        verdict = nev.verdict(delta, float(band[1]), float(band[2]))
    store.finish_experiment(conn, exp["experiment_id"], after[0], after[1], verdict, delta=delta)
    return True


def step(engine: Engine, state: State) -> dict:
    """One pass. Returns counts for logging and tests."""
    out = {"samples": 0, "payback_rows": 0, "experiments_finished": 0, "shots_registered": 0}
    with engine.begin() as conn:
        top = store.latest_tick(conn)
        if top is None:
            return out
        last = store.last_sampled_tick(conn)
        first_ever = last is None
        start = (store.earliest_tick(conn) if first_ever else last + 1)   # backfill history on first run
        for t in range(start, top + 1):
            row = nev.build_sample(t, store.whoami_at_or_before(conn, t), store.telemetry_at(conn, t))
            if row:
                store.insert_sample(conn, row)
                out["samples"] += 1
                if first_ever:
                    # Experiment 1: the starting snapshot. Hypothesis: NEV == cash at the start.
                    exp = nev.EXPERIMENTS[1]
                    store.start_experiment(conn, nev.start_row(exp, f"metric:nev@{t}", t, row["nev_usd"]))
                    v = "confirmed" if abs(row["nev_usd"] - row["cash_usd"]) <= 1.0 else "refuted"
                    store.finish_experiment(conn, exp.experiment_id, t, row["nev_usd"], v,
                                            delta=row["cash_usd"] - row["nev_usd"])
                    first_ever = False

        if state.last_payback_tick is None or top - state.last_payback_tick >= PAYBACK_EVERY:
            rows = payback.build_rows(top, payback_inputs(conn, top))
            store.insert_payback_rows(conn, rows)
            state.last_payback_tick = top
            out["payback_rows"] = len(rows)

        for e in store.open_experiments(conn):
            if top - e["start_tick"] < SETTLE_TICKS:
                continue
            if _settle(conn, e, top):
                out["experiments_finished"] += 1

    with engine.begin() as conn:
        due = due_shots(conn, top)
    for shot in due:
        key = (shot["kind"], shot["subject_ref"])
        if key not in state.registered and all((p["kind"], p["subject_ref"]) != key for p in state.pending_shots):
            state.pending_shots.append(shot)

    still = []
    for s in state.pending_shots:
        if shots.register(s, engine):
            out["shots_registered"] += 1
            state.registered.add((s["kind"], s["subject_ref"]))
        else:
            still.append(s)
    state.pending_shots = still
    return out
