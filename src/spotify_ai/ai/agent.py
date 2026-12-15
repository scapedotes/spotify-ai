"""Unified tool-calling chat agent collapsing intent silos into composable tools.

Provides a bounded ReAct loop over ``LLMClient.invoke_with_tools`` with direct
access to Hindsight memory, extended listening history, user playlists and Liked
Songs, live Spotify catalog search, recommendations, playlist creation/updates,
Liked Songs toggling, and Spotify Connect playback controls.

Models or mock doubles that do not implement tool calling raise
``NotImplementedError``, allowing ``Router`` to fall back seamlessly to the
legacy ``IntentClassifier`` + single-handler pipeline.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

import httpx
from sqlalchemy import text

from spotify_ai.ai.handlers import HandlerResult, Intent
from spotify_ai.ai.handlers.playback_handler import PlaybackHandler, owner_access
from spotify_ai.ai.handlers.playlist_handler import (
    DESCRIPTION_LIMIT,
    PLAYLIST_CAPABILITY,
    _card,
)
from spotify_ai.ai.handlers.sql_handler import SQLQueryHandler
from spotify_ai.ai.memory import injector as memory_injector_mod
from spotify_ai.ai.memory import lifecycle as memory_lifecycle
from spotify_ai.ai.memory.provenance import MemoryProvenance, MemorySource
from spotify_ai.ai.memory.scorer import score_memory_text
from spotify_ai.db.session import async_session_factory
from spotify_ai.services import playlist_creation
from spotify_ai.services.spotify_rate_limit import (
    get_cached_search,
    set_cached_search,
    spotify_request_async,
)
from spotify_ai.services.spotify_service import SPOTIFY_API_BASE

logger = logging.getLogger(__name__)

_MAX_STEPS = 6

_AGENT_SYSTEM_PROMPT = """You are the user's personal Spotify AI assistant inside an interactive music workspace.
You have direct composable tools for Hindsight memory, their full extended Spotify listening history, all of their playlists and Liked Songs, live Spotify catalog search, track recommendations, playlist creation/updates, Liked Songs toggling, and Spotify Connect playback.

Rules:
- For compound requests ("find X I haven't liked from 2023, build a playlist, and play the first one"), execute the tools step-by-step in logical order before writing your final reply.
- Never invent track URIs, Spotify IDs, playlist URLs, or listening statistics; cite only values observed from tool results (and already-injected Hindsight/system context).
- When creating a playlist from discovered/recommended tracks, pass exact {name, artist, uri} pairs returned by tools so every track resolves cleanly.
- If Spotify Connect playback or an action returns blocked/missing_scope/no_device, report the honest reason clearly while still delivering any earlier playlist or recommendations created.
- Keep your final answer concise, specific, and grounded."""


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "recall_hindsight_memory",
        "description": (
            "Search the user's Hindsight + Postgres musical memories (preferences, "
            "era affinities, moods, artist feelings, past playlist choices, and explicit notes)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Semantic search query"},
                "top_k": {"type": "integer", "default": 5, "minimum": 1, "maximum": 15},
            },
            "required": ["query"],
        },
    },
    {
        "name": "save_hindsight_memory",
        "description": (
            "Save a new musical preference, artist opinion, mood rule, or listening "
            "note to durable Postgres + Hindsight memory."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "Concise preference statement",
                },
                "memory_type": {
                    "type": "string",
                    "enum": ["preference", "taste", "fact", "observation"],
                    "default": "preference",
                },
            },
            "required": ["content"],
        },
    },
    {
        "name": "query_extended_history",
        "description": (
            "Query the user's PostgreSQL extended Spotify listening history. "
            "Supports artist/track search, year or era filters, time-of-day hour range, "
            "excluding already-liked songs, or an arbitrary natural-language analytics question."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "artist": {"type": "string", "default": ""},
                "track": {"type": "string", "default": ""},
                "year": {"type": "integer"},
                "era_start_year": {"type": "integer"},
                "era_end_year": {"type": "integer"},
                "hour_start": {"type": "integer", "minimum": 0, "maximum": 23},
                "hour_end": {"type": "integer", "minimum": 0, "maximum": 23},
                "exclude_liked": {"type": "boolean", "default": False},
                "sort_by": {
                    "type": "string",
                    "enum": ["plays", "recent", "top_artists"],
                    "default": "plays",
                },
                "limit": {
                    "type": "integer",
                    "default": 12,
                    "minimum": 1,
                    "maximum": 30,
                },
                "sql_question": {
                    "type": "string",
                    "description": "Optional NL analytics question for arbitrary aggregation",
                },
            },
        },
    },
    {
        "name": "query_playlists_and_likes",
        "description": (
            "Inspect the user's synced Spotify playlists, playlist tracks, and "
            "Liked Songs in Postgres."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "playlist_name": {"type": "string", "default": ""},
                "include_liked": {"type": "boolean", "default": True},
                "limit": {
                    "type": "integer",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 50,
                },
            },
        },
    },
    {
        "name": "search_spotify_catalog",
        "description": (
            "Search live Spotify Web API catalog (and local library fallback) for tracks, "
            "returning URIs, IDs, album art, preview URLs, durations, and whether each track is liked."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Track, artist, genre, or mood query",
                },
                "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20},
                "exclude_liked": {"type": "boolean", "default": False},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_recommendations",
        "description": (
            "Generate playable, saveable Spotify track recommendations matching a vibe, "
            "era, or seed artist/track grounded in Hindsight memory and library history."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "mood_or_vibe": {"type": "string"},
                "seed_artist": {"type": "string", "default": ""},
                "seed_track": {"type": "string", "default": ""},
                "era": {"type": "string", "default": ""},
                "exclude_liked": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 15},
            },
            "required": ["mood_or_vibe"],
        },
    },
    {
        "name": "create_or_update_playlist",
        "description": (
            "Create a new Spotify playlist, add tracks, remove tracks, or reorder tracks "
            "in an existing playlist_id, syncing directly to Spotify."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "add_tracks", "remove_tracks", "reorder_tracks"],
                    "default": "create",
                },
                "name": {
                    "type": "string",
                    "description": "Playlist name for action=create",
                },
                "description": {"type": "string", "default": ""},
                "playlist_id": {"type": "string", "default": ""},
                "range_start": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "0-based start index for action=reorder_tracks",
                },
                "insert_before": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "0-based target index for action=reorder_tracks",
                },
                "range_length": {
                    "type": "integer",
                    "default": 1,
                    "minimum": 1,
                    "description": "Number of consecutive tracks to move for action=reorder_tracks",
                },
                "tracks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "artist": {"type": "string"},
                            "uri": {"type": "string"},
                        },
                        "required": ["name", "artist"],
                    },
                },
            },
        },
    },
    {
        "name": "control_playback",
        "description": (
            "Control Spotify Connect playback: play (with optional spotify uri or context_uri), "
            "pause, resume, next, previous, seek, shuffle, repeat, queue, transfer, devices, "
            "volume_up, or volume_down."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "play",
                        "pause",
                        "resume",
                        "next",
                        "previous",
                        "seek",
                        "shuffle",
                        "repeat",
                        "queue",
                        "transfer",
                        "devices",
                        "volume_up",
                        "volume_down",
                    ],
                },
                "uri": {"type": "string", "default": ""},
                "context_uri": {"type": "string", "default": ""},
                "device_id": {"type": "string", "default": ""},
                "position_ms": {"type": "integer", "minimum": 0},
                "shuffle": {"type": "boolean"},
                "repeat_state": {"type": "string", "enum": ["track", "context", "off"]},
                "query": {"type": "string", "default": ""},
            },
            "required": ["action"],
        },
    },
    {
        "name": "toggle_liked_song",
        "description": "Save or remove a Spotify track in the user's Liked Songs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "spotify_id_or_uri": {"type": "string"},
                "liked": {"type": "boolean", "default": True},
                "track_name": {"type": "string", "default": ""},
                "artist_name": {"type": "string", "default": ""},
            },
            "required": ["spotify_id_or_uri"],
        },
    },
    {
        "name": "orchestrate_app",
        "description": (
            "Control SpotRecap app features directly from chat: navigate to a route, "
            "adjust /recommend Novelty/Diversity sliders, trigger a Seed Track lookup, "
            "or update UI theme."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["navigate", "adjust_recommend", "seed_track_lookup", "set_theme"],
                },
                "route": {
                    "type": "string",
                    "description": "Target route for navigate (e.g. /recommend, /memory, /insights, /library, /explore, /visualizer, /quiz, /compatibility, /settings).",
                },
                "novelty": {
                    "type": "number",
                    "description": "Novelty slider value 0-100 for adjust_recommend.",
                },
                "diversity": {
                    "type": "number",
                    "description": "Diversity slider value 0-100 for adjust_recommend.",
                },
                "seed_query": {
                    "type": "string",
                    "description": "Track name or artist for seed_track_lookup.",
                },
                "theme": {
                    "type": "string",
                    "enum": ["dark", "light"],
                    "description": "Target UI theme for set_theme.",
                },
            },
            "required": ["action"],
        },
    },
]


def _extract_track_id(value: str | None) -> str:
    raw = str(value or "").strip()
    if raw.startswith("spotify:track:"):
        return raw.rsplit(":", 1)[-1]
    if "open.spotify.com/track/" in raw:
        return raw.rsplit("/", 1)[-1].split("?", 1)[0]
    return raw


def _normalise_spotify_track(
    item: dict[str, Any], liked_ids: set[str]
) -> dict[str, Any] | None:
    uri = item.get("uri")
    sid = item.get("id") or _extract_track_id(uri)
    if not isinstance(uri, str) or not uri.startswith("spotify:track:"):
        if sid:
            uri = f"spotify:track:{sid}"
        else:
            return None
    artists = ", ".join(
        a.get("name", "")
        for a in (item.get("artists") or [])
        if isinstance(a, dict) and a.get("name")
    )
    album_obj = item.get("album") or {}
    images = album_obj.get("images") or []
    image_url = images[0].get("url") if images and isinstance(images[0], dict) else None
    out: dict[str, Any] = {
        "spotify_id": sid,
        "uri": uri,
        "name": item.get("name") or "",
        "artist": artists or item.get("artist") or "",
        "album": album_obj.get("name")
        if isinstance(album_obj, dict)
        else item.get("album"),
        "duration_ms": item.get("duration_ms"),
        "liked": sid in liked_ids if sid else False,
    }
    if image_url:
        out["image_url"] = image_url
    if item.get("preview_url"):
        out["preview_url"] = item["preview_url"]
    return out


async def _local_liked_ids() -> set[str]:
    try:
        async with async_session_factory() as session:
            rows = (
                (
                    await session.execute(
                        text(
                            """
                        SELECT t.spotify_uri
                        FROM saved_tracks s
                        JOIN tracks t ON t.id = s.track_id
                        """
                        )
                    )
                )
                .scalars()
                .all()
            )
        return {_extract_track_id(uri) for uri in rows if uri}
    except Exception:  # noqa: BLE001 — unit tests may run without a DB
        return set()


async def _spotify_saved_set(
    token: str | None, ids: list[str], fallback: set[str]
) -> set[str]:
    clean = [tid for tid in ids if tid][:50]
    if not token or not clean:
        return fallback
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await spotify_request_async(
                client,
                "GET",
                f"{SPOTIFY_API_BASE}/me/tracks/contains",
                headers={"Authorization": f"Bearer {token}"},
                params={"ids": ",".join(clean)},
            )
        if resp.status_code == 200:
            flags = resp.json()
            if isinstance(flags, list) and len(flags) == len(clean):
                return {tid for tid, flag in zip(clean, flags) if flag}
    except httpx.HTTPError:
        pass
    return fallback


async def _spotify_search(
    token: str, query: str, limit: int, liked_ids: set[str]
) -> list[dict[str, Any]]:
    cache_key = f"agent_search:{query.strip().lower()}:{min(max(limit, 1), 20)}"
    cached = get_cached_search(cache_key)
    if isinstance(cached, list):
        return [dict(item, liked=(item.get("spotify_id") in liked_ids)) for item in cached]
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await spotify_request_async(
                client,
                "GET",
                f"{SPOTIFY_API_BASE}/search",
                headers={"Authorization": f"Bearer {token}"},
                params={"q": query, "type": "track", "limit": min(max(limit, 1), 20)},
            )
        if resp.status_code != 200:
            return []
        items = (resp.json().get("tracks") or {}).get("items") or []
    except httpx.HTTPError:
        return []
    candidate_ids = [
        str(it.get("id")) for it in items if isinstance(it, dict) and it.get("id")
    ]
    live_liked = await _spotify_saved_set(token, candidate_ids, liked_ids)
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        row = _normalise_spotify_track(item, live_liked)
        if row is not None:
            out.append(row)
    if out:
        set_cached_search(cache_key, [dict(r) for r in out])
    return out


class ToolCallingAgent:
    """Unified multi-tool chat execution loop over ``LLMClient.invoke_with_tools``."""

    def __init__(
        self,
        llm: Any,
        memory_store: Any = None,
        *,
        max_steps: int = _MAX_STEPS,
    ) -> None:
        self.llm = llm
        self.memory_store = memory_store
        self.max_steps = max_steps

    async def run(
        self,
        question: str,
        *,
        context: list[dict[str, Any]] | None = None,
        session_id: str = "default",
    ) -> tuple[Intent, HandlerResult]:
        """Execute a full tool-calling turn and return ``(Intent, HandlerResult)``."""
        history: list[dict[str, Any]] = list(context or [])
        system_messages = [
            m["content"]
            for m in history
            if m.get("role") == "system" and m.get("content")
        ]
        system_prompt = _AGENT_SYSTEM_PROMPT
        if system_messages:
            system_prompt += "\n\nRecalled user context:\n" + "\n\n".join(
                system_messages
            )
        convo_messages: list[dict[str, Any]] = [
            m for m in history if m.get("role") in ("user", "assistant")
        ]
        if not convo_messages or convo_messages[-1].get("content") != question:
            convo_messages.append({"role": "user", "content": question})

        state: dict[str, Any] = {
            "session_id": session_id,
            "question": question,
            "tool_calls": [],
            "memory_entries": [],
            "artifacts": {},
            "artifact_order": [],
            "intents_seen": [],
            "verified_tracks_by_uri": {},
            "verified_tracks_by_key": {},
        }

        final_text = ""
        for _step in range(self.max_steps):
            response = await self.llm.invoke_with_tools(
                system_prompt,
                convo_messages,
                TOOL_SCHEMAS,
                max_tokens=2048,
            )
            if not response.tool_calls:
                final_text = (response.text or "").strip()
                break

            assistant_blocks: list[dict[str, Any]] = []
            if response.text:
                assistant_blocks.append({"type": "text", "text": response.text})
            for tc in response.tool_calls:
                assistant_blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.id or f"call_{len(state['tool_calls'])}",
                        "name": tc.name,
                        "input": tc.input or {},
                    }
                )
            convo_messages.append({"role": "assistant", "content": assistant_blocks})

            tool_results_blocks: list[dict[str, Any]] = []
            for tc in response.tool_calls:
                call_id = tc.id or f"call_{len(state['tool_calls'])}"
                output = await self._execute_tool(tc.name, tc.input or {}, state)
                state["tool_calls"].append({"tool": tc.name, "params": tc.input or {}})
                tool_results_blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": json.dumps(output, default=str)[:8000],
                    }
                )
            convo_messages.append({"role": "user", "content": tool_results_blocks})

        if not final_text:
            final_text = await self.llm.invoke(
                system_prompt,
                convo_messages,
                max_tokens=1536,
            )

        intent = self._resolve_intent(state["intents_seen"])
        ordered = [
            state["artifacts"][k]
            for k in state["artifact_order"]
            if k in state["artifacts"]
        ]
        primary_artifact = self._pick_primary_artifact(state["artifacts"], ordered)
        extras = [art for art in ordered if art is not primary_artifact]

        result = HandlerResult(
            intent=intent,
            context={
                "agent": True,
                "tools_used": [t["tool"] for t in state["tool_calls"]],
            },
            answer=final_text.strip(),
            tool_calls=state["tool_calls"] or None,
            memory_entries=state["memory_entries"] or None,
            artifact=primary_artifact,
            extra_artifacts=extras,
        )
        return intent, result

    def _pick_primary_artifact(
        self, by_type: dict[str, dict[str, Any]], ordered: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        for preferred in ("playlist", "tracks", "player"):
            if preferred in by_type:
                return by_type[preferred]
        return ordered[0] if ordered else None

    def _resolve_intent(self, intents_seen: list[Intent]) -> Intent:
        priority = (
            Intent.CREATE_PLAYLIST,
            Intent.PLAYBACK_CONTROL,
            Intent.RECOMMEND,
            Intent.QUERY_DB,
            Intent.STORE_MEMORY,
            Intent.RECALL_MEMORY,
        )
        for candidate in priority:
            if candidate in intents_seen:
                return candidate
        return intents_seen[-1] if intents_seen else Intent.UNKNOWN

    def _record_artifact(self, state: dict[str, Any], artifact: dict[str, Any]) -> None:
        kind = str(artifact.get("type") or "")
        if not kind:
            return
        state["artifacts"][kind] = artifact
        if kind not in state["artifact_order"]:
            state["artifact_order"].append(kind)

    @staticmethod
    def _remember_tracks(state: dict[str, Any], tracks: list[dict[str, Any]]) -> None:
        by_uri = state["verified_tracks_by_uri"]
        by_key = state["verified_tracks_by_key"]
        for row in tracks:
            uri = row.get("uri")
            if isinstance(uri, str) and uri.startswith("spotify:track:"):
                by_uri[uri] = dict(row)
                name_key = str(row.get("name") or "").strip().lower()
                artist_key = str(row.get("artist") or "").strip().lower()
                if name_key:
                    by_key[(name_key, artist_key)] = dict(row)

    @staticmethod
    async def _async_add_playlist_tracks(
        token: str, playlist_id: str, uris: list[str]
    ) -> bool:
        if not uris:
            return True
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        url = f"{SPOTIFY_API_BASE}/playlists/{playlist_id}/tracks"
        async with httpx.AsyncClient(timeout=20.0) as client:
            for i in range(0, len(uris), 100):
                resp = await spotify_request_async(
                    client, "POST", url, headers=headers, json={"uris": uris[i : i + 100]}
                )
                if resp.status_code not in (200, 201):
                    logger.warning(
                        "Failed adding tracks to playlist %s: HTTP %s",
                        playlist_id,
                        resp.status_code,
                    )
                    return False
        return True

    @staticmethod
    async def _async_remove_playlist_tracks(
        token: str, playlist_id: str, uris: list[str]
    ) -> bool:
        if not uris:
            return True
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        url = f"{SPOTIFY_API_BASE}/playlists/{playlist_id}/tracks"
        async with httpx.AsyncClient(timeout=20.0) as client:
            for i in range(0, len(uris), 100):
                payload = {"tracks": [{"uri": u} for u in uris[i : i + 100]]}
                resp = await spotify_request_async(
                    client, "DELETE", url, headers=headers, json=payload
                )
                if resp.status_code not in (200, 201, 204):
                    logger.warning(
                        "Failed removing tracks from playlist %s: HTTP %s",
                        playlist_id,
                        resp.status_code,
                    )
                    return False
        return True

    @staticmethod
    async def _async_reorder_playlist_tracks(
        token: str,
        playlist_id: str,
        range_start: int,
        insert_before: int,
        range_length: int = 1,
    ) -> bool:
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        url = f"{SPOTIFY_API_BASE}/playlists/{playlist_id}/tracks"
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await spotify_request_async(
                client,
                "PUT",
                url,
                headers=headers,
                json={
                    "range_start": max(0, int(range_start)),
                    "insert_before": max(0, int(insert_before)),
                    "range_length": max(1, int(range_length)),
                },
            )
            if resp.status_code not in (200, 201):
                logger.warning(
                    "Failed reordering tracks in playlist %s: HTTP %s",
                    playlist_id,
                    resp.status_code,
                )
                return False
        return True

    async def _execute_tool(
        self, name: str, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        dispatch: dict[
            str, Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]
        ] = {
            "recall_hindsight_memory": self._tool_recall_memory,
            "save_hindsight_memory": self._tool_save_memory,
            "query_extended_history": self._tool_query_history,
            "query_playlists_and_likes": self._tool_query_playlists_likes,
            "search_spotify_catalog": self._tool_search_catalog,
            "get_recommendations": self._tool_get_recommendations,
            "create_or_update_playlist": self._tool_create_or_update_playlist,
            "control_playback": self._tool_control_playback,
            "toggle_liked_song": self._tool_toggle_liked_song,
            "orchestrate_app": self._tool_orchestrate_app,
        }
        handler = dispatch.get(name)
        if handler is None:
            return {"error": f"Unknown tool: {name}"}
        try:
            return await handler(args, state)
        except Exception as exc:  # noqa: BLE001 — tool error feeds back into ReAct loop cleanly
            logger.warning("Agent tool %s failed: %s", name, exc)
            return {"error": f"{type(exc).__name__}: {exc}"}

    async def _tool_recall_memory(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        state["intents_seen"].append(Intent.RECALL_MEMORY)
        query = str(args.get("query") or state["question"])
        top_k = int(args.get("top_k") or 5)
        if self.memory_store is None:
            return {"memories": [], "note": "No memory store configured."}
        recall_fn = getattr(self.memory_store, "recall_hybrid", None)
        if callable(recall_fn):
            rows = await recall_fn(
                session_id=state["session_id"], query_text=query, top_k=top_k
            )
        else:
            rows = await self.memory_store.recall_memories(
                session_id=state["session_id"], query_text=query, top_k=top_k
            )
        rows = list(rows or [])
        if rows:
            try:
                async with async_session_factory() as session:
                    retired = await memory_lifecycle.read_retired(session)
                rows = memory_lifecycle.filter_unretired(rows, retired)
            except Exception:  # noqa: BLE001 — fail open if retirement table unavailable
                pass
            existing = memory_injector_mod.used_memories()
            seen = {
                (item.get("id"), item.get("text"))
                for item in existing
                if isinstance(item, dict)
            }
            merged: list[Any] = list(existing)
            for row in rows[:top_k]:
                text_val = row.get("text") or row.get("memory_text") or ""
                sig = (row.get("id"), text_val)
                if sig not in seen and text_val:
                    seen.add(sig)
                    merged.append(row)
            memory_injector_mod.note_used(merged)
        return {
            "count": len(rows),
            "memories": [
                {
                    "id": r.get("id"),
                    "text": r.get("memory_text") or r.get("text") or "",
                    "type": r.get("memory_type") or r.get("category") or "observation",
                    "confidence": r.get("confidence"),
                }
                for r in rows[:top_k]
            ],
        }

    async def _tool_save_memory(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        state["intents_seen"].append(Intent.STORE_MEMORY)
        content = str(args.get("content") or "").strip()
        if not content:
            return {"saved": False, "error": "content is required"}
        memory_type = str(args.get("memory_type") or "preference")
        score, mood = score_memory_text(content)
        if self.memory_store is not None:
            await self.memory_store.store_memory(
                state["session_id"],
                memory_type,
                content,
                provenance=MemoryProvenance(
                    source=MemorySource.CHAT,
                    observed_at=datetime.now(UTC),
                    confidence=0.95,
                    rule="agent explicit save",
                ),
                sentiment_score=score,
                mood_tag=mood,
            )
        state["memory_entries"].append(
            {"memory_type": memory_type, "content": content, "mood_tag": mood}
        )
        return {"saved": True, "content": content, "memory_type": memory_type}

    async def _tool_query_history(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        state["intents_seen"].append(Intent.QUERY_DB)
        sql_question = str(args.get("sql_question") or "").strip()
        if sql_question:
            handler = SQLQueryHandler(llm=self.llm)
            res = await handler.execute(
                {"question": sql_question, "session_id": state["session_id"]}
            )
            return {
                "answer": res.answer,
                "sql": res.sql,
                "rows": res.context.get("rows", [])[:25],
            }

        clauses = ["lh.skipped IS NOT TRUE", "lh.ms_played >= 30000"]
        bind: dict[str, Any] = {"limit": min(max(int(args.get("limit") or 12), 1), 30)}
        if args.get("artist"):
            clauses.append("LOWER(ar.name) LIKE :artist")
            bind["artist"] = f"%{str(args['artist']).strip().lower()}%"
        if args.get("track"):
            clauses.append("LOWER(t.name) LIKE :track")
            bind["track"] = f"%{str(args['track']).strip().lower()}%"
        if args.get("year") is not None:
            clauses.append("EXTRACT(YEAR FROM lh.ts) = :yr")
            bind["yr"] = int(args["year"])
        if args.get("era_start_year") is not None:
            clauses.append("EXTRACT(YEAR FROM lh.ts) >= :ys")
            bind["ys"] = int(args["era_start_year"])
        if args.get("era_end_year") is not None:
            clauses.append("EXTRACT(YEAR FROM lh.ts) <= :ye")
            bind["ye"] = int(args["era_end_year"])
        if args.get("hour_start") is not None and args.get("hour_end") is not None:
            clauses.append("EXTRACT(HOUR FROM lh.ts) BETWEEN :h0 AND :h1")
            bind["h0"] = int(args["hour_start"])
            bind["h1"] = int(args["hour_end"])
        if args.get("exclude_liked"):
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM saved_tracks st WHERE st.track_id = t.id)"
            )

        where_sql = " AND ".join(clauses)
        sort_by = str(args.get("sort_by") or "plays")
        if sort_by == "top_artists":
            sql = f"""
                SELECT ar.name AS artist, COUNT(*) AS plays,
                       ROUND(SUM(lh.ms_played) / 60000.0, 1) AS minutes
                FROM listening_history lh
                JOIN tracks t ON t.id = lh.track_id
                JOIN artists ar ON ar.id = t.artist_id
                WHERE {where_sql}
                GROUP BY ar.name
                ORDER BY plays DESC
                LIMIT :limit
            """
        else:
            order_col = "MAX(lh.ts) DESC" if sort_by == "recent" else "plays DESC"
            sql = f"""
                SELECT t.name AS name, ar.name AS artist, t.spotify_uri AS uri,
                       t.duration_ms AS duration_ms, COUNT(*) AS plays,
                       MAX(lh.ts) AS last_played
                FROM listening_history lh
                JOIN tracks t ON t.id = lh.track_id
                JOIN artists ar ON ar.id = t.artist_id
                WHERE {where_sql}
                GROUP BY t.id, t.name, ar.name, t.spotify_uri, t.duration_ms
                ORDER BY {order_col}
                LIMIT :limit
            """
        async with async_session_factory() as session:
            rows = (await session.execute(text(sql), bind)).mappings().all()
        liked = await _local_liked_ids()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            uri = item.get("uri")
            if uri:
                sid = _extract_track_id(uri)
                item["spotify_id"] = sid
                item["liked"] = sid in liked
            results.append(item)
        if results and sort_by != "top_artists":
            self._remember_tracks(state, results)
        return {"count": len(results), "rows": results}

    async def _tool_query_playlists_likes(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        state["intents_seen"].append(Intent.QUERY_DB)
        query = str(args.get("query") or "").strip().lower()
        playlist_name = str(args.get("playlist_name") or "").strip().lower()
        limit = min(max(int(args.get("limit") or 20), 1), 50)
        async with async_session_factory() as session:
            pl_rows = (
                (
                    await session.execute(
                        text(
                            """
                        SELECT spotify_id, name, description, track_count
                        FROM user_playlists
                        WHERE (:pname = '' OR LOWER(name) LIKE :pname_like)
                        ORDER BY track_count DESC, last_modified DESC NULLS LAST
                        LIMIT :limit
                        """
                        ),
                        {
                            "pname": playlist_name,
                            "pname_like": f"%{playlist_name}%",
                            "limit": limit,
                        },
                    )
                )
                .mappings()
                .all()
            )

            pl_tracks: list[dict[str, Any]] = []
            if playlist_name or query:
                pt_rows = (
                    (
                        await session.execute(
                            text(
                                """
                            SELECT up.name AS playlist_name, t.name AS name,
                                   ar.name AS artist, t.spotify_uri AS uri
                            FROM playlist_tracks pt
                            JOIN user_playlists up ON up.id = pt.playlist_id
                            JOIN tracks t ON t.id = pt.track_id
                            JOIN artists ar ON ar.id = t.artist_id
                            WHERE (:pname = '' OR LOWER(up.name) LIKE :pname_like)
                              AND (:q = '' OR LOWER(t.name) LIKE :q_like OR LOWER(ar.name) LIKE :q_like)
                            LIMIT :limit
                            """
                            ),
                            {
                                "pname": playlist_name,
                                "pname_like": f"%{playlist_name}%",
                                "q": query,
                                "q_like": f"%{query}%",
                                "limit": limit,
                            },
                        )
                    )
                    .mappings()
                    .all()
                )
                pl_tracks = [dict(r) for r in pt_rows]

            liked_rows: list[dict[str, Any]] = []
            if args.get("include_liked", True):
                lk_rows = (
                    (
                        await session.execute(
                            text(
                                """
                            SELECT t.name AS name, ar.name AS artist,
                                   t.spotify_uri AS uri, s.added_at AS added_at
                            FROM saved_tracks s
                            JOIN tracks t ON t.id = s.track_id
                            JOIN artists ar ON ar.id = t.artist_id
                            WHERE (:q = '' OR LOWER(t.name) LIKE :q_like OR LOWER(ar.name) LIKE :q_like)
                            ORDER BY s.added_at DESC NULLS LAST
                            LIMIT :limit
                            """
                            ),
                            {"q": query, "q_like": f"%{query}%", "limit": limit},
                        )
                    )
                    .mappings()
                    .all()
                )
                liked_rows = [dict(r) for r in lk_rows]

        return {
            "playlists": [dict(r) for r in pl_rows],
            "matching_playlist_tracks": pl_tracks,
            "liked_songs_sample": liked_rows,
        }

    async def _tool_search_catalog(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        state["intents_seen"].append(Intent.RECOMMEND)
        query = str(args.get("query") or "").strip()
        limit = min(max(int(args.get("limit") or 8), 1), 20)
        exclude_liked = bool(args.get("exclude_liked", False))
        liked_ids = await _local_liked_ids()
        access = await owner_access()
        tracks: list[dict[str, Any]] = []
        if access.token:
            tracks = await _spotify_search(access.token, query, limit, liked_ids)
        if not tracks:
            async with async_session_factory() as session:
                local_rows = (
                    (
                        await session.execute(
                            text(
                                """
                            SELECT t.name AS name, ar.name AS artist, t.spotify_uri AS uri,
                                   t.duration_ms AS duration_ms
                            FROM tracks t
                            JOIN artists ar ON ar.id = t.artist_id
                            WHERE LOWER(t.name) LIKE :q OR LOWER(ar.name) LIKE :q
                            LIMIT :limit
                            """
                            ),
                            {"q": f"%{query.lower()}%", "limit": limit},
                        )
                    )
                    .mappings()
                    .all()
                )
            for r in local_rows:
                sid = _extract_track_id(r.get("uri"))
                tracks.append(
                    {
                        "spotify_id": sid,
                        "uri": r.get("uri"),
                        "name": r.get("name"),
                        "artist": r.get("artist"),
                        "duration_ms": r.get("duration_ms"),
                        "liked": sid in liked_ids if sid else False,
                    }
                )
        if exclude_liked:
            tracks = [t for t in tracks if not t.get("liked")]
        tracks = tracks[:limit]
        if tracks:
            self._remember_tracks(state, tracks)
            self._record_artifact(
                state,
                {"type": "tracks", "title": f"Matches for {query}", "tracks": tracks},
            )
        return {"count": len(tracks), "tracks": tracks}

    async def _tool_get_recommendations(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        state["intents_seen"].append(Intent.RECOMMEND)
        vibe = str(args.get("mood_or_vibe") or state["question"]).strip()
        seed_artist = str(args.get("seed_artist") or "").strip()
        era = str(args.get("era") or "").strip()
        exclude_liked = bool(args.get("exclude_liked", False))
        limit = min(max(int(args.get("limit") or 8), 1), 15)

        curated_prompt = (
            f"Suggest {limit} specific real songs fitting: mood/vibe={vibe!r}"
            + (f", seed_artist={seed_artist!r}" if seed_artist else "")
            + (f", era={era!r}" if era else "")
            + ". Return ONLY a JSON array of objects: "
            '[{"name": "...", "artist": "...", "reason": "..."}].'
        )
        picks: list[dict[str, Any]] = []
        try:
            raw = await self.llm.invoke(
                "You are an expert music curator. Return valid JSON array only.",
                [{"role": "user", "content": curated_prompt}],
                max_tokens=1024,
            )
            cleaned = (
                raw.strip()
                .removeprefix("```json")
                .removeprefix("```")
                .removesuffix("```")
                .strip()
            )
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                picks = [
                    {
                        "name": str(p.get("name") or ""),
                        "artist": str(p.get("artist") or ""),
                        "reason": str(p.get("reason") or ""),
                    }
                    for p in parsed
                    if isinstance(p, dict) and p.get("name")
                ]
        except Exception:  # noqa: BLE001 — search query fallback still resolves real tracks
            picks = []

        access = await owner_access()
        liked_ids = await _local_liked_ids()
        resolved_tracks: list[dict[str, Any]] = []

        if picks:
            reason_by_key = {p["name"].lower(): p.get("reason", "") for p in picks}
            async with async_session_factory() as session:
                resolved = await playlist_creation.find_track_uris(
                    picks, session, token=access.token
                )
            sids = [_extract_track_id(r.get("uri")) for r in resolved if r.get("uri")]
            live_liked = await _spotify_saved_set(access.token, sids, liked_ids)
            for row in resolved:
                uri = row.get("uri")
                if not uri:
                    continue
                sid = row.get("spotify_id") or _extract_track_id(uri)
                item: dict[str, Any] = {
                    "spotify_id": sid,
                    "uri": uri,
                    "name": row["name"],
                    "artist": row["artist"],
                    "duration_ms": row.get("duration_ms"),
                    "liked": sid in live_liked if sid else False,
                    "reason": reason_by_key.get(str(row["name"]).lower(), ""),
                }
                if row.get("image_url"):
                    item["image_url"] = row["image_url"]
                if row.get("preview_url"):
                    item["preview_url"] = row["preview_url"]
                if not (exclude_liked and item["liked"]):
                    resolved_tracks.append(item)

        if len(resolved_tracks) < limit and access.token:
            search_q = " ".join(part for part in (vibe, seed_artist, era) if part)
            searched = await _spotify_search(
                access.token, search_q[:100], limit, liked_ids
            )
            seen_uris = {t["uri"] for t in resolved_tracks}
            for t in searched:
                if t["uri"] in seen_uris:
                    continue
                if exclude_liked and t.get("liked"):
                    continue
                resolved_tracks.append(t)
                seen_uris.add(t["uri"])

        resolved_tracks = resolved_tracks[:limit]
        if resolved_tracks:
            self._remember_tracks(state, resolved_tracks)
            self._record_artifact(
                state,
                {
                    "type": "tracks",
                    "title": f"Recommended for {vibe}"[:80],
                    "tracks": resolved_tracks,
                },
            )
        return {"count": len(resolved_tracks), "tracks": resolved_tracks}

    async def _tool_create_or_update_playlist(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        state["intents_seen"].append(Intent.CREATE_PLAYLIST)
        action = str(args.get("action") or "create").lower()
        raw_tracks = args.get("tracks") or []
        access = await owner_access()
        if not access.token:
            return {
                "ok": False,
                "reason": "no_token",
                "detail": "Connect Spotify on Settings first.",
            }

        capability = (
            access.report.capability(PLAYLIST_CAPABILITY) if access.report else None
        )
        if capability is not None and capability.measured and not capability.enabled:
            return {
                "ok": False,
                "reason": "missing_scope",
                "missing": list(capability.missing),
            }

        if action == "reorder_tracks":
            pid = str(args.get("playlist_id") or "").strip()
            if not pid:
                return {"ok": False, "reason": "missing_playlist_id"}
            rs = int(args.get("range_start", 0))
            ib = int(args.get("insert_before", 0))
            rl = int(args.get("range_length", 1))
            reordered = await self._async_reorder_playlist_tracks(
                access.token, pid, rs, ib, rl
            )
            self._record_artifact(
                state,
                {
                    "type": "player",
                    "ok": reordered,
                    "action": "reorder_tracks",
                    "detail": f"Reordered playlist {pid} (moved {rl} track(s) from #{rs + 1} before #{ib + 1})."
                    if reordered
                    else f"Could not reorder playlist {pid}.",
                    "state": {"available": True, "is_playing": False, "device": None, "track": None},
                },
            )
            return {
                "ok": reordered,
                "action": "reorder_tracks",
                "playlist_id": pid,
                "range_start": rs,
                "insert_before": ib,
                "range_length": rl,
            }

        by_uri = state.get("verified_tracks_by_uri") or {}
        by_key = state.get("verified_tracks_by_key") or {}
        resolved_map: dict[int, dict[str, Any]] = {}
        to_resolve: list[tuple[int, dict[str, Any]]] = []
        for idx, t in enumerate(raw_tracks):
            if not isinstance(t, dict) or not t.get("name"):
                continue
            name = str(t.get("name") or "").strip()
            artist = str(t.get("artist") or "").strip()
            uri = str(t.get("uri") or "").strip()
            matched = by_uri.get(uri) if uri else None
            if matched is None:
                matched = by_key.get((name.lower(), artist.lower()))
            if matched is not None and matched.get("uri"):
                resolved_map[idx] = {**matched, "source": "verified"}
            else:
                entry = {"name": name, "artist": artist}
                if uri:
                    entry["uri"] = uri
                to_resolve.append((idx, entry))

        if to_resolve:
            async with async_session_factory() as session:
                looked_up = await playlist_creation.find_track_uris(
                    [entry for _, entry in to_resolve], session, token=access.token
                )
            for (idx, _), row in zip(to_resolve, looked_up, strict=True):
                resolved_map[idx] = row

        resolved = [resolved_map[i] for i in sorted(resolved_map)]
        uris = [row["uri"] for row in resolved if row.get("uri")]
        if not uris:
            return {"ok": False, "reason": "unresolved_tracks"}

        if action == "add_tracks" and args.get("playlist_id"):
            pid = str(args["playlist_id"]).strip()
            added = await self._async_add_playlist_tracks(access.token, pid, uris)
            self._record_artifact(
                state,
                {
                    "type": "player",
                    "ok": added,
                    "action": "add_tracks",
                    "detail": f"Added {len(uris)} track(s) to playlist {pid}."
                    if added
                    else f"Failed adding tracks to playlist {pid}.",
                    "state": {"available": True, "is_playing": False, "device": None, "track": None},
                },
            )
            return {
                "ok": added,
                "action": "add_tracks",
                "playlist_id": pid,
                "added_count": len(uris) if added else 0,
                "uris": uris,
            }

        if action == "remove_tracks" and args.get("playlist_id"):
            pid = str(args["playlist_id"]).strip()
            removed = await self._async_remove_playlist_tracks(access.token, pid, uris)
            self._record_artifact(
                state,
                {
                    "type": "player",
                    "ok": removed,
                    "action": "remove_tracks",
                    "detail": f"Removed {len(uris)} track(s) from playlist {pid}."
                    if removed
                    else f"Failed removing tracks from playlist {pid}.",
                    "state": {"available": True, "is_playing": False, "device": None, "track": None},
                },
            )
            return {
                "ok": removed,
                "action": "remove_tracks",
                "playlist_id": pid,
                "removed_count": len(uris) if removed else 0,
                "uris": uris,
            }

        name = str(args.get("name") or "Spotify AI Mix").strip()[:100]
        desc = str(args.get("description") or f"Curated for: {state['question']}")[
            :DESCRIPTION_LIMIT
        ]
        created = await playlist_creation.create_playlist(
            access.token,
            name=name,
            description=desc,
            track_uris=uris,
            is_public=False,
        )
        if not created.get("ok"):
            return {"ok": False, "error": created.get("error")}

        written = [row for row in resolved if row.get("uri")]
        liked_ids = await _local_liked_ids()
        card_tracks: list[dict[str, Any]] = []
        for row in written:
            sid = row.get("spotify_id") or _extract_track_id(row.get("uri"))
            item: dict[str, Any] = {
                "name": row["name"],
                "artist": row["artist"],
                "uri": row["uri"],
                "duration_ms": row.get("duration_ms"),
                "liked": sid in liked_ids if sid else False,
            }
            if sid:
                item["spotify_id"] = sid
            if row.get("image_url"):
                item["image_url"] = row["image_url"]
            if row.get("preview_url"):
                item["preview_url"] = row["preview_url"]
            card_tracks.append(item)

        card = _card(
            ok=True,
            name=created.get("name") or name,
            description=created.get("description") or desc,
            url=created.get("url"),
            uri=created.get("uri"),
            playlist_id=created.get("id"),
            tracks=card_tracks,
        )
        self._record_artifact(state, card)

        if self.memory_store is not None:
            try:
                await self.memory_store.store_memory(
                    state["session_id"],
                    "preference",
                    f"Created playlist '{card['name']}' with {len(card_tracks)} tracks ({desc[:90]}).",
                    provenance=MemoryProvenance(
                        source=MemorySource.CHAT,
                        observed_at=datetime.now(UTC),
                        confidence=0.85,
                        rule="playlist created in chat",
                    ),
                )
            except Exception:  # noqa: BLE001 — memory mirror must not fail playlist creation
                logger.warning("Playlist Hindsight write-back failed", exc_info=True)

        return {
            "ok": True,
            "playlist": {
                "id": card["id"],
                "name": card["name"],
                "url": card["url"],
                "track_count": card["track_count"],
                "tracks": [
                    {"name": t["name"], "artist": t["artist"], "uri": t["uri"]}
                    for t in card_tracks
                ],
            },
        }

    async def _tool_control_playback(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        state["intents_seen"].append(Intent.PLAYBACK_CONTROL)
        handler = PlaybackHandler(llm=self.llm)
        action = str(args.get("action") or "play").strip()
        uri = str(args.get("uri") or "").strip()
        context_uri = str(args.get("context_uri") or "").strip()
        query = str(args.get("query") or "").strip()
        if action == "play" and not uri and not context_uri and not query:
            for art_key in ("playlist", "tracks"):
                art = state["artifacts"].get(art_key)
                if isinstance(art, dict):
                    tracks = art.get("tracks") or []
                    if (
                        isinstance(tracks, list)
                        and tracks
                        and isinstance(tracks[0], dict)
                    ):
                        candidate = str(tracks[0].get("uri") or "").strip()
                        if candidate:
                            uri = candidate
                            break
        params = {
            "action": action,
            "uri": uri,
            "context_uri": context_uri,
            "device_id": args.get("device_id") or "",
            "position_ms": args.get("position_ms"),
            "shuffle": args.get("shuffle"),
            "repeat_state": args.get("repeat_state"),
            "question": query,
        }
        res = await handler.execute(params)
        if isinstance(res.artifact, dict):
            self._record_artifact(state, res.artifact)
        return {
            "ok": bool(res.context.get("ok")),
            "action": res.context.get("action"),
            "reason": res.context.get("reason"),
            "detail": res.context.get("detail") or res.answer,
            "state": res.context.get("state"),
            "devices": (res.artifact or {}).get("devices") if isinstance(res.artifact, dict) else None,
        }

    async def _tool_toggle_liked_song(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        from spotify_ai.api.player_api import toggle_liked_track

        sid = _extract_track_id(args.get("spotify_id_or_uri"))
        liked = bool(args.get("liked", True))
        track_name = str(args.get("track_name") or "")
        artist_name = str(args.get("artist_name") or "")
        if not sid:
            return {"ok": False, "error": "Invalid track id or URI"}
        access = await owner_access()
        res = await toggle_liked_track(
            access=access,
            spotify_id=sid,
            liked=liked,
            track_name=track_name,
            artist_name=artist_name,
            memory_store=self.memory_store,
            session_id=state["session_id"],
        )
        ok_flag = bool(res.get("ok"))
        verb = "Saved to Liked Songs" if liked else "Removed from Liked Songs"
        self._record_artifact(
            state,
            {
                "type": "player",
                "ok": ok_flag,
                "action": "like" if liked else "unlike",
                "detail": f"{verb}: {track_name or sid}"
                + (f" — {artist_name}" if artist_name else ""),
                "state": {
                    "available": True,
                    "is_playing": False,
                    "device": None,
                    "track": {
                        "name": track_name or sid,
                        "artists": artist_name or None,
                        "uri": f"spotify:track:{sid}",
                    },
                },
                **(
                    {}
                    if ok_flag
                    else {
                        "reason": res.get("reason") or "command_failed",
                        "recovery": {
                            "open_spotify_url": f"https://open.spotify.com/track/{sid}",
                            "settings_url": "/settings" if not access.token else None,
                        },
                    }
                ),
            },
        )
        return res

    async def _tool_orchestrate_app(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        """Execute validated cross-app UI/navigation/recommendation orchestration."""
        allowed_routes = {
            "/",
            "/dashboard",
            "/chat",
            "/library",
            "/insights",
            "/explore",
            "/visualizer",
            "/history",
            "/discover",
            "/recommend",
            "/cultural",
            "/quiz",
            "/memory",
            "/compatibility",
            "/system-status",
            "/digest",
            "/jobs",
            "/settings",
        }
        action = str(args.get("action") or "").strip().lower()
        if action == "navigate":
            route = str(args.get("route") or "/").strip()
            if route not in allowed_routes:
                return {"ok": False, "error": f"Route '{route}' is not a valid SpotRecap destination."}
            payload = {"ok": True, "action": "navigate", "route": route, "label": f"Open {route}"}
        elif action == "adjust_recommend":
            novelty = max(0, min(100, int(args.get("novelty", 50))))
            diversity = max(0, min(100, int(args.get("diversity", 50))))
            url = f"/recommend?novelty={novelty}&diversity={diversity}"
            payload = {
                "ok": True,
                "action": "adjust_recommend",
                "route": url,
                "novelty": novelty,
                "diversity": diversity,
                "label": f"Recommendations (Novelty {novelty}%, Diversity {diversity}%)",
            }
        elif action == "seed_track_lookup":
            seed = str(args.get("seed_query") or "").strip()
            if not seed:
                return {"ok": False, "error": "seed_query is required for seed_track_lookup"}
            from urllib.parse import quote
            url = f"/recommend?seed={quote(seed)}"
            payload = {
                "ok": True,
                "action": "seed_track_lookup",
                "route": url,
                "seed_query": seed,
                "label": f"Seed Track lookup: {seed}",
            }
        elif action == "set_theme":
            theme = str(args.get("theme") or "dark").strip().lower()
            if theme not in ("dark", "light"):
                return {"ok": False, "error": "theme must be 'dark' or 'light'"}
            payload = {
                "ok": True,
                "action": "set_theme",
                "theme": theme,
                "route": f"?theme={theme}",
                "label": f"Switch to {theme} theme",
            }
        else:
            return {"ok": False, "error": f"Unsupported orchestrate_app action: {action}"}

        self._record_artifact(state, {"type": "app_action", **payload})
        return payload
