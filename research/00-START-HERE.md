# RocketX research index

RocketX is a proposed ground segment for the Space Race simulation. Its first operating milestone is a qualified launch that reaches orbit and, when the payload passes qualification, deploys a revenue-producing asset. The architecture gives one deterministic process ownership of simulator actions. Agents propose decisions, and the mission workflow records what the server actually did.

| Topic | Research |
| --- | --- |
| System overview | [RocketX explained](EXPLAINED.md), [system objectives](01-system-objectives.md) |
| Economics and markets | [NEV](02-economics-and-nev.md), [strategy options](03-strategy-options.md), [market plan](market-plan.md), [market assumptions](09-market-plan-review.md) |
| Architecture and deployment | [Swarm architecture](04-swarm-architecture.md), [Claude, Azure, and Durable patterns](11-claude-azure-durable-patterns.md), [agent design](12-agent-swarm-design.md) |
| Flight | [Flight and mission engineering](05-flight-and-mission-engineering.md), [planning calculator](calc/plan_math.py) |
| Implementation | [Execution plan](06-execution-plan.md), [build briefs](10-build-briefs.md), [contracts and schemas](13-contracts-and-schemas.md) |
| Verification and operations | [Mission Control and verification](07-mission-control-and-verification.md), [risks and validation](08-risks-and-validation.md), [prompts and evaluation fixtures](14-prompts-and-eval-fixtures.md), [Called Shots and mission assurance](15-called-shots.md) |

`(spec)` marks behavior described by the simulator documentation. `(calc)` identifies an output from the planning calculator. `(est.)` marks a planning estimate. `[CONFIRM]` marks a check against a live simulator or provider API.

The [resource index](../resources/08-resource-index.md) links to the underlying simulator documentation and cookbooks.
