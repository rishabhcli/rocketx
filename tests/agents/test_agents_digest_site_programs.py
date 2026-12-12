"""Strategist digest D-S4b: released or qualifying site programs (the kit's autonomy), next to D-S4's flight ones."""
from sqlalchemy import text

from agents_fixtures import T0_MS, add_telemetry, make_engine, release_prompt, set_tick, tasks
from ground_segment.agents import digest
from ground_segment.agents.spawner import Spawner


def _digest(tmp_path, programs):
    eng = make_engine(tmp_path)
    with eng.begin() as c:
        release_prompt(c, "strategist.directive", system_text="ROLE CARD + CONSTITUTION v1")
        set_tick(c, 812)
        add_telemetry(c, 812, cash=1_000_000.0)
        for h, mode, status, env, ms in programs:
            c.execute(text("""INSERT INTO programs (program_hash, mode, phase, name, source_text, params_json,
                              envelope_json, status, created_ms) VALUES (:h, :m, :p, :n, 's', '{}', :e, :s, :ms)"""),
                      {"h": h, "m": mode, "p": "site" if mode == "site" else "ascent", "n": h[-2:], "e": env,
                       "s": status, "ms": ms})
        Spawner().request(c, "strategist.directive", "strat:t9", {"task": "Go."}, tick=812)
        return digest.build(c, tasks(c)[0], tick=812, epoch=1, at_ms=T0_MS)


def _section(txt, header):
    return txt.split(header)[1].split("\n## ")[0]


def test_released_site_program_is_listed_for_the_strategist(tmp_path):
    env = '{"destination_node":"sso_polar","blueprint_id":"bp-38059"}'
    txt = _digest(tmp_path, [("sha256:v4", "site", "released", env, 5),
                             ("sha256:v3", "site", "rejected", env, 4),
                             ("sha256:aa", "flight", "released", '{"destination_node":"sso_polar"}', 3)])
    sec = _section(txt, "## site programs, released or qualifying (D-S4b)")
    assert "sha256:v4 released site v4 envelope " + env in sec
    assert "sha256:v3" not in sec and "sha256:aa" not in sec
    assert "sha256:v4" not in _section(txt, "## flight programs, released or qualifying (D-S4)")


def test_no_site_program_says_none(tmp_path):
    txt = _digest(tmp_path, [])
    assert _section(txt, "## site programs, released or qualifying (D-S4b)").strip() == "none"
