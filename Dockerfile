# ──────────────────────────────────────────────────────────────────────
# Spotify AI — Docker image (multi-stage, ~190 MB final)
#
# Build:
#   docker build -t spotify-ai .
#
# Run:
#   docker run -p 8000:8000 --env-file .env spotify-ai
# ──────────────────────────────────────────────────────────────────────

# ── Stage 1: Install uv + resolve deps ───────────────────────────────
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim AS builder

WORKDIR /app

# Copy dependency metadata first (cache-friendly)
COPY pyproject.toml uv.lock ./

# Install project dependencies (no dev, no all-extras — add per provider).
# --no-install-project is required: this is a src-layout project, so building
# the package would need src/ which is deliberately not in this stage.
RUN uv sync --frozen --no-dev --no-install-project --extra aws

# ── Stage 2: Runtime image ───────────────────────────────────────────
FROM python:3.14-slim-bookworm AS runtime

WORKDIR /app

# Copy the installed .venv from the builder stage
COPY --from=builder /app/.venv /app/.venv

# Copy application source
COPY src/ ./src/
COPY migrations/ ./migrations/
COPY .env.example ./.env.example

# Use the venv python directly; the package is imported from ./src rather than
# installed into the venv (see --no-install-project above).
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

# Start the application
CMD ["uvicorn", "spotify_ai.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
