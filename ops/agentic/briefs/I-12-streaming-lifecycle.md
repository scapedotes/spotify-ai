# I-12: the streaming lifecycle

Heartbeats, client-abort handling, connection accounting, and the 3600 s Cloud Run ceiling. It matters
more now: F-1 puts a streamed chat on every screen and F-3 adds long-lived polling.

Ownership (yours alone this wave): src/spotify_ai/api/** (the streaming and chat routes),
src/spotify_ai/**/stream*.py if such a module exists, and the tests you write. Do NOT touch
src/spotify_ai/web/pages.py - another agent owns it this wave - and do not change any API response
shape: src/spotify_ai/api_client/generated.py is checked in and a drift test fails the suite the
moment an operation id, path, or required field changes. If a schema change is genuinely needed, flag it.

What to prove, with real commands and output:
- a client that disconnects mid-stream is detected, the upstream work stops, and the connection is
  accounted for (no leak): show the counter or the log line before and after, not a claim.
- a heartbeat is emitted on an idle stream (show the bytes and the interval).
- the 3600 s ceiling is handled as a documented, tested behaviour rather than a comment: say exactly
  what happens at the boundary and what a client sees.
- the suite stays green: `env -u GIT_DIR uv run pytest -q -p no:cacheprovider --ignore=tests/e2e`.
