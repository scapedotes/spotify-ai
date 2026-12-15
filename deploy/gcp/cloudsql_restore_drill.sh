#!/usr/bin/env bash
# H-7 — the backup-and-restore drill, as one script.
#
#   deploy/gcp/cloudsql_restore_drill.sh [--backup BACKUP_ID | --latest] [--keep]
#
# What it does, end to end, timing every step:
#
#   1. capture the live row counts (through a Cloud SQL proxy to the source);
#   2. take an on-demand backup, and record its window start;
#   3. create a throw-away instance (the cheaper target, `db-f1-micro`);
#   4. restore the backup into it, **timed**;
#   5. read the same row counts from the restored copy and diff them;
#   6. delete the throw-away instance and stop the proxies.
#
# `--latest` reuses the newest existing automated backup instead of taking a new
# one (then (5) is a delta against the backup's age, and the script says so).
# `--keep` leaves the throw-away instance behind for inspection — off by default,
# because leaving a scratch instance running is exactly what H-7 must not do.
#
# Secrets: the database credential is read from `.env` into a shell variable and
# exported as `PGPASSWORD` only; it is never echoed, and no DSN is printed.
#
# Exit codes: 0 = restore verified, 1 = a step failed, 2 = verification mismatch.
set -euo pipefail

PROJECT="project-a6cd5f66-cb83-4cbd-a21"
REGION="europe-north2"
SOURCE="spotify-ai-db"
SCRATCH="${SCRATCH:-spotify-ai-restore-drill}"
TIER="${TIER:-db-f1-micro}"
DISK_GB="${DISK_GB:-20}"
SOURCE_PORT="${SOURCE_PORT:-15432}"
SCRATCH_PORT="${SCRATCH_PORT:-15433}"
PROXY="${CLOUD_SQL_PROXY:-$HOME/bin/cloud-sql-proxy}"
PROXY_CREDS="${GOOGLE_APPLICATION_CREDENTIALS:-$HOME/.gcp/hermes-vertex.json}"
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# The credential source; overridable for a git worktree, which (.env being
# gitignored) has none of its own.
ENV_FILE="${DRILL_ENV_FILE:-$PROJECT_ROOT/.env}"

TABLES=(
    listening_history tracks playlist_tracks track_features albums artists
    semantic_vibe_vectors user_playlists saved_tracks followed_artists
)

MODE=new
BACKUP_ID=""
KEEP=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --backup) BACKUP_ID="${2:?--backup needs an id}"; MODE=named; shift 2 ;;
        --latest) MODE=latest; shift ;;
        --keep) KEEP=true; shift ;;
        *) echo "unknown argument: $1" >&2; exit 1 ;;
    esac
done

# ── credentials (never echoed) ──────────────────────────────────────────────
env_value() {
    grep -E "^$1=" "$ENV_FILE" | head -1 | cut -d= -f2-
}
DB_USER="$(env_value GCP_USER)"
DB_PASSWORD="$(env_value GCP_PASSWORD)"
DB_NAME="$(env_value GCP_DB)"
: "${DB_USER:?GCP_USER missing from .env}"
: "${DB_PASSWORD:?GCP_PASSWORD missing from .env}"
: "${DB_NAME:?GCP_DB missing from .env}"

SOURCE_CONN="${PROJECT}:${REGION}:${SOURCE}"
SCRATCH_CONN="${PROJECT}:${REGION}:${SCRATCH}"
PROXY_PIDS=()

cleanup() {
    local status=$?
    for pid in "${PROXY_PIDS[@]:-}"; do
        kill "$pid" 2>/dev/null || true
    done
    if [[ "$KEEP" == false ]]; then
        if gcloud sql instances describe "$SCRATCH" --project="$PROJECT" >/dev/null 2>&1; then
            echo "==> deleting throw-away instance $SCRATCH"
            gcloud sql instances delete "$SCRATCH" --project="$PROJECT" --quiet \
                --format='value(name)' || echo "WARNING: could not delete $SCRATCH" >&2
        fi
    else
        echo "==> --keep: leaving $SCRATCH in place (delete it yourself)"
    fi
    exit "$status"
}
trap cleanup EXIT

start_proxy() {
    local conn="$1" port="$2"
    "$PROXY" --credentials-file "$PROXY_CREDS" --port "$port" "$conn" \
        >"/tmp/cloudsql-proxy-${port}.log" 2>&1 &
    PROXY_PIDS+=("$!")
}

wait_for_db() {
    local port="$1"
    for _ in $(seq 1 30); do
        if PGPASSWORD="$DB_PASSWORD" PGSSLMODE=disable \
            psql -h 127.0.0.1 -p "$port" -U "$DB_USER" -d "$DB_NAME" -Atc 'select 1' \
            >/dev/null 2>&1; then
            return 0
        fi
        sleep 2
    done
    echo "database on port $port never became reachable" >&2
    return 1
}

count_query() {
    local first=true
    for table in "${TABLES[@]}"; do
        $first || echo "union all"
        first=false
        echo "select '$table', count(*) from public.$table"
    done
}

read_counts() {
    local port="$1"
    PGPASSWORD="$DB_PASSWORD" PGSSLMODE=disable \
        psql -h 127.0.0.1 -p "$port" -U "$DB_USER" -d "$DB_NAME" -Atc "$(count_query)"
}

# ── 1. live counts ──────────────────────────────────────────────────────────
echo "==> proxy to the source ($SOURCE) on port $SOURCE_PORT"
start_proxy "$SOURCE_CONN" "$SOURCE_PORT"
wait_for_db "$SOURCE_PORT"
echo "==> capturing live row counts"
LIVE="$(read_counts "$SOURCE_PORT")"
echo "$LIVE"

# ── 2. backup ───────────────────────────────────────────────────────────────
WINDOW=""
if [[ "$MODE" == "new" ]]; then
    echo "==> taking an on-demand backup"
    # The ids that exist before this run; the drill must wait for a NEW one, or
    # it would silently re-restore a previous drill's backup (measured: the
    # first version did exactly that).
    BEFORE_IDS="$(gcloud sql backups list --instance="$SOURCE" --project="$PROJECT" \
        --format='value(id)')"
    gcloud sql backups create --instance="$SOURCE" --project="$PROJECT" \
        --description="H-7 restore drill ($(date -u +%Y-%m-%dT%H:%M:%SZ))" --async \
        --format='value(name)' >/dev/null
    for _ in $(seq 1 60); do
        NEWEST="$(gcloud sql backups list --instance="$SOURCE" --project="$PROJECT" \
            --sort-by='~windowStartTime' \
            --format='value(id,status,type)' | awk '$3=="ON_DEMAND" && $2=="SUCCESSFUL"{print $1; exit}')"
        if [[ -n "$NEWEST" ]] && ! grep -qx "$NEWEST" <<<"$BEFORE_IDS"; then
            BACKUP_ID="$NEWEST"
            break
        fi
        sleep 10
    done
    : "${BACKUP_ID:?no successful on-demand backup appeared}"
fi
if [[ "$MODE" == "latest" ]]; then
    BACKUP_ID="$(gcloud sql backups list --instance="$SOURCE" --project="$PROJECT" \
        --format='value(id,status,type)' | awk '$2=="SUCCESSFUL"{print $1; exit}')"
    : "${BACKUP_ID:?no successful backup found}"
fi
WINDOW="$(gcloud sql backups describe "$BACKUP_ID" --instance="$SOURCE" \
    --project="$PROJECT" --format='value(windowStartTime)')"
echo "==> backup $BACKUP_ID (window $WINDOW)"

# ── 3. scratch instance ─────────────────────────────────────────────────────
echo "==> creating throw-away instance $SCRATCH ($TIER)"
CREATE_START=$(date +%s)
gcloud sql instances create "$SCRATCH" --project="$PROJECT" --region="$REGION" \
    --database-version=POSTGRES_17 --tier="$TIER" --edition=ENTERPRISE \
    --storage-size="$DISK_GB" --storage-type=SSD --availability-type=zonal \
    --no-backup --quiet --format='value(name)' >/dev/null
CREATE_SECONDS=$(( $(date +%s) - CREATE_START ))

# ── 4. the timed restore ────────────────────────────────────────────────────
echo "==> restoring $BACKUP_ID into $SCRATCH (timed)"
RESTORE_START=$(date +%s)
RESTORE_START_UTC=$(date -u +%Y-%m-%dT%H:%M:%SZ)
OP="$(gcloud sql backups restore "$BACKUP_ID" \
    --restore-instance="$SCRATCH" --backup-instance="$SOURCE" \
    --project="$PROJECT" --async --quiet --format='value(name)')"
STATUS=RUNNING
while [[ "$STATUS" != "DONE" ]]; do
    sleep 10
    STATUS="$(gcloud sql operations describe "$OP" --project="$PROJECT" --format='value(status)')"
done
RESTORE_SECONDS=$(( $(date +%s) - RESTORE_START ))
RESTORE_END_UTC=$(date -u +%Y-%m-%dT%H:%M:%SZ)

# ── 5. verify ───────────────────────────────────────────────────────────────
echo "==> proxy to the restored copy on port $SCRATCH_PORT"
start_proxy "$SCRATCH_CONN" "$SCRATCH_PORT"
wait_for_db "$SCRATCH_PORT"
RESTORED="$(read_counts "$SCRATCH_PORT")"

MATCH=true
echo
printf '%-24s %12s %12s %s\n' TABLE LIVE RESTORED MATCH
while IFS='|' read -r table live_count; do
    restored_count="$(awk -F'|' -v t="$table" '$1==t{print $2}' <<<"$RESTORED")"
    verdict=OK
    [[ "$live_count" == "$restored_count" ]] || { verdict=DIFF; MATCH=false; }
    printf '%-24s %12s %12s %s\n' "$table" "$live_count" "$restored_count" "$verdict"
done <<<"$LIVE"

echo
echo "==> timings (measured)"
echo "    scratch create : ${CREATE_SECONDS}s"
echo "    restore        : ${RESTORE_SECONDS}s  ($RESTORE_START_UTC -> $RESTORE_END_UTC)"
[[ "$MODE" == "latest" ]] && \
    echo "    NOTE: --latest, so the restored snapshot is older than the live counts above"

if [[ "$MATCH" == true ]]; then
    echo "==> VERIFIED: every table matches"
    exit 0
fi
echo "==> MISMATCH: restored counts differ from live (exit 2)"
exit 2
