"""Taste-ranked recommendation routes.

``GET /api/recommend/for-you`` is the read side of the learning loop: picks come
from the stored taste profile, every pick carries its explanation, and the
response reports what the listener's own feedback did to the ranking.  The write
side (``POST /api/recommend/feedback``) lives in ``ui_routes`` and returns the
same loop accounting via :class:`~spotify_ai.services.recommend_service.RecommendService`.
"""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.client import LLMClient
from spotify_ai.db.session import get_db, sync_session_factory
from spotify_ai.services.recommend_service import RecommendService
from spotify_ai.services.spotify_rate_limit import spotify_request_async

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/recommend", tags=["recommend"])


class DismissRequest(BaseModel):
    """Body for POST /api/recommend/dismiss — "don't show me again"."""

    track_uri: str = Field(..., min_length=1)
    #: The live session whose list drops the track immediately; the durable
    #: ``app_feedback`` row is what covers every later one.
    session_id: str = Field("for-you", max_length=64)


@router.get("/for-you", summary="Taste-ranked picks with explanations")
async def for_you(
    limit: int = Query(12, ge=1, le=50),
    exclude_recent_days: int = Query(30, ge=0, le=3650),
    narrate: bool = Query(
        False, description="Add a one-paragraph LLM summary on the background rail"
    ),
    novelty: float | None = Query(
        None,
        ge=0.0,
        le=1.0,
        description="E-8 control: 0 = your own library, 1 = all new ground",
    ),
    diversity: float | None = Query(
        None,
        ge=0.0,
        le=1.0,
        description="E-8 control: 0 = score order, 1 = one track per artist",
    ),
    session_id: str = Query(
        "for-you",
        max_length=64,
        description="E-8: the session whose don't-show-me-again ledger applies",
    ),
    window: str = Query(
        "recent",
        pattern="^(today|week|month|year|all|recent)$",
        description="Listening time horizon shaping the picks",
    ),
    mood: str | None = Query(
        None,
        max_length=32,
        description="Optional mood/vibe filter (late-night, high-energy, focus, chill, melancholy, upbeat, deep-cuts)",
    ),
    use_hindsight: bool = Query(
        True,
        description="Weight picks using active Hindsight / conversation memories",
    ),
    refresh_nonce: int = Query(
        0,
        ge=0,
        le=100000,
        description="Rotation nonce incremented on Refresh so picks rotate cleanly",
    ),
    exclude_uris: str | None = Query(
        None,
        max_length=4000,
        description="Comma-separated Spotify URIs already shown to avoid repeats on refresh",
    ),
) -> dict[str, Any]:
    """Return tracks ranked by taste profile + recent listening window + Hindsight memory + mood."""
    parsed_exclude_uris = (
        [u.strip() for u in exclude_uris.split(",") if u.strip()]
        if exclude_uris
        else None
    )

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return RecommendService.for_you(
                db,
                limit=limit,
                exclude_recent_days=exclude_recent_days,
                novelty=novelty,
                diversity=diversity,
                session_id=session_id,
                window=window,
                mood=mood,
                use_hindsight=use_hindsight,
                refresh_nonce=refresh_nonce,
                exclude_uris=parsed_exclude_uris,
            )

    payload = await asyncio.to_thread(_run)
    if narrate and payload.get("items"):
        payload["narration"] = await asyncio.to_thread(
            RecommendService.narrate, payload
        )
    return payload


@router.post("/dismiss", summary="Don't show me again")
async def dismiss(body: DismissRequest) -> dict[str, Any]:
    """Hide one track from this session's list and from every later ranking.

    The write is a durable ``app_feedback`` row carrying the ``dont_show`` signal,
    which the taste engine excludes without a date window; the running process
    also records the id in the session's ledger so the list on screen drops it
    before the refetch.
    """

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return RecommendService.dismiss(
                db, track_uri=body.track_uri, session_id=body.session_id
            )

    result = await asyncio.to_thread(_run)
    logger.info(
        "Dismiss %s in session %s -> %s",
        body.track_uri,
        body.session_id,
        result.get("status"),
    )
    return result


@router.get("/loop-state", summary="How feedback currently bends the ranking")
async def loop_state() -> dict[str, Any]:
    """Return the feedback state the ranker is applying (counts and ids)."""
    return await asyncio.to_thread(_loop_state)


def _loop_state() -> dict[str, Any]:
    with sync_session_factory() as db:
        return RecommendService.loop_state(db)


# ── Discover Hub stats, time-windowed seeds, and Heavy Reasoning Similar Songs ─


def _extract_spotify_id(uri: str | None) -> str:
    raw = (uri or "").strip()
    if raw.startswith("spotify:track:"):
        return raw.split(":")[-1]
    if raw.startswith("spotify:artist:"):
        return raw.split(":")[-1]
    return ""


@router.get("/discover-stats", summary="Discover hub live listening and coverage stats")
async def discover_stats() -> dict[str, Any]:
    """Return compact live stats for the Discover hub."""

    def _run() -> dict[str, Any]:
        now = datetime.now(UTC)
        day_ago = now - timedelta(hours=24)
        week_ago = now - timedelta(days=7)
        month_ago = now - timedelta(days=30)
        with sync_session_factory() as db:
            counts = (
                db.execute(
                    text(
                        """
                    SELECT
                      (SELECT COUNT(*) FROM tracks) AS total_tracks,
                      (SELECT COUNT(*) FROM artists) AS total_artists,
                      (SELECT COUNT(*) FROM listening_history WHERE ts >= :day_ago) AS plays_today,
                      (SELECT COUNT(*) FROM listening_history WHERE ts >= :week_ago) AS plays_week,
                      (SELECT COUNT(*) FROM listening_history WHERE ts >= :month_ago) AS plays_month,
                      (SELECT COUNT(*) FROM semantic_vibe_vectors) AS vibe_vectors,
                      (SELECT COUNT(*) FROM conversation_memory cm WHERE NOT EXISTS (SELECT 1 FROM sync_state ss WHERE ss.source = 'memory_retired' AND jsonb_exists(ss.details->'retired_at', cm.id::text))) AS active_memories
                    """
                    ),
                    {"day_ago": day_ago, "week_ago": week_ago, "month_ago": month_ago},
                )
                .mappings()
                .first()
            )

            top_artist = (
                db.execute(
                    text(
                        """
                    SELECT a.name, COUNT(*) AS plays
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    JOIN artists a ON a.id = t.artist_id
                    WHERE lh.ts >= :week_ago
                    GROUP BY a.id, a.name
                    ORDER BY plays DESC
                    LIMIT 1
                    """
                    ),
                    {"week_ago": week_ago},
                )
                .mappings()
                .first()
            )

        c = dict(counts or {})
        total_tracks = int(c.get("total_tracks") or 0)
        vibe_vectors = int(c.get("vibe_vectors") or 0)
        vibe_pct = (
            round((vibe_vectors / total_tracks) * 100, 1) if total_tracks else 0.0
        )
        return {
            "total_tracks": total_tracks,
            "total_artists": int(c.get("total_artists") or 0),
            "plays_today": int(c.get("plays_today") or 0),
            "plays_week": int(c.get("plays_week") or 0),
            "plays_month": int(c.get("plays_month") or 0),
            "vibe_vectors": vibe_vectors,
            "vibe_coverage_pct": vibe_pct,
            "active_memories": int(c.get("active_memories") or 0),
            "top_artist_week": (
                {"name": top_artist["name"], "plays": int(top_artist["plays"])}
                if top_artist
                else None
            ),
        }

    try:
        return await asyncio.to_thread(_run)
    except Exception as exc:  # noqa: BLE001
        logger.warning("discover_stats failed: %s", exc)
        return {"error": "unavailable"}


@router.get(
    "/listening-seeds", summary="Most-listened tracks or artists by time window"
)
async def listening_seeds(
    window: str = Query("week", pattern="^(today|week|month|all)$"),
    kind: str = Query("tracks", pattern="^(tracks|artists)$"),
    limit: int = Query(16, ge=1, le=40),
) -> dict[str, Any]:
    """Return top listened tracks or artists for today, week, month, or all-time."""

    def _run() -> dict[str, Any]:
        now = datetime.now(UTC)
        since: datetime | None = None
        if window == "today":
            since = now - timedelta(hours=24)
        elif window == "week":
            since = now - timedelta(days=7)
        elif window == "month":
            since = now - timedelta(days=30)

        where_clause = "WHERE lh.track_id IS NOT NULL" + (
            " AND lh.ts >= :since" if since else ""
        )
        params: dict[str, Any] = {"limit": limit}
        if since:
            params["since"] = since

        with sync_session_factory() as db:
            if kind == "artists":
                rows = (
                    db.execute(
                        text(
                            f"""
                        WITH artist_stats AS (
                          SELECT
                            a.id AS artist_id,
                            a.name AS artist_name,
                            a.spotify_uri AS artist_uri,
                            COUNT(*) AS plays,
                            COUNT(DISTINCT t.id) AS unique_tracks,
                            COALESCE(SUM(lh.ms_played), 0) AS total_ms
                          FROM listening_history lh
                          JOIN tracks t ON t.id = lh.track_id
                          JOIN artists a ON a.id = t.artist_id
                          {where_clause}
                          GROUP BY a.id, a.name, a.spotify_uri
                          ORDER BY plays DESC, total_ms DESC
                          LIMIT :limit
                        ),
                        top_track AS (
                          SELECT DISTINCT ON (t.artist_id)
                            t.artist_id,
                            t.id AS top_track_id,
                            t.name AS top_track_name,
                            t.spotify_uri AS top_track_uri,
                            COUNT(*) AS track_plays
                          FROM listening_history lh
                          JOIN tracks t ON t.id = lh.track_id
                          {where_clause}
                          GROUP BY t.artist_id, t.id, t.name, t.spotify_uri
                          ORDER BY t.artist_id, track_plays DESC
                        )
                        SELECT
                          s.artist_id,
                          s.artist_name,
                          s.artist_uri,
                          s.plays,
                          s.unique_tracks,
                          s.total_ms,
                          tt.top_track_id,
                          tt.top_track_name,
                          tt.top_track_uri
                        FROM artist_stats s
                        LEFT JOIN top_track tt ON tt.artist_id = s.artist_id
                        ORDER BY s.plays DESC, s.total_ms DESC
                        """
                        ),
                        params,
                    )
                    .mappings()
                    .all()
                )
                items = [
                    {
                        "artist_id": int(r["artist_id"]),
                        "name": str(r["artist_name"]),
                        "spotify_uri": str(r["artist_uri"] or ""),
                        "plays": int(r["plays"] or 0),
                        "unique_tracks": int(r["unique_tracks"] or 0),
                        "minutes": round(int(r["total_ms"] or 0) / 60000.0, 1),
                        "top_track_id": int(r["top_track_id"])
                        if r["top_track_id"]
                        else None,
                        "top_track_name": str(r["top_track_name"] or ""),
                        "top_track_uri": str(r["top_track_uri"] or ""),
                        "top_track_spotify_id": _extract_spotify_id(r["top_track_uri"]),
                    }
                    for r in rows
                ]
                return {"window": window, "kind": "artists", "items": items}

            rows = (
                db.execute(
                    text(
                        f"""
                    SELECT
                      t.id AS track_id,
                      t.name AS track_name,
                      t.spotify_uri AS track_uri,
                      a.id AS artist_id,
                      COALESCE(a.name, 'Unknown Artist') AS artist_name,
                      COUNT(*) AS plays,
                      COALESCE(SUM(lh.ms_played), 0) AS total_ms,
                      MAX(lh.ts) AS last_played
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    LEFT JOIN artists a ON a.id = t.artist_id
                    {where_clause}
                    GROUP BY t.id, t.name, t.spotify_uri, a.id, a.name
                    ORDER BY plays DESC, total_ms DESC
                    LIMIT :limit
                    """
                    ),
                    params,
                )
                .mappings()
                .all()
            )
            items = [
                {
                    "track_id": int(r["track_id"]),
                    "name": str(r["track_name"]),
                    "artist_name": str(r["artist_name"]),
                    "artist_id": int(r["artist_id"]) if r["artist_id"] else None,
                    "spotify_uri": str(r["track_uri"] or ""),
                    "spotify_id": _extract_spotify_id(r["track_uri"]),
                    "plays": int(r["plays"] or 0),
                    "minutes": round(int(r["total_ms"] or 0) / 60000.0, 1),
                    "last_played": r["last_played"].isoformat()
                    if r["last_played"]
                    else None,
                }
                for r in rows
            ]
            return {"window": window, "kind": "tracks", "items": items}

    try:
        return await asyncio.to_thread(_run)
    except Exception as exc:  # noqa: BLE001
        logger.warning("listening_seeds failed (%s/%s): %s", window, kind, exc)
        return {"window": window, "kind": kind, "items": [], "error": "unavailable"}


class SimilarReasoningRequest(BaseModel):
    """Body for POST /api/recommend/similar-reasoning."""

    track_name: str = Field(..., min_length=1, max_length=240)
    artist_name: str = Field("", max_length=240)
    track_id: int | None = None
    spotify_id: str | None = None
    spotify_uri: str | None = None
    mood: str = Field("", max_length=64)
    limit: int = Field(12, ge=4, le=20)


def _extract_json_payload(raw_text: str) -> dict[str, Any] | None:
    text_s = (raw_text or "").strip()
    if not text_s:
        return None
    # Strip markdown code fences if present
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text_s, re.DOTALL)
    candidate = fenced.group(1) if fenced else text_s
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(candidate[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


async def _resolve_spotify_track(
    client: httpx.AsyncClient,
    token: str,
    title: str,
    artist: str,
) -> dict[str, Any] | None:
    q = f"track:{title} artist:{artist}".strip() if artist else title
    try:
        resp = await spotify_request_async(
            client,
            "GET",
            "https://api.spotify.com/v1/search",
            params={"q": q, "type": "track", "limit": 1},
            headers={"Authorization": f"Bearer {token}"},
            max_wait_s=6.0,
        )
        if resp.status_code != 200:
            return None
        items = (resp.json().get("tracks") or {}).get("items") or []
        if not items and artist:
            resp2 = await spotify_request_async(
                client,
                "GET",
                "https://api.spotify.com/v1/search",
                params={"q": f"{title} {artist}", "type": "track", "limit": 1},
                headers={"Authorization": f"Bearer {token}"},
                max_wait_s=6.0,
            )
            if resp2.status_code == 200:
                items = (resp2.json().get("tracks") or {}).get("items") or []
        if not items:
            return None
        t = items[0]
        images = (t.get("album") or {}).get("images") or []
        return {
            "spotify_id": t.get("id") or "",
            "spotify_uri": t.get("uri") or "",
            "name": t.get("name") or title,
            "artist": ", ".join(
                a.get("name", "") for a in (t.get("artists") or []) if a.get("name")
            )
            or artist,
            "album": (t.get("album") or {}).get("name") or "",
            "cover_url": images[-1]["url"]
            if len(images) > 1
            else (images[0]["url"] if images else None),
            "preview_url": t.get("preview_url"),
            "duration_ms": t.get("duration_ms"),
        }
    except Exception:  # noqa: BLE001
        return None


@router.post(
    "/similar-reasoning", summary="Heavy-reasoning LLM + Hindsight memory similar songs"
)
async def similar_reasoning(
    body: SimilarReasoningRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Find deeply relevant similar songs using Hindsight memories + heavy LLM reasoning."""

    def _gather_memory_and_library() -> dict[str, Any]:
        with sync_session_factory() as sdb:
            mems = (
                sdb.execute(
                    text(
                        """
                    SELECT id, memory_type AS category, memory_text AS content
                    FROM conversation_memory
                    WHERE NOT EXISTS (SELECT 1 FROM sync_state ss WHERE ss.source = 'memory_retired' AND jsonb_exists(ss.details->'retired_at', conversation_memory.id::text))
                    ORDER BY created_at DESC
                    LIMIT 18
                    """
                    )
                )
                .mappings()
                .all()
            )

            top_recent = (
                sdb.execute(
                    text(
                        """
                    SELECT t.name, COALESCE(a.name, '') AS artist_name, COUNT(*) AS plays
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    LEFT JOIN artists a ON a.id = t.artist_id
                    WHERE lh.ts >= :since
                    GROUP BY t.id, t.name, a.name
                    ORDER BY plays DESC
                    LIMIT 10
                    """
                    ),
                    {"since": datetime.now(UTC) - timedelta(days=30)},
                )
                .mappings()
                .all()
            )

            return {
                "memories": [dict(m) for m in mems],
                "top_recent": [dict(r) for r in top_recent],
            }

    ctx = await asyncio.to_thread(_gather_memory_and_library)
    memories = ctx["memories"]
    top_recent = ctx["top_recent"]

    mem_lines = [
        f"- [{m.get('category') or 'memory'}] {m.get('content')}"
        for m in memories[:14]
        if m.get("content")
    ]
    recent_lines = [
        f"- {r['name']} — {r['artist_name']} ({r['plays']} plays)" for r in top_recent
    ]

    prompt = (
        f"You are an expert music curator with deep knowledge of sonic texture, production, "
        f"harmony, BPM, mood, and listener psychology.\n\n"
        f'SEED TRACK: "{body.track_name}" by {body.artist_name or "Unknown Artist"}\n'
        + (f"MOOD FILTER: {body.mood}\n" if body.mood else "")
        + "\nLISTENER HINDSIGHT MEMORIES:\n"
        + ("\n".join(mem_lines) if mem_lines else "- (No stored memories yet)")
        + "\n\nLISTENER TOP RECENT TRACKS (30d):\n"
        + ("\n".join(recent_lines) if recent_lines else "- (No recent tracks)")
        + f"\n\nTASK: Use deep, careful reasoning to recommend {body.limit} real, existing songs "
        f"that are deeply similar to the seed track AND tailored to this listener's memories and taste. "
        f"Do NOT include the seed track itself. Mix acclaimed cuts and hidden gems.\n\n"
        f"Return STRICT JSON ONLY with this exact schema:\n"
        f'{{"reasoning_summary": "2-3 sentence explanation of the sonic & memory bridge you used", '
        f'"tracks": [{{"name": "Track Title", "artist": "Artist Name", "match_score": 94, '
        f'"reason": "Concise 1-sentence reason connecting sonic feel + listener taste"}}]}}'
    )

    llm = LLMClient()
    reasoning_summary = ""
    raw_tracks: list[dict[str, Any]] = []
    llm_error: str | None = None

    try:
        reply = await llm.invoke(
            "You are a precision music recommendation engine. Always output valid JSON "
            "with real Spotify-catalog tracks. Never invent fake song titles.",
            [{"role": "user", "content": prompt}],
            temperature=0.65,
            max_tokens=2400,
        )
        parsed = _extract_json_payload(reply if isinstance(reply, str) else str(reply))
        if parsed:
            reasoning_summary = str(parsed.get("reasoning_summary") or "").strip()
            raw_tracks = [
                t
                for t in (parsed.get("tracks") or [])
                if isinstance(t, dict) and t.get("name")
            ]
    except Exception as exc:  # noqa: BLE001
        llm_error = str(exc)
        logger.warning("similar_reasoning LLM call failed: %s", exc)

    # Resolve Spotify track URIs / cover art / preview URLs via owner token
    spotify_token: str | None = None
    try:
        from spotify_ai.api.spotify_routes import _owner_token

        owner = await _owner_token(db)
        spotify_token = owner.token
    except Exception:  # noqa: BLE001
        spotify_token = None

    resolved_tracks: list[dict[str, Any]] = []
    if raw_tracks and spotify_token:
        async with httpx.AsyncClient() as hclient:
            tasks = [
                _resolve_spotify_track(
                    hclient,
                    spotify_token,
                    str(t.get("name") or ""),
                    str(t.get("artist") or ""),
                )
                for t in raw_tracks[: body.limit]
            ]
            lookups = await asyncio.gather(*tasks, return_exceptions=True)
            for orig, found in zip(raw_tracks[: body.limit], lookups, strict=False):
                base = {
                    "name": str(orig.get("name") or ""),
                    "artist": str(orig.get("artist") or ""),
                    "match_score": int(orig.get("match_score") or 90),
                    "reason": str(orig.get("reason") or ""),
                    "spotify_id": "",
                    "spotify_uri": "",
                    "cover_url": None,
                    "preview_url": None,
                    "album": "",
                }
                if isinstance(found, dict) and found.get("spotify_uri"):
                    base.update({k: v for k, v in found.items() if v is not None})
                resolved_tracks.append(base)
    else:
        for orig in raw_tracks[: body.limit]:
            resolved_tracks.append(
                {
                    "name": str(orig.get("name") or ""),
                    "artist": str(orig.get("artist") or ""),
                    "match_score": int(orig.get("match_score") or 90),
                    "reason": str(orig.get("reason") or ""),
                    "spotify_id": "",
                    "spotify_uri": "",
                    "cover_url": None,
                    "preview_url": None,
                    "album": "",
                }
            )

    return {
        "seed": {
            "name": body.track_name,
            "artist": body.artist_name,
            "track_id": body.track_id,
            "spotify_id": body.spotify_id,
            "spotify_uri": body.spotify_uri,
        },
        "reasoning_summary": reasoning_summary
        or (
            "Matched sonic texture, mood, and your stored Hindsight taste profile."
            if resolved_tracks
            else "Could not generate AI recommendations right now."
        ),
        "memories_used": [
            {
                "id": m.get("id"),
                "category": m.get("category"),
                "content": m.get("content"),
            }
            for m in memories[:6]
        ],
        "tracks": resolved_tracks,
        "error": llm_error,
    }


class AICurateRequest(BaseModel):
    """Body for POST /api/recommend/ai-curate — Chat-aligned Hindsight + multi-horizon curator."""

    prompt: str = Field("", max_length=600)
    window: str = Field("recent", pattern="^(today|week|month|year|all|recent)$")
    mood: str | None = Field(None, max_length=32)
    novelty: float = Field(0.5, ge=0.0, le=1.0)
    diversity: float = Field(0.6, ge=0.0, le=1.0)
    use_hindsight: bool = True
    exclude_tracks: list[str] = Field(default_factory=list)
    limit: int = Field(10, ge=4, le=20)


@router.post(
    "/ai-curate",
    summary="Chat-aligned AI recommendations using multi-horizon listening + Hindsight memory",
)
async def ai_curate(
    body: AICurateRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Curate fresh tracks using day/week/month/year/all-time listening + Hindsight memories."""

    def _gather_context() -> dict[str, Any]:
        with sync_session_factory() as sdb:
            memories = (
                RecommendService._active_hindsight_memories(sdb, limit=18)
                if body.use_hindsight
                else []
            )
            horizons: dict[str, list[dict[str, Any]]] = {}
            now = datetime.now(UTC)
            for label, days in (
                ("today", 1),
                ("week", 7),
                ("month", 30),
                ("year", 365),
                ("all_time", None),
            ):
                where = "WHERE lh.track_id IS NOT NULL" + (
                    " AND lh.ts >= :since" if days is not None else ""
                )
                params: dict[str, Any] = {"lim": 6}
                if days is not None:
                    params["since"] = now - timedelta(days=days)
                rows = (
                    sdb.execute(
                        text(
                            f"""
                            SELECT a.name AS artist_name,
                                   COUNT(*) AS plays,
                                   MAX(t.name) AS sample_track
                            FROM listening_history lh
                            JOIN tracks t ON t.id = lh.track_id
                            JOIN artists a ON a.id = t.artist_id
                            {where}
                            GROUP BY a.id, a.name
                            ORDER BY plays DESC
                            LIMIT :lim
                            """
                        ),
                        params,
                    )
                    .mappings()
                    .all()
                )
                horizons[label] = [
                    {
                        "artist": str(r["artist_name"]),
                        "plays": int(r["plays"] or 0),
                        "sample_track": str(r["sample_track"] or ""),
                    }
                    for r in rows
                ]
            return {"memories": memories, "horizons": horizons}

    ctx = await asyncio.to_thread(_gather_context)
    memories = ctx["memories"]
    horizons = ctx["horizons"]

    horizon_lines: list[str] = []
    for key, title in (
        ("today", "TODAY (24h)"),
        ("week", "THIS WEEK (7d)"),
        ("month", "THIS MONTH (30d)"),
        ("year", "THIS YEAR (365d)"),
        ("all_time", "ALL-TIME"),
    ):
        entries = horizons.get(key) or []
        if entries:
            joined = ", ".join(
                f"{e['artist']} ({e['plays']} plays, e.g. '{e['sample_track']}')"
                for e in entries[:5]
            )
            horizon_lines.append(f"- {title}: {joined}")

    mem_lines = [
        f"- [{m.get('category') or 'memory'}] {m.get('content')}"
        for m in memories[:14]
        if m.get("content")
    ]
    exclude_str = ", ".join(body.exclude_tracks[:24]) if body.exclude_tracks else "None"
    user_ask = (body.prompt or "").strip() or (
        f"Curate a fresh mix grounded in my {body.window} listening"
        + (f" with a {body.mood} vibe" if body.mood else "")
        + "."
    )

    prompt_text = (
        "You are SpotRecap's personal music curator — the same intelligence behind Chat & Hindsight.\n\n"
        f"USER REQUEST: {user_ask}\n"
        f"ACTIVE TIME FOCUS: {body.window}\n"
        + (f"MOOD / VIBE FILTER: {body.mood}\n" if body.mood else "")
        + f"NOVELTY (0=familiar favorites, 1=brand-new discoveries): {body.novelty:.2f}\n"
        + f"DIVERSITY (0=cluster around top artists, 1=every track a different artist): {body.diversity:.2f}\n"
        + f"DO NOT REPEAT THESE ALREADY-SHOWN TRACKS: {exclude_str}\n\n"
        + "LISTENER MULTI-HORIZON HISTORY:\n"
        + ("\n".join(horizon_lines) if horizon_lines else "- (Limited history)")
        + "\n\nHINDSIGHT MEMORIES & PREFERENCES:\n"
        + ("\n".join(mem_lines) if mem_lines else "- (No stored memories yet)")
        + f"\n\nTASK: Recommend {body.limit} real, existing Spotify tracks tailored to the user's request, "
        + "active time horizon, novelty/diversity settings, and Hindsight memories. "
        + "Do NOT repeat any excluded tracks.\n\n"
        + "Return STRICT JSON ONLY:\n"
        + '{"reasoning_summary": "2-sentence summary referencing the listening horizon & memories used", '
        + '"tracks": [{"name": "Track Title", "artist": "Artist Name", "lane": "new_ground or familiar", '
        + '"match_score": 93, "reason": "Concise 1-sentence reason tying to recent listening, mood, or Hindsight"}]}'
    )

    llm = LLMClient()
    reasoning_summary = ""
    raw_tracks: list[dict[str, Any]] = []
    llm_error: str | None = None

    try:
        reply = await llm.invoke(
            "You are a precision music recommendation curator. Always output valid JSON "
            "with real Spotify-catalog tracks. Never invent fake song titles.",
            [{"role": "user", "content": prompt_text}],
            temperature=0.75,
            max_tokens=2400,
        )
        parsed = _extract_json_payload(reply if isinstance(reply, str) else str(reply))
        if parsed:
            reasoning_summary = str(parsed.get("reasoning_summary") or "").strip()
            raw_tracks = [
                t
                for t in (parsed.get("tracks") or [])
                if isinstance(t, dict) and t.get("name")
            ]
    except Exception as exc:  # noqa: BLE001
        llm_error = str(exc)
        logger.warning("ai_curate LLM call failed: %s", exc)

    spotify_token: str | None = None
    try:
        from spotify_ai.api.spotify_routes import _owner_token

        owner = await _owner_token(db)
        spotify_token = owner.token
    except Exception:  # noqa: BLE001
        spotify_token = None

    resolved_tracks: list[dict[str, Any]] = []
    if raw_tracks and spotify_token:
        async with httpx.AsyncClient() as hclient:
            tasks = [
                _resolve_spotify_track(
                    hclient,
                    spotify_token,
                    str(t.get("name") or ""),
                    str(t.get("artist") or ""),
                )
                for t in raw_tracks[: body.limit]
            ]
            lookups = await asyncio.gather(*tasks, return_exceptions=True)
            for orig, found in zip(raw_tracks[: body.limit], lookups, strict=False):
                base = {
                    "name": str(orig.get("name") or ""),
                    "artist": str(orig.get("artist") or ""),
                    "lane": str(orig.get("lane") or "new_ground"),
                    "match_score": int(orig.get("match_score") or 90),
                    "reason": str(orig.get("reason") or ""),
                    "spotify_id": "",
                    "spotify_uri": "",
                    "cover_url": None,
                    "preview_url": None,
                    "album": "",
                }
                if isinstance(found, dict) and found.get("spotify_uri"):
                    base.update({k: v for k, v in found.items() if v is not None})
                resolved_tracks.append(base)
    else:
        for orig in raw_tracks[: body.limit]:
            resolved_tracks.append(
                {
                    "name": str(orig.get("name") or ""),
                    "artist": str(orig.get("artist") or ""),
                    "lane": str(orig.get("lane") or "new_ground"),
                    "match_score": int(orig.get("match_score") or 90),
                    "reason": str(orig.get("reason") or ""),
                    "spotify_id": "",
                    "spotify_uri": "",
                    "cover_url": None,
                    "preview_url": None,
                    "album": "",
                }
            )

    return {
        "prompt": user_ask,
        "window": body.window,
        "mood": body.mood,
        "reasoning_summary": reasoning_summary
        or (
            "Curated from your multi-horizon listening history and Hindsight memories."
            if resolved_tracks
            else "AI curator unavailable right now — showing taste-ranked picks."
        ),
        "memories_used": [
            {
                "id": m.get("id"),
                "category": m.get("category"),
                "content": m.get("content"),
            }
            for m in memories[:6]
        ],
        "horizons_summary": {
            k: [e["artist"] for e in (v or [])[:3]] for k, v in horizons.items() if v
        },
        "tracks": resolved_tracks,
        "error": llm_error,
    }
