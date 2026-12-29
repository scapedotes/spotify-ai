#!/usr/bin/env bash
# H-5 — Cloud SQL start/stop for the live instance, guarded against the jobs.
#
#   deploy/gcp/cloudsql_schedule.sh status
#   deploy/gcp/cloudsql_schedule.sh check [--window HH:MM-HH:MM]
#   deploy/gcp/cloudsql_schedule.sh stop
#   deploy/gcp/cloudsql_schedule.sh start
#
# WHY THIS SCRIPT IS THE *GUARD* AND NOT AN ACTIVE SCHEDULE
# --------------------------------------------------------
# H-5 offered two ways to make the instance cheaper in place: a smaller tier
# and/or an activation-policy schedule that stops it overnight.  The schedule
# half only makes sense if there is a window with no scheduled work in it, and
# `deploy/gcp/jobs.sh` says there is not: `ingest` runs `*/30 * * * *` and
# `enrich` runs `0 * * * *`, so the database is touched at :00 and :30 of every
# hour, all day.  A `learning_runs.status='error'` row from a stopped window is
# exactly what A-9 alerts on, so an overnight stop would wake the owner every
# night — the failure mode the roadmap's H-5 *Why* column names.
#
# `check` therefore reads the *live* Cloud Scheduler jobs, feeds their crons to
# `scripts/cloudsql_quiet_window.py`, and refuses (exit 2) a window that would
# skip a job.  On 2026-09-29 it found a longest quiet gap of 29 minutes, i.e. no
# window long enough to be worth stopping for; the cheaper setting chosen was the
# tier alone (`db-g1-small` → `db-f1-micro`), applied by one `gcloud sql instances
# patch`.  `stop`/`start` stay here so an operator has the operation as a script
# rather than a hand-run command, but nothing calls them on a timer.
#
# The tier change is undone with:
#   gcloud sql instances patch spotify-ai-db --tier=db-g1-small
set -euo pipefail

PROJECT="project-fd9154a1-b4b1-47b5-8d2"
REGION="europe-north2"
INSTANCE="spotify-ai-db"
# Cloud Scheduler has no europe-north2 location; the trigger only calls an API.
SCHEDULER_LOCATION="europe-west1"

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
QUIET_WINDOW="$PROJECT_ROOT/scripts/cloudsql_quiet_window.py"

usage() {
    sed -n '2,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit "${1:-1}"
}

# ── check: would a stop window skip a scheduled job? ────────────────────────
check() {
    local window=""
    if [[ "${1:-}" == "--window" ]]; then
        window="${2:?--window needs HH:MM-HH:MM}"
    elif [[ -n "${1:-}" ]]; then
        usage
    fi

    # The live truth, not a copy of jobs.sh: whatever is ENABLED right now is
    # what a stop window would break.
    local job_args=()
    while IFS=, read -r name cron state; do
        [[ -z "$name" || "$name" == "NAME" || -z "$cron" ]] && continue
        [[ "$state" == "ENABLED" ]] || continue
        job_args+=(--job "${name}=${cron}")
    done < <(gcloud scheduler jobs list \
        --location="$SCHEDULER_LOCATION" --project="$PROJECT" \
        --format='csv[no-heading](name.basename(),schedule,state)')

    if [[ ${#job_args[@]} -eq 0 ]]; then
        echo "cloudsql_schedule: no enabled Cloud Scheduler jobs found" >&2
    fi

    local py=()
    command -v uv >/dev/null 2>&1 && py=(uv run --no-sync python)
    if [[ ${#py[@]} -eq 0 ]]; then
        py=(python3)
    fi

    echo "==> checking against $((${#job_args[@]} / 2)) enabled job(s)"
    if [[ -n "$window" ]]; then
        ( cd "$PROJECT_ROOT" && "${py[@]}" "$QUIET_WINDOW" "${job_args[@]}" --window "$window" )
    else
        ( cd "$PROJECT_ROOT" && "${py[@]}" "$QUIET_WINDOW" "${job_args[@]}" )
    fi
}

# ── status / stop / start ───────────────────────────────────────────────────
status() {
    gcloud sql instances describe "$INSTANCE" --project="$PROJECT" \
        --format='value(settings.tier,settings.activationPolicy,settings.availabilityType,state)'
}

stop() {
    echo "==> stopping $INSTANCE (activation policy NEVER)"
    gcloud sql instances patch "$INSTANCE" --project="$PROJECT" \
        --activation-policy=NEVER --quiet
}

start() {
    echo "==> starting $INSTANCE (activation policy ALWAYS)"
    gcloud sql instances patch "$INSTANCE" --project="$PROJECT" \
        --activation-policy=ALWAYS --quiet
}

case "${1:-}" in
    status) status ;;
    check) shift; check "$@" ;;
    stop) stop ;;
    start) start ;;
    -h | --help | "") usage 0 ;;
    *) usage ;;
esac
