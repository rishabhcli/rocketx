"""Autonomy levels: how far the swarm may decide without a human.

policy_params.autonomy_level (human-set only, never by a directive):

  0 MANUAL     Today's contract. Every R3 intent waits for a human; no answer = deny.
  1 BOUNDED    Agents decide R3 intents that pass machine-checked bounds plus the
               Reviewer. Outside the bounds: deny. Humans are notified, not waited on.
  2 HANDS_OFF  Level 1, plus: Tier 2 unlocks itself when the gate holds, the desk
               resumes after a drawdown cool-off, Strategist escalations auto-decline.

Some intents are never automatic at any level (NEVER_AUTO): they are irreversible,
security-sensitive, or could be driven by another team's text.

The daemon calls decide() where it would raise an `approvals` row. An automatic
answer is still written as an approvals row with decided_by = "auto:L<level>:<rule>",
so every hands-off decision is in the trace.

Lives in the desk (S4) until the team agrees the proposal; the daemon's policy
engine (S1, Catherine) would then import it for R3 and the Tier 2 gate.
Proposed contract change: docs/proposals/R3-autonomy.md (needs team agreement).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class Level(IntEnum):
    MANUAL = 0
    BOUNDED = 1
    HANDS_OFF = 2


# Irreversible, security-sensitive or counterparty-text-driven: a human, at every level.
NEVER_AUTO = frozenset({
    "transfer_non_allowlisted",   # transfer_cargo / transfer_power / transfer_propellant to an unlisted company
    "set_trusted_peers",
    "scrap_asset",
    "deorbit_asset",
    "sell_starter_vehicle",
    "dm_driven_action",           # anything whose trigger is another team's message text
    "calibration_out_of_tolerance",
})

# Bounds (USD / ticks). Changing them is a contract change, like any R3 threshold.
CONTRACT_AUTO_MAX_USD = 250_000.0
CREDIT_AUTO_MAX_USD = 1_000_000.0
CREDIT_MAX_PAYBACK_TICKS = 600
TIER2_HOLD_TICKS = 60            # gate conditions 1-4 must hold this long
DESK_COOLOFF_TICKS = 300
DESK_MAX_AUTO_RESUMES = 1        # a second drawdown waits for a human


@dataclass(frozen=True)
class Decision:
    outcome: str          # "approve" | "deny" | "human"
    reason: str
    notify: bool = True   # tell a human either way (notification, not a wait)

    @property
    def decided_by(self) -> str | None:
        return None if self.outcome == "human" else f"auto:{self.reason.split(': ', 1)[0]}"


def _human(reason: str) -> Decision:
    return Decision("human", reason)


def decide(intent: str, facts: dict, level: int) -> Decision:
    """One R3-style intent -> approve / deny / wait for a human.

    `facts` are machine-checked values the daemon already has (never agent prose).
    Missing facts count as failing their check.
    """
    lv = Level(level)
    tag = f"L{int(lv)}:{intent}"
    if intent in NEVER_AUTO:
        return _human(f"{tag}: never automatic")
    if lv == Level.MANUAL:
        return _human(f"{tag}: autonomy_level 0")
    rule = _RULES.get(intent)
    if rule is None:
        return Decision("deny", f"{tag}: no automatic rule; denied by default")
    return rule(tag, facts, lv)


def _all(facts: dict, *keys: str) -> list[str]:
    return [k for k in keys if not facts.get(k)]


def _calibration_lock(tag, f, lv):
    if f.get("verdict") != "within_tolerance":
        return _human(f"{tag}: verdict {f.get('verdict')!r} needs a human")
    missing = _all(f, "replay_reproduced", "reviewer_approved")
    if missing:
        return Decision("deny", f"{tag}: missing {', '.join(missing)}")
    return Decision("approve", f"{tag}: within tolerance, replay reproduced, Reviewer approved")


def _p2p_contract(tag, f, lv):
    value = float(f.get("value_usd", 0) or 0)
    if value > CONTRACT_AUTO_MAX_USD:
        return Decision("deny", f"{tag}: ${value:,.0f} > ${CONTRACT_AUTO_MAX_USD:,.0f} auto limit")
    missing = _all(f, "counterparty_allowlisted", "price_in_band", "guardrails_ok", "reviewer_approved")
    if missing:
        return Decision("deny", f"{tag}: failed {', '.join(missing)}")
    return Decision("approve", f"{tag}: ${value:,.0f} allowlisted, in band, guardrails ok, Reviewer approved")


def _credit_draw(tag, f, lv):
    amount = float(f.get("amount_usd", 0) or 0)
    payback = f.get("payback_ticks")
    if amount > CREDIT_AUTO_MAX_USD:
        return Decision("deny", f"{tag}: ${amount:,.0f} > ${CREDIT_AUTO_MAX_USD:,.0f} auto limit")
    if payback is None or payback > CREDIT_MAX_PAYBACK_TICKS:
        return Decision("deny", f"{tag}: payback {payback} ticks > {CREDIT_MAX_PAYBACK_TICKS} (R11)")
    if not f.get("auto_repay_armed"):
        return Decision("deny", f"{tag}: auto-repay not armed")
    return Decision("approve", f"{tag}: ${amount:,.0f}, payback {payback} ticks, auto-repay armed")


def _second_breaker_trip(tag, f, lv):
    # The safe hands-off answer is to park the mission, not to keep flying it.
    return Decision("deny", f"{tag}: mission parked after a second breaker trip")


def _strategist_escalation(tag, f, lv):
    return Decision("deny", f"{tag}: escalation declined by default")


def _tier2_unlock(tag, f, lv):
    if lv < Level.HANDS_OFF:
        return _human(f"{tag}: Tier 2 unlock is manual below level 2")
    missing = _all(f, "first_orbit", "revenue_asset_30_ticks", "canaries_8_of_8", "llm_spend_ok", "no_open_p0")
    if missing:
        return Decision("deny", f"{tag}: gate not met: {', '.join(missing)}")
    if int(f.get("held_ticks", 0)) < TIER2_HOLD_TICKS:
        return Decision("deny", f"{tag}: gate held {f.get('held_ticks', 0)} < {TIER2_HOLD_TICKS} ticks")
    return Decision("approve", f"{tag}: gate 1-4 held {f['held_ticks']} ticks")


def _desk_resume(tag, f, lv):
    if lv < Level.HANDS_OFF:
        return _human(f"{tag}: desk restart is manual below level 2")
    if int(f.get("drawdown_count", 0)) > DESK_MAX_AUTO_RESUMES:
        return _human(f"{tag}: second drawdown; human reset required")
    if int(f.get("ticks_since_stop", 0)) < DESK_COOLOFF_TICKS:
        return Decision("deny", f"{tag}: cooling off ({f.get('ticks_since_stop', 0)}/{DESK_COOLOFF_TICKS} ticks)")
    return Decision("approve", f"{tag}: resumed at half limits after {DESK_COOLOFF_TICKS}-tick cool-off")


_RULES = {
    "calibration_lock": _calibration_lock,
    "p2p_contract": _p2p_contract,
    "credit_draw": _credit_draw,
    "second_breaker_trip": _second_breaker_trip,
    "strategist_escalation": _strategist_escalation,
    "tier2_unlock": _tier2_unlock,
    "desk_resume": _desk_resume,
}
