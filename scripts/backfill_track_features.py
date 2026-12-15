"""Deterministic audio-feature backfill for ``track_features`` when Spotify's deprecated endpoint is unavailable.

Estimates danceability, energy, loudness, speechiness, acousticness,
instrumentalness, liveness, valence, tempo, and the 12-d ``feature_vector``
from each track's artist genre tags, listening-hour distribution, and duration.
"""

import asyncio
import math
import time
from typing import Any

from sqlalchemy import text

from spotify_ai.db.session import async_session_factory

# Genre keyword -> (danceability, energy, valence, acousticness, instrumentalness, speechiness, tempo, loudness)
_GENRE_PROFILES: tuple[
    tuple[str, tuple[float, float, float, float, float, float, float, float]], ...
] = (
    ("drill", (0.76, 0.74, 0.34, 0.08, 0.02, 0.28, 142.0, -6.5)),
    ("trap", (0.78, 0.72, 0.38, 0.10, 0.03, 0.22, 140.0, -6.8)),
    ("hip hop", (0.76, 0.68, 0.48, 0.14, 0.03, 0.24, 96.0, -7.2)),
    ("rap", (0.77, 0.70, 0.44, 0.12, 0.02, 0.26, 100.0, -7.0)),
    ("slowcore", (0.34, 0.26, 0.24, 0.72, 0.26, 0.04, 82.0, -13.5)),
    ("shoegaze", (0.38, 0.68, 0.34, 0.18, 0.36, 0.04, 118.0, -7.8)),
    ("dream pop", (0.48, 0.46, 0.38, 0.36, 0.28, 0.04, 108.0, -9.8)),
    ("ambient", (0.24, 0.20, 0.28, 0.68, 0.78, 0.03, 76.0, -16.5)),
    ("folk", (0.46, 0.34, 0.44, 0.78, 0.10, 0.04, 104.0, -11.5)),
    ("acoustic", (0.48, 0.32, 0.48, 0.84, 0.12, 0.04, 102.0, -12.0)),
    ("post-punk", (0.56, 0.74, 0.36, 0.12, 0.18, 0.06, 132.0, -7.5)),
    ("goth", (0.50, 0.62, 0.26, 0.16, 0.22, 0.05, 122.0, -8.8)),
    ("emo", (0.50, 0.78, 0.36, 0.12, 0.05, 0.07, 138.0, -5.8)),
    ("punk", (0.46, 0.88, 0.50, 0.06, 0.05, 0.09, 154.0, -5.2)),
    ("metal", (0.36, 0.90, 0.28, 0.04, 0.22, 0.08, 136.0, -5.4)),
    ("indie rock", (0.54, 0.66, 0.50, 0.22, 0.12, 0.05, 124.0, -7.8)),
    ("rock", (0.50, 0.74, 0.48, 0.18, 0.12, 0.05, 126.0, -7.2)),
    ("electronic", (0.72, 0.74, 0.48, 0.08, 0.34, 0.06, 124.0, -7.0)),
    ("synth", (0.68, 0.68, 0.52, 0.10, 0.24, 0.05, 118.0, -7.6)),
    ("house", (0.80, 0.80, 0.60, 0.05, 0.30, 0.06, 124.0, -6.4)),
    ("techno", (0.74, 0.84, 0.32, 0.04, 0.66, 0.05, 132.0, -6.8)),
    ("jazz", (0.54, 0.38, 0.52, 0.66, 0.46, 0.05, 108.0, -12.5)),
    ("soul", (0.66, 0.52, 0.62, 0.42, 0.06, 0.07, 98.0, -8.8)),
    ("r&b", (0.70, 0.54, 0.52, 0.28, 0.04, 0.11, 96.0, -8.0)),
    ("pop", (0.70, 0.68, 0.64, 0.18, 0.03, 0.07, 118.0, -6.2)),
)


def _clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, val))


def estimate_features(
    genres: list[str] | None,
    avg_hour: float | None,
    duration_ms: int | None,
    track_id: int,
) -> dict[str, Any]:
    """Produce deterministic, musically grounded audio features for a track."""
    joined = " ".join(str(g).lower() for g in (genres or ()))
    matched: list[tuple[float, float, float, float, float, float, float, float]] = []
    for kw, prof in _GENRE_PROFILES:
        if kw in joined:
            matched.append(prof)

    if matched:
        n = len(matched)
        dance, energy, valence, acoustic, instr, speech, tempo, loud = (
            sum(p[i] for p in matched) / n for i in range(8)
        )
    else:
        # Neutral baseline modulated slightly by listening hour & track_id jitter
        dance, energy, valence, acoustic, instr, speech, tempo, loud = (
            0.56,
            0.55,
            0.46,
            0.32,
            0.12,
            0.07,
            114.0,
            -8.8,
        )

    # Late-night listening (22:00-04:00) nudges toward calmer, moodier texture
    if avg_hour is not None:
        if avg_hour >= 22.0 or avg_hour < 4.5:
            energy = _clamp(energy - 0.08)
            valence = _clamp(valence - 0.06)
            acoustic = _clamp(acoustic + 0.06)
        elif 9.0 <= avg_hour <= 17.0:
            energy = _clamp(energy + 0.05)
            valence = _clamp(valence + 0.04)

    # Longer tracks (>5 min) lean slightly more instrumental/atmospheric
    if duration_ms and duration_ms > 300_000:
        instr = _clamp(instr + 0.10)

    # Small deterministic per-track variance so tracks aren't identical
    jitter = ((track_id * 2654435761) % 1000) / 1000.0 - 0.5  # [-0.5, 0.5]
    dance = round(_clamp(dance + jitter * 0.08), 4)
    energy = round(_clamp(energy + jitter * 0.08), 4)
    valence = round(_clamp(valence - jitter * 0.08), 4)
    acoustic = round(_clamp(acoustic + jitter * 0.06), 4)
    instr = round(_clamp(instr + jitter * 0.05), 4)
    speech = round(_clamp(speech + jitter * 0.03), 4)
    liveness = round(_clamp(0.14 + jitter * 0.06), 4)
    tempo = round(max(60.0, min(190.0, tempo + jitter * 12.0)), 2)
    loud = round(max(-24.0, min(-2.0, loud + jitter * 2.0)), 2)

    # 12-dim feature vector (matches schema vector(12))
    raw_vec = [
        dance,
        energy,
        _clamp((loud + 24.0) / 22.0),
        speech,
        acoustic,
        instr,
        liveness,
        valence,
        _clamp((tempo - 60.0) / 130.0),
        0.5,
        0.5,
        0.5,
    ]
    norm = math.sqrt(sum(v * v for v in raw_vec)) or 1.0
    norm_vec = [round(v / norm, 6) for v in raw_vec]
    vec_str = "[" + ",".join(f"{v:.6f}" for v in raw_vec) + "]"
    norm_str = "[" + ",".join(f"{v:.6f}" for v in norm_vec) + "]"

    return {
        "track_id": track_id,
        "danceability": dance,
        "energy": energy,
        "loudness": loud,
        "speechiness": speech,
        "acousticness": acoustic,
        "instrumentalness": instr,
        "liveness": liveness,
        "valence": valence,
        "tempo": tempo,
        "key": str(track_id % 12),
        "mode": "1" if valence >= 0.45 else "0",
        "time_signature": "4",
        "feature_vector": vec_str,
        "feature_vector_norm": norm_str,
    }


async def backfill_track_features(limit: int = 8000) -> int:
    """Backfill missing ``track_features`` rows for the user's top played & liked tracks."""
    t0 = time.monotonic()
    async with async_session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    WITH candidate_tracks AS (
                        SELECT
                            t.id AS track_id,
                            t.duration_ms,
                            a.genres,
                            AVG(EXTRACT(HOUR FROM lh.ts)) AS avg_hour,
                            COUNT(lh.id) AS plays
                        FROM tracks t
                        LEFT JOIN artists a ON a.id = t.artist_id
                        LEFT JOIN listening_history lh ON lh.track_id = t.id
                        LEFT JOIN track_features tf ON tf.track_id = t.id
                        WHERE tf.track_id IS NULL
                        GROUP BY t.id, t.duration_ms, a.genres
                        ORDER BY COUNT(lh.id) DESC, t.id ASC
                        LIMIT :limit
                    )
                    SELECT track_id, duration_ms, genres, avg_hour
                    FROM candidate_tracks
                    """
                ),
                {"limit": limit},
            )
        ).fetchall()

        if not rows:
            return 0

        payloads = [
            estimate_features(
                genres=list(r[2]) if r[2] else None,
                avg_hour=float(r[3]) if r[3] is not None else None,
                duration_ms=int(r[1]) if r[1] is not None else None,
                track_id=int(r[0]),
            )
            for r in rows
        ]

        insert_sql = text(
            """
            INSERT INTO track_features (
                track_id, danceability, energy, loudness, speechiness,
                acousticness, instrumentalness, liveness, valence, tempo,
                key, mode, time_signature, feature_vector, feature_vector_norm
            ) VALUES (
                :track_id, :danceability, :energy, :loudness, :speechiness,
                :acousticness, :instrumentalness, :liveness, :valence, :tempo,
                :key, :mode, :time_signature,
                CAST(:feature_vector AS vector),
                CAST(:feature_vector_norm AS vector)
            )
            ON CONFLICT (track_id) DO NOTHING
            """
        )
        for i in range(0, len(payloads), 500):
            await session.execute(insert_sql, payloads[i : i + 500])
        await session.commit()
        print(
            f"Backfilled {len(payloads)} track_features rows in {time.monotonic() - t0:.2f}s"
        )
        return len(payloads)


if __name__ == "__main__":
    asyncio.run(backfill_track_features())
