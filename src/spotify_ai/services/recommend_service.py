"""Taste-ranked recommendations, their explanations and the feedback loop.

``TasteEngine.rank_candidates`` answers "what sits closest to this listener";
this module answers the two questions that make that answer usable:

* **why this track** — an explanation composed from the measured signals
  (acoustic closeness per feature, artist affinity, genre affinity, explicit
  feedback) rather than from an LLM's imagination, so every claim is checkable;
* **what your feedback did** — the ranking itself applies explicit signals, so a
  dislike demotes that artist on the *next* request instead of waiting for the
  nightly profile recompute.

The optional LLM narration only ever phrases the numbers computed here.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from spotify_ai.services.taste_engine import TasteEngine

logger = logging.getLogger(__name__)

# Features a listener recognises by name, in explanation priority order.
EXPLAINABLE_FEATURES: tuple[str, ...] = (
    "energy",
    "valence",
    "tempo",
    "danceability",
    "acousticness",
    "instrumentalness",
)

# Affinity above which naming the artist / genre in the explanation is honest.
STRONG_AFFINITY = 0.5


def _pct(value: float) -> str:
    """Render a 0..1 match as a percentage string."""
    return f"{round(value * 100)}%"


def matched_features(
    row: dict[str, Any], profile: dict[str, Any], limit: int = 3
) -> list[dict[str, Any]]:
    """Return the profile features this track lands closest to.

    Args:
        row: Raw feature columns for one candidate track.
        profile: Stored taste profile.
        limit: How many features to keep (closest first).

    Returns:
        ``[{"feature", "target", "track", "match"}]`` sorted by match strength.
    """
    prefs = profile.get("feature_prefs") or {}
    out: list[dict[str, Any]] = []
    for feature in EXPLAINABLE_FEATURES:
        target = (prefs.get(feature) or {}).get("normalised")
        if target is None or row.get(feature) is None:
            continue
        current = TasteEngine._normalise_feature(feature, row[feature])
        if current is None:
            continue
        target_f = float(target)
        out.append(
            {
                "feature": feature,
                "target": round(target_f, 3),
                "track": round(current, 3),
                "match": round(max(0.0, 1.0 - abs(target_f - current)), 3),
            }
        )
    out.sort(key=lambda item: item["match"], reverse=True)
    return out[:limit]


def mood_of(energy: Optional[float], valence: Optional[float]) -> Optional[str]:
    """Name the valence/energy quadrant a track falls in (same cut as the mix)."""
    if energy is None or valence is None:
        return None
    if valence >= 0.5 and energy >= 0.5:
        return "happy"
    if valence >= 0.5:
        return "calm"
    if energy >= 0.5:
        return "intense"
    return "melancholy"


def explain_candidate(
    candidate: dict[str, Any],
    profile: dict[str, Any],
    *,
    plays: int = 0,
    features: Optional[dict[str, Any]] = None,
    exclude_recent_days: int = 30,
) -> dict[str, Any]:
    """Compose the human explanation for one ranked candidate.

    The sentence leads with the strongest *claimed* signal so the reason chips
    and the prose agree: explicit feedback, then artist affinity, then genre
    affinity, then the measured acoustic match.  Every number quoted comes from
    the stored profile or the track's own feature row.
    """
    features = features or {}
    artist = candidate.get("artist") or "this artist"
    matched = matched_features(features, profile)
    genres = candidate.get("genre_hits") or []
    explicit = float(candidate.get("explicit_signal") or 0.0)
    artist_bonus = float(candidate.get("artist_affinity") or 0.0)
    genre_bonus = float(candidate.get("genre_affinity") or 0.0)
    mood = mood_of(features.get("energy"), features.get("valence"))
    dominant = (profile.get("mood_mix") or {}).get("dominant")
    dominant_share = (profile.get("mood_mix") or {}).get(dominant) if dominant else None
    match_by_feature = {item["feature"]: item for item in matched}
    familiar_lane = candidate.get("lane") == "familiar"

    if explicit > 0.3:
        why = f"You rated {artist} up, and this track keeps the sound you rated up"
    elif familiar_lane and plays:
        why = (
            f"You have played it {plays:,} times — a name you keep coming back to, "
            f"and you have not touched it in {exclude_recent_days} days"
        )
    elif artist_bonus > STRONG_AFFINITY and plays:
        why = (
            f"{artist} is one of your most-played names ({plays:,} plays in your "
            f"history) and this track stays in that lane"
        )
    elif genre_bonus > STRONG_AFFINITY and genres:
        why = (
            f"It lands on {' and '.join(genres[:2])} — genres that already carry "
            f"the most weight in your listening"
        )
    elif mood and mood == dominant and dominant_share:
        why = (
            f"It sits in the {mood} quadrant that {_pct(dominant_share)} of your "
            f"weighted listening lives in"
        )
    elif matched:
        lead = matched[0]
        value = features.get(lead["feature"])
        pretty = lead["feature"].replace("_", " ")
        if isinstance(value, int | float) and not isinstance(value, bool):
            why = (
                f"Its {pretty} ({float(value):.2f}) is {_pct(lead['match'])} of the way "
                f"to your profile average"
            )
        else:
            why = f"Its {pretty} tracks your profile average"
    else:
        why = "It is among the closest acoustic matches to your profile right now"

    if mood and mood != dominant and dominant_share:
        why += f"; it shifts you from your usual {dominant} into {mood}"
    if plays == 0:
        why += "; you have never played it, so it is new ground rather than a repeat"
    elif plays == 1:
        why += "; you played it once and never came back, so it is a second look"

    return {
        "why": why,
        "matched": matched,
        "plays": plays,
        "fresh": plays == 0,
        "mood": mood,
        "mood_preference": dominant,
        "mood_preference_share": dominant_share,
        "signals": {
            "acoustic_match": candidate.get("acoustic_match"),
            "artist_affinity": candidate.get("artist_affinity"),
            "genre_affinity": candidate.get("genre_affinity"),
            "explicit_feedback": candidate.get("explicit_signal"),
            "vector_similarity": candidate.get("similarity"),
            "feature_match": {
                key: value["match"] for key, value in match_by_feature.items()
            },
        },
    }


class RecommendService:
    """Taste-ranked picks plus the state of the feedback loop."""

    #: How many picks one artist may take before the list starts to feel looping.
    MAX_PER_ARTIST = 2

    @classmethod
    def _dedupe(
        cls, candidates: list[dict[str, Any]], per_artist_cap: int = MAX_PER_ARTIST
    ) -> list[dict[str, Any]]:
        """Keep one row per (artist, title) and cap how many one artist takes.

        The same recording lives in several library rows (album, single,
        compilation), and a list that repeats one name three times reads as a
        bug even when each row is a different release.  Input is already sorted
        by score, so the first row seen for a key is the best one.
        """
        chosen: list[dict[str, Any]] = []
        seen_titles: set[tuple[str, str]] = set()
        per_artist: dict[Any, int] = {}
        for candidate in candidates:
            key = (
                (candidate.get("artist") or "").casefold(),
                (candidate.get("track") or "").casefold(),
            )
            if key in seen_titles:
                continue
            artist_key = candidate.get("artist_id")
            if per_artist.get(artist_key, 0) >= per_artist_cap:
                continue
            seen_titles.add(key)
            per_artist[artist_key] = per_artist.get(artist_key, 0) + 1
            chosen.append(candidate)
        return chosen

    @classmethod
    def _merge_lanes(
        cls,
        fresh: list[dict[str, Any]],
        familiar: list[dict[str, Any]],
        *,
        limit: int,
        familiar_target: int,
    ) -> list[dict[str, Any]]:
        """Blend the two lanes into one list, reserving room for familiarity.

        Familiar picks are taken first so the reserved slots cannot be filled by
        the (longer, higher-pool) fresh lane; the remainder is fresh matches, and
        a second pass tops the list up from whichever lane has anything left.
        """
        chosen: list[dict[str, Any]] = []
        seen: set[int] = set()
        per_artist: dict[Any, int] = {}

        def take(item: dict[str, Any]) -> bool:
            if len(chosen) >= limit or item["track_id"] in seen:
                return False
            artist_key = item.get("artist_id")
            if per_artist.get(artist_key, 0) >= cls.MAX_PER_ARTIST:
                return False
            seen.add(item["track_id"])
            per_artist[artist_key] = per_artist.get(artist_key, 0) + 1
            chosen.append(item)
            return True

        for item in familiar[:familiar_target]:
            take(item)
        for item in fresh:
            take(item)
        for item in familiar[familiar_target:]:
            take(item)
        chosen.sort(key=lambda item: item["affinity_score"], reverse=True)
        return chosen

    @classmethod
    def _play_evidence(
        cls, db: Session, track_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        """Return per-track play counts and raw features for the given ids.

        ``track_features`` holds one row per track, so the aggregate columns are
        single-valued and the play count does not multiply them.
        """
        if not track_ids:
            return {}
        rows = (
            db.execute(
                text(
                    """
                    SELECT t.id AS track_id,
                           COUNT(lh.id) AS plays,
                           MAX(lh.ts) AS last_played,
                           MAX(tf.energy) AS energy,
                           MAX(tf.valence) AS valence,
                           MAX(tf.tempo) AS tempo,
                           MAX(tf.danceability) AS danceability,
                           MAX(tf.acousticness) AS acousticness,
                           MAX(tf.instrumentalness) AS instrumentalness
                    FROM tracks t
                    LEFT JOIN listening_history lh ON lh.track_id = t.id
                    LEFT JOIN track_features tf ON tf.track_id = t.id
                    WHERE t.id = ANY(:ids)
                    GROUP BY t.id
                    """
                ),
                {"ids": track_ids},
            )
            .mappings()
            .all()
        )
        evidence: dict[int, dict[str, Any]] = {}
        for row in rows:
            evidence[int(row["track_id"])] = {
                "plays": int(row["plays"] or 0),
                "last_played": row["last_played"].isoformat()
                if row["last_played"]
                else None,
                "features": {
                    key: row[key]
                    for key in (
                        "energy",
                        "valence",
                        "tempo",
                        "danceability",
                        "acousticness",
                        "instrumentalness",
                    )
                },
            }
        return evidence

    @classmethod
    def loop_state(cls, db: Session) -> dict[str, Any]:
        """Summarise how feedback currently bends the ranking."""
        disliked_tracks, artist_scores = TasteEngine._feedback_partiality(db)
        return {
            "artists_rated": len(artist_scores),
            "artists_demoted": sorted(
                artist_id for artist_id, value in artist_scores.items() if value < 0
            )[:10],
            "artists_boosted": sum(1 for value in artist_scores.values() if value > 0),
            "tracks_excluded": len(disliked_tracks),
            "tracks_excluded_ids": sorted(disliked_tracks)[:20],
        }

    @classmethod
    def for_you(
        cls,
        db: Session,
        *,
        limit: int = 12,
        exclude_recent_days: int = 30,
        user_id: str = "default",
        familiar_share: float = 0.25,
    ) -> dict[str, Any]:
        """Return taste-ranked picks with explanations and loop state.

        The list mixes two lanes: *new ground* (tracks the vector shortlist says
        fit the profile and that have barely or never been played) and *familiar*
        (re-listens from the listener's own top artists, untouched for at least
        *exclude_recent_days*).  Only fresh matches would read as a machine
        guessing; only familiar ones would read as a repeat button.

        Args:
            db: Sync session (the ranker is synchronous).
            limit: How many picks to return.
            exclude_recent_days: Tracks played inside this window are skipped.
            user_id: Profile owner.
            familiar_share: Fraction of the list reserved for familiar re-listens.

        Returns:
            A payload with ``items`` (each carrying ``explanation``), the profile
            headline numbers and ``loop`` — the feedback state that shaped it.
        """
        profile = TasteEngine.latest_profile(db, user_id=user_id)
        if profile is None:
            return {
                "status": "no_profile",
                "generated_at": datetime.now(UTC).isoformat(),
                "items": [],
                "loop": cls.loop_state(db),
                "detail": "No taste profile yet — recompute to build one.",
            }

        candidates = TasteEngine.rank_candidates(
            db,
            profile,
            limit=max(limit * 4, 40),
            exclude_recent_days=exclude_recent_days,
        )
        fresh = cls._dedupe(candidates)
        familiar_target = (
            max(1, round(limit * familiar_share)) if familiar_share > 0 else 0
        )
        familiar = (
            cls._dedupe(
                TasteEngine.familiar_candidates(
                    db,
                    profile,
                    limit=max(familiar_target * 3, 12),
                    exclude_recent_days=exclude_recent_days,
                )
            )
            if familiar_target
            else []
        )
        candidates = cls._merge_lanes(
            fresh, familiar, limit=limit, familiar_target=familiar_target
        )
        evidence = cls._play_evidence(db, [c["track_id"] for c in candidates])

        items: list[dict[str, Any]] = []
        for candidate in candidates:
            record = evidence.get(candidate["track_id"], {})
            plays = int(record.get("plays") or candidate.get("plays") or 0)
            features = record.get("features") or {}
            if not any(value is not None for value in features.values()):
                features = cls._raw_features(db, candidate["track_id"])
            item = dict(candidate)
            item["artist"] = candidate.get("artist") or "Unknown artist"
            item["plays"] = plays
            item["last_played"] = record.get("last_played")
            item["explanation"] = explain_candidate(
                candidate,
                profile,
                plays=plays,
                features=features,
                exclude_recent_days=exclude_recent_days,
            )
            items.append(item)

        lanes = {"new_ground": 0, "familiar": 0}
        for item in items:
            lanes[item.get("lane", "new_ground")] = (
                lanes.get(item.get("lane", "new_ground"), 0) + 1
            )
        return {
            "status": "ok",
            "generated_at": datetime.now(UTC).isoformat(),
            "profile_version": profile.get("version"),
            "confidence": profile.get("confidence"),
            "lookback_days": profile.get("lookback_days"),
            "narrative": profile.get("narrative"),
            "exclude_recent_days": exclude_recent_days,
            "lanes": lanes,
            "items": items,
            "loop": cls.loop_state(db),
        }

    @classmethod
    def _raw_features(cls, db: Session, track_id: int) -> dict[str, Any]:
        """Fallback feature lookup for one track (used when the join returns NULLs)."""
        row = (
            db.execute(
                text(
                    """
                    SELECT energy, valence, tempo, danceability, acousticness,
                           instrumentalness
                    FROM track_features
                    WHERE track_id = :track_id
                    """
                ),
                {"track_id": track_id},
            )
            .mappings()
            .first()
        )
        return dict(row) if row else {}

    @classmethod
    def narrate(
        cls, payload: dict[str, Any], client: Optional[Any] = None
    ) -> Optional[str]:
        """Phrase the computed picks in one sentence, on the background rail.

        Returns ``None`` (never raising) when the LLM is unavailable — the picks
        themselves are deterministic, so narration is a nicety, not a dependency.
        """
        items = payload.get("items") or []
        if not items:
            return None
        try:
            if client is None:
                from spotify_ai.ai.client import build_background_client

                client = build_background_client()
            listing = "; ".join(
                f"{item['track']} by {item['artist']} "
                f"(score {item['affinity_score']}, {item['explanation']['why']})"
                for item in items[:8]
            )
            prompt = (
                "You are writing one short paragraph (max 60 words) explaining why "
                "these tracks were picked for this listener. Use only the facts "
                "given; do not invent artists, genres or numbers.\n\n"
                f"Profile: {payload.get('narrative')}\n\nPicks: {listing}"
            )
            result = client.invoke(
                [{"role": "user", "content": prompt}], max_tokens=220
            )
            text_out = result.get("text") if isinstance(result, dict) else str(result)
            return (text_out or "").strip() or None
        except Exception as exc:  # pragma: no cover - narration is best-effort
            logger.warning("Recommendation narration unavailable: %s", exc)
            return None

    @classmethod
    async def feedback_effect(
        cls, db: AsyncSession, *, track_uri: str, signal: str
    ) -> dict[str, Any]:
        """Report what one stored signal does to the next ranking.

        Reads the artist's aggregate explicit score after the signal landed, so
        the UI can tell the listener whether the artist was boosted, demoted or
        untouched — closing the loop visibly instead of silently.
        """
        row = (
            (
                await db.execute(
                    text(
                        """
                    SELECT ar.id AS artist_id, ar.name AS artist_name,
                           COALESCE(SUM(af.weight), 0) AS score,
                           COUNT(af.id) AS signals
                    FROM tracks t
                    JOIN artists ar ON ar.id = t.artist_id
                    LEFT JOIN app_feedback af
                           ON af.artist_id = ar.id
                          AND af.created_at >= NOW() - INTERVAL '365 days'
                    WHERE t.spotify_uri = :uri
                    GROUP BY ar.id, ar.name
                    """
                    ),
                    {"uri": track_uri},
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return {"applied": False, "detail": "track not in the local library"}

        score = float(row["score"] or 0.0)
        effect = "boosted" if score > 0 else "demoted" if score < 0 else "neutral"
        negative = signal in {"dislike", "skip", "remove", "unsave"}
        if negative:
            detail = (
                f"Recorded as a {signal}: that track stays out of your picks. "
                f"{row['artist_name']} still nets {score:+.1f} across "
                f"{int(row['signals'] or 0)} signal(s), so its other tracks are {effect}."
            )
        else:
            detail = (
                f"{row['artist_name']} now nets {score:+.1f} explicit weight across "
                f"{int(row['signals'] or 0)} signal(s), so its tracks are {effect} "
                f"in the next ranking."
            )
        return {
            "applied": True,
            "artist": row["artist_name"],
            "artist_id": int(row["artist_id"]),
            "artist_score": round(score, 3),
            "signals": int(row["signals"] or 0),
            "effect": effect,
            "signal": signal,
            "detail": detail,
        }
