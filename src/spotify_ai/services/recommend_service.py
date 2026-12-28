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

The two v2 controls (**E-8**) live here too, because both are ranking decisions
rather than UI sugar:

* *novelty* and *diversity* are resolved by :meth:`RecommendService.control_plan`
  into the numbers the lane merge actually reads — the profile's stored
  ``novelty_preference`` supplies the novelty default, which is what finally puts
  that unused field to work;
* *"don't show me again"* is a durable ``app_feedback`` signal plus a
  process-local session ledger, so a dismissed track leaves the list in front of
  the listener and every list ranked afterwards.
"""

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from spotify_ai.db.models import AppFeedback
from spotify_ai.services.feedback_service import DISMISS_SIGNAL, SIGNAL_WEIGHTS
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

#: Novelty used when neither the request nor the profile supplies one.
DEFAULT_NOVELTY = 0.25
#: Diversity used when the request does not carry a control (2 tracks per artist).
DEFAULT_DIVERSITY = 0.5
#: One artist's most-picked track count at either end of the diversity control.
MAX_PER_ARTIST_CAP = 3
MIN_PER_ARTIST_CAP = 1

#: Supported listening time horizons for dynamic recommendations.
WINDOW_DAYS: dict[str, Optional[int]] = {
    "today": 1,
    "week": 7,
    "month": 30,
    "year": 365,
    "all": None,
    "recent": 30,
}

#: Target audio/play envelopes for mood/vibe presets so changing a preset
#: measurably reshapes the ranked list instead of returning identical tracks.
MOOD_PROFILES: dict[str, dict[str, Any]] = {
    "late-night": {
        "label": "Late-Night Focus",
        "targets": {"energy": 0.35, "valence": 0.35, "acousticness": 0.45},
        "max_tempo": 118.0,
        "keywords": (
            "night",
            "ambient",
            "lo-fi",
            "chill",
            "dream",
            "synth",
            "downtempo",
        ),
    },
    "high-energy": {
        "label": "High-Energy Run",
        "targets": {"energy": 0.85, "danceability": 0.72, "valence": 0.65},
        "min_tempo": 118.0,
        "keywords": (
            "dance",
            "house",
            "hip hop",
            "trap",
            "rock",
            "electronic",
            "edm",
            "pop",
        ),
    },
    "focus": {
        "label": "Deep Focus",
        "targets": {"energy": 0.45, "instrumentalness": 0.55, "acousticness": 0.40},
        "max_tempo": 122.0,
        "keywords": (
            "instrumental",
            "ambient",
            "classical",
            "soundtrack",
            "piano",
            "lo-fi",
        ),
    },
    "chill": {
        "label": "Chill & Acoustic",
        "targets": {"energy": 0.38, "acousticness": 0.65, "valence": 0.52},
        "max_tempo": 115.0,
        "keywords": ("acoustic", "indie", "folk", "singer-songwriter", "chill", "soul"),
    },
    "melancholy": {
        "label": "Melancholy",
        "targets": {"valence": 0.25, "energy": 0.40, "acousticness": 0.50},
        "keywords": ("sad", "emo", "indie", "alternative", "ballad", "ambient"),
    },
    "upbeat": {
        "label": "Upbeat & Bright",
        "targets": {"valence": 0.80, "energy": 0.72, "danceability": 0.75},
        "min_tempo": 105.0,
        "keywords": ("pop", "funk", "disco", "dance", "indie pop", "soul"),
    },
    "deep-cuts": {
        "label": "Deep Cuts Only",
        "targets": {},
        "prefer_unplayed": True,
        "keywords": (),
    },
}

#: Where a quoted explanation number comes from.  ``explain_candidate`` tags
#: every claim with one of these keys, and the tests refuse a claim whose source
#: is not in the vocabulary — a number without a named source is a vibe.
EXPLANATION_SOURCES: dict[str, str] = {
    "taste_profiles.feature_prefs": "your profile's stored feature averages",
    "taste_profiles.artist_affinity": "your profile's stored artist affinity",
    "taste_profiles.genre_affinity": "your profile's stored genre affinity",
    "taste_profiles.mood_mix": "your profile's stored mood mix",
    "listening_history": "your own play history",
    "app_feedback": "your explicit like / dislike signals",
    "track_features": "the track's own audio-feature row",
    "hindsight_memory": "your stored Hindsight memories",
    "recent_listening": "your recent listening window",
}

#: Track ids hidden inside one live session: ``{session_id: {track_id, ...}}``.
#: The durable half of "don't show me again" is the ``app_feedback`` row; this
#: ledger is what makes the *same* list drop the track before the next query has
#: re-read the database, and it is deliberately process-local.
_SESSION_DISMISSALS: dict[str, set[int]] = {}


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
    the stored profile or the track's own feature row, and the same claims are
    returned as structured ``evidence`` — each entry naming where its number came
    from (:data:`EXPLANATION_SOURCES`) — so a caller can render or check the
    reason without parsing prose.

    The worst case matters more than the best: when no affinity, mood or named
    feature separates the track, the sentence still quotes the measured number
    that ranked it rather than asserting it "feels close".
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
    similarity = candidate.get("similarity")
    acoustic_match = candidate.get("acoustic_match")

    if explicit > 0.3:
        why = (
            f"You rated {artist} up (explicit score {explicit:+.2f}), and this "
            f"track keeps the sound you rated up"
        )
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
            f"It lands on {' and '.join(genres[:2])} (genre affinity "
            f"{genre_bonus:.2f}) — genres that already carry the most weight in "
            f"your listening"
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
            why = (
                f"Its {pretty} tracks your profile average ({_pct(lead['match'])} "
                f"match)"
            )
    else:
        if isinstance(acoustic_match, int | float) and not isinstance(
            acoustic_match, bool
        ):
            why = (
                f"No single named signal stands out, so it is ranked on the "
                f"measured acoustic distance alone — {float(acoustic_match):.2f} "
                f"weighted feature closeness"
            )
        elif isinstance(similarity, int | float) and not isinstance(similarity, bool):
            why = (
                f"Its stored feature vector is {float(similarity):.2f} "
                f"cosine-similar to your profile vector"
            )
        else:
            why = (
                "No named signal separates it yet: it is ranked on score order "
                f"alone ({plays} play(s) on record, no feature match, affinity "
                "or mood)"
            )

    evidence: list[dict[str, Any]] = []
    if matched:
        lead = matched[0]
        evidence.append(
            {
                "claim": f"{lead['feature'].replace('_', ' ')} match",
                "value": lead["match"],
                "source": "taste_profiles.feature_prefs",
            }
        )
    if artist_bonus:
        evidence.append(
            {
                "claim": f"artist affinity for {artist}",
                "value": round(artist_bonus, 3),
                "source": "taste_profiles.artist_affinity",
            }
        )
    if genre_bonus and genres:
        evidence.append(
            {
                "claim": f"genre affinity for {genres[0]}",
                "value": round(genre_bonus, 3),
                "source": "taste_profiles.genre_affinity",
            }
        )
    if explicit:
        evidence.append(
            {
                "claim": "explicit feedback score",
                "value": round(explicit, 3),
                "source": "app_feedback",
            }
        )
    evidence.append(
        {
            "claim": "plays in your history",
            "value": plays,
            "source": "listening_history",
        }
    )
    if isinstance(similarity, int | float) and not isinstance(similarity, bool):
        evidence.append(
            {
                "claim": "cosine similarity to your profile vector",
                "value": round(float(similarity), 3),
                "source": "track_features",
            }
        )
    if isinstance(acoustic_match, int | float) and not isinstance(acoustic_match, bool):
        evidence.append(
            {
                "claim": "spread-weighted acoustic match",
                "value": round(float(acoustic_match), 3),
                "source": "taste_profiles.feature_prefs",
            }
        )
    if mood and dominant_share:
        evidence.append(
            {
                "claim": f"{dominant} quadrant share of weighted listening",
                "value": round(float(dominant_share), 3),
                "source": "taste_profiles.mood_mix",
            }
        )

    if mood and mood != dominant and dominant_share:
        why += f"; it shifts you from your usual {dominant} into {mood}"
    if plays == 0:
        why += "; you have never played it, so it is new ground rather than a repeat"
    elif plays == 1:
        why += "; you played it once and never came back, so it is a second look"

    return {
        "why": why,
        "evidence": evidence,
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
    def control_plan(
        cls,
        *,
        limit: int,
        novelty: Optional[float] = None,
        diversity: Optional[float] = None,
        profile: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Resolve the two v2 knobs into the numbers the ranking actually reads.

        ``novelty`` runs 0 (stay inside what the listener's own library and
        profile already like) to 1 (all new ground); ``diversity`` runs 0 (score
        order, up to :data:`MAX_PER_ARTIST_CAP` tracks from one artist) to 1 (one
        track per artist, :data:`MIN_PER_ARTIST_CAP`).  The result is a data
        structure rather than a branch inside the merge so the same plan can be
        reported in the payload, asserted in a test and reproduced by hand.

        A caller that passes neither knob gets the profile's stored
        ``novelty_preference`` — the field the roadmap calls out as existing and
        unused — falling back to :data:`DEFAULT_NOVELTY` when the profile has
        none, and :data:`DEFAULT_DIVERSITY` (the pre-E-8 two-per-artist behaviour)
        for diversity.
        """
        profile = profile or {}
        stored_novelty = profile.get("novelty_preference")
        if novelty is not None:
            requested_novelty = float(novelty)
            novelty_source = "request"
        elif stored_novelty is not None:
            requested_novelty = float(stored_novelty)
            novelty_source = "profile"
        else:
            requested_novelty = DEFAULT_NOVELTY
            novelty_source = "default"

        resolved_novelty = min(1.0, max(0.0, requested_novelty))
        resolved_diversity = min(
            1.0,
            max(0.0, float(diversity if diversity is not None else DEFAULT_DIVERSITY)),
        )
        span = MAX_PER_ARTIST_CAP - MIN_PER_ARTIST_CAP
        per_artist_cap = MIN_PER_ARTIST_CAP + int(
            round((1.0 - resolved_diversity) * span)
        )
        if resolved_novelty >= 1.0:
            familiar_target = 0
        else:
            familiar_target = min(limit, int(round(limit * (1.0 - resolved_novelty))))
        return {
            "novelty": round(resolved_novelty, 3),
            "diversity": round(resolved_diversity, 3),
            "novelty_source": novelty_source,
            "fresh_target": max(0, limit - familiar_target),
            "familiar_target": familiar_target,
            "familiar_share": round(familiar_target / limit, 3) if limit else 0.0,
            "per_artist_cap": per_artist_cap,
            "limit": limit,
        }

    @classmethod
    def _merge_lanes(
        cls,
        fresh: list[dict[str, Any]],
        familiar: list[dict[str, Any]],
        *,
        limit: int,
        familiar_target: int,
        per_artist_cap: int = MAX_PER_ARTIST,
        exclude_ids: Optional[set[int]] = None,
    ) -> list[dict[str, Any]]:
        """Blend the two lanes into one list, reserving room for familiarity.

        Familiar picks are taken first so the reserved slots cannot be filled by
        the (longer, higher-pool) fresh lane; the remainder is fresh matches, and
        a second pass tops the list up from whichever lane has anything left.

        *per_artist_cap* is the diversity control's resolved number — moving it
        changes which tracks survive the cap.  *exclude_ids* carries the live
        session's "don't show me again" ledger, so a dismissed track is skipped
        and the next candidate takes its slot instead of the list running short.
        """
        chosen: list[dict[str, Any]] = []
        seen: set[int] = set()
        hidden = exclude_ids or set()
        per_artist: dict[Any, int] = {}

        def take(item: dict[str, Any]) -> bool:
            if len(chosen) >= limit or item["track_id"] in seen:
                return False
            if item["track_id"] in hidden:
                return False
            artist_key = item.get("artist_id")
            if per_artist.get(artist_key, 0) >= per_artist_cap:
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
    def session_dismissals(cls, session_id: str) -> set[int]:
        """Track ids hidden inside *session_id* (the process-local half)."""
        return set(_SESSION_DISMISSALS.get(session_id, set()))

    @classmethod
    def reset_session_dismissals(cls, session_id: Optional[str] = None) -> None:
        """Forget process-local dismissals — test isolation, or a fresh session."""
        if session_id is None:
            _SESSION_DISMISSALS.clear()
        else:
            _SESSION_DISMISSALS.pop(session_id, None)

    @classmethod
    def dismiss(
        cls,
        db: Session,
        *,
        track_uri: Optional[str] = None,
        track_id: Optional[int] = None,
        session_id: str = "default",
        user_id: str = "default",
    ) -> dict[str, Any]:
        """ "Don't show me again" — in this session, and in every later one.

        Two halves, deliberately.  The ``app_feedback`` row makes the refusal
        durable: the taste engine reads :data:`DISMISS_SIGNAL` with no date
        window, so the track is out of the candidate pool for good rather than
        until the feedback window rolls over.  The process-local ledger is what
        removes it from the list the owner is looking at *right now*, before the
        next query has revisited the database.

        Returns:
            ``{"status", "track_id", "session_id", "signal", "persisted"}``;
            ``status`` is ``"unmatched"`` when the URI is not in the local
            library, in which case nothing is written and nothing is suppressed.
        """
        resolved_id = track_id
        artist_id: Optional[int] = None
        if resolved_id is None and track_uri:
            row = (
                db.execute(
                    text("SELECT id, artist_id FROM tracks WHERE spotify_uri = :uri"),
                    {"uri": track_uri},
                )
                .mappings()
                .first()
            )
            if row is not None:
                resolved_id = int(row["id"])
                artist_id = (
                    int(row["artist_id"]) if row["artist_id"] is not None else None
                )

        if resolved_id is None:
            return {
                "status": "unmatched",
                "track_uri": track_uri,
                "track_id": None,
                "session_id": session_id,
                "persisted": False,
                "detail": "track not in the local library — nothing to hide",
            }

        weight = SIGNAL_WEIGHTS[DISMISS_SIGNAL]
        db.add(
            AppFeedback(
                user_id=user_id,
                signal=DISMISS_SIGNAL,
                track_id=resolved_id,
                artist_id=artist_id,
                weight=weight,
                source="recommend",
                context={"session_id": session_id},
                note="don't show me again",
            )
        )
        db.commit()
        _SESSION_DISMISSALS.setdefault(session_id, set()).add(resolved_id)
        logger.info(
            "Track %s dismissed as %s (session=%s, weight=%.1f)",
            track_uri or resolved_id,
            DISMISS_SIGNAL,
            session_id,
            weight,
        )
        return {
            "status": "ok",
            "track_uri": track_uri,
            "track_id": resolved_id,
            "session_id": session_id,
            "signal": DISMISS_SIGNAL,
            "weight": weight,
            "persisted": True,
            "hidden_in_session": True,
            "detail": "Hidden from this session and left out of every later one.",
        }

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
    def _recent_window_context(cls, db: Session, window: str) -> dict[str, Any]:
        """Return top artists & genres for the requested listening horizon.

        Automatically widens ``today`` -> ``week`` -> ``month`` -> ``all`` if a
        narrow window has no plays yet, while reporting both ``window`` and
        ``effective_window`` honestly.
        """
        norm = (window or "recent").strip().lower()
        if norm not in WINDOW_DAYS:
            norm = "recent"
        fallback_order = {
            "today": ("today", "week", "month", "all"),
            "week": ("week", "month", "year", "all"),
            "month": ("month", "year", "all"),
            "recent": ("month", "year", "all"),
            "year": ("year", "all"),
            "all": ("all",),
        }[norm]

        now = datetime.now(UTC)
        for candidate_win in fallback_order:
            days = WINDOW_DAYS[candidate_win]
            since = now - timedelta(days=days) if days is not None else None
            where_clause = "WHERE lh.track_id IS NOT NULL" + (
                " AND lh.ts >= :since" if since is not None else ""
            )
            params: dict[str, Any] = {"lim": 30}
            if since is not None:
                params["since"] = since
            try:
                rows = (
                    db.execute(
                        text(
                            f"""
                            SELECT ar.id AS artist_id,
                                   ar.name AS artist_name,
                                   ar.genres AS genres,
                                   COUNT(lh.id) AS plays
                            FROM listening_history lh
                            JOIN tracks t ON t.id = lh.track_id
                            JOIN artists ar ON ar.id = t.artist_id
                            {where_clause}
                            GROUP BY ar.id, ar.name, ar.genres
                            ORDER BY plays DESC
                            LIMIT :lim
                            """
                        ),
                        params,
                    )
                    .mappings()
                    .all()
                )
            except Exception:  # noqa: BLE001
                return {
                    "window": norm,
                    "effective_window": norm,
                    "artist_weights": {},
                    "genre_weights": {},
                    "top_artists": [],
                    "top_genres": [],
                    "total_plays": 0,
                }
            if not rows:
                continue
            max_plays = max(int(r.get("plays") or 1) for r in rows) or 1
            artist_weights: dict[int, float] = {}
            genre_counts: dict[str, int] = {}
            top_artists: list[dict[str, Any]] = []
            total_plays = 0
            for r in rows:
                aid = r.get("artist_id")
                plays = int(r.get("plays") or 0)
                total_plays += plays
                if aid is not None:
                    artist_weights[int(aid)] = round(plays / max_plays, 3)
                top_artists.append(
                    {
                        "artist_id": int(aid) if aid is not None else None,
                        "name": str(r.get("artist_name") or ""),
                        "plays": plays,
                    }
                )
                for g in r.get("genres") or []:
                    if g:
                        gl = str(g).strip().lower()
                        genre_counts[gl] = genre_counts.get(gl, 0) + plays
            max_g = max(genre_counts.values(), default=1) or 1
            genre_weights = {g: round(c / max_g, 3) for g, c in genre_counts.items()}
            top_genres = [
                g for g, _ in sorted(genre_counts.items(), key=lambda kv: -kv[1])[:6]
            ]
            return {
                "window": norm,
                "effective_window": candidate_win,
                "artist_weights": artist_weights,
                "genre_weights": genre_weights,
                "top_artists": top_artists[:8],
                "top_genres": top_genres,
                "total_plays": total_plays,
            }

        return {
            "window": norm,
            "effective_window": norm,
            "artist_weights": {},
            "genre_weights": {},
            "top_artists": [],
            "top_genres": [],
            "total_plays": 0,
        }

    @classmethod
    def _active_hindsight_memories(
        cls, db: Session, limit: int = 24
    ) -> list[dict[str, Any]]:
        """Read active (non-retired) Hindsight / conversation memories safely."""
        try:
            rows = (
                db.execute(
                    text(
                        """
                        SELECT id, memory_type AS category, memory_text AS content
                        FROM conversation_memory
                        WHERE NOT EXISTS (
                            SELECT 1 FROM sync_state ss
                            WHERE ss.source = 'memory_retired'
                              AND jsonb_exists(ss.details->'retired_at', conversation_memory.id::text)
                        )
                        ORDER BY created_at DESC
                        LIMIT :lim
                        """
                    ),
                    {"lim": limit},
                )
                .mappings()
                .all()
            )
            return [
                {
                    "id": int(r["id"]) if r.get("id") is not None else None,
                    "category": str(r.get("category") or "memory"),
                    "content": str(r.get("content") or "").strip(),
                }
                for r in rows
                if str(r.get("content") or "").strip()
            ]
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _mood_alignment_delta(
        mood: Optional[str],
        features: dict[str, Any],
        genres: list[str],
        plays: int,
    ) -> tuple[float, Optional[str]]:
        """Score how well a candidate fits a selected mood/vibe preset."""
        if not mood:
            return 0.0, None
        spec = MOOD_PROFILES.get(mood.strip().lower())
        if not spec:
            return 0.0, None

        delta = 0.0
        matched_signals = 0
        targets: dict[str, float] = spec.get("targets") or {}
        if targets:
            diffs: list[float] = []
            for feat, target in targets.items():
                val = features.get(feat)
                if isinstance(val, int | float) and not isinstance(val, bool):
                    diffs.append(abs(float(val) - target))
            if diffs:
                avg_dist = sum(diffs) / len(diffs)
                # Close match (+0.22), far mismatch (-0.18)
                delta += 0.22 - (avg_dist * 0.55)
                matched_signals += 1

        tempo = features.get("tempo")
        if isinstance(tempo, int | float) and not isinstance(tempo, bool) and tempo > 0:
            if "min_tempo" in spec and float(tempo) >= float(spec["min_tempo"]):
                delta += 0.06
                matched_signals += 1
            elif "min_tempo" in spec and float(tempo) < float(spec["min_tempo"]) - 15:
                delta -= 0.08
            if "max_tempo" in spec and float(tempo) <= float(spec["max_tempo"]):
                delta += 0.06
                matched_signals += 1
            elif "max_tempo" in spec and float(tempo) > float(spec["max_tempo"]) + 15:
                delta -= 0.08

        if spec.get("prefer_unplayed"):
            if plays == 0:
                delta += 0.20
                matched_signals += 1
            elif plays <= 2:
                delta += 0.10
                matched_signals += 1
            else:
                delta -= min(0.20, 0.04 * plays)

        keywords = spec.get("keywords") or ()
        if keywords and genres:
            genre_blob = " ".join(str(g).lower() for g in genres)
            if any(kw in genre_blob for kw in keywords):
                delta += 0.10
                matched_signals += 1

        label = spec.get("label") if (delta >= 0.05 and matched_signals > 0) else None
        return round(max(-0.24, min(0.28, delta)), 4), label

    @staticmethod
    def _memory_match_for_candidate(
        candidate: dict[str, Any], memories: list[dict[str, Any]]
    ) -> tuple[float, Optional[dict[str, Any]]]:
        """Match a candidate track/artist/genres against active Hindsight memories."""
        if not memories:
            return 0.0, None
        artist = str(candidate.get("artist") or "").strip().lower()
        track = str(candidate.get("track") or "").strip().lower()
        genres = [
            str(g).strip().lower()
            for g in (candidate.get("genre_hits") or [])
            if len(str(g).strip()) >= 3
        ]

        best_boost = 0.0
        best_mem: Optional[dict[str, Any]] = None
        for mem in memories:
            content = str(mem.get("content") or "")
            low = content.lower()
            boost = 0.0
            if artist and len(artist) >= 3 and artist in low:
                boost = 0.16
            elif track and len(track) >= 4 and track in low:
                boost = 0.15
            elif any(g in low for g in genres):
                boost = 0.09
            if boost > best_boost:
                best_boost = boost
                best_mem = mem
        return best_boost, best_mem

    @staticmethod
    def _rotation_jitter(refresh_nonce: int, track_id: Any) -> float:
        """Deterministic small score shift so each Refresh rotates within tiers."""
        if refresh_nonce <= 0:
            return 0.0
        digest = hashlib.blake2b(
            f"{refresh_nonce}:{track_id}".encode(), digest_size=4
        ).digest()
        unit = int.from_bytes(digest, "big") / 0xFFFFFFFF  # 0..1
        return (unit - 0.5) * 0.16

    @classmethod
    def _apply_dynamic_rerank(
        cls,
        candidates: list[dict[str, Any]],
        *,
        window_ctx: dict[str, Any],
        mood: Optional[str],
        memories: list[dict[str, Any]],
        novelty: float,
        refresh_nonce: int,
        exclude_uris: set[str],
        evidence: dict[int, dict[str, Any]],
        limit: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Re-score candidates with window listening, mood, Hindsight & refresh."""
        if not candidates:
            return [], []

        artist_weights: dict[int, float] = window_ctx.get("artist_weights") or {}
        genre_weights: dict[str, float] = window_ctx.get("genre_weights") or {}
        eff_window = window_ctx.get("effective_window") or "recent"
        window_labels = {
            "today": "today's listening",
            "week": "this week's listening",
            "month": "this month's listening",
            "year": "this year's listening",
            "all": "your all-time listening",
            "recent": "recent listening",
        }
        win_label = window_labels.get(eff_window, "recent listening")

        rescored: list[dict[str, Any]] = []
        memories_applied: dict[str, dict[str, Any]] = {}

        for raw in candidates:
            c = dict(raw)
            tid = c.get("track_id")
            rec = evidence.get(int(tid), {}) if tid is not None else {}
            plays = int(rec.get("plays") or c.get("plays") or 0)
            features = rec.get("features") or {}
            genres = [str(g) for g in (c.get("genre_hits") or []) if g]
            reasons = list(c.get("reasons") or [])

            score = float(c.get("affinity_score") or 0.5)

            # 1. Time-window listening boost
            aid = c.get("artist_id")
            w_art = float(artist_weights.get(int(aid), 0.0)) if aid is not None else 0.0
            w_gen = max(
                (float(genre_weights.get(g.lower(), 0.0)) for g in genres),
                default=0.0,
            )
            win_boost = 0.14 * w_art + 0.08 * w_gen
            if win_boost >= 0.04:
                score += win_boost
                c["window_boost"] = round(win_boost, 3)
                tag = f"Matches {win_label}"
                if tag not in reasons:
                    reasons.insert(0, tag)

            # 2. Mood / Vibe alignment
            mood_delta, mood_label = cls._mood_alignment_delta(
                mood, features, genres, plays
            )
            if mood_delta != 0.0:
                score += mood_delta
                c["mood_delta"] = mood_delta
            if mood_label:
                tag = f"{mood_label} fit"
                if tag not in reasons:
                    reasons.insert(0, tag)

            # 3. Hindsight memory weighting
            mem_boost, matched_mem = cls._memory_match_for_candidate(c, memories)
            if mem_boost > 0.0 and matched_mem is not None:
                score += mem_boost
                snippet = str(matched_mem.get("content") or "")[:110]
                c["memory_match"] = snippet
                mem_key = str(matched_mem.get("id") or snippet)
                memories_applied[mem_key] = {
                    "id": matched_mem.get("id"),
                    "category": matched_mem.get("category") or "memory",
                    "content": snippet,
                }
                tag = "✦ Hindsight memory match"
                if tag not in reasons:
                    reasons.insert(0, tag)

            # 4. Novelty sensitivity directly on play count so moving the slider
            # visibly shifts the ranking even inside a single lane
            if novelty >= 0.65:
                if plays == 0:
                    score += 0.12 * novelty
                elif plays == 1:
                    score += 0.05 * novelty
                elif plays >= 5:
                    score -= 0.08 * novelty
            elif novelty <= 0.35:
                if plays >= 3:
                    score += 0.10 * (1.0 - novelty)

            # 5. Refresh rotation jitter
            score += cls._rotation_jitter(refresh_nonce, tid)

            c["affinity_score"] = round(max(0.05, min(0.99, score)), 3)
            c["reasons"] = reasons[:4]
            rescored.append(c)

        rescored.sort(key=lambda item: item["affinity_score"], reverse=True)

        if exclude_uris:
            filtered = [
                c
                for c in rescored
                if str(c.get("spotify_uri") or "") not in exclude_uris
            ]
            if len(filtered) >= limit:
                rescored = filtered
            elif filtered:
                # Prefer unseen tracks first, then top up from remainder
                seen_uris = {str(c.get("spotify_uri") or "") for c in filtered}
                rescored = filtered + [
                    c
                    for c in rescored
                    if str(c.get("spotify_uri") or "") not in seen_uris
                ]

        return rescored, list(memories_applied.values())[:6]

    @classmethod
    def for_you(
        cls,
        db: Session,
        *,
        limit: int = 12,
        exclude_recent_days: int = 30,
        user_id: str = "default",
        novelty: Optional[float] = None,
        diversity: Optional[float] = None,
        session_id: str = "default",
        window: str = "recent",
        mood: Optional[str] = None,
        use_hindsight: bool = True,
        refresh_nonce: int = 0,
        exclude_uris: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Return taste-ranked picks with explanations, Hindsight & time-window context.

        Combines:
        * The versioned taste profile (``TasteEngine``)
        * Multi-horizon listening context (``today`` / ``week`` / ``month`` / ``year`` / ``all`` / ``recent``)
        * Active Hindsight / conversation memories (when ``use_hindsight=True``)
        * Mood / vibe audio-feature envelopes (``late-night``, ``high-energy``, ``focus``, etc.)
        * Novelty & diversity controls + deterministic ``refresh_nonce`` rotation so
          changing settings or clicking Refresh always yields fresh, responsive picks.
        """
        profile = TasteEngine.latest_profile(db, user_id=user_id)
        plan = cls.control_plan(
            limit=limit, novelty=novelty, diversity=diversity, profile=profile
        )
        norm_window = (window or "recent").strip().lower()
        if norm_window not in WINDOW_DAYS:
            norm_window = "recent"
        norm_mood = (mood or "").strip().lower() or None
        if norm_mood not in MOOD_PROFILES:
            norm_mood = None

        if profile is None:
            return {
                "status": "no_profile",
                "generated_at": datetime.now(UTC).isoformat(),
                "items": [],
                "controls": plan,
                "window": norm_window,
                "mood": norm_mood,
                "use_hindsight": bool(use_hindsight),
                "memories_applied": [],
                "session_id": session_id,
                "hidden_in_session": sorted(cls.session_dismissals(session_id)),
                "loop": cls.loop_state(db),
                "detail": "No taste profile yet — recompute to build one.",
            }

        hidden = _SESSION_DISMISSALS.get(session_id, set())
        excluded_uri_set = {u.strip() for u in (exclude_uris or []) if u and u.strip()}

        # Pull a broader candidate pool when mood/refresh/window are active so
        # reranking and rotation have rich variety to draw from.
        dynamic_mode = bool(
            norm_mood
            or norm_window != "recent"
            or refresh_nonce > 0
            or excluded_uri_set
        )
        pool_limit = max(limit * (6 if dynamic_mode else 4), 60 if dynamic_mode else 40)

        window_ctx = cls._recent_window_context(db, norm_window)
        memories = cls._active_hindsight_memories(db) if use_hindsight else []

        candidates = TasteEngine.rank_candidates(
            db,
            profile,
            limit=pool_limit,
            exclude_recent_days=exclude_recent_days,
        )
        fresh = cls._dedupe(candidates, per_artist_cap=plan["per_artist_cap"])
        familiar_target = plan["familiar_target"]
        familiar = (
            cls._dedupe(
                TasteEngine.familiar_candidates(
                    db,
                    profile,
                    limit=max(familiar_target * 4, 20),
                    exclude_recent_days=exclude_recent_days,
                ),
                per_artist_cap=plan["per_artist_cap"],
            )
            if familiar_target
            else []
        )

        # Merge a wider pool first so dynamic reranking + exclude_uris can pick
        # the best *limit* tracks after mood/window/Hindsight scoring.
        merged_pool_size = max(limit * 3, 28) if (dynamic_mode or memories) else limit
        merged = cls._merge_lanes(
            fresh,
            familiar,
            limit=merged_pool_size,
            familiar_target=min(
                merged_pool_size,
                int(round(merged_pool_size * (1.0 - plan["novelty"]))),
            )
            if merged_pool_size > limit
            else familiar_target,
            per_artist_cap=plan["per_artist_cap"],
            exclude_ids=hidden,
        )
        if not merged:
            merged = cls._history_fallback_candidates(
                db,
                profile,
                limit=merged_pool_size,
                familiar_target=familiar_target,
                per_artist_cap=plan["per_artist_cap"],
                exclude_recent_days=exclude_recent_days,
                exclude_ids=hidden,
                exclude_uris=excluded_uri_set,
                window_artist_ids=list(window_ctx.get("artist_weights", {}).keys()),
            )

        evidence = cls._play_evidence(db, [c["track_id"] for c in merged])

        memories_applied: list[dict[str, Any]] = []
        if dynamic_mode or memories or window_ctx.get("artist_weights"):
            reranked, memories_applied = cls._apply_dynamic_rerank(
                merged,
                window_ctx=window_ctx,
                mood=norm_mood,
                memories=memories,
                novelty=plan["novelty"],
                refresh_nonce=refresh_nonce,
                exclude_uris=excluded_uri_set,
                evidence=evidence,
                limit=limit,
            )
            # Re-apply diversity cap cleanly after reranking
            candidates = cls._dedupe(reranked, per_artist_cap=plan["per_artist_cap"])[
                :limit
            ]
        else:
            candidates = merged[:limit]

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
            explanation = explain_candidate(
                candidate,
                profile,
                plays=plays,
                features=features,
                exclude_recent_days=exclude_recent_days,
            )
            if candidate.get("memory_match"):
                explanation["evidence"].append(
                    {
                        "claim": f"Hindsight memory: {candidate['memory_match']}",
                        "value": 1.0,
                        "source": "hindsight_memory",
                    }
                )
            if candidate.get("window_boost"):
                explanation["evidence"].append(
                    {
                        "claim": f"recent listening ({window_ctx.get('effective_window', norm_window)})",
                        "value": candidate["window_boost"],
                        "source": "recent_listening",
                    }
                )
            item["explanation"] = explanation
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
            "window": norm_window,
            "effective_window": window_ctx.get("effective_window", norm_window),
            "mood": norm_mood,
            "use_hindsight": bool(use_hindsight),
            "refresh_nonce": refresh_nonce,
            "memories_applied": memories_applied,
            "listening_context": {
                "top_artists": window_ctx.get("top_artists", [])[:5],
                "top_genres": window_ctx.get("top_genres", [])[:5],
                "total_plays": window_ctx.get("total_plays", 0),
            },
            "controls": plan,
            "session_id": session_id,
            "hidden_in_session": sorted(hidden),
            "lanes": lanes,
            "items": items,
            "loop": cls.loop_state(db),
        }

    @classmethod
    def _history_fallback_candidates(
        cls,
        db: Session,
        profile: dict[str, Any],
        *,
        limit: int = 8,
        familiar_target: int = 3,
        per_artist_cap: int = 2,
        exclude_recent_days: int = 30,
        exclude_ids: set[int] | None = None,
        exclude_uris: set[str] | None = None,
        window_artist_ids: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        """Rank real tracks from listening history & top artists when audio-feature vectors are absent."""
        excluded_ids = exclude_ids or set()
        excluded_uris = exclude_uris or set()
        weights = TasteEngine._affinity_weights(profile)
        artist_scores: dict[int, float] = weights.get("artist_scores") or {}
        ordered_ids: list[int] = []
        for aid in window_artist_ids or []:
            if aid not in ordered_ids:
                ordered_ids.append(aid)
        for aid, _ in sorted(artist_scores.items(), key=lambda kv: -kv[1])[:80]:
            if aid not in ordered_ids:
                ordered_ids.append(aid)
        top_artist_ids = ordered_ids[:90]

        # 1. Familiar lane: beloved tracks by top/recent artists not played in exclude_recent_days
        familiar_rows: list[Any] = []
        if top_artist_ids:
            familiar_rows = (
                db.execute(
                    text(
                        """
                        SELECT t.id AS track_id, t.spotify_uri, t.name AS track,
                               ar.id AS artist_id, ar.name AS artist_name, ar.genres AS genres,
                               COUNT(lh.id) AS plays
                        FROM tracks t
                        JOIN artists ar ON ar.id = t.artist_id
                        JOIN listening_history lh ON lh.track_id = t.id
                        WHERE t.artist_id = ANY(:artist_ids)
                          AND t.spotify_uri IS NOT NULL
                          AND NOT EXISTS (
                              SELECT 1 FROM listening_history rh
                              WHERE rh.track_id = t.id
                                AND rh.ts >= NOW() - (:exclude_recent_days * INTERVAL '1 day')
                          )
                        GROUP BY t.id, t.spotify_uri, t.name, ar.id, ar.name, ar.genres
                        HAVING COUNT(lh.id) >= 2
                        ORDER BY COUNT(lh.id) DESC
                        LIMIT :lim
                        """
                    ),
                    {
                        "artist_ids": top_artist_ids,
                        "exclude_recent_days": exclude_recent_days,
                        "lim": max(limit * 4, 48),
                    },
                )
                .mappings()
                .all()
            )

        # 2. New ground lane: unplayed or rarely played tracks in the library from top/recent artists
        fresh_rows: list[Any] = []
        if top_artist_ids:
            fresh_rows = (
                db.execute(
                    text(
                        """
                        SELECT t.id AS track_id, t.spotify_uri, t.name AS track,
                               ar.id AS artist_id, ar.name AS artist_name, ar.genres AS genres,
                               COALESCE(COUNT(lh.id), 0) AS plays
                        FROM tracks t
                        JOIN artists ar ON ar.id = t.artist_id
                        LEFT JOIN listening_history lh ON lh.track_id = t.id
                        WHERE t.artist_id = ANY(:artist_ids)
                          AND t.spotify_uri IS NOT NULL
                          AND NOT EXISTS (
                              SELECT 1 FROM listening_history rh
                              WHERE rh.track_id = t.id
                                AND rh.ts >= NOW() - (:exclude_recent_days * INTERVAL '1 day')
                          )
                        GROUP BY t.id, t.spotify_uri, t.name, ar.id, ar.name, ar.genres
                        HAVING COALESCE(COUNT(lh.id), 0) <= 1
                        ORDER BY COALESCE(COUNT(lh.id), 0) ASC, t.id DESC
                        LIMIT :lim
                        """
                    ),
                    {
                        "artist_ids": top_artist_ids,
                        "exclude_recent_days": exclude_recent_days,
                        "lim": max(limit * 5, 60),
                    },
                )
                .mappings()
                .all()
            )

        def _build(rows: list[Any], lane: str) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for row in rows:
                uri = str(row["spotify_uri"] or "")
                tid = row["track_id"]
                if not uri or tid in excluded_ids or uri in excluded_uris:
                    continue
                aid = row["artist_id"]
                a_score = float(artist_scores.get(aid, 0.5))
                plays = int(row["plays"] or 0)
                affinity = min(
                    0.98,
                    max(
                        0.45,
                        0.55 + 0.35 * a_score + (0.04 if lane == "familiar" else 0.0),
                    ),
                )
                genres = list(row["genres"] or []) if row["genres"] else []
                reasons = [
                    "top artist in your library"
                    if a_score >= 0.7
                    else "matches your artist affinity",
                    f"{plays} past plays — due for a revisit"
                    if lane == "familiar"
                    else "unexplored cut from your library",
                ]
                out.append(
                    {
                        "track_id": tid,
                        "spotify_uri": uri,
                        "track": row["track"],
                        "artist_id": aid,
                        "artist": row["artist_name"] or "Unknown artist",
                        "genre_hits": genres[:2],
                        "plays": plays,
                        "lane": lane,
                        "affinity_score": round(affinity, 3),
                        "reasons": reasons,
                    }
                )
            return out

        fresh_built = cls._dedupe(
            _build(fresh_rows, "new_ground"), per_artist_cap=per_artist_cap
        )
        familiar_built = cls._dedupe(
            _build(familiar_rows, "familiar"), per_artist_cap=per_artist_cap
        )
        return cls._merge_lanes(
            fresh_built,
            familiar_built,
            limit=limit,
            familiar_target=familiar_target,
            per_artist_cap=per_artist_cap,
            exclude_ids=excluded_ids,
        )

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
