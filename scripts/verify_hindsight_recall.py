#!/usr/bin/env python3
"""Opt-in live check: local write -> Hindsight mirror -> Hindsight recall.

Skipped unless BOTH are set:

* ``RUN_HINDSIGHT_INTEGRATION=1``
* ``HINDSIGHT_LIVE_URL=http://127.0.0.1:8888``

The check uses an isolated, uniquely named bank so it never writes to the
owner's real memory bank. It records the tested git revision and the recall
source actually observed. No secrets or credentials are printed.

This is a Hindsight-only integration check: the local store is a fixture, so
passing it does not prove real PostgreSQL persistence or a Postgres-to-Hindsight
round trip. Use a real isolated database-backed store for that guarantee.
"""

import asyncio
import json
import os
import subprocess
import sys
import uuid
from typing import Any, cast

import httpx

from spotify_ai.ai.memory.hindsight import HindsightMemoryStore

BANK_PREFIX = "spotify-ai-verify-"


class _FakeLocalStore:
    """Minimal local source of truth for the round-trip check."""

    async def store_memory(
        self,
        session_id: str,
        memory_type: str,
        memory_text: str,
        **_kwargs: Any,
    ) -> int:
        return 424242

    async def recall_hybrid(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [
            {
                "id": 424242,
                "memory_text": "local postgres fallback row",
                "memory_type": "observation",
            }
        ]


def _git_revision() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except Exception:
        return "unknown"


async def _cleanup_bank(url: str, bank: str) -> str:
    """Best-effort cleanup of the isolated verification bank."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.delete(f"{url}/v1/default/banks/{bank}")
        return f"delete_bank_status={resp.status_code}"
    except Exception as exc:  # noqa: BLE001 — isolated bank; cleanup is best-effort
        return f"delete_bank_error={type(exc).__name__}"


async def run_live_check() -> dict[str, Any]:
    url = os.environ.get("HINDSIGHT_LIVE_URL", "").strip()
    if not url:
        raise SystemExit(
            "HINDSIGHT_LIVE_URL is required (e.g. http://127.0.0.1:8888); "
            "the real HINDSIGHT_URL is never targeted implicitly"
        )
    revision = _git_revision()
    token = f"verify-{uuid.uuid4().hex[:12]}"
    bank = f"{BANK_PREFIX}{token}"
    store = HindsightMemoryStore(
        cast(Any, _FakeLocalStore()),
        url=url,
        bank=bank,
        inline_mirror=True,
        timeout=10.0,
        recall_timeout=15.0,
    )
    cleanup = "not-needed"
    try:
        memory_text = f"Live verification fact {token}: likes late-night ambient music."
        memory_id = await store.store_memory(
            "verify-session", "preference", memory_text
        )
        rows = await store.recall_hybrid(
            session_id="verify-session",
            query_text=f"Live verification fact {token}",
            top_k=5,
        )
        source = store.last_recall_source
        found = any(token in str(row.get("memory_text") or "") for row in rows)
        result = {
            "revision": revision,
            "bank": bank,
            "memory_id": memory_id,
            "mirrored_rows": len(rows),
            "token_found": found,
            "recall_source": source,
            "fallback_reason": store.last_fallback_reason,
            "ok": source == "hindsight" and found,
        }
        if not result["ok"]:
            raise RuntimeError(json.dumps(result))
        return result
    finally:
        cleanup = await _cleanup_bank(url, bank)
        print(f"cleanup: {cleanup}", file=sys.stderr)


def main() -> int:
    if os.environ.get("RUN_HINDSIGHT_INTEGRATION") != "1":
        print(
            "SKIP: set RUN_HINDSIGHT_INTEGRATION=1 and HINDSIGHT_LIVE_URL to run "
            "the live Hindsight verification"
        )
        return 0
    try:
        result = asyncio.run(run_live_check())
    except Exception as exc:  # noqa: BLE001 — CLI reports failure cleanly
        print(f"FAIL: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
