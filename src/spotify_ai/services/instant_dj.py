"""Instant Mood / Radio DJ & Swap Track selector (Roadmap v7 P1.2 & P1.3).

Resolves tracks directly from the owner's local listening library and audio
features matching natural-language mood, energy, valence, or artist cues, and
provides fresh un-picked replacement candidates for 1-tap Swap on playlist
diff cards.  Zero external Spotify calls during candidate selection.
"""

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_MOOD_BANDS: dict[str, dict[str, tuple[float | None, float | None]]] = {
    "chill": {"energy": (0.0, 0.55), "valence": (0.25, 0.85)},
    "calm": {"energy": (0.0, 0.5), "valence": (0.35, 1.0)},
    "late": {"energy": (0.0, 0.58), "valence": (0.0, 0.65)},
    "night": {"energy": (0.0, 0.58), "valence": (0.0, 0.65)},
    "melanchol": {"energy": (0.0, 0.6), "valence": (0.0, 0.45)},
    "sad": {"energy": (0.0, 0.55), "valence": (0.0, 0.42)},
    "focus": {"energy": (0.15, 0.65), "valence": (0.2, 0.75)},
    "upbeat": {"energy": (0.62, 1.0), "valence": (0.55, 1.0)},
    "happy": {"energy": (0.55, 1.0), "valence": (0.6, 1.0)},
    "gym": {"energy": (0.7, 1.0), "valence": (None, None)},
    "workout": {"energy": (0.7, 1.0), "valence": (None, None)},
    "hype": {"energy": (0.72, 1.0), "valence": (None, None)},
    "intense": {"energy": (0.68, 1.0), "valence": (0.0, 0.55)},
}


def mood_feature_bounds(
    prompt: str = "", mood: str = ""
) -> tuple[float | None, float | None, float | None, float | None]:
    """Infer `(min_energy, max_energy, min_valence, max_valence)` from text."""
    haystack = f"{mood} {prompt}".lower()
    for token, band in _MOOD_BANDS.items():
        if token in haystack:
            e_min, e_max = band["energy"]
            v_min, v_max = band["valence"]
            return e_min, e_max, v_min, v_max
    return None, None, None, None


def pick_preferred_device_id(
    devices: list[Any], *, explicit_device_id: str | None = None
) -> str | None:
    """Select the best Spotify Connect device id for automatic playback wakeup."""
    if explicit_device_id:
        return explicit_device_id
    unrestricted = [
        d
        for d in devices
        if getattr(d, "id", None) and not getattr(d, "is_restricted", False)
    ]
    if not unrestricted:
        return None
    for device in unrestricted:
        if getattr(device, "is_active", False):
            return str(device.id)
    for device in unrestricted:
        if "hermes" in (getattr(device, "name", "") or "").lower():
            return str(device.id)
    return str(unrestricted[0].id)


async def select_dj_tracks(
    db: AsyncSession,
    *,
    prompt: str = "",
    mood: str = "",
    artist: str = "",
    limit: int = 6,
    exclude_uris: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Select matching tracks from the owner's library for Instant DJ or Swap."""
    bounded = max(1, min(int(limit), 25))
    excluded = {
        u.strip() for u in (exclude_uris or []) if isinstance(u, str) and u.strip()
    }
    e_min, e_max, v_min, v_max = mood_feature_bounds(prompt=prompt, mood=mood)
    artist_term = (artist or "").strip()

    clauses = ["t.spotify_uri IS NOT NULL", "t.spotify_uri LIKE 'spotify:track:%'"]
    params: dict[str, Any] = {"limit": bounded + len(excluded) + 10}
    if artist_term:
        clauses.append("LOWER(a.name) LIKE :artist_like")
        params["artist_like"] = f"%{artist_term.lower()}%"
    if e_min is not None:
        clauses.append("tf.energy >= :e_min")
        params["e_min"] = e_min
    if e_max is not None:
        clauses.append("tf.energy <= :e_max")
        params["e_max"] = e_max
    if v_min is not None:
        clauses.append("tf.valence >= :v_min")
        params["v_min"] = v_min
    if v_max is not None:
        clauses.append("tf.valence <= :v_max")
        params["v_max"] = v_max

    def _build_sql(where_parts: list[str]) -> str:
        where_sql = " AND ".join(where_parts)
        return (
            "SELECT t.spotify_uri AS uri, t.name AS name, a.name AS artist, "
            "COUNT(lh.id) AS plays, tf.energy AS energy, tf.valence AS valence "
            "FROM tracks t "
            "JOIN artists a ON a.id = t.artist_id "
            "LEFT JOIN track_features tf ON tf.track_id = t.id "
            "LEFT JOIN listening_history lh ON lh.track_id = t.id "
            f"WHERE {where_sql} "
            "GROUP BY t.id, t.spotify_uri, t.name, a.name, tf.energy, tf.valence "
            "ORDER BY COUNT(lh.id) DESC, t.id DESC "
            "LIMIT :limit"
        )

    rows: list[Any] = []
    try:
        rows = (await db.execute(text(_build_sql(clauses)), params)).mappings().all()
        if not rows and len(clauses) > 2:
            # Relax feature/artist filters to top library favorites so DJ never dead-ends
            base_clauses = [
                "t.spotify_uri IS NOT NULL",
                "t.spotify_uri LIKE 'spotify:track:%'",
            ]
            rows = (
                (
                    await db.execute(
                        text(_build_sql(base_clauses)), {"limit": params["limit"]}
                    )
                )
                .mappings()
                .all()
            )
    except SQLAlchemyError as exc:
        logger.warning("select_dj_tracks query failed: %s", exc)
        return []

    picks: list[dict[str, Any]] = []
    seen: set[str] = set(excluded)
    for r in rows:
        uri = str(r.get("uri") or "").strip()
        if not uri or uri in seen:
            continue
        seen.add(uri)
        picks.append(
            {
                "uri": uri,
                "spotify_id": uri.split(":")[-1],
                "name": str(r.get("name") or "Track"),
                "artist": str(r.get("artist") or ""),
                "plays": int(r.get("plays") or 0),
                "energy": float(r["energy"]) if r.get("energy") is not None else None,
                "valence": float(r["valence"])
                if r.get("valence") is not None
                else None,
            }
        )
        if len(picks) >= bounded:
            break
    return picks
