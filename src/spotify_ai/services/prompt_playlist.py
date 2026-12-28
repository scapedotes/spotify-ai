"""Prompted playlist generation with heavy reasoning and refinement.

The owner writes a prompt ("rainy Sunday post-punk, no repeats, start slow…").
This module grounds the LLM in the owner's listening history, saved memories and
(a refinement pass) the playlist's current tracks, asks for a structured plan
with reasoning, then resolves every track to a real Spotify URI through the
existing catalogue-first resolver in :mod:`playlist_creation`.

Pure planning plus resolution; network playlist writes live in ``player_api``
(reusing :func:`playlist_creation.create_playlist` and
:func:`playlist_creation.replace_playlist_tracks`).  Every failure is typed data.
"""

import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.services import playlist_creation

logger = logging.getLogger(__name__)

SPOTIFY_API_BASE = "https://api.spotify.com/v1"
MAX_TRACKS = 40

_EXAMPLES_FALLBACK = (
    "Build around genres, artists, and more — start with my recent favourites",
    "Tap into my listening history — bring back songs I played heavily before but not lately",
    "Bring in world news, culture, and trends — songs climbing globally this month",
    "Enhance my prompt — make every third song a recent release",
)

_PLAN_SYSTEM = """You are SpotRecap's prompted-playlist architect. Think like a music
curator with the owner's full listening history, memories and current request.

Use heavy, careful reasoning:
1. Decode the request into concrete constraints (mood, tempo, era, artists,
   genres, sequencing rules, familiarity vs novelty, exclusions).
2. Balance the playlist: respect every explicit rule, build a deliberate arc
   (opening / middle / closing), avoid repeating an artist back-to-back, and
   explain why each track belongs.
3. Prefer real tracks from the candidate catalogue when they fit; you may also
   suggest well-known tracks outside it when the prompt clearly calls for them.
4. If the request is a refinement, start from the current tracks, apply the
   owner's instruction, and return the COMPLETE updated track list (keep,
   remove, reorder, add) with a short change summary.

Return ONLY one JSON object with this shape:
{
  "name": "short playlist title (<=80 chars)",
  "description": "short description (<=200 chars)",
  "strategy": "2-4 sentence plan",
  "reasoning": "why this sequence works, including trade-offs",
  "changes": "for refinements only: what changed and why",
  "tracks": [
    {"name": "track title", "artist": "artist name", "reason": "one line why this track fits"}
  ]
}
Include 12-30 tracks unless the owner asks for a different length. Never invent
a reason that contradicts the prompt. No markdown fences."""


def _extract_json(raw: str) -> dict[str, Any] | None:
    text_value = (raw or "").strip()
    if not text_value:
        return None
    if text_value.startswith("```"):
        text_value = re.sub(r"^```(?:json)?\s*", "", text_value)
        text_value = re.sub(r"\s*```$", "", text_value)
    try:
        parsed = json.loads(text_value)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    start = text_value.find("{")
    end = text_value.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text_value[start : end + 1])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def _candidate_catalogue(db: AsyncSession) -> dict[str, Any]:
    """A compact, bounded view of the owner's catalogue for grounding."""
    tracks: list[str] = []
    artists: list[str] = []
    memories: list[str] = []
    try:
        rows = (
            (
                await db.execute(
                    text(
                        """
                    SELECT t.name AS name, COALESCE(a.name, '') AS artist,
                           COUNT(*) AS plays
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    LEFT JOIN artists a ON a.id = t.artist_id
                    GROUP BY t.name, a.name
                    ORDER BY plays DESC
                    LIMIT 60
                    """
                    )
                )
            )
            .mappings()
            .all()
        )
        tracks = [
            f"{r['name']} — {r['artist']}".strip(" —") for r in rows if r.get("name")
        ]
        arows = (
            (
                await db.execute(
                    text(
                        """
                    SELECT a.name AS name, COUNT(*) AS plays
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    JOIN artists a ON a.id = t.artist_id
                    GROUP BY a.name
                    ORDER BY plays DESC
                    LIMIT 30
                    """
                    )
                )
            )
            .mappings()
            .all()
        )
        artists = [str(r["name"]) for r in arows if r.get("name")]
        mrows = (
            (
                await db.execute(
                    text(
                        """
                    SELECT memory_text
                    FROM conversation_memory
                    ORDER BY created_at DESC
                    LIMIT 8
                    """
                    )
                )
            )
            .scalars()
            .all()
        )
        memories = [str(m)[:200] for m in mrows if m]
    except Exception as exc:  # noqa: BLE001 — grounding is best-effort
        logger.warning("Prompt playlist catalogue context failed: %s", exc)
    return {"tracks": tracks, "artists": artists, "memories": memories}


async def _generate_json(
    llm: Any,
    system_prompt: str,
    user_prompt: str,
    *,
    heavy: bool = True,
) -> dict[str, Any] | None:
    from spotify_ai.ai import runtime_llm

    options = runtime_llm.generation_from_request(
        temperature=0.45 if heavy else 0.7,
        max_tokens=4096 if heavy else 1024,
        reasoning_effort="deep" if heavy else "fast",
        persona="curator",
    )
    token = runtime_llm.set_generation_options(options)
    try:
        raw = await llm.invoke(
            system_prompt,
            [{"role": "user", "content": user_prompt}],
            max_tokens=4096 if heavy else 1024,
        )
    finally:
        runtime_llm.reset_generation_options(token)
    return _extract_json(raw)


async def generate_plan(
    llm: Any,
    *,
    prompt: str,
    db: AsyncSession,
    token: str | None = None,
    refinement: str = "",
    previous_tracks: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate a reasoned playlist plan and resolve its tracks to URIs."""
    context = await _candidate_catalogue(db)
    lines = [
        "OWNER REQUEST:",
        prompt.strip(),
        "",
        "CANDIDATE CATALOGUE (most-played tracks — prefer these when they fit):",
        "\n".join(f"- {t}" for t in context["tracks"][:40]) or "- (no history yet)",
        "",
        "TOP ARTISTS:",
        ", ".join(context["artists"][:20]) or "(none)",
        "",
        "RECENT DURABLE MEMORIES (Hindsight):",
        "\n".join(f"- {m}" for m in context["memories"]) or "(none yet)",
    ]
    if refinement.strip():
        current = (
            "\n".join(
                f"- {row.get('name') or row.get('track') or ''} — {row.get('artist') or ''}"
                for row in (previous_tracks or [])
            )
            or "(none supplied)"
        )
        lines += [
            "",
            "CURRENT PLAYLIST TRACKS:",
            current,
            "",
            "REFINEMENT INSTRUCTION (apply this to the current playlist):",
            refinement.strip(),
        ]
    user_prompt = "\n".join(lines)
    plan = await _generate_json(llm, _PLAN_SYSTEM, user_prompt, heavy=True)
    if not plan:
        return {
            "ok": False,
            "reason": "invalid_llm_output",
            "detail": "The model did not return a usable playlist plan.",
        }

    raw_tracks = plan.get("tracks") if isinstance(plan.get("tracks"), list) else []
    cleaned: list[dict[str, str]] = []
    seen_names: set[tuple[str, str]] = set()
    for entry in raw_tracks[:MAX_TRACKS]:
        if isinstance(entry, str):
            name, artist, reason = entry, "", ""
        elif isinstance(entry, dict):
            name = str(
                entry.get("name") or entry.get("track") or entry.get("title") or ""
            )
            artist = str(entry.get("artist") or entry.get("artist_name") or "")
            reason = str(entry.get("reason") or "")
        else:
            continue
        name = " ".join(name.split())[:200]
        artist = " ".join(artist.split())[:200]
        key = (name.lower(), artist.lower())
        if not name or key in seen_names:
            continue
        seen_names.add(key)
        cleaned.append({"name": name, "artist": artist, "reason": reason[:300]})

    # Resolve through the catalogue first, Spotify search second (when token).
    resolved_rows: list[dict[str, Any]] = []
    if cleaned:
        try:
            resolved_rows = await playlist_creation.find_track_uris(
                cleaned, db, token=token
            )
        except Exception as exc:  # noqa: BLE001 — resolve failure is data
            logger.warning("Prompt playlist track resolution failed: %s", exc)
            resolved_rows = []

    tracks: list[dict[str, Any]] = []
    for index, item in enumerate(cleaned):
        row = resolved_rows[index] if index < len(resolved_rows) else {}
        tracks.append(
            {
                "name": item["name"],
                "artist": item["artist"],
                "reason": item["reason"],
                "uri": row.get("uri"),
                "resolved": bool(row.get("uri")),
                "source": row.get("source"),
            }
        )
    resolved_uris = [t["uri"] for t in tracks if t.get("uri")]
    return {
        "ok": True,
        "name": str(plan.get("name") or "Prompted playlist")[:80],
        "description": str(plan.get("description") or "")[:300],
        "strategy": str(plan.get("strategy") or "")[:1000],
        "reasoning": str(plan.get("reasoning") or "")[:2000],
        "changes": str(plan.get("changes") or "")[:1000],
        "tracks": tracks,
        "resolved_count": len(resolved_uris),
        "unresolved_count": len(tracks) - len(resolved_uris),
        "uris": resolved_uris,
        "prompt": prompt.strip(),
        "refinement": refinement.strip(),
    }


async def fetch_playlist_tracks(token: str, playlist_id: str) -> list[dict[str, str]]:
    """Best-effort read of a Spotify playlist's current tracks for refinement."""
    if not token or not playlist_id:
        return []
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{SPOTIFY_API_BASE}/playlists/{playlist_id}/items",
                headers={"Authorization": f"Bearer {token}"},
                params={
                    "limit": 100,
                    "fields": "items(item(name,artists(name),uri))",
                },
            )
        if resp.status_code != 200:
            return []
        items = (resp.json() or {}).get("items") or []
    except httpx.HTTPError, ValueError:
        return []
    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        track = item.get("item") or item.get("track")
        if not isinstance(track, Mapping):
            continue
        artists = track.get("artists") or []
        artist = (
            artists[0].get("name")
            if artists and isinstance(artists[0], Mapping)
            else ""
        )
        if track.get("name"):
            out.append(
                {
                    "name": str(track.get("name")),
                    "artist": str(artist or ""),
                    "uri": str(track.get("uri") or ""),
                }
            )
    return out


def _track_key(row: Mapping[str, Any]) -> str:
    uri = str(row.get("uri") or "").strip().lower()
    if uri:
        return uri
    name = str(row.get("name") or row.get("track") or "").strip().lower()
    artist = str(row.get("artist") or "").strip().lower()
    return f"{name}::{artist}"


def compute_playlist_diff(
    current_tracks: Sequence[Mapping[str, Any]],
    proposed_tracks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Preview-first diff between a playlist's current and proposed tracks (P2.4)."""
    current_rows = [dict(t) for t in current_tracks if isinstance(t, Mapping)]
    proposed_rows = [dict(t) for t in proposed_tracks if isinstance(t, Mapping)]
    current_keys = {_track_key(t) for t in current_rows}
    proposed_keys = {_track_key(t) for t in proposed_rows}
    adds = [t for t in proposed_rows if _track_key(t) not in current_keys]
    removes = [t for t in current_rows if _track_key(t) not in proposed_keys]
    kept = [t for t in proposed_rows if _track_key(t) in current_keys]
    for row in adds:
        row.setdefault("change", "add")
        row.setdefault("accepted", True)
    for row in removes:
        row.setdefault("change", "remove")
        row.setdefault("accepted", True)
    return {
        "adds": adds,
        "removes": removes,
        "kept": kept,
        "add_count": len(adds),
        "remove_count": len(removes),
        "keep_count": len(kept),
        "current_count": len(current_rows),
        "proposed_count": len(proposed_rows),
    }


async def generate_prompt_examples(llm: Any, db: AsyncSession) -> list[str]:
    """LLM-generated prompt-idea chips grounded in the owner's context."""
    context = await _candidate_catalogue(db)
    system = (
        "You suggest playlist prompts for a personal Spotify app. Return ONLY a JSON "
        "array of 6 short, specific, inspiring prompt strings (max 90 chars each), "
        "grounded in the owner's artists/history when available. Vary the angles: "
        "mood, sequence constraint, rediscovery, discovery, era, energy."
    )
    user = (
        "TOP ARTISTS: " + (", ".join(context["artists"][:12]) or "(none)") + "\n"
        "RECENT MEMORIES:\n" + ("\n".join(context["memories"][:4]) or "(none)")
    )
    try:
        raw = await llm.invoke(
            system, [{"role": "user", "content": user}], max_tokens=512
        )
        parsed = _extract_json_list(raw)
        if parsed:
            return [str(x)[:120] for x in parsed[:6]]
    except Exception as exc:  # noqa: BLE001 — examples must never fail the panel
        logger.warning("Prompt playlist example LLM call failed: %s", exc)
    artists = context["artists"][:2]
    dynamic = (
        f"Build a 20-track arc around {artists[0]} and {artists[1]}, slow to fast"
        if len(artists) >= 2
        else _EXAMPLES_FALLBACK[0]
    )
    return [dynamic, *_EXAMPLES_FALLBACK[1:]]


def _extract_json_list(raw: str) -> list[str] | None:
    value = (raw or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    try:
        parsed = json.loads(value)
    except ValueError:
        start, end = value.find("["), value.rfind("]")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(value[start : end + 1])
        except ValueError:
            return None
    if not isinstance(parsed, list):
        return None
    return [str(item) for item in parsed if isinstance(item, (str, int, float))][:6]
