#!/usr/bin/env bash
# Install/upgrade the LiteLLM gateway that fronts OpenCode Go for the Spotify AI
# app.  Idempotent: safe to re-run after a config change or an instance reboot.
#
#   sudo deploy/aws/litellm/install-litellm.sh [/opt/spotify-ai/deploy/aws/litellm]
#
# What it does
#   1. adds a 1 GB swapfile (the t4g.small has 2 GB RAM shared with the app,
#      Postgres client pool and the hindsight container),
#   2. reads the OpenCode Go key from SSM Parameter Store (SecureString) so the
#      key never appears in a command line or in CloudTrail command output,
#   3. writes /etc/spotify-ai/litellm.env (0600) with the key + a master key,
#   4. (re)starts the `spotify-litellm` container on 127.0.0.1:4000,
#   5. waits for /v1/models to answer 200 and prints the model aliases.
#
# The app talks to this gateway via LLM_BASE_URL=http://127.0.0.1:4000/v1 and
# falls back to OpenCode Go directly when the container is down.

set -euo pipefail

CONF_DIR="${1:-/opt/spotify-ai/deploy/aws/litellm}"
ENV_FILE=/etc/spotify-ai/litellm.env
PARAM_NAME="${OPENCODE_GO_PARAM:-/spotify-ai/opencode-go-key}"
REGION="${AWS_REGION:-eu-north-1}"
IMAGE="${LITELLM_IMAGE:-ghcr.io/berriai/litellm:main-latest}"
NAME=spotify-litellm
MEM_LIMIT="${LITELLM_MEM:-640m}"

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
  "$IMAGE" \
  --config /app/config.yaml --port 4000 --host 127.0.0.1 --num_workers 1 >/dev/null

# ── 5. readiness ───────────────────────────────────────────────────────────
for i in $(seq 1 45); do
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 3 \
    -H "Authorization: Bearer $master" http://127.0.0.1:4000/v1/models || true)"
  if [[ "$code" == "200" ]]; then
    log "gateway ready (attempt $i)"
    curl -s -H "Authorization: Bearer $master" http://127.0.0.1:4000/v1/models \
      | python3 -c 'import json,sys; print("aliases:", [m["id"] for m in json.load(sys.stdin)["data"]])'
    free -m | head -2
    exit 0
  fi
  sleep 2
done

echo "gateway did not become ready; last logs:" >&2
docker logs --tail 40 "$NAME" >&2 || true
exit 1
