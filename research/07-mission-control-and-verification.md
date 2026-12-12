# 07 · Mission Control and verification

Mission Control provides a read-only view of the ground segment. Serve the machine-readable status at `/status` using the contract in [§11 of the system specification](13-contracts-and-schemas.md#11-status-json-schema-public-read-only-no-secrets-tier-1).

## 1. Operational status

Show the current tick and packet age, stream gaps, actuation lease, active workflow states, fleet health, revenue by lane, NEV, and agent spend. Give each item a link or identifier that can be resolved against the persisted evidence.

## 2. End-to-end trace

Follow one decision from packet to digest, proposal, policy evaluation, workflow transition, outgoing action, and server receipt. For a flight adjustment, include the rejected run, the proposed patch, the passing rerun, and qualification evidence. Keep the simulator's observed outcome alongside the check that allowed the action.

## 3. Workflow recovery

Run the restart drill through the authenticated local admin interface. Verify the process restarts, the workflow resumes from its checkpoint, queued actions reconcile, and no duplicate purchase or launch occurs. A recorded drill can be inspected as a replay, with its original provenance and result intact.

## 4. Launch readiness

List each GO/NO-GO station with its vote and supporting evidence. Link the final decision to the corresponding launch receipts and flight playback. Track no-go blocks and failures after a GO decision.

## 5. Evidence panels

- **Called Shots** shows predicted ranges, observations, and hit, miss, or void outcomes. Keep misses visible and link any incident review.
- **GO/NO-GO** shows the latest launch poll, check results, and associated prediction IDs.
- **Recovery** shows the most recent restart drill, its verdict, duplicate executions, packet gaps, and recovery time.
- **Swarm** shows recent agent calls, validation outcomes, canary results, and spend by role.

See [mission assurance](15-called-shots.md) for the test criteria and [contracts](13-contracts-and-schemas.md) for the data shapes.
