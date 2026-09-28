#!/usr/bin/env bash
# The test environment both CI runners hand their test jobs — the single place
# the *test-shape* values live, so a value and its override cannot drift apart.
#
# WHY A SOURCED SCRIPT AND NOT `variables:`
# -----------------------------------------
# GitLab gives **project and group CI/CD variables higher precedence than a
# job's own `variables:` block** — the reverse of what `.gitlab-ci.yml` assumed
# until a pipeline measured it.  This project carries `CLOUD_PROVIDER=google`
# plus a masked `GCP_HOST` and `GCP_PASSWORD`, so a job that declares
# `CLOUD_PROVIDER: aws` and `RDS_*` in `variables:` is still handed
# `CLOUD_PROVIDER=google` at runtime and still derives a **Google** DSN.
#
# Measured on pipeline 2889455016 (ref `wip/F-5`, sha `7abd6d4`): the job
# declared the AWS-shaped values above and was handed `CLOUD_PROVIDER=google`
# anyway, so the suite built a Google DSN aimed at `127.0.0.1:5432` — nothing
# listens there in a GitLab job — while the `RDS_*` values the job *did* win
# (host `postgres`, the service alias) still reached the service's *empty*
# database, which is why the smoke suite failed on
# `relation "listening_history" does not exist`.  42 failed, 27 errors, one
# cause: the environment a job declares is not the environment it gets.
#
# A shell `export` runs *after* GitLab has injected its variables, so it is the
# only mechanism that beats an ambient CI variable.  The values here match
# `.github/workflows/tests.yml`'s `env:` block in every respect but one — the
# service host, which each runner publishes differently (see RDS_HOST below).
# That block stays environment-shaped because a GitHub Actions `run:` step is a
# fresh shell, so an export cannot carry across steps there.
#
# `RDS_HOST` — the service host, the one value the two runners cannot share.
# GitLab publishes a service under its **alias** and nowhere else: `localhost`
# resolves to `::1` first inside the job container (pipeline 2889788606) and the
# IPv4 literal is not published on the job's loopback either (pipeline
# 2889798017), both measured, both refused.  GitHub maps service ports onto the
# job's loopback, so it passes `CI_TEST_DB_HOST=localhost` on the one step that
# builds the database.  The parameter is read instead of the ambient `RDS_HOST`
# on purpose: depending on a variable being *absent* is what made the original
# defect invisible.
export RDS_HOST="${CI_TEST_DB_HOST:-postgres}" RDS_PORT=5432 RDS_USER=spotify_admin
export RDS_PASSWORD=test_password RDS_DB=spotify

# ── The provider, pinned to the AWS-shaped DSN the app already understands ──
export CLOUD_PROVIDER=aws
# Every variable that could make the DSN resolve anywhere else is removed, not
# merely emptied: an empty `GCP_HOST` still selects the Google branch.
unset GCP_HOST GCP_PORT GCP_DB GCP_USER GCP_PASSWORD GCP_PROJECT_ID GCP_REGION
unset GCP_VERTEXAI_PROJECT_ID GCP_VERTEXAI_LOCATION GCP_GENAI_LOCATION
unset GCP_VERTEXAI_MODEL_ID CLOUD_SQL_INSTANCE

# ── Credentials the suite must never take from the developer's .env ─────────
export SPOTIFY_CLIENT_ID=test_client_id SPOTIFY_CLIENT_SECRET=test_client_secret
export SPOTIFY_REDIRECT_URI=http://localhost:8765/api/spotify/callback
export PROXY_ENDPOINT=http://localhost:4000/v1 PROXY_TOKEN=test_token
export PROXY_MODEL=test-model
# `tests/conftest.py` pins this too; pinned here as well so a job-level value
# cannot turn the API-key middleware on under the suite.
export API_KEY=""

# ── The service database starts empty ───────────────────────────────────────
# The selection's DB-backed tests assert against the *schema*, not only against
# fixtures they make themselves (measured: 32 × `relation "listening_history"
# does not exist`).  A fresh database needs **both** steps, in order, because
# the base tables are owned by the ORM models and the SQL migrations only ALTER
# them: without `bootstrap_schema.py` first, `apply_migrations.py` dies on
# `psycopg2.errors.UndefinedTable: relation "tracks" does not exist` (measured
# on pipeline 2889811309, sha `68fdc92`).  The order is the one documented in
# scripts/bootstrap_schema.py's own docstring.
# Guarded by `$CI` so that sourcing this file on a developer tree pins the
# environment but never migrates a database by surprise.
if [ -n "${CI:-}" ]; then
  uv run python scripts/bootstrap_schema.py
  uv run python scripts/apply_migrations.py
fi
