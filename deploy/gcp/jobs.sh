#!/usr/bin/env bash
# Background work as Cloud Run Jobs + Cloud Scheduler (roadmap P0-4).
#
#   deploy/gcp/jobs.sh [--skip-schedules]
#
# Replaces the in-process asyncio schedulers, which with minScale=0 only ticked
# while an instance happened to be alive (KI-004).  Each learning job becomes a
# Cloud Run Job running `spotify-ai job <name>` from the same image as the
# service, plus a Cloud Scheduler trigger that runs it on a cron.
#
# Idempotent: jobs and schedules are created if missing and updated otherwise, so
# this is safe to run after every deploy (the jobs have to follow the image tag).
#
# Exit codes: 0 = jobs and schedules in place, 1 = a step failed.
set -euo pipefail

PROJECT="project-fd9154a1-b4b1-47b5-8d2"
REGION="europe-north2"
# Cloud Scheduler has no europe-north2 location; the trigger only calls the API,
# so any nearby location works.
SCHEDULER_LOCATION="europe-west1"
SCHEDULER_TIMEZONE="Europe/Stockholm"
SERVICE="spotify-ai"
RUNTIME_SA="spotify-ai-run@${PROJECT}.iam.gserviceaccount.com"
SCHEDULER_SA="spotify-ai-scheduler@${PROJECT}.iam.gserviceaccount.com"
NETWORK="default"
SUBNET="default"
VPC_EGRESS="private-ranges-only"

# job : cron : what it does
JOBS=(
    "ingest:*/30 * * * *:new plays, likes and library rows every 30 minutes"
    "enrich:0 * * * *:enrichment pass every hour"
    "taste:0 4 * * *:rebuild the taste model nightly"
    "snapshots:30 4 * * *:roll the period into a snapshot nightly"
    "vibe-backfill:15 * * * *:embed played tracks still missing a vibe vector (roadmap B-10)"
    "digest:0 7 * * 1:the weekly digest to the owner's channel (roadmap G-4)"
    "discover:0 6 * * *:build today's Discover Daily list from recent listening (roadmap G-1)"
    "drift-notify:0 8 * * 1:tell the owner when their listening drift passes the threshold, unless muted (roadmap G-5)"
    "archive:0 5 * * 1:catch each weekly/rolling playlist before Spotify rotates it (roadmap G-2)"
    "cost:0 6 * * *:check the month's spend and fire the 50/80/100 % budget alerts (roadmap H-8)"
)

SKIP_SCHEDULES=false
[[ "${1:-}" == "--skip-schedules" ]] && SKIP_SCHEDULES=true

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

IMAGE="$(gcloud run services describe "$SERVICE" --project="$PROJECT" --region="$REGION" \
    --format='value(spec.template.spec.containers[0].image)')"
echo "==> image: ${IMAGE##*/}"

# ── Environment: exactly what the service runs with ─────────────────────────
ENV_FILE="$(mktemp)"
SECRETS="$(gcloud run services describe "$SERVICE" --project="$PROJECT" --region="$REGION" --format=json \
    | python3 "$PROJECT_ROOT/deploy/gcp/extract_service_env.py" --secrets)"
gcloud run services describe "$SERVICE" --project="$PROJECT" --region="$REGION" --format=json \
    | python3 "$PROJECT_ROOT/deploy/gcp/extract_service_env.py" --env-file "$ENV_FILE"
# Never echo the spec: it names secrets, and the names are the only part that
# matters to a reader anyway.
echo "==> $(grep -c ':' "$ENV_FILE") plain env vars, $(python3 -c "import sys;print(len(sys.argv[1].split(',')))" "$SECRETS") secret-backed"

# ── Jobs ────────────────────────────────────────────────────────────────────
for ENTRY in "${JOBS[@]}"; do
    IFS=':' read -r JOB CRON WHAT <<<"$ENTRY"
    NAME="spotify-ai-${JOB}"
    if gcloud run jobs describe "$NAME" --project="$PROJECT" --region="$REGION" >/dev/null 2>&1; then
        ACTION=update
    else
        ACTION=create
    fi
    echo "==> ${ACTION} ${NAME}  (spotify-ai job ${JOB})"
    gcloud run jobs "$ACTION" "$NAME" \
        --project="$PROJECT" \
        --region="$REGION" \
        --image="$IMAGE" \
        --command=spotify-ai \
        --args="job,${JOB}" \
        --service-account="$RUNTIME_SA" \
        --env-vars-file="$ENV_FILE" \
        --set-secrets="$SECRETS" \
        --tasks=1 \
        --parallelism=1 \
        --max-retries=1 \
        --task-timeout=3600 \
        --cpu=2 \
        --memory=2Gi \
        --network="$NETWORK" \
        --subnet="$SUBNET" \
        --vpc-egress="$VPC_EGRESS" \
        --quiet \
        --format='value(metadata.name)'
done
rm -f "$ENV_FILE"

if [[ "$SKIP_SCHEDULES" == true ]]; then
    echo "==> schedules skipped"
    exit 0
fi

# ── Schedules ───────────────────────────────────────────────────────────────
gcloud services enable cloudscheduler.googleapis.com --project="$PROJECT" --quiet

if ! gcloud iam service-accounts describe "$SCHEDULER_SA" --project="$PROJECT" >/dev/null 2>&1; then
    gcloud iam service-accounts create spotify-ai-scheduler \
        --project="$PROJECT" \
        --display-name="Cloud Scheduler to Cloud Run Jobs" \
        --quiet
fi
gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:${SCHEDULER_SA}" --role="roles/run.invoker" \
    --condition=None --quiet >/dev/null
gcloud iam service-accounts add-iam-policy-binding "$RUNTIME_SA" \
    --project="$PROJECT" --member="serviceAccount:${SCHEDULER_SA}" \
    --role="roles/iam.serviceAccountUser" --quiet >/dev/null

for ENTRY in "${JOBS[@]}"; do
    IFS=':' read -r JOB CRON WHAT <<<"$ENTRY"
    NAME="spotify-ai-${JOB}"
    if gcloud scheduler jobs describe "$NAME" --location="$SCHEDULER_LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
        ACTION=update
    else
        ACTION=create
    fi
    echo "==> ${ACTION} schedule ${NAME}  (${CRON} ${SCHEDULER_TIMEZONE})"
    gcloud scheduler jobs "$ACTION" http "$NAME" \
        --project="$PROJECT" \
        --location="$SCHEDULER_LOCATION" \
        --schedule="$CRON" \
        --time-zone="$SCHEDULER_TIMEZONE" \
        --uri="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT}/jobs/${NAME}:run" \
        --http-method=POST \
        --oauth-service-account-email="$SCHEDULER_SA" \
        --oauth-token-scope="https://www.googleapis.com/auth/cloud-platform" \
        --attempt-deadline=1800s \
        --description="$WHAT" \
        --quiet \
        --format='value(name)'
done

echo
gcloud run jobs list --project="$PROJECT" --region="$REGION" --format='table(metadata.name.basename())'
gcloud scheduler jobs list --location="$SCHEDULER_LOCATION" --project="$PROJECT" \
    --format='table(name.basename(), schedule, state)'
