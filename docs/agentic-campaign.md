# Agentic campaign — roadmap items implemented autonomously

One line per item, written by `ops/agentic/driver.py` after it verifies each one.
`done_local` means implemented, tested and committed on this machine; the roadmap's
deployed-URL half is the owner's to close. See `ops/agentic/README.md`.

- **A-6** `done_local` `5aba965` the deployed smoke run asserts the SQL behind the answer, with the smoke checker's own tests (SSE parsing, the number floor, write-verb and empty-SQL rejection, failures hidden in tool_call/memory/error payloads). Verified green: 1398 passed, 10 skipped, 0 failed. Recorded `failed` and reverted in error — the gate read the process exit code, and this suite can exit non-zero on an all-green run when the GC reaps a leaked un-awaited coroutine (fixed in 36d3ff5). Deployed-URL half still open. — 2026-09-27T10:50:00Z
