"""Trading desk (Tier 2, T2-g). Spec: research/market-plan.md, fixes in research/09.

Deterministic only: no model calls, no HTTP. It returns batches for the
daemon to dispatch and escalations for the Reviewer/human.
"""
from .desk import Snapshots, TickResult, tick  # noqa: F401
