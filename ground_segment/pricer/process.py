"""The pricer child process logic (python -m ground_segment.pricer). Env: DB_URL only.

Every loop:
  - one nev_samples row per new tick (whoami NEV + that tick's telemetry_pulse)
  - experiment 1 (starting snapshot) at the first sample
  - payback_rows every PAYBACK_EVERY ticks from macro + catalog (+ assumptions, labelled)
  - open NEV experiments finish SETTLE_TICKS after they start
  - pending Called Shots retry until the PredictionLedger exists
Nothing here calls the network or another process: inputs come from the DB.
"""
from __future__ import annotations

import re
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


def payback_inputs(conn, tick: int) -> payback.Inputs:
    inp = payback.Inputs()
    m = store.latest_market(conn, "macro")
    if m:
        mtick, macro = m
        c = _curve(macro, "orbital_compute")
        if c and c["q_cap"] is not None:
            inp.q_world_compute = float(c["q_world"] or 0.0)
            inp.q_cap_compute = float(c["q_cap"])
            inp.macro_tick = mtick
    # Our operating clusters and the duty each can hold (payback.GEO_DUTY / LEO_DUTY for the real kit).
    from sqlalchemy import text as _t
    duties = []
    for (subj,) in conn.execute(_t("SELECT subject_ref FROM missions WHERE workflow = 'asset_care' "
                                   "AND state = 'OPERATING' AND canary = 0")):
        node = conn.execute(_t("SELECT node_id FROM assembly_telemetry WHERE assembly_id = :a ORDER BY tick DESC "
                               "LIMIT 1"), {"a": subj}).scalar() or ""
        duties.append(payback.GEO_DUTY if "geo" in node else payback.LEO_DUTY)
    inp.cluster_duties = duties or None
    inp.our_clusters = len(duties)
    # Kit cost from the catalog the world cache stored (section 'modules'), sized like the kit table.
    mods = store.catalog_section(conn, "modules")
    if mods:
        specs = kit.parse_modules({"modules": mods})
        k = kit.plan(specs, kit.size_counts(specs), cost_mult=kit_cost_mult(conn))
        if k.insured_cost_usd:
            inp.cluster_capex_usd = k.insured_cost_usd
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
        before = store.nev_at(conn, tick)
        if before is None:
            return None
        store.start_experiment(conn, nev.start_row(
            nev.Experiment(exp.n, f"{exp.hypothesis} | spend ${spend_usd:,.0f} band=[{lo:.2f},{hi:.2f}]",
                           exp.predicted_frac_of_spend, exp.band_frac_of_spend), action_ref, tick, before))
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
    m = store.latest_market(conn, "macro")
    q_world, q_cap = 0.0, 90.0
    if m:
        c = _curve(m[1], "orbital_compute")
        if c and c["q_cap"]:
            q_world, q_cap = float(c["q_world"] or 0), float(c["q_cap"])
    out = []
    rows = conn.execute(text("SELECT mission_id, workflow, subject_ref, state, state_since_tick, params_json "
                             "FROM missions WHERE canary = 0 ORDER BY created_ms")).all()
    operating = [r for r in rows if r.workflow == "asset_care" and r.state == "OPERATING"]
    for r in operating:
        subj = f"asset:{r.subject_ref}"
        if ("asset_revenue", subj) in have:
            continue
        node = conn.execute(text("SELECT node_id FROM assembly_telemetry WHERE assembly_id = :a ORDER BY tick DESC "
                                 "LIMIT 1"), {"a": r.subject_ref}).scalar() or ""
        orbit = "geo" if "geo" in node else "leo"
        key = payback.GEO_KEY if orbit == "geo" else payback.LEO_KEY
        others = max(0, len(operating) - 1) * payback.CLUSTER_PFLOPS * payback.pass_fraction(1)
        out.append(shots.asset_revenue(r.subject_ref, orbit, 1, max(0.0, q_world - others), q_cap, key))
    clusters = max(1, len(operating))
    for r in rows:
        if r.workflow != "capex" or r.state in ("FAILED", "CANCELED") or ("payback", f"mission:{r.mission_id}") in have:
            continue
        key = f"second_pad_dish_n{min(3, clusters)}"
        pb_ticks = conn.execute(text("SELECT payback_ticks FROM payback_rows WHERE option_key = :k "
                                     "ORDER BY tick DESC LIMIT 1"), {"k": key}).scalar()
        if pb_ticks:
            out.append(shots.payback_shot(r.mission_id, float(pb_ticks), int(r.state_since_tick), key))
    for e in store.open_experiments(conn):
        mm = _BAND.search(e["hypothesis"])
        subj = f"experiment:{e['experiment_id']}"
        if mm and ("nev_experiment", subj) not in have:
            lo, hi = float(mm.group(1)), float(mm.group(2))
            out.append(shots.nev_experiment(e["experiment_id"], lo, hi, (lo + hi) / 2, int(e["start_tick"])))
    return out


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
                    store.finish_experiment(conn, exp.experiment_id, t, row["cash_usd"], v)
                    first_ever = False

        if state.last_payback_tick is None or top - state.last_payback_tick >= PAYBACK_EVERY:
            rows = payback.build_rows(top, payback_inputs(conn, top))
            store.insert_payback_rows(conn, rows)
            state.last_payback_tick = top
            out["payback_rows"] = len(rows)

        for e in store.open_experiments(conn):
            if top - e["start_tick"] < SETTLE_TICKS:
                continue
            after = store.nev_at(conn, top)
            m = _BAND.search(e["hypothesis"])
            if after is None or not m:
                continue
            lo, hi = float(m.group(1)), float(m.group(2))
            store.finish_experiment(conn, e["experiment_id"], top, after,
                                    nev.verdict(after - e["nev_before_usd"], lo, hi))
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
