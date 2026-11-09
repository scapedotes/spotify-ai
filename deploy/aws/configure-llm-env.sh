#!/usr/bin/env bash
# Point the app at the local LiteLLM gateway, with OpenCode Go as the fallback
# rail.  Idempotent; run as root on the app instance:
#
#   sudo deploy/aws/configure-llm-env.sh
#
# Reads the gateway master key and the OpenCode Go key from
# /etc/spotify-ai/litellm.env (written by litellm/install-litellm.sh) and
# upserts the LLM_* keys in /etc/spotify-ai/app.env.  Restart the app
# afterwards (systemctl restart spotify-ai) — this script does not restart it.
set -euo pipefail

ENV_FILE="${ENV_FILE:-/etc/spotify-ai/app.env}"
LITELLM_ENV="${LITELLM_ENV:-/etc/spotify-ai/litellm.env}"

if [[ $EUID -ne 0 ]]; then echo "run as root (sudo)" >&2; exit 1; fi
if [[ ! -f $LITELLM_ENV ]]; then
  echo "missing $LITELLM_ENV — run litellm/install-litellm.sh first" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
. "$LITELLM_ENV"
set +a

: "${LITELLM_MASTER_KEY:?litellm master key missing}"
: "${OPENCODE_GO_KEY:?opencode go key missing}"

touch "$ENV_FILE"
chmod 600 "$ENV_FILE"

upsert() {
  local key="$1" value="$2"
  if grep -qE "^${key}=" "$ENV_FILE"; then
    # Use a delimiter the values never contain.
    sed -i "s|^${key}=.*|${key}=${value}|" "$ENV_FILE"
  else
    printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
  fi
}

# Primary rail: the local LiteLLM gateway (model aliases live in its config).
upsert LLM_PROVIDER           openai_compatible
upsert LLM_ENDPOINT          http://127.0.0.1:4000/v1/chat/completions
upsert LLM_API_KEY           "$LITELLM_MASTER_KEY"
upsert LLM_MODEL             spotify-chat
upsert LLM_SESSION_ID        spotify-ai

# Secondary rail: OpenCode Go directly, so a gateway outage does not take the
# assistant down.
upsert LLM_FALLBACK_ENDPOINT https://opencode.ai/zen/go/v1/chat/completions
upsert LLM_FALLBACK_API_KEY  "$OPENCODE_GO_KEY"
upsert LLM_FALLBACK_MODEL    glm-5.3-flash

# Background rail: memory extraction and other non-interactive LLM work.  It
# must never default to the app itself — the settings default is
# ``http://127.0.0.1:8000/v1/chat/completions``, and :8000 answers a 302 to the
# HTML login page, so every extraction fails.  Nor may it point at the 9Router
# host directly: that server binds loopback on a different machine.  Same
# gateway as the chat, on the cheap alias.
upsert LLM_BACKGROUND_PROVIDER openai_compatible
upsert LLM_BACKGROUND_ENDPOINT http://127.0.0.1:4000/v1/chat/completions
upsert LLM_BACKGROUND_API_KEY  "$LITELLM_MASTER_KEY"
upsert LLM_BACKGROUND_MODEL    spotify-chat-cheap

# The chat panel's runtime model choice (llm.json) lives on the mounted volume,
# owned by the image's uid 1000, so a container restart keeps it.
install -d -m 0700 -o 1000 -g 1000 /var/lib/spotify-ai/runtime
upsert RUNTIME_DIR /var/lib/spotify-ai/runtime

echo "== /etc/spotify-ai/app.env LLM_* =="
grep -E '^LLM_' "$ENV_FILE" | sed -E 's/^(LLM_[A-Z_]*KEY)=.*/\1=<redacted>/'
