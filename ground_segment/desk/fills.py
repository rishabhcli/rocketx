"""Attribute order_fill packets to our resting orders.

Protocol ICD 5.7: order_fill carries {id, tick, node_id, commodity, buyer_id,
seller_id, price, quantity} and NO order_id. Our side comes from whether we
are the buyer or the seller; the order is matched FIFO among our resting
orders on that (node, commodity, side) whose limit the clearing price honours.
"""
from __future__ import annotations

from .scorer import Fill


def attribute(packets: list[dict], our_company: str, our_orders: list[dict],
              reservations: dict[str, float]) -> tuple[list[Fill], list[dict]]:
    """Returns (fills, unmatched). reservations: order_id -> band price when posted.

    our_orders rows follow the `orders` table and are consumed in updated_tick order.
    """
    remaining = {o["order_id"]: float(o.get("remaining_t") or o.get("quantity_t") or 0.0) for o in our_orders}
    book = sorted(our_orders, key=lambda o: (o.get("updated_tick", 0), o["order_id"]))
    fills, unmatched = [], []
    for pkt in packets:
        d = pkt.get("data", pkt)
        if d.get("buyer_id") == our_company:
            side = "buy"
        elif d.get("seller_id") == our_company:
            side = "sell"
        else:
            continue
        qty, price = float(d["quantity"]), float(d["price"])
        matched = False
        for o in book:
            oid = o["order_id"]
            if (o["node_id"], o["commodity"], o["side"]) != (d["node_id"], d["commodity"], side):
                continue
            lim = float(o["limit_price_usd"])
            if remaining[oid] <= 1e-9 or (side == "buy" and price > lim + 1e-6) or (side == "sell" and price < lim - 1e-6):
                continue
            take = min(qty, remaining[oid])
            remaining[oid] -= take
            fills.append(Fill(d["node_id"], d["commodity"], side, price, take, lim,
                              reservations.get(oid, lim)))
            qty -= take
            matched = True
            if qty <= 1e-9:
                break
        if not matched or qty > 1e-9:
            unmatched.append(d)
    return fills, unmatched
