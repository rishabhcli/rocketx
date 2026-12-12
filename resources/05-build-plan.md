# Ground segment implementation sequence

| Milestone | Acceptance criteria |
| --- | --- |
| Establish the connection | Company identity and launch corridor are verified. The WebSocket ingestor persists packets and resumes from its stored cursor. |
| Assemble the control loop | One dispatcher owns simulator actions. A persisted mission advances on receipts, and retries reuse the same idempotency key. |
| Qualify and fly the starter vehicle | The ascent controller passes lint, local RK4 dispersion, and server test-stand checks. Verify the resulting orbit from flight playback. |
| Deploy a revenue asset | Use measured demand, duty cycle, delivery cost, and available cash to select a payload and confirm its first credited export. |
| Verify recovery | Restart the acting process during a pending workflow. Confirm the new lease holder resumes without duplicate actions or unrecovered packet gaps. |

The fast loop consumes telemetry and applies policy. A slower event-driven agent loop proposes decisions or diagnoses failures from bounded summaries. Mission state advances when the stored receipts and telemetry satisfy the workflow's conditions.

See the [execution plan](../research/06-execution-plan.md) for dependency ordering, the [simulator quick reference](04-space-race-reference.md) for API entry points, and [strategy options](../research/03-strategy-options.md) for revenue and delivery trade-offs.
