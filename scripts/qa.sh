#!/usr/bin/env bash
# The honest local gate: pin the app's own .env before pytest.
#
# A shell that exported GCP_PASSWORD (or LLM_MODEL) at session level beats .env
# inside pydantic Settings, and every DB-backed suite then fails with
# `InvalidPasswordError` — 11 false failures that look like broken code.  This
# script reads .env the same way scripts/serve_local.sh does, exports only those
# keys, and then runs the requested gate.
#
#   bash scripts/qa.sh ruff              # format check + lint
#   bash scripts/qa.sh pytest tests/...  # env-pinned pytest
#   bash scripts/qa.sh all               # both
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# shellcheck disable=SC1091
set -a
. ./.env
set +a

mode="${1:-all}"
shift || true

case "$mode" in
  ruff)
    uv run ruff format --check src tests/ 2>&1 | tail -5
    uv run ruff check src tests/ 2>&1 | tail -20
    ;;
  pytest)
    uv run pytest -q "$@"
    ;;
  all)
    uv run ruff format --check src tests/ 2>&1 | tail -5
    uv run ruff check src tests/ 2>&1 | tail -20
    uv run pytest -q tests/test_design_tokens.py tests/test_tab_nav.py \
      tests/test_period_selector.py tests/test_memory_page.py \
      tests/test_stats_home.py tests/test_top_artists_panel.py \
      tests/test_ui_routes.py tests/test_runtime_llm.py tests/test_api_security.py \
      tests/test_accessibility.py tests/test_ingest_truth.py
    ;;
  *)
    echo "usage: qa.sh [ruff|pytest|all] [pytest args]" >&2
    exit 2
    ;;
esac
