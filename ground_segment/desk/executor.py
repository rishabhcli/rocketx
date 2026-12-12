"""Turn gated proposals into POST /v1/company/actions batches.

Deterministic, idempotent, schema-strict. The desk writes only batches; it
never sends HTTP itself (the daemon dispatches, research/13 3.5).
"""
from __future__ import annotations

import random

from . import constants as C

# deny_unknown_fields on the server: any extra key rejects the whole batch.
ACTION_FIELDS = {
    "post_market_order": ({"node_id", "commodity", "side", "limit_price", "quantity"}, {"ttl_ticks"}),
    "cancel_market_order": ({"order_id"}, set()),
    "submit_rfp_bid": ({"rfp_id", "ask_payout"}, set()),
    "publish_service_listing": ({"service_kind", "node_id", "unit_price", "capacity", "description"},
                                {"destination_node"}),
    "cancel_listing": ({"listing_id"}, set()),
    "spot_trade": ({"node_id", "commodity", "delta_tonnes"}, set()),
}
MAX_ACTIONS_PER_BATCH = 64   # also the per-tick queue cap


def validate_action(action: dict) -> None:
    kind = action.get("kind")
    if kind not in ACTION_FIELDS:
        raise ValueError(f"desk may not emit {kind!r}")
    required, optional = ACTION_FIELDS[kind]
    keys = set(action) - {"kind"}
    missing, extra = required - keys, keys - required - optional
    if missing or extra:
        raise ValueError(f"{kind}: missing {sorted(missing)} extra {sorted(extra)}")
    if kind == "post_market_order":
        if action["side"] not in ("buy", "sell"):
            raise ValueError("side")
        if not 0 < action["quantity"] <= C.MAX_ORDER_QTY_T:
            raise ValueError("quantity")
        ttl = action.get("ttl_ticks", C.TTL_DEFAULT)
        if not C.TTL_MIN <= ttl <= C.TTL_MAX:
            raise ValueError("ttl_ticks")
    if kind == "spot_trade":
        # The desk only SELLS to Earth (exports). Earth buys are mission fuel, owned by the daemon.
        if not -C.MAX_ORDER_QTY_T <= action["delta_tonnes"] < 0:
            raise ValueError("desk spot_trade must be a sale of <= 500 t")
    if kind == "publish_service_listing" and action["service_kind"] not in {
            "software_license", "launch_rideshare", "commodity_supply", "depot_fuel", "haulage"}:
        raise ValueError("service_kind")


def idempotency_key(play: str, subject: str, tick: int, bucket: int = 5) -> str:
    """research/13 5.2 reflex form p:<reflex>:<subject>:t<tick_bucket>, <= 64 chars.

    Bucketing means a replay of the same signal within the bucket dedupes.
    """
    key = f"p:{play}:{subject}:t{tick // bucket}"
    if len(key) > 64:
        import hashlib
        key = f"p:{play}:{hashlib.sha256(subject.encode()).hexdigest()[:16]}:t{tick // bucket}"
    return key


def jitter_qty(qty: float, rng: random.Random, frac: float = 0.10) -> float:
    """Protect our information: stagger sizes +/-10% (never above the original)."""
    return round(qty * (1.0 - rng.uniform(0.0, frac)), 3)


def build_batch(play: str, subject: str, tick: int, actions: list[dict]) -> dict:
    if not 1 <= len(actions) <= MAX_ACTIONS_PER_BATCH:
        raise ValueError("batch must hold 1..64 actions")
    for a in actions:
        validate_action(a)
    return {"actions": actions, "idempotency_key": idempotency_key(play, subject, tick)}


def cancel_all(our_orders: list[dict]) -> list[dict]:
    """Endgame / halt: pull every resting order so escrow returns to cash."""
    return [{"kind": "cancel_market_order", "order_id": o["order_id"]} for o in our_orders
            if o.get("status") in ("open", "resting", "partially_filled")]


def stale_cancels(our_orders: list[dict], bands: dict, tick: int, max_age: int = 20) -> list[dict]:
    """Cancel resting orders that are too old or now outside the pricer band.

    our_orders rows follow the `orders` table: order_id, node_id, commodity,
    side, limit_price_usd, updated_tick, status.
    """
    out = []
    for o in our_orders:
        if o.get("status") not in ("open", "resting", "partially_filled"):
            continue
        band = bands.get((o["node_id"], o["commodity"]))
        too_old = tick - o["updated_tick"] > max_age
        outside = band is not None and not band.allows(o["side"], o["limit_price_usd"])
        if too_old or outside or band is None:
            out.append({"kind": "cancel_market_order", "order_id": o["order_id"]})
    return out
