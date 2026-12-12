"""Per-card request settings and spawn metadata (research/14 §1.1 and §3.0).

One row per Tier 1 prompt card. Tier 2 cards land after the Tier 2 gate
(research/06 §7); the spawner refuses Tier 2 roles while tier2_unlocked = 0.
"""
from __future__ import annotations

from dataclasses import dataclass

BETA_FALLBACK = "server-side-fallback-2026-07-01"
BETA_MID_EFFORT = "mid-conversation-output-config-2026-07-01"

FABLE = "claude-fable-5-2"
HAIKU = "claude-haiku-5-5"


@dataclass(frozen=True)
class Card:
    prompt_id: str
    role: str
    mode: str | None
    kind: str
    model: str
    effort: str
    max_tokens: int
    stream: bool
    looping: bool             # tools + top-level automatic tail caching (research/14 §1.1.1 a)
    prefix_ttl: str           # "5m" or "1h" on the frozen system prefix
    fallbacks: bool           # fallbacks: "default" + the server-side-fallback beta
    tool_cap: int             # research/14 §3.0 tool-call cap
    deadline_ticks: int       # freshness: ticks after built_at_tick (research/14 §3.0)
    default_priority: int
    thinking_disabled: bool = False   # Haiku Narrator only; Fable 400s on disabled thinking
    mid_effort_beta: bool = False     # engineer cards send it on every request so headers never change

    def betas(self) -> list[str]:
        out = []
        if self.fallbacks:
            out.append(BETA_FALLBACK)
        if self.mid_effort_beta:
            out.append(BETA_MID_EFFORT)
        return out


CARDS: dict[str, Card] = {c.prompt_id: c for c in (
    Card("strategist.directive", "strategist", None, "directive", FABLE, "high", 16000, True, False, "5m", True,
         0, 60, 2),
    Card("strategist.ruling", "strategist", None, "ruling", FABLE, "high", 16000, True, False, "1h", True,
         0, 120, 1),
    Card("engineer.flight", "engineer", "flight", "param_patch", FABLE, "high", 32000, True, True, "1h", True,
         12, 300, 2, mid_effort_beta=True),
    Card("engineer.site", "engineer", "site", "site_patch", FABLE, "high", 32000, True, True, "1h", True,
         12, 120, 0, mid_effort_beta=True),
    Card("engineer.calibration", "engineer", "flight", "calibration_diagnosis", FABLE, "high", 32000, True, True,
         "1h", True, 8, 300, 1, mid_effort_beta=True),
    Card("reviewer", "reviewer", None, "review", FABLE, "medium", 16000, True, True, "1h", True, 6, 120, 2),
    Card("narrator", "narrator", None, "caption", HAIKU, "low", 1024, False, False, "5m", False, 0, 30, 3,
         thinking_disabled=True),
    Card("design_bureau_worker", "design_bureau_worker", None, "candidate", FABLE, "low", 4096, False, False,
         "1h", True, 0, 180, 2),
    Card("deals_pricer.bid", "deals_pricer", "bid", "bid_vote", FABLE, "low", 2048, False, False,
         "1h", True, 0, 60, 2),
    Card("deals_pricer.reply", "deals_pricer", "reply", "deal_reply", FABLE, "low", 2048, False, False,
         "1h", True, 0, 60, 2),
    Card("incident_analyst", "incident_analyst", None, "postmortem", FABLE, "medium", 8192, True, True,
         "1h", True, 8, 180, 2),
)}

TIER1_ROLES = ("strategist", "engineer", "reviewer", "narrator")
TIER2_ROLES = ("design_bureau_worker", "deals_pricer", "incident_analyst")

# R10 spawn caps (research/10 §5 item 1, research/13 §8.1): leased tasks at once.
GLOBAL_CONCURRENCY = 8
ROLE_CONCURRENCY = {"strategist": 1, "engineer": 3, "reviewer": 2, "narrator": 1,
                    "design_bureau_worker": 8, "deals_pricer": 3, "incident_analyst": 1}


def card(prompt_id: str) -> Card:
    try:
        return CARDS[prompt_id]
    except KeyError:
        raise KeyError(f"unknown or not-yet-unlocked prompt card {prompt_id!r}") from None
