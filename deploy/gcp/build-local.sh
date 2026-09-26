#!/usr/bin/env bash
# Build the Cloud Run image from WSL.
#
# Docker engine lives in Docker Desktop on Windows, and its WSL bind-mount shim
# resolves /home/hoffe/... to an empty directory — so the build context is
# streamed over stdin instead of being mounted.  Excludes mirror .dockerignore
# plus .env (a real secret that must never enter a build context).
#
# Usage: deploy/gcp/build-local.sh [tag]
set -euo pipefail

TAG="${1:-spotify-ai:gcp}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DOCKER="${DOCKER_BIN:-/mnt/c/Program Files/Docker/Docker/resources/bin/docker.exe}"

if [ ! -x "$DOCKER" ]; then
  echo "docker CLI not found at $DOCKER (set DOCKER_BIN)" >&2
  exit 1
fi

echo "==> context: $REPO  ->  image: $TAG"
tar -C "$REPO" \
  --exclude=./.git \
  --exclude=./.venv \
  --exclude=./.venv-bak \
  --exclude=./.env \
  --exclude=./tests \
  --exclude=./docs \
  --exclude=./deploy/oci \
  --exclude=./.ruff_cache \
  --exclude=./.pytest_cache \
  --exclude=./.hypothesis \
  --exclude=./.agents \
  --exclude=./.agentic-workflow \
  --exclude=./.cursor \
  --exclude=./.opencode \
  --exclude=./.taskmaster \
  --exclude='*.pyc' \
  --exclude=__pycache__ \
  -cf - . \
  | "$DOCKER" build -t "$TAG" -f deploy/gcp/Dockerfile -

echo "==> built $TAG"
"$DOCKER" images "$TAG" --format '{{.Repository}}:{{.Tag}}  {{.Size}}'
