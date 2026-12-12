"""The operator can't send a kit into a lethal orbit by accident: live collision risk is checked first."""
import httpx

from tools import admin


def _sim(risk):
    return httpx.Client(base_url="http://sim.test", transport=httpx.MockTransport(lambda r: httpx.Response(
        200, json={"nodes": {"sso_polar": {"collision_risk_pct": risk, "orbital_debris_t": 1399.9},
                             "leo_freeflyer": {"collision_risk_pct": 25.2, "orbital_debris_t": 10.5}}})))


def _daemon(sent):
    def h(r):
        sent.append(r.url.path)
        return httpx.Response(200, json={"mission_id": "LM-H-2-0"})
    return httpx.Client(base_url="http://d.test", transport=httpx.MockTransport(h))


KIT = ["mission", "start", "--kind", "compute_sat", "--az", "-15", "--payload", "compute_kit",
       "--kit-blueprint", "bp-38059"]


def test_refuses_kit_into_lethal_orbit(capsys):
    sent = []
    assert admin.main(KIT + ["--dest", "sso_polar"], client=_daemon(sent), sim=_sim(100.0)) == 3
    assert sent == [] and "100.0%" in capsys.readouterr().err


def test_override_needs_a_reason_and_is_recorded(capsys):
    sent = []
    rc = admin.main(KIT + ["--dest", "sso_polar", "--accept-orbit-risk", "learning flight"],
                    client=_daemon(sent), sim=_sim(100.0))
    assert rc == 0 and sent == ["/admin/missions"] and "learning flight" in capsys.readouterr().err


def test_low_risk_orbit_passes(capsys):
    sent = []
    assert admin.main(KIT + ["--dest", "leo_freeflyer"], client=_daemon(sent), sim=_sim(100.0)) == 0
    assert sent == ["/admin/missions"]


def test_blind_launch_refused_when_risk_unreadable():
    bad = httpx.Client(base_url="http://sim.test", transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    sent = []
    assert admin.main(KIT + ["--dest", "leo_freeflyer"], client=_daemon(sent), sim=bad) == 3 and sent == []


def test_non_kit_commands_unaffected():
    sent = []
    assert admin.main(["mission", "start", "--kind", "orbit_demo", "--dest", "sso_polar", "--az", "-15"],
                      client=_daemon(sent), sim=_sim(100.0)) == 0
