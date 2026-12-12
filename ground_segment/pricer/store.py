"""DB reads and writes for the pricer. Writes ONLY its own tables (research/13 §3.5):
payback_rows, nev_samples, nev_experiments. Reads the world cache and ingest tables.
"""
from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.engine import Connection


def _json(s: str | None) -> dict | None:
    try:
        return json.loads(s) if s else None
    except ValueError:
        return None


# ---- reads (other owners' tables) ---------------------------------------------

def latest_tick(conn: Connection) -> int | None:
    """Newest tick we know from telemetry (ingest) or whoami (world cache)."""
    a = conn.execute(text("SELECT max(tick) FROM telemetry")).scalar()
    b = conn.execute(text("SELECT max(tick) FROM world_snapshots WHERE source = 'whoami'")).scalar()
    vals = [v for v in (a, b) if v is not None]
    return max(vals) if vals else None


def earliest_tick(conn: Connection) -> int | None:
    a = conn.execute(text("SELECT min(tick) FROM telemetry")).scalar()
    b = conn.execute(text("SELECT min(tick) FROM world_snapshots WHERE source = 'whoami'")).scalar()
    vals = [v for v in (a, b) if v is not None]
    return min(vals) if vals else None


def telemetry_at(conn: Connection, tick: int) -> dict | None:
    row = conn.execute(text("""
        SELECT cash_usd, credit_debt_usd, beamed_power_revenue_usd, orbital_compute_revenue_usd
        FROM telemetry WHERE tick = :tick ORDER BY stream_epoch DESC LIMIT 1"""), {"tick": tick}).mappings().first()
    return dict(row) if row else None


def whoami_at_or_before(conn: Connection, tick: int) -> dict | None:
    row = conn.execute(text("""
        SELECT payload_json FROM world_snapshots
        WHERE source = 'whoami' AND tick <= :tick ORDER BY tick DESC, fetched_ms DESC LIMIT 1"""),
        {"tick": tick}).first()
    return _json(row[0]) if row else None


def latest_market(conn: Connection, source: str) -> tuple[int, dict] | None:
    row = conn.execute(text("""
        SELECT tick, payload_json FROM market_snapshots WHERE source = :s
        ORDER BY tick DESC, fetched_ms DESC LIMIT 1"""), {"s": source}).first()
    return (int(row[0]), _json(row[1]) or {}) if row else None


def catalog_section(conn: Connection, section: str) -> dict | list | None:
    row = conn.execute(text("SELECT payload_json FROM catalog_cache WHERE section = :s"), {"s": section}).first()
    return _json(row[0]) if row else None


def nev_at(conn: Connection, tick: int) -> float | None:
    return conn.execute(text("SELECT nev_usd FROM nev_samples WHERE tick <= :t ORDER BY tick DESC LIMIT 1"),
                        {"t": tick}).scalar()


def last_sampled_tick(conn: Connection) -> int | None:
    return conn.execute(text("SELECT max(tick) FROM nev_samples")).scalar()


# ---- writes (pricer-owned tables) ---------------------------------------------

def insert_sample(conn: Connection, row: dict) -> None:
    conn.execute(text("""
        INSERT INTO nev_samples (tick, nev_usd, cash_usd, debt_usd, off_earth_assets_usd,
                                 compute_revenue_cum_usd, power_revenue_cum_usd, lane_breakdown_json)
        VALUES (:tick, :nev_usd, :cash_usd, :debt_usd, :off_earth_assets_usd,
                :compute_revenue_cum_usd, :power_revenue_cum_usd, :lane_breakdown_json)
        ON CONFLICT (tick) DO NOTHING"""), row)


def insert_payback_rows(conn: Connection, rows: list[dict]) -> None:
    for r in rows:
        conn.execute(text("""
            INSERT INTO payback_rows (row_id, tick, lane, option_key, capex_usd, revenue_per_tick_usd,
                                      payback_ticks, inputs_json)
            VALUES (:row_id, :tick, :lane, :option_key, :capex_usd, :revenue_per_tick_usd,
                    :payback_ticks, :inputs_json)
            ON CONFLICT (row_id) DO NOTHING"""), r)


def start_experiment(conn: Connection, row: dict) -> None:
    conn.execute(text("""
        INSERT INTO nev_experiments (experiment_id, hypothesis, action_ref, start_tick, nev_before_usd)
        VALUES (:experiment_id, :hypothesis, :action_ref, :start_tick, :nev_before_usd)
        ON CONFLICT (experiment_id) DO NOTHING"""), row)


def finish_experiment(conn: Connection, experiment_id: str, end_tick: int, nev_after: float, verdict: str, *,
                      delta: float | None) -> None:
    conn.execute(text("""
        UPDATE nev_experiments
        SET end_tick = :end_tick, nev_after_usd = :nev_after, delta_usd = :delta,
            verdict = :verdict
        WHERE experiment_id = :id AND end_tick IS NULL"""),
        {"end_tick": end_tick, "nev_after": nev_after, "verdict": verdict, "id": experiment_id, "delta": delta})


def open_experiments(conn: Connection) -> list[dict]:
    rows = conn.execute(text("SELECT * FROM nev_experiments WHERE end_tick IS NULL ORDER BY start_tick"))
    return [dict(r) for r in rows.mappings()]


def counter_growth(conn, start, end):
    """Deltas across two distinct telemetry ticks in one stream. Reject resets or missing counters."""
    rows = conn.execute(text("""
        SELECT stream_epoch, tick, orbital_compute_revenue_usd, beamed_power_revenue_usd FROM telemetry
        WHERE tick IN (:start, :end) ORDER BY tick"""), {"start": start, "end": end}).all()
    if len(rows) != 2 or rows[0][0] != rows[1][0] or any(None in row for row in rows):
        return None
    changes = tuple(rows[1][k] - rows[0][k] for k in (2, 3))
    return changes if min(changes) >= 0 else None


def current_paybacks(conn, tick, max_age=10):
    """One coherent planning generation, checked against the timestamp of its actual market inputs."""
    rows = conn.execute(text("""
        SELECT lane, option_key, capex_usd, revenue_per_tick_usd, payback_ticks, tick, inputs_json
        FROM payback_rows WHERE tick = (SELECT max(tick) FROM payback_rows WHERE tick BETWEEN :lo AND :t
            AND option_key LIKE 'second_pad_dish_n%') AND lane IN ('a_launch','b_compute','c_energy')
        ORDER BY CASE WHEN payback_ticks IS NULL THEN 1 ELSE 0 END, payback_ticks, option_key"""),
        {"lo": tick - max_age, "t": tick}).mappings()
    results = []
    for row in rows:
        d = dict(row)
        inputs = _json(d.pop("inputs_json")) or {}
        market = inputs.get("market_valid") or {}
        at = str(market.get("source", "")).removeprefix("macro@")
        if not market.get("value") or not at.isdecimal() or not (tick - max_age <= int(at) <= d["tick"]):
            continue
        d["market_tick"] = int(at)
        d["scenario"] = {k: v.get("value") for k, v in inputs.items() if isinstance(v, dict)}
        results.append(d)
    return results
