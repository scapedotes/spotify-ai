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
# Measured on pipeline 2889455016 (ref `wip/F-5`, sha `7abd6d4`): the suite
# pointed a Google DSN at `127.0.0.1:5432`, which in a GitLab job is the
# `pgvector` service on the job's own loopback — so the async paths connected to
# the *unseeded* service database and failed with `relation "listening_history"
# does not exist`, while the sync paths, built through the Google branch, got
# `Connection refused`.  42 failed, 27 errors, one cause.
#
# A shell `export` runs *after* GitLab has injected its variables, so it is the
# only mechanism that beats an ambient CI variable.  The values here match
# `.github/workflows/tests.yml`'s `env:` block in every respect but one — the
# service host, which each runner publishes differently (see RDS_HOST below).
# That block stays environment-shaped because a GitHub Actions `run:` step is a
# fresh shell, so an export cannot carry across steps there.
#
# `RDS_HOST=127.0.0.1`, not `localhost`, and not the `postgres` service alias:
# the runner publishes the service on the job's loopback over **IPv4 only**,
# while `localhost` resolves to `::1` first inside the job container.  Measured
# on pipeline 2889788606 (sha `c10acd5`): `connection to server at "localhost"
# (::1), port 5432 failed: Connection refused`.  The literal is also what
# `smoke/test_enrichment_live.py`'s guard looks for, so the live smoke suite
# skips with its documented reason — it needs the real, seeded database, not
# the service's empty one — instead of failing on data it cannot have.
export CLOUD_PROVIDER=aws
# Every variable that could make the DSN resolve anywhere else is removed, not
# merely unset-to-empty: an empty `GCP_HOST` still selects the Google branch.
unset GCP_HOST GCP_PORT GCP_DB GCP_USER GCP_PASSWORD GCP_PROJECT_ID GCP_REGION
unset GCP_VERTEXAI_PROJECT_ID GCP_VERTEXAI_LOCATION GCP_GENAI_LOCATION
unset GCP_VERTEXAI_MODEL_ID CLOUD_SQL_INSTANCE
export RDS_HOST=127.0.0.1 RDS_PORT=5432 RDS_USER=spotify_admin
export RDS_PASSWORD=test_password RDS_DB=spotify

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
# does not exist`).  Applying the repository's own migrations is what makes
# those assertions a claim about this code rather than about the runner.
# Guarded by `$CI` so that sourcing this file on a developer tree pins the
# environment but never migrates a database by surprise.
if [ -n "${CI:-}" ]; then
  uv run python scripts/apply_migrations.py
fi
