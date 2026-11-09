"""Hindsight-backed conversation memory.

Hindsight answers recall; Postgres stays the system of record underneath.  That
split matters because the rest of the app leans on Postgres semantics — integer
memory ids, dedupe/merge bookkeeping, provenance and sentiment updates — that
Hindsight does not model the same way.

How it works:

* writes go to the local store first (so ids, dedupe and merge all keep working)
  and are then *mirrored* to Hindsight, tagged with everything recall needs to
  rebuild an app-shaped row: the Postgres id, type, mood and sentiment;
* the recall paths are answered by Hindsight's hybrid retrieval and mapped back
  into those rows;
* anything Hindsight cannot serve (``find_by_key``, ``merge_memory``,
  ``provenance_for``, ``write_back_rows``, ``update_memory_sentiment``, …) is
  delegated to the local store through ``__getattr__``;
* if Hindsight is unreachable, or a result cannot be mapped, recall falls back
  to the local store rather than returning nothing — a memory outage must not
  silently blank the assistant's context.

Enabled by setting ``HINDSIGHT_URL`` (plus optional ``HINDSIGHT_BANK``); with it
unset the app behaves exactly as before.
"""

import asyncio
import json
import logging
from typing import Any

import httpx

from spotify_ai.ai.memory.store import MemoryStore

log = logging.getLogger(__name__)

#: Tags we write are namespaced so other writers can share a bank safely.
_TAG_PREFIX = "spotify-ai:"


def _encode_tag(**fields: Any) -> str:
    return _TAG_PREFIX + json.dumps(fields, separators=(",", ":"), sort_keys=True)


def _decode_tag(tags: list[str] | None) -> dict[str, Any]:
    """Return the app payload from tags, or ``{}`` when there is none."""
    for tag in tags or ():
        if isinstance(tag, str) and tag.startswith(_TAG_PREFIX):
            try:
                parsed = json.loads(tag[len(_TAG_PREFIX) :])
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return {}


class HindsightMemoryStore:
    """Wrap a ``MemoryStore``, preferring Hindsight for recall."""

    def __init__(
        self,
        local: MemoryStore,
        *,
        url: str,
        bank: str = "spotify-ai",
        timeout: float = 5.0,
        recall_timeout: float = 30.0,
        mirror_timeout: float = 120.0,
        inline_mirror: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._local = local
        self._url = url.rstrip("/")
        self._bank = bank
        self._timeout = timeout
        # Recall is allowed to take longer than a write: Hindsight reranks and
        # its extraction LLM can be slow, and a recall that gives up too early
        # silently falls back to Postgres, which mutes the whole point of
        # answering from Hindsight.
        self._recall_timeout = recall_timeout
        # The mirror is off the critical path, so it can afford to wait for a
        # slow extraction. `inline_mirror` exists for tests (and for a caller
        # that needs the mirror to have completed before returning).
        self._mirror_timeout = mirror_timeout
        self._inline_mirror = inline_mirror
        self._mirror_tasks: set[asyncio.Task[bool]] = set()
        self._client = client

    def __getattr__(self, name: str) -> Any:
        # Everything not implemented here is a Postgres concern.
        return getattr(self._local, name)

    # ---------------------------------------------------------------- writes

    async def store_memory(
        self,
        session_id: str,
        memory_type: str,
        memory_text: str,
        *,
        provenance: Any = None,
        sentiment_score: float | None = None,
        mood_tag: str | None = None,
    ) -> int:
        memory_id = await self._local.store_memory(
            session_id,
            memory_type,
            memory_text,
            provenance=provenance,
            sentiment_score=sentiment_score,
            mood_tag=mood_tag,
        )
        # Mirroring is best-effort: Postgres already holds the memory, so a
        # Hindsight hiccup must not fail the write — and it must not make the
        # owner wait for an extraction LLM either, so it runs as a background
        # task unless we were asked for it inline.
        mirror = self._retain(
            memory_text,
            memory_id=memory_id,
            session_id=session_id,
            memory_type=memory_type,
            sentiment_score=sentiment_score,
            mood_tag=mood_tag,
        )
        if self._inline_mirror or self._client is not None:
            await mirror
        else:
            task = asyncio.create_task(mirror)
            self._mirror_tasks.add(task)  # hold a reference: a bare task can be GC'd
            task.add_done_callback(self._mirror_tasks.discard)
        return memory_id

    async def _retain(self, text: str, **tag_fields: Any) -> bool:
        body = {
            "items": [{"content": text}],
            "document_tags": [_encode_tag(**tag_fields)],
            # No `async: true` here on purpose: Hindsight accepted that flag with
            # 200 and then silently stored nothing on a fresh bank. The caller
            # runs this off the critical path instead (see store_memory).
        }
        try:
            await self._post(
                f"/v1/default/banks/{self._bank}/memories",
                body,
                timeout=self._mirror_timeout,
            )
            return True
        except Exception as exc:  # noqa: BLE001 - never break a write over this
            log.warning("hindsight retain failed (%s); memory stays in postgres", exc)
            return False

    # ---------------------------------------------------------------- recall

    async def recall_hybrid(
        self,
        *,
        session_id: str,
        query_text: str,
        top_k: int = 5,
        candidate_k: int | None = None,
        threshold: float | None = None,
    ) -> list[dict[str, Any]]:
        rows = await self._recall(query_text, top_k)
        if rows:
            return rows
        return await self._local.recall_hybrid(
            session_id=session_id,
            query_text=query_text,
            top_k=top_k,
            candidate_k=candidate_k,
            threshold=threshold,
        )

    async def recall_memories(
        self,
        session_id: str,
        query_text: str,
        top_k: int = 5,
        threshold: float | None = None,
    ) -> list[dict[str, Any]]:
        rows = await self._recall(query_text, top_k)
        if rows:
            return rows
        return await self._local.recall_memories(
            session_id, query_text, top_k, threshold
        )

    async def recall_all(
        self, session_id: str, top_k: int = 5, threshold: float | None = None
    ) -> list[dict[str, Any]]:
        # No query to give Hindsight, so this stays a local concern.
        return await self._local.recall_all(session_id, top_k, threshold)

    async def _recall(self, query_text: str, top_k: int) -> list[dict[str, Any]]:
        """Ask Hindsight; return [] (never raise) so callers can fall back."""
        try:
            payload = await self._post(
                f"/v1/default/banks/{self._bank}/memories/recall",
                {"query": query_text},
                timeout=self._recall_timeout,
            )
        except Exception as exc:  # noqa: BLE001 - fallback lives in the callers
            log.warning("hindsight recall failed (%s); using postgres recall", exc)
            return []

        results = payload.get("results") if isinstance(payload, dict) else payload
        rows: list[dict[str, Any]] = []
        for item in results or ():
            row = self._to_row(item)
            if row is not None:
                rows.append(row)
            if len(rows) >= top_k:
                break
        if not rows and results:
            log.warning("hindsight recall returned %d unmappable results", len(results))
        return rows

    @staticmethod
    def _to_row(item: Any) -> dict[str, Any] | None:
        """Rebuild an app-shaped memory row, or ``None`` if we cannot."""
        if not isinstance(item, dict):
            return None
        text = item.get("text") or item.get("content")
        if not isinstance(text, str) or not text.strip():
            return None
        tag = _decode_tag(item.get("document_tags") or item.get("tags"))
        memory_id = tag.get("memory_id")
        if not isinstance(memory_id, int):
            memory_id = abs(hash(str(item.get("id") or text))) % (2**31)
        return {
            "id": memory_id,
            "memory_type": tag.get("memory_type") or item.get("type") or "observation",
            "category": tag.get("memory_type") or "observation",
            "content": text,
            "memory_text": text,
            "session_id": tag.get("session_id"),
            "confidence": float(tag.get("confidence") or 1.0),
            "sentiment_score": tag.get("sentiment_score"),
            "mood_tag": tag.get("mood_tag"),
            "retired": False,
            "created_at": item.get("created_at"),
            "last_recalled_at": None,
            "source": "hindsight",
        }

    # ------------------------------------------------------------- plumbing

    def _client_for(self) -> httpx.AsyncClient:  # kept for callers/tests
        if self._client is not None:
            return self._client
        return httpx.AsyncClient(timeout=self._timeout)

    async def _post(
        self, path: str, body: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """POST to Hindsight.  An injected client is borrowed, never closed."""
        url = f"{self._url}{path}"
        deadline = timeout if timeout is not None else self._timeout
        if self._client is not None:
            response = await self._client.post(url, json=body, timeout=deadline)
        else:
            async with httpx.AsyncClient(timeout=deadline) as client:
                response = await client.post(url, json=body)
        response.raise_for_status()
        return response.json()
