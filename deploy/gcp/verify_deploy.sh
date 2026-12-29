#!/usr/bin/env bash
# A-5's post-deploy assertions (roadmap A-5, KI-002, KI-021).
#
#   deploy/gcp/verify_deploy.sh [--tag <short-sha>] [--url <service-url>]
#
# `scripts/deploy.sh` calls this unconditionally, after the revision reports
# Ready and before the Cloud Run Jobs are re-pointed, so a deploy cannot be
# called green while any of A-5's three acceptance criteria is false:
#
#   1. `gcloud run services describe … --format=value(…image)` ends with HEAD's
#      short SHA.  KI-002: the deployed revision carried a tag that named no
#      commit in this repository, and nothing noticed for ten hours.
#   2. `GET /favicon.ico` answers **307** (the route redirects to the declared
#      `/static/favicon.svg`).  The stale revision answered 404.
#   3. the deployed `/static/chat.js` contains its fix marker, the literal
#      `failed to handle SSE event`.  The stale revision's renderer contained 0
#      occurrences — the repaired chat engine was not what users got.
#
# The service stays behind Cloud Run IAM, so the HTTP checks carry an identity
# token minted for the service URL; an anonymous request never reaches the
# container at all (403 at the edge), which would measure the wrong thing.
#
# Read-only and idempotent: it deploys nothing, writes nothing outside a
# temporary file, and answers the same way when run twice.
#
# Exit codes: 0 = every assertion passed, 1 = at least one failed (or the
# token/describe call could not be made), 2 = bad usage.

set -euo pipefail

PROJECT="project-fd9154a1-b4b1-47b5-8d2"
REGION="europe-north2"
SERVICE="spotify-ai"
SERVICE_URL="https://spotify-ai-rhstl3e6ra-ma.a.run.app"

#: A-5's favicon criterion, verbatim: the redirect, not a followed page.
EXPECTED_FAVICON_STATUS=307
FAVICON_PATH="/favicon.ico"

#: The fix marker KI-002 measured as absent from the stale chat.js.
CHAT_JS_PATH="/static/chat.js"
CHAT_JS_FIX_MARKER="failed to handle SSE event"

TAG=""
URL="$SERVICE_URL"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --tag) TAG="$2"; shift 2 ;;
        --url) URL="$2"; shift 2 ;;
        *) echo "Unknown flag: $1" >&2; exit 2 ;;
    esac
done

URL="${URL%/}"

if [[ -z "$TAG" ]]; then
    TAG="$(git rev-parse --short HEAD)"
fi

FAILURES=0

check() {
    # check <name> <ok:true|false> [detail]
    local name="$1" ok="$2" detail="${3:-}"
    if [[ "$ok" == true ]]; then
        echo "PASS  ${name}${detail:+ — ${detail}}"
    else
        echo "FAIL  ${name}${detail:+ — ${detail}}"
        FAILURES=$((FAILURES + 1))
    fi
}

# ── 1. the running image is the tag that was just built ──────────────────────
image=""
if image="$(gcloud run services describe "$SERVICE" \
        --project="$PROJECT" --region="$REGION" \
        --format='value(spec.template.spec.containers[0].image)' 2>/dev/null)"; then
    running_tag="${image##*:}"
    check "deployed image tag matches HEAD's short SHA" \
        "$([[ "$running_tag" == "$TAG" ]] && echo true || echo false)" \
        "running ${image} (tag ${running_tag:-<none>}), expected tag ${TAG}"
else
    check "deployed image tag matches HEAD's short SHA" false \
        "gcloud run services describe failed for ${SERVICE} in ${REGION}"
fi

# ── the identity token every HTTP check needs ────────────────────────────────
token=""
if ! token="$(gcloud auth print-identity-token --audiences="$URL" 2>/dev/null)"; then
    echo "FAIL  could not mint an identity token for ${URL} — run 'gcloud auth login'" >&2
    exit 1
fi
if [[ -z "$token" ]]; then
    echo "FAIL  gcloud returned an empty identity token for ${URL}" >&2
    exit 1
fi

# ── 2. /favicon.ico answers 307 ──────────────────────────────────────────────
favicon_status="$(curl -s -o /dev/null -w '%{http_code}' \
    -H "Authorization: Bearer ${token}" "${URL}${FAVICON_PATH}" || echo 000)"
check "GET /favicon.ico answers 307" \
    "$([[ "$favicon_status" == "$EXPECTED_FAVICON_STATUS" ]] && echo true || echo false)" \
    "HTTP ${favicon_status}, expected ${EXPECTED_FAVICON_STATUS}"

# ── 3. the deployed chat.js carries its fix marker ───────────────────────────
chat_js="$(mktemp)"
trap 'rm -f "$chat_js"' EXIT
chat_js_status="$(curl -s -o "$chat_js" -w '%{http_code}' \
    -H "Authorization: Bearer ${token}" "${URL}${CHAT_JS_PATH}" || echo 000)"
chat_js_bytes="$(wc -c < "$chat_js" | tr -d ' ')"
chat_js_marker_count="$(grep -c -- "$CHAT_JS_FIX_MARKER" "$chat_js" || true)"
check "the deployed chat.js contains its fix marker" \
    "$([[ "$chat_js_status" == "200" && "${chat_js_marker_count:-0}" -ge 1 ]] \
        && echo true || echo false)" \
    "HTTP ${chat_js_status}, ${chat_js_bytes} bytes, ${chat_js_marker_count:-0} occurrence(s) of '${CHAT_JS_FIX_MARKER}'"

if (( FAILURES > 0 )); then
    echo "" >&2
    echo "${FAILURES} A-5 assertion(s) failed against ${URL} (expected tag ${TAG})." >&2
    echo "The deployed revision is stale or broken; A-5 is not satisfied." >&2
    exit 1
fi

echo ""
echo "all A-5 assertions passed against ${URL} (tag ${TAG})"
