"""S1 daemon admin route and CLI (research/10 section 2.1 step 3). The CLI is driven through the
FastAPI TestClient, so nothing listens on a port and nothing reaches the sim."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from ground_segment.common import db
from ground_segment.daemon import admin
from tools import admin as cli


@pytest.fixture
def engine():
    eng = db.make_engine("sqlite://")
    db.bootstrap(eng)
    with eng.begin() as c:
        db.advance_cursor(c, 6, 500, 470)
        c.execute(text("INSERT INTO approvals (approval_id, rule_id, intent_ref, summary, requested_tick, deadline_tick, "
                       "status) VALUES ('A-1', 'R3', 'calibration:CAL-1', 'lock CAL-1', 400, 1300, 'pending')"))
    yield eng
    eng.dispose()


@pytest.fixture
def client(engine):
    return TestClient(admin.make_app(engine))


def run_cli(client, capsys, *argv):
    code = cli.main(list(argv), client=client)
    return code, json.loads(capsys.readouterr().out)


def q(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).fetchall()


def test_approvals_list_and_approve(client, engine, capsys):
    code, out = run_cli(client, capsys, "approvals", "list")
    assert code == 0 and [a["approval_id"] for a in out["approvals"]] == ["A-1"]
    code, out = run_cli(client, capsys, "approvals", "approve", "A-1")
    assert code == 0 and out == {"approval_id": "A-1", "status": "approved"}
    assert q(engine, "SELECT status, decided_by FROM approvals") == [("approved", "human")]
    code, out = run_cli(client, capsys, "approvals", "deny", "A-1")     # already decided
    assert code == 1 and "already approved" in out["detail"]
    code, out = run_cli(client, capsys, "approvals", "list")
    assert out["approvals"] == []
    code, out = run_cli(client, capsys, "approvals", "list", "--all")
    assert len(out["approvals"]) == 1


def test_halt_and_policy_set_range_checked(client, engine, capsys):
    assert run_cli(client, capsys, "halt", "on")[0] == 0
    assert q(engine, "SELECT param_value, set_by FROM policy_params WHERE param_name = 'halt'") == [(1.0, "human")]
    assert run_cli(client, capsys, "halt", "off")[0] == 0
    code, out = run_cli(client, capsys, "policy", "set", "reserve_floor_usd", "100000")
    assert code == 1 and "must be in [400000.0, 2000000.0]" in out["detail"]
    assert run_cli(client, capsys, "policy", "set", "reserve_floor_usd", "800000")[0] == 0
    assert q(engine, "SELECT param_value FROM policy_params WHERE param_name = 'reserve_floor_usd'") == [(800000.0,)]
    code, out = run_cli(client, capsys, "policy", "set", "no_such_param", "1")
    assert code == 1 and "unknown policy param" in out["detail"]


def test_mission_start_counts_up_and_records_params(client, engine, capsys):
    code, out = run_cli(client, capsys, "mission", "start", "--kind", "orbit_demo", "--dest", "leo_polar",
                        "--az", "10", "--spaceport", "earth_esrange")
    assert code == 0 and out["mission_id"] == "LM-H-1-0"
    code, out = run_cli(client, capsys, "mission", "start", "--kind", "orbit_demo", "--dest", "leo_polar", "--az", "10")
    assert out["mission_id"] == "LM-H-2-0"
    row = q(engine, "SELECT workflow, state, state_since_tick, params_json FROM missions WHERE mission_id = 'LM-H-1-0'")[0]
    assert row[:3] == ("launch_mission", "PLANNED", 470)
    params = json.loads(row[3])
    assert params["destination_node"] == "leo_polar" and params["launch_azimuth_deg"] == 10.0
    assert params["payload_kind"] == "none" and params["max_spend_usd"] == 1500000.0


def test_mission_start_kit_needs_blueprint_and_label(client, capsys, monkeypatch):
    monkeypatch.delenv("COMPANY_NAME", raising=False)
    code, out = run_cli(client, capsys, "mission", "start", "--kind", "compute_sat", "--dest", "leo_polar",
                        "--az", "10", "--payload", "compute_kit")
    assert code == 1 and "--kit-blueprint" in out["detail"]
    code, out = run_cli(client, capsys, "mission", "start", "--kind", "compute_sat", "--dest", "leo_polar",
                        "--az", "10", "--payload", "compute_kit", "--kit-blueprint", "bp-9")
    assert code == 1 and "--kit-label" in out["detail"]
    monkeypatch.setenv("COMPANY_NAME", "RocketX")
    code, out = run_cli(client, capsys, "mission", "start", "--kind", "compute_sat", "--dest", "leo_polar",
                        "--az", "10", "--payload", "compute_kit", "--kit-blueprint", "bp-9")
    assert code == 0 and out["params"]["kit_label"] == "RocketX-Compute-01"


def test_drop_kit(client, engine, capsys):
    _, kit = run_cli(client, capsys, "mission", "start", "--kind", "compute_sat", "--dest", "leo_polar", "--az", "10",
                     "--payload", "compute_kit", "--kit-blueprint", "bp-9", "--kit-label", "RocketX-Compute-01")
    _, plain = run_cli(client, capsys, "mission", "start", "--kind", "orbit_demo", "--dest", "leo_polar", "--az", "10")
    code, out = run_cli(client, capsys, "mission", "drop-kit", kit["mission_id"])
    assert code == 0 and out["new"] is True
    code, out = run_cli(client, capsys, "mission", "drop-kit", kit["mission_id"])
    assert code == 0 and out["new"] is False                                  # idempotent
    assert q(engine, "SELECT mission_id, signal_name, consumed FROM wf_signals") == [(kit["mission_id"], "drop_kit", 0)]
    code, out = run_cli(client, capsys, "mission", "drop-kit", plain["mission_id"])
    assert code == 1 and "carries no kit" in out["detail"]
    with engine.begin() as c:
        c.execute(text("UPDATE missions SET state = 'UPLOADED' WHERE mission_id = :m"), {"m": kit["mission_id"]})
    code, out = run_cli(client, capsys, "mission", "drop-kit", kit["mission_id"])
    assert code == 1 and "before UPLOADED" in out["detail"]
    code, out = run_cli(client, capsys, "mission", "drop-kit", "LM-H-99-0")
    assert code == 1 and "not found" in out["detail"]


def test_admin_listen_must_be_localhost(engine):
    from ground_segment.daemon.loop import serve_admin
    with pytest.raises(RuntimeError):
        serve_admin(engine, "0.0.0.0:8081")
