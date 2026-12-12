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
    # Kit cost from the catalog the world cache stored (section 'modules'), sized like the kit table.
    mods = store.catalog_section(conn, "modules")
    if mods:
        specs = kit.parse_modules({"modules": mods})
        k = kit.plan(specs, kit.size_counts(specs))
        if k.insured_cost_usd:
            inp.cluster_capex_usd = k.insured_cost_usd
    return inp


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

    still = []
    for s in state.pending_shots:
        if shots.register(s):
            out["shots_registered"] += 1
        else:
            still.append(s)
    state.pending_shots = still
    return out
