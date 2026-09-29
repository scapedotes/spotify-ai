# Spotify AI on Cloud Run.
#
# Differs from the repo-root Dockerfile in three ways that matter in production:
#   * the `gcp` extra, not `aws` (Cloud SQL + Vertex, no boto3);
#   * the fastembed ONNX model is baked in, so a cold start does not download
#     ~130 MB from Hugging Face before it can answer a request;
#   * the listen port follows $PORT, which Cloud Run injects.
#
# Build from the repository root (see build-local.sh — the Docker context has to
# be streamed out of WSL, bind mounts into Docker Desktop resolve empty):
#   docker build -f deploy/gcp/Dockerfile -t spotify-ai:gcp .
#
# Run against the local Cloud SQL Auth Proxy:
#   docker run --rm -p 8080:8080 --env-file .env \
#     -e CLOUD_PROVIDER=google -e GCP_HOST=host.docker.internal \
#     -e FASTEMBED_CACHE_PATH=/opt/fastembed spotify-ai:gcp

# syntax=docker/dockerfile:1

# Base images are pinned by digest as well as tag (roadmap I-6): a tag is a
# moving reference, so a tag-only FROM builds a different image next month and
# the scanned image would not be the deployed one.  Refresh a digest with
# `docker buildx imagetools inspect <ref> --format '{{.Manifest.Digest}}'`;
# `scripts/image_scan.py` scans exactly what is pinned here.

# ── Stage 1: dependencies + the embedding model ──────────────────────────────
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim@sha256:7cf77f594be8042dab6daa9fe326f90962252268b4f120a7f5dccce4d947e6c1 AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    FASTEMBED_CACHE_PATH=/opt/fastembed

WORKDIR /app

# Source is needed before `uv sync` installs the project itself (an editable
# install whose path is /app/src — the runtime stage keeps the same layout, so
# the editable install stays valid there).
COPY pyproject.toml uv.lock ./
COPY src/ ./src/
RUN uv sync --frozen --no-dev --extra gcp

# Bake BAAI/bge-base-en-v1.5 (768-d, matches conversation_memory.memory_vector).
# Baked at build time on purpose: onnxruntime downloads it lazily otherwise.
RUN uv run --no-sync python -c "\
from fastembed import TextEmbedding; \
m = TextEmbedding('BAAI/bge-base-en-v1.5', cache_dir='/opt/fastembed'); \
print('embedding model ready:', len(next(iter(m.embed(['warmup']))))); \
"

# ── Stage 2: runtime ────────────────────────────────────────────────────────
FROM python:3.14-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PATH="/app/.venv/bin:$PATH" \
    FASTEMBED_CACHE_PATH=/opt/fastembed \
    PORT=8080

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /opt/fastembed /opt/fastembed
COPY src/ ./src/
COPY migrations/ ./migrations/
COPY scripts/ ./scripts/
COPY pyproject.toml README.md ./

RUN useradd --create-home --uid 1000 app \
    && chown -R app:app /app

USER app

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health')"

CMD ["sh", "-c", "exec uvicorn spotify_ai.api.main:create_app --factory --host 0.0.0.0 --port ${PORT}"]
