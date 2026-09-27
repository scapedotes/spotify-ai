#!/usr/bin/env bash
# Local Gemini code review for a branch, using Vertex AI (Gemini Enterprise Agent Platform).
#
#   scripts/gemini_review.sh                 # diff of HEAD vs origin/master
#   scripts/gemini_review.sh origin/master   # explicit base ref
#   scripts/gemini_review.sh origin/master gemini-3.1-pro-preview
#
# Same review contract as the CI workflow: .gemini/styleguide.md + GEMINI.md.
# Auth: service-account credentials via Vertex (no API keys — GOOGLE_API_KEY /
# GEMINI_API_KEY break Vertex calls, so they are unset here).
set -euo pipefail

BASE_REF="${1:-origin/master}"
MODEL="${2:-${GEMINI_MODEL:-gemini-3.8-flash}}"

# Overridable so the script is not tied to one machine: export GEMINI_GCP_PROJECT /
# GEMINI_GCP_LOCATION / GEMINI_GCP_CREDENTIALS to point at another project or key.
: "${GEMINI_GCP_PROJECT:=project-a6cd5f66-cb83-4cbd-a21}"
: "${GEMINI_GCP_LOCATION:=global}"
: "${GEMINI_GCP_CREDENTIALS:=${HOME}/.gcp/hermes-vertex.json}"

if ! command -v gemini >/dev/null 2>&1; then
  echo "error: the 'gemini' CLI is not on PATH — install it (npm i -g @google/gemini-cli) or use ~/.local/bin/gemini-vertex" >&2
  exit 1
fi
if [ ! -r "$GEMINI_GCP_CREDENTIALS" ]; then
  echo "error: Vertex credentials not readable at '$GEMINI_GCP_CREDENTIALS' (set GEMINI_GCP_CREDENTIALS)" >&2
  exit 1
fi

unset GOOGLE_API_KEY GEMINI_API_KEY
export GOOGLE_GENAI_USE_VERTEXAI=true
export GOOGLE_CLOUD_PROJECT="$GEMINI_GCP_PROJECT"
export GOOGLE_CLOUD_LOCATION="$GEMINI_GCP_LOCATION"
export GOOGLE_APPLICATION_CREDENTIALS="$GEMINI_GCP_CREDENTIALS"
export GEMINI_CLI_TRUST_WORKSPACE=true

if ! git rev-parse --verify --quiet "$BASE_REF" >/dev/null; then
  echo "error: base ref '$BASE_REF' not found (try: git fetch origin)" >&2
  exit 1
fi

DIFF="$(git diff "$BASE_REF"...HEAD)"
if [ -z "$DIFF" ]; then
  echo "no diff between $BASE_REF and HEAD — nothing to review"
  exit 0
fi

PROMPT="$(cat <<EOF
You are reviewing the pull request below as a senior reviewer for this repository.

Rules: apply .gemini/styleguide.md and GEMINI.md (the project rulebook).
- Prefix every finding with [BLOCKER], [MAJOR], [MINOR] or [QUESTION].
- Cite path:line, describe the concrete failure (the input that produces wrong
  behaviour), and give the minimal fix.
- Do not comment on formatting or lint — ruff and CI enforce those.
- Order findings by severity, group nits, and skip praise. One summary line first.

Diff (${BASE_REF}...HEAD):

${DIFF}
EOF
)"

echo "== Gemini review: ${BASE_REF}...HEAD | model=${MODEL} | $(printf '%s' "$DIFF" | wc -l) diff lines =="
# --approval-mode plan = read-only: the reviewer may read the repo but cannot edit it.
printf '%s' "$PROMPT" | gemini -m "$MODEL" --approval-mode plan -p "Review the pull request described on stdin."
