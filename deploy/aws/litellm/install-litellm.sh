#!/usr/bin/env bash
# Install/upgrade the LiteLLM gateway that fronts the app's LLM rails.
# Idempotent: safe to re-run after a config change or an instance reboot.
#
#   sudo deploy/aws/litellm/install-litellm.sh [/opt/spotify-ai/deploy/aws/litellm]
#
# What it does
#   1. adds a 1 GB swapfile (the t4g.medium shares RAM with the app, Postgres
#      client pool and the hindsight container),
#   2. reads the OpenCode Go key from SSM Parameter Store (SecureString) so the
#      key never appears in a command line or in CloudTrail command output,
#   3. reads the optional 9Router key from SSM as well; when it is absent the
#      strict aliases still load and simply fall back to Vertex at request time,
#   4. wires Vertex AI to the service account the app already uses
#      (/etc/spotify-ai/google.json) and to the project/location from app.env,
#   5. writes /etc/spotify-ai/litellm.env (0600) with the keys, the Vertex
#      coordinates and a master key,
#   6. (re)starts the `spotify-litellm` container on 127.0.0.1:4000,
#   7. waits for /v1/models to answer 200 and prints the model aliases.
#
# The app talks to this gateway via LLM_BASE_URL=http://127.0.0.1:4000/v1 and
# falls back to OpenCode Go directly when the container is down.

set -euo pipefail

CONF_DIR="${1:-/opt/spotify-ai/deploy/aws/litellm}"
ENV_FILE=/etc/spotify-ai/litellm.env
APP_ENV="${APP_ENV:-/etc/spotify-ai/app.env}"
PARAM_NAME="${OPENCODE_GO_PARAM:-/spotify-ai/opencode-go-key}"
NINEROUTER_PARAM="${NINEROUTER_PARAM:-/spotify-ai/ninerouter-key}"
REGION="${AWS_REGION:-eu-north-1}"
IMAGE="${LITELLM_IMAGE:-ghcr.io/berriai/litellm:main-latest}"
NAME=spotify-litellm
MEM_LIMIT="${LITELLM_MEM:-640m}"
VERTEX_CREDENTIALS_HOST="${VERTEX_CREDENTIALS_HOST:-/etc/spotify-ai/google.json}"
VERTEX_CREDENTIALS_IN_CONTAINER=/etc/spotify-ai/google.json

log() { printf '==> %s\n' "$*"; }

if [[ $EUID -ne 0 ]]; then
  echo "run as root (sudo)" >&2
  exit 1
fi

# ── 1. swap ────────────────────────────────────────────────────────────────
if ! swapon --show | grep -q /swapfile; then
  log "creating 1G swapfile"
  fallocate -l 1G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
else
  log "swap already present"
fi

# ── 2. credentials ─────────────────────────────────────────────────────────
ocg_key="$(aws ssm get-parameter --region "$REGION" --name "$PARAM_NAME" \
  --with-decryption --query Parameter.Value --output text)"
if [[ -z "$ocg_key" || "$ocg_key" == "None" ]]; then
  echo "could not read $PARAM_NAME from SSM" >&2
  exit 1
fi

# Optional: the strict rails proxy through the operator's 9Router.  A missing
# parameter is not an error — the config's fallbacks send those aliases to
# Vertex instead.
ninerouter_key="$(aws ssm get-parameter --region "$REGION" --name "$NINEROUTER_PARAM" \
  --with-decryption --query Parameter.Value --output text 2>/dev/null || true)"
if [[ "$ninerouter_key" == "None" ]]; then ninerouter_key=""; fi
if [[ -n "$ninerouter_key" ]]; then
  log "9Router key found; strict rails enabled"
else
  log "no 9Router key at $NINEROUTER_PARAM; strict rails will fall back to Vertex"
fi

# Vertex coordinates: app.env is authoritative (configure-llm-env.sh writes it
# from the same values the app itself uses), environment variables override.
vertex_project="${VERTEX_PROJECT:-}"
vertex_location="${VERTEX_LOCATION:-}"
# The strict rails' base URL is also deployment-specific (a loopback 9Router, or
# the reverse tunnel at 127.0.0.1:20130), so app.env/SSM wins over the default.
ninerouter_base="${NINEROUTER_BASE_URL:-}"
if [[ -f $APP_ENV ]]; then
  [[ -n "$vertex_project" ]] || vertex_project="$(grep '^GCP_VERTEXAI_PROJECT_ID=' "$APP_ENV" | cut -d= -f2- || true)"
  [[ -n "$vertex_location" ]] || vertex_location="$(grep '^GCP_VERTEXAI_LOCATION=' "$APP_ENV" | cut -d= -f2- || true)"
  [[ -n "$ninerouter_base" ]] || ninerouter_base="$(grep '^NINEROUTER_BASE_URL=' "$APP_ENV" | cut -d= -f2- || true)"
fi
ninerouter_base="${ninerouter_base:-http://127.0.0.1:20128/v1}"
if [[ -z "$vertex_project" || -z "$vertex_location" ]]; then
  echo "missing Vertex project/location: set GCP_VERTEXAI_* in $APP_ENV" >&2
  exit 1
fi
if [[ ! -f $VERTEX_CREDENTIALS_HOST ]]; then
  echo "missing Vertex service account at $VERTEX_CREDENTIALS_HOST" >&2
  exit 1
fi

install -d -m 0700 /etc/spotify-ai
if [[ -f $ENV_FILE ]] && grep -q '^LITELLM_MASTER_KEY=' "$ENV_FILE"; then
  master="$(grep '^LITELLM_MASTER_KEY=' "$ENV_FILE" | cut -d= -f2-)"
else
  master="sk-$(head -c 24 /dev/urandom | base64 | tr -dc 'a-zA-Z0-9' | head -c 32)"
fi

umask 077
cat > "$ENV_FILE" <<EOF
# Managed by deploy/aws/litellm/install-litellm.sh — do not edit by hand.
OPENCODE_GO_KEY=$ocg_key
LITELLM_MASTER_KEY=$master
NINEROUTER_API_KEY=$ninerouter_key
NINEROUTER_BASE_URL=$ninerouter_base
VERTEX_CREDENTIALS=$VERTEX_CREDENTIALS_IN_CONTAINER
VERTEX_PROJECT=$vertex_project
VERTEX_LOCATION=$vertex_location
EOF
chmod 600 "$ENV_FILE"
log "wrote $ENV_FILE"

# ── 3. config ──────────────────────────────────────────────────────────────
if [[ ! -f $CONF_DIR/config.yaml ]]; then
  echo "missing $CONF_DIR/config.yaml (sync the repo first)" >&2
  exit 1
fi

# ── 4. container ───────────────────────────────────────────────────────────
docker rm -f "$NAME" >/dev/null 2>&1 || true
log "starting $NAME ($IMAGE)"
docker run -d --name "$NAME" \
  --restart unless-stopped \
  --network host \
  --memory "$MEM_LIMIT" \
  --env-file "$ENV_FILE" \
  -e LITELLM_LOG="${LITELLM_LOG:-INFO}" \
  -v "$CONF_DIR/config.yaml:/app/config.yaml:ro" \
  -v "$VERTEX_CREDENTIALS_HOST:$VERTEX_CREDENTIALS_IN_CONTAINER:ro" \
  "$IMAGE" \
  --config /app/config.yaml --port 4000 --host 127.0.0.1 --num_workers 1 >/dev/null

# ── 5. readiness ───────────────────────────────────────────────────────────
for i in $(seq 1 45); do
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 3 \
    -H "Authorization: Bearer $master" http://127.0.0.1:4000/v1/models || true)"
  if [[ "$code" == "200" ]]; then
    log "gateway ready (attempt $i)"
    curl -s -H "Authorization: Bearer $master" http://127.0.0.1:4000/v1/models \
      | python3 -c 'import json,sys; print("aliases:", sorted(m["id"] for m in json.load(sys.stdin)["data"]))'
    free -m | head -2
    exit 0
  fi
  sleep 2
done

echo "gateway did not become ready; last logs:" >&2
docker logs --tail 40 "$NAME" >&2 || true
exit 1
