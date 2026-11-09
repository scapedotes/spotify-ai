#!/usr/bin/env bash
# Deploy the Spotify AI web app to the AWS instance.
#
#   deploy/aws/deploy.sh [--no-restart] [--skip-build]
#
# What it does (idempotent, safe to re-run):
#   1. rsync the working tree to /opt/spotify-ai on the instance (code only —
#      no .git, no .venv, no caches),
#   2. docker build -t spotify-ai:local there,
#   3. drop any container squatting on :8000 (the unit's ExecStart is
#      `docker run --rm`, so stale containers get random names and can hold the
#      port after a crash),
#   4. systemctl restart spotify-ai and wait for /health to answer.
#
# The instance is reached over SSH; the public key must already be in
# ec2-user's authorized_keys (see docs/aws-deploy.md).
set -euo pipefail

HOST="${SPOTIFY_HOST:-13.61.87.11}"
USER="${SPOTIFY_USER:-ec2-user}"
KEY="${SPOTIFY_KEY:-$HOME/.ssh/id_ed25519}"
REMOTE_DIR="${SPOTIFY_DIR:-/opt/spotify-ai}"
SSH_OPTS=(-o StrictHostKeyChecking=no -o ConnectTimeout=10 -i "$KEY")
SSH=(ssh "${SSH_OPTS[@]}" "$USER@$HOST")

RESTART=1
BUILD=1
for arg in "$@"; do
  case "$arg" in
    --no-restart) RESTART=0 ;;
    --skip-build) BUILD=0 ;;
    *) echo "unknown flag: $arg" >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
log() { printf '==> %s\n' "$*"; }

log "syncing $ROOT → $HOST:$REMOTE_DIR"
rsync -az --delete \
  --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
  --exclude '*.pyc' --exclude 'node_modules' --exclude 'tests/e2e/artifacts' \
  --rsync-path='sudo rsync' \
  -e "ssh ${SSH_OPTS[*]}" \
  "$ROOT/" "$USER@$HOST:$REMOTE_DIR/"

if [[ $BUILD -eq 1 ]]; then
  log "building image"
  "${SSH[@]}" "sudo docker build -q -t spotify-ai:local $REMOTE_DIR" | tail -1
fi

if [[ $RESTART -eq 1 ]]; then
  log "restarting spotify-ai"
  "${SSH[@]}" 'sudo docker rm -f spotify-ai >/dev/null 2>&1 || true; sudo systemctl restart spotify-ai'
  for i in $(seq 1 40); do
    code="$("${SSH[@]}" "curl -s -o /dev/null -w '%{http_code}' -m 3 localhost:8000/health" || true)"
    if [[ "$code" == "200" ]]; then
      log "healthy after ${i}0s"
      "${SSH[@]}" 'curl -s localhost:8000/health; echo; sudo docker ps --format "{{.Names}}|{{.Status}}"'
      exit 0
    fi
    sleep 3
  done
  echo "app did not become healthy; last logs:" >&2
  "${SSH[@]}" 'sudo journalctl -u spotify-ai -n 40 --no-pager' >&2 || true
  exit 1
fi

log "done (no restart requested)"
