#!/usr/bin/env bash
# Verify the LLM rails end to end on the app host.  Run as root:
#
#   sudo deploy/aws/verify_llm.sh
#
# Checks, in order:
#   1. the app's runtime-LLM settings endpoint answers (key-authenticated),
#   2. the gateway lists every alias the config declares,
#   3. one real completion per rail: OpenCode Go, Vertex, each strict alias —
#      the strict aliases are allowed to *fall back* to Vertex (that is the
#      documented behaviour when no 9Router is reachable), so a 200 through the
#      fallback still counts, but the source rail is reported,
#   4. switching the chat selection to Vertex and probing it through the app.
#
# Never prints a key: the settings endpoint only returns ``has_key``, and the
# gateway is called with the master key read from the environment file.
set -euo pipefail

APP_ENV="${APP_ENV:-/etc/spotify-ai/app.env}"
LITELLM_ENV="${LITELLM_ENV:-/etc/spotify-ai/litellm.env}"
GATEWAY="${GATEWAY:-http://127.0.0.1:4000}"
APP="${APP:-http://127.0.0.1:8000}"

set -a
# shellcheck disable=SC1090
. "$APP_ENV"
# The gateway's master key lives in its own file, not in app.env.
if [[ -f $LITELLM_ENV ]]; then
  # shellcheck disable=SC1090
  . "$LITELLM_ENV"
fi
set +a

pass=0
fail=0
ok() { printf 'PASS  %s\n' "$*"; pass=$((pass + 1)); }
no() { printf 'FAIL  %s\n' "$*"; fail=$((fail + 1)); }

# ── 1. app settings endpoint ───────────────────────────────────────────────
body="$(curl -sS -m 10 -H "X-API-Key: ${API_KEY:-}" "$APP/api/system/llm" || true)"
case "$body" in
  *'"providers"'*) ok "GET /api/system/llm" ;;
  *) no "GET /api/system/llm -> ${body:0:160}" ;;
esac

# ── 2. gateway alias inventory ─────────────────────────────────────────────
models="$(curl -sS -m 10 -H "Authorization: Bearer ${LITELLM_MASTER_KEY:-}" "$GATEWAY/v1/models" || true)"
required=(spotify-chat spotify-chat-cheap spotify-chat-pro spotify-vertex
  vertex-gemini-3.7-flash vertex-gemini-3.8-flash
  gemini-3.6-strict gemini-3.7-strict gemini-3.8-strict)
for alias in "${required[@]}"; do
  case "$models" in
    *"\"$alias\""*) ok "gateway alias $alias" ;;
    *) no "gateway alias $alias missing" ;;
  esac
done

# ── 3. one completion per alias ────────────────────────────────────────────
# `model` in the response is the alias that actually answered: LiteLLM reports
# the fallback target there, which is how a strict-rail degradation is seen.
probe() {
  local alias="$1" reply
  reply="$(curl -sS -m 45 -H "Authorization: Bearer ${LITELLM_MASTER_KEY:-}" \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"$alias\",\"messages\":[{\"role\":\"user\",\"content\":\"Reply with the single word: ok\"}],\"max_tokens\":8}" \
    "$GATEWAY/v1/chat/completions" || true)"
  case "$reply" in
    *'"content"'*)
      local served
      served="$(printf '%s' "$reply" | sed -n 's/.*"model":"\([^"]*\)".*/\1/p')"
      ok "$alias answered (served by ${served:-$alias})" ;;
    *) no "$alias -> ${reply:0:200}" ;;
  esac
}

probe spotify-chat
probe spotify-vertex
probe gemini-3.6-strict
probe gemini-3.7-strict
probe gemini-3.8-strict

# ── 4. the app can switch and probe its own selection ──────────────────────
switched="$(curl -sS -m 10 -X POST -H "X-API-Key: ${API_KEY:-}" \
  -H 'Content-Type: application/json' \
  -d '{"provider":"litellm","model":"spotify-vertex"}' \
  "$APP/api/system/llm" || true)"
case "$switched" in
  *'"provider"'*) ok "POST /api/system/llm (litellm/spotify-vertex)" ;;
  *) no "POST /api/system/llm -> ${switched:0:200}" ;;
esac

tested="$(curl -sS -m 60 -X POST -H "X-API-Key: ${API_KEY:-}" "$APP/api/system/llm/test" || true)"
case "$tested" in
  *'"ok":true'*|*'"ok": true'*) ok "POST /api/system/llm/test" ;;
  *) no "POST /api/system/llm/test -> ${tested:0:240}" ;;
esac

# Leave the deployment rail active so the next page load is not pinned to a
# test choice.
curl -sS -m 10 -X DELETE -H "X-API-Key: ${API_KEY:-}" "$APP/api/system/llm" >/dev/null || true

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[[ $fail -eq 0 ]]
