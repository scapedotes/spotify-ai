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
from collections import Counter, defaultdict
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
import time
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.memory.provenance import (
    GLOBAL_SESSION_ID,
    MEMORY_SIGNAL,
    SYNTHESIS_SOURCE,
    MemoryProvenance,
    insert_provenance,
)
from spotify_ai.ai.memory.store import MemoryStore
from spotify_ai.db.models import AppFeedback, ConversationMemory

log = logging.getLogger(__name__)

#: Tags we write are namespaced so other writers can share a bank safely.
_TAG_PREFIX = "spotify-ai:"


@dataclass
class _RecallTelemetry:
    """Request-local recall telemetry box (safe with one shared store)."""

    source: str = "none"
    reason: str | None = None


_RECALL_TELEMETRY: ContextVar[_RecallTelemetry | None] = ContextVar(
    "spotify_ai_recall_telemetry", default=None
)

#: Request-scoped switch for Hindsight mirroring on writes.  Chat preferences
#: can disable Hindsight while still allowing the local Postgres memory store.
_HINDSIGHT_MIRROR_ENABLED: ContextVar[bool] = ContextVar(
    "spotify_ai_hindsight_mirror_enabled", default=True
)


def set_hindsight_mirroring_enabled(enabled: bool) -> Token[bool]:
    """Enable/disable Hindsight mirroring for the current task/context."""
    return _HINDSIGHT_MIRROR_ENABLED.set(bool(enabled))


def reset_hindsight_mirroring_enabled(token: Token[bool]) -> None:
    """Undo :func:`set_hindsight_mirroring_enabled`."""
    _HINDSIGHT_MIRROR_ENABLED.reset(token)


def hindsight_mirroring_enabled() -> bool:
    """Whether writes in the current context should be mirrored to Hindsight."""
    return _HINDSIGHT_MIRROR_ENABLED.get()


_SHARED_SESSION_IDS: frozenset[str] = frozenset(
    {"global", "default", "learning", "hindsight", "system"}
)

_HINDSIGHT_MEMORY_SCOPE: ContextVar[str] = ContextVar(
    "spotify_ai_hindsight_memory_scope", default="all"
)


def set_hindsight_memory_scope(scope: str) -> Token[str]:
    """Set the recall scope ('all' | 'global' | 'thread') for the current task."""
    normalized = str(scope or "all").strip().lower()
    if normalized not in ("all", "global", "thread"):
        normalized = "all"
    return _HINDSIGHT_MEMORY_SCOPE.set(normalized)


def reset_hindsight_memory_scope(token: Token[str]) -> None:
    """Undo :func:`set_hindsight_memory_scope`."""
    _HINDSIGHT_MEMORY_SCOPE.reset(token)


def hindsight_memory_scope() -> str:
    """Active Hindsight recall scope for the current task."""
    return _HINDSIGHT_MEMORY_SCOPE.get()


def _session_matches(
    row_session_id: Any, requested_session_id: str, scope: str | None = None
) -> bool:
    """Return True when a recalled Hindsight row is visible in *requested_session_id*.

    Matches Postgres ``store.py`` semantics (current session + shared ``global``
    bank) while also allowing cross-thread owner recall (``owner-*``) when
    ``scope == 'all'`` and strict single-thread isolation when ``scope == 'thread'``.
    """
    if row_session_id is None:
        return True
    row_sid = str(row_session_id).strip()
    if not row_sid:
        return True
    req_sid = str(requested_session_id or "").strip()
    if row_sid == req_sid:
        return True
    active_scope = (scope or hindsight_memory_scope()).strip().lower()
    if active_scope == "thread":
        return False
    if row_sid in _SHARED_SESSION_IDS:
        return True
    if (
        active_scope == "all"
        and req_sid.startswith("owner-")
        and row_sid.startswith("owner-")
    ):
        return True
    return False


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
        recall_timeout: float = 8.0,
        recall_wait_timeout: float = 6.0,
        max_query_chars: int = 1600,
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
        # answering from Hindsight.  The hybrid race therefore waits this long
        # for Hindsight while the Postgres lane sits ready as a fallback.
        self._recall_timeout = recall_timeout
        self._recall_wait_timeout = max(0.05, float(recall_wait_timeout))
        self._max_query_chars = max(64, int(max_query_chars))
        # The mirror is off the critical path, so it can afford to wait for a
        # slow extraction. `inline_mirror` exists for tests (and for a caller
        # that needs the mirror to have completed before returning).
        self._mirror_timeout = mirror_timeout
        self._inline_mirror = inline_mirror
        self._mirror_tasks: set[asyncio.Task[bool]] = set()
        self._client = client
        self._last_recall_source: str = "none"
        self._last_fallback_reason: str | None = None
        self._bank_ready: bool = False
        self._recall_cache: dict[
            tuple[str, str, str, int], tuple[float, list[dict[str, Any]]]
        ] = {}

    def __getattr__(self, name: str) -> Any:
        # Everything not implemented here is a Postgres concern.
        return getattr(self._local, name)

    # -------------------------------------------------------------- telemetry

    @property
    def last_recall_source(self) -> str:
        """Recall source for the current request, or the last observed one."""
        box = _RECALL_TELEMETRY.get()
        if box is not None:
            return box.source
        return self._last_recall_source

    @last_recall_source.setter
    def last_recall_source(self, value: str) -> None:
        self._last_recall_source = value
        box = _RECALL_TELEMETRY.get()
        if box is not None:
            box.source = value

    @property
    def last_fallback_reason(self) -> str | None:
        """Fallback reason for the current request, or the last observed one."""
        box = _RECALL_TELEMETRY.get()
        if box is not None:
            return box.reason
        return self._last_fallback_reason

    @last_fallback_reason.setter
    def last_fallback_reason(self, value: str | None) -> None:
        self._last_fallback_reason = value
        box = _RECALL_TELEMETRY.get()
        if box is not None:
            box.reason = value

    def _begin_recall_telemetry(self) -> None:
        """Start a fresh request-local telemetry box and reset instance state."""
        _RECALL_TELEMETRY.set(_RecallTelemetry())
        self._last_recall_source = "none"
        self._last_fallback_reason = None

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
        mirror_enabled = hindsight_mirroring_enabled()
        memory_id = await self._local.store_memory(
            session_id,
            memory_type,
            memory_text,
            provenance=provenance,
            sentiment_score=sentiment_score,
            mood_tag=mood_tag,
            mirror_to_hindsight=mirror_enabled,
        )
        if not mirror_enabled:
            # Per-turn Hindsight switch is off: keep the local Postgres write
            # but do not mirror/retain it in Hindsight.
            return memory_id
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

    async def ensure_bank(self) -> bool:
        """Create/configure the target Hindsight bank idempotently."""
        if self._bank_ready:
            return True
        try:
            await self._put(
                f"/v1/default/banks/{self._bank}",
                {
                    "reflect_mission": (
                        "Personal Spotify listening companion tracking durable artist affinities, "
                        "era arcs, mood/time-of-day habits, curated playlists, and Liked Songs."
                    ),
                    "retain_mission": (
                        "Extract durable music taste facts, era preferences, playlists themes, "
                        "liked-song anchors, and explicit likes/skips while avoiding transient noise."
                    ),
                },
                timeout=self._timeout,
            )
            self._bank_ready = True
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("hindsight ensure_bank failed (%s)", exc)
            return False

    async def health_status(self) -> dict[str, Any]:
        """Probe Hindsight daemon health and bank statistics without raising."""
        status: dict[str, Any] = {
            "enabled": True,
            "reachable": False,
            "url": self._url,
            "bank": self._bank,
            "bank_memories": None,
            "total_documents": None,
            "total_observations": None,
            "error": None,
        }
        try:
            health_payload = await self._get("/health", timeout=min(self._timeout, 2.0))
            if isinstance(health_payload, dict) and health_payload.get("status") in (
                None,
                "healthy",
                "ok",
            ):
                status["reachable"] = True
        except Exception as exc:  # noqa: BLE001
            status["error"] = f"{type(exc).__name__}: {exc}"
            return status

        try:
            stats = await self._get(
                f"/v1/default/banks/{self._bank}/stats",
                timeout=min(self._timeout, 2.5),
            )
            if isinstance(stats, dict):
                nodes = stats.get("total_nodes")
                obs = stats.get("total_observations")
                docs = stats.get("total_documents")
                status["total_documents"] = int(docs) if isinstance(docs, int) else None
                status["total_observations"] = (
                    int(obs) if isinstance(obs, int) else None
                )
                if isinstance(nodes, int):
                    status["bank_memories"] = nodes
                elif isinstance(obs, int):
                    status["bank_memories"] = obs
                self._bank_ready = True
                return status
        except Exception:  # noqa: BLE001 — fallback to /banks listing if stats absent
            pass

        with suppress(Exception):
            banks_payload = await self._get(
                "/v1/default/banks", timeout=min(self._timeout, 2.5)
            )
            for item in (banks_payload or {}).get("banks") or ():
                if isinstance(item, dict) and item.get("bank_id") == self._bank:
                    fc = item.get("fact_count")
                    status["bank_memories"] = int(fc) if isinstance(fc, int) else 0
                    self._bank_ready = True
                    return status
        status["bank_memories"] = 0
        return status

    def _build_retain_item(
        self, text: str, **tag_fields: Any
    ) -> tuple[dict[str, Any], str]:
        tag = _encode_tag(**tag_fields)
        mem_id = tag_fields.get("memory_id")
        doc_id = (
            f"spotify-ai:mem:{mem_id}"
            if mem_id is not None
            else f"spotify-ai:hash:{abs(hash(text))}"
        )
        metadata: dict[str, str] = {}
        for key, value in tag_fields.items():
            if value is None:
                continue
            if isinstance(value, (list, dict)):
                metadata[key] = json.dumps(value, separators=(",", ":"))
            else:
                metadata[key] = str(value)
        item: dict[str, Any] = {
            "content": text,
            "context": str(tag_fields.get("memory_type") or "observation"),
            "document_id": doc_id,
            "tags": [tag],
            "metadata": metadata,
            "update_mode": "replace",
        }
        return item, tag

    async def _retain(self, text: str, **tag_fields: Any) -> bool:
        item, tag = self._build_retain_item(text, **tag_fields)
        body = {
            "items": [item],
            "document_tags": [tag],
            "async": False,
        }
        try:
            response = await self._post(
                f"/v1/default/banks/{self._bank}/memories",
                body,
                timeout=self._mirror_timeout,
            )
            if response.get("success") is not True or response.get("items_count") != 1:
                raise ValueError("Hindsight did not confirm retention")
        except Exception as exc:  # noqa: BLE001 - never break a write over this
            log.warning("hindsight retain failed (%s); memory stays in postgres", exc)
            if (memory_id := tag_fields.get("memory_id")) is not None:
                await self._local.record_hindsight_delivery(memory_id, success=False)
            return False
        self._recall_cache.clear()
        if (memory_id := tag_fields.get("memory_id")) is not None:
            await self._local.record_hindsight_delivery(memory_id, success=True)
        return True

    async def mirror_batch(
        self, memories: list[dict[str, Any]], *, batch_size: int = 4
    ) -> int:
        """Mirror a batch of structured memory records into Hindsight idempotently."""
        if not memories:
            return 0
        await self.ensure_bank()
        mirrored = 0
        for start in range(0, len(memories), max(1, batch_size)):
            chunk = memories[start : start + max(1, batch_size)]
            items: list[dict[str, Any]] = []
            for entry in chunk:
                content = str(
                    entry.get("memory_text") or entry.get("content") or ""
                ).strip()
                if not content:
                    continue
                item, _ = self._build_retain_item(
                    content,
                    memory_id=entry.get("id") or entry.get("insight_id"),
                    session_id=entry.get("session_id") or GLOBAL_SESSION_ID,
                    memory_type=entry.get("memory_type")
                    or entry.get("category")
                    or "observation",
                    sentiment_score=entry.get("sentiment_score"),
                    mood_tag=entry.get("mood_tag"),
                    topic=entry.get("topic"),
                )
                items.append(item)
            if not items:
                continue
            try:
                response = await self._post(
                    f"/v1/default/banks/{self._bank}/memories",
                    {"items": items, "async": False},
                    timeout=self._mirror_timeout,
                )
                if response.get("success") is not True or response.get(
                    "items_count"
                ) != len(items):
                    raise ValueError("Hindsight did not confirm batch retention")
                mirrored += len(items)
            except Exception as exc:  # noqa: BLE001
                log.warning("hindsight mirror_batch failed (%s)", exc)
        return mirrored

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
        # Run Hindsight and Postgres lanes concurrently; whichever answers first wins.
        # Start a fresh request-local telemetry box at entry so a slow/cancelled
        # lane or concurrent request can never leave a stale source or reason.
        self._begin_recall_telemetry()
        query_key = self._query_for_hindsight(query_text)
        scope = hindsight_memory_scope()
        cache_key = (self._bank, session_id, query_key, int(top_k))
        now = time.monotonic()
        cached = self._recall_cache.get(cache_key)
        if cached is not None and now - cached[0] < 60.0:
            self.last_recall_source = "hindsight_cache"
            filtered = [
                dict(row)
                for row in cached[1]
                if _session_matches(row.get("session_id"), session_id, scope)
            ]
            if filtered:
                return filtered
            self.last_recall_source = "postgres_fallback"
            self.last_fallback_reason = "cached_hindsight_session_mismatch"
        h_task = asyncio.create_task(self._recall(query_key, top_k))

        async def _delayed_local() -> list[dict[str, Any]]:
            await asyncio.sleep(0.05)
            return await self._local.recall_hybrid(
                session_id=session_id,
                query_text=query_text,
                top_k=top_k,
                candidate_k=candidate_k,
                threshold=threshold,
            )

        l_task = asyncio.create_task(_delayed_local())

        def _remember_hindsight(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            filtered = [
                dict(row)
                for row in rows
                if _session_matches(row.get("session_id"), session_id, scope)
            ]
            if not filtered:
                self.last_recall_source = "postgres_fallback"
                self.last_fallback_reason = "hindsight_session_mismatch"
                return []
            self._recall_cache[cache_key] = (now, filtered)
            if len(self._recall_cache) > 256:
                self._recall_cache.clear()
            self.last_recall_source = "hindsight"
            self.last_fallback_reason = None
            return filtered

        def _remember_local(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            self.last_recall_source = "postgres_fallback"
            if self.last_fallback_reason is None:
                self.last_fallback_reason = self._default_fallback_reason(h_task.done())
            return rows

        try:
            # Prefer Hindsight while it has time to answer; Postgres runs in
            # parallel and only wins if Hindsight errors, returns nothing, or
            # exceeds the wait budget.
            h_rows: list[dict[str, Any]] = []
            try:
                h_rows = await asyncio.wait_for(
                    asyncio.shield(h_task), timeout=self._recall_wait_timeout
                )
            except Exception:  # noqa: BLE001 — _recall already records its reason
                h_rows = []
            if h_rows:
                filtered = _remember_hindsight(h_rows)
                if filtered:
                    return filtered

            if not l_task.done():
                try:
                    await asyncio.wait_for(
                        asyncio.shield(l_task), timeout=self._recall_wait_timeout
                    )
                except Exception as exc:  # noqa: BLE001 — local lane may fail too
                    self.last_fallback_reason = self.last_fallback_reason or (
                        f"{type(exc).__name__}: {exc}"
                    )
                    return _remember_local([])
            try:
                local_rows = l_task.result()
            except Exception as exc:  # noqa: BLE001
                self.last_fallback_reason = self.last_fallback_reason or (
                    f"{type(exc).__name__}: {exc}"
                )
                local_rows = []
            return _remember_local(local_rows)
        finally:
            for task in (h_task, l_task):
                if not task.done():
                    task.cancel()

    @staticmethod
    def _default_fallback_reason(hindsight_done: bool) -> str:
        return (
            "hindsight_returned_no_rows"
            if hindsight_done
            else "hindsight_lane_slower_than_postgres"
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

    async def recall_hindsight_only(
        self,
        *,
        session_id: str,
        query_text: str,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """Recall from Hindsight alone — never falling back to Postgres."""
        self._begin_recall_telemetry()
        rows = await self._recall(query_text, top_k)
        if not rows:
            return []
        scope = hindsight_memory_scope()
        filtered = [
            dict(row)
            for row in rows
            if _session_matches(row.get("session_id"), session_id, scope)
        ]
        if not filtered:
            self.last_recall_source = "postgres_fallback"
            self.last_fallback_reason = "hindsight_session_mismatch"
        return filtered

    async def recall_all(
        self, session_id: str, top_k: int = 5, threshold: float | None = None
    ) -> list[dict[str, Any]]:
        # No query to give Hindsight, so this stays a local concern.
        self._begin_recall_telemetry()
        self.last_recall_source = "postgres_local"
        self.last_fallback_reason = None
        return await self._local.recall_all(session_id, top_k, threshold)

    def _query_for_hindsight(self, query_text: str) -> str:
        """Collapse whitespace and cap the query before sending it.

        Hindsight truncates oversized recall queries (default 500 tokens) and
        still pays to parse them; assistant replies or LLM reasoning passed as
        a query can be thousands of tokens.  1600 characters keeps the request
        under the default cap without wasting daemon work.
        """
        return " ".join(str(query_text or "").split())[: self._max_query_chars]

    async def _recall(self, query_text: str, top_k: int) -> list[dict[str, Any]]:
        """Ask Hindsight; return [] (never raise) so callers can fall back."""
        try:
            payload = await self._post(
                f"/v1/default/banks/{self._bank}/memories/recall",
                {"query": self._query_for_hindsight(query_text)},
                timeout=self._recall_timeout,
            )
        except Exception as exc:  # noqa: BLE001 - fallback lives in the callers
            self.last_recall_source = "postgres_fallback"
            self.last_fallback_reason = f"{type(exc).__name__}: {exc}"
            log.warning(
                "hindsight recall failed (%s); falling back to postgres recall", exc
            )
            return []

        results = payload.get("results") if isinstance(payload, dict) else payload
        rows: list[dict[str, Any]] = []
        for item in results or ():
            row = self._to_row(item)
            if row is not None:
                rows.append(row)
            if len(rows) >= top_k:
                break
        if rows:
            self.last_recall_source = "hindsight"
            self.last_fallback_reason = None
        else:
            self.last_recall_source = "postgres_fallback"
            self.last_fallback_reason = (
                "unmappable_hindsight_results" if results else "empty_hindsight_results"
            )
            if results:
                log.warning(
                    "hindsight recall returned %d unmappable results; using postgres fallback",
                    len(results),
                )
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
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        raw_mid = tag.get("memory_id") or meta.get("memory_id")
        memory_id: int | None = None
        if isinstance(raw_mid, int):
            memory_id = raw_mid
        elif isinstance(raw_mid, str) and raw_mid.isdigit():
            memory_id = int(raw_mid)
        if memory_id is None:
            memory_id = abs(hash(str(item.get("id") or text))) % (2**31)
        mtype = (
            tag.get("memory_type")
            or meta.get("memory_type")
            or item.get("type")
            or "observation"
        )
        raw_conf = tag.get("confidence") or meta.get("confidence")
        try:
            confidence = float(raw_conf) if raw_conf is not None else 1.0
        except TypeError, ValueError:
            confidence = 1.0
        raw_sent = tag.get("sentiment_score") or meta.get("sentiment_score")
        try:
            sentiment_score = float(raw_sent) if raw_sent is not None else None
        except TypeError, ValueError:
            sentiment_score = None
        return {
            "id": memory_id,
            "memory_type": mtype,
            "category": mtype,
            "content": text,
            "memory_text": text,
            "session_id": tag.get("session_id") or meta.get("session_id"),
            "confidence": confidence,
            "sentiment_score": sentiment_score,
            "mood_tag": tag.get("mood_tag") or meta.get("mood_tag"),
            "retired": False,
            "created_at": item.get("created_at") or item.get("occurred_start"),
            "last_recalled_at": None,
            "source": "hindsight",
        }

    # ------------------------------------------------------------- plumbing

    def _client_for(self) -> httpx.AsyncClient:  # kept for callers/tests
        if self._client is not None:
            return self._client
        return httpx.AsyncClient(timeout=self._timeout)

    async def _get(self, path: str, *, timeout: float | None = None) -> dict[str, Any]:
        url = f"{self._url}{path}"
        deadline = timeout if timeout is not None else self._timeout
        if self._client is not None:
            response = await self._client.get(url, timeout=deadline)
        else:
            async with httpx.AsyncClient(timeout=deadline) as client:
                response = await client.get(url)
        response.raise_for_status()
        return response.json()

    async def _put(
        self, path: str, body: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        url = f"{self._url}{path}"
        deadline = timeout if timeout is not None else self._timeout
        if self._client is not None:
            response = await self._client.put(url, json=body, timeout=deadline)
        else:
            async with httpx.AsyncClient(timeout=deadline) as client:
                response = await client.put(url, json=body)
        response.raise_for_status()
        return response.json()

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

    async def synthesize(
        self,
        session: AsyncSession,
        *,
        min_cluster_size: int = 2,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """Run synthesis over atomic memories, creating insights in DB and Hindsight."""
        return await run_hindsight_synthesis(
            session,
            session_id=GLOBAL_SESSION_ID,
            min_cluster_size=min_cluster_size,
            force=force,
            store=self,
        )


# ---------------------------------------------------------------------------
# Synthesis Pipeline & Fallback Clustering
# ---------------------------------------------------------------------------

_GENRE_KEYWORDS: dict[str, str] = {
    "rock": "Rock & Alternative",
    "metalcore": "Metalcore & Heavy Rock",
    "post-hardcore": "Post-Hardcore",
    "hip-hop": "Hip-Hop & Rap",
    "rap": "Hip-Hop & Rap",
    "indie": "Indie & Bedroom Pop",
    "electronic": "Electronic & Dance",
    "ambient": "Ambient & Downtempo",
    "pop": "Modern Pop",
    "jazz": "Jazz & Instrumental",
    "acoustic": "Acoustic & Folk",
    "folk": "Folk & Singer-Songwriter",
}

_SEMANTIC_TOPIC_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("era", "timeline", "year span", "nostalgia"), "Era & Year Listening Arcs"),
    (
        ("listening clock", "late-night", "morning", "weekend", "weekday", "seasonal"),
        "Listening Clock & Seasonal Habits",
    ),
    (("playlist", "curated", "curatorship"), "Playlist Curatorship Themes"),
    (
        ("liked songs", "saved tracks", "permanent", "repeat", "completion", "skipped"),
        "Liked Catalog & Repeat Loyalty",
    ),
)


def _summarize_cluster_group(group: list[Any], topic: str) -> str:
    """Build a non-boilerplate, evidence-grounded summary naming details from *group*."""
    snippets: list[str] = []
    for item in group[:4]:
        raw = str(getattr(item, "memory_text", "") or "").strip()
        if not raw:
            continue
        snippet = raw.rstrip(".")
        if len(snippet) > 140:
            snippet = snippet[:137].rstrip() + "..."
        if snippet not in snippets:
            snippets.append(snippet)
    evidence = " | ".join(snippets) if snippets else f"{topic} listening evidence"
    return f"{topic} ({len(group)} signals): {evidence}."


def _create_cluster_payload(group: list[Any], topic: str) -> dict[str, Any]:
    source_ids = sorted([int(m.id) for m in group])
    sentiments = [
        float(m.sentiment_score)
        for m in group
        if getattr(m, "sentiment_score", None) is not None
    ]
    avg_sentiment = round(sum(sentiments) / len(sentiments), 2) if sentiments else 0.70

    moods = [
        getattr(m, "mood_tag", None) for m in group if getattr(m, "mood_tag", None)
    ]
    mood_tag = Counter(moods).most_common(1)[0][0] if moods else "neutral"

    return {
        "topic": topic,
        "content": _summarize_cluster_group(group, topic),
        "memories": group,
        "source_memory_ids": source_ids,
        "avg_sentiment": avg_sentiment,
        "mood_tag": mood_tag,
    }


def _update_cluster_payload(cluster: dict[str, Any]) -> None:
    group = cluster["memories"]
    topic = cluster["topic"]
    source_ids = sorted([int(m.id) for m in group])
    sentiments = [
        float(m.sentiment_score)
        for m in group
        if getattr(m, "sentiment_score", None) is not None
    ]
    avg_sentiment = round(sum(sentiments) / len(sentiments), 2) if sentiments else 0.70

    moods = [
        getattr(m, "mood_tag", None) for m in group if getattr(m, "mood_tag", None)
    ]
    mood_tag = Counter(moods).most_common(1)[0][0] if moods else "neutral"

    cluster["source_memory_ids"] = source_ids
    cluster["avg_sentiment"] = avg_sentiment
    cluster["mood_tag"] = mood_tag
    cluster["content"] = _summarize_cluster_group(group, topic)


def cluster_memories(
    memories: list[Any], min_cluster_size: int = 2
) -> list[dict[str, Any]]:
    """Deterministically cluster atomic memories into higher-level pattern groups."""
    if not memories:
        return []

    if len(memories) < min_cluster_size:
        return [_create_cluster_payload(memories, topic="Unified Music Preferences")]

    buckets: dict[str, list[Any]] = defaultdict(list)
    assigned_ids: set[int] = set()

    # 1. Match on genre / style keywords
    for mem in memories:
        text_lower = (getattr(mem, "memory_text", "") or "").lower()
        matched_genre = None
        for kw, genre_label in _GENRE_KEYWORDS.items():
            if kw in text_lower:
                matched_genre = genre_label
                break
        if matched_genre:
            buckets[matched_genre].append(mem)
            assigned_ids.add(mem.id)

    # 2. Match semantic domains (extended history eras, clock, playlists, liked anchors)
    for mem in memories:
        if mem.id in assigned_ids:
            continue
        text_lower = (getattr(mem, "memory_text", "") or "").lower()
        for keywords, topic_label in _SEMANTIC_TOPIC_RULES:
            if any(kw in text_lower for kw in keywords):
                buckets[topic_label].append(mem)
                assigned_ids.add(mem.id)
                break

    # 3. For unassigned, match by mood_tag if present
    for mem in memories:
        if mem.id in assigned_ids:
            continue
        mood = (getattr(mem, "mood_tag", "") or "").strip().lower()
        if mood and mood != "neutral":
            buckets[f"{mood.title()} Mood Sessions"].append(mem)
            assigned_ids.add(mem.id)

    unassigned = [m for m in memories if m.id not in assigned_ids]

    clusters: list[dict[str, Any]] = []
    leftovers: list[Any] = []

    for topic, group in buckets.items():
        if len(group) >= min_cluster_size:
            clusters.append(_create_cluster_payload(group, topic=topic))
        else:
            leftovers.extend(group)

    leftovers.extend(unassigned)
    leftovers.sort(key=lambda m: getattr(m, "id", 0))

    chunk_size = max(min_cluster_size, 2)
    for i in range(0, len(leftovers), chunk_size):
        chunk = leftovers[i : i + chunk_size]
        if len(chunk) >= min_cluster_size:
            clusters.append(
                _create_cluster_payload(
                    chunk, topic="Eclectic Listening & Library Favorites"
                )
            )
        elif clusters:
            last = clusters[-1]
            last["memories"].extend(chunk)
            _update_cluster_payload(last)

    return clusters


async def prune_duplicate_boilerplate(session: AsyncSession) -> int:
    """Remove legacy repetitive 'Consistent listening affinity' boilerplate rows."""
    res = await session.execute(
        select(ConversationMemory).where(
            ConversationMemory.memory_type == "behavioral_pattern"
        )
    )
    rows = list(res.scalars().all())
    if not rows:
        return 0
    delete_ids: list[int] = []
    seen_texts: set[str] = set()
    for row in sorted(rows, key=lambda r: int(r.id), reverse=True):
        txt = (row.memory_text or "").strip()
        is_legacy_spam = txt.startswith(
            "Synthesized behavioral pattern: Consistent listening affinity for "
        )
        norm = " ".join(txt.lower().split())
        if is_legacy_spam or norm in seen_texts:
            delete_ids.append(int(row.id))
        else:
            seen_texts.add(norm)
    if not delete_ids:
        return 0
    await session.execute(
        delete(AppFeedback).where(
            AppFeedback.signal == MEMORY_SIGNAL,
            AppFeedback.context["memory_id"].astext.in_([str(i) for i in delete_ids]),
        )
    )
    await session.execute(
        delete(ConversationMemory).where(ConversationMemory.id.in_(delete_ids))
    )
    await session.flush()
    return len(delete_ids)


async def run_hindsight_synthesis(
    session: AsyncSession,
    *,
    session_id: str = GLOBAL_SESSION_ID,
    min_cluster_size: int = 2,
    force: bool = False,
    store: HindsightMemoryStore | None = None,
    on_progress: Callable[[int, str], None] | None = None,
) -> list[dict[str, Any]]:
    """Group related atomic memories and create/update higher-level behavioral insight entries.

    Stores linkage metadata inside ``app_feedback.context`` to strictly preserve the
    golden schema hash of ``public.conversation_memory``.
    """
    if on_progress:
        on_progress(15, "collecting")
    stmt = (
        select(ConversationMemory)
        .where(ConversationMemory.memory_type.in_(["preference", "observation"]))
        .order_by(ConversationMemory.id.asc())
    )
    res = await session.execute(stmt)
    atomic_memories = list(res.scalars().all())
    if not atomic_memories:
        return []

    existing_norm_texts: set[str] = set()
    with suppress(Exception):
        bp_res = await session.execute(
            select(ConversationMemory.memory_text).where(
                ConversationMemory.memory_type == "behavioral_pattern"
            )
        )
        for (txt,) in bp_res.fetchall():
            if isinstance(txt, str) and txt.strip():
                existing_norm_texts.add(" ".join(txt.lower().split()))

    candidates = atomic_memories
    if not force:
        fb_stmt = select(AppFeedback.context).where(
            AppFeedback.signal == MEMORY_SIGNAL,
            AppFeedback.source == SYNTHESIS_SOURCE,
        )
        fb_res = await session.execute(fb_stmt)
        already_linked: set[int] = set()
        for ctx in fb_res.scalars().all():
            if isinstance(ctx, dict):
                ids = ctx.get("source_memory_ids") or ctx.get("details", {}).get(
                    "source_memory_ids", []
                )
                if isinstance(ids, list):
                    for sid in ids:
                        try:
                            already_linked.add(int(sid))
                        except ValueError, TypeError:
                            pass
        candidates = [m for m in atomic_memories if m.id not in already_linked]

    if not candidates:
        return []

    if on_progress:
        on_progress(45, "clustering")
    clusters = cluster_memories(candidates, min_cluster_size=min_cluster_size)
    if not clusters:
        return []

    if on_progress:
        on_progress(65, "synthesizing")
    created_insights: list[dict[str, Any]] = []
    to_mirror: list[dict[str, Any]] = []
    for cl in clusters:
        source_ids = cl["source_memory_ids"]
        topic = cl["topic"]
        content = cl["content"]
        norm = " ".join(content.lower().split())
        if norm in existing_norm_texts:
            continue
        existing_norm_texts.add(norm)
        avg_sentiment = cl["avg_sentiment"]
        mood = cl["mood_tag"]
        now = datetime.now(UTC)

        insight_row = ConversationMemory(
            session_id=session_id,
            memory_type="behavioral_pattern",
            memory_text=content,
            sentiment_score=avg_sentiment,
            mood_tag=mood,
            created_at=now,
        )
        session.add(insight_row)
        await session.flush()
        insight_id = int(insight_row.id)

        prov = MemoryProvenance(
            source=SYNTHESIS_SOURCE,
            observed_at=now,
            confidence=0.92,
            rule="hindsight.synthesis",
            note=f"Synthesized from {len(source_ids)} memories: {topic}",
            details={
                "source_memory_ids": source_ids,
                "topic": topic,
                "cluster_size": len(source_ids),
            },
        )
        await insert_provenance(
            session,
            memory_id=insight_id,
            memory_type="behavioral_pattern",
            session_id=session_id,
            provenance=prov,
        )
        await session.flush()

        to_mirror.append(
            {
                "id": insight_id,
                "session_id": session_id,
                "memory_type": "behavioral_pattern",
                "memory_text": content,
                "sentiment_score": avg_sentiment,
                "mood_tag": mood,
                "topic": topic,
            }
        )
        created_insights.append(
            {
                "insight_id": insight_id,
                "topic": topic,
                "content": content,
                "source_memory_ids": source_ids,
                "created_at": now.isoformat(),
            }
        )

    if store is not None and to_mirror:
        if on_progress:
            on_progress(85, "mirroring")
        await store.mirror_batch(to_mirror)

    if on_progress:
        on_progress(100, "done")
    return created_insights
