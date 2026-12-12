#!/usr/bin/env bash
# One-time Azure provisioning, research/06 §9 Option A: resource group, PostgreSQL Flexible B1ms (+ database gs),
# ACR Basic, Container Apps environment. Idempotent: an existing resource is left as it is.
# The Storage account waits until after first-flight integration (research/10 §7).
#
#   LOC=northcentralus deploy/provision.sh
#
# Reads env vars only. Generated names and the Postgres password go to $ROCKETX_AZURE_STATE
# (default ~/.rocketx-azure.env, chmod 600, outside the repo). Nothing secret is printed.
set -euo pipefail

STATE="${ROCKETX_AZURE_STATE:-$HOME/.rocketx-azure.env}"
# shellcheck disable=SC1090
[ -f "$STATE" ] && . "$STATE"

RG="${RG:-rocketx-rg}"
LOC="${LOC:?set LOC to a region the subscription allows, e.g. northcentralus}"
SUFFIX="${SUFFIX:-$(openssl rand -hex 2)}"
ACR="${ACR:-srgs${SUFFIX}}"
PG="${PG:-srgs-pg-${SUFFIX}}"
ACA_ENV="${ACA_ENV:-srgs-env}"
APP="${APP:-srgs-app}"
PG_PASS="${PG_PASS:-Gs$(openssl rand -hex 12)X9}"   # upper + lower + digits; nothing that needs URL encoding
DB_URL="postgresql+psycopg://gsadmin:${PG_PASS}@${PG}.postgres.database.azure.com:5432/gs?sslmode=require"

# Write the state first, so a failure halfway still keeps the password for the next run.
umask 077
cat > "$STATE" <<EOF
RG=$RG
LOC=$LOC
SUFFIX=$SUFFIX
ACR=$ACR
PG=$PG
ACA_ENV=$ACA_ENV
APP=$APP
PG_PASS=$PG_PASS
DB_URL='$DB_URL'
EOF
chmod 600 "$STATE"

step() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }

step "resource group $RG in $LOC"
az group create -n "$RG" -l "$LOC" -o none

if az postgres flexible-server show -g "$RG" -n "$PG" -o none 2>/dev/null; then
  step "postgres $PG exists"
else
  step "postgres $PG (Burstable B1ms, 32 GB, v16; 5-10 min)"
  az postgres flexible-server create -g "$RG" -n "$PG" -l "$LOC" --tier Burstable --sku-name Standard_B1ms \
    --storage-size 32 --version 16 --admin-user gsadmin --admin-password "$PG_PASS" --public-access 0.0.0.0 \
    --yes -o none
fi
az postgres flexible-server db show -g "$RG" -s "$PG" -d gs -o none 2>/dev/null \
  || { step "database gs"; az postgres flexible-server db create -g "$RG" -s "$PG" -d gs -o none; }

if az acr show -g "$RG" -n "$ACR" -o none 2>/dev/null; then
  step "registry $ACR exists"
else
  step "registry $ACR (Basic)"
  az acr create -g "$RG" -n "$ACR" -l "$LOC" --sku Basic --admin-enabled true -o none
fi

if az containerapp env show -g "$RG" -n "$ACA_ENV" -o none 2>/dev/null; then
  step "container apps environment $ACA_ENV exists"
else
  step "container apps environment $ACA_ENV"
  az containerapp env create -g "$RG" -n "$ACA_ENV" -l "$LOC" -o none
fi

step "done; names and DB_URL are in $STATE (chmod 600). Next: deploy/redeploy.sh"
