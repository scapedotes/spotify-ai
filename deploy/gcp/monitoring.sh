#!/usr/bin/env bash
# Alerting a human will notice (roadmap A-9).
#
#   deploy/gcp/monitoring.sh [--skip-uptime] [--dry-run]
#
# Creates, idempotently, the four surfaces the row names:
#
#   1. a log-based alert policy on an *errored learning run* — the jobs write a
#      greppable marker (``ARCHIVE_AUTOMATION_FAILED``, ``DISCOVER_DAILY_FAILED``)
#      and the headless CLI entrypoint writes ``job <name> reported status=…``
#      to stderr and exits non-zero, so the log line is the alertable proxy for
#      a ``learning_runs.status='error'`` row (KI-014: the errored rows sat in a
#      table nobody read);
#   2. a log-based alert policy on HTTP 5xx served by the Cloud Run service
#      (``httpRequest.status>=500`` — the request logs, not the app's own logs);
#   3. an uptime check on ``/health`` plus the alert policy that turns it into a
#      notification;
#   4. one email notification channel, from ``ALERT_EMAIL``.
#
# Idempotent: every policy, channel and check is looked up by display name and
# deleted before it is re-created, so a re-run converges on the same state and a
# filter edit in this file actually lands.  Nothing is created twice.
#
# ─── H-5 interaction: the expected failure must not page ─────────────────────
# H-5 stops the Cloud SQL instance on a schedule.  During that window the jobs
# fail on a database that is *deliberately* down, and without a guard the job
# alert would wake the owner every night.  There is no time window in a
# log-based alert condition (Cloud Monitoring has no maintenance windows on
# alert policies), so the exclusion is expressed **in the filter itself**: the
# job alert carries
#
#     AND NOT (textPayload:"EXPECTED_DB_STOP" OR jsonPayload.message:"EXPECTED_DB_STOP")
#
# H-5's stop wrapper emits that marker for the duration of the stopped window,
# and the condition — not the policy — goes quiet.  *Chosen over* disabling the
# policy for the window (a disabled policy also silences unrelated failures, and
# a forgotten re-enable is invisible) and over an ``absent``-style condition
# (which cannot see which failure it is looking at).  The other 20 hours keep a
# live alert, which is the point of the item.
#
# The uptime check is the other half of the H-5 interaction and is documented
# rather than filtered, because an uptime condition cannot carry an exclusion:
# ``/health`` answers 503 when the app came up without a database (``db_available``
# is a startup-time flag), so a cold start inside a stopped window makes the
# check red for a reason that was scheduled.  That is a legitimately red check
# during a window the owner chose; H-5's gating (which keeps the 30-minute
# schedules from firing against a stopped instance) is what makes the window
# quiet end-to-end, and H-5 owns it.
#
# Exit codes: 0 = every configured surface is in place, 1 = a step failed.
set -euo pipefail

PROJECT="${GCP_PROJECT:-project-fd9154a1-b4b1-47b5-8d2}"
REGION="${GCP_REGION:-europe-north2}"
SERVICE="spotify-ai"
#: Where the owner reads.  Empty means "the channel is created by whoever knows
#: the address": the script still creates the policies and the uptime check,
#: and prints the one command that wires the channel once ALERT_EMAIL is set.
ALERT_EMAIL="${ALERT_EMAIL:-}"
CHANNEL_NAME="spotify-ai owner alerts"
#: The marker H-5's stopped-window wrapper emits (see the header comment).
EXPECTED_DB_STOP_MARKER="EXPECTED_DB_STOP"

JOB_POLICY="spotify-ai: learning job errored"
HTTP_POLICY="spotify-ai: HTTP 5xx"
UPTIME_POLICY="spotify-ai: /health uptime check failed"
UPTIME_NAME="spotify-ai /health"
UPTIME_HOST="${SERVICE}-965165278348.${REGION}.run.app"

SKIP_UPTIME=false
FORCE_UPTIME=false
DRY_RUN=false
for arg in "$@"; do
    case "$arg" in
        --skip-uptime) SKIP_UPTIME=true ;;
        --force-uptime) FORCE_UPTIME=true ;;
        --dry-run) DRY_RUN=true ;;
        *) echo "monitoring.sh: unknown argument: $arg" >&2; exit 2 ;;
    esac
done

# ``run`` reports what a ``--dry-run`` *would* do on stderr, so a caller that
# captures stdout (``$(ensure_policy …)``) still captures only the real resource
# name, never the plan.
run() {
    if "$DRY_RUN"; then
        printf 'would run: %s\n' "$*" >&2
    else
        "$@"
    fi
}

echo "==> project ${PROJECT}, service ${SERVICE}, region ${REGION}"

# ── The two log filters ─────────────────────────────────────────────────────
# One line per clause on purpose: a log filter is read by a human at 03:00, and
# the tests grep these literals back out of this file.

# A learning job that reported an error — the log line behind a
# ``learning_runs.status='error'`` row (KI-014).
JOB_ERROR_FILTER="resource.type=\"cloud_run_job\"
resource.labels.project_id=\"${PROJECT}\"
( textPayload:\"ARCHIVE_AUTOMATION_FAILED\"
  OR jsonPayload.message:\"ARCHIVE_AUTOMATION_FAILED\"
  OR textPayload:\"DISCOVER_DAILY_FAILED\"
  OR jsonPayload.message:\"DISCOVER_DAILY_FAILED\"
  OR textPayload:\"reported status=error\"
  OR jsonPayload.message:\"reported status=error\" )
AND NOT ( textPayload:\"${EXPECTED_DB_STOP_MARKER}\" OR jsonPayload.message:\"${EXPECTED_DB_STOP_MARKER}\" )"

# HTTP 5xx served by the service, from the Cloud Run request logs.
HTTP_5XX_FILTER="resource.type=\"cloud_run_revision\"
resource.labels.service_name=\"${SERVICE}\"
resource.labels.location=\"${REGION}\"
httpRequest.status>=500"

# ── Notification channel ────────────────────────────────────────────────────

channel_name() {
    gcloud beta monitoring channels list --project="$PROJECT" \
        --filter="displayName=\"${CHANNEL_NAME}\"" --format="value(name)" 2>/dev/null | head -1
}

ensure_channel() {
    if [[ -z "$ALERT_EMAIL" ]]; then
        echo "!! ALERT_EMAIL is not set — skipping the notification channel."
        echo "   Create it with:"
        echo "     ALERT_EMAIL=<owner address> deploy/gcp/monitoring.sh"
        return 1
    fi
    local existing
    existing="$(channel_name)"
    if [[ -n "$existing" ]]; then
        # Update in place, never delete-and-recreate: an alert policy holds a
        # reference to the channel, and the API refuses to delete a channel a
        # policy still points at (FAILED_PRECONDITION) — a delete here would
        # leave a second channel behind and the policies pointing at the first.
        run gcloud beta monitoring channels update "$existing" \
            --project="$PROJECT" \
            --update-channel-labels="email_address=${ALERT_EMAIL}" \
            --format="value(name)"
        return $?
    fi
    run gcloud beta monitoring channels create \
        --project="$PROJECT" \
        --display-name="$CHANNEL_NAME" \
        --type=email \
        --channel-labels="email_address=${ALERT_EMAIL}" \
        --format="value(name)"
}

# ── Alert policies ──────────────────────────────────────────────────────────

policy_name() {
    gcloud alpha monitoring policies list --project="$PROJECT" \
        --filter="displayName=\"$1\"" --format="value(name)" 2>/dev/null | head -1
}

# ensure_policy <display-name> <policy-json-file> [channel-resource-name]
ensure_policy() {
    local display_name="$1" file="$2" channel="${3:-}"
    local existing
    existing="$(policy_name "$display_name")"
    if [[ -n "$existing" ]]; then
        # Delete-then-create, not create: a policy's conditions cannot be
        # replaced in place through the CLI, and a half-updated policy is worse
        # than a recreated one.
        run gcloud alpha monitoring policies delete "${existing##*/}" \
            --project="$PROJECT" --quiet
    fi
    local args=(gcloud alpha monitoring policies create
        --project="$PROJECT" --policy-from-file="$file")
    [[ -n "$channel" ]] && args+=(--notification-channels="$channel")
    run "${args[@]}" --format="value(name)"
}

#: A log-based condition (``conditionMatchedLog``) fires on the match itself, so
#: duration is 0 and the policy auto-closes the incident when the matches stop.
log_match_policy() {
    local display_name="$1" filter="$2" doc="$3"
    python3 - "$display_name" "$filter" "$doc" <<'PY'
import json, sys
display_name, log_filter, documentation = sys.argv[1:4]
print(json.dumps({
    "displayName": display_name,
    "documentation": {"content": documentation, "mimeType": "text/markdown"},
    "combiner": "OR",
    "conditions": [{
        "displayName": display_name,
        "conditionMatchedLog": {"filter": log_filter},
    }],
    "alertStrategy": {
        "autoClose": "1800s",
        # A log-based policy must declare its notification rate limit; without
        # it the API rejects the policy outright ("log-based alert policies
        # need to specify a notification rate limit").
        "notificationRateLimit": {"period": "300s"},
    },
}, indent=2))
PY
}

write_job_policy() {
    local out="$1"
    log_match_policy "$JOB_POLICY" "$JOB_ERROR_FILTER" \
        "A learning job reported an error (\`learning_runs.status='error'\`). The log line is the marker the job writes (\`ARCHIVE_AUTOMATION_FAILED\`, \`DISCOVER_DAILY_FAILED\`) or the CLI's \`reported status=error\`. Expected failures during an H-5 stopped window carry \`${EXPECTED_DB_STOP_MARKER}\` and are excluded." > "$out"
}

write_http_policy() {
    local out="$1"
    log_match_policy "$HTTP_POLICY" "$HTTP_5XX_FILTER" \
        "The service answered 5xx to a request. Read the request log entry for the route and the trace." > "$out"
}

# The uptime check's own condition is a metric threshold on the check result —
# ``check_passed`` is 1 on a passing check, so the condition is < 1.
write_uptime_policy() {
    local out="$1" check_id="$2"
    python3 - "$UPTIME_POLICY" "$check_id" > "$out" <<'PY'
import json, sys
display_name, check_id = sys.argv[1:3]
print(json.dumps({
    "displayName": display_name,
    "documentation": {"content": "The /health uptime check did not pass (no session required: the check is unauthenticated).", "mimeType": "text/markdown"},
    "combiner": "OR",
    "conditions": [{
        "displayName": display_name,
        "conditionThreshold": {
            "filter": (
                'resource.type="uptime_url" AND '
                'metric.type="monitoring.googleapis.com/uptime_check/check_passed" AND '
                f'metric.labels.check_id="{check_id}"'
            ),
            "aggregations": [{
                "alignmentPeriod": "300s",
                "perSeriesAligner": "ALIGN_NEXT_OLDER",
                "crossSeriesReducer": "REDUCE_COUNT_FALSE",
                "groupByFields": ["resource.label.host"],
            }],
            "comparison": "COMPARISON_GT",
            "thresholdValue": 0,
            "duration": "300s",
            "trigger": {"count": 1},
        },
    }],
    "alertStrategy": {"autoClose": "1800s"},
}, indent=2))
PY
}

# ── Uptime check ────────────────────────────────────────────────────────────

uptime_name() {
    gcloud monitoring uptime list-configs --project="$PROJECT" \
        --filter="display_name=\"${UPTIME_NAME}\"" --format="value(name)" 2>/dev/null | head -1
}

ensure_uptime_check() {
    local existing
    existing="$(uptime_name)"
    if [[ -n "$existing" ]]; then
        run gcloud monitoring uptime delete "$existing" --project="$PROJECT" --quiet
    fi
    run gcloud monitoring uptime create "$UPTIME_NAME" \
        --project="$PROJECT" \
        --resource-type=uptime-url \
        --resource-labels="host=${UPTIME_HOST},project_id=${PROJECT}" \
        --protocol=https \
        --path=/health \
        --status-classes=2xx \
        --period=5 \
        --timeout=10 \
        --regions=EUROPE,USA,ASIA_PACIFIC \
        --format="value(name)"
}

# ── Wire it up ──────────────────────────────────────────────────────────────

# The uptime check must not need a session.  That is a claim about the deployed
# service, not about this script, so it is measured here: the same host and path
# the check will probe, with no credentials at all.
probe_health() {
    local url="https://${UPTIME_HOST}/health" code
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$url" || echo 000)"
    echo "==> probing ${url} unauthenticated -> HTTP ${code}"
    case "$code" in
        2*) return 0 ;;
        *) return 1 ;;
    esac
}

CHANNEL_RESOURCE=""
if ensure_channel; then
    CHANNEL_RESOURCE="$(channel_name)"
    if [[ -z "$CHANNEL_RESOURCE" ]]; then
        # A policy with no channel notifies nobody — that is the failure mode
        # this whole item exists to remove, so it must not pass silently.
        echo "monitoring.sh: the channel was not created or found; refusing to" >&2
        echo "  create alert policies that cannot reach anyone." >&2
        exit 1
    fi
    echo "==> notification channel: ${CHANNEL_RESOURCE}"
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

write_job_policy "$TMP/job.json"
write_http_policy "$TMP/http.json"
echo "==> job alert: $(ensure_policy "$JOB_POLICY" "$TMP/job.json" "$CHANNEL_RESOURCE")"
echo "==> 5xx alert: $(ensure_policy "$HTTP_POLICY" "$TMP/http.json" "$CHANNEL_RESOURCE")"

if "$SKIP_UPTIME"; then
    echo "!! --skip-uptime: the /health uptime check and its policy were not touched."
elif ! "$FORCE_UPTIME" && ! probe_health; then
    # A check against a URL the public probers cannot reach is red from the
    # second it is created, and with a channel attached that is a false-alarm
    # storm — not an alert.  The row's own instruction is to verify /health
    # answers before relying on it; this is that check, run against the same
    # host the uptime check will probe.
    echo "!! /health did not answer for an unauthenticated client — refusing to"
    echo "   create a check that would be red immediately.  Fix access first"
    echo "   (roadmap A-1 owns the public route), or pass --force-uptime."
else
    CHECK_NAME="$(ensure_uptime_check)"
    CHECK_ID="${CHECK_NAME##*/}"
    write_uptime_policy "$TMP/uptime.json" "$CHECK_ID"
    echo "==> uptime check: ${CHECK_NAME}"
    echo "==> uptime alert: $(ensure_policy "$UPTIME_POLICY" "$TMP/uptime.json" "$CHANNEL_RESOURCE")"
fi

echo "==> done"
