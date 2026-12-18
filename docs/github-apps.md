# GitHub Apps & Integrations for Spotify AI Analytics

Date: 2026-12-18 · Repository: `phoenixclever69550/spotify-ai` (private, default branch `master`)

This record lists what was checked, what is now installed, and what still needs a
one-click browser approval. "Manual install" here means either a repository
config/API integration or a locally installed GitHub-hosted CLI tool — the same
approach already used for OpenCode, Gemini, DeepSeek, Copilot and `gh-aw` in this
repository.

## Repository needs (what fits)

- **Stack:** Python 3.14, FastAPI, SQLAlchemy 2.0, PostgreSQL 17 + `pgvector`,
  HTMX/SSE, `uv`, Ruff, ~1,100+ Python tests plus Playwright e2e.
- **Deployment:** Docker, GCP Cloud Run (`deploy/gcp/Dockerfile`), AWS/Azure/
  Oracle/Alibaba adapters; Spotify OAuth and LLM provider secrets in `.env`.
- **Existing AI integrations (already manual):** OpenCode
  (`.github/workflows/opencode.yml`, `opencode-variants.yml`), DeepSeek
  (`deepseek-*.yml`), Gemini review/triage/dispatch (`gemini-*.yml`), Copilot
  agents/prompts + `copilot-setup-steps.yml`, `gh-aw` lockfile workflows, and
  GitLab Duo config (`.gitlab/duo/`).
- **CI constraints found on 2026-12-18:**
  - **GitHub Actions cannot run:** every job is refused before step 1 with
    *"recent account payments have failed or your spending limit needs to be
    increased"* (KI-013).
  - **GitLab CI** is the runner of record, but the namespace has hit
    `ci_quota_exceeded`; local `scripts/ci.sh` is the fallback.
  - **Code scanning (CodeQL) API:** `GET .../code-scanning/default-setup`
    returned `403` — code scanning is not enabled for this private repository
    (needs GitHub Code Security / GHAS), so default CodeQL setup cannot be
    switched on via API.
  - **Dependabot alerts were disabled** (`403`), so they were enabled via API.

## Installed / enabled now

| Integration | How installed | What it does |
|---|---|---|
| **Dependabot alerts** | `PUT /repos/.../vulnerability-alerts` → `204` | Vulnerability alerts for `uv.lock`, Actions, Docker pins |
| **Dependabot automated security fixes** | `PUT /repos/.../automated-security-fixes` → `204` | Auto-PRs for security updates when alerts fire |
| **Dependabot version updates** | [`.github/dependabot.yml`](../.github/dependabot.yml) | Weekly `uv`, `github-actions`, Docker (`/`, `/deploy/gcp`) updates, grouped minor/patch PRs |
| **zizmor 1.33.1** | `uv tool install zizmor` (`~/.local/bin/zizmor`) | GitHub Actions workflow security audit |
| **actionlint 1.7.12** | GitHub release binary (`~/.local/bin/actionlint`) | Workflow YAML syntax/semantic checks |
| **osv-scanner 2.8.0** | GitHub release binary (`~/.local/bin/osv-scanner`) | Open-source dependency vulnerability scan of `uv.lock` |

### First scans (2026-12-18)

`osv-scanner scan --lockfile=uv.lock` (188 packages):

- **15 packages affected by 184 known vulnerabilities** (10 Critical, 82 High,
  64 Medium, 27 Low, 1 Unknown); **183 fixable**.
- Highest-impact packages: `pillow 12.3.0` (62; critical fixed in `13.0.0`),
  `nltk 3.10.0` (71; fixed in `3.10.1+`), `aiohttp 3.14.3` (34; fixed in
  `3.14.4`), `pyjwt 2.13.0` (29; fixed in `2.14.0`/`2.15.0`), `filelock 3.29.7`
  (36; fixed in `4.0.9+`), `httpx2 2.7.0` (10), `urllib3 2.7.0` (6), `cryptography
  49.0.0` (2), `certifi 2026.6.17` (2), plus `httpcore2`, `mako`, `multidict`,
  `pyasn1`, `setuptools`, `soupsieve`.
- Dependabot security updates + the new `uv` version-update config should start
  opening PRs for these; run `uv lock --upgrade` locally when ready to batch them.

`zizmor .github/workflows`:

- 328 raw findings, 252 suppressed inline (mostly in `gh-aw` lockfiles), 76
  reportable: `unpinned-uses` 41, `dangerous-triggers` 8, `artipacked` 7,
  `adhoc-packages` 6, `excessive-permissions` 6, `secrets-inherit` 4,
  `self-repository` 4.
- `actionlint` can be run on any new workflow before pushing:
  `actionlint .github/workflows/*.yml`.

## Marketplace shortlist (ranked by fit for this repo)

Automatic Marketplace installation via `gh`/REST is not possible for third-party
GitHub Apps: GitHub requires an interactive OAuth installation flow on
`https://github.com/marketplace/<listing>` → **Install**. These are the candidates
worth a click; the manual/local equivalents above cover the gaps until installed.

| Rank | App | Marketplace listing | Fit / status |
|---|---|---|---|
| 1 | **Dependabot** (native) | GitHub repo settings → Code security | **Installed manually** via API + `.github/dependabot.yml`; works despite Actions billing block |
| 2 | **CodeQL / Code scanning** (native) | Repo Settings → Code security | Best SAST fit for Python/FastAPI, but `403` on this private repo until GitHub Code Security is enabled; local fallback: `osv-scanner`, `semgrep` |
| 3 | **Codecov** | <https://github.com/marketplace/codecov> | CI already emits `coverage.xml` + HTML; install app only if you want PR coverage diffs/status checks (private repos need token) |
| 4 | **Snyk** | <https://github.com/marketplace/snyk> | SCA + SAST PR checks; overlaps `osv-scanner` + Dependabot for dependencies, useful if you want IaC/container policy |
| 5 | **GitGuardian** | <https://github.com/marketplace/gitguardian> | Secret scanning across history and PRs; overlaps `scripts/image_scan.py` secret step; useful for org-wide alerts |
| 6 | **Socket Security** | <https://github.com/marketplace/socket-security> | Supply-chain/malicious-package PR alerts; good for the large `uv` dependency tree |
| 7 | **Semgrep** | <https://github.com/marketplace/semgrep-dev> | Fast SAST; can also run OSS CLI locally without app install |
| 8 | **SonarQube Cloud** | <https://github.com/marketplace/sonarcloud> | Code smells/coverage/security dashboard; heavier setup, overlaps Ruff |
| 9 | **StepSecurity Harden-Runner** | <https://github.com/marketplace/stepsecurity> | Egress/network hardening for Actions runners; only useful once Actions billing (KI-013) is fixed |

**Deliberately skipped (redundant with existing automation):**

- **CodeRabbit, Qodo Merge, Greptile, Sourcery, Codacy, DeepSource** — AI/static
  PR review; this repo already wires OpenCode + DeepSeek + Gemini + Copilot
  reviewers, so another reviewer would add cost/noise. Revisit if those
  workflows remain unusable after billing/quota fixes.
- **Renovate** — overlaps Dependabot; keep one bot to avoid duplicate PRs.
- **Depfu / Debricked / Aikido** — same dependency-update category as Dependabot.
- **CircleCI / Kodiak / Graphite** — not needed with the existing GitHub +
  GitLab CI + local `scripts/ci.sh` flow.

## Manual install checklist (one-click apps)

1. Open the Marketplace listing link above while signed in as
   `phoenixclever69550` (or the org owner that administers the repo).
2. Choose the plan (Free/Trial) and **Install** → select
   `phoenixclever69550/spotify-ai`.
3. Grant repository permissions requested; for private-repo tools add the
   token/secret (for example `CODECOV_TOKEN`, `SNYK_TOKEN`) under
   **Settings → Secrets and variables → Actions**.
4. Re-run the relevant check or open a test PR to confirm the app's status
   check/comments appear.

## Local verification commands

```bash
actionlint .github/workflows/*.yml
osv-scanner scan --lockfile=uv.lock
zizmor .github/workflows
```
