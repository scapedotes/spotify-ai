# Gemini review style guide — Spotify AI Analytics

Review contract for every Gemini reviewer on this repository (Gemini Code Assist on GitHub,
the `run-gemini-cli` workflows, and local Gemini CLI sessions). `GEMINI.md`
(= `AGENTS.md` = `CLAUDE.md`) is the authoritative project rulebook: when this file and
`GEMINI.md` disagree, `GEMINI.md` wins.

## How to comment

- Be specific and verifiable. Cite `path:line`, state the concrete failure (input → wrong
  behaviour), and give the minimal fix. No "consider refactoring X" without a reason.
- Order findings by severity. Do not repeat the diff back as prose, and do not pad with
  praise — one short summary line at most.
- If the change is correct, say so plainly and stop.
- Raise at most one comment per distinct defect. Group related nits into a single comment.

Severity labels (use them verbatim at the start of a finding):

- `[BLOCKER]` — wrong behaviour, data loss, secret leak, or a violated enforced rule. Must be
  fixed before merge.
- `[MAJOR]` — clear defect under realistic conditions (async misuse, missing error path,
  unindexed/unbounded SQL, missing migration).
- `[MINOR]` — maintainability or correctness nit that is safe to merge.
- `[QUESTION]` — you need intent confirmed; do not assert a defect.

## Enforced rules (violations are `[BLOCKER]`)

- Python execution only through `uv`: `uv run pytest`, `uv run python`, `uv run ruff …`.
  A bare `python`/`pytest` in code, docs, workflows or scripts is a violation.
- No `from __future__ import annotations` — Python 3.14 lazy annotations are the standard.
- No `# type: ignore` — fix the underlying type problem.
- Type hints on every function and method, including return types.
- Imports are top-level only: no function-local imports, no `TYPE_CHECKING` guards. Break
  cycles by moving shared types to a neutral module.
- All database access goes through `src/spotify_ai/db/session.py`. Raw engines, `create_engine`,
  or ad-hoc `psycopg`/`asyncpg` connections outside it are violations.
- Never call an LLM provider directly. Every LLM call goes through `LLMClient` in
  `src/spotify_ai/ai/client.py` (`ai/abstract/` picks the provider).
- Formatting and lint are enforced by CI (`ruff format` + `ruff check`). Never report
  formatting, line length, import order, or quote style — CI already blocks it.

## What to look for in this codebase

- **Async correctness**: `asyncio.run()` inside sync tests, `AsyncMock` for async
  collaborators, `MagicMock` for sync ones, `httpx.MockTransport` for HTTP. Flag blocking I/O
  (requests, `time.sleep`, sync driver calls) on an async path.
- **SQL**: queries live in `db/queries.py` and return `TextClause` with bind params. Flag
  string interpolation/f-string SQL, missing bind params, and unbounded scans.
- **Schema changes**: a new table/column needs a migration in `migrations/` (multi-statement
  functions use `$$` dollar-quoting to survive the semicolon split) plus the matching ORM
  model in `db/`. Flag a model without a migration, or a migration without a model.
- **Vector dimensions are a contract**: `feature_vector`=12, `semantic_vibe_vector`=128,
  `memory_vector`=256. A change must touch the model, the query and the service together.
- **Secrets and personal data**: this repo holds real listening history. Flag any credential,
  token, `client_secret`, or full `.env` value in code, logs, fixtures or test assertions; flag
  real Spotify account ids/tokens in fixtures. Environment variables are read via
  `config/settings.py`, not `os.environ` at call sites.
- **Graceful degradation**: `GENIUS_API_KEY`, `NEWSAPI_API_KEY`, `SPOTIFY_BROKER_URL` are
  optional — missing values must degrade, not raise at import time. `WebSearchHandler` uses LLM
  knowledge only; do not "fix" it to perform real HTTP fetches.
- **Data window**: listening history ends March 2026. Relative short periods legitimately
  return empty — do not report that as a bug in code that honours `--period`.
- **Tests travel with code**: new behaviour needs tests in the same PR, following the existing
  per-file fixture style (there is no `conftest.py`), `max_examples=50` for Hypothesis.
- **Blast radius**: `POST /api/chat/query` (SSE), `/api/spotify/*` (PKCE OAuth), the enrichment
  pipeline and `AnalyticsService` are the load-bearing paths — review those diffs most closely.
  The API is unauthenticated by design for personal use: flag anything that widens exposure
  (new public route without justification, `CORS` loosening, debug endpoints).

## Out of scope

- Formatting/lint (CI enforces it), dependency version bumps, and docs prose.
- Anything under `.github/workflows/` that is only a version pin.
- Speculative rewrites of code the PR does not touch; note a follow-up instead.
