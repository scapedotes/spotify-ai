# Secret rotation — the three credentials the I-6 task inherits

Roadmap **I-6** carries the standing task *"rotate three credentials exposed in
git history"*. This file is that task's record. It has two honest halves: what
the repository can prove about itself, and what only the owner can do.

**Status: not rotated.** No worker session can rotate them — rotating a Cloud SQL
password, an Appwrite key or a Spotify secret means the cloud consoles, and the
campaign's rules forbid a worker running `gcloud`/consoles or touching
credentials at all. What this item *could* do, it did: establish mechanically
whether the credentials are in this repository's history, wire a scan that fails
if they come back, and write down the exact procedure and its proof so the
rotation is a 15-minute owner task rather than an open question.

## The three credentials

From the deployment plan's blocker 6 (`docs/gcp-deployment-plan.md`, the scan of
the pre-import source tree):

| # | Credential | Where it was exposed | Where it is now |
| --- | --- | --- | --- |
| 1 | Appwrite API key (`standard_…`) | `tmp_deploy.py`, `tmp_deploy2.py`, `spotify-ai-job-tmp/*.py` | **Not in this repository.** The file names appear in no commit and in no object: `git rev-list --objects --all \| grep -icE 'tmp_deploy\|job-tmp'` → `0` |
| 2 | Spotify client secret | `tmp_deploy.py`, `spotify-oauth-function/main.py` | The shipped function reads it from the environment: `client_secret = os.environ.get("SPOTIFY_CLIENT_SECRET", "")` (`spotify-oauth-function/main.py:556`) |
| 3 | Literal database password | `scripts/import_workflow.sh` | Reads it from the environment, refusing to run without it: `os.environ['RDS_PASSWORD']='${RDS_PASSWORD:?set RDS_PASSWORD}'` (`scripts/import_workflow.sh:22,100`) |

## What this repository can prove, and how

Measured 2026-09-28 (`uv run python scripts/image_scan.py --only history,secrets`,
trivy v0.73.0):

| Check | Command | Result |
| --- | --- | --- |
| Working tree | `trivy fs --scanners secret .` | **0** findings |
| Whole history | `git log -p --all` (144 commits, 7,133 KiB) secret-scanned | **0** findings |
| The literal `standard_` | `git log --all -S'standard_' -- .` | two commits: the clean import, and this item's own pin/scan commit — both matching prose and detector patterns, not a key |
| `standard_` in the tree | `git grep -n 'standard_' HEAD` | `docs/gcp-deployment-plan.md:66` (the audit's `standard_…` prose), plus this item's detector regex and its fixture string |
| The leaked file names | `git log --all --name-only \| grep -icE 'tmp_deploy\|job-tmp'` | **0** — they were never committed here |
| `.env.example` | values are empty or `your-…-here` placeholders | no live value |

So: the exposure described by blocker 6 was in the pre-import tree, and the clean
import that created this repository did not carry it. Nothing in this
repository's history needs purging.

**That is not the same as "the credentials are safe."** They were live when the
plan was written, and a credential that was ever published is compromised until
it is rotated, wherever it is published. That part remains the owner's.

## The rotation, when the owner runs it

Each step is one secret, rotated at its source, then rolled into a new Cloud Run
revision (secrets are injected as environment variables at instance start, so a
running instance keeps the old value until a revision rolls).

**1. Cloud SQL password**

```bash
gcloud sql users set-password spotify_ai --instance=spotify-ai-db \
  --password="$(openssl rand -base64 32)"
printf '%s' "$NEW_PASSWORD" | gcloud secrets versions add spotify-db-password --data-file=-
gcloud run services update spotify-ai --region=europe-north2 \
  --update-secrets=GCP_PASSWORD=spotify-db-password:latest
```

Proof: `gcloud secrets versions list spotify-db-password` shows a version newer
than the rotation date, and a deployment started after it serves `/health`.

**2. Appwrite API key**

Create a new key for project `lunaclone` in the Appwrite console → *Overview →
Integrations → API keys* (scope: the same collections the app already uses),
publish it as a new version of the `appwrite-api-key` secret, roll a revision,
then **delete the old key** in the console.

```bash
gcloud run services update spotify-ai --region=europe-north2 \
  --update-secrets=APPWRITE_API_KEY=appwrite-api-key:latest
```

Proof: the key list in the console shows the old key revoked, and
`APPWRITE_API_KEY` resolves to a new secret version in the newest revision's
environment.

**3. Spotify client secret**

In the Spotify developer dashboard for this app: *Settings → Reset client
secret*. Update the OAuth broker (which owns the token exchange) and the
`spotify-oauth-function` environment, publish it as a new version of the
`spotify-client-secret` secret, roll the affected service, then re-authorize the
broker with PKCE (the refresh tokens obtained with the old secret stay valid, but
re-check one).

Proof: a token refresh against the broker returns 200 and a fresh `access_token`.

## What the harness now does about it

- `scripts/image_scan.py --only secrets` scans the build context (and therefore
  the tree) for credentials, and `--only history` scans every commit — both wired
  into `scripts/ci.sh scan` and the workflow's `image-hygiene` job, which fetches
  the full history on purpose.
- `scripts/check_image_hygiene.py` scans every file the Dockerfiles copy into an
  image and every `ENV`/`ARG` line, so a credential cannot ride into a published
  image unnoticed even if it never reaches a commit.
- `tests/test_image_hygiene.py` proves both gates fail on a planted credential
  rather than only reporting `PASS`.

A related item in the same roadmap already reduced the blast radius of the
session credentials: `SESSION_TOKEN_VERSION` is the cheap "sign out everywhere"
switch and `SESSION_SECRET` the nuclear one — see
[`deployment-status.md`](deployment-status.md).
