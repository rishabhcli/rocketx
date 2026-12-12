# RocketX

Research and technical references for building an autonomous ground segment for the Space Race simulation. The design covers event ingestion, flight qualification, durable mission execution, agent workflows, and simulated orbital economics.

- [Research index](research/00-START-HERE.md) links to the architecture, calculations, contracts, and test fixtures.
- [Project overview](research/EXPLAINED.md) explains how telemetry, agents, and mission workflows fit together.
- [Resource index](resources/08-resource-index.md) collects the simulator specifications, setup guides, and cookbooks.

## Run the ground segment

First time on a Mac (installs uv + Python 3.12, Postgres 16, OrbStack; builds `.venv`; runs the tests):

```bash
tools/setup_mac.sh
```

Day to day:

```bash
make test        # all tests on SQLite
make test-pg     # bootstrap gate on SQLite + local Postgres
make run         # supervisor + six processes on http://localhost:8080 (/healthz, /status)
make docker-build && make docker-run
```

Read [CLAUDE.md](CLAUDE.md) before writing code: it is the shared contract for every session, including the commit rules. [TEAM.md](TEAM.md) says who owns which workstream and paths. Contract changes go in [docs/CHANGES.md](docs/CHANGES.md).
