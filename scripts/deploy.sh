#!/usr/bin/env bash
# One-command deploy for the Cloud Run service (roadmap P0-10).
#
#   scripts/deploy.sh [--tag <tag>] [--skip-smoke] [--skip-jobs]
#
# Builds the image with Cloud Build (the WSL distro has no Docker daemon),
# deploys the revision, waits for it to report Ready, asserts that the running
# image is the one just built, and then runs ``smoke/test_deployed.py`` against
# it.  The stale revision and the dead chat both survived earlier sessions
# because nothing checked after deploying; this script is the check.
#
# It then re-points the Cloud Run Jobs at the new image, because they do not
# follow the service's image by themselves — the first version of them stayed
# pinned to a build from before `spotify-ai job` existed and every execution
# exited 2 on an argparse error, while the service looked perfectly healthy.
#
# Exit codes: 0 = deployed and smoke-tested, 1 = a step failed.

set -euo pipefail

PROJECT="project-a6cd5f66-cb83-4cbd-a21"
REGION="europe-north2"
SERVICE="spotify-ai"
SERVICE_URL="https://spotify-ai-rhstl3e6ra-ma.a.run.app"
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
echo "==> running image: ${image}"

# The tag assertion is the cheapest guard against "deployed" meaning "the old
# revision is still serving".
if [[ "$image" != *":${TAG}" ]]; then
    echo "FAIL: the deployed image is not the one just built (expected tag ${TAG})" >&2
    exit 1
fi

if [[ "$RUN_SMOKE" == true ]]; then
    echo "==> smoke test against ${SERVICE_URL}"
    uv run python smoke/test_deployed.py --tag "$TAG"
fi

# A Cloud Run Job keeps whatever image it was created with, so the jobs have to
# be moved forward deliberately after every deploy.  Schedules are left alone:
# they are stable and re-pointing a cron during a deploy is a needless risk.
if [[ "$RUN_JOBS" == true ]]; then
    echo "==> pointing the Cloud Run Jobs at ${TAG}"
    bash deploy/gcp/jobs.sh --skip-schedules
fi

echo "==> deployed ${SERVICE}:${TAG} and verified"
