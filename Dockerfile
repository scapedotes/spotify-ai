# ──────────────────────────────────────────────────────────────────────
# Spotify AI — Docker image (multi-stage)
#
# Build:
#   docker build -t spotify-ai .
#
# Run:
#   docker run -p 8000:8000 --env-file .env spotify-ai
#
# Measured size: 973 MB (`--extra aws` plus the venv; the "~190 MB" this
# comment used to claim was never true of a build of this file — roadmap I-6
# recorded the measurement).
# ──────────────────────────────────────────────────────────────────────

# ── Pinned base images (roadmap I-6) ────────────────────────────────────────
# Both stages name an immutable digest as well as the tag: a tag is a moving
# reference, so the image that was scanned would not be the image that ships.
# The full reference is kept readable — `image:tag@sha256:<digest>` — so a
# future edit can still see which release the digest is.  Refresh a pin with:
#
#   docker buildx imagetools inspect python:3.14-slim-bookworm \
#     --format '{{.Manifest.Digest}}'
#
# `scripts/check_image_hygiene.py` fails the harness if a FROM loses its digest,
# and `scripts/image_scan.py` scans exactly the references pinned here.

# ── Stage 1: Install uv + resolve deps ───────────────────────────────
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim@sha256:7cf77f594be8042dab6daa9fe326f90962252268b4f120a7f5dccce4d947e6c1 AS builder

WORKDIR /app

# Copy dependency metadata first (cache-friendly)
COPY pyproject.toml uv.lock ./

# `src/` must exist *before* the sync: `pyproject.toml` installs this project as
# an editable package with `egg_base = src`, so uv builds the editable wheel
# during `uv sync` and setuptools fails with "'src' does not exist or is not a
# directory" without it.  Measured: this Dockerfile did not build at all with the
# metadata-only order (roadmap I-6); `deploy/gcp/Dockerfile` already copied the
# source first, which is why the deployed image built and this one never had.
COPY src/ ./src/

# Install project dependencies (no dev, no all-extras — add per provider)
RUN uv sync --frozen --no-dev --extra aws

# ── Stage 2: Runtime image ───────────────────────────────────────────
FROM python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017 AS runtime

WORKDIR /app

# Copy the installed .venv from the builder stage
COPY --from=builder /app/.venv /app/.venv

# Copy application source
COPY src/ ./src/
COPY migrations/ ./migrations/
COPY .env.example ./.env.example
# v0.2 · the shell's "Updated …" pill reads the campaign ledger; ship it.
COPY PROGRESS.json ROADMAP.md CHANGELOG.md ./

# Use the venv python directly; the package is imported from ./src rather than
# installed into the venv (see --no-install-project above).
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Run as a non-root user (roadmap I-6; trivy DS-0002).  `deploy/gcp/Dockerfile`
# already did this — this image shipped as root, and nothing said so until the
# scan in the harness was wired up and pointed at it.
RUN useradd --create-home --uid 1000 app \
    && chown -R app:app /app

USER app

EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

# Start the application
CMD ["uvicorn", "spotify_ai.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
