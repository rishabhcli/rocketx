"""S4 owns this router (research/10 section 9). Phase 0b stub: /status says not healthy yet.

The /status JSON contract is research/13 section 11; it never returns a secret.
"""
from fastapi import APIRouter

router = APIRouter()


@router.get("/status")
def status() -> dict:
    return {"healthy": False}
