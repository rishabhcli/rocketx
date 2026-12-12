# Proposal: the Strategist prioritises GEO and the second dish

**From:** Dhruva (S4). **For:** Rishabh (S3: `ground_segment/agents/digest.py`, `prompts/strategist.directive.md`). **Status:** ready to paste; two small edits in S3's files.

## Why

The S4 pricer now ranks what to build next in code: `ground_segment/pricer/priorities.py`, also served in `/economy` as `priorities`. Two facts drive it (`tests/pricer/test_pricer_priorities.py`, `test_pricer_payback.py`):

- **GEO earns about 40% more per kit than LEO** on an Earth-built bus (duty 0.61 vs 0.43).
- **The second pad + dish clears the 600-tick rule (R16) at 3 GEO clusters, or 4 LEO.** The old dish rows assumed 100% duty and said 2; that's fixed. The pad takes 12 ticks to build, so it should be ordered while the tipping kit is still in flight.

The Strategist already "reads the payback table first". These edits make it read the ranking too, and tell it what to do with it.

## Edit 1: `ground_segment/agents/digest.py`, in `_strategist()` right after the payback section (D-S5)

```python
    out.append("## build priorities, ranked by code (D-S5b)")
    try:
        from ground_segment.pricer.priorities import recommend
        out += [f"{r['rank']}. [{r['priority']}] {r['action']} because {r['why']} "
                f"refs {' '.join(r['refs']) or 'none'}" for r in recommend(conn)]
    except Exception as e:  # never break the digest on an S4 bug
        out.append(f"unavailable ({type(e).__name__})")
```

## Edit 2: `prompts/strategist.directive.md`, under the existing payback rules

```text
- Read the build priorities right after the payback table. They are computed by code from the same rows.
- Send every compute_kit mission to the GEO node the priorities name, unless they say no released or
  qualifying flight program covers GEO. In that case fly to LEO only when waiting for a GEO program would
  delay revenue by more than one launch, and say so in the justification.
- When the priorities say "Request the second pad with ground dish now", add that capex request in this
  directive and cite the metric:payback:second_pad_dish_n<k> row they give. It is ordered before the
  tipping kit arrives because the pad takes 12 ticks to build.
- Never draw credit to fund a kit; the priorities show why (payback above the 600-tick credit rule).
```

Then run `python -m tools.prompt_release` per research/14 §10 (prompt sync after the change).

## Contract notes (docs/CHANGES.md)

- Dish payback rows now use the fleet's real duty and add `second_pad_dish_n4` to `n6` (additive), so R16 has a row when a LEO fleet needs 4 clusters.
- No schema change. The ranking is read-only and needs no LLM call.
