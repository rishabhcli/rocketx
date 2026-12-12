"""Autonomy stand pass rule on the live response shape (SR-6, tick ~4100, AVemmos/S5 report).

The live POST /v1/company/test-stand/autonomy response has no `outcome` and no `min_health`; it returns
`survived` (bool), `final_health`, `vm_fault` and telemetry fields. The old shape keeps working.
"""
import json

import pytest

from ground_segment.daemon import stands
from ground_segment.twin import qualify

# Key set copied from the live SR-6 response (values chosen per case)
LIVE = {"brownout_ticks": 0, "execution_backend": "vm", "fee_charged_usd": 750.0, "final_battery_kwh": 41.0,
        "final_bus_temp_k": 318.0, "final_health": 0.96, "final_mem": {}, "max_bus_temp_k": 326.0,
        "min_bus_temp_k": 251.0, "ok": True, "overheat_ticks": 0, "remaining_cash_est_usd": 3.9e6,
        "scenario": "high_heat", "survived": True, "ticks_simulated": 72, "total_boiloff_t": 0.0,
        "total_mined_t": 0.0, "trace": [], "vm_fault": None}


def run(resp, http=200):
    return {"status": "done", "http_status": http, "response_json": json.dumps(resp)}


def g3(resp, http=200):
    sr = {"kind": "autonomy", "mission_id": "QP-5", "http_status": http, "response_json": json.dumps(resp),
          "request_json": json.dumps({"label": "high_heat", "body": {"scenario": "high_heat"}})}
    mode, passed, scenario, metrics = qualify._stand_g3(sr)
    return passed, metrics


CASES = [
    (LIVE, True),
    ({**LIVE, "survived": False}, False),
    ({**LIVE, "final_health": 0.85}, False),
    ({**LIVE, "vm_fault": "line 12: ops budget exceeded"}, False),
    ({**LIVE, "final_health": None}, False),
    ({"result": LIVE}, True),                                        # wrapped like other endpoints
    ({"outcome": "survived", "min_health": 0.97}, True),             # old shape still accepted
    ({"outcome": "survived", "min_health": 0.85}, False),
]


@pytest.mark.parametrize("resp,expected", CASES)
def test_daemon_rule_reads_live_fields(resp, expected):
    assert stands.outcome_passed("autonomy", run(resp)) is expected


@pytest.mark.parametrize("resp,expected", CASES)
def test_pipeline_g3_rule_matches_the_daemon(resp, expected):
    passed, metrics = g3(resp)
    assert passed is expected


def test_pipeline_g3_metrics_keep_the_live_evidence():
    _, metrics = g3({**LIVE, "overheat_ticks": 3})
    for k in ("survived", "final_health", "vm_fault", "overheat_ticks", "max_bus_temp_k"):
        assert k in metrics


def test_http_400_never_passes():
    assert stands.outcome_passed("autonomy", run(LIVE, http=400)) is False
    assert g3(LIVE, http=400)[0] is False
