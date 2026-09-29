#!/usr/bin/env bash
# Bring up one local dev environment from scratch (roadmap A-4).
#
# From a clean checkout this single script:
#   1. starts Postgres 17 + pgvector in Docker (docker-compose.yml's `db` service),
#   2. creates the base schema (scripts/bootstrap_schema.py),
#   3. applies migrations/ in order (scripts/apply_migrations.py),
#   4. loads tests/fixtures/dev_fixture.csv (scripts/seed_dev_fixture.py, idempotent),
#   5. serves the app on http://127.0.0.1:8765 — /health should answer 200 and
#      /api/stats should show the fixture's 16 plays.
#
# Usage:
#   bash scripts/dev_up.sh            # up + migrate + seed + serve
#   bash scripts/dev_up.sh --no-serve # stop right after the seed, don't run uvicorn
#
# It never touches anything outside this project's Docker container and never
# reaches a real database: the server's DSN points at 127.0.0.1:5433 (not 5432).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE_FILE="$ROOT/docker-compose.yml"
FIXTURE="$ROOT/tests/fixtures/dev_fixture.csv"
HOST_PORT="${DEV_DB_PORT:-5433}"

log() { printf '\n\033[1;34m[dev-up]\033[0m %s\n' "$*"; }

# Locate the Docker CLI. This one-liner covers both Docker Desktop's Linux-CLI
# binary and the Windows .exe invoked from WSL2 (see docker-compose.yml note) —
# the same `docker compose` subcommand is used either way.
find_docker() {
    if command -v docker >/dev/null 2>&1; then
        printf 'docker\n'
    elif [[ -x "/mnt/c/Program Files/Docker/Docker/resources/bin/docker.exe" ]]; then
        printf '/mnt/c/Program Files/Docker/Docker/resources/bin/docker.exe\n'
    else
        echo "dev_up.sh: docker not found — install Docker Desktop or `docker`." >&2
        exit 1
    fi
}

DOCKER="$(find_docker)"

# ── 1. the database container ────────────────────────────────────────────────
log "starting Postgres 17 + pgvector (port $HOST_PORT)"
"$DOCKER" compose -f "$COMPOSE_FILE" up -d db

# Poll pg_isready instead of sleeping: the container is genuinely ready exactly
# when the extension loads and accepts a connection.
log "waiting for the database to accept connections"
for _ in $(seq 1 60); do
    if "$DOCKER" exec spotify-ai-dev-db pg_isready -U devuser -d spotify >/dev/null 2>&1; then
        break
    fi
    sleep 2
done
"$DOCKER" exec spotify-ai-dev-db pg_isready -U devuser -d spotify >/dev/null 2>&1 \
    || { echo "dev_up.sh: database did not become ready" >&2; exit 1; }

# ── 2. env for every SQL step: CLOUD_PROVIDER=aws and RDS_* are how the app's
# Settings builds its DSN — these five lines ARE the whole configuration this
# local database needs, which is the point of the item. ──
export CLOUD_PROVIDER=aws
export RDS_HOST=127.0.0.1
export RDS_PORT=$HOST_PORT
export RDS_DB=spotify
export RDS_USER=devuser
export RDS_PASSWORD=devpassword
# The AI rail stays off: "local dev" here means data + pages, not an LLM key.
export LLM_PROVIDER=proxy
export PROXY_ENDPOINT=http://localhost:4000/v1/chat/completions

run() { uv run --project "$ROOT" "$@"; }

# ── 3. schema: extension (extension owner = the container's superuser) + tables ──
log "creating the vector extension (idempotent)"
"$DOCKER" exec spotify-ai-dev-db psql -U devuser -d spotify \
    -c 'CREATE EXTENSION IF NOT EXISTS vector' >/dev/null

log "bootstrapping base tables (idempotent)"
run python "$ROOT/scripts/bootstrap_schema.py"

log "applying migrations/ (001 → 012, idempotent)"
run python "$ROOT/scripts/apply_migrations.py" | grep -E '^──|→|✗' || true

log "loading the committed dev fixture: $FIXTURE"
run python "$ROOT/scripts/seed_dev_fixture.py" --fixture "$FIXTURE"

log "dev database ready: postgresql://devuser:***@127.0.0.1:$HOST_PORT/spotify"

# ── 4. serve ─────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--no-serve" ]]; then
    log "leaving the stack up (docker compose -f $COMPOSE_FILE down) — not starting uvicorn"
    exit 0
fi

log "serving the app at http://127.0.0.1:8765 (Ctrl-C to stop; the database container stays up)"
exec uv run --project "$ROOT" uvicorn spotify_ai.api.main:create_app \
    --factory --host 127.0.0.1 --port 8765
