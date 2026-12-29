#!/usr/bin/env bash
# One-command deploy for the Cloud Run service (roadmap P0-10).
#
#   scripts/deploy.sh [--tag <tag>] [--skip-smoke] [--skip-jobs]
#
# Builds the image with Cloud Build (the WSL distro has no Docker daemon),
# deploys the revision, waits for it to report Ready, asserts that the running
# image is the one just built, runs `deploy/gcp/verify_deploy.sh` (A-5: the
# image tag ends with HEAD's short SHA, /favicon.ico answers 307, and the
# deployed chat.js carries its fix marker — unconditionally, no flag skips it),
# and then runs ``smoke/test_deployed.py`` against it.  The stale revision and
# the dead chat both survived earlier sessions because nothing checked after
# deploying; this script is the check.
#
# It then re-points the Cloud Run Jobs at the new image, because they do not
# follow the service's image by themselves — the first version of them stayed
# pinned to a build from before `spotify-ai job` existed and every execution
# exited 2 on an argparse error, while the service looked perfectly healthy.
#
# Exit codes: 0 = deployed and smoke-tested, 1 = a step failed.
#
# No step may continue past a failure: the smoke test's exit code is checked
# explicitly (set -e does not reliably fire on the last command of a compound
# statement), so a stale or broken revision fails the deploy with its reason.

set -euo pipefail

PROJECT="project-fd9154a1-b4b1-47b5-8d2"
REGION="europe-north2"
SERVICE="spotify-ai"
READY_TIMEOUT_S=900

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

TAG=""
RUN_SMOKE=true
RUN_JOBS=true
while [[ $# -gt 0 ]]; do
    case "$1" in
        --tag) TAG="$2"; shift 2 ;;
        --skip-smoke) RUN_SMOKE=false; shift ;;
        --skip-jobs) RUN_JOBS=false; shift ;;
        *) echo "Unknown flag: $1" >&2; exit 2 ;;
    esac
done

if [[ -z "$TAG" ]]; then
    TAG="$(git rev-parse --short HEAD)"
fi

# ── Pre-flight: refuse to ship a tag that is not HEAD ────────────────────────
# A --tag pointing anywhere other than the checked-out commit is how a stale
# image gets "deployed" while the log says green.  This check is bash-only
# (no gcloud call) so it is provable offline: run the repository's
# tests/test_deploy_smoke_assertions.py, which drives this exact logic through
# a bash shim, for both the passing and the deliberately-stale case.
if [[ -n "$(git branch --show-current 2>/dev/null)" ]] \
    && ! git merge-base --is-ancestor "$TAG" HEAD 2>/dev/null; then
    echo "FAIL: pre-flight revision check — --tag ${TAG} is not an ancestor of" >&2
    echo "      HEAD $(git rev-parse --short HEAD); refusing to build or deploy" >&2
    echo "      a tag the working tree does not describe.  Pass --tag" >&2
    echo "      \"$(git rev-parse --short HEAD)\" or commit first." >&2
    exit 1
fi

if [[ -n "$(git status --porcelain)" ]]; then
    echo "warning: the working tree has uncommitted changes;" >&2
    echo "         the image tag ${TAG} will not describe everything it contains." >&2
fi

echo "==> building and deploying ${SERVICE}:${TAG}"
gcloud builds submit \
    --project="$PROJECT" \
    --config deploy/gcp/cloudbuild.yaml \
    --substitutions="_TAG=${TAG}" \
    .

echo "==> waiting for the revision to become Ready (max ${READY_TIMEOUT_S}s)"
deadline=$((SECONDS + READY_TIMEOUT_S))
while :; do
    status="$(gcloud run services describe "$SERVICE" --project="$PROJECT" \
        --region="$REGION" --format='value(status.conditions[0].status)' 2>/dev/null || echo unknown)"
    if [[ "$status" == "True" ]]; then
        break
    fi
    if (( SECONDS > deadline )); then
        echo "FAIL: the service was not Ready within ${READY_TIMEOUT_S}s (last status: ${status})" >&2
        exit 1
    fi
    sleep 10
done

image="$(gcloud run services describe "$SERVICE" --project="$PROJECT" \
    --region="$REGION" --format='value(spec.template.spec.containers[0].image)')"
SERVICE_URL="$(gcloud run services describe "$SERVICE" --project="$PROJECT" \
    --region="$REGION" --format='value(status.url)')"
if [[ -z "$SERVICE_URL" ]]; then
    echo "FAIL: could not resolve the Cloud Run service URL" >&2
    exit 1
fi
echo "==> running image: ${image}"
echo "==> service URL: ${SERVICE_URL}"

# The tag assertion is the cheapest guard against "deployed" meaning "the old
# revision is still serving".
if [[ "$image" != *":${TAG}" ]]; then
    echo "FAIL: the deployed image is not the one just built (expected tag ${TAG})" >&2
    exit 1
fi

# A-5's assertions, run automatically and unconditionally — no flag skips them.
# The inline tag check above stays (it fails before any HTTP call and its
# behaviour is pinned offline); this adds the two criteria a tag alone cannot
# prove: the favicon redirect and the fix marker in the deployed chat.js.
if ! bash deploy/gcp/verify_deploy.sh --tag "$TAG" --url "$SERVICE_URL"; then
    echo "FAIL: deploy/gcp/verify_deploy.sh's A-5 assertions failed against" >&2
    echo "      ${SERVICE_URL}. The revision is stale or broken; the deploy is" >&2
    echo "      not green and the Cloud Run Jobs are left where they are." >&2
    exit 1
fi

if [[ "$RUN_SMOKE" == true ]]; then
    echo "==> smoke test against ${SERVICE_URL}"
    if ! uv run python smoke/test_deployed.py --tag "$TAG" --url "$SERVICE_URL"; then
        echo "FAIL: smoke/test_deployed.py reported failures against ${SERVICE_URL}." >&2
        echo "      The deployed revision is stale or broken; see the FAIL lines above." >&2
        exit 1
    fi
fi

# A Cloud Run Job keeps whatever image it was created with, so the jobs have to
# be moved forward deliberately after every deploy.  Schedules are left alone:
# they are stable and re-pointing a cron during a deploy is a needless risk.
if [[ "$RUN_JOBS" == true ]]; then
    echo "==> pointing the Cloud Run Jobs at ${TAG}"
    bash deploy/gcp/jobs.sh --skip-schedules
fi

echo "==> deployed ${SERVICE}:${TAG} and verified"
