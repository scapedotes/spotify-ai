---
description: "Repository-specific Python rules for Spotify AI source files and tests."
applyTo: "src/**/*.py,tests/**/*.py"
---

# Spotify AI Python Instructions

Apply these rules to all Python files under `src/` and `tests/`:

- Use Python 3.14 native lazy annotations directly in type hints. Do not add
  `from __future__ import annotations`.
- Do not use `# type: ignore`; fix the underlying type problem instead.
- Keep all imports at top level. Do not use local imports or `TYPE_CHECKING`
  guards; move shared types to a neutral module to break cycles.
- Execute Python tooling exclusively through `uv run` (e.g. `uv run pytest`,
  `uv run ruff format`, `uv run ruff check`, `uv run python`). Never use bare
  `python` or `pytest`.
- Write simple, minimal, modular code; prefer composition over inheritance.
  Accumulate strings with lists/joins instead of `+=` in loops, and cache
  environment variables at initialization rather than per call.
- All database access must go through `src/spotify_ai/db/session.py`. Queries in
  `db/queries.py` return `TextClause` with bind parameters.
- Keep all LLM calls routed through `LLMClient` in `src/spotify_ai/ai/client.py`.
- Tests accompany behavior changes. Use `AsyncMock` for async, `MagicMock` for
  sync, and `httpx.MockTransport` for HTTP. Async tests use `asyncio.run()` in a
  sync test method, except scraper tests (`@pytest.mark.anyio`) and smoke tests
  (`@pytest.mark.asyncio`). Define fixtures per-file or per-class; do not add a
  `conftest.py`.
- Before finishing, run `uv run ruff format --check`, `uv run ruff check`, and
  `uv run pytest -v --tb=short`. Do not suppress, skip, or delete checks to reach
  green.
- Never hardcode secrets, tokens, credentials, or user-specific absolute paths.
