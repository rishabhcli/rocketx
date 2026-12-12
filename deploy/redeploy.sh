#!/usr/bin/env bash
# Build, push and deploy the committed HEAD to Azure Container Apps (research/10 §7, research/06 §9 Option A).
#
#   SPACERACE_API_URL=... SPACERACE_API_TOKEN=... deploy/redeploy.sh
#
# Reads env vars only (plus the state file deploy/provision.sh wrote). Optional: ANTHROPIC_API_KEY (without it
# the agents child runs zero workers), COMPANY_NAME (without it the prompt sync is skipped), WHEELS_DIR.
# The first deploy creates the app with DISPATCH_ENABLED=0; later deploys change only the image, so secrets,
# env and the CP3 dispatch flag stay as they are. Always single-revision mode, min = max = 1 replica:
# two active revisions would mean two ingestors and two daemons.
set -euo pipefail

STATE="${ROCKETX_AZURE_STATE:-$HOME/.rocketx-azure.env}"
# shellcheck disable=SC1090
. "$STATE"
: "${RG:?}" "${ACR:?}" "${ACA_ENV:?}" "${APP:?}" "${DB_URL:?}"
WHEELS_DIR="${WHEELS_DIR:-$HOME/spacerace-vendor/linux-amd64}"

step() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }

cd "$(git rev-parse --show-toplevel)"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "redeploy: uncommitted changes; deploy a commit on main" >&2
  exit 1
fi
TAG="${TAG:-$(git rev-parse --short HEAD)}"
IMAGE="$ACR.azurecr.io/gs:$TAG"

step "wheels from $WHEELS_DIR"
rsync -a "$WHEELS_DIR/" ./wheels/
step "build $IMAGE (linux/amd64)"
docker build --platform linux/amd64 -t "$IMAGE-base" .
# The twin library looks spaceports up in simulator-specs/catalog.json under /app (ground_segment/twin/api.py
# CATALOG_CANDIDATES). That folder is gitignored and .dockerignored, so without this layer G1/G2, the CAL-n replay
# and the agents' twin_run all fail on Azure with "no catalog found". GET /v1/catalog is public: no token.
step "catalog layer: /v1/catalog -> /app/simulator-specs/catalog.json"
CAT_CTX="$(mktemp -d)"
curl -fsS -m 60 "${SPACERACE_API_URL:-https://space-race.durableintel.com}/v1/catalog" -o "$CAT_CTX/catalog.json"
python3 -c 'import json, sys
ports = [p["id"] for p in json.load(open(sys.argv[1]))["earth_spaceports"]]
assert "earth_esrange" in ports, ports
print(f"  {len(ports)} earth_spaceports")' "$CAT_CTX/catalog.json"
printf 'FROM %s\nCOPY catalog.json /app/simulator-specs/catalog.json\n' "$IMAGE-base" > "$CAT_CTX/Dockerfile"
docker build -q --platform linux/amd64 -t "$IMAGE" "$CAT_CTX" >/dev/null
rm -rf "$CAT_CTX"
step "push"
az acr login -n "$ACR" >/dev/null
docker push -q "$IMAGE"

if az containerapp show -g "$RG" -n "$APP" -o none 2>/dev/null; then
  step "update $APP to $TAG (secrets, env and DISPATCH_ENABLED unchanged)"
  az containerapp update -g "$RG" -n "$APP" --image "$IMAGE" -o none
else
  : "${SPACERACE_API_URL:?set SPACERACE_API_URL for the first deploy}" "${SPACERACE_API_TOKEN:?set SPACERACE_API_TOKEN}"
  secrets=(spacerace-token="$SPACERACE_API_TOKEN" db-url="$DB_URL")
  envs=(SPACERACE_API_URL="$SPACERACE_API_URL" SPACERACE_API_TOKEN=secretref:spacerace-token DB_URL=secretref:db-url
        DURABLE_WORKFLOW_MODE=sql DURABLE_GATEWAY_MODE=direct DISPATCH_ENABLED=0)
  if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
    secrets+=(anthropic-key="$ANTHROPIC_API_KEY")
    envs+=(ANTHROPIC_API_KEY=secretref:anthropic-key)
  fi
  [ -n "${COMPANY_NAME:-}" ] && envs+=(COMPANY_NAME="$COMPANY_NAME")
  step "create $APP (single revision, 1 replica, 1.0 vCPU / 2.0Gi, ingress 8080, DISPATCH_ENABLED=0)"
  az containerapp create -g "$RG" -n "$APP" --environment "$ACA_ENV" --image "$IMAGE" \
    --registry-server "$ACR.azurecr.io" --registry-username "$ACR" \
    --registry-password "$(az acr credential show -n "$ACR" --query 'passwords[0].value' -o tsv)" \
    --revisions-mode single --ingress external --target-port 8080 --min-replicas 1 --max-replicas 1 \
    --cpu 1.0 --memory 2.0Gi --secrets "${secrets[@]}" --env-vars "${envs[@]}" -o none
fi

FQDN="$(az containerapp show -g "$RG" -n "$APP" --query properties.configuration.ingress.fqdn -o tsv)"
step "https://$FQDN"
for _ in $(seq 1 30); do
  curl -fsS "https://$FQDN/healthz" >/dev/null 2>&1 && break
  sleep 5
done
curl -fsS "https://$FQDN/healthz" && echo

# Prompt sync after every deploy (research/14 §10). It needs COMPANY_NAME in the container.
if az containerapp show -g "$RG" -n "$APP" --query "properties.template.containers[0].env[?name=='COMPANY_NAME'] | [0].name" \
     -o tsv | grep -q COMPANY_NAME; then
  step "prompt sync"
  "$(dirname "$0")/exec.sh" python -m tools.prompt_release --sync-from-repo --activate-pinned \
    || echo "redeploy: prompt sync failed; rerun deploy/exec.sh python -m tools.prompt_release --sync-from-repo --activate-pinned" >&2
else
  step "prompt sync skipped: COMPANY_NAME is not set on the app (the swarm stays idle)"
fi
step "active revisions:"
az containerapp revision list -g "$RG" -n "$APP" --query "[?properties.active].name" -o tsv
