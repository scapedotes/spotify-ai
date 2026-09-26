#!/usr/bin/env bash
# CI sequence for spotify-ai.
# Usage: ./scripts/ci.sh [--only <step>] [--skip <step>] [--dry-run]
#
# Steps: format, check, ty, pytest
#
# --dry-run prints commands without running them.
# --only <step>   runs only that step (can repeat).
# --skip <step>   runs everything except that step (can repeat).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

STEPS=(format check ty pytest)
ONLY=()
SKIP=()
DRY_RUN=false

# ── Parse flags ─────────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=true; shift ;;
        --only) ONLY+=("$2"); shift 2 ;;
        --skip) SKIP+=("$2"); shift 2 ;;
        *) echo "Unknown flag: $1"; exit 2 ;;
    esac
done

should_run() {
    local step="$1"
    if [[ ${#ONLY[@]} -gt 0 ]]; then
        for s in "${ONLY[@]}"; do [[ "$s" == "$step" ]] && return 0; done
        return 1
    fi
    for s in "${SKIP[@]}"; do [[ "$s" == "$step" ]] && return 1; done
    return 0
}

run() {
    if $DRY_RUN; then
        echo "[dry-run] $*"
    else
        echo "▶ $*"
        "$@"
    fi
}

# ── Steps ────────────────────────────────────────────────────────────────────
if should_run format; then
    run uv run ruff format --check
fi

if should_run check; then
    run uv run ruff check
fi

if should_run ty; then
    if command -v ty &>/dev/null || uv run which ty &>/dev/null 2>&1; then
        run uv run ty check
    else
        echo "[skip] ty not installed — install with: uv sync --extra dev"
    fi
fi

if should_run pytest; then
    run uv run pytest -v --tb=short
fi

echo ""
echo "══════════════════════════════════════════"
echo "CI passed: ${STEPS[*]}"
echo "══════════════════════════════════════════"
