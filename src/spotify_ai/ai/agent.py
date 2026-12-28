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

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

import httpx
from sqlalchemy import text

from spotify_ai.ai import fast_path, runtime_llm
from spotify_ai.ai.abstract.interfaces import LLMResponse, ToolCall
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
from spotify_ai.ai.prompt_profiles import build_agent_system_prompt
from spotify_ai.db.session import async_session_factory
from spotify_ai.services import instant_dj, playlist_creation
from spotify_ai.services.playback import ConnectPlaybackClient
from spotify_ai.services.spotify_rate_limit import (
    get_cached_search,
    is_quota_blocked,
    parse_retry_after,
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
                            "reason": {
                                "type": "string",
                                "description": "Short explanation of why this track is being added to the playlist",
                            },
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
        "name": "play_mood_mix",
        "description": (
            "Instant Spotify DJ: select tracks matching a natural-language mood, vibe, "
            "or artist from the user's listening library, automatically wake/transfer "
            "an available Spotify Connect device (e.g. Hermes Web Player), start playing "
            "the first track, and queue the rest."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "Natural-language vibe/request, e.g. 'late-night Metric chill'",
                },
                "mood": {
                    "type": "string",
                    "default": "",
                    "description": "Optional mood keyword: chill, calm, late-night, melancholic, focus, upbeat, happy, gym, intense",
                },
                "artist": {
                    "type": "string",
                    "default": "",
                    "description": "Optional seed artist name",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 2,
                    "maximum": 15,
                    "default": 6,
                },
                "auto_play": {
                    "type": "boolean",
                    "default": True,
                },
                "device_id": {"type": "string", "default": ""},
            },
            "required": ["prompt"],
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
                    "enum": [
                        "navigate",
                        "adjust_recommend",
                        "seed_track_lookup",
                        "set_theme",
                    ],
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
    {
        "name": "query_database_sql",
        "description": (
            "Developer mode: run ONE read-only SQL statement against the app's "
            "PostgreSQL (listening_history, saved_tracks, tracks, artists, albums, "
            "user_playlists, playlist_tracks, track_features, memory tables). "
            "SELECT/WITH only; results are capped. Use this for exact counts, "
            "joins and anything the canned queries cannot express."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": "A single SELECT or WITH statement.",
                },
                "limit": {
                    "type": "integer",
                    "default": 100,
                    "minimum": 1,
                    "maximum": 200,
                },
            },
            "required": ["sql"],
        },
    },
    {
        "name": "spotify_api_get",
        "description": (
            "Developer mode: real-time Spotify Web API GET with the owner's "
            "token (e.g. /v1/me/player, /v1/me/tracks, /v1/me/top/artists, "
            "/v1/search, /v1/artists/{id}/albums). Read-only."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "API path starting with /v1/.",
                },
                "params": {
                    "type": "object",
                    "description": "Optional query parameters (limit, offset, q, type, time_range, ...).",
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": ["path"],
        },
    },
]


#: Compact schema anchors for ``query_database_sql``.  Fed into the system
#: prompt so the planner's first SQL is right and it does not burn steps
#: introspecting ``information_schema`` (column names included verbatim).
_SCHEMA_BRIEF = """
Database schema anchors (PostgreSQL; use these exact names — do NOT query information_schema to discover columns):
- listening_history(ts timestamptz, track_id int, ms_played int, skipped boolean, platform varchar, reason_start varchar, reason_end varchar, conn_country char(2), shuffle boolean, offline boolean) — ~281K rows, partitioned by ts year; filter with ts (e.g. ts >= '2025-01-01').
- tracks(id int, name varchar, spotify_uri text, artist_id int, album_id int, lyrical_sentiment_score float, cultural_relevance_tags jsonb, album_completion_rate float, historical_skip_ratio float)
- artists(id int, name varchar, spotify_uri text)
- albums(id int, name varchar, spotify_uri text)
- track_features(track_id int, danceability, energy, loudness, speechiness, acousticness, instrumentalness, liveness, valence, tempo, key, mode, time_signature, duration_ms)
- saved_tracks(track_id int, added_at timestamptz)
- user_playlists(id int, spotify_id text, name varchar, description text, track_count int, last_modified timestamptz)
- playlist_tracks(playlist_id int, track_id int)
- Views: daily_listening(day date, plays int, hours_listened float, unique_tracks int, skip_rate float); artist_affinity(name text, plays int, total_ms bigint, skip_rate float, days_listened int); hourly_patterns(hour int, plays int, avg_play_ms float, skip_rate float); platform_usage(platform varchar, plays int, hours float, active_days int)
- Joins: listening_history.track_id = tracks.id; tracks.artist_id = artists.id; tracks.album_id = albums.id; track_features.track_id = tracks.id; playlist_tracks.playlist_id = user_playlists.id; playlist_tracks.track_id = tracks.id; saved_tracks.track_id = tracks.id.
- ms_played / 3600000.0 = hours; ms_played > 30000 counts a meaningful play. Prefer the views for aggregate questions. LIMIT results. Never re-run SQL you already ran this turn.
"""

#: DeepSeek occasionally leaks its tool-call syntax as plain text.  These are
#: the marker variants seen in the wild (fullwidth and ASCII pipes).  Raw
#: markup must never reach the user or the stored transcript.
_DSML_MARKERS = (
    "<｜DSML｜",
    "<|DSML|>",
    "<|DSML｜",
    "<｜DSML|",
    "<｜tool_call｜",
    "<|tool_call|>",
)

_DSML_INVOKE_RE = re.compile(
    r"<[｜|]\s*DSML\s*[｜|]\s*invoke\b[^>]*?name\s*=\s*[\"']([^\"']+)[\"'][^>]*>"
    r"(.*?)"
    r"</\s*[｜|]\s*DSML\s*[｜|]\s*invoke\s*>",
    re.DOTALL | re.IGNORECASE,
)
_DSML_PARAM_RE = re.compile(
    r"<[｜|]\s*DSML\s*[｜|]\s*parameter\b[^>]*?name\s*=\s*[\"']([^\"']+)[\"'][^>]*>"
    r"(.*?)"
    r"</\s*[｜|]\s*DSML\s*[｜|]\s*parameter\s*>",
    re.DOTALL | re.IGNORECASE,
)
_DSML_STRAY_TAG_RE = re.compile(r"<[｜|][^>\n]{0,80}[｜|]>")


def _has_dsml_markup(text: Any) -> bool:
    """True when *text* contains leaked DSML/tool-call markup."""
    return isinstance(text, str) and any(marker in text for marker in _DSML_MARKERS)


def _strip_dsml_markup(text: Any) -> Any:
    """Remove leaked DSML markup, keeping any legitimate prose around it."""
    if not isinstance(text, str):
        return text
    if not text:
        return ""
    cleaned = _DSML_INVOKE_RE.sub("", text)
    cleaned = _DSML_PARAM_RE.sub("", cleaned)
    cleaned = _DSML_STRAY_TAG_RE.sub("", cleaned)
    for marker in _DSML_MARKERS:
        idx = cleaned.find(marker)
        if idx != -1:
            cleaned = cleaned[:idx]
    return cleaned.strip()


def _parse_dsml_tool_calls(text: str | None) -> list[ToolCall]:
    """Recover ``ToolCall`` objects from DSML ``invoke``/``parameter`` blocks."""
    if not text:
        return []
    calls: list[ToolCall] = []
    for idx, match in enumerate(_DSML_INVOKE_RE.finditer(text)):
        name = (match.group(1) or "").strip()
        if not name:
            continue
        args: dict[str, Any] = {}
        for param in _DSML_PARAM_RE.finditer(match.group(2) or ""):
            key = (param.group(1) or "").strip()
            raw_value = (param.group(2) or "").strip()
            if not key:
                continue
            value: Any = raw_value
            if raw_value[:1] in "{[":
                try:
                    value = json.loads(raw_value)
                except json.JSONDecodeError:
                    value = raw_value
            elif raw_value.lower() in ("true", "false"):
                value = raw_value.lower() == "true"
            args[key] = value
        calls.append(ToolCall(id=f"dsml_call_{idx}", name=name, input=args))
    return calls


class _DsmlTextGate:
    """Hold back streamed text that could be the start of leaked DSML markup.

    Prose flows through immediately; a few trailing characters that might be a
    marker prefix are held until the next delta disambiguates them.  Once a
    marker is seen the gate blocks the rest of the step so raw markup never
    reaches the SSE sink.
    """

    def __init__(self) -> None:
        self._buf = ""
        self.blocked = False

    def feed(self, piece: str) -> str:
        if not piece or self.blocked:
            return ""
        self._buf += piece
        hits = [self._buf.find(m) for m in _DSML_MARKERS if m in self._buf]
        if hits:
            out = self._buf[: min(hits)]
            self._buf = ""
            self.blocked = True
            return out
        keep = 0
        for marker in _DSML_MARKERS:
            upper = min(len(marker), len(self._buf))
            for length in range(upper, 0, -1):
                if self._buf.endswith(marker[:length]):
                    keep = max(keep, length)
                    break
        if keep:
            out, self._buf = self._buf[:-keep], self._buf[-keep:]
        else:
            out, self._buf = self._buf, ""
        return out

    def flush(self) -> str:
        if self.blocked:
            self._buf = ""
            return ""
        out, self._buf = self._buf, ""
        return out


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
                f"{SPOTIFY_API_BASE}/me/library/contains",
                headers={"Authorization": f"Bearer {token}"},
                params={"uris": ",".join(f"spotify:track:{tid}" for tid in clean)},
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
        return [
            dict(item, liked=(item.get("spotify_id") in liked_ids)) for item in cached
        ]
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


_READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "recall_hindsight_memory",
        "query_extended_history",
        "query_playlists_and_likes",
        "search_spotify_catalog",
        "get_recommendations",
        "query_database_sql",
        "spotify_api_get",
    }
)

_TOOL_STATUS_LABELS: dict[str, str] = {
    "recall_hindsight_memory": "Recalling Hindsight taste memories…",
    "save_hindsight_memory": "Saving preference to Hindsight memory…",
    "query_extended_history": "Querying extended listening history…",
    "query_playlists_and_likes": "Checking your playlists and Liked Songs…",
    "search_spotify_catalog": "Searching live Spotify catalog…",
    "get_recommendations": "Curating personalized track recommendations…",
    "create_or_update_playlist": "Curating & syncing Spotify playlist…",
    "control_playback": "Sending command to Spotify Connect…",
    "toggle_liked_song": "Updating your Spotify Liked Songs…",
    "query_database_sql": "Running analytics SQL query…",
    "spotify_api_get": "Fetching live Spotify API data…",
}


_SIMPLE_CHAT_RE = re.compile(
    r"^(?:hi|hello|hey|yo|sup|thanks|thank you|thx|ok|okay|cool|nice|who are you|what are you|"
    r"what can you do|help|good (?:morning|afternoon|evening)|how are you|tell me a joke)\b",
    re.IGNORECASE,
)
_DATA_INTENT_RE = re.compile(
    r"\b(play|pause|resume|stop|skip|next|previous|seek|volume|shuffle|repeat|queue|"
    r"liked|saved|library|track|song|artist|album|playlist|listen|listening|history|"
    r"plays|played|top|favorite|recommend|find|search|create|add|remove|delete|save|"
    r"like|unlike|show|what did|how many|when did|which|memory|remember|hindsight|"
    r"taste|mood|discover|recent|week|month|year)\b",
    re.IGNORECASE,
)


def _is_simple_chat_question(question: str) -> bool:
    q = (question or "").strip()
    if not q or len(q) > 140:
        return False
    if _DATA_INTENT_RE.search(q):
        return False
    return bool(_SIMPLE_CHAT_RE.search(q))


_MAX_CONVO_TURNS = 10
_MAX_HISTORY_MSG_CHARS = 1200
_MAX_SYSTEM_CONTEXT_CHARS = 3500


def _trim_system_context(messages: list[str]) -> list[str]:
    """Keep system/memory context bounded so input prompts stay lean (<3.5k tokens)."""
    trimmed: list[str] = []
    remaining = _MAX_SYSTEM_CONTEXT_CHARS
    for msg in messages:
        text_val = (msg or "").strip()
        if not text_val or remaining <= 0:
            continue
        if len(text_val) > remaining:
            trimmed.append(text_val[:remaining].rstrip() + "…")
            remaining = 0
        else:
            trimmed.append(text_val)
            remaining -= len(text_val)
    return trimmed


def _trim_convo_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the most recent conversation turns and cap verbose historical replies."""
    recent = list(messages[-_MAX_CONVO_TURNS:])
    out: list[dict[str, Any]] = []
    for idx, msg in enumerate(recent):
        content = msg.get("content")
        is_last = idx == len(recent) - 1
        if (
            not is_last
            and isinstance(content, str)
            and len(content) > _MAX_HISTORY_MSG_CHARS
        ):
            out.append(
                {
                    **msg,
                    "content": content[:_MAX_HISTORY_MSG_CHARS].rstrip() + "…",
                }
            )
        else:
            out.append(msg)
    return out


class ToolCallingAgent:
    """Unified multi-tool chat execution loop over ``LLMClient.invoke_with_tools``."""

    def __init__(
        self,
        llm: Any,
        memory_store: Any = None,
        *,
        max_steps: int = _MAX_STEPS,
        mcp_registry: Any = None,
    ) -> None:
        self.llm = llm
        self.memory_store = memory_store
        self.max_steps = max_steps
        self.mcp_registry = mcp_registry
        self._default_mcp_registry: Any = None

    def _resolve_mcp_registry(self) -> Any:
        if self.mcp_registry is not None:
            return self.mcp_registry
        if self._default_mcp_registry is None:
            try:
                from spotify_ai.ai.mcp_client import RuntimeMCPRegistry

                self._default_mcp_registry = RuntimeMCPRegistry.from_env()
            except Exception:  # noqa: BLE001
                self._default_mcp_registry = None
        return self._default_mcp_registry

    async def _runtime_mcp_schemas(self) -> list[dict[str, Any]]:
        """Discover live runtime MCP tools dynamically alongside core schemas (P5.2)."""
        registry = self._resolve_mcp_registry()
        if registry is None:
            return []
        try:
            specs = await asyncio.wait_for(registry.discover_tools(), timeout=6.0)
        except Exception as exc:  # noqa: BLE001 — offline MCP never stalls a chat turn
            logger.warning("Runtime MCP discovery failed: %s", exc)
            return []
        schemas: list[dict[str, Any]] = []
        for spec in specs or []:
            schemas.append(
                {
                    "name": spec.qualified_name,
                    "description": f"[{spec.server} MCP] {spec.description}".strip(),
                    "input_schema": spec.input_schema
                    or {"type": "object", "properties": {}},
                }
            )
        return schemas

    def _active_provider_model(self) -> tuple[str | None, str | None, str | None]:
        """Resolve the active ``(provider, model, persona)`` for prompt profiling."""
        settings = getattr(self.llm, "settings", None)
        selection = (
            runtime_llm.current_selection(settings) if settings is not None else None
        )
        gen_opts = runtime_llm.get_generation_options() or {}
        provider: str | None = selection.provider if selection else None
        model: str | None = selection.model if selection else None
        persona_val = gen_opts.get("persona")
        persona: str | None = str(persona_val) if persona_val else None
        if settings is not None:
            provider = provider or getattr(settings, "llm_provider", None)
            model = model or getattr(settings, "llm_model", None)
        return provider, model, persona

    async def run(
        self,
        question: str,
        *,
        context: list[dict[str, Any]] | None = None,
        session_id: str = "default",
        on_text: Callable[[str], Awaitable[None]] | None = None,
        on_status: Callable[[str], Awaitable[None]] | None = None,
        on_curation: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        secondary_provider: str | None = None,
        secondary_model: str | None = None,
    ) -> tuple[Intent, HandlerResult]:
        """Execute a full tool-calling turn and return ``(Intent, HandlerResult)``.

        ``on_text`` (optional async sink) receives live answer-text deltas from
        the model while the final step streams.  ``on_status`` receives real-time
        tool-execution beats, and ``on_curation`` receives per-track interactive
        playlist-curation updates (what is being added and why).
        """
        # Roadmap v7 P2.1 · Deterministic <1s fast-path for bare transport
        # commands & simple top-artist/track stats (0 LLM tokens).
        fast_hit = await fast_path.try_fast_path(question, llm=self.llm)
        if fast_hit is not None:
            fast_intent, fast_result = fast_hit
            if on_text is not None and fast_result.answer:
                await on_text(fast_result.answer)
            return fast_intent, fast_result

        if _is_simple_chat_question(question):
            try:
                simple_hist = [
                    m
                    for m in list(context or [])
                    if m.get("role") in ("user", "assistant")
                ][-8:]
                if not simple_hist or simple_hist[-1].get("content") != question:
                    simple_hist.append({"role": "user", "content": question})

                async def _simple_call(
                    provider_override: str | None,
                    model_override: str | None,
                    stream_text: bool,
                ) -> str:
                    token = None
                    if provider_override:
                        settings_obj = getattr(self.llm, "settings", None)
                        if settings_obj is not None:
                            sel = runtime_llm.selection_from_request(
                                settings_obj,
                                provider=provider_override,
                                model=model_override,
                            )
                            if sel is not None:
                                token = runtime_llm.set_override(sel)
                    try:
                        gate = (
                            _DsmlTextGate()
                            if (stream_text and on_text is not None)
                            else None
                        )

                        async def _emit_simple(piece: str) -> None:
                            if not piece or not stream_text or on_text is None:
                                return
                            forwarded = gate.feed(piece) if gate is not None else piece
                            if forwarded:
                                await on_text(forwarded)

                        simple_stream: dict[str, Any] = (
                            {"stream": True, "on_text": _emit_simple}
                            if (stream_text and on_text is not None)
                            else {}
                        )
                        response = await self.llm.invoke_with_tools(
                            "You are a helpful music assistant. Reply directly in plain text and do not call tools.",
                            simple_hist,
                            [],
                            max_tokens=512,
                            **simple_stream,
                        )
                        if gate is not None:
                            tail = gate.flush()
                            if tail and on_text is not None:
                                await on_text(tail)
                        raw_text = (response.text or "").strip()
                        if _has_dsml_markup(raw_text):
                            # Let the full agent loop recover/redrive leaked
                            # markup instead of returning a stripped partial.
                            return ""
                        return _strip_dsml_markup(raw_text)
                    finally:
                        if token is not None:
                            runtime_llm.reset_override(token)

                fast_text = ""
                if secondary_provider and secondary_model:
                    tasks = [
                        asyncio.create_task(_simple_call(None, None, False)),
                        asyncio.create_task(
                            _simple_call(secondary_provider, secondary_model, False)
                        ),
                    ]
                    try:
                        pending = set(tasks)
                        while pending:
                            done, pending = await asyncio.wait(
                                pending, return_when=asyncio.FIRST_COMPLETED
                            )
                            for task in done:
                                try:
                                    candidate = task.result()
                                except Exception as exc:  # noqa: BLE001
                                    logger.warning(
                                        "Fast-path race call failed (%s)", exc
                                    )
                                    continue
                                if candidate:
                                    fast_text = candidate
                                    break
                            if fast_text:
                                break
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                    if fast_text and on_text is not None:
                        await on_text(fast_text)
                else:
                    fast_text = await _simple_call(None, None, True)
                if fast_text:
                    return Intent.UNKNOWN, HandlerResult(
                        intent=Intent.UNKNOWN,
                        context={"agent": True, "fast_path": True, "tools_used": []},
                        answer=fast_text,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Fast-path chat failed (%s); using full agent loop", exc)

        history: list[dict[str, Any]] = list(context or [])
        system_messages = _trim_system_context(
            [
                str(m["content"])
                for m in history
                if m.get("role") == "system" and m.get("content")
            ]
        )
        provider, model, persona = self._active_provider_model()
        system_prompt = build_agent_system_prompt(
            provider,
            model,
            schema_brief=_SCHEMA_BRIEF,
            recalled_context=system_messages,
            persona=persona,
        )
        convo_messages = _trim_convo_messages(
            [m for m in history if m.get("role") in ("user", "assistant")]
        )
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
            "sql_cache": {},
            "executed_sql": [],
            "on_status": on_status,
            "on_curation": on_curation,
        }

        final_text = ""
        dsml_retries = 0
        for _step in range(self.max_steps):
            gate = _DsmlTextGate() if on_text is not None else None

            async def _emit_text(piece: str) -> None:
                if not piece or on_text is None:
                    return
                forwarded = gate.feed(piece) if gate is not None else piece
                if forwarded:
                    await on_text(forwarded)

            stream_kwargs: dict[str, Any] = (
                {"stream": True, "on_text": _emit_text} if on_text is not None else {}
            )
            runtime_mcp_schemas = await self._runtime_mcp_schemas()
            active_tool_schemas = [*TOOL_SCHEMAS, *runtime_mcp_schemas]
            response = await self.llm.invoke_with_tools(
                system_prompt,
                convo_messages,
                active_tool_schemas,
                max_tokens=2048,
                **stream_kwargs,
            )
            if gate is not None:
                tail = gate.flush()
                if tail and on_text is not None:
                    await on_text(tail)

            raw_text = response.text or ""
            if not response.tool_calls and _has_dsml_markup(raw_text):
                leaked_calls = _parse_dsml_tool_calls(raw_text)
                cleaned = _strip_dsml_markup(raw_text)
                if leaked_calls:
                    logger.info(
                        "Recovered %d tool call(s) from leaked DSML markup",
                        len(leaked_calls),
                    )
                    response = LLMResponse(
                        text=cleaned,
                        tool_calls=leaked_calls,
                        stop_reason=response.stop_reason,
                        usage=response.usage,
                    )
                elif dsml_retries < 1:
                    dsml_retries += 1
                    logger.warning(
                        "Model emitted raw DSML markup as text; re-driving the step once"
                    )
                    convo_messages.append(
                        {
                            "role": "assistant",
                            "content": cleaned or "(tool call markup)",
                        }
                    )
                    convo_messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Do not write tool-call markup in your reply. Call the "
                                "tool through the provided function tool schema, or "
                                "answer the user in plain prose."
                            ),
                        }
                    )
                    continue
                else:
                    response = LLMResponse(
                        text=cleaned,
                        tool_calls=[],
                        stop_reason=response.stop_reason,
                        usage=response.usage,
                    )

            if not response.tool_calls:
                final_text = (response.text or "").strip()
                break

            assistant_blocks: list[dict[str, Any]] = []
            if response.text:
                assistant_blocks.append(
                    {"type": "text", "text": _strip_dsml_markup(response.text)}
                )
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
            # Emit a live, tool-specific status beat before executing this batch.
            if on_status is not None and response.tool_calls:
                first_name = response.tool_calls[0].name
                if len(response.tool_calls) > 1 and all(
                    tc.name in _READ_ONLY_TOOLS for tc in response.tool_calls
                ):
                    await on_status(
                        f"Running {len(response.tool_calls)} lookups in parallel…"
                    )
                else:
                    await on_status(
                        _TOOL_STATUS_LABELS.get(first_name, "Working on your request…")
                    )

            # Run independent read-only tool calls concurrently to slash latency;
            # keep mutating tool calls strictly sequential in declared order.
            all_read_only = len(response.tool_calls) > 1 and all(
                tc.name in _READ_ONLY_TOOLS for tc in response.tool_calls
            )
            if all_read_only:
                outputs = await asyncio.gather(
                    *(
                        self._execute_tool(tc.name, tc.input or {}, state)
                        for tc in response.tool_calls
                    )
                )
                for tc, output in zip(response.tool_calls, outputs, strict=True):
                    call_id = tc.id or f"call_{len(state['tool_calls'])}"
                    state["tool_calls"].append(
                        {"tool": tc.name, "params": tc.input or {}}
                    )
                    tool_results_blocks.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call_id,
                            "content": json.dumps(output, default=str)[:8000],
                        }
                    )
            else:
                for tc in response.tool_calls:
                    call_id = tc.id or f"call_{len(state['tool_calls'])}"
                    output = await self._execute_tool(tc.name, tc.input or {}, state)
                    state["tool_calls"].append(
                        {"tool": tc.name, "params": tc.input or {}}
                    )
                    tool_results_blocks.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call_id,
                            "content": json.dumps(output, default=str)[:8000],
                        }
                    )
            convo_messages.append({"role": "user", "content": tool_results_blocks})

        if not final_text:
            fallback_text = await self.llm.invoke(
                system_prompt,
                convo_messages,
                max_tokens=1536,
            )
            final_text = _strip_dsml_markup(fallback_text)

        intent = self._resolve_intent(state["intents_seen"])
        ordered = [
            state["artifacts"][k]
            for k in state["artifact_order"]
            if k in state["artifacts"]
        ]
        primary_artifact = self._pick_primary_artifact(state["artifacts"], ordered)
        extras = [art for art in ordered if art is not primary_artifact]

        executed_sql = "\n\n".join(state.get("executed_sql") or []) or None
        result = HandlerResult(
            intent=intent,
            context={
                "agent": True,
                "tools_used": [t["tool"] for t in state["tool_calls"]],
            },
            sql=executed_sql,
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
        token: str,
        playlist_id: str,
        uris: list[str],
        *,
        retry_budget_s: float = 15.0,
    ) -> bool:
        if not uris:
            return True
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        url = f"{SPOTIFY_API_BASE}/playlists/{playlist_id}/items"
        deadline = time.monotonic() + retry_budget_s
        async with httpx.AsyncClient(timeout=20.0) as client:
            is_mock = isinstance(
                getattr(client, "_transport", None), httpx.MockTransport
            )
            for i in range(0, len(uris), 100):
                chunk = uris[i : i + 100]
                for attempt in range(3):
                    resp = await spotify_request_async(
                        client, "POST", url, headers=headers, json={"uris": chunk}
                    )
                    if resp.status_code in (200, 201):
                        break
                    if resp.status_code == 429 and attempt < 2:
                        wait_s = parse_retry_after(resp, attempt + 2)
                        remaining = deadline - time.monotonic()
                        if wait_s <= min(remaining, 30.0):
                            logger.warning(
                                "Spotify 429 adding tracks to playlist %s — waiting "
                                "%.1fs and retrying (attempt %d/3)",
                                playlist_id,
                                wait_s,
                                attempt + 2,
                            )
                            await resp.aclose()
                            await asyncio.sleep(0.01 if is_mock else wait_s + 0.3)
                            continue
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
        url = f"{SPOTIFY_API_BASE}/playlists/{playlist_id}/items"
        async with httpx.AsyncClient(timeout=20.0) as client:
            for i in range(0, len(uris), 100):
                payload = {"items": [{"uri": u} for u in uris[i : i + 100]]}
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
        url = f"{SPOTIFY_API_BASE}/playlists/{playlist_id}/items"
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
            "play_mood_mix": self._tool_play_mood_mix,
            "toggle_liked_song": self._tool_toggle_liked_song,
            "orchestrate_app": self._tool_orchestrate_app,
            "query_database_sql": self._tool_query_database_sql,
            "spotify_api_get": self._tool_spotify_api_get,
        }
        handler = dispatch.get(name)
        if handler is None:
            if name.startswith("mcp__"):
                registry = self._resolve_mcp_registry()
                if registry is None:
                    return {"error": "Runtime MCP registry is unavailable"}
                try:
                    return await asyncio.wait_for(
                        registry.call_tool(name, args), timeout=8.0
                    )
                except Exception as exc:  # noqa: BLE001 — offline server never stalls turn
                    logger.warning("Runtime MCP tool %s failed: %s", name, exc)
                    return {"error": f"MCP tool unavailable: {exc}"}
            return {"error": f"Unknown tool: {name}"}
        try:
            return await handler(args, state)
        except Exception as exc:  # noqa: BLE001 — tool error feeds back into ReAct loop cleanly
            logger.warning("Agent tool %s failed: %s", name, exc)
            return {"error": f"{type(exc).__name__}: {exc}"}

    async def _tool_query_database_sql(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        """Developer mode: one read-only SQL statement, hard-capped.

        The guard is deliberately conservative — a single SELECT/WITH, no
        statement separator, wrapped so the model's own ORDER BY still works
        but the row count is bounded by the server, never by the model.
        """
        state["intents_seen"].append(Intent.QUERY_DB)
        sql = str(args.get("sql") or "").strip()
        if not sql:
            return {"error": "sql is required"}
        stripped = sql.rstrip().rstrip(";").strip()
        low = stripped.lower()
        if not (low.startswith("select") or low.startswith("with")):
            return {"error": "read-only: only SELECT or WITH statements are allowed"}
        if ";" in stripped:
            return {"error": "read-only: one statement per call"}
        if any(
            token in low
            for token in (
                " insert ",
                " update ",
                " delete ",
                " drop ",
                " alter ",
                " create ",
                " grant ",
                " revoke ",
                " truncate ",
                " copy ",
                " pg_sleep",
                " nextval",
                " set_config",
                " pg_read_file",
                " lo_import",
                " dblink",
            )
        ):
            return {"error": "read-only: write/DDL/side-effect keywords are refused"}
        # Credentials live in their own tables; a data question never needs
        # them, and a prompt-injected listening row must not be able to read
        # them back into a reply.
        blocked_tables = (
            "spotify_tokens",
            "appwrite",
            "credential",
            "api_key",
            "secret",
            "password",
        )
        if any(name in low for name in blocked_tables):
            return {"error": "read-only: credential/secret tables are not queryable"}
        cache = state.setdefault("sql_cache", {})
        cache_key = " ".join(stripped.split()).lower()
        if cache_key in cache:
            cached = dict(cache[cache_key])
            cached["note"] = (
                "Identical SQL already ran earlier this turn — these are the same "
                "rows; do not re-run it."
            )
            return cached
        limit = min(max(int(args.get("limit") or 100), 1), 200)
        executed_sql = f"SELECT * FROM ({stripped}) AS dev_query LIMIT {limit}"
        try:
            async with async_session_factory() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                await session.execute(text("SET LOCAL statement_timeout = '5000'"))
                result = await session.execute(text(executed_sql))
                rows = [dict(row) for row in result.mappings().all()]
        except Exception as exc:  # noqa: BLE001 — surfaced to the model verbatim
            return {"error": f"{type(exc).__name__}: {exc}"}
        state.setdefault("executed_sql", []).append(executed_sql)
        payload = {"count": len(rows), "limit": limit, "rows": rows}
        cache[cache_key] = payload
        return payload

    async def _tool_spotify_api_get(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        """Developer mode: live Spotify Web API GET (read-only)."""
        state["intents_seen"].append(Intent.RECOMMEND)
        path = str(args.get("path") or "").strip()
        if not path.startswith("/v1/") or "://" in path:
            return {"error": "path must be a Spotify Web API path starting with /v1/"}
        params = args.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        access = await owner_access()
        if not access.token:
            return {
                "error": "spotify_not_connected",
                "recovery": "Connect Spotify in Settings.",
            }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get(
                    f"https://api.spotify.com{path}",
                    headers={"Authorization": f"Bearer {access.token}"},
                    params={str(k): str(v) for k, v in params.items()},
                )
                body: Any
                try:
                    body = resp.json()
                except Exception:
                    body = resp.text[:2000]
                return {"status": resp.status_code, "ok": resp.is_success, "data": body}
        except httpx.HTTPError as exc:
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
            if res.sql:
                state.setdefault("executed_sql", []).append(res.sql.strip())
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
        state.setdefault("executed_sql", []).append(sql.strip())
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
                    "state": {
                        "available": True,
                        "is_playing": False,
                        "device": None,
                        "track": None,
                    },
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
        on_curation = state.get("on_curation")
        resolved_map: dict[int, dict[str, Any]] = {}
        reasons_by_idx: dict[int, str] = {}
        to_resolve: list[tuple[int, dict[str, Any]]] = []
        for idx, t in enumerate(raw_tracks):
            if not isinstance(t, dict) or not t.get("name"):
                continue
            name = str(t.get("name") or "").strip()
            artist = str(t.get("artist") or "").strip()
            uri = str(t.get("uri") or "").strip()
            reason = str(t.get("reason") or "").strip()
            if reason:
                reasons_by_idx[idx] = reason
            matched = by_uri.get(uri) if uri else None
            if matched is None:
                matched = by_key.get((name.lower(), artist.lower()))
            if matched is not None and matched.get("uri"):
                resolved_map[idx] = {
                    **matched,
                    "reason": reason or str(matched.get("reason") or ""),
                    "source": "verified",
                }
            else:
                entry = {"name": name, "artist": artist}
                if uri:
                    entry["uri"] = uri
                to_resolve.append((idx, entry))

        if to_resolve:
            if on_curation is not None:
                await on_curation(
                    {
                        "stage": "resolving",
                        "playlist_name": str(
                            args.get("name") or "Spotify AI Mix"
                        ).strip()[:100],
                        "total_tracks": len(resolved_map) + len(to_resolve),
                        "detail": f"Verifying {len(to_resolve)} track(s) on Spotify…",
                    }
                )
            async with async_session_factory() as session:
                looked_up = await playlist_creation.find_track_uris(
                    [entry for _, entry in to_resolve], session, token=access.token
                )
            for (idx, _), row in zip(to_resolve, looked_up, strict=True):
                if reasons_by_idx.get(idx):
                    row = {**row, "reason": reasons_by_idx[idx]}
                resolved_map[idx] = row

        resolved = [resolved_map[i] for i in sorted(resolved_map)]
        uris = [row["uri"] for row in resolved if row.get("uri")]
        if not uris:
            return {"ok": False, "reason": "unresolved_tracks"}

        if on_curation is not None and action in ("create", "add_tracks"):
            pl_label = str(
                args.get("name") or args.get("playlist_id") or "Spotify AI Mix"
            ).strip()[:100]
            resolved_with_uri = [row for row in resolved if row.get("uri")]
            for t_idx, row in enumerate(resolved_with_uri, start=1):
                await on_curation(
                    {
                        "stage": "adding",
                        "playlist_name": pl_label,
                        "track_index": t_idx,
                        "total_tracks": len(resolved_with_uri),
                        "track": {
                            "name": str(row.get("name") or ""),
                            "artist": str(row.get("artist") or ""),
                            "uri": str(row.get("uri") or ""),
                            "reason": str(row.get("reason") or ""),
                        },
                    }
                )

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
                    "state": {
                        "available": True,
                        "is_playing": False,
                        "device": None,
                        "track": None,
                    },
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
                    "state": {
                        "available": True,
                        "is_playing": False,
                        "device": None,
                        "track": None,
                    },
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
        quota_wait = is_quota_blocked("write")
        saved_locally = False
        partial_error: dict[str, Any] | None = None
        partial_added = 0

        if quota_wait > 0:
            async with async_session_factory() as session:
                created = await playlist_creation.save_local_playlist(
                    session, name=name, description=desc, tracks=resolved
                )
            saved_locally = bool(created.get("ok"))
        else:
            created = await playlist_creation.create_playlist(
                access.token,
                name=name,
                description=desc,
                track_uris=uris,
                is_public=False,
            )

        if not created.get("ok"):
            err = created.get("error")
            err_dict = err if isinstance(err, dict) else {}
            playlist_id = str(err_dict.get("playlist_id") or "").strip()
            already_added = int(err_dict.get("added") or 0)
            is_429_quota = err_dict.get("status") == 429 and (
                "QUOTA_EXCEEDED" in str(err_dict.get("detail") or "").upper()
                or float(err_dict.get("retry_after_s") or 0) > 60.0
            )
            if is_429_quota and already_added == 0:
                # Clean up the empty orphan playlist on Spotify so we never
                # litter the user's account, then save the full playlist locally
                # in SpotRecap Library so it is immediately playable & exportable.
                if playlist_id:
                    try:
                        async with httpx.AsyncClient(timeout=10.0) as _cleanup:
                            await _cleanup.delete(
                                f"{SPOTIFY_API_BASE}/me/library",
                                headers={"Authorization": f"Bearer {access.token}"},
                                params={"uris": f"spotify:playlist:{playlist_id}"},
                            )
                    except httpx.HTTPError:
                        pass
                async with async_session_factory() as session:
                    local_res = await playlist_creation.save_local_playlist(
                        session, name=name, description=desc, tracks=resolved
                    )
                if local_res.get("ok"):
                    created = local_res
                    saved_locally = True
                    quota_wait = float(
                        err_dict.get("retry_after_s") or is_quota_blocked("write") or 0
                    )
            elif not playlist_id:
                return {"ok": False, "error": err}
            else:
                # The playlist itself exists on Spotify; only the track-add step
                # was rate-limited.  Spend a bounded retry window on the missing
                # tracks before telling the model the write was partial.
                remaining = uris[already_added:]
                recovered = (
                    await self._async_add_playlist_tracks(
                        access.token, playlist_id, remaining
                    )
                    if remaining
                    else True
                )
                if not recovered:
                    partial_error = err_dict
                    partial_added = already_added
                created = {
                    "ok": True,
                    "id": playlist_id,
                    "uri": f"spotify:playlist:{playlist_id}",
                    "url": f"https://open.spotify.com/playlist/{playlist_id}",
                    "name": name,
                    "description": desc,
                    "track_count": len(uris) if recovered else already_added,
                }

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
            name=str(created.get("name") or name),
            description=str(created.get("description") or desc),
            url=str(created.get("url")) if created.get("url") else None,
            uri=str(created.get("uri")) if created.get("uri") else None,
            playlist_id=str(created.get("id")) if created.get("id") else None,
            tracks=card_tracks,
        )
        if partial_error is not None:
            reason = (
                "rate_limited"
                if partial_error.get("status") == 429
                else str(partial_error.get("reason") or "spotify_status")
            )
            partial_tracks = card_tracks[:partial_added]
            detail = (
                f"Playlist created on Spotify, but only {partial_added} of {len(uris)} "
                "tracks could be added before Spotify rate-limited the request. The "
                "playlist exists and is shown; retry adding the remaining tracks shortly."
            )
            card = _card(
                ok=partial_added > 0,
                name=card["name"],
                description=card["description"],
                url=card.get("url"),
                uri=card.get("uri"),
                playlist_id=card.get("id"),
                tracks=partial_tracks,
                reason=reason,
                detail=detail,
            )
            self._record_artifact(state, card)
            return {
                "ok": False,
                "reason": reason,
                "retryable": reason == "rate_limited",
                "playlist_id": card.get("id"),
                "added_count": partial_added,
                "requested_count": len(uris),
                "detail": detail,
                "error": {
                    "reason": reason,
                    "status": partial_error.get("status"),
                    "retry_after_s": partial_error.get("retry_after_s"),
                    "playlist_id": card.get("id"),
                    "added": partial_added,
                },
                "playlist": {
                    "id": card.get("id"),
                    "name": card["name"],
                    "url": card.get("url"),
                    "track_count": partial_added,
                    "tracks": [
                        {"name": t["name"], "artist": t["artist"], "uri": t["uri"]}
                        for t in partial_tracks
                    ],
                },
            }
        if saved_locally:
            hours_wait = round(quota_wait / 3600.0, 1) if quota_wait > 0 else 0
            quota_note = (
                f"Saved '{card['name']}' with all {len(card_tracks)} tracks to your SpotRecap Library "
                f"({card.get('url')}). Spotify's Development Mode daily playlist-write quota is currently "
                f"exhausted"
                + (f" (resets in ~{hours_wait}h)" if hours_wait else "")
                + ", so live Spotify track-add was skipped without creating an empty orphan playlist."
            )
            card = _card(
                ok=True,
                name=card["name"],
                description=card["description"],
                url=card.get("url"),
                uri=card.get("uri"),
                playlist_id=card.get("id"),
                tracks=card_tracks,
                detail=quota_note,
            )
            card["saved_locally"] = True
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
            "saved_locally": saved_locally,
            "detail": card.get("detail") if saved_locally else None,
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
            "devices": (res.artifact or {}).get("devices")
            if isinstance(res.artifact, dict)
            else None,
        }

    async def _tool_play_mood_mix(
        self, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        """Roadmap v7 P1.2 · Instant Mood/Radio DJ with automatic device wakeup."""
        state["intents_seen"].append(Intent.PLAYBACK_CONTROL)
        prompt = str(args.get("prompt") or "").strip()
        mood = str(args.get("mood") or "").strip()
        artist = str(args.get("artist") or "").strip()
        limit = max(2, min(15, int(args.get("limit") or 6)))
        auto_play = bool(args.get("auto_play", True))
        explicit_device = str(args.get("device_id") or "").strip() or None

        async with async_session_factory() as db:
            tracks = await instant_dj.select_dj_tracks(
                db,
                prompt=prompt,
                mood=mood,
                artist=artist,
                limit=limit,
            )
        if not tracks:
            return {
                "ok": False,
                "reason": "no_matching_tracks",
                "detail": "No matching tracks found in the local listening library.",
                "tracks": [],
            }

        started = False
        queued_count = 0
        device_info: dict[str, Any] | None = None
        reason: str | None = None
        detail = f"Selected {len(tracks)} tracks for '{prompt}'."

        if auto_play and not is_quota_blocked("write"):
            access = await owner_access()
            if access.token:
                client = ConnectPlaybackClient(access.token)
                pb_state = await asyncio.to_thread(client.read_state)
                target_id = (
                    instant_dj.pick_preferred_device_id(
                        list(pb_state.devices), explicit_device_id=explicit_device
                    )
                    if pb_state.available
                    else explicit_device
                )
                if target_id:
                    matched = next(
                        (d for d in (pb_state.devices or []) if d.id == target_id),
                        None,
                    )
                    if matched is not None:
                        device_info = {
                            "id": matched.id,
                            "name": matched.name,
                            "type": matched.kind,
                        }
                    play_res = await asyncio.to_thread(
                        client.command,
                        "play_uri",
                        uri=tracks[0]["uri"],
                        device_id=target_id,
                    )
                    started = bool(getattr(play_res, "ok", False))
                    if started:
                        for extra in tracks[1 : min(len(tracks), 6)]:
                            q_res = await asyncio.to_thread(
                                client.command,
                                "queue",
                                uri=extra["uri"],
                                device_id=target_id,
                            )
                            if getattr(q_res, "ok", False):
                                queued_count += 1
                        detail = (
                            f"Playing {tracks[0]['name']} by {tracks[0]['artist']} "
                            f"and queued {queued_count} more."
                            if queued_count
                            else f"Playing {tracks[0]['name']} by {tracks[0]['artist']}."
                        )
                    else:
                        reason = "playback_failed"
                else:
                    reason = "no_device"
                    detail = (
                        f"Selected {len(tracks)} tracks, but no Spotify Connect device "
                        "is currently awake. Tap Play on any track card to start."
                    )
            else:
                reason = "no_token"
        elif is_quota_blocked("write"):
            reason = "quota_exceeded"

        artifact = {
            "type": "dj_mix",
            "title": prompt[:80] or "Instant DJ Mix",
            "prompt": prompt,
            "started": started,
            "queued_count": queued_count,
            "device": device_info,
            "tracks": tracks,
            "detail": detail,
            "reason": reason,
        }
        self._record_artifact(state, artifact)
        return {
            "ok": True,
            "started": started,
            "queued_count": queued_count,
            "device": device_info,
            "detail": detail,
            "reason": reason,
            "tracks": tracks,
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
                return {
                    "ok": False,
                    "error": f"Route '{route}' is not a valid SpotRecap destination.",
                }
            payload = {
                "ok": True,
                "action": "navigate",
                "route": route,
                "label": f"Open {route}",
            }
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
                return {
                    "ok": False,
                    "error": "seed_query is required for seed_track_lookup",
                }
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
            return {
                "ok": False,
                "error": f"Unsupported orchestrate_app action: {action}",
            }

        self._record_artifact(state, {"type": "app_action", **payload})
        return payload
