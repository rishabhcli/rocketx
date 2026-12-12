"""Receipt correlation, minimal pass (research/13 section 5.3 steps 1, 3, 5, 6; research/10 section 2.1 step 2).

Receipts carry no idempotency key, so the daemon links each `receipts` row to a `batch_actions` row:
  1. candidates: unmatched actions of queued/deduplicated batches with sent_tick <= receipt tick, oldest first
  3. created_id: the candidate whose expect_created_prefix fits the receipt's created_id
  5. FIFO: otherwise the oldest candidate (an ok receipt without created_id skips actions that expect one)
  6. batch status: all matched -> confirmed / partial; nothing matched 5 ticks after sent_tick -> unconfirmed
Steps 2 (command_id) and 4 (summary regex) land after first-flight integration.
"""
from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ground_segment.common import db

log = logging.getLogger("daemon.receipts")

UNCONFIRMED_AFTER_TICKS = 5
LOOKBACK_TICKS = 64


def _candidates(conn: Connection, receipt_tick: int) -> list[dict]:
    return [dict(r) for r in conn.execute(text("""
        SELECT a.batch_id, a.action_index, a.kind, a.expect_created_prefix, b.sent_tick, b.created_ms
        FROM batch_actions a JOIN batches b ON b.batch_id = a.batch_id
        WHERE a.receipt_seq IS NULL
          AND b.status IN ('queued', 'deduplicated')
          AND b.sent_tick IS NOT NULL AND b.sent_tick <= :t
        ORDER BY b.sent_tick, b.created_ms, a.batch_id, a.action_index"""), {"t": receipt_tick}).mappings()]


def _pick(cands: list[dict], receipt: dict) -> tuple[dict | None, str | None]:
    created = receipt["created_id"]
    if created:
        for c in cands:
            p = c["expect_created_prefix"]
            if p and created.startswith(p):
                return c, "created_id"
    pool = cands
    if receipt["ok"] and not created:
        pool = [c for c in cands if not c["expect_created_prefix"]]
    return (pool[0], "fifo") if pool else (None, None)


def correlate(conn: Connection, current_tick: int) -> dict:
    """Match new receipts, then settle batch statuses. Returns counts plus the unmatched receipt refs."""
    receipts = conn.execute(text("""
        SELECT r.stream_epoch, r.seq, r.tick, r.ok, r.summary, r.created_id
        FROM receipts r
        WHERE r.tick >= :since
          AND NOT EXISTS (SELECT 1 FROM batch_actions a
                          WHERE a.receipt_epoch = r.stream_epoch AND a.receipt_seq = r.seq)
        ORDER BY r.stream_epoch, r.seq"""), {"since": current_tick - LOOKBACK_TICKS}).mappings().all()
    matched, unmatched = 0, []
    for r in receipts:
        c, how = _pick(_candidates(conn, r["tick"]), r)
        if c is None:
            unmatched.append(f"receipt:{r['stream_epoch']}:{r['seq']}")
            continue
        conn.execute(text("""
            UPDATE batch_actions SET receipt_epoch = :e, receipt_seq = :s, receipt_ok = :ok, created_id = :cid,
              matched_by = :how
            WHERE batch_id = :b AND action_index = :i AND receipt_seq IS NULL"""),
            {"e": r["stream_epoch"], "s": r["seq"], "ok": r["ok"], "cid": r["created_id"], "how": how,
             "b": c["batch_id"], "i": c["action_index"]})
        matched += 1
    for ref in unmatched:
        log.warning("unmatched_receipt ref=%s", ref)
    settled = settle_batches(conn, current_tick)
    return {"matched": matched, "unmatched": unmatched, **settled}


def settle_batches(conn: Connection, current_tick: int) -> dict:
    out = {"confirmed": 0, "partial": 0, "unconfirmed": 0}
    rows = conn.execute(text("""
        SELECT b.batch_id, b.sent_tick, count(*) AS n,
               sum(CASE WHEN a.receipt_seq IS NOT NULL THEN 1 ELSE 0 END) AS got,
               sum(CASE WHEN a.receipt_ok = 0 THEN 1 ELSE 0 END) AS bad
        FROM batches b JOIN batch_actions a ON a.batch_id = b.batch_id
        WHERE b.status IN ('queued', 'deduplicated')
        GROUP BY b.batch_id, b.sent_tick""")).mappings().all()
    t = db.now_ms()
    for r in rows:
        status = None
        if r["got"] == r["n"]:
            status = "partial" if r["bad"] else "confirmed"
        elif r["got"] == 0 and r["sent_tick"] is not None and current_tick - r["sent_tick"] >= UNCONFIRMED_AFTER_TICKS:
            status = "unconfirmed"
        if status:
            conn.execute(text("UPDATE batches SET status = :s, confirmed_tick = :ct, updated_ms = :t "
                              "WHERE batch_id = :b"),
                         {"s": status, "ct": current_tick if status != "unconfirmed" else None, "t": t,
                          "b": r["batch_id"]})
            out[status] += 1
    return out
