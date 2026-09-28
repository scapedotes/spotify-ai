"""Insight analyses over the listening history.

Four questions the dashboards could not answer before, each computed from the
stored plays rather than from an LLM's recollection:

* **mood journey** — how the valence/energy mix moved month by month;
* **listening sessions** — real sessions (plays grouped by a gap threshold),
  with their length distribution, the tracks that tend to open them, and one
  session's own plays in order;
* **vibe search** — free-text search over the 128-d semantic vibe space, so
  "rainy night drive" can find tracks that were never tagged with those words;
* **taste drift** — the per-period drift series the learning engine already
  computes, with the genre and artist moves that explain it.

**What a session is (roadmap C-10).** A play list is cut into sessions by one
rule: order the plays by ``ts`` and start a new session whenever the pause before
a play is **strictly longer** than a gap threshold — so a pause of exactly the
threshold stays inside the current session, and the boundary belongs to the
session that is already running.  The threshold is
:data:`SESSION_GAP_MINUTES` (30 minutes) by default and is configurable:

* deployment-wide, with ``LISTENING_SESSION_GAP_MINUTES``
  (:func:`configured_gap_minutes` reads it, and it is what the routes default to);
* per request, with ``?gap_minutes=`` on ``/api/insights/sessions``,
  ``/api/insights/session`` and the ``/insights/session`` page (5…240 minutes).

The rule itself is written once, in SQL, as
:data:`spotify_ai.db.queries.SESSION_ISLAND_CTES` — the summary, the openers and
one session's plays all interpolate it, so they cannot disagree about where a
session ends.  ``docs/sessions.md`` is the definition of record, and
``tests/test_listening_sessions.py`` pins the boundary (both sides of it, and
against the live database).

Every helper takes a sync session because the queries are plain SQL; the route
layer runs them in a worker thread.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from spotify_ai.analytics.cursor import encode_session_address
from spotify_ai.db.queries import SESSION_ISLAND_CTES, get_session_plays

logger = logging.getLogger(__name__)

#: A pause longer than this ends one session and starts the next.  The
#: *documented* default for :data:`spotify_ai.db.queries.SESSION_ISLAND_CTES`;
#: ``LISTENING_SESSION_GAP_MINUTES`` overrides it per deployment and
#: ``?gap_minutes=`` per request (see ``docs/sessions.md``).
SESSION_GAP_MINUTES = 30

#: How many plays one session's detail page lists.  A session is a sitting, not
#: a lifetime: the longest one in the dataset so far holds 145 plays, so this is
#: an upper bound that also bounds the query.
SESSION_PLAYS_LIMIT = 500

#: How many sessions the summary lists as its longest — the list the insight
#: card renders as links into the detail page (C-10's "longest sessions").
SESSION_LEADERBOARD_SIZE = 5

#: The range a caller may ask the threshold to be.  Both bounds are real: a
#: 1-minute gap cuts every pause into its own session and a 240-minute one calls
#: an afternoon one session, so the definition is only meaningful in between.
#: The routes and the page all validate against these two, rather than each
#: repeating the numbers (see ``docs/sessions.md``).
SESSION_GAP_FLOOR = 5
SESSION_GAP_CEILING = 240

#: The four quadrants used by the taste profile's mood mix.
MOODS = ("happy", "calm", "intense", "melancholy")


def configured_gap_minutes() -> int:
    """The deployment's session gap: ``LISTENING_SESSION_GAP_MINUTES``, else 30.

    Read through :class:`~spotify_ai.config.settings.Settings` rather than
    restated, so the environment variable and the constant cannot drift apart:
    ``tests/test_listening_sessions.py`` asserts the setting's default is
    :data:`SESSION_GAP_MINUTES` and that the routes default to *this* function.
    """
    from spotify_ai.config.settings import Settings

    return Settings().listening_session_gap_minutes


def _as_instant(value: datetime | str) -> datetime:
    """Normalise a session's start instant for the ``timestamptz`` bind.

    Accepts what the page's URL carries (an ISO 8601 string) and what a route
    has already parsed (a ``datetime``).  A string that is not ISO 8601 raises
    ``ValueError`` — the caller's problem, and the route turns it into a 422
    before it ever reaches here.  A naive instant is read as UTC, explicitly,
    because that is what every producer of this value writes.
    """
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _share(value: Any, total: float) -> float:
    """Return ``value/total`` as a rounded share, or 0.0 when total is zero."""
    if not total or value is None:
        return 0.0
    return round(float(value) / total, 4)


def _dominant(record: dict[str, Any]) -> Optional[str]:
    """Return the quadrant with the largest share in *record*."""
    shares = {mood: record.get(mood) or 0.0 for mood in MOODS}
    if not any(shares.values()):
        return None
    return max(shares, key=lambda key: shares[key])


def _session_brief(session: dict[str, Any]) -> dict[str, Any]:
    """One session row as the UI's link target: its start, length and size.

    ``started_at`` is the session's identifier *and* its address — the detail
    page and ``/api/insights/session`` are asked for it with ``?session=``, so
    this is the one field the summary cannot round to a friendlier form.  It is
    handed out as the opaque token :func:`encode_session_address` mints, with the
    instant beside it for a reader and for a caller that wants to compare.
    """
    started = session.get("started_at")
    ended = session.get("ended_at")
    return {
        "address": encode_session_address(started) if started else None,
        "started_at": started.isoformat() if started else None,
        "ended_at": ended.isoformat() if ended else None,
        "minutes": round(float(session.get("minutes") or 0.0), 1),
        "tracks": int(session.get("tracks") or 0),
    }


def summarise_sessions(
    sessions: list[dict[str, Any]], *, gap_minutes: int = SESSION_GAP_MINUTES
) -> dict[str, Any]:
    """Aggregate raw session rows into the numbers the UI reports.

    Args:
        sessions: Rows of ``{started_at, ended_at, tracks, minutes}``.
        gap_minutes: The threshold that defined the sessions (echoed back).

    Returns:
        Counts, averages, the longest session, the busiest starting hour, and
        ``longest_sessions`` — the top :data:`SESSION_LEADERBOARD_SIZE` by
        length, each carrying the ``started_at`` the detail page is asked for
        (C-10's "longest sessions", and the links into it).
    """
    if not sessions:
        return {
            "sessions": 0,
            "gap_minutes": gap_minutes,
            "avg_minutes": 0.0,
            "avg_tracks": 0.0,
            "longest": None,
            "longest_sessions": [],
            "busiest_hour": None,
            "by_hour": {},
        }

    minutes = [float(s.get("minutes") or 0.0) for s in sessions]
    tracks = [int(s.get("tracks") or 0) for s in sessions]
    by_hour: dict[int, int] = {}
    for session in sessions:
        started = session.get("started_at")
        if started is None:
            continue
        hour = started.hour
        by_hour[hour] = by_hour.get(hour, 0) + 1

    by_length = sorted(
        sessions, key=lambda s: float(s.get("minutes") or 0.0), reverse=True
    )
    longest = by_length[0]
    return {
        "sessions": len(sessions),
        "gap_minutes": gap_minutes,
        "avg_minutes": round(sum(minutes) / len(minutes), 1),
        "avg_tracks": round(sum(tracks) / len(tracks), 1),
        "total_hours": round(sum(minutes) / 60.0, 1),
        "longest": _session_brief(longest),
        "longest_sessions": [
            _session_brief(s) for s in by_length[:SESSION_LEADERBOARD_SIZE]
        ],
        "busiest_hour": max(by_hour, key=lambda hour: by_hour[hour])
        if by_hour
        else None,
        "by_hour": {str(hour): count for hour, count in sorted(by_hour.items())},
    }


class InsightService:
    """Read-only analyses that feed the insight pages and the chat."""

    # ── Mood journey ──────────────────────────────────────────────────────

    @classmethod
    def mood_journey(cls, db: Session, months: int = 18) -> list[dict[str, Any]]:
        """Return the per-month valence/energy mix, oldest first.

        Shares are computed over plays (not weighted by recency) so a month
        reads as what was actually on, and months with no feature coverage are
        skipped instead of reported as empty.
        """
        rows = (
            db.execute(
                text(
                    """
                    SELECT DATE_TRUNC('month', lh.ts) AS month,
                           COUNT(*) AS plays,
                           COUNT(*) FILTER (WHERE tf.valence >= 0.5 AND tf.energy >= 0.5) AS happy,
                           COUNT(*) FILTER (WHERE tf.valence >= 0.5 AND tf.energy < 0.5) AS calm,
                           COUNT(*) FILTER (WHERE tf.valence < 0.5 AND tf.energy >= 0.5) AS intense,
                           COUNT(*) FILTER (WHERE tf.valence < 0.5 AND tf.energy < 0.5) AS melancholy
                    FROM listening_history lh
                    JOIN track_features tf ON tf.track_id = lh.track_id
                    WHERE lh.ts >= NOW() - (:months * INTERVAL '1 month')
                      AND tf.valence IS NOT NULL
                      AND tf.energy IS NOT NULL
                    GROUP BY 1
                    ORDER BY 1
                    """
                ),
                {"months": months},
            )
            .mappings()
            .all()
        )
        journey: list[dict[str, Any]] = []
        for row in rows:
            total = float(row["plays"] or 0)
            record: dict[str, Any] = {
                "month": row["month"].date().isoformat() if row["month"] else None,
                "plays": int(row["plays"] or 0),
            }
            for mood in MOODS:
                record[mood] = _share(row[mood], total)
            record["dominant"] = _dominant(record)
            journey.append(record)
        return journey

    # ── Sessions ──────────────────────────────────────────────────────────

    @classmethod
    def sessions(
        cls, db: Session, days: int = 90, gap_minutes: int = SESSION_GAP_MINUTES
    ) -> dict[str, Any]:
        """Return session analytics for the last *days* of listening.

        The sessions themselves are cut by
        :data:`spotify_ai.db.queries.SESSION_ISLAND_CTES` — the one statement of
        the gap rule — and aggregated here into the numbers the card shows.  The
        summary also carries ``longest_sessions``: the same rows ordered by
        length, each with the ``started_at`` that addresses it on the detail
        page, which is how the summary links into C-10's per-session view.
        """
        rows = (
            db.execute(
                text(
                    f"""
                    WITH {SESSION_ISLAND_CTES}
                    SELECT session_id, MIN(ts) AS started_at, MAX(ts) AS ended_at,
                           COUNT(*) AS tracks,
                           EXTRACT(EPOCH FROM (MAX(ts) - MIN(ts))) / 60.0 AS minutes
                    FROM numbered
                    GROUP BY session_id
                    ORDER BY started_at
                    """
                ),
                {"days": days, "gap_minutes": gap_minutes},
            )
            .mappings()
            .all()
        )
        summary = summarise_sessions(
            [dict(row) for row in rows], gap_minutes=gap_minutes
        )
        summary["days"] = days
        summary["openers"] = cls.session_openers(db, days=days, gap_minutes=gap_minutes)
        return summary

    @classmethod
    def session_openers(
        cls,
        db: Session,
        days: int = 90,
        gap_minutes: int = SESSION_GAP_MINUTES,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Return the tracks that most often start a listening session.

        An *opener* is a session's first play, which is the same "starts" flag
        the island CTE computes — so the openers a session is credited with and
        the session the detail page lists are delimited by one rule.
        """
        rows = (
            db.execute(
                text(
                    f"""
                    WITH {SESSION_ISLAND_CTES},
                    session_starts AS (
                        SELECT DISTINCT ON (session_id) session_id, track_id
                        FROM numbered
                        ORDER BY session_id, ts, id
                    )
                    SELECT t.name AS track, ar.name AS artist,
                           COUNT(*) AS openings
                    FROM session_starts s
                    JOIN tracks t ON t.id = s.track_id
                    LEFT JOIN artists ar ON ar.id = t.artist_id
                    GROUP BY t.name, ar.name
                    ORDER BY COUNT(*) DESC, t.name
                    LIMIT :limit
                    """
                ),
                {"days": days, "gap_minutes": gap_minutes, "limit": limit},
            )
            .mappings()
            .all()
        )
        return [
            {
                "track": row["track"],
                "artist": row["artist"],
                "openings": int(row["openings"] or 0),
            }
            for row in rows
        ]

    @classmethod
    def session_detail(
        cls,
        db: Session,
        started_at: datetime | str,
        days: int = 90,
        gap_minutes: int = SESSION_GAP_MINUTES,
        limit: int = SESSION_PLAYS_LIMIT,
    ) -> Optional[dict[str, Any]]:
        """One listening session: its plays in order, and what was repeated (C-10).

        ``None`` means "no session starts at that instant inside this window" and
        only that — the page answers 404 for it.  The session is addressed by its
        start instant, the value the summary lists and the URL carries.

        The window is re-derived here rather than passed in as a session id: the
        islands are a function of ``(window, gap)``, and a session's own start
        instant is the only identifier that survives a link.  It also means an
        out-of-window link degrades to *no such session* instead of silently
        naming a different one.

        Returns:
            ``gap_minutes``/``days`` (echoed — the page states which definition
            it is showing), the session's ``started_at``/``ended_at``/``minutes``/
            ``plays``, ``tracks`` — the ordered plays, each carrying its own
            ``played_at`` and how often that track was played inside the session
            — and ``repeats``: the tracks played more than once, most-played
            first, which is the "what gets repeated inside one" half of the item.
        """
        instant = _as_instant(started_at)
        rows = (
            db.execute(
                get_session_plays(),
                {
                    "started_at": instant,
                    "days": days,
                    "gap_minutes": gap_minutes,
                    "limit": limit,
                },
            )
            .mappings()
            .all()
        )
        if not rows:
            return None

        started = rows[0]["session_started_at"]
        ended = rows[0]["session_ended_at"]
        tracks: list[dict[str, Any]] = []
        repeats: list[dict[str, Any]] = []
        seen_repeats: set[Any] = set()
        for row in rows:
            plays_in_session = int(row["repeats_in_session"] or 1)
            tracks.append(
                {
                    "play_id": int(row["play_id"]),
                    "played_at": row["observed_at"].isoformat(),
                    "track_id": int(row["track_id"]),
                    "name": row["name"],
                    "artist_name": row["artist_name"],
                    "spotify_uri": row["spotify_uri"],
                    "duration_ms": row["duration_ms"],
                    "ms_played": int(row["ms_played"] or 0),
                    "skipped": row["skipped"],
                    "plays_in_session": plays_in_session,
                }
            )
            if plays_in_session > 1 and row["track_id"] not in seen_repeats:
                seen_repeats.add(row["track_id"])
                repeats.append(
                    {
                        "track_id": int(row["track_id"]),
                        "name": row["name"],
                        "artist_name": row["artist_name"],
                        "plays": plays_in_session,
                    }
                )
        repeats.sort(key=lambda item: (-item["plays"], item["name"]))

        minutes = (ended - started).total_seconds() / 60.0
        return {
            "started_at": started.isoformat(),
            "ended_at": ended.isoformat(),
            "minutes": round(minutes, 1),
            "plays": int(rows[0]["session_plays"] or len(tracks)),
            "tracks_listed": len(tracks),
            "distinct_tracks": len({t["track_id"] for t in tracks}),
            "gap_minutes": gap_minutes,
            "days": days,
            "tracks": tracks,
            "repeats": repeats,
        }

    # ── Drift ─────────────────────────────────────────────────────────────

    @classmethod
    def drift_series(cls, db: Session, limit: int = 24) -> dict[str, Any]:
        """Return the stored per-period drift series with its biggest movers."""
        rows = (
            db.execute(
                text(
                    """
                    SELECT period_start, period_end, plays, hours, distinct_artists,
                           top_genres, top_artists, drift_score, narrative
                    FROM taste_snapshots
                    ORDER BY period_start DESC
                    LIMIT :limit
                    """
                ),
                {"limit": limit},
            )
            .mappings()
            .all()
        )
        series: list[dict[str, Any]] = []
        for row in rows:
            series.append(
                {
                    "period_start": row["period_start"].isoformat()
                    if row["period_start"]
                    else None,
                    "plays": int(row["plays"] or 0),
                    "hours": round(float(row["hours"] or 0.0), 1),
                    "distinct_artists": int(row["distinct_artists"] or 0),
                    "drift": round(float(row["drift_score"] or 0.0), 4),
                    "top_genres": (row["top_genres"] or [])[:3],
                    "top_artists": (row["top_artists"] or [])[:3],
                }
            )
        series.reverse()
        drifts = [item["drift"] for item in series]
        return {
            "periods": len(series),
            "series": series,
            "mean_drift": round(sum(drifts) / len(drifts), 4) if drifts else None,
            "peak": max(series, key=lambda item: item["drift"]) if series else None,
        }

    # ── Vibe search ───────────────────────────────────────────────────────

    @classmethod
    async def vibe_search(
        cls, db: Any, query: str, limit: int = 10, min_similarity: float = 0.0
    ) -> dict[str, Any]:
        """Search the semantic vibe space with free text.

        The query is embedded into the same 128-d space the tracks live in (the
        background rail), then ordered by cosine distance, so the search finds
        tracks that *feel* like the query without sharing a single word with it.
        """
        from spotify_ai.enrichment.vibe_vector_service import VibeVectorService

        service = VibeVectorService()
        vector = await service._generate_vector(f"Vibe description: {query}")
        if vector is None:
            return {
                "query": query,
                "status": "embedding_failed",
                "items": [],
                "detail": "Could not embed the query — the background LLM rail is unavailable.",
            }
        vector_str = "[" + ",".join(f"{value:.6f}" for value in vector) + "]"
        rows = (
            (
                await db.execute(
                    text(
                        """
                    SELECT t.name AS track, t.spotify_uri, ar.name AS artist,
                           t.lyrical_sentiment_score,
                           1 - (svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))) AS similarity
                    FROM semantic_vibe_vectors svv
                    JOIN tracks t ON t.id = svv.track_id
                    LEFT JOIN artists ar ON ar.id = t.artist_id
                    WHERE 1 - (svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))) >= :min_similarity
                    ORDER BY svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))
                    LIMIT :limit
                    """
                    ),
                    {
                        "vec": vector_str,
                        "limit": limit,
                        "min_similarity": min_similarity,
                    },
                )
            )
            .mappings()
            .all()
        )
        return {
            "query": query,
            "status": "ok",
            "generated_at": datetime.now(UTC).isoformat(),
            "items": [
                {
                    "track": row["track"],
                    "artist": row["artist"],
                    "spotify_uri": row["spotify_uri"],
                    "sentiment": row["lyrical_sentiment_score"],
                    "similarity": round(float(row["similarity"] or 0.0), 4),
                }
                for row in rows
            ],
        }
