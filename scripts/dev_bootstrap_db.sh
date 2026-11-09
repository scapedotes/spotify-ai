#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOST_PORT="${DEV_DB_PORT:-5433}"
COMPOSE_FILE="$ROOT/deploy/local/docker-compose.yml"
[[ -f "$COMPOSE_FILE" ]] || COMPOSE_FILE="$ROOT/docker-compose.yml"

DK="docker"
if ! command -v docker >/dev/null 2>&1; then
    DK="/mnt/c/Program Files/Docker/Docker/resources/bin/docker.exe"
fi

echo "==> Starting PostgreSQL container on port $HOST_PORT..."
"$DK" compose -f "$COMPOSE_FILE" up -d db

echo "==> Waiting for database to be ready..."
for _ in $(seq 1 30); do
    if "$DK" exec -i spotify-ai-local-db pg_isready -U spotify -d spotify >/dev/null 2>&1 || \
       "$DK" exec -i spotify-ai-dev-db pg_isready -U devuser -d spotify >/dev/null 2>&1; then
        break
    fi
    sleep 2
done

CONTAINER="$("$DK" ps --filter "name=spotify-ai.*db" --format "{{.Names}}" | head -n1)"
echo "==> Initializing roles, databases, and extensions on container $CONTAINER..."
INIT_SQL="$ROOT/deploy/local/init_db.sql"
if [[ -f "$INIT_SQL" ]]; then
    echo "==> Executing $INIT_SQL directly on container $CONTAINER..."
    "$DK" exec -i "$CONTAINER" psql -U spotify -d spotify < "$INIT_SQL" || \
    "$DK" exec -i "$CONTAINER" psql -U devuser -d spotify < "$INIT_SQL"
else
    echo "==> Falling back to inline role initialization..."
    INLINE_SQL=$(cat <<'EOF'
CREATE EXTENSION IF NOT EXISTS vector;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'spotify') THEN
        CREATE ROLE spotify WITH LOGIN SUPERUSER PASSWORD 'spotify';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'spotify_ai') THEN
        CREATE ROLE spotify_ai WITH LOGIN SUPERUSER PASSWORD 'spotify';
    END IF;
END $$;
EOF
)
    echo "$INLINE_SQL" | "$DK" exec -i "$CONTAINER" psql -U spotify -d spotify || \
    echo "$INLINE_SQL" | "$DK" exec -i "$CONTAINER" psql -U devuser -d spotify
fi

export CLOUD_PROVIDER=aws
export RDS_HOST=127.0.0.1
export RDS_PORT=$HOST_PORT
export RDS_DB=spotify
export RDS_USER=spotify
export RDS_PASSWORD=spotify
export LLM_PROVIDER=proxy
export PROXY_ENDPOINT=http://localhost:4000/v1/chat/completions

echo "==> Bootstrapping base schema..."
uv run --project "$ROOT" python "$ROOT/scripts/bootstrap_schema.py"

echo "==> Applying migrations..."
uv run --project "$ROOT" python "$ROOT/scripts/apply_migrations.py"

echo "==> Local PostgreSQL fixture ready on postgresql://spotify:spotify@127.0.0.1:$HOST_PORT/spotify"
