#!/usr/bin/env bash
# CI sequence for spotify-ai — the local mirror of .github/workflows/tests.yml.
# Usage: ./scripts/ci.sh [--only <step>] [--skip <step>] [--dry-run]
#
# Steps: format, check, ty, pytest, e2e, scan
#
# Steps mirror the workflow so that a green run here means the workflow would be
# green on a runner.  `scan` is the image-hygiene scan (roadmap I-6): pinned base
# images, no secrets in the build context or in git history, the Dockerfile
# misconfiguration checks, and a vulnerability scan of the pinned base images.
# It skips (with its reason) when trivy is not installed; in CI the same step is
# strict, so a scanner that cannot run fails the job instead of passing quietly.
#
# Install the same environment first:
#
#   uv sync --extra aws --extra oracle --extra gcp --extra alibaba --extra ai
#
# A bare `uv sync` leaves ~115 tests unable to import their SDKs, and
# `--all-extras` drags in the CUDA torch stack for a package the suite never
# imports (KI-013).  That matters more than usual: no Actions job in this
# repository has ever started — each run is refused before its first step with
# "recent account payments have failed or your spending limit needs to be
# increased" (KI-013), so this script is currently the only way to run the gates
# that CI is supposed to run.
#
# --dry-run prints commands without running them.
# --only <step>   runs only that step (can repeat).
# --skip <step>   runs everything except that step (can repeat).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

STEPS=(format check ty pytest e2e scan)
ONLY=()
SKIP=()
DRY_RUN=false

# ── I-3: the two properties of the pytest step, in one place ────────────────
# The offline suite (everything but the browser suites) has a 5-minute budget on
# the roadmap, and coverage has a floor.  Both are enforced by
# scripts/offline_suite_budget.py, which is also the thing that measures them, so
# this script and CI cannot disagree about what "the offline suite" means.
#
# The floor is a *floor*, not a target to grow: 65 % sits under the last
# recorded repo-wide reading (71 %, docs/PROGRESS.md).  Raise it deliberately,
# in the open, when the reading has earned it.
SUITE_BUDGET_S="${SUITE_BUDGET_S:-300}"
COVERAGE_TARGET="${COVERAGE_TARGET:-65}"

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
    # The unit/integration suite: tests/e2e has its own step, as it has its own
    # job in the workflow (it needs a browser and a live server).
    #
    # The three other names in the harness's ignore list are Playwright modules
    # that today live *inside* tests/e2e (already excluded), so those ignores are
    # no-ops — kept verbatim so this selection stays the one the campaign driver
    # verifies.  tests/test_offline_suite_budget.py proves each entry is either
    # real or redundant rather than trusting the list.
    #
    # I-3 replaced the bare pytest call with the budget harness: it runs exactly
    # this selection, times it, and fails over 300 s or under the coverage floor.
    run uv run python scripts/offline_suite_budget.py \
        --budget "$SUITE_BUDGET_S" --cov-target "$COVERAGE_TARGET"
fi

if should_run e2e; then
    # Skips with a reason when Chromium or the database is missing; the workflow
    # installs Chromium first so it runs for real there.
    run uv run pytest -q --tb=short tests/e2e
fi

if should_run scan; then
    # Image hygiene (roadmap I-6): the repository's static checks, the secret
    # scan of the build context and of git history, the Dockerfile
    # misconfiguration checks, and a vulnerability scan of the pinned base
    # images.  `--strict` is implied by $CI, so a masquerading skip fails there.
    run uv run python scripts/image_scan.py
fi

echo ""
echo "══════════════════════════════════════════"
echo "CI passed: ${STEPS[*]}"
echo "══════════════════════════════════════════"
