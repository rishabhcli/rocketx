# 01 · System objectives

RocketX models an autonomous space company inside the Space Race simulator. Its operating goal is to establish repeatable flight, deploy healthy assets, and grow net enterprise value (NEV) while keeping spend and launch risk bounded.

| Objective | Observable evidence |
| --- | --- |
| Recover the event stream | Persisted packets and cursor, backfill tests, and evidence of any unrecovered gaps |
| Fly a qualified vehicle | Local dispersion results, server test-stand outcomes, an approved calibration, launch receipts, and orbital flight playback |
| Grow NEV sustainably | Attributed changes in cash, assets, liabilities, and operating revenue |
| Keep actuation deterministic | Policy-block records, one active lease, and no direct simulator access from agent workers |
| Recover in-flight workflows | A restart receipt showing the resume state, replayed requests, and the count of duplicate executions |
| Measure forecast quality | Predicted ranges recorded before outcomes and evaluated against stored simulator observations |

Track cadence, spend, queue delay, and operating asset health as the fleet grows. Use [economics](02-economics-and-nev.md) for the NEV model and [mission assurance](15-called-shots.md) for prediction, launch readiness, and recovery checks.
