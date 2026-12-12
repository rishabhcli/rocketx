#!/usr/bin/env bash
# Run one command inside the deployed container (research/06 §9: prompt sync, admin CLI, Kill It).
#
#   deploy/exec.sh python -m tools.prompt_release --sync-from-repo --activate-pinned
#   deploy/exec.sh python -m tools.admin approvals list
#
# Why a wrapper: `az containerapp exec` needs a TTY (it fails under scripts and CI), splits --command on spaces
# without honouring quotes, and starts outside /app. So this adds a pseudo-terminal and `env PYTHONPATH=/app`.
# Arguments must not contain spaces. Reads the state file deploy/provision.sh wrote.
set -euo pipefail
STATE="${ROCKETX_AZURE_STATE:-$HOME/.rocketx-azure.env}"
# shellcheck disable=SC1090
. "$STATE"
: "${RG:?}" "${APP:?}"
[ "$#" -gt 0 ] || { echo "usage: deploy/exec.sh <command> [args...]" >&2; exit 2; }
cmd="env PYTHONPATH=/app $*"
if script --version >/dev/null 2>&1; then   # util-linux script (Linux)
  script -qec "az containerapp exec -g $RG -n $APP --command \"$cmd\"" /dev/null </dev/null
else                                        # BSD script (macOS)
  script -q /dev/null az containerapp exec -g "$RG" -n "$APP" --command "$cmd" </dev/null
fi | tr -d '\r' | grep -v -E "^(INFO: |WARNING: )|Use ctrl|Disconnecting"
