"""Taste learning engine — turns listening evidence into a versioned taste model.

The engine reads four independent evidence streams and combines them:

* **Listening history** — 271k plays with recency decay, per-track and per-artist.
* **Audio features** — the 12-d ``track_features.feature_vector`` plus raw columns,
  giving the acoustic shape of what is actually played.
* **Explicit and implicit feedback** — ``app_feedback`` rows (like/save/skip/dislike)
  that shift the weight of a track or artist.
* **Artist genres and time context** — Spotify genres per artist plus hour/weekday
  patterns, so the profile can say *what* and also *when*.

Everything is computed as weighted aggregates (recency-decayed, feedback-adjusted)
and written as a new row in ``taste_profiles`` — profiles are append-only so drift
stays measurable.  ``taste_snapshots`` holds per-period rollups with a drift score
against the previous period.
"""

import logging
import math
from datetime import date, timedelta
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from spotify_ai.db.models import TasteProfile, TasteSnapshot
from spotify_ai.services.feedback_service import DISMISS_SIGNAL

logger = logging.getLogger(__name__)

# Audio features used for the taste vector, in the same order as the stored
# ``track_features.feature_vector`` (danceability … tempo is the 9-d head; the
# remaining three slots of the 12-d vector are loudness, speechiness, liveness).
FEATURE_COLUMNS: tuple[str, ...] = (
    "danceability",
    "energy",
    "loudness",
    "speechiness",
    "acousticness",
    "instrumentalness",
    "liveness",
    "valence",
    "tempo",
)

# Only these are bounded 0..1; loudness (dB) and tempo (BPM) need normalisation
# before they can sit in a cosine-similarity vector.
BOUNDED_FEATURES: frozenset[str] = frozenset(
    {
        "danceability",
        "energy",
        "speechiness",
        "acousticness",
        "instrumentalness",
        "liveness",
        "valence",
    }
)

LOUDNESS_RANGE = (-60.0, 0.0)
TEMPO_RANGE = (0.0, 250.0)

#: Floor for the acoustic-spread weighting — keeps a very tight feature from
#: dominating the whole distance and stops a zero spread from dividing by zero.
ACOUSTIC_SPREAD_FLOOR = 0.10

FEEDBACK_POSITIVE = ("like", "save", "queue_add", "repeat")
FEEDBACK_NEGATIVE = ("dislike", "skip", "remove")


def _decayed_weight_sql(lookback_days: int, half_life_days: int) -> str:
    """Return the SQL expression for a recency-decayed, feedback-adjusted play weight.

    Weight = minutes played x 2^(-age/half_life) x (1 + clamp(feedback_boost)).
    """
    return f"""
        (lh.ms_played / 60000.0)
        * power(2, -(EXTRACT(EPOCH FROM (NOW() - lh.ts)) / 86400.0) / {half_life_days})
        * (1.0 + LEAST(1.0, GREATEST(-0.9, COALESCE(fb.boost, 0.0))))
    """


class TasteEngine:
    """Compute, persist and use a personal taste model."""

    # ── Profile computation ────────────────────────────────────────────────

    @classmethod
    def compute_profile(
        cls,
        db: Session,
        user_id: str = "default",
        lookback_days: int = 730,
        half_life_days: int = 180,
        write: bool = True,
    ) -> dict[str, Any]:
        """Compute the taste profile from recent listening evidence.

        Args:
            db: Sync SQLAlchemy session.
            user_id: Profile owner.
            lookback_days: How far back plays are considered.
            half_life_days: Recency half-life for the weighting.
            write: Persist a new ``taste_profiles`` row when True.

        Returns:
            The computed profile as a dict (also persisted when ``write``).
        """
        feature_prefs = cls._feature_preferences(db, lookback_days, half_life_days)
        artist_affinity = cls._artist_affinity(db, lookback_days, half_life_days)
        genre_affinity = cls._genre_affinity(artist_affinity)
        mood_mix = cls._mood_mix(db, lookback_days, half_life_days)
        context_patterns = cls._context_patterns(db, lookback_days)
        novelty = cls._novelty(db, lookback_days)
        diversity = cls._diversity(db, lookback_days)
        counts = cls._counts(db, lookback_days)
        counts["modal_signature"] = cls._modal_signature(db, lookback_days)

        confidence = cls._confidence(counts, feature_prefs, genre_affinity)
        profile: dict[str, Any] = {
            "user_id": user_id,
            "profile_class": "rolling",
            "lookback_days": lookback_days,
            "confidence": round(confidence, 4),
            "sample_plays": counts["plays"],
            "feature_prefs": feature_prefs,
            "artist_affinity": artist_affinity,
            "genre_affinity": genre_affinity,
            "mood_mix": mood_mix,
            "context_patterns": context_patterns,
            "novelty_preference": novelty,
            "energy_preference": feature_prefs.get("energy", {}).get("mean"),
            "valence_preference": feature_prefs.get("valence", {}).get("mean"),
            "diversity_score": diversity,
            "metrics": counts,
        }
        profile["narrative"] = cls.compose_narrative(profile)

        if write:
            profile["version"] = cls._next_version(db, user_id)
            row = TasteProfile(
                user_id=user_id,
                profile_class="rolling",
                lookback_days=lookback_days,
                version=profile["version"],
                confidence=profile["confidence"],
                sample_plays=profile["sample_plays"],
                feature_prefs=profile["feature_prefs"],
                artist_affinity=profile["artist_affinity"],
                genre_affinity=profile["genre_affinity"],
                mood_mix=profile["mood_mix"],
                context_patterns=profile["context_patterns"],
                novelty_preference=profile["novelty_preference"],
                energy_preference=profile["energy_preference"],
                valence_preference=profile["valence_preference"],
                diversity_score=profile["diversity_score"],
                narrative=profile["narrative"],
                metrics=profile["metrics"],
            )
            db.add(row)
            db.commit()
            profile["id"] = row.id
            profile["computed_at"] = (
                row.computed_at.isoformat() if row.computed_at else None
            )
        return profile

    @classmethod
    def latest_profile(
        cls, db: Session, user_id: str = "default"
    ) -> Optional[dict[str, Any]]:
        """Return the newest stored profile for *user_id*, or None."""
        row = (
            db.query(TasteProfile)
            .filter(TasteProfile.user_id == user_id)
            .order_by(TasteProfile.version.desc(), TasteProfile.computed_at.desc())
            .first()
        )
        if row is None:
            return None
        return {
            "id": row.id,
            "user_id": row.user_id,
            "version": row.version,
            "confidence": row.confidence,
            "sample_plays": row.sample_plays,
            "lookback_days": row.lookback_days,
            "computed_at": row.computed_at.isoformat() if row.computed_at else None,
            "feature_prefs": row.feature_prefs,
            "artist_affinity": row.artist_affinity,
            "genre_affinity": row.genre_affinity,
            "mood_mix": row.mood_mix,
            "context_patterns": row.context_patterns,
            "novelty_preference": row.novelty_preference,
            "energy_preference": row.energy_preference,
            "valence_preference": row.valence_preference,
            "diversity_score": row.diversity_score,
            "narrative": row.narrative,
            "metrics": row.metrics,
        }

    # ── Evidence streams ───────────────────────────────────────────────────

    @classmethod
    def _feature_preferences(
        cls, db: Session, lookback_days: int, half_life_days: int
    ) -> dict[str, Any]:
        """Weighted per-feature means, spread and normalised vector slots."""
        weight = _decayed_weight_sql(lookback_days, half_life_days)
        sums = ", ".join(
            f"SUM(w.{f} * (w.weight)) / NULLIF(SUM(w.weight), 0) AS {f}_mean"
            for f in FEATURE_COLUMNS
        )
        variances = ", ".join(
            f"SQRT(GREATEST(0, SUM(w.{f} * w.{f} * w.weight) / NULLIF(SUM(w.weight), 0)"
            f" - power(SUM(w.{f} * w.weight) / NULLIF(SUM(w.weight), 0), 2))) AS {f}_std"
            for f in FEATURE_COLUMNS
        )
        sql = f"""
            WITH fb AS (
                SELECT track_id,
                       SUM(CASE WHEN signal = ANY(:positive) THEN weight
                                WHEN signal = ANY(:negative) THEN -weight
                                ELSE 0 END) AS boost
                FROM app_feedback
                WHERE track_id IS NOT NULL
                GROUP BY track_id
            ),
            w AS (
                SELECT {weight} AS weight, tf.*
                FROM listening_history lh
                JOIN track_features tf ON tf.track_id = lh.track_id
                LEFT JOIN fb ON fb.track_id = lh.track_id
                WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
            )
            SELECT {sums}, {variances}, SUM(w.weight) AS total_weight, COUNT(*) AS rows
            FROM w
        """
        row = (
            db.execute(
                text(sql),
                {
                    "lookback_days": lookback_days,
                    "positive": list(FEEDBACK_POSITIVE),
                    "negative": list(FEEDBACK_NEGATIVE),
                },
            )
            .mappings()
            .first()
        )

        prefs: dict[str, Any] = {}
        if not row or not row["total_weight"]:
            return prefs
        for feature in FEATURE_COLUMNS:
            mean = row.get(f"{feature}_mean")
            std = row.get(f"{feature}_std")
            prefs[feature] = {
                "mean": round(float(mean), 4) if mean is not None else None,
                "std": round(float(std), 4) if std is not None else None,
                "normalised": cls._normalise_feature(feature, mean),
            }
        prefs["_meta"] = {
            "total_weight": round(float(row["total_weight"]), 2),
            "sample_rows": int(row["rows"]),
        }
        return prefs

    @classmethod
    def _modal_signature(cls, db: Session, lookback_days: int) -> dict[str, int]:
        """Return the most-played musical key, mode and time signature.

        ``feature_vector`` stores raw key/mode/time-signature slots, so the
        candidate query needs the listener's modal values to fill those slots.
        """
        sql = """
            SELECT COALESCE(tf.key, '0') AS key, COALESCE(tf.mode, '1') AS mode,
                   COALESCE(tf.time_signature, '4') AS time_signature, COUNT(*) AS plays
            FROM listening_history lh
            JOIN track_features tf ON tf.track_id = lh.track_id
            WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
            GROUP BY 1, 2, 3
            ORDER BY plays DESC
            LIMIT 1
        """
        row = db.execute(text(sql), {"lookback_days": lookback_days}).mappings().first()
        if not row:
            return {"key": 0, "mode": 1, "time_signature": 4}
        return {
            "key": cls._to_int(row["key"], 0),
            "mode": cls._to_int(row["mode"], 1),
            "time_signature": cls._to_int(row["time_signature"], 4),
        }

    @staticmethod
    def _to_int(value: Any, default: int) -> int:
        """Coerce a varchar feature column to int, falling back to *default*."""
        try:
            return int(float(value))
        except TypeError, ValueError:
            return default

    @staticmethod
    def _normalise_feature(feature: str, value: Any) -> Optional[float]:
        """Map a raw feature value into 0..1 for the taste vector slots."""
        if value is None:
            return None
        v = float(value)
        if feature in BOUNDED_FEATURES:
            return round(min(1.0, max(0.0, v)), 4)
        if feature == "loudness":
            low, high = LOUDNESS_RANGE
            return round(min(1.0, max(0.0, (v - low) / (high - low))), 4)
        if feature == "tempo":
            low, high = TEMPO_RANGE
            return round(min(1.0, max(0.0, (v - low) / (high - low))), 4)
        return None

    @classmethod
    def _artist_affinity(
        cls, db: Session, lookback_days: int, half_life_days: int, top_n: int = 30
    ) -> list[dict[str, Any]]:
        """Ranked artists by decayed, feedback-adjusted play weight."""
        sql = f"""
            WITH fb AS (
                SELECT track_id,
                       SUM(CASE WHEN signal = ANY(:positive) THEN weight
                                WHEN signal = ANY(:negative) THEN -weight
                                ELSE 0 END) AS boost
                FROM app_feedback WHERE track_id IS NOT NULL GROUP BY track_id
            )
            SELECT ar.id AS artist_id, ar.name AS artist_name, ar.genres AS genres,
                   SUM(lh.ms_played / 60000.0
                       * power(2, -(EXTRACT(EPOCH FROM (NOW() - lh.ts)) / 86400.0) / {half_life_days})
                       * (1.0 + LEAST(1.0, GREATEST(-0.9, COALESCE(fb.boost, 0.0))))) AS score,
                   COUNT(*) AS plays
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            JOIN artists ar ON ar.id = t.artist_id
            LEFT JOIN fb ON fb.track_id = lh.track_id
            WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
            GROUP BY ar.id, ar.name, ar.genres
            ORDER BY score DESC
            LIMIT :top_n
        """
        rows = (
            db.execute(
                text(sql),
                {
                    "lookback_days": lookback_days,
                    "top_n": top_n,
                    "positive": list(FEEDBACK_POSITIVE),
                    "negative": list(FEEDBACK_NEGATIVE),
                },
            )
            .mappings()
            .all()
        )
        return [
            {
                "artist_id": r["artist_id"],
                "artist": r["artist_name"],
                "score": round(float(r["score"]), 2),
                "plays": int(r["plays"]),
                "genres": list(r["genres"] or []),
            }
            for r in rows
        ]

    @staticmethod
    def _genre_affinity(
        artist_affinity: list[dict[str, Any]], top_n: int = 30
    ) -> list[dict[str, Any]]:
        """Aggregate artist scores over their Spotify genres."""
        scores: dict[str, float] = {}
        counts: dict[str, int] = {}
        for artist in artist_affinity:
            for genre in artist.get("genres") or []:
                scores[genre] = scores.get(genre, 0.0) + float(artist["score"])
                counts[genre] = counts.get(genre, 0) + 1
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
        return [
            {"genre": genre, "score": round(score, 2), "artists": counts[genre]}
            for genre, score in ranked
        ]

    @classmethod
    def _mood_mix(
        cls, db: Session, lookback_days: int, half_life_days: int
    ) -> dict[str, Any]:
        """Weighted distribution across the four valence/energy quadrants."""
        weight = _decayed_weight_sql(lookback_days, half_life_days)
        sql = f"""
            WITH fb AS (
                SELECT track_id,
                       SUM(CASE WHEN signal = ANY(:positive) THEN weight
                                WHEN signal = ANY(:negative) THEN -weight
                                ELSE 0 END) AS boost
                FROM app_feedback WHERE track_id IS NOT NULL GROUP BY track_id
            ),
            w AS (
                SELECT tf.valence AS valence, tf.energy AS energy, tf.tempo AS tempo, {weight} AS weight
                FROM listening_history lh
                JOIN track_features tf ON tf.track_id = lh.track_id
                LEFT JOIN fb ON fb.track_id = lh.track_id
                WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
                  AND tf.valence IS NOT NULL AND tf.energy IS NOT NULL
            )
            SELECT
                SUM(weight) FILTER (WHERE valence >= 0.5 AND energy >= 0.5) AS happy,
                SUM(weight) FILTER (WHERE valence >= 0.5 AND energy < 0.5) AS calm,
                SUM(weight) FILTER (WHERE valence < 0.5 AND energy >= 0.5) AS intense,
                SUM(weight) FILTER (WHERE valence < 0.5 AND energy < 0.5) AS melancholy,
                SUM(weight) AS total,
                AVG(tempo) AS avg_tempo
            FROM w
        """
        row = (
            db.execute(
                text(sql),
                {
                    "lookback_days": lookback_days,
                    "positive": list(FEEDBACK_POSITIVE),
                    "negative": list(FEEDBACK_NEGATIVE),
                },
            )
            .mappings()
            .first()
        )
        if not row or not row["total"]:
            return {}
        total = float(row["total"])
        mix = {
            key: round(float(row[key] or 0.0) / total, 4)
            for key in ("happy", "calm", "intense", "melancholy")
        }
        mix["dominant"] = max(mix, key=lambda k: mix[k])
        mix["avg_tempo"] = (
            round(float(row["avg_tempo"]), 1) if row["avg_tempo"] else None
        )
        return mix

    @classmethod
    def _context_patterns(cls, db: Session, lookback_days: int) -> dict[str, Any]:
        """Hour/weekday/platform behaviour plus per-hour energy and valence."""
        sql = """
            WITH plays AS (
                SELECT EXTRACT(HOUR FROM lh.ts AT TIME ZONE 'Europe/Stockholm') AS hour,
                       EXTRACT(ISODOW FROM lh.ts AT TIME ZONE 'Europe/Stockholm') AS dow,
                       lh.platform AS platform,
                       lh.ms_played AS ms_played,
                       tf.energy AS energy,
                       tf.valence AS valence
                FROM listening_history lh
                LEFT JOIN track_features tf ON tf.track_id = lh.track_id
                WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
            )
            SELECT hour, COUNT(*) AS plays, SUM(ms_played) / 3600000.0 AS hours,
                   AVG(energy) AS energy, AVG(valence) AS valence
            FROM plays GROUP BY hour ORDER BY hour
        """
        hourly_rows = (
            db.execute(text(sql), {"lookback_days": lookback_days}).mappings().all()
        )
        hourly = [
            {
                "hour": int(r["hour"]),
                "plays": int(r["plays"]),
                "hours": round(float(r["hours"] or 0.0), 2),
                "energy": round(float(r["energy"]), 3)
                if r["energy"] is not None
                else None,
                "valence": round(float(r["valence"]), 3)
                if r["valence"] is not None
                else None,
            }
            for r in hourly_rows
        ]
        weekday_rows = (
            db.execute(
                text(
                    """
                SELECT EXTRACT(ISODOW FROM ts AT TIME ZONE 'Europe/Stockholm') AS dow,
                       COUNT(*) AS plays
                FROM listening_history
                WHERE ts >= NOW() - (:lookback_days * INTERVAL '1 day')
                GROUP BY dow ORDER BY dow
                """
                ),
                {"lookback_days": lookback_days},
            )
            .mappings()
            .all()
        )
        platform_rows = (
            db.execute(
                text(
                    """
                SELECT COALESCE(platform, 'unknown') AS platform, COUNT(*) AS plays
                FROM listening_history
                WHERE ts >= NOW() - (:lookback_days * INTERVAL '1 day')
                GROUP BY platform ORDER BY plays DESC LIMIT 10
                """
                ),
                {"lookback_days": lookback_days},
            )
            .mappings()
            .all()
        )

        peak_hours = sorted(hourly, key=lambda h: h["plays"], reverse=True)[:3]
        return {
            "hourly": hourly,
            "weekday": [
                {"dow": int(r["dow"]), "plays": int(r["plays"])} for r in weekday_rows
            ],
            "platforms": [
                {"platform": r["platform"], "plays": int(r["plays"])}
                for r in platform_rows
            ],
            "peak_hours": [h["hour"] for h in peak_hours],
        }

    @classmethod
    def _novelty(cls, db: Session, lookback_days: int) -> Optional[float]:
        """Share of window plays spent on tracks first played inside the window."""
        sql = """
            WITH first_play AS (
                SELECT track_id, MIN(ts) AS first_ts FROM listening_history GROUP BY track_id
            )
            SELECT
                COUNT(*) FILTER (
                    WHERE fp.first_ts >= NOW() - (:lookback_days * INTERVAL '1 day')
                )::float / NULLIF(COUNT(*), 0) AS novelty
            FROM listening_history lh
            JOIN first_play fp ON fp.track_id = lh.track_id
            WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
        """
        value = db.execute(text(sql), {"lookback_days": lookback_days}).scalar()
        return round(float(value), 4) if value is not None else None

    @classmethod
    def _diversity(cls, db: Session, lookback_days: int) -> Optional[float]:
        """Shannon entropy (0..1, normalised) of the artist play distribution."""
        rows = db.execute(
            text(
                """
                SELECT t.artist_id AS artist_id, COUNT(*) AS plays
                FROM listening_history lh
                JOIN tracks t ON t.id = lh.track_id
                WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
                  AND t.artist_id IS NOT NULL
                GROUP BY t.artist_id
                ORDER BY plays DESC
                LIMIT 2000
                """
            ),
            {"lookback_days": lookback_days},
        ).all()
        total = sum(int(r[1]) for r in rows)
        if not total or len(rows) < 2:
            return None
        entropy = -sum(
            (int(r[1]) / total) * math.log(int(r[1]) / total)
            for r in rows
            if int(r[1]) > 0
        )
        return round(entropy / math.log(len(rows)), 4)

    @classmethod
    def _counts(cls, db: Session, lookback_days: int) -> dict[str, Any]:
        """Headline counts for the window plus feedback and coverage stats."""
        row = (
            db.execute(
                text(
                    """
                SELECT COUNT(*) AS plays,
                       COALESCE(SUM(ms_played), 0) / 3600000.0 AS hours,
                       COUNT(DISTINCT track_id) AS distinct_tracks,
                       MIN(ts) AS first_play,
                       MAX(ts) AS last_play
                FROM listening_history
                WHERE ts >= NOW() - (:lookback_days * INTERVAL '1 day')
                """
                ),
                {"lookback_days": lookback_days},
            )
            .mappings()
            .first()
            or {}
        )
        coverage = db.execute(
            text(
                """
                SELECT
                    COUNT(*) FILTER (WHERE tf.track_id IS NOT NULL)::float / NULLIF(COUNT(*), 0)
                        AS feature_coverage
                FROM listening_history lh
                LEFT JOIN track_features tf ON tf.track_id = lh.track_id
                WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
                """
            ),
            {"lookback_days": lookback_days},
        ).scalar()
        feedback = db.execute(
            text(
                """
                SELECT signal, COUNT(*) FROM app_feedback
                WHERE created_at >= NOW() - (:lookback_days * INTERVAL '1 day')
                GROUP BY signal
                """
            ),
            {"lookback_days": lookback_days},
        ).all()
        artist_count = db.execute(
            text(
                """
                SELECT COUNT(DISTINCT t.artist_id)
                FROM listening_history lh JOIN tracks t ON t.id = lh.track_id
                WHERE lh.ts >= NOW() - (:lookback_days * INTERVAL '1 day')
                """
            ),
            {"lookback_days": lookback_days},
        ).scalar()
        genre_coverage = db.execute(
            text("SELECT COUNT(*) FROM artists WHERE genres <> '[]'::jsonb")
        ).scalar()
        return {
            "plays": int(row["plays"] or 0),
            "hours": round(float(row["hours"] or 0.0), 1),
            "distinct_tracks": int(row["distinct_tracks"] or 0),
            "distinct_artists": int(artist_count or 0),
            "first_play": row["first_play"].isoformat() if row["first_play"] else None,
            "last_play": row["last_play"].isoformat() if row["last_play"] else None,
            "feature_coverage": round(float(coverage), 4)
            if coverage is not None
            else 0.0,
            "artists_with_genres": int(genre_coverage or 0),
            "feedback": {sig: int(count) for sig, count in feedback},
        }

    @staticmethod
    def _confidence(
        counts: dict[str, Any],
        feature_prefs: dict[str, Any],
        genre_affinity: list[dict[str, Any]],
    ) -> float:
        """Blend sample size, feature coverage and genre coverage into 0..1."""
        sample = min(1.0, counts["plays"] / 5000.0)
        coverage = float(counts.get("feature_coverage") or 0.0)
        genres = min(1.0, len(genre_affinity) / 20.0)
        signal = 1.0 if feature_prefs else 0.0
        return round(0.45 * sample + 0.3 * coverage + 0.2 * genres + 0.05 * signal, 4)

    @staticmethod
    def _next_version(db: Session, user_id: str) -> int:
        """Return the next profile version number for *user_id*."""
        current = (
            db.query(TasteProfile.version)
            .filter(TasteProfile.user_id == user_id)
            .order_by(TasteProfile.version.desc())
            .first()
        )
        return int(current[0]) + 1 if current else 1

    # ── Snapshot + drift ───────────────────────────────────────────────────

    @classmethod
    def compute_snapshot(
        cls,
        db: Session,
        period_start: date,
        period_end: date,
        user_id: str = "default",
        previous: Optional[dict[str, Any]] = None,
        write: bool = True,
    ) -> dict[str, Any]:
        """Build a per-period listening snapshot with a drift score.

        The drift score is the L1 distance between this period's normalised
        feature means and the previous snapshot's, scaled to 0..1.
        """
        params = {
            "start": period_start,
            "end": period_end,
            "positive": list(FEEDBACK_POSITIVE),
            "negative": list(FEEDBACK_NEGATIVE),
        }
        summary = (
            db.execute(
                text(
                    """
                SELECT COUNT(*) AS plays, COALESCE(SUM(ms_played), 0) / 3600000.0 AS hours,
                       COUNT(DISTINCT t.artist_id) AS artists, COUNT(DISTINCT lh.track_id) AS tracks
                FROM listening_history lh
                JOIN tracks t ON t.id = lh.track_id
                WHERE lh.ts >= :start AND lh.ts < (:end + INTERVAL '1 day')
                """
                ),
                params,
            )
            .mappings()
            .first()
            or {}
        )
        features = (
            db.execute(
                text(
                    """
                SELECT
                    AVG(tf.danceability) AS danceability, AVG(tf.energy) AS energy,
                    AVG(tf.valence) AS valence, AVG(tf.acousticness) AS acousticness,
                    AVG(tf.instrumentalness) AS instrumentalness, AVG(tf.liveness) AS liveness,
                    AVG(tf.tempo) AS tempo, AVG(tf.loudness) AS loudness,
                    AVG(tf.speechiness) AS speechiness
                FROM listening_history lh
                JOIN track_features tf ON tf.track_id = lh.track_id
                WHERE lh.ts >= :start AND lh.ts < (:end + INTERVAL '1 day')
                """
                ),
                params,
            )
            .mappings()
            .first()
            or {}
        )
        top_artists = (
            db.execute(
                text(
                    """
                SELECT ar.name AS artist, COUNT(*) AS plays, SUM(lh.ms_played) / 3600000.0 AS hours
                FROM listening_history lh
                JOIN tracks t ON t.id = lh.track_id
                JOIN artists ar ON ar.id = t.artist_id
                WHERE lh.ts >= :start AND lh.ts < (:end + INTERVAL '1 day')
                GROUP BY ar.name ORDER BY plays DESC LIMIT 15
                """
                ),
                params,
            )
            .mappings()
            .all()
        )
        top_tracks = (
            db.execute(
                text(
                    """
                SELECT t.name AS track, ar.name AS artist, COUNT(*) AS plays
                FROM listening_history lh
                JOIN tracks t ON t.id = lh.track_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                WHERE lh.ts >= :start AND lh.ts < (:end + INTERVAL '1 day')
                GROUP BY t.name, ar.name ORDER BY plays DESC LIMIT 15
                """
                ),
                params,
            )
            .mappings()
            .all()
        )
        top_genres = (
            db.execute(
                text(
                    """
                SELECT genre, SUM(plays) AS plays FROM (
                    SELECT g.genre AS genre, COUNT(*) AS plays
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    JOIN artists ar ON ar.id = t.artist_id
                    CROSS JOIN LATERAL jsonb_array_elements_text(ar.genres) AS g(genre)
                    WHERE lh.ts >= :start AND lh.ts < (:end + INTERVAL '1 day')
                    GROUP BY g.genre
                ) s GROUP BY genre ORDER BY plays DESC LIMIT 15
                """
                ),
                params,
            )
            .mappings()
            .all()
        )

        feature_means: dict[str, Any] = {
            key: round(float(value), 4)
            for key, value in dict(features or {}).items()
            if value is not None
        }
        snapshot: dict[str, Any] = {
            "user_id": user_id,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "plays": int(summary["plays"] or 0),
            "hours": round(float(summary["hours"] or 0.0), 1),
            "distinct_artists": int(summary["artists"] or 0),
            "top_artists": [
                {
                    "artist": r["artist"],
                    "plays": int(r["plays"]),
                    "hours": round(float(r["hours"]), 1),
                }
                for r in top_artists
            ],
            "top_tracks": [
                {"track": r["track"], "artist": r["artist"], "plays": int(r["plays"])}
                for r in top_tracks
            ],
            "top_genres": [
                {"genre": r["genre"], "plays": int(r["plays"])} for r in top_genres
            ],
            "feature_means": feature_means,
        }
        snapshot["drift_score"] = (
            cls._drift(previous, feature_means) if previous else None
        )
        snapshot["narrative"] = cls.compose_snapshot_narrative(snapshot)

        if write:
            row = (
                db.query(TasteSnapshot)
                .filter(
                    TasteSnapshot.user_id == user_id,
                    TasteSnapshot.period_start == period_start,
                    TasteSnapshot.period_end == period_end,
                )
                .first()
            )
            if row is None:
                row = TasteSnapshot(
                    user_id=user_id, period_start=period_start, period_end=period_end
                )
                db.add(row)
            row.plays = snapshot["plays"]
            row.hours = snapshot["hours"]
            row.distinct_artists = snapshot["distinct_artists"]
            row.top_artists = snapshot["top_artists"]
            row.top_tracks = snapshot["top_tracks"]
            row.top_genres = snapshot["top_genres"]
            row.feature_means = snapshot["feature_means"]
            row.drift_score = snapshot["drift_score"]
            row.narrative = snapshot["narrative"]
            db.commit()
            snapshot["id"] = row.id
        return snapshot

    @staticmethod
    def _drift(previous: dict[str, Any], current: dict[str, Any]) -> Optional[float]:
        """L1 distance between two normalised feature-mean dicts, scaled to 0..1."""
        keys = set(previous) & set(current)
        if not keys:
            return None
        distance = 0.0
        for key in keys:
            prev = float(previous[key])
            curr = float(current[key])
            span = (
                LOUDNESS_RANGE[1] - LOUDNESS_RANGE[0]
                if key == "loudness"
                else (TEMPO_RANGE[1] - TEMPO_RANGE[0] if key == "tempo" else 1.0)
            )
            distance += abs(curr - prev) / span
        return round(distance / len(keys), 4)

    @classmethod
    def build_snapshots(
        cls, db: Session, user_id: str = "default", mode: str = "year"
    ) -> list[dict[str, Any]]:
        """Backfill snapshots per calendar year (or month) with drift chaining."""
        boundaries = (
            db.execute(
                text(
                    "SELECT MIN(ts)::date AS first, MAX(ts)::date AS last FROM listening_history"
                )
            )
            .mappings()
            .first()
        )
        if not boundaries or not boundaries["first"]:
            return []

        snapshots: list[dict[str, Any]] = []
        previous: Optional[dict[str, Any]] = None
        cursor = boundaries["first"]
        last = boundaries["last"]
        while cursor <= last:
            if mode == "month":
                next_cursor = (cursor + timedelta(days=32)).replace(day=1)
            else:
                next_cursor = date(cursor.year + 1, 1, 1)
            period_end = min(next_cursor - timedelta(days=1), last)
            snapshot = cls.compute_snapshot(
                db,
                period_start=cursor,
                period_end=period_end,
                user_id=user_id,
                previous=previous,
            )
            snapshots.append(snapshot)
            previous = snapshot["feature_means"]
            cursor = next_cursor
        return snapshots

    # ── Narrative + candidate ranking ──────────────────────────────────────

    @staticmethod
    def compose_narrative(profile: dict[str, Any]) -> str:
        """Deterministic, LLM-free description of the profile."""
        prefs = profile.get("feature_prefs") or {}
        metrics = profile.get("metrics") or {}
        artists = profile.get("artist_affinity") or []
        genres = profile.get("genre_affinity") or []
        mood = profile.get("mood_mix") or {}
        energy = prefs.get("energy", {}).get("mean")
        valence = prefs.get("valence", {}).get("mean")
        novelty = profile.get("novelty_preference")

        parts: list[str] = []
        parts.append(
            f"{metrics.get('plays', 0):,} plays ({metrics.get('hours', 0)} h) across "
            f"{metrics.get('distinct_artists', 0):,} artists in the last {profile.get('lookback_days')} days."
        )
        if energy is not None and valence is not None:
            parts.append(
                f"Average energy {energy:.2f} and valence {valence:.2f}"
                + (
                    f", dominant mood '{mood['dominant']}'"
                    if mood.get("dominant")
                    else ""
                )
                + "."
            )
        if artists:
            parts.append(
                "Top artists: " + ", ".join(a["artist"] for a in artists[:5]) + "."
            )
        if genres:
            parts.append(
                "Top genres: " + ", ".join(g["genre"] for g in genres[:5]) + "."
            )
        if novelty is not None:
            parts.append(f"Discovery rate {novelty:.0%} of plays on tracks new to you.")
        if profile.get("diversity_score") is not None:
            parts.append(
                f"Artist diversity {profile['diversity_score']:.2f} (0 = one artist, 1 = flat)."
            )
        parts.append(f"Confidence {profile.get('confidence', 0):.2f}.")
        return " ".join(parts)

    @staticmethod
    def compose_snapshot_narrative(snapshot: dict[str, Any]) -> str:
        """Deterministic description of one period snapshot."""
        artists = snapshot.get("top_artists") or []
        genres = snapshot.get("top_genres") or []
        drift = snapshot.get("drift_score")
        text_parts = [
            f"{snapshot['plays']:,} plays / {snapshot['hours']} h across "
            f"{snapshot['distinct_artists']:,} artists."
        ]
        if artists:
            text_parts.append(
                "Top: " + ", ".join(a["artist"] for a in artists[:3]) + "."
            )
        if genres:
            text_parts.append(
                "Genres: " + ", ".join(g["genre"] for g in genres[:3]) + "."
            )
        if drift is not None:
            text_parts.append(f"Drift vs previous period {drift:.3f}.")
        return " ".join(text_parts)

    @classmethod
    def preferred_vector(
        cls, profile: dict[str, Any], normalised: bool = False
    ) -> Optional[list[float]]:
        """Build the 12-d preference vector the candidate search compares against.

        Slots mirror the stored vectors exactly — nine audio features followed by
        the modal key, mode and time signature.  With ``normalised=True`` the nine
        features are emitted in 0..1 (matching ``feature_vector_norm``, the space
        the HNSW index covers); otherwise they are raw (matching
        ``feature_vector``).
        """
        prefs = profile.get("feature_prefs") or {}
        values: list[float] = []
        for feature in FEATURE_COLUMNS:
            entry = prefs.get(feature) or {}
            value = entry.get("normalised") if normalised else entry.get("mean")
            if value is None:
                return None
            values.append(float(value))
        signature = (profile.get("metrics") or {}).get("modal_signature") or {}
        key_value = float(signature.get("key", 0))
        time_signature = float(signature.get("time_signature", 4))
        values.extend(
            [
                key_value / 11.0 if normalised else key_value,
                float(signature.get("mode", 1)),
                (time_signature - 3.0) / 4.0 if normalised else time_signature,
            ]
        )
        return values

    @classmethod
    def _feedback_partiality(
        cls, db: Session, window_days: int = 365
    ) -> tuple[set[int], dict[int, float]]:
        """Return ``(excluded track ids, per-artist explicit score in [-1, 1])``.

        Explicit signals are the listener's own words, so they outrank anything
        inferred from plays.  The artist score is the sum of signed weights that
        artist collected, divided by the strongest absolute score in the window
        so it always fits ``[-1, 1]``.

        Two kinds of track are excluded.  A track whose own weight sum is
        negative inside *window_days* is one; a track carrying
        :data:`~spotify_ai.services.feedback_service.DISMISS_SIGNAL` (roadmap
        ``E-8``'s "don't show me again") is the other, and that one is read
        **without** the window on purpose — a dismissal is a permanent no, so a
        later like does not buy the track back into the pool either.
        """
        artist_rows = db.execute(
            text(
                """
                SELECT artist_id, SUM(weight) AS score
                FROM app_feedback
                WHERE artist_id IS NOT NULL
                  AND created_at >= NOW() - (:window_days * INTERVAL '1 day')
                GROUP BY artist_id
                """
            ),
            {"window_days": window_days},
        ).all()
        track_rows = db.execute(
            text(
                """
                SELECT track_id
                FROM app_feedback
                WHERE track_id IS NOT NULL
                  AND (
                      created_at >= NOW() - (:window_days * INTERVAL '1 day')
                      OR signal = :dismiss_signal
                  )
                GROUP BY track_id
                HAVING SUM(weight) < 0 OR bool_or(signal = :dismiss_signal)
                """
            ),
            {"window_days": window_days, "dismiss_signal": DISMISS_SIGNAL},
        ).all()
        scores = {int(artist_id): float(score) for artist_id, score in artist_rows}
        peak = max((abs(value) for value in scores.values()), default=0.0)
        if peak:
            scores = {key: value / peak for key, value in scores.items()}
        return {int(track_id) for (track_id,) in track_rows}, scores

    @classmethod
    def rank_candidates(
        cls,
        db: Session,
        profile: dict[str, Any],
        limit: int = 25,
        pool: int = 400,
        exclude_recent_days: int = 30,
        feedback_window_days: int = 365,
    ) -> list[dict[str, Any]]:
        """Rank tracks by how close they sit to the learned taste profile.

        The shortlist comes from the HNSW cosine index on
        ``track_features.feature_vector_norm`` (normalised 12-d space, so the
        distance is meaningful).  The final ordering re-scores that shortlist
        with a normalised per-feature distance against the profile and blends in
        artist affinity, genre affinity and the listener's explicit feedback, so
        a name they love wins ties against pure acoustic closeness while a name
        they rated down loses them.  Tracks played within *exclude_recent_days*
        are left out to keep suggestions forward-looking.
        """
        normalised = cls.preferred_vector(profile, normalised=True)
        if normalised is None:
            return []
        disliked_tracks, feedback_scores = cls._feedback_partiality(
            db, window_days=feedback_window_days
        )
        prefs = {
            feature: (profile["feature_prefs"].get(feature) or {})
            for feature in FEATURE_COLUMNS
        }
        rows = (
            db.execute(
                text(
                    """
                SELECT t.id AS track_id, t.spotify_uri, t.name AS track, t.duration_ms,
                       ar.id AS artist_id, ar.name AS artist_name, ar.genres AS genres,
                       tf.danceability, tf.energy, tf.loudness, tf.speechiness,
                       tf.acousticness, tf.instrumentalness, tf.liveness, tf.valence, tf.tempo,
                       1 - (tf.feature_vector_norm <=> CAST(:vec AS vector)) AS similarity
                FROM track_features tf
                JOIN tracks t ON t.id = tf.track_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                WHERE tf.feature_vector_norm IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM listening_history lh
                      WHERE lh.track_id = t.id
                        AND lh.ts >= NOW() - (:exclude_recent_days * INTERVAL '1 day')
                  )
                ORDER BY tf.feature_vector_norm <=> CAST(:vec AS vector)
                LIMIT :limit
                """
                ),
                {
                    "limit": pool,
                    "exclude_recent_days": exclude_recent_days,
                    "vec": "[" + ",".join(f"{v:.4f}" for v in normalised) + "]",
                },
            )
            .mappings()
            .all()
        )

        weights = cls._affinity_weights(profile)
        ranked: list[dict[str, Any]] = []
        for row in rows:
            if row["track_id"] in disliked_tracks:
                continue
            ranked.append(
                cls._score_row(
                    row,
                    prefs=prefs,
                    weights=weights,
                    feedback_scores=feedback_scores,
                    lane="new_ground",
                )
            )
        ranked.sort(key=lambda item: item["affinity_score"], reverse=True)
        return ranked[:limit]

    @classmethod
    def _affinity_weights(
        cls, profile: dict[str, Any], artist_top_n: int = 30
    ) -> dict[str, Any]:
        """Normalised artist/genre affinity lookups used to score a row.

        Artists are capped at *artist_top_n* so the affinity term stays a
        top-of-library signal instead of drifting into the long tail.
        """
        artist_scores = {
            a["artist_id"]: float(a["score"])
            for a in (profile.get("artist_affinity") or [])[:artist_top_n]
            if a.get("artist_id") is not None
        }
        genre_scores = {
            g["genre"]: float(g["score"]) for g in (profile.get("genre_affinity") or [])
        }
        return {
            "artist_scores": artist_scores,
            "max_artist": max(artist_scores.values(), default=0.0),
            "genre_scores": genre_scores,
            "max_genre": max(genre_scores.values(), default=0.0),
        }

    @classmethod
    def _score_row(
        cls,
        row: Any,
        *,
        prefs: dict[str, Any],
        weights: dict[str, Any],
        feedback_scores: dict[int, float],
        lane: str = "new_ground",
    ) -> dict[str, Any]:
        """Score one candidate row into the shared ranked-candidate shape.

        Both lanes (fresh matches and familiar re-listens) go through here so
        their scores stay comparable and the UI can sort them together.
        """
        acoustic = cls._acoustic_match(prefs, row)
        artist_scores = weights["artist_scores"]
        max_artist = weights["max_artist"]
        genre_scores = weights["genre_scores"]
        max_genre = weights["max_genre"]
        artist_bonus = (
            artist_scores.get(row["artist_id"], 0.0) / max_artist if max_artist else 0.0
        )
        genre_hits: list[str] = []
        genre_bonus = 0.0
        if max_genre:
            hits = [
                (g, genre_scores.get(g, 0.0))
                for g in (row["genres"] or [])
                if g in genre_scores
            ]
            if hits:
                genre_hits = [g for g, _ in sorted(hits, key=lambda h: -h[1])]
                genre_bonus = max(score for _, score in hits) / max_genre
        explicit = (
            feedback_scores.get(row["artist_id"], 0.0) if row["artist_id"] else 0.0
        )
        score = 0.7 * acoustic + 0.2 * artist_bonus + 0.1 * genre_bonus + 0.2 * explicit
        return {
            "track_id": row["track_id"],
            "spotify_uri": row["spotify_uri"],
            "track": row["track"],
            "artist": row["artist_name"],
            "artist_id": row["artist_id"],
            "genres": list(row["genres"] or []),
            "genre_hits": genre_hits[:3],
            "similarity": round(float(row.get("similarity") or 0.0), 4),
            "acoustic_match": round(acoustic, 4),
            "artist_affinity": round(artist_bonus, 4),
            "genre_affinity": round(genre_bonus, 4),
            "explicit_signal": round(explicit, 4),
            "affinity_score": round(score, 4),
            "lane": lane,
            "reasons": cls._reasons(
                row["artist_name"], artist_bonus, genre_bonus, explicit, acoustic
            ),
        }

    @classmethod
    def familiar_candidates(
        cls,
        db: Session,
        profile: dict[str, Any],
        *,
        limit: int = 6,
        exclude_recent_days: int = 30,
        min_plays: int = 2,
        feedback_window_days: int = 365,
    ) -> list[dict[str, Any]]:
        """Return re-listen candidates from the listener's own top artists.

        The vector shortlist favours tracks that have never been played, which is
        good for discovery and bad for the feeling of being *known*: the names the
        listener returns to over and over are simply absent.  This lane brings
        them back — top-affinity artists only, nothing touched inside
        *exclude_recent_days*, so a suggestion is a genuine re-listen rather than
        something already playing.
        """
        normalised = cls.preferred_vector(profile, normalised=True)
        artist_scores = cls._affinity_weights(profile)["artist_scores"]
        if normalised is None or not artist_scores:
            return []
        disliked_tracks, feedback_scores = cls._feedback_partiality(
            db, window_days=feedback_window_days
        )
        rows = (
            db.execute(
                text(
                    """
                    SELECT t.id AS track_id, t.spotify_uri, t.name AS track,
                           ar.id AS artist_id, ar.name AS artist_name, ar.genres AS genres,
                           tf.danceability, tf.energy, tf.loudness, tf.speechiness,
                           tf.acousticness, tf.instrumentalness, tf.liveness, tf.valence, tf.tempo,
                           1 - (tf.feature_vector_norm <=> CAST(:vec AS vector)) AS similarity,
                           COUNT(lh.id) AS plays
                    FROM tracks t
                    JOIN artists ar ON ar.id = t.artist_id
                    JOIN track_features tf ON tf.track_id = t.id
                    JOIN listening_history lh ON lh.track_id = t.id
                    WHERE t.artist_id = ANY(:artist_ids)
                      AND tf.feature_vector_norm IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM listening_history rh
                          WHERE rh.track_id = t.id
                            AND rh.ts >= NOW() - (:exclude_recent_days * INTERVAL '1 day')
                      )
                    GROUP BY t.id, t.spotify_uri, t.name, ar.id, ar.name, ar.genres,
                             tf.danceability, tf.energy, tf.loudness, tf.speechiness,
                             tf.acousticness, tf.instrumentalness, tf.liveness,
                             tf.valence, tf.tempo, tf.feature_vector_norm
                    HAVING COUNT(lh.id) >= :min_plays
                    ORDER BY COUNT(lh.id) DESC
                    LIMIT :limit
                    """
                ),
                {
                    "artist_ids": list(artist_scores.keys()),
                    "exclude_recent_days": exclude_recent_days,
                    "min_plays": min_plays,
                    "limit": limit,
                    "vec": "[" + ",".join(f"{v:.4f}" for v in normalised) + "]",
                },
            )
            .mappings()
            .all()
        )
        prefs = {
            feature: (profile["feature_prefs"].get(feature) or {})
            for feature in FEATURE_COLUMNS
        }
        weights = cls._affinity_weights(profile)
        out: list[dict[str, Any]] = []
        for row in rows:
            if row["track_id"] in disliked_tracks:
                continue
            item = cls._score_row(
                row,
                prefs=prefs,
                weights=weights,
                feedback_scores=feedback_scores,
                lane="familiar",
            )
            item["plays"] = int(row["plays"] or 0)
            out.append(item)
        out.sort(key=lambda item: item["affinity_score"], reverse=True)
        return out

    @classmethod
    def _feature_span(cls, feature: str) -> float:
        """Raw width of a feature's scale, used to normalise its spread."""
        if feature == "loudness":
            return LOUDNESS_RANGE[1] - LOUDNESS_RANGE[0]
        if feature == "tempo":
            return TEMPO_RANGE[1] - TEMPO_RANGE[0]
        return 1.0

    @classmethod
    def _acoustic_match(cls, prefs: dict[str, Any], row: Any) -> float:
        """Return 1 - spread-weighted mean normalised distance to the profile.

        Each feature counts for as much as the listener is *picky* about it: a
        feature they keep in a narrow band (small normalised spread) is weighted
        1/(spread + floor), so the same deviation costs more there than on a
        feature they roam freely in.  Without that weighting every candidate in
        the normalised space scores ~0.99 and the ranking carries no signal.
        """
        weighted_sum = 0.0
        weight_total = 0.0
        for feature in FEATURE_COLUMNS:
            pref = prefs.get(feature)
            target = pref.get("normalised") if isinstance(pref, dict) else pref
            raw = row[feature]
            if target is None or raw is None:
                continue
            current = cls._normalise_feature(feature, raw)
            if current is None:
                continue
            spread = pref.get("std") if isinstance(pref, dict) else None
            span = cls._feature_span(feature)
            norm_spread = (float(spread) / span) if (spread and span) else 0.0
            weight = 1.0 / (norm_spread + ACOUSTIC_SPREAD_FLOOR)
            weighted_sum += weight * abs(float(target) - current)
            weight_total += weight
        if not weight_total:
            return 0.0
        return max(0.0, 1.0 - weighted_sum / weight_total)

    @staticmethod
    def _reasons(
        artist: str,
        artist_bonus: float,
        genre_bonus: float,
        explicit: float = 0.0,
        acoustic: float = 0.0,
    ) -> list[str]:
        """Human-readable rationale chips, each naming the number behind it.

        A chip is the shortest explanation the UI shows, so a chip that only
        asserts closeness ("acoustically close to your profile") is a vibe: it
        cannot be checked.  Every chip therefore carries the measured value the
        ranking actually used, and appears only once that value clears the
        threshold it quotes.
        """
        reasons = [f"acoustic match {round(acoustic * 100)}% of your profile"]
        if artist and artist_bonus > 0.5:
            reasons.append(
                f"you listen to {artist} a lot (artist affinity {artist_bonus:.2f})"
            )
        if genre_bonus > 0.5:
            reasons.append(
                f"matches your top genres (genre affinity {genre_bonus:.2f})"
            )
        if explicit > 0.3:
            reasons.append(
                f"your feedback on {artist} is positive (explicit score {explicit:+.2f})"
            )
        elif explicit < -0.3:
            reasons.append(
                f"you rated {artist} down before (explicit score {explicit:+.2f})"
            )
        return reasons
