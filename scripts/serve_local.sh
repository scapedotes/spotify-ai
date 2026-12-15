#!/usr/bin/env bash
# Serve the app locally on http://127.0.0.1:8765 (and 0.0.0.0 so a Windows
# browser can reach it through WSL2's localhost forwarding).
#
# Why this exists: this WSL shell exports LLM_MODEL / GCP_PASSWORD at the
# session level, and a process environment variable always beats `.env` in
# pydantic Settings.  Without pinning them here, the app talks to whatever the
# surrounding agent shell happens to have set and chat fails with
# "Invalid model name passed in model=meta-llama/...".
#
# Usage:
#   bash scripts/serve_local.sh              # foreground uvicorn on :8765
#   PORT=9000 bash scripts/serve_local.sh    # different port
#   RELOAD=1 bash scripts/serve_local.sh     # uvicorn --reload
#
# Requires a local PostgreSQL 18 + pgvector with the app role/database already
# created (see scripts/bootstrap_schema.py / apply_migrations.py / seed_dev_fixture.py).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/.env"
PORT="${PORT:-8765}"

[[ -f "$ENV_FILE" ]] || { echo "serve_local.sh: $ENV_FILE not found" >&2; exit 1; }

# Read one key from .env without echoing it.
envget() {
    local key="$1"
    grep -m1 "^${key}=" "$ENV_FILE" | cut -d= -f2- || true
}

export_if_set() {
    local key="$1"
    local val
    val="$(envget "$key")"
    if [[ -n "$val" ]]; then
        export "${key}=${val}"
    fi
}

# The app's own .env values win over anything the surrounding shell exported.
export_if_set GCP_PASSWORD
export_if_set LLM_PROVIDER
export_if_set LLM_BASE_URL
export_if_set LLM_ENDPOINT
export_if_set LLM_MODEL
export_if_set LLM_API_KEY
export_if_set LLM_FALLBACK_PROVIDER
export_if_set LLM_FALLBACK_BASE_URL
export_if_set LLM_FALLBACK_ENDPOINT
export_if_set LLM_FALLBACK_MODEL
export_if_set LLM_FALLBACK_API_KEY
export_if_set LLM_BACKGROUND_PROVIDER
export_if_set LLM_BACKGROUND_BASE_URL
export_if_set LLM_BACKGROUND_ENDPOINT
export_if_set LLM_BACKGROUND_MODEL
export_if_set LLM_BACKGROUND_API_KEY
export_if_set HINDSIGHT_URL
export_if_set HINDSIGHT_BANK
# Provider rail credentials, shared with the Hermes agent environment.
export_if_set OPENCODE_GO_API_KEY
export_if_set OPENCODE_API_KEY
export_if_set LITELLM_API_KEY
export_if_set NINEROUTER_KEY
export_if_set DEEPSEEK_API_KEY
export_if_set HERMES_API_SERVER_KEY
export_if_set API_SERVER_KEY
export_if_set GOOGLE_APPLICATION_CREDENTIALS
export_if_set VERTEX_CREDENTIALS_PATH
export_if_set CORS_ORIGINS

cd "$ROOT"

if [[ "${RELOAD:-0}" == "1" ]]; then
    exec uv run uvicorn spotify_ai.api.main:create_app --factory \
        --host 0.0.0.0 --port "$PORT" --reload
fi

exec uv run uvicorn spotify_ai.api.main:create_app --factory \
    --host 0.0.0.0 --port "$PORT"
