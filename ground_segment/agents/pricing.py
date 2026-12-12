"""Cost of one Messages API response (research/14 §1.3).

cost_usd = sum over priced entries e of
    (input × p_in + cache_read × p_read + write_5m × p_w5 + write_1h × p_w1h + output × p_out) / 1e6
where the priced entries are usage.iterations[] when present, else the top-level usage,
and each entry is priced at the model that ran it.

Works on plain dicts (the raw usage object as stored in agent_calls.usage_json), so
costs can be repriced later from the stored rows.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field

# $/MTok: p_in, p_read, p_w5, p_w1h, p_out (research/14 §1.3 table)
PRICES: dict[str, tuple[float, float, float, float, float]] = {
    "claude-fable-5-2": (8.00, 0.20, 10.00, 16.00, 40.00),
    "claude-haiku-5-5": (0.10, 0.01, 0.125, 0.20, 0.50),
    "claude-opus-4-8": (5.00, 0.50, 6.25, 10.00, 25.00),
    "claude-opus-5": (5.00, 0.50, 6.25, 10.00, 25.00),
    "claude-opus-5-5": (4.00, 0.20, 5.00, 8.00, 20.00),
    "claude-fable-5-1": (10.00, 0.25, 12.50, 20.00, 50.00),
}
UNKNOWN_MODEL_RATES = PRICES["claude-fable-5-1"]  # the table's highest rates


@dataclass
class Cost:
    cost_usd: float = 0.0
    in_tok: int = 0
    out_tok: int = 0
    cache_read_tok: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    fallback_used: bool = False
    unknown_models: list[str] = field(default_factory=list)

    @property
    def cache_write_tok(self) -> int:
        return self.cache_write_5m + self.cache_write_1h


def _n(d: dict, key: str) -> int:
    v = d.get(key)
    return int(v) if v else 0


def _writes(entry: dict) -> tuple[int, int]:
    cc = entry.get("cache_creation")
    if cc:
        return _n(cc, "ephemeral_5m_input_tokens"), _n(cc, "ephemeral_1h_input_tokens")
    # No breakdown on the entry: count the total as 5-minute writes (the cheaper rate) and say so in usage_json.
    return _n(entry, "cache_creation_input_tokens"), 0


def _entry_models(entries: list[dict], requested_model: str, content: list[dict] | None) -> list[str]:
    """Each entry's own model; else the first is the requested model and each fallback_message
    takes the to.model of the next fallback content block, in order (research/14 §1.3)."""
    targets = [((b.get("to") or {}).get("model")) for b in (content or []) if b.get("type") == "fallback"]
    out, current, k = [], requested_model, 0
    for e in entries:
        if e.get("type") == "fallback_message" and not e.get("model"):
            if k < len(targets) and targets[k]:
                current = targets[k]
            k += 1
        elif e.get("type") == "fallback_message":
            k += 1
        out.append(e.get("model") or current)
    return out


def _priced_entries(usage: dict, response_model: str, requested_model: str,
                    content: list[dict] | None) -> list[tuple[dict, str]]:
    iterations = usage.get("iterations") or []
    if iterations:
        entries = list(iterations)
        return list(zip(entries, _entry_models(entries, requested_model, content)))
    return [(usage, response_model)]


def cache_saved_usd(usage: dict, *, response_model: str, requested_model: str,
                    content: list[dict] | None = None) -> float:
    """Net dollars the prompt cache saved on one response, against sending every input token uncached:
    reads x (p_in - p_read) minus the write premium, writes x (p_w - p_in), per priced entry and its model.
    Negative while a cache is written but not yet read back. Feeds /status swarm.cache saved_usd."""
    saved = 0.0
    for e, m in _priced_entries(usage, response_model, requested_model, content):
        p_in, p_read, p_w5, p_w1h, _ = PRICES.get(m, UNKNOWN_MODEL_RATES)
        w5, w1h = _writes(e)
        saved += (_n(e, "cache_read_input_tokens") * (p_in - p_read) - w5 * (p_w5 - p_in)
                  - w1h * (p_w1h - p_in)) / 1e6
    return saved


def price_usage(usage: dict, *, response_model: str, requested_model: str,
                content: list[dict] | None = None) -> Cost:
    c = Cost()
    for e, m in _priced_entries(usage, response_model, requested_model, content):
        rates = PRICES.get(m)
        if rates is None:
            rates = UNKNOWN_MODEL_RATES
            if m not in c.unknown_models:
                c.unknown_models.append(m)
                print(json.dumps({"process": "agents", "event": "unknown_model_priced_high", "model": m}),
                      file=sys.stderr)
        p_in, p_read, p_w5, p_w1h, p_out = rates
        w5, w1h = _writes(e)
        inp, read, outp = _n(e, "input_tokens"), _n(e, "cache_read_input_tokens"), _n(e, "output_tokens")
        c.cost_usd += (inp * p_in + read * p_read + w5 * p_w5 + w1h * p_w1h + outp * p_out) / 1e6
        c.in_tok += inp
        c.out_tok += outp
        c.cache_read_tok += read
        c.cache_write_5m += w5
        c.cache_write_1h += w1h
        if e.get("type") == "fallback_message":
            c.fallback_used = True
    return c
