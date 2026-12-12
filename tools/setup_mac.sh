#!/usr/bin/env bash
# One-time Mac setup for the ground segment (Apple Silicon, Homebrew).
# Installs: uv + Python 3.12, Postgres 16 (local test DB), OrbStack (Docker).
# Then builds .venv, downloads offline wheels, creates the local DB and runs the tests.
# Safe to re-run. Never touches .env or secrets.
set -euo pipefail
cd "$(dirname "$0")/.."

command -v brew >/dev/null || { echo "Install Homebrew first: https://brew.sh"; exit 1; }

brew list uv >/dev/null 2>&1 || brew install uv
uv python install 3.12

brew list postgresql@16 >/dev/null 2>&1 || brew install postgresql@16
brew services start postgresql@16 >/dev/null
PGBIN=/opt/homebrew/opt/postgresql@16/bin
for _ in 1 2 3 4 5; do "$PGBIN/pg_isready" -q && break; sleep 1; done
"$PGBIN/psql" -d postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname='postgres'" | grep -q 1 \
  || "$PGBIN/psql" -d postgres -c "CREATE ROLE postgres LOGIN SUPERUSER PASSWORD 'pw'"
"$PGBIN/psql" -U postgres -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='gs'" | grep -q 1 \
  || "$PGBIN/createdb" -U postgres gs

if ! command -v docker >/dev/null; then
  brew list --cask orbstack >/dev/null 2>&1 || brew install --cask orbstack
  echo ">> Open OrbStack once to finish its setup, then 'docker' works."
fi

[ -f .env ] || { cp .env.example .env; chmod 600 .env; echo ">> Created .env from .env.example: paste your tokens by hand."; }

make venv wheels db
make test
make test-pg
echo "Done. Start the stack with: make run   (then: make status)"
