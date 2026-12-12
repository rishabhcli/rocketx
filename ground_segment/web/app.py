"""S5 owns this router (research/10 section 9). The supervisor mounts it on 0.0.0.0:8080.

/status is the research/13 section 11 MissionControlStatus document, built from DB reads
only. It never returns a token, key, DSN, email or raw DM text. Sections whose writers
have not landed yet come back empty (zero counts, empty lists, nulls), never missing.
"""
import json
import pathlib
import statistics

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import text
from sqlalchemy.engine import Engine

from ground_segment.common import db
from ground_segment.common.db import now_ms
from ground_segment.daemon import stands   # read-only: the pass rule for stand results (S1)
from ground_segment.pricer import economy as econ   # S4 owns the money numbers (docs/demo-panels.md)

router = APIRouter()
MISSION_CONTROL_HTML = pathlib.Path(__file__).with_name("mission_control.html")

HEALTHY_MAX_PACKET_AGE_S = 10.0   # healthy = last_packet_age_s < 10 and the lease is held
LEASE_NAME = "daemon"
CANARY_TYPES_TOTAL = 8            # C1-C8 (research/14 section 7)
LIST_LIMIT = 20
TERMINAL_STATES = {                # research/13 section 6
    "qualify_program": {"RELEASED", "REJECTED", "PARKED"},
    "launch_mission": {"COMPLETE", "OPERATING", "FAILED"},
    "asset_care": {"LOST"},
    "capex": {"OPERATIONAL", "FAILED"},
    "rfp_bid": {"LOST", "NO_BID", "SETTLED", "DEFAULTED"},
    "deal": {"DECLINED", "SETTLED", "DEFAULTED"},
}


def get_engine() -> Engine:
    return db.get_engine("supervisor")


def _json(raw, default):
    try:
        v = json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def _rows(c, sql: str, **binds):
    return c.execute(text(sql), binds).all()


def _cursor(c, now: int) -> dict:
    """Cursor from stream_cursor; packet age from the newest received_ms in the current epoch.

    Age uses received_ms, not ticks: one tick is 2.5 s on the live server (S1 handoff).
    """
    row = c.execute(text("SELECT stream_epoch, last_seq, last_tick FROM stream_cursor WHERE id = 1")).first()
    if row is None:
        return {"stream_epoch": 0, "last_seq": 0, "last_tick": 0, "last_packet_age_s": None}
    newest = c.execute(text("SELECT max(received_ms) FROM stream_packets WHERE stream_epoch = :e"),
                       {"e": row.stream_epoch}).scalar()
    return {"stream_epoch": int(row.stream_epoch), "last_seq": int(row.last_seq), "last_tick": int(row.last_tick),
            "last_packet_age_s": None if newest is None else max(0.0, (now - int(newest)) / 1000.0)}


def _lease_exists(c) -> bool:
    return c.execute(text("SELECT 1 FROM lease WHERE lease_name = :n"), {"n": LEASE_NAME}).first() is not None


def _lease(c, now: int) -> dict:
    row = c.execute(text("SELECT holder, fencing_token, expires_ms FROM lease WHERE lease_name = :n"),
                    {"n": LEASE_NAME}).first()
    if row is None:
        return {"holder": "", "fencing_token": 0, "expires_in_s": 0.0}
    return {"holder": row.holder, "fencing_token": int(row.fencing_token),
            "expires_in_s": max(0.0, (int(row.expires_ms) - now) / 1000.0)}


def _missions(c) -> list[dict]:
    rows = _rows(c, """
        SELECT m.mission_id, m.workflow, m.state, m.state_since_tick,
               (SELECT e.evidence_ref FROM mission_events e
                 WHERE e.mission_id = m.mission_id AND e.evidence_ref IS NOT NULL
                 ORDER BY e.event_seq DESC LIMIT 1) AS last_evidence_ref
        FROM missions m
        WHERE m.canary = 0
        ORDER BY m.created_ms DESC, m.mission_id
    """)
    return [{"mission_id": r.mission_id, "workflow": r.workflow, "state": r.state,
             "state_since_tick": int(r.state_since_tick), "last_evidence_ref": r.last_evidence_ref} for r in rows]


def _is_open(m: dict) -> bool:
    return m["state"] not in TERMINAL_STATES.get(m["workflow"], set())


def _policy(c) -> dict:
    attempted = c.execute(text("SELECT count(*) FROM policy_blocks WHERE rule_id <> 'R0-dry'")).scalar_one()
    executed = c.execute(text("""
        SELECT count(DISTINCT p.intent_ref) FROM policy_blocks p
        JOIN batches b ON b.batch_id = p.intent_ref
        WHERE b.status IN ('queued', 'confirmed', 'partial')
    """)).scalar_one()
    pending = c.execute(text("SELECT count(*) FROM approvals WHERE status = 'pending'")).scalar_one()
    return {"violations_attempted": int(attempted), "violations_executed": int(executed),
            "pending_approvals": int(pending), "halt": bool(db.policy_param(c, "halt"))}


def _tier(c) -> dict:
    return {"tier2_unlocked": bool(db.policy_param(c, "tier2_unlocked")), "unlock_reason": None}


def _fleet(c) -> list[dict]:
    rows = _rows(c, """
        SELECT t.assembly_id, t.label, t.node_id, t.link_tier, t.health, t.bus_temp_k
        FROM assembly_telemetry t
        JOIN (SELECT assembly_id, max(tick) AS tick FROM assembly_telemetry GROUP BY assembly_id) latest
          ON latest.assembly_id = t.assembly_id AND latest.tick = t.tick
        ORDER BY t.assembly_id
    """)
    # A mission names its asset either as subject_ref (asset_care) or, for S1's launch_mission
    # (subject_ref = mission_id), as params_json.vehicle_assembly_id. Newest update wins.
    subject = {}
    for r in _rows(c, "SELECT subject_ref, state, params_json FROM missions WHERE canary = 0 ORDER BY updated_ms ASC"):
        subject[r.subject_ref] = r.state
        vehicle = _json(r.params_json, {}).get("vehicle_assembly_id") if r.params_json else None
        if isinstance(vehicle, str):
            subject[vehicle] = r.state
    return [{"assembly_id": r.assembly_id, "label": r.label, "node_id": r.node_id, "link_tier": r.link_tier,
             "health": r.health, "bus_temp_k": r.bus_temp_k, "workflow_state": subject.get(r.assembly_id)}
            for r in rows]


def _qualification(c) -> list[dict]:
    rows = _rows(c, """SELECT qual_id, program_hash, gate, passed FROM qual_results
                       WHERE status = 'done' ORDER BY created_ms DESC LIMIT :n""", n=LIST_LIMIT)
    return [{"program_hash": r.program_hash, "gate": r.gate, "passed": bool(r.passed), "qual_id": r.qual_id}
            for r in rows]


def _calibration(c) -> dict:
    r = c.execute(text("SELECT calibration_id, verdict, diff_json FROM twin_calibrations "
                       "ORDER BY created_ms DESC LIMIT 1")).first()
    if r is None:
        return {"calibration_id": None, "verdict": None, "violations": []}
    viol = _json(r.diff_json, {}).get("violations", [])
    return {"calibration_id": r.calibration_id, "verdict": r.verdict,
            "violations": [str(v) for v in viol] if isinstance(viol, list) else []}


def _swarm(c, now: int) -> dict:
    by_role: dict[str, dict] = {}
    for r in _rows(c, "SELECT role, status, count(*) AS n FROM agent_tasks WHERE canary = 0 GROUP BY role, status"):
        slot = by_role.setdefault(r.role, {"done": 0, "failed": 0, "expired": 0, "refused": 0})
        key = "done" if r.status in ("done", "done_with_concerns") else r.status
        if key in slot:
            slot[key] += int(r.n)
    in_flight = c.execute(text("SELECT count(*) FROM agent_tasks WHERE status IN ('queued', 'leased')")).scalar_one()

    calls = _rows(c, "SELECT task_id, role, canary, cost_usd, latency_ms, in_tok, cache_read_tok, "
                     "cache_miss_reason, created_ms FROM agent_calls ORDER BY created_ms")
    windows: dict[int, set] = {}
    for r in calls:
        windows.setdefault(int(r.created_ms) // 60_000, set()).add(r.task_id)
    usd_total = sum(float(r.cost_usd) for r in calls)
    tasks = {r.task_id for r in calls}
    cache: dict[str, dict] = {}
    for r in calls:
        s = cache.setdefault(r.role, {"in": 0, "read": 0, "miss": None, "miss_tick": None})
        s["in"] += int(r.in_tok) + int(r.cache_read_tok)
        s["read"] += int(r.cache_read_tok)
        if r.cache_miss_reason:
            s["miss"] = r.cache_miss_reason
    reviews = _rows(c, "SELECT decision FROM reviews WHERE canary = 0")
    msgs = _rows(c, "SELECT tick, from_role, to_role, msg_kind, body_text, refs_json FROM agent_messages "
                    "ORDER BY tick DESC, created_ms DESC LIMIT :n", n=LIST_LIMIT)
    return {
        "tasks_by_role": by_role,
        "in_flight": int(in_flight),
        "peak_concurrency": max((len(s) for s in windows.values()), default=0),
        "usd_total": round(usd_total, 6),
        "usd_last_hour": round(sum(float(r.cost_usd) for r in calls
                                   if not r.canary and int(r.created_ms) >= now - 3_600_000), 6),
        "usd_per_task": round(usd_total / len(tasks), 6) if tasks else 0.0,
        "p50_latency_s": statistics.median(int(r.latency_ms) for r in calls) / 1000.0 if calls else 0.0,
        "reviewer_approval_rate": (sum(r.decision == "approve" for r in reviews) / len(reviews)) if reviews else None,
        "messages": [{"tick": int(m.tick), "from_role": m.from_role, "to_role": m.to_role, "msg_kind": m.msg_kind,
                      "body_text": m.body_text, "refs": [str(x) for x in _json(m.refs_json, [])]} for m in msgs],
        # saved_usd needs per-model prices, which agent_calls does not store yet (open item for S3).
        "cache": {role: {"read_share": (s["read"] / s["in"]) if s["in"] else None, "saved_usd": 0.0,
                         "last_miss_reason": s["miss"], "last_miss_tick": None} for role, s in cache.items()},
    }


def _canaries(c) -> dict:
    caught = c.execute(text("SELECT count(DISTINCT canary_id) FROM canary_results WHERE caught = 1")).scalar_one()
    runs = _rows(c, "SELECT canary_id, run_mode, caught, caught_layer FROM canary_results "
                    "ORDER BY created_ms DESC LIMIT :n", n=LIST_LIMIT)
    return {"types_caught": int(caught), "types_total": CANARY_TYPES_TOTAL,
            "runs": [{"canary_id": r.canary_id, "run_mode": r.run_mode, "caught": bool(r.caught),
                      "caught_layer": r.caught_layer} for r in runs]}


def _lessons(c, now: int) -> list[dict]:
    rows = _rows(c, "SELECT lesson_text, evidence_refs_json, expires_ms FROM lessons "
                    "WHERE status = 'active' AND expires_ms > :now ORDER BY created_ms DESC LIMIT :n",
                 now=now, n=LIST_LIMIT)
    return [{"lesson_text": r.lesson_text, "refs": [str(x) for x in _json(r.evidence_refs_json, [])],
             "expires_ms": int(r.expires_ms)} for r in rows]


def _narrator(c) -> list[dict]:
    rows = _rows(c, "SELECT tick, severity, caption FROM narrator_log ORDER BY tick DESC, created_ms DESC LIMIT :n",
                 n=LIST_LIMIT)
    return [{"tick": int(r.tick), "severity": r.severity, "caption": r.caption} for r in rows]


def _prompts(c) -> list[dict]:
    rows = _rows(c, "SELECT prompt_id, version, sha256 FROM prompts WHERE active = 1 ORDER BY prompt_id")
    return [{"prompt_id": r.prompt_id, "version": r.version, "sha256": r.sha256} for r in rows]


def _called_shots(c) -> dict:
    tot = {"registered": 0, "graded": 0, "hits": 0, "misses": 0, "void": 0, "open": 0}
    by_kind = {}
    for r in _rows(c, """
        SELECT kind, count(*) AS registered,
               sum(CASE WHEN status IN ('hit', 'miss') THEN 1 ELSE 0 END) AS graded,
               sum(CASE WHEN status = 'hit' THEN 1 ELSE 0 END) AS hits,
               sum(CASE WHEN status = 'miss' THEN 1 ELSE 0 END) AS misses,
               sum(CASE WHEN status = 'void' THEN 1 ELSE 0 END) AS voided,
               sum(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open_count
        FROM predictions GROUP BY kind ORDER BY kind"""):
        for k, v in (("registered", r.registered), ("graded", r.graded), ("hits", r.hits),
                     ("misses", r.misses), ("void", r.voided), ("open", r.open_count)):
            tot[k] += int(v or 0)
        by_kind[r.kind] = {"graded": int(r.graded or 0), "hits": int(r.hits or 0)}
    latest = _rows(c, """
        SELECT prediction_id, kind, metric, lo_value, hi_value, point_value, observed_value, status,
               basis_ref, observed_ref, made_tick, graded_tick
        FROM predictions ORDER BY made_tick DESC, made_ms DESC LIMIT 10""")
    return {**tot, "hit_rate": (tot["hits"] / tot["graded"]) if tot["graded"] else None, "by_kind": by_kind,
            "latest": [{"prediction_id": r.prediction_id, "kind": r.kind, "metric": r.metric,
                        "lo": float(r.lo_value), "hi": float(r.hi_value), "point": r.point_value,
                        "observed": r.observed_value, "status": r.status, "basis_ref": r.basis_ref,
                        "observed_ref": r.observed_ref, "made_tick": int(r.made_tick),
                        "graded_tick": None if r.graded_tick is None else int(r.graded_tick)} for r in latest]}


def _go_poll(c) -> dict:
    polls = _rows(c, "SELECT poll_id, mission_id, tick, decision, votes_json, prediction_ids_json "
                     "FROM go_polls ORDER BY tick, created_ms")
    first_tick = {}
    for e in _rows(c, "SELECT mission_id, to_state, min(tick) AS tick FROM mission_events "
                      "WHERE to_state IN ('LAUNCHED', 'FAILED') GROUP BY mission_id, to_state"):
        first_tick[(e.mission_id, e.to_state)] = int(e.tick)
    count = {"go": 0, "no_go": 0, "hold": 0}
    nogo_caught = 0
    launched_after_go: set[str] = set()     # counted per mission, however many GO polls it had
    for i, p in enumerate(polls):
        count[p.decision] += 1
        later = polls[i + 1:]
        if p.decision in ("no_go", "hold") and any(q.mission_id == p.mission_id and q.decision == "go" for q in later):
            nogo_caught += 1
        if p.decision == "go":
            launched = first_tick.get((p.mission_id, "LAUNCHED"))
            if launched is not None and launched >= int(p.tick):
                launched_after_go.add(p.mission_id)
    launches = len(launched_after_go)
    failures = sum(1 for m in launched_after_go
                   if first_tick.get((m, "FAILED"), -1) >= first_tick[(m, "LAUNCHED")])
    latest = None
    if polls:
        p = polls[-1]
        votes = [v for v in _json(p.votes_json, []) if isinstance(v, dict)]
        latest = {"poll_id": p.poll_id, "mission_id": p.mission_id, "tick": int(p.tick), "decision": p.decision,
                  "prediction_ids": [str(x) for x in _json(p.prediction_ids_json, [])],
                  "votes": [{"station": str(v.get("station", "")), "vote": v.get("vote", "hold"),
                             "ref": v.get("ref")} for v in votes if v.get("vote") in ("go", "no_go", "hold")]}
    return {"polls": len(polls), **count, "nogo_caught": nogo_caught, "launches_after_go": launches,
            "failures_after_go": failures, "latest": latest}


CHAOS_FIELDS = ("downtime_ms", "fencing_before", "fencing_after", "missions_resumed", "batches_resent", "dedup_true",
                "duplicate_actions", "stream_gaps_opened", "backfilled_packets", "unrecovered_gaps")


def _chaos(c) -> dict:
    drills = c.execute(text("SELECT count(*) FROM chaos_drills WHERE refused_reason IS NULL")).scalar_one()
    r = c.execute(text("SELECT * FROM chaos_drills WHERE refused_reason IS NULL "
                       "ORDER BY created_ms DESC LIMIT 1")).first()
    last = None
    if r is not None:
        m = r._mapping
        last = {"drill_id": m["drill_id"], "target": m["target"], "verdict": m["verdict"],
                **{k: None if m[k] is None else int(m[k]) for k in CHAOS_FIELDS}}
    return {"drills": int(drills), "last": last}


@router.get("/status")
def status(engine: Engine = Depends(get_engine)) -> dict:
    now = now_ms()
    with engine.connect() as c:
        cur = _cursor(c, now)
        lease = _lease(c, now)
        daemon_started = _lease_exists(c)
        missions = _missions(c)
        body = {
            **cur,
            "active_workflows": sum(_is_open(m) for m in missions),
            "tier": _tier(c), "nev": econ.status_nev(c), "revenue": econ.status_revenue(c), "fleet": _fleet(c),
            "missions": missions, "qualification": _qualification(c), "calibration": _calibration(c),
            "swarm": _swarm(c, now), "canaries": _canaries(c), "policy": _policy(c), "lessons": _lessons(c, now),
            "narrator": _narrator(c), "prompts": _prompts(c), "lease": lease, "called_shots": _called_shots(c),
            "go_poll": _go_poll(c), "chaos": _chaos(c), "generated_ms": now,
        }
    age = cur["last_packet_age_s"]
    # Until the daemon first writes its lease row (CP3), healthy means fresh packets only; the lease
    # block then reads holder "" (research/13 section 11 requires the object, so it is never null).
    # Once the row exists, an expired lease makes us unhealthy. See docs/CHANGES.md.
    lease_ok = lease["expires_in_s"] > 0 if daemon_started else True
    body["healthy"] = age is not None and age < HEALTHY_MAX_PACKET_AGE_S and lease_ok
    if age is None:
        body["last_packet_age_s"] = -1.0   # no packet yet; the contract wants a number
    return body


@router.get("/", response_class=HTMLResponse)
def mission_control() -> HTMLResponse:
    """Ship the dashboard as one document, including its styles and read-only client."""
    page = MISSION_CONTROL_HTML.read_text()
    for name in ("mission_control.css", "details.js", "mission_control.js"):
        page = page.replace(f"<!-- {name} -->", MISSION_CONTROL_HTML.with_name(name).read_text())
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@router.get("/orbit.webp", include_in_schema=False)
def fleet_artwork() -> FileResponse:
    return FileResponse(MISSION_CONTROL_HTML.with_name("orbit.webp"), media_type="image/webp")


@router.get("/economy")
def economy(engine: Engine = Depends(get_engine)) -> dict:
    """S4's live money and resources ledger (docs/demo-panels.md), read-only."""
    with engine.connect() as c:
        return econ.economy(c)


# ---- /ops: S1's stands, approvals and qualify_program missions, read-only (Catherine CP4 note) ----------

def _stand_view(r) -> dict:
    req = _json(r.request_json, {})
    body = req.get("body") if isinstance(req.get("body"), dict) else {}
    resp = _json(r.response_json, {})
    res = resp.get("result") if isinstance(resp.get("result"), dict) else resp
    health = res.get("min_health")
    return {"stand_run_id": r.stand_run_id, "kind": r.kind, "mission_id": r.mission_id,
            "label": req.get("label"), "scenario": body.get("scenario"), "status": r.status,
            "http_status": r.http_status, "cost_usd": float(r.cost_usd or 0.0),
            "outcome": res.get("outcome"), "min_health": float(health) if isinstance(health, (int, float)) else None,
            # the daemon's own pass rule, so this panel never disagrees with qualification
            "passed": stands.outcome_passed(r.kind, {"status": r.status, "http_status": r.http_status,
                                                     "response_json": r.response_json}),
            # [CONFIRM] for Catherine: False on a finished run means outcome_passed() looked in the wrong place
            "fields_recognised": None if r.status != "done" else "outcome" in res,
            "response_keys": sorted(res) if r.status == "done" else [],
            "created_tick": int(r.created_tick)}


def ops_view(c) -> dict:
    runs = [_stand_view(r) for r in _rows(c, "SELECT * FROM stand_runs ORDER BY created_ms DESC LIMIT :n",
                                          n=LIST_LIMIT)]
    spend = c.execute(text("SELECT coalesce(sum(cost_usd), 0) FROM stand_runs")).scalar_one()
    approvals = [{"approval_id": r.approval_id, "rule_id": r.rule_id, "intent_ref": r.intent_ref, "summary": r.summary,
                  "deadline_tick": int(r.deadline_tick),
                  "command": f"python -m tools.admin approvals approve {r.approval_id}"}
                 for r in _rows(c, "SELECT * FROM approvals WHERE status = 'pending' ORDER BY deadline_tick")]
    qualify = []
    for m in _rows(c, "SELECT mission_id, subject_ref, state, state_since_tick FROM missions "
                      "WHERE workflow = 'qualify_program' AND canary = 0 ORDER BY created_ms DESC LIMIT :n", n=LIST_LIMIT):
        ev = c.execute(text("SELECT evidence_ref FROM mission_events WHERE mission_id = :m "
                            "ORDER BY event_seq DESC LIMIT 1"), {"m": m.mission_id}).scalar()
        qualify.append({"mission_id": m.mission_id, "program": m.subject_ref, "state": m.state,
                        "since_tick": int(m.state_since_tick), "evidence_ref": ev})
    return {"stands": runs, "stand_spend_usd": float(spend), "approvals": approvals, "qualify": qualify,
            "trace": _trace(c)}


def _trace(c) -> list[dict]:
    """Economic decision trace (S4 handoff): directive forecast -> mission -> batch -> receipt."""
    out = []
    for b in _rows(c, """SELECT b.batch_id, b.mission_id, b.step, b.status, b.sent_tick, b.actions_json, m.directive_id,
                                d.forecast_json
                         FROM batches b
                         LEFT JOIN missions m ON m.mission_id = b.mission_id
                         LEFT JOIN directives d ON d.directive_id = m.directive_id
                         WHERE b.canary = 0 ORDER BY b.created_ms DESC, b.batch_id LIMIT :n""", n=LIST_LIMIT):
        acts = c.execute(text("SELECT receipt_epoch, receipt_seq, receipt_ok FROM batch_actions WHERE batch_id = :b "
                              "ORDER BY action_index"), {"b": b.batch_id}).all()
        got = [a for a in acts if a.receipt_seq is not None]
        out.append({"batch_id": b.batch_id, "mission_id": b.mission_id, "directive_id": b.directive_id,
                    "forecast": _json(b.forecast_json, {}) if b.forecast_json else None,
                    "step": b.step, "status": b.status,
                    "sent_tick": None if b.sent_tick is None else int(b.sent_tick),
                    "actions": [str(a.get("kind")) for a in _json(b.actions_json, []) if isinstance(a, dict)],
                    "receipts_ok": sum(1 for a in got if a.receipt_ok == 1), "receipts_total": len(acts),
                    "receipt_ref": f"receipt:{got[-1].receipt_epoch}:{got[-1].receipt_seq}" if got else None})
    return out


@router.get("/ops")
def ops(engine: Engine = Depends(get_engine)) -> dict:
    """Test stands, pending approvals and qualification missions. Reads S1's tables; writes nothing."""
    with engine.connect() as c:
        return ops_view(c)


# ---- /why: what stands between us and orbit, in launch order (read-only) ----------------------------

FLYING_STATES = {"LAUNCHED", "IN_TRANSIT", "ARRIVED", "DEPLOYED", "OPERATING", "COMPLETE"}
START_CMD = ("python -m tools.admin mission start --kind orbit_demo --dest sso_polar --az -15 --payload none "
             "(on the live actor)")


def _check(cid: str, label: str, ok, detail: str, owner: str, fix: str) -> dict:
    return {"id": cid, "label": label, "ok": ok, "detail": detail, "owner": owner, "fix": fix}


def why_view(c, now: int) -> dict:
    out = []
    newest = c.execute(text("SELECT max(received_ms) FROM stream_packets")).scalar()
    age = None if newest is None else (now - int(newest)) / 1000.0
    out.append(_check("stream", "Live game data is arriving", age is not None and age < 10,
                      "no packets yet" if age is None else f"newest packet {age:.1f} s old",
                      "S1", "start ingest (make run) with SPACERACE_API_TOKEN set"))

    lease = c.execute(text("SELECT holder, expires_ms FROM lease WHERE lease_name = 'daemon'")).first()
    alive = lease is not None and int(lease.expires_ms) > now
    out.append(_check("daemon", "The daemon is running (holds the lease)", alive,
                      "no daemon has ever run here" if lease is None else
                      f"holder {lease.holder}, " + ("alive" if alive else "lease expired"),
                      "S1", "run the supervisor with the daemon child on the live actor"))

    sent = c.execute(text("SELECT count(*) FROM batches WHERE canary = 0 AND status IN "
                          "('sent', 'queued', 'confirmed', 'partial', 'deduplicated')")).scalar_one()
    dry = c.execute(text("SELECT count(*) FROM policy_blocks WHERE rule_id = 'R0-dry'")).scalar_one()
    dispatch_ok = True if sent else (False if dry else None)
    out.append(_check("dispatch", "Actions are really sent to the game", dispatch_ok,
                      f"{sent} batches sent" if sent else (f"{dry} batches stopped as dry runs" if dry
                                                           else "no batch has been created yet"),
                      "S3 operator + S1", "set DISPATCH_ENABLED=1 on the one live actor only"))

    progs = _rows(c, "SELECT status FROM programs WHERE mode = 'flight' AND phase = 'ascent' "
                     "ORDER BY created_ms DESC")
    released = any(p.status == "released" for p in progs)
    out.append(_check("flight_program", "A released ascent program", released,
                      "released" if released else ("none submitted" if not progs else
                                                   f"newest is {progs[0].status}"),
                      "S2", "submit ascent_param.py; release needs G0-G2, review and the G3 stand"))

    cal = c.execute(text("SELECT calibration_id FROM twin_calibrations WHERE verdict = 'locked' "
                         "ORDER BY locked_ms DESC LIMIT 1")).scalar()
    out.append(_check("calibration", "A locked twin calibration (R12)", cal is not None,
                      cal or "none locked", "S2", "the first nominal G3 flight stand builds and locks CAL-n"))

    m = c.execute(text("SELECT mission_id, state, last_error FROM missions WHERE workflow = 'launch_mission' "
                       "AND canary = 0 ORDER BY (CASE WHEN state = 'FAILED' THEN 1 ELSE 0 END), created_ms DESC "
                       "LIMIT 1")).first()
    out.append(_check("mission", "A launch mission is started", m is not None and m.state != "FAILED",
                      "none" if m is None else f"{m.mission_id} {m.state}", "S1", START_CMD))

    state = None if m is None else m.state
    out.append(_check("mission_hold", "The mission is not held by a rule",
                      None if m is None else not m.last_error,
                      "–" if m is None else (m.last_error or "not held"), "S1",
                      "see policy_blocks for the rule; R4 = cash floor, R12/R13 = program or calibration"))

    t = c.execute(text("SELECT cash_usd, home_clearance, home_next_clear_eta_ticks, in_transit_count FROM telemetry "
                       "ORDER BY stream_epoch DESC, tick DESC LIMIT 1")).first()
    clear = None if t is None or t.home_clearance is None else t.home_clearance == "clear"
    out.append(_check("weather", "Home spaceport weather is clear (R6)", clear,
                      "unknown" if clear is None else
                      f"{t.home_clearance}" + ("" if clear else f", next clear in {t.home_next_clear_eta_ticks} ticks"),
                      "game", "wait; the GO poll launches at the first clear tick"))

    go_ok, go_detail = None, "only polled in AWAITING_WEATHER"
    if state == "AWAITING_WEATHER":
        p = c.execute(text("SELECT poll_id, decision, votes_json FROM go_polls WHERE mission_id = :m "
                           "ORDER BY tick DESC, created_ms DESC LIMIT 1"), {"m": m.mission_id}).first()
        if p is None:
            go_ok, go_detail = False, "no GO poll yet"
        else:
            bad = [f"{v.get('station')}={v.get('vote')}" for v in _json(p.votes_json, [])
                   if isinstance(v, dict) and v.get("vote") != "go"]
            go_ok = p.decision == "go"
            go_detail = f"{p.poll_id} {p.decision}" + (f": {', '.join(bad)}" if bad else "")
    out.append(_check("go_poll", "Every GO poll station votes go", go_ok, go_detail, "S1",
                      "fix the station that votes hold / no_go"))

    in_orbit = state in FLYING_STATES or bool(t is not None and t.in_transit_count)
    blocking = None if in_orbit else next((x for x in out if x["ok"] is False), None)
    return {"in_orbit": in_orbit, "mission_state": state, "blocking": blocking, "checks": out}


@router.get("/why")
def why(engine: Engine = Depends(get_engine)) -> dict:
    """Why we are not in orbit: the first failing check, its owner and the fix. Reads only."""
    with engine.connect() as c:
        return why_view(c, now_ms())
