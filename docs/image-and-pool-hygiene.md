# Image hygiene and the connection pool (roadmap I-6)

Two things that are only visible in production, and therefore only fixable in
advance: the *image* the service actually runs, and the *connection budget* it
spends when Cloud Run scales out. This is the record for roadmap **I-6** (v2's
`E-5` and `S-5`, plus the standing leaked-credential task — see
[`secret-rotation.md`](secret-rotation.md), which is the honest half of it).

- [1. Pinned base images](#1-pinned-base-images)
- [2. The scan, and how to run it](#2-the-scan-and-how-to-run-it)
- [3. What the first run found](#3-what-the-first-run-found)
- [4. The connection pool is derived, not chosen](#4-the-connection-pool-is-derived-not-chosen)

---

## 1. Pinned base images

Every base image is referenced as `name:tag@sha256:<digest>`. A tag is a moving
reference: `python:3.14-slim-bookworm` resolves to a different image next month,
so a tag-only `FROM` means the image that was scanned is not the image that
ships — and the scan cannot mean anything.

Digests are abbreviated below with `…` to keep the table readable; the full
64-hex digest is in the file (and is what Docker resolves).

| File | Stage | Reference (tag kept readable, digest authoritative) |
| --- | --- | --- |
| `Dockerfile` | builder | `ghcr.io/astral-sh/uv:python3.14-bookworm-slim@sha256:7cf77f59…d947e6c1` |
| `Dockerfile` | runtime | `python:3.14-slim-bookworm@sha256:82bc3c53…620dff56` |
| `deploy/gcp/Dockerfile` | builder | `ghcr.io/astral-sh/uv:python3.14-bookworm-slim@sha256:7cf77f59…d947e6c1` |
| `deploy/gcp/Dockerfile` | runtime | `python:3.14-slim-bookworm@sha256:82bc3c53…620dff56` |
| `docker-compose.yml` | dev database | `pgvector/pgvector:pg17@sha256:cf134a76…60f8e6f` |
| `docker-compose.yml` | dev redis | `redis:7-alpine@sha256:858f009f…33b3499` |
| `.github/workflows/tests.yml` | test Postgres (×2 jobs) | `pgvector/pgvector:pg17@sha256:cf134a76…60f8e6f` |
| `.gitlab-ci.yml` | test Postgres (2 test jobs) | `pgvector/pgvector:pg17@sha256:cf134a76…60f8e6f` |

Refresh a pin with:

```bash
docker buildx imagetools inspect python:3.14-slim-bookworm --format '{{.Manifest.Digest}}'
```

`scripts/check_image_hygiene.py` fails the harness if a `FROM` or a service
`image:` loses its digest, so a refresh is a deliberate edit and not a silent
drift. Workflow *actions* (`actions/checkout@v4` and friends) are still
tag-referenced; this item is about images, and the trivy install inside the new
job is pinned by version (`v0.73.0`, the release everything here was verified
with).

### The root `Dockerfile` did not build at all

Found by actually building it (`docker build -f Dockerfile .`, context streamed
out of WSL the way `deploy/gcp/build-local.sh` does):

```text
error: error in 'egg_base' option: 'src' does not exist or is not a directory
ERROR: failed to build: failed to solve: process "/bin/sh -c uv sync --frozen
--no-dev --extra aws" did not complete successfully: exit code: 1
```

`pyproject.toml` installs this project as an **editable** package with
`egg_base = src`, so `uv sync` builds the editable wheel and fails without
`src/` — and the builder stage copied only `pyproject.toml` and `uv.lock` before
syncing. `deploy/gcp/Dockerfile` already copies `src/` first, which is why the
deployed image built and this one never had. Fixed here, and the ordering is now
asserted by `tests/test_image_hygiene.py` so a cache-friendly reordering cannot
quietly break it again.

### No secrets in the image

Three separate guarantees, because one is not enough:

1. `.dockerignore` excludes `.env`, and the WSL build that **streams** the
   context over stdin (`deploy/gcp/build-local.sh`, because Docker Desktop's
   bind-mount shim resolves `/home/hoffe/...` to nothing) excludes `./.env` from
   its tarball — that path bypasses `.dockerignore` entirely.
2. `scripts/check_image_hygiene.py` reads every `COPY` in both Dockerfiles,
   follows the sources into the tree, and fails on a credential in any file that
   would land in the image. Patterns are the credentials this project holds —
   Appwrite `standard_…`, Spotify client secrets, DSNs with a password, cloud
   access keys, private-key blocks — plus a quoted-assignment rule. Findings are
   printed **redacted**; the check must never become the leak.
3. `trivy fs --scanners secret` scans the working tree and the whole git history
   (see below). Measured: trivy's own rules only cover a handful of vendor
   formats — a planted GitHub PAT is caught, an Appwrite key is not — which is
   why (2) exists rather than being left to trivy alone.

## 2. The scan, and how to run it

```bash
uv run python scripts/image_scan.py                       # every step
uv run python scripts/image_scan.py --only static,secrets  # a subset
uv run python scripts/image_scan.py --app-image spotify-ai:gcp
uv run python scripts/check_image_hygiene.py               # just the static checks
```

| Step | What it does | Needs |
| --- | --- | --- |
| `static` | pins, non-root `USER`, no credential in a copied file, `.env` out of the context | nothing (offline, no trivy) |
| `history` | `git log -p --all` dumped and secret-scanned | git, trivy |
| `secrets` | `trivy fs --scanners secret` over the tree | trivy |
| `config` | `trivy config --misconfig-scanners dockerfile` | trivy |
| `image` | `trivy image` for every pinned reference (+ any `--app-image`) | trivy + its vulnerability database |

It runs in both harnesses: `scripts/ci.sh scan` and the workflow's
`image-hygiene` job. That job fetches the **full** history (`fetch-depth: 0`) —
a shallow checkout would reduce the `history` step to "nothing leaked in the
last commit" — and sets `CI=true`, which makes any step that cannot run a
failure. Locally a missing scanner **skips with its reason** so a developer
without trivy is not blocked; `--strict` (what `$CI` implies) removes that
escape hatch. The JSON report lands in `.image-scan/` (gitignored) and is
uploaded as a CI artifact.

**The policy is narrow on purpose**, because a gate nobody can satisfy is a gate
everyone learns to bypass:

- **any** secret finding fails the scan;
- **any** misconfiguration at HIGH or CRITICAL fails it;
- a **CRITICAL vulnerability with a fix available** fails it — but only in a
  *shipped* image: the last stage of a Dockerfile (the image Docker builds by
  default) or an `--app-image`. Earlier stages are discarded, so their layers
  cannot reach the service; they are still counted and printed, because a stale
  builder base is exactly what a pin is supposed to expose;
- HIGH findings and unfixed CRITICALs are reported with their counts, never
  gated.

## 3. What the first run found

Measured 2026-09-28, trivy v0.73.0, images already local:

| Step | Result |
| --- | --- |
| `static` | FAIL on the first run: 9 findings — both Dockerfiles' `FROM`s unpinned (4), no `USER` in the root `Dockerfile`, 4 unpinned service images (compose ×2, workflow ×2). All fixed; now `RESULT: PASS` |
| `config` | `Dockerfile` 1 misconfiguration (DS-0002, HIGH: no non-root `USER`); `deploy/gcp/Dockerfile` clean. After the fix: **0** HIGH/CRITICAL in both |
| `secrets` | 0 findings in the working tree |
| `history` | 144 commits, 7,133 KiB of `git log -p --all`, **0** secret findings |
| `image` `python:3.14-slim-bookworm` (runtime base) | HIGH 57, CRITICAL 5, **fixable CRITICAL 0** |
| `image` `ghcr.io/astral-sh/uv:…` (builder, not gated) | HIGH 72, CRITICAL 9, fixable CRITICAL **4** (`libgnutls30` CVE-2026-33845, CVE-2026-42010; `libssl3`/`openssl` CVE-2026-31789) |
| `image` `spotify-ai:gcp` (the built app image, 2.1 GB) | HIGH 61, CRITICAL 5, **fixable CRITICAL 0** |
| `image` `spotify-ai:i6-pinned` (the root `Dockerfile`, built for this item) | HIGH 55 + 5, CRITICAL 5, **fixable CRITICAL 0**; 973 MB |

Both `Dockerfile`s were **built** for this item, not just linted — the context
streamed out of WSL the way `deploy/gcp/build-local.sh` does. `docker build
--check` reports "no warnings found", and the full build of the root file
succeeded once the `src/` ordering above was fixed. The result runs:
`docker run --rm spotify-ai:i6-pinned sh -c 'id -u; whoami'` → `1000`, `app`,
`python -c "import spotify_ai"` resolves to `/app/src/spotify_ai/__init__.py`
(the editable install survives the copy out of the builder stage), and uvicorn
starts and answers `/health` — with a 503 `{"status": "degraded",
"db_available": false}` because that container was given no database, which is
the endpoint behaving correctly rather than failing.

The four fixable CRITICALs live in the discarded builder stage: the tag
`ghcr.io/astral-sh/uv:python3.14-bookworm-slim` currently resolves to a Debian
12.13 base that has not been rebuilt with the gnutls/openssl fixes. They are
therefore reported, not gated — but they are also the reason the builder pin is
scanned at all: when upstream rebuilds, refreshing the digest removes them.

The runtime images carry 5 CRITICALs each with **no fix published** (for example
`libsqlite3-0` CVE-2025-7458 and `perl-base` CVE-2026-13221, plus `zlib1g`
CVE-2023-45853 marked `will_not_fix`). Nothing in this repository can fix those;
the scan's job is to keep them visible with a number attached, and to fail the
day a *fixable* one appears in what we ship.

### Verifying the scan is not vacuous

`tests/test_image_hygiene.py` runs the same scripts against fixture trees and
proves each check fails on the defect it claims to catch: an unpinned `FROM`, an
unpinned compose or workflow image, a root user, a credential in a copied file,
an `ENV` line carrying one, a missing `.dockerignore`, a streamed context that
would carry `.env`, a missing trivy under `--strict`, and a planted GitHub token
that must fail the `secrets` step. A check that cannot fail is not a check.

## 4. The connection pool is derived, not chosen

The pool was `DB_POOL_SIZE=5` / `DB_MAX_OVERFLOW=5` with a comment asking the
next person to raise them per deployment. That is a guess with a failure mode on
both sides, and the dangerous side is invisible locally: the pool is **per
instance**, and Cloud Run decides the instance count.

The arithmetic lives once, in `src/spotify_ai/config/pool_sizing.py`:

| Input / result | Default | Source |
| --- | --- | --- |
| `max_instances` (maxScale) | 3 | `deploy/gcp/cloudbuild.yaml` `--max-instances=3` |
| `max_connections` | 100 | Cloud SQL `--database-flags=max_connections=100` |
| reserve | 10 | migrations, `psql`, the scheduled jobs — never the app |
| usable | 90 | `max_connections - reserve` |
| per instance | 30 | `usable // max_instances` |
| `DB_POOL_SIZE` (steady state) | 20 | `ceil(per_instance * 2/3)` |
| `DB_MAX_OVERFLOW` (burst) | 10 | `per_instance - pool_size` |
| worst case | 100 | `max_instances * per_instance + reserve <= max_connections` |

The never-oversubscribed property is structural, not a coincidence:
`per_instance` is a floor of `usable // max_instances`, so the fleet's worst case
cannot exceed the cap whatever the inputs are (asserted over a matrix of fleet
sizes and caps in `tests/test_pool_sizing.py`). The inputs live in
`deploy/gcp/scale.env`, the deploy config passes them to the deployed app
(`CLOUD_RUN_MAX_INSTANCES`, `DB_MAX_CONNECTIONS`), and the test fails if
`scale.env`, the deploy config, the Cloud SQL runbook and the `Settings` defaults
ever disagree.

Reading the numbers in force — and the arithmetic behind them:

```console
$ uv run spotify-ai pool-plan
Cloud Run maxScale / --max-instances : 3
Cloud SQL max_connections            : 100
reserved (migrations, admin, jobs)   : 10
usable for the app's fleet           : 90  (100 - 10)
per instance (pool + overflow)       : 30  (90 // 3)
  steady-state pool  DB_POOL_SIZE    : 20  (ceil(30 * 2/3))
  burst  DB_MAX_OVERFLOW             : 10  (30 - 20)
worst case, every instance saturated : 100  (3 * 30 + 10) <= 100  OK
```

`spotify-ai pool-plan --json` prints the same numbers for a script. An explicitly
pinned `DB_POOL_SIZE`/`DB_MAX_OVERFLOW` still wins — but it is checked against
the same budget, and a pair that does not fit fails at startup with the
arithmetic in the message, rather than at scale-out with the database refusing
connections.
