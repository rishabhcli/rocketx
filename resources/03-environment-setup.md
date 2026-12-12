# Environment setup

## Local tooling

- Install Git, curl, jq, and Python 3.11 or later for the simulator quickstart. Use Python 3.12 for the research build specification.
- Install a container runtime and the Azure CLI for the Azure deployment path.
- Configure Claude API access if testing model-backed workers. Claude Code is optional for inspecting the simulator's hosted MCP server.

## Connect to the simulator

1. Obtain the simulator API URL and an assigned company token. If registration is required, follow the [First Orbit Quickstart](https://mntnview-hack.durableintel.com/quickstart) and enroll once using the supplied passcode.
2. Verify company identity, cash, and home spaceport with `GET /v1/company/whoami`. Read `GET /v1/health` for tick and match settings.
3. Download the interface control documents, OpenAPI document, and JSON schemas identified in the [API documentation](https://mntnview-hack.durableintel.com/docs). The hosted HTTP `/mcp` endpoint is available for inspection when enabled.
4. Start a persistent WebSocket ingestor before sending actions. Check the cursor and the presence of persisted packets.

Keep company tokens, API keys, and enrollment passcodes in a local secret store or cloud secrets manager. Use redacted logs for operations.

## Azure deployment

Use individual Entra identities with access to the deployment subscription. Confirm required providers are registered before provisioning. The [Azure deployment cookbook](https://mntnview-hack.durableintel.com/cookbooks/azure-deployment-runbook) describes Container Apps and VM deployment options.

Start with one always-on replica and persistent storage. Use PostgreSQL or SQLite WAL on a persistent volume, with one writer per table. Expose a read-only `/status` endpoint for health and operational evidence. Keep secrets out of the image and grant the actuation lease to one process.
