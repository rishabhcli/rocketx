"""Ingest persistence: raw packets, typed fan-out, cursor and gaps (research/13 sections 3.2, 4.2, 4.3).

Every function takes an open Connection inside the caller's transaction. One packet = one
transaction: raw insert, typed fan-out (in a savepoint, so a parse failure never loses the raw
row), cursor advance.
"""
from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db

log = logging.getLogger("ingest")

SHAPES = {"high_gain_pass": "full", "low_rate_beacon": "bucketed", "occluded_blackout": "blackout"}
_unknown_tier_logged: set[str] = set()


# ---- defensive casts (research/13 section 4.3 general rules) -------------------

def _f(v):
    return None if v is None else float(v)


def _i(v):
    return None if v is None else int(float(v))


def _b(v):
    if v is None:
        return None
    if isinstance(v, str):
        return 1 if v.strip().lower() in ("1", "true", "yes", "y", "t") else 0
    return 1 if v else 0


def _req(d: dict, *keys):
    missing = [k for k in keys if k not in d or d[k] is None]
    if missing:
        raise KeyError(f"missing required keys {missing}")


# ---- cursor and gaps ----------------------------------------------------------

def read_cursor(conn: Connection) -> tuple[int, int]:
    row = conn.execute(text("SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1")).first()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def record_gap(conn: Connection, epoch: int, after_seq: int, reason: str, detail: dict,
               now: int | None = None) -> str:
    t = db.now_ms() if now is None else now
    gap_id = db.new_id("GAP", t)
    conn.execute(text("INSERT INTO stream_gaps (gap_id, stream_epoch, after_seq, resumed_seq, reason, "
                      "detail_json, detected_ms) VALUES (:g, :e, :a, NULL, :r, :d, :t)"),
                 {"g": gap_id, "e": epoch, "a": after_seq, "r": reason, "d": db.dumps_json(detail), "t": t})
    log.warning("stream_gap reason=%s epoch=%s after_seq=%s", reason, epoch, after_seq)
    return gap_id


def handle_hello(conn: Connection, hello: dict, now: int | None = None) -> dict:
    """Step 3. Returns {epoch, after_seq, backfill}: where the stream should resume from."""
    epoch, last_seq = read_cursor(conn)
    h_epoch = int(hello["stream_epoch"])
    latest = int(hello.get("latest_seq") or 0)
    backfill = False
    if h_epoch != epoch or latest < last_seq:
        record_gap(conn, h_epoch, 0, "epoch_reset",
                   {"stored_epoch": epoch, "stored_last_seq": last_seq, "hello": hello}, now)
        epoch, last_seq, backfill = h_epoch, 0, True
        db.advance_cursor(conn, epoch, 0, int(hello.get("current_tick") or 0), now)
    evicted = hello.get("buffer_evicted_before_seq")
    if evicted is not None and int(evicted) > last_seq + 1:
        record_gap(conn, epoch, last_seq, "evicted",
                   {"buffer_evicted_before_seq": evicted,
                    "buffer_evicted_before_tick": hello.get("buffer_evicted_before_tick"),
                    "min_available_seq": hello.get("min_available_seq")}, now)
        backfill = True
    return {"epoch": epoch, "after_seq": last_seq, "backfill": backfill}


# ---- packets ------------------------------------------------------------------

def ingest_packet(conn: Connection, epoch: int, pkt: dict, source: str, received_ms: int | None = None,
                  company_id: str | None = None) -> bool:
    """Step 4. Returns True if the packet was new. Duplicates are a no-op (primary key)."""
    seq, tick, kind = int(pkt["seq"]), int(pkt["tick"]), str(pkt["kind"])
    data = pkt.get("data") if isinstance(pkt.get("data"), dict) else {}
    res = conn.execute(text(
        "INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json, received_ms, source) "
        "VALUES (:e, :s, :t, :k, :p, :r, :src) ON CONFLICT (stream_epoch, seq) DO NOTHING"),
        {"e": epoch, "s": seq, "t": tick, "k": kind, "p": db.dumps_json(pkt),
         "r": db.now_ms() if received_ms is None else received_ms, "src": source})
    new = res.rowcount == 1
    if new:
        fan = FANOUT.get(kind)
        if fan is not None:
            sp = conn.begin_nested()
            try:
                fan(conn, epoch, seq, tick, data, company_id)
                sp.commit()
            except Exception as e:  # keep the raw row, log, carry on (research/13 section 4.2 step 4)
                sp.rollback()
                log.warning("typed_parse_failed kind=%s epoch=%s seq=%s error=%r", kind, epoch, seq, e)
    db.advance_cursor(conn, epoch, seq, tick)
    return new


# ---- typed fan-out (research/13 section 4.3) -------------------------------------

def _telemetry(conn, epoch, seq, tick, d, _company):
    _req(d, "cash", "credit_debt")
    w = d.get("home_weather") or {}
    assemblies = d.get("assemblies") or []
    t = _i(d.get("tick")) if d.get("tick") is not None else tick
    conn.execute(text("""
        INSERT INTO telemetry (stream_epoch, tick, seq, cash_usd, credit_debt_usd, beamed_power_revenue_usd,
          orbital_compute_revenue_usd, home_spaceport_id, home_clearance, home_wind_shear_ms,
          home_next_clear_eta_ticks, in_transit_count, command_queue_len, assemblies_count, payload_json)
        VALUES (:e, :t, :s, :cash, :debt, :bp, :oc, :hs, :clr, :ws, :eta, :itc, :cql, :n, :p)
        ON CONFLICT (stream_epoch, tick) DO NOTHING"""),
        {"e": epoch, "t": t, "s": seq, "cash": float(d["cash"]), "debt": float(d["credit_debt"]),
         "bp": _f(d.get("beamed_power_revenue_usd")), "oc": _f(d.get("orbital_compute_revenue_usd")),
         "hs": d.get("home_spaceport_id"), "clr": w.get("clearance"), "ws": _f(w.get("wind_shear_ms")),
         "eta": _i(w.get("next_clear_eta_ticks")), "itc": _i(d.get("in_transit_count")),
         "cql": _i(d.get("command_queue_len")), "n": len(assemblies), "p": db.dumps_json(d)})
    for a in assemblies:
        _assembly(conn, epoch, t, a)


def _assembly(conn, epoch, tick, a: dict):
    tier = a.get("link_tier")
    shape = SHAPES.get(tier)
    row = {"aid": str(a["assembly_id"]), "t": tick, "e": epoch, "label": a.get("label"),
           "bp": a.get("blueprint_id"), "node": a.get("node_id"), "itr": _b(a.get("in_transit")),
           "tier": tier if shape else "unknown", "shape": shape or "unknown", "health": None,
           "hb": None, "alive": None, "batt": None, "fuel": None, "pr": None, "pok": None, "temp": None,
           "fault": None, "status": None, "npt": None, "p": db.dumps_json(a)}
    if shape == "full":
        row.update(health=_f(a.get("health")), batt=_f(a.get("battery_kwh")), fuel=_f(a.get("fuel_t")),
                   pr=_f(a.get("power_ratio")), temp=_f(a.get("bus_temp_k")), fault=_b(a.get("has_fault")))
    elif shape == "bucketed":
        row.update(alive=_b(a.get("alive")), hb=a.get("health_bucket"), pok=_b(a.get("power_ok")),
                   fault=_b(a.get("fault_flag")), npt=_i(a.get("next_pass_tick")))
    elif shape == "blackout":
        row.update(status=a.get("status"), npt=_i(a.get("next_pass_tick")))
    else:
        row["itr"] = None
        if row["aid"] not in _unknown_tier_logged:
            _unknown_tier_logged.add(row["aid"])
            log.warning("unknown_link_tier assembly=%s link_tier=%r", row["aid"], tier)
    conn.execute(text("""
        INSERT INTO assembly_telemetry (assembly_id, tick, stream_epoch, label, blueprint_id, node_id, in_transit,
          link_tier, shape, health, health_bucket, alive, battery_kwh, fuel_t, power_ratio, power_ok, bus_temp_k,
          has_fault, status, next_pass_tick, payload_json)
        VALUES (:aid, :t, :e, :label, :bp, :node, :itr, :tier, :shape, :health, :hb, :alive, :batt, :fuel, :pr,
          :pok, :temp, :fault, :status, :npt, :p)
        ON CONFLICT (assembly_id, tick) DO NOTHING"""), row)


def _receipt(conn, epoch, seq, tick, d, _company):
    _req(d, "ok", "summary")
    conn.execute(text("""
        INSERT INTO receipts (stream_epoch, seq, tick, ok, summary, created_id, command_id, target_node,
          queued_for_pass_tick, execute_tick, payload_json)
        VALUES (:e, :s, :t, :ok, :sum, :cid, :cmd, :tn, :qp, :ex, :p)
        ON CONFLICT (stream_epoch, seq) DO NOTHING"""),
        {"e": epoch, "s": seq, "t": _i(d.get("tick")) if d.get("tick") is not None else tick,
         "ok": _b(d["ok"]), "sum": str(d["summary"]), "cid": d.get("created_id"), "cmd": d.get("command_id"),
         "tn": d.get("target_node"), "qp": _i(d.get("queued_for_pass_tick")), "ex": _i(d.get("execute_tick")),
         "p": db.dumps_json(d)})


def _queued(conn, epoch, seq, _tick, d, _company):
    _req(d, "command_id")
    conn.execute(text("""
        INSERT INTO queued_commands (command_id, target_node, queued_tick, queued_for_pass_tick, execute_tick,
          first_seen_epoch, first_seen_seq, payload_json)
        VALUES (:c, :tn, :qt, :qp, :ex, :e, :s, :p)
        ON CONFLICT (command_id) DO UPDATE SET
          target_node = excluded.target_node, queued_tick = excluded.queued_tick,
          queued_for_pass_tick = excluded.queued_for_pass_tick, execute_tick = excluded.execute_tick,
          payload_json = excluded.payload_json"""),
        {"c": str(d["command_id"]), "tn": d.get("target_node"), "qt": _i(d.get("queued_tick")),
         "qp": _i(d.get("queued_for_pass_tick")), "ex": _i(d.get("execute_tick")), "e": epoch, "s": seq,
         "p": db.dumps_json(d)})


def _flight(conn, epoch, seq, tick, d, _company):
    _req(d, "id", "assembly_id", "phase", "outcome")
    conn.execute(text("""
        INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, body_id, from_node,
          to_node, flight_time_s, achieved_apoapsis_m, achieved_periapsis_m, peak_q_pa, peak_g_load, peak_heat_wm2,
          delta_v_expended_ms, propellant_used_t, propellant_remaining_t, booster_recovered, booster_touchdown_ms,
          booster_pad_error_m, payload_json)
        VALUES (:id, :t, :aid, :ph, :out, :diag, :body, :fn, :tn, :fts, :apo, :peri, :q, :g, :heat, :dv, :pu, :pr,
          :br, :btd, :bpe, :p)
        ON CONFLICT (flight_id) DO NOTHING"""),
        {"id": str(d["id"]), "t": _i(d.get("tick")) if d.get("tick") is not None else tick,
         "aid": str(d["assembly_id"]), "ph": str(d["phase"]), "out": str(d["outcome"]),
         "diag": str(d.get("diagnostic") or ""), "body": d.get("body_id"), "fn": d.get("from_node"),
         "tn": d.get("to_node"), "fts": _f(d.get("flight_time_s")), "apo": _f(d.get("achieved_apoapsis_m")),
         "peri": _f(d.get("achieved_periapsis_m")), "q": _f(d.get("peak_q_pa")), "g": _f(d.get("peak_g_load")),
         "heat": _f(d.get("peak_heat_wm2")), "dv": _f(d.get("delta_v_expended_ms")),
         "pu": _f(d.get("propellant_used_t")), "pr": _f(d.get("propellant_remaining_t")),
         "br": _b(d.get("booster_recovered")), "btd": _f(d.get("booster_touchdown_ms")),
         "bpe": _f(d.get("booster_pad_error_m")), "p": db.dumps_json(d)})


def _event(conn, epoch, seq, tick, d, _company):
    _req(d, "severity", "category", "message")
    conn.execute(text("""
        INSERT INTO events (stream_epoch, seq, tick, severity, category, message, company_id, payload_json)
        VALUES (:e, :s, :t, :sev, :cat, :msg, :co, :p) ON CONFLICT (stream_epoch, seq) DO NOTHING"""),
        {"e": epoch, "s": seq, "t": _i(d.get("tick")) if d.get("tick") is not None else tick,
         "sev": str(d["severity"]), "cat": str(d["category"]), "msg": str(d["message"]),
         "co": d.get("company_id"), "p": db.dumps_json(d)})


# geoscan_cells, assays, fills and dm_inbox stay raw-only until after first-flight integration (research/10 section 1).
FANOUT = {
    "telemetry_pulse": _telemetry,
    "action_receipt": _receipt,
    "command_queued": _queued,
    "flight_playback": _flight,
    "event": _event,
}
