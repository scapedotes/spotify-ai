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

import logging
from datetime import UTC, datetime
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
    ) -> dict[str, Any]:
        """Return taste-ranked picks with explanations and loop state.

        The list mixes two lanes: *new ground* (tracks the vector shortlist says
        fit the profile and that have barely or never been played) and *familiar*
        (re-listens from the listener's own top artists, untouched for at least
        *exclude_recent_days*).  Only fresh matches would read as a machine
        guessing; only familiar ones would read as a repeat button.

        The mix is not fixed: :meth:`control_plan` turns the two v2 controls into
        the lane split and the per-artist cap, and the profile's stored
        ``novelty_preference`` supplies the novelty default when the caller passes
        none.

        Args:
            db: Sync session (the ranker is synchronous).
            limit: How many picks to return.
            exclude_recent_days: Tracks played inside this window are skipped.
            user_id: Profile owner.
            novelty: 0 keeps the list in the listener's own library, 1 makes it
                all new ground; ``None`` uses the profile's stored preference.
            diversity: 0 lets one artist take up to three slots, 1 allows one
                track per artist; ``None`` is the two-per-artist default.
            session_id: The live session whose "don't show me again" ledger is
                applied on top of the durable exclusions.

        Returns:
            A payload with ``items`` (each carrying ``explanation``), the resolved
            ``controls``, the profile headline numbers and ``loop`` — the feedback
            state that shaped it.
        """
        profile = TasteEngine.latest_profile(db, user_id=user_id)
        plan = cls.control_plan(
            limit=limit, novelty=novelty, diversity=diversity, profile=profile
        )
        if profile is None:
            return {
                "status": "no_profile",
                "generated_at": datetime.now(UTC).isoformat(),
                "items": [],
                "controls": plan,
                "session_id": session_id,
                "hidden_in_session": sorted(cls.session_dismissals(session_id)),
                "loop": cls.loop_state(db),
                "detail": "No taste profile yet — recompute to build one.",
            }

        hidden = _SESSION_DISMISSALS.get(session_id, set())
        candidates = TasteEngine.rank_candidates(
            db,
            profile,
            limit=max(limit * 4, 40),
            exclude_recent_days=exclude_recent_days,
        )
        fresh = cls._dedupe(candidates, per_artist_cap=plan["per_artist_cap"])
        familiar_target = plan["familiar_target"]
        familiar = (
            cls._dedupe(
                TasteEngine.familiar_candidates(
                    db,
                    profile,
                    limit=max(familiar_target * 3, 12),
                    exclude_recent_days=exclude_recent_days,
                ),
                per_artist_cap=plan["per_artist_cap"],
            )
            if familiar_target
            else []
        )
        candidates = cls._merge_lanes(
            fresh,
            familiar,
            limit=limit,
            familiar_target=familiar_target,
            per_artist_cap=plan["per_artist_cap"],
            exclude_ids=hidden,
        )
        if not candidates:
            candidates = cls._history_fallback_candidates(
                db,
                profile,
                limit=limit,
                familiar_target=familiar_target,
                per_artist_cap=plan["per_artist_cap"],
                exclude_recent_days=exclude_recent_days,
                exclude_ids=hidden,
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
        exclude_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Rank real tracks from listening history & top artists when audio-feature vectors are absent."""
        excluded = exclude_ids or set()
        weights = TasteEngine._affinity_weights(profile)
        artist_scores: dict[int, float] = weights.get("artist_scores") or {}
        top_artist_ids = [
            aid for aid, _ in sorted(artist_scores.items(), key=lambda kv: -kv[1])[:80]
        ]

        # 1. Familiar lane: beloved tracks by top artists not played in exclude_recent_days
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
                        "lim": max(limit * 4, 32),
                    },
                )
                .mappings()
                .all()
            )

        # 2. New ground lane: unplayed or rarely played tracks in the library from top artists or shared genres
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
                        "lim": max(limit * 5, 40),
                    },
                )
                .mappings()
                .all()
            )

        def _build(rows: list[Any], lane: str) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for row in rows:
                uri = str(row["spotify_uri"] or "")
                if not uri or uri in excluded:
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
                        "track_id": row["track_id"],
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
            exclude_ids=excluded,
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
