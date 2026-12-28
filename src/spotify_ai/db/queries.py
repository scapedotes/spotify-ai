"""Raw SQL queries for analytics materialised views and base tables.

All functions return ``sqlalchemy.TextClause`` objects that can be executed
against an async (or sync) connection.  Callers pass bound parameters via
``session.execute(stmt, params)`` or ``conn.execute(stmt, params)``.

Queries are written to match the *actual* RDS schema (verified 2026-07):
- ``tracks.artist_id`` points directly to ``artists.id`` (no join table)
- ``listening_history`` has ``skipped`` boolean (not reason_end='fwd')
- Materialised views use their real column names (see docstrings)
"""

import inspect
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.core.type_utils import safe_float, safe_str

#: What "recent" means when the caller binds no ``:data_anchor``.  Trailing-window
#: queries must anchor on the *data*, not the wall clock: this dataset stops in
#: the past, so anchoring on ``CURRENT_DATE`` answers "the last 30 days" with
#: nothing at all (KI-006).  ``anchor_play`` is its own alias, so the subquery is
#: uncorrelated and legal in every query below.
_ANCHOR_TS = "(SELECT MAX(anchor_play.ts) FROM listening_history anchor_play)"
_ANCHOR_DATE = (
    "(SELECT MAX(CAST(anchor_play.ts AS DATE)) FROM listening_history anchor_play)"
)

#: The window a period-aware leaderboard names in its own SQL travels on the row
#: as well as in the predicate, so a caller can assert which window a number came
#: from without re-reading the request (C-2's evidence requirement).
_PERIOD_DAYS_COLUMN = ":period_days AS period_days"


def _trailing_window() -> str:
    """The ``WHERE`` clause naming the window: an exact *period_days* calendar window.

    The three period-aware leaderboards share this one expression.  A surface
    rendering "7d" and a surface rendering "1y" therefore get their numbers from
    *different SQL*, never from one global aggregate with a different label on it.
    That is the fix for C-2's caveat: ``artist_affinity`` is a global rolling
    matview with no period dimension, so it cannot answer a window at all and is
    deliberately not read by these queries.

    The window is exact calendar days ending on the data anchor:
    ``[anchor_date - (N - 1), anchor_date]`` — the same window
    :func:`spotify_ai.analytics.date_windows.trailing_window_bounds` and the
    KPI range query use, so a 30-day KPI card and the 30-day trend can never
    disagree by one day (the 987-vs-1017 off-by-one).
    """
    anchor_date = f"COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})"
    return (
        f"{anchor_date} - INTERVAL '1' DAY * :period_days + INTERVAL '1' DAY "
        f"AND lh.ts < {anchor_date} + INTERVAL '1' DAY"
    )


def _trailing_date_window(column: str, days_param: str = "days") -> str:
    """Shared SQL predicate for an exact *N*-calendar-day window on *column*.

    ``column >= anchor - (N - 1)`` and ``column <= anchor`` inclusive.  ``column``
    may be a date column (``day``) or a ``CAST(ts AS DATE)`` expression.
    """
    anchor_date = f"COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})"
    return (
        f"{column} >= {anchor_date} - INTERVAL '1' DAY * (:{days_param} - 1) "
        f"AND {column} <= {anchor_date}"
    )


# ---------------------------------------------------------------------------
# Top artists
# ---------------------------------------------------------------------------


def get_top_artists(period_days: int = 30, limit: int = 20) -> TextClause:
    """Return top artists by play count over the trailing *period_days*.

    ``genre_hint`` carries the artist's first few genre tags (comma-separated),
    or NULL when the artist has no synced genres — the leaderboard renders it
    under the artist name, so it has to be selected here rather than defaulted
    to NULL by the service.

    ``artist_id`` is the ``artists.id`` the row is counted on, which is what a
    row needs to link to that artist's own page (C-6).  Multiple records with the
    same name (differing only in casing or whitespace) are deduplicated by grouping
    by LOWER(TRIM(a.name)) with summed plays and hours.
    """
    return text(
        f"""
        WITH ranked_artists AS (
            SELECT
                a.id                                     AS id,
                a.name                                   AS name,
                a.genres                                 AS genres,
                COUNT(DISTINCT lh.id)                    AS plays,
                COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours,
                NULLIF(
                    (
                        SELECT string_agg(g, ', ')
                        FROM (
                            SELECT jsonb_array_elements_text(a.genres) AS g
                            LIMIT 3
                        ) AS first_genres
                    ),
                    ''
                )                                        AS genre_hint
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            JOIN artists a ON a.id = t.artist_id
            WHERE lh.ts >= {_trailing_window()}
            GROUP BY a.id, a.name, a.genres
        )
        SELECT
            MIN(a.id)                                AS artist_id,
            MIN(TRIM(a.name))                        AS name,
            SUM(a.plays)                             AS plays,
            SUM(a.hours)                             AS hours,
            (ARRAY_AGG(a.genre_hint) FILTER (WHERE a.genre_hint IS NOT NULL))[1] AS genre_hint,
            {_PERIOD_DAYS_COLUMN}
        FROM ranked_artists a
        GROUP BY LOWER(TRIM(a.name))
        ORDER BY plays DESC
        LIMIT :limit
        """
    ).bindparams(period_days=period_days, limit=limit, data_anchor=None)


# ---------------------------------------------------------------------------
# One artist (C-6 — the page a leaderboard row links to)
# ---------------------------------------------------------------------------

#: How many of an artist's own tracks its page lists for the selected window.
ARTIST_CONTEXT_TRACK_LIMIT = 10

#: The artist's genre tags as one comma-separated string, ordered so the same
#: artist renders the same tags in the same order on every request.  ``COALESCE``
#: keeps the set-returning function legal for an artist whose ``genres`` is NULL.
_ARTIST_GENRE_LIST = (
    "(SELECT string_agg(g.genre, ', ' ORDER BY g.genre) "
    "FROM jsonb_array_elements_text(COALESCE(a.genres, '[]'::jsonb)) AS g(genre))"
)


def get_artist_header(artist_id: int) -> TextClause:
    """One artist's identity and all-time play summary — the page's heading.

    ``total_plays`` is every play of any of the artist's tracks, all time, not a
    window: the leaderboard row that links here is a windowed number, but the
    question *"how much have I played this artist"* is answered all time (the
    same split :func:`get_track_header` makes).  The windowed numbers arrive from
    :func:`get_artist_window`, which names its window in its own SQL.

    The lifetime aggregate is one ``LEFT JOIN LATERAL`` rather than three
    correlated subqueries, so an artist with no plays still returns exactly one
    row (``total_plays = 0``) instead of vanishing.
    """
    return text(
        f"""
        SELECT
            a.id                        AS artist_id,
            a.name                      AS name,
            a.spotify_uri               AS spotify_uri,
            a.spotify_id                AS spotify_id,
            {_ARTIST_GENRE_LIST}        AS genres,
            COALESCE(lifetime.plays, 0) AS total_plays,
            lifetime.first_played_at    AS first_played_at,
            lifetime.last_played_at     AS last_played_at
        FROM artists a
        LEFT JOIN LATERAL (
            SELECT
                COUNT(*)    AS plays,
                MIN(lh.ts)  AS first_played_at,
                MAX(lh.ts)  AS last_played_at
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            WHERE t.artist_id = a.id
        ) AS lifetime ON TRUE
        WHERE a.id = :artist_id
        """
    ).bindparams(artist_id=int(artist_id))


def get_artist_window(artist_id: int, period_days: int = 30) -> TextClause:
    """One artist's plays, hours and distinct tracks over the trailing window.

    Names its window with the same expression the three period-aware
    leaderboards share (:func:`_trailing_window`) and carries it on the row, so
    the artist page's numbers are counted over the window its heading states
    (C-6, and the C-2 rule the leaderboards already follow).
    """
    return text(
        f"""
        SELECT
            COUNT(*)                    AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours,
            COUNT(DISTINCT lh.track_id) AS tracks,
            {_PERIOD_DAYS_COLUMN}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        WHERE t.artist_id = :artist_id
          AND lh.ts >= {_trailing_window()}
        """
    ).bindparams(period_days=period_days, artist_id=int(artist_id), data_anchor=None)


def get_artist_top_tracks(
    artist_id: int, period_days: int = 30, limit: int = 10
) -> TextClause:
    """The artist's own most-played tracks over the trailing *period_days*.

    The same projection as :func:`get_top_tracks` narrowed to one artist, plus
    ``t.id`` so a row can open our own track page (C-5) exactly as a history row
    does.  Counted over the window the caller named, and the window travels on
    the row.
    """
    return text(
        f"""
        SELECT
            t.id                  AS track_id,
            t.name                AS name,
            t.spotify_uri         AS spotify_uri,
            COUNT(*)              AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours,
            {_PERIOD_DAYS_COLUMN}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        WHERE t.artist_id = :artist_id
          AND lh.ts >= {_trailing_window()}
        GROUP BY t.id, t.name, t.spotify_uri
        ORDER BY plays DESC, t.name ASC
        LIMIT :limit
        """
    ).bindparams(
        period_days=period_days,
        artist_id=int(artist_id),
        limit=limit,
        data_anchor=None,
    )


# ---------------------------------------------------------------------------
# Top tracks
# ---------------------------------------------------------------------------


def get_top_tracks(period_days: int = 30, limit: int = 20) -> TextClause:
    """Return top tracks by play count over the trailing *period_days*.

    Carries ``t.spotify_uri`` so the server-rendered track lists can build the
    official deep link (KI-027): the row's Spotify action must be
    ``open.spotify.com/track/<id>``, and the id lives on the track row, not in
    the aggregate.
    """
    return text(
        f"""
        SELECT
            t.name,
            a.name                AS artist_name,
            t.spotify_uri,
            COUNT(*)              AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours,
            {_PERIOD_DAYS_COLUMN}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        JOIN artists a ON a.id = t.artist_id
        WHERE lh.ts >= {_trailing_window()}
        GROUP BY t.id, t.name, a.name, t.spotify_uri
        ORDER BY plays DESC
        LIMIT :limit
        """
    ).bindparams(period_days=period_days, limit=limit, data_anchor=None)


# ---------------------------------------------------------------------------
# Listening stats (range)
# ---------------------------------------------------------------------------


def get_listening_stats_daily() -> TextClause:
    """Aggregate daily plays and hours from the ``daily_listening`` view.

    Returns one row per date (pre-aggregated across platforms).
    Columns: day, plays, hours_listened, unique_tracks, skip_rate
    """
    return text(
        """
        SELECT
            day                                          AS listen_date,
            plays                                        AS total_plays,
            hours_listened                               AS total_hours
        FROM daily_listening
        WHERE day >= CAST(:from_date AS date) AND day <= CAST(:to_date AS date)
        ORDER BY day
        """
    )


def get_unique_counts_range() -> TextClause:
    """Return unique artists, unique tracks, and fallback play/hour totals for a date range."""
    return text(
        """
        SELECT
            COUNT(DISTINCT t.artist_id) AS unique_artists,
            COUNT(DISTINCT lh.track_id) AS unique_tracks,
            COUNT(*) AS fallback_plays,
            COALESCE(SUM(lh.ms_played) / 3600000.0, 0.0) AS fallback_hours
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        WHERE CAST(lh.ts AS DATE) >= CAST(:from_date AS DATE)
          AND CAST(lh.ts AS DATE) <= CAST(:to_date AS DATE)
        """
    )


# ---------------------------------------------------------------------------
# Genre distribution (from artists.genres — the Spotify genre-sync column)
# ---------------------------------------------------------------------------


def get_genre_distribution(period_days: int = 30) -> TextClause:
    """Return the most-played genres for the last *period_days*.

    Genres live per artist as a JSONB array (populated by the ingest genre sync),
    so a play contributes to every genre its artist carries. Only artists with
    synced genres can contribute; the ingest job fills them in by play volume, so
    coverage grows over time rather than blocking the chart.

    The window is named here, the same way the two leaderboards name theirs — it
    used to be ``NOW()``, which answered a trailing window against the wall clock
    and so returned nothing at all for this dataset (it stops in the past), or a
    window that disagreed with the card beside it (KI-006).
    """
    return text(
        f"""
        SELECT g.genre AS genre, COUNT(*) AS plays,
               COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours,
               {_PERIOD_DAYS_COLUMN}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        JOIN artists a ON a.id = t.artist_id
        CROSS JOIN LATERAL jsonb_array_elements_text(a.genres) AS g(genre)
        WHERE lh.ts >= {_trailing_window()}
        GROUP BY g.genre
        ORDER BY plays DESC
        LIMIT 20
        """
    ).bindparams(period_days=period_days, data_anchor=None)


# ---------------------------------------------------------------------------
# Mood map (C-3): every feature-bearing track in the period, one point each
# ---------------------------------------------------------------------------

#: The four named valence/energy quadrants, in the order the map renders them.
#: The cut is ``0.5`` on both axes — the same cut ``services.recommend_service.
#: mood_of`` and the taste profile's mood mix use — so a track can only ever be
#: in one named quadrant and the four counts are exhaustive over the tracks that
#: have usable features.  The names are the roadmap's, not the older internal
#: happy/calm/intense/melancholy labels: Happy is the top-right, Angry the
#: top-left, Sad the bottom-left and Chill the bottom-right.
MOOD_QUADRANTS: tuple[str, ...] = ("Happy", "Angry", "Sad", "Chill")

#: The one expression that names a track's quadrant.  It is written once and
#: reused, so the SQL that counts a quadrant and the SQL that labels a point can
#: never disagree.  ``ELSE 'Chill'`` is only reachable for a non-NULL pair with
#: ``valence >= 0.5 and energy < 0.5`` because both columns are filtered NOT NULL
#: below — a NULL pair would otherwise fall through to the ELSE and be silently
#: counted as a mood, which is exactly what C-3 forbids.
_QUADRANT_CASE = (
    "CASE WHEN tf.valence >= 0.5 AND tf.energy >= 0.5 THEN 'Happy' "
    "WHEN tf.valence < 0.5 AND tf.energy >= 0.5 THEN 'Angry' "
    "WHEN tf.valence < 0.5 AND tf.energy < 0.5 THEN 'Sad' "
    "ELSE 'Chill' END"
)


def get_mood_map(period_days: int = 30) -> TextClause:
    """One row per feature-bearing track played in the trailing window.

    Each row is a plotted point — ``energy`` × ``valence`` — and the quadrant it
    falls in, both computed in SQL.  The quadrant counts ride on every row as
    ``quadrant_count``/``mapped_tracks`` window columns, so the counts the page
    states are the SQL's own counts over exactly the rows it plotted: the four
    quadrant counts and the plotted-point count cannot disagree, and neither can
    drift from what the map draws (the C-3 rule that the denominator is the
    feature-bearing track count of the period).

    A played track with no feature row is *not* here: the JOIN is inner, so it
    has no point and no mood.  :func:`get_mood_map_excluded` counts those and the
    page states them as an excluded figure rather than folding them into a
    quadrant.  ``lh.track_id IS NOT NULL`` and the ``energy/valence IS NOT NULL``
    filter keep the same discipline for a track whose feature row is incomplete:
    it is excluded, never defaulted into a quadrant.
    """
    return text(
        f"""
        WITH period_plays AS (
            SELECT lh.track_id, COUNT(*) AS plays
            FROM listening_history lh
            WHERE lh.ts >= {_trailing_window()}
              AND lh.track_id IS NOT NULL
            GROUP BY lh.track_id
        ),
        mapped AS (
            SELECT
                t.id                          AS track_id,
                t.name                        AS name,
                COALESCE(a.name, '(unknown)') AS artist_name,
                tf.energy                     AS energy,
                tf.valence                    AS valence,
                pp.plays                      AS plays,
                {_QUADRANT_CASE}              AS quadrant
            FROM period_plays pp
            JOIN tracks t ON t.id = pp.track_id
            JOIN track_features tf ON tf.track_id = t.id
            LEFT JOIN artists a ON a.id = t.artist_id
            WHERE tf.energy IS NOT NULL
              AND tf.valence IS NOT NULL
        )
        SELECT
            track_id,
            name,
            artist_name,
            energy,
            valence,
            plays,
            quadrant,
            COUNT(*) OVER (PARTITION BY quadrant) AS quadrant_count,
            COUNT(*) OVER ()                      AS mapped_tracks,
            {_PERIOD_DAYS_COLUMN}
        FROM mapped
        ORDER BY plays DESC, name
        """
    ).bindparams(period_days=period_days, data_anchor=None)


def get_mood_map_excluded(period_days: int = 30) -> TextClause:
    """The period's played-track denominator and its excluded remainder.

    ``played_tracks`` is every distinct track played in the window;
    ``excluded_tracks`` is the subset the mood map cannot place — no feature row
    at all, or a feature row missing ``energy``/``valence``.  Those tracks have
    no quadrant, so the page shows this figure beside the map instead of letting
    them disappear into a quadrant count (C-3; the gap itself is C-15's).

    Returns a single row: ``played_tracks``, ``excluded_tracks``, ``period_days``.
    """
    return text(
        f"""
        SELECT
            COUNT(DISTINCT lh.track_id) AS played_tracks,
            COUNT(DISTINCT CASE
                WHEN tf.track_id IS NULL
                  OR tf.energy IS NULL
                  OR tf.valence IS NULL
                THEN lh.track_id
            END)                        AS excluded_tracks,
            {_PERIOD_DAYS_COLUMN}
        FROM listening_history lh
        LEFT JOIN track_features tf ON tf.track_id = lh.track_id
        WHERE lh.ts >= {_trailing_window()}
        """
    ).bindparams(period_days=period_days, data_anchor=None)


# ---------------------------------------------------------------------------
# Tempo breakdown (C-8)
# ---------------------------------------------------------------------------

TEMPO_BUCKETS: tuple[str, ...] = ("Slow", "Medium", "Upbeat", "Fast")

#: (bucket_name, label, min_bpm_inclusive, max_bpm_exclusive_or_inclusive)
TEMPO_EDGES: tuple[tuple[str, str, int | None, int | None], ...] = (
    ("Slow", "Slow (< 90 BPM)", None, 90),
    ("Medium", "Medium (90–120 BPM)", 90, 120),
    ("Upbeat", "Upbeat (120–150 BPM)", 120, 150),
    ("Fast", "Fast (> 150 BPM)", 150, None),
)


def _tempo_case_expression() -> str:
    """Build the SQL bucketing CASE from :data:`TEMPO_EDGES` — the edges live once.

    ``TEMPO_EDGES`` stores each bucket as ``(name, label, low, high)`` with ``None`` meaning
    unbounded.  A bucket is half-open ``[low, high)``, the trailing bucket is the ``ELSE``
    branch, and the boundaries must tile the number line without a gap: a tempo that matched
    no branch would come back as a NULL bucket, which is invisible to the caller but still
    counted in the window sum — silently breaking "the buckets sum to the feature-bearing
    tracks".  So the shape is validated here rather than trusted.
    """
    if not TEMPO_EDGES:
        raise ValueError("TEMPO_EDGES is empty")
    if TEMPO_EDGES[0][2] is not None:
        raise ValueError(f"tempo bucket {TEMPO_EDGES[0][0]!r} must be unbounded below")
    for index, (name, _label, low, high) in enumerate(TEMPO_EDGES):
        if low is None and high is None:
            raise ValueError(f"tempo bucket {name!r} is unbounded on both sides")
        if high is None and index != len(TEMPO_EDGES) - 1:
            raise ValueError(f"tempo bucket {name!r} is unbounded above but not last")
        if index:
            previous_high = TEMPO_EDGES[index - 1][3]
            if previous_high is None:
                raise ValueError(f"tempo bucket {name!r} follows an unbounded bucket")
            if low != previous_high:
                raise ValueError(
                    f"tempo bucket {name!r} starts at {low}, but the previous bucket ends at "
                    f"{previous_high} — the edges would leave a gap"
                )

    clauses: list[str] = []
    for name, _label, low, high in TEMPO_EDGES:
        if low is None:
            clauses.append(f"WHEN tf.tempo < {high} THEN '{name}'")
        elif high is None:
            clauses.append(f"ELSE '{name}'")
        else:
            clauses.append(
                f"WHEN tf.tempo >= {low} AND tf.tempo < {high} THEN '{name}'"
            )
    return "CASE " + " ".join(clauses) + " END"


#: Derived from TEMPO_EDGES so the bucket edges exist in exactly one place.
_TEMPO_CASE = _tempo_case_expression()


def get_tempo_breakdown(period_days: int = 30) -> TextClause:
    """Return play and track counts per tempo BPM bucket over the trailing window.

    Buckets: Slow (<90), Medium (90-120), Upbeat (120-150), Fast (>150).
    Only feature-bearing tracks with non-null, positive tempo are counted.
    """
    return text(
        f"""
        WITH period_plays AS (
            SELECT lh.track_id, COUNT(*) AS plays
            FROM listening_history lh
            WHERE lh.ts >= {_trailing_window()}
              AND lh.track_id IS NOT NULL
            GROUP BY lh.track_id
        ),
        bucketed AS (
            SELECT
                pp.track_id,
                pp.plays,
                {_TEMPO_CASE} AS bucket
            FROM period_plays pp
            JOIN track_features tf ON tf.track_id = pp.track_id
            WHERE tf.tempo IS NOT NULL AND tf.tempo > 0
        )
        SELECT
            bucket,
            COUNT(*)                             AS track_count,
            COALESCE(SUM(plays), 0)              AS play_count,
            SUM(COUNT(*)) OVER ()                AS mapped_tracks,
            SUM(COALESCE(SUM(plays), 0)) OVER () AS total_plays,
            {_PERIOD_DAYS_COLUMN}
        FROM bucketed
        GROUP BY bucket
        ORDER BY play_count DESC
        """
    ).bindparams(period_days=period_days, data_anchor=None)


def get_tempo_breakdown_excluded(period_days: int = 30) -> TextClause:
    """The period's played-track denominator and tracks lacking valid tempo features."""
    return text(
        f"""
        SELECT
            COUNT(DISTINCT lh.track_id) AS played_tracks,
            COUNT(DISTINCT CASE
                WHEN tf.track_id IS NULL OR tf.tempo IS NULL OR tf.tempo <= 0
                THEN lh.track_id
            END)                        AS excluded_tracks,
            {_PERIOD_DAYS_COLUMN}
        FROM listening_history lh
        LEFT JOIN track_features tf ON tf.track_id = lh.track_id
        WHERE lh.ts >= {_trailing_window()}
          AND lh.track_id IS NOT NULL
        """
    ).bindparams(period_days=period_days, data_anchor=None)


# ---------------------------------------------------------------------------
# Recent-sound radar (C-9)
# ---------------------------------------------------------------------------

#: The six axes of the radar, in the order the polygon is drawn: the fixed set
#: ``track_features`` carries as 0..1 columns.  It is the one place the axis set
#: lives — the SQL averages exactly these, the payload is built in this order and
#: the chart's geometry table is pinned to it by ``tests/test_sound_radar.py``.
RADAR_AXES: tuple[str, ...] = (
    "danceability",
    "energy",
    "speechiness",
    "instrumentalness",
    "valence",
    "acousticness",
)

#: The two series the one radar query returns.  ``current`` is the selected
#: window, ``previous`` the equally long window immediately before it.
RADAR_CURRENT = "current"
RADAR_PREVIOUS = "previous"


def _radar_usable_filter() -> str:
    """The predicate a feature row must satisfy to be plotted on the radar.

    A track missing any one of the six axes has no complete shape, so it is
    excluded from the means *and* from the denominator rather than averaged with
    a zero standing in for the missing axis: a zero is a value the database never
    held, and drawing one is exactly the fabrication C-9's "absent, not zeroed"
    rule forbids.
    """
    return " AND ".join(f"tf.{axis} IS NOT NULL" for axis in RADAR_AXES)


def get_sound_radar(period_days: int = 30) -> TextClause:
    """The six axis means over the period **and** over the period before it.

    One query, both series: the rows it returns are keyed by ``series``
    (``current``/``previous``), and each carries the six means, the
    feature-bearing track count they were taken over and the window's played
    track count.  Asking twice would let the ghost be computed at a different
    instant than the series it is ghosted behind — the two halves of one chart
    coming from two answers is the defect this shape exists to prevent.

    The two windows tile ``[anchor - 2·period, anchor)``: ``current`` is
    ``[anchor - period, anchor)`` and ``previous`` is
    ``[anchor - 2·period, anchor - period)``, both measured from the same
    ``COALESCE(:data_anchor, MAX(ts))`` anchor every other trailing-window query
    here uses, so a period's radar and its ghost describe one continuous stretch
    of history with no gap and no overlap between them.

    **The previous series is absent, not zeroed.**  When nothing with a usable
    feature row was played in the earlier window, this query returns no
    ``previous`` row at all, so the caller has no number to draw and has to say
    so; a row of six zeros would instead claim the earlier period was silent on
    all six axes.  ``played_tracks`` is carried beside ``mapped_tracks`` so the
    caller can state the denominator rather than let the excluded tracks vanish
    (the C-3 rule).

    Returns 0, 1 or 2 rows: ``series``, ``played_tracks``, ``mapped_tracks``,
    ``total_plays``, the six means, ``period_days``.
    """
    anchor = f"COALESCE(:data_anchor, {_ANCHOR_TS})"
    current_start = f"{anchor} - INTERVAL '1' DAY * :period_days"
    previous_start = f"{anchor} - INTERVAL '1' DAY * (2 * :period_days)"
    usable = _radar_usable_filter()
    means = ",\n            ".join(
        f"AVG(tf.{axis}) FILTER (WHERE {usable}) AS {axis}" for axis in RADAR_AXES
    )
    return text(
        f"""
        WITH bounded AS (
            SELECT
                lh.track_id,
                CASE
                    WHEN lh.ts >= {current_start} THEN '{RADAR_CURRENT}'
                    ELSE '{RADAR_PREVIOUS}'
                END AS series
            FROM listening_history lh
            WHERE lh.track_id IS NOT NULL
              AND lh.ts >= {previous_start}
        ),
        period_plays AS (
            SELECT series, track_id, COUNT(*) AS plays
            FROM bounded
            GROUP BY series, track_id
        )
        SELECT
            pp.series,
            COUNT(*)                                           AS played_tracks,
            COUNT(*) FILTER (WHERE {usable})                   AS mapped_tracks,
            COALESCE(SUM(pp.plays) FILTER (WHERE {usable}), 0) AS total_plays,
            {means},
            {_PERIOD_DAYS_COLUMN}
        FROM period_plays pp
        LEFT JOIN track_features tf ON tf.track_id = pp.track_id
        GROUP BY pp.series
        ORDER BY CASE pp.series WHEN '{RADAR_CURRENT}' THEN 0 ELSE 1 END
        """
    ).bindparams(period_days=period_days, data_anchor=None)


# ---------------------------------------------------------------------------
# Hourly patterns  (uses hourly_patterns MV)
# ---------------------------------------------------------------------------


def get_hourly_patterns() -> TextClause:
    """Return listening volume per hour-of-day.

    Uses the ``hourly_patterns`` materialised view.
    Columns: hour, plays, avg_play_ms, skip_rate
    """
    return text(
        """
        SELECT
            hour,
            plays,
            COALESCE(avg_play_ms, 0) / 1000.0           AS avg_duration_seconds
        FROM hourly_patterns
        ORDER BY hour
        """
    )


# ---------------------------------------------------------------------------
# Daily trend  (uses daily_listening MV)
# ---------------------------------------------------------------------------


def get_daily_trend(days: int = 30) -> TextClause:
    """Return daily play counts and hours over the trailing *days*.

    Uses ``daily_listening`` materialised view (join on date).
    """
    return text(
        f"""
        SELECT
            day                                           AS date,
            SUM(plays)                                    AS plays,
            SUM(hours_listened)                           AS hours
        FROM daily_listening
        WHERE {_trailing_date_window("day", "days")}
        GROUP BY day
        ORDER BY day
        """
    ).bindparams(days=days, data_anchor=None)


def get_daily_trend_live(days: int = 30) -> TextClause:
    """Fallback daily trend query directly against ``listening_history``.

    Used when the ``daily_listening`` materialised view is stale or empty for
    the requested window (e.g. recent plays ingested via live poller).
    """
    return text(
        f"""
        SELECT
            CAST(lh.ts AS DATE)                           AS date,
            COUNT(*)                                      AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0    AS hours
        FROM listening_history lh
        WHERE {_trailing_date_window("CAST(lh.ts AS DATE)", "days")}
        GROUP BY CAST(lh.ts AS DATE)
        ORDER BY date
        """
    ).bindparams(days=days, data_anchor=None)


def get_daily_skip_rate(days: int = 30) -> TextClause:
    """Return skip rate per date over the trailing *days*.

    Uses the ``skipped`` boolean column directly.
    """
    return text(
        f"""
        SELECT
            CAST(lh.ts AS DATE)                                   AS date,
            CAST(SUM(CASE WHEN lh.skipped = TRUE THEN 1 ELSE 0 END) AS DOUBLE PRECISION)
                / NULLIF(COUNT(*), 0)                     AS skip_rate
        FROM listening_history lh
        WHERE {_trailing_date_window("CAST(lh.ts AS DATE)", "days")}
        GROUP BY CAST(lh.ts AS DATE)
        ORDER BY date
        """
    ).bindparams(days=days, data_anchor=None)


# ---------------------------------------------------------------------------
# Platform breakdown  (uses platform_usage MV)
# ---------------------------------------------------------------------------


def get_platform_breakdown() -> TextClause:
    """Return aggregate usage metrics per platform.

    Uses the ``platform_usage`` materialised view.
    Columns: platform, plays, hours, active_days
    """
    return text(
        """
        SELECT
            platform,
            plays,
            hours
        FROM platform_usage
        ORDER BY plays DESC
        """
    )


# ---------------------------------------------------------------------------
# Total stats
# ---------------------------------------------------------------------------


def get_total_plays() -> TextClause:
    """Return overall play count."""
    return text("SELECT COUNT(*) AS total_plays FROM listening_history")


def get_total_hours() -> TextClause:
    """Return overall hours listened."""
    return text(
        "SELECT COALESCE(SUM(ms_played), 0) / 3600000.0 AS total_hours "
        "FROM listening_history"
    )


def get_total_unique_artists() -> TextClause:
    """Return count of unique artists ever played."""
    return text(
        """
        SELECT COUNT(DISTINCT t.artist_id) AS unique_artists
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        WHERE t.artist_id IS NOT NULL
        """
    )


def get_total_unique_tracks() -> TextClause:
    """Return count of unique tracks ever played."""
    return text(
        "SELECT COUNT(DISTINCT track_id) AS unique_tracks "
        "FROM listening_history "
        "WHERE track_id IS NOT NULL"
    )


def get_timespan_years() -> TextClause:
    """Return the date-range span of listening history in fractional years."""
    return text(
        """
        SELECT
            (CAST(EXTRACT(EPOCH FROM (MAX(ts) - MIN(ts))) AS DOUBLE PRECISION))
            / 86400.0 / 365.25 AS timespan_years
        FROM listening_history
        """
    )


def get_monthly_trend(days: int | None = None) -> TextClause:
    """Return monthly play counts and hours.

    Groups ``listening_history`` by year-month.  ``days`` keeps the rows whose
    play fell inside that window, so a page at ``?period=7d`` draws one bucket
    instead of the whole archive — the card is the page's window or it is a
    second, unlabelled window on the same screen.
    Columns: year_month, plays, hours
    """
    where = ""
    params: dict[str, object] = {}
    if days is not None:
        # Anchored on the data, not the wall clock (KI-006): this dataset stops in
        # the past, so ``NOW() - 30 days`` answers "no plays" while every other
        # card on the page reports the plays that window actually holds.
        anchor_date = f"COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})"
        where = (
            f"WHERE lh.ts >= {anchor_date} - INTERVAL '1' DAY * (:days - 1) "
            f"AND lh.ts < {anchor_date} + INTERVAL '1' DAY"
        )
        params["days"] = int(days)
        params["data_anchor"] = None
    return text(
        f"""
        SELECT
            TO_CHAR(lh.ts, 'YYYY-MM')                                          AS year_month,
            CAST(DATE_TRUNC('month', lh.ts) AS DATE)                                   AS month_start,
            COUNT(*)                                                           AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0                        AS hours
        FROM listening_history lh
        {where}
        GROUP BY DATE_TRUNC('month', lh.ts), TO_CHAR(lh.ts, 'YYYY-MM')
        ORDER BY month_start
        """
    ).bindparams(**params)


def get_day_of_week_breakdown() -> TextClause:
    """Return aggregated listening stats per day-of-week across all history.

    Uses ``EXTRACT(DOW FROM ts)`` (0=Sunday, 6=Saturday).
    Columns: day_num, day_name, plays, hours, skip_rate
    """
    return text(
        """
        SELECT
            CAST(EXTRACT(DOW FROM lh.ts) AS INTEGER)                                       AS day_num,
            TRIM(MIN(TO_CHAR(lh.ts, 'Day')))                                          AS day_name,
            COUNT(*)                                                           AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0                        AS hours,
            ROUND(
                CAST(SUM(CASE WHEN lh.skipped = TRUE THEN 1 ELSE 0 END) AS NUMERIC)
                    / NULLIF(COUNT(*), 0), 4
            )                                                                  AS skip_rate
        FROM listening_history lh
        GROUP BY EXTRACT(DOW FROM lh.ts)
        ORDER BY day_num
        """
    )


def get_overall_skip_rate() -> TextClause:
    """Return the global skip rate across all listening history.

    Returns a single row with ``skip_rate``.
    """
    return text(
        """
        SELECT
            ROUND(
                CAST(SUM(CASE WHEN lh.skipped = TRUE THEN 1 ELSE 0 END) AS NUMERIC)
                    / NULLIF(COUNT(*), 0), 4
            ) AS skip_rate
        FROM listening_history lh
        """
    )


def get_avg_daily_plays() -> TextClause:
    """Return the average number of plays per day across all history."""
    return text(
        """
        WITH daily_counts AS (
            SELECT COUNT(*) AS cnt
            FROM listening_history
            GROUP BY CAST(ts AS DATE)
        )
        SELECT COALESCE(AVG(cnt), 0) AS avg_daily_plays
        FROM daily_counts
        """
    )


# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Vibe vectors: tracks needing embeddings
# ---------------------------------------------------------------------------


def get_tracks_needing_vibe_vectors(limit: int = 100, min_plays: int = 1) -> TextClause:
    """Return tracks that don't have a ``semantic_vibe_vectors`` entry yet.

    Parameters:
        limit: Max rows to return.
        min_plays: Skip tracks played fewer than this many times — see
            :func:`get_tracks_needing_enrichment` for the reasoning.

    Returns a query selecting ``tracks.id``, ``tracks.name AS track_name``,
    ``COALESCE(artists.name, '(unknown)') AS artist_name``.
    """
    return text("""
        WITH plays AS (
            SELECT track_id, COUNT(*) AS play_count
            FROM listening_history
            GROUP BY track_id
        )
        SELECT t.id, t.name AS track_name,
               COALESCE(a.name, '(unknown)') AS artist_name,
               COALESCE(p.play_count, 0) AS play_count
        FROM tracks t
        LEFT JOIN artists a ON a.id = t.artist_id
        LEFT JOIN semantic_vibe_vectors svv ON svv.track_id = t.id
        LEFT JOIN plays p ON p.track_id = t.id
        WHERE svv.track_id IS NULL
          AND COALESCE(p.play_count, 0) >= :min_plays
        ORDER BY COALESCE(p.play_count, 0) DESC, t.id
        LIMIT :limit
    """).bindparams(limit=limit, min_plays=min_plays)


# ---------------------------------------------------------------------------
# Listening streak (gaps-and-islands)
# ---------------------------------------------------------------------------


def get_listening_streak(period_days: int = 365) -> TextClause:
    """Return current and longest consecutive-day listening streaks.

    Uses a gaps-and-islands pattern over ``listening_history`` to find
    consecutive dates with at least one play.

    Returns columns:
        current_streak, longest_streak, streak_start, streak_end
    """
    return text(
        f"""
        WITH daily_plays AS (
            SELECT CAST(lh.ts AS DATE) AS listen_date
            FROM listening_history lh
            WHERE lh.ts >= COALESCE(CAST(:data_anchor AS TIMESTAMPTZ), {_ANCHOR_TS}) - INTERVAL '1' DAY * :period_days
            GROUP BY CAST(lh.ts AS DATE)
            HAVING COUNT(*) > 0
        ),
        streak_islands AS (
            SELECT listen_date,
                   listen_date - CAST(ROW_NUMBER() OVER (ORDER BY listen_date) AS INTEGER) AS grp
            FROM daily_plays
        ),
        streaks AS (
            SELECT
                COUNT(*)                     AS streak_length,
                MIN(listen_date)             AS streak_start,
                MAX(listen_date)             AS streak_end
            FROM streak_islands
            GROUP BY grp
        )
        SELECT
            COALESCE(
                (SELECT streak_length FROM streaks
                 WHERE streak_end = (SELECT MAX(listen_date) FROM daily_plays)),
                0
            ) AS current_streak,
            COALESCE(MAX(streak_length), 0) AS longest_streak,
            (SELECT streak_start FROM streaks
             WHERE streak_end = (SELECT MAX(listen_date) FROM daily_plays)
            ) AS streak_start,
            (SELECT MAX(listen_date) FROM daily_plays) AS streak_end
        FROM streaks
        """
    ).bindparams(period_days=period_days, data_anchor=None)


# ---------------------------------------------------------------------------
# Streak calendar (C-14) — a year of daily listening off the matview
# ---------------------------------------------------------------------------


def get_streak_calendar(days: int = 365) -> TextClause:
    """One row per listening day in the trailing *days*, from ``daily_listening``.

    The streak calendar reads the *materialised* daily aggregate rather than
    ``listening_history``: ``daily_listening`` is already one row per day (plays,
    hours, unique tracks, skip rate), which is the cheap side of the two reads
    the roadmap names, and it carries a unique index on ``day``.  Only days with
    at least one play have a row — the heatmap's empty cells are the absence of
    a row, and the service fills them in.

    The window ends at the newest play in the *data*, not at the wall clock
    (KI-006): this dataset stops in the past, so ``CURRENT_DATE`` would answer
    with an empty year.  ``:data_anchor`` overrides that anchor when the caller
    has one, exactly as the other trailing-window queries do.

    Returns columns: ``listen_date``, ``total_plays``, ``total_hours``.  The
    window is *days* calendar days inclusive of its last day — the same window
    the calendar grid draws — so a cell and a counted day are never off by one.
    """
    return text(
        f"""
        SELECT
            day                              AS listen_date,
            plays                            AS total_plays,
            hours_listened                   AS total_hours
        FROM daily_listening
        WHERE day >= COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})
                     - INTERVAL '1' DAY * (:days - 1)
          AND day <= COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})
        ORDER BY day
        """
    ).bindparams(days=days, data_anchor=None)


# ---------------------------------------------------------------------------
# Year in review (C-12) — one calendar year, asked for by number, not by width
# ---------------------------------------------------------------------------

#: The calendar-year predicate, written once.  A review is not a trailing
#: window: ``2024`` begins on 1 January *local* and ends on 1 January local, so
#: the boundary is built from the wall clock of ``:tz`` and converted to a
#: ``timestamptz`` by ``make_timestamptz``.  That keeps the predicate a plain
#: range on ``lh.ts`` — an index scan, not a function of every row — while still
#: answering the local year the surface and its export both name.
#: ``:year + 1`` is the upper bound and is *exclusive*, so no play can fall in
#: two years and a leap year needs no special case.
_YEAR_WINDOW = (
    "lh.ts >= make_timestamptz(:year, 1, 1, 0, 0, 0, :tz) "
    "AND lh.ts < make_timestamptz(:year + 1, 1, 1, 0, 0, 0, :tz)"
)

#: The year a year-scoped row was counted for travels on the row, exactly as
#: ``_PERIOD_DAYS_COLUMN`` does for a period (C-2): a caller can assert which
#: year a number came from without re-reading the request that asked for it.
_YEAR_COLUMN = ":year AS year"


def get_year_review_index(tz: str = "UTC") -> TextClause:
    """One row per year of listening: the years a review can be drawn for.

    The year is taken from ``lh.ts`` in ``:tz`` — the same calendar rule
    :data:`_YEAR_WINDOW` applies — so the picker's play count for a year and the
    review's own total for that year cannot disagree about a play that happened
    either side of a New Year's midnight.  ``active_days`` is counted on the
    local date for the same reason.

    Ordered newest first: the newest year is the one the surface opens on.
    """
    return text(
        """
        SELECT
            EXTRACT(YEAR FROM lh.ts AT TIME ZONE :tz)::int   AS year,
            COUNT(*)                                         AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0       AS hours,
            COUNT(DISTINCT CAST(lh.ts AT TIME ZONE :tz AS DATE)) AS active_days
        FROM listening_history lh
        GROUP BY 1
        ORDER BY 1 DESC
        """
    ).bindparams(tz=tz)


def get_year_review_totals(year: int, tz: str = "UTC") -> TextClause:
    """The reviewed year's headline numbers.

    One row: plays, hours, days with listening, distinct artists and tracks, and
    how many plays were skipped.  The unique counts are counted the same way as
    every other total in this file (``COUNT(DISTINCT)`` over the played rows
    rather than a stored column), and ``skipped_plays`` is the ``skipped``
    boolean the ingest writes, not a re-derivation from ``reason_end``.
    """
    return text(
        f"""
        SELECT
            COUNT(*)                                     AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0   AS hours,
            COUNT(DISTINCT CAST(lh.ts AT TIME ZONE :tz AS DATE)) AS active_days,
            COUNT(DISTINCT t.artist_id)                  AS unique_artists,
            COUNT(DISTINCT lh.track_id)                  AS unique_tracks,
            COUNT(*) FILTER (WHERE lh.skipped)           AS skipped_plays,
            MIN(lh.ts)                                   AS first_play,
            MAX(lh.ts)                                   AS last_play,
            {_YEAR_COLUMN}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        WHERE {_YEAR_WINDOW}
        """
    ).bindparams(year=year, tz=tz)


def get_year_review_months(year: int, tz: str = "UTC") -> TextClause:
    """Plays and hours per month of the reviewed year.

    Only months with plays come back; the service lays them over all twelve
    (:func:`spotify_ai.analytics.year_review.months`), so a quiet month is a
    zero-height bar rather than a missing column.
    """
    return text(
        f"""
        SELECT
            EXTRACT(MONTH FROM lh.ts AT TIME ZONE :tz)::int AS month,
            COUNT(*)                                         AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0       AS hours
        FROM listening_history lh
        WHERE {_YEAR_WINDOW}
        GROUP BY 1
        ORDER BY 1
        """
    ).bindparams(year=year, tz=tz)


def get_year_review_top_artists(
    year: int, tz: str = "UTC", limit: int = 10
) -> TextClause:
    """The reviewed year's most-played artists.

    The same projection as :func:`get_top_artists` — id, name, plays, hours and
    the first few genre tags — over a calendar year instead of a trailing
    window.  A twin rather than an extra parameter on that query, for the reason
    the ``*_excluded`` pairs already exist: a calendar year is a different
    window, and the SQL that answers it should say so itself.
    """
    return text(
        f"""
        SELECT
            a.id                                     AS artist_id,
            a.name,
            COUNT(DISTINCT lh.id)                    AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours,
            NULLIF(
                (
                    SELECT string_agg(g, ', ')
                    FROM (
                        SELECT jsonb_array_elements_text(a.genres) AS g
                        LIMIT 3
                    ) AS first_genres
                ),
                ''
            )                                        AS genre_hint,
            {_YEAR_COLUMN}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        JOIN artists a ON a.id = t.artist_id
        WHERE {_YEAR_WINDOW}
        GROUP BY a.id, a.name
        ORDER BY plays DESC
        LIMIT :limit
        """
    ).bindparams(year=year, tz=tz, limit=limit)


def get_year_review_top_tracks(
    year: int, tz: str = "UTC", limit: int = 10
) -> TextClause:
    """The reviewed year's most-played tracks.

    Carries ``t.id`` and ``t.spotify_uri`` so a row can link to the track's own
    context page (C-5) and to the official deep link (KI-027) — both need the id
    the aggregate groups by, not the name it prints.
    """
    return text(
        f"""
        SELECT
            t.id                                     AS track_id,
            t.name,
            a.name                                   AS artist_name,
            t.spotify_uri,
            COUNT(*)                                 AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours,
            {_YEAR_COLUMN}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        JOIN artists a ON a.id = t.artist_id
        WHERE {_YEAR_WINDOW}
        GROUP BY t.id, t.name, a.name, t.spotify_uri
        ORDER BY plays DESC
        LIMIT :limit
        """
    ).bindparams(year=year, tz=tz, limit=limit)


def get_year_review_top_genres(
    year: int, tz: str = "UTC", limit: int = 10
) -> TextClause:
    """The reviewed year's most-played genres, off ``artists.genres``.

    Same rule as :func:`get_genre_distribution`: a play counts once per genre its
    artist carries, and only artists with synced genres contribute.  The row
    carries the year's total play count as well, so the page can state the share
    without a second read.
    """
    return text(
        f"""
        SELECT
            g.genre                                  AS genre,
            COUNT(*)                                 AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0 AS hours,
            {_YEAR_COLUMN}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        JOIN artists a ON a.id = t.artist_id
        CROSS JOIN LATERAL jsonb_array_elements_text(a.genres) AS g(genre)
        WHERE {_YEAR_WINDOW}
        GROUP BY g.genre
        ORDER BY plays DESC
        LIMIT :limit
        """
    ).bindparams(year=year, tz=tz, limit=limit)


def get_tracks_needing_stats(limit: int = 100) -> TextClause:
    """Return tracks where ``album_completion_rate`` or ``historical_skip_ratio`` is NULL.

    Parameters:
        limit: Max rows to return.

    Returns a query selecting ``tracks.id``, ``tracks.name AS track_name``,
    ``COALESCE(artists.name, '(unknown)') AS artist_name``.
    """
    return text("""
        SELECT t.id, t.name AS track_name,
               COALESCE(a.name, '(unknown)') AS artist_name
        FROM tracks t
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE t.album_completion_rate IS NULL
           OR t.historical_skip_ratio IS NULL
        ORDER BY t.id
        LIMIT :limit
    """).bindparams(limit=limit)


# ---------------------------------------------------------------------------
# Track search
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Enrichment: tracks needing processing
# ---------------------------------------------------------------------------


def get_tracks_needing_enrichment(
    limit: int = 100, mode: str = "all", min_plays: int = 1
) -> TextClause:
    """Return tracks that need enrichment processing, most-played first.

    Parameters:
        limit: Max rows to return.
        mode: ``lyrics`` — only tracks without lyrical_sentiment_score
              ``cultural`` — only tracks without cultural_relevance_tags
              ``all`` — both conditions (default).
        min_plays: Skip tracks the listener has played fewer than this many
            times.  LLM enrichment costs a call per track and an 80k-track
            library is mostly one-play long tail, so the budget goes to the
            music that actually gets listened to.

    Returns a query selecting ``tracks.id``, ``tracks.name``,
    ``artists.name AS artist_name``, ``albums.name AS album_name``,
    ``tracks.duration_ms``, ``tracks.lyrical_sentiment_score``,
    ``tracks.cultural_relevance_tags``, ``tracks.last_external_sync``.

    ``album_name`` and ``duration_ms`` travel with the row because F-4's lyrics
    provider is asked with a track's *exact signature* (artist, title, album,
    duration — LRCLIB matches within ±2 s) and only falls back to a name search
    when a field is missing.  Both are NULL for a track whose album row or length
    the catalogue does not have, and the caller hands the NULLs straight on
    rather than inventing a value the provider would then match on.
    """
    lyrics_filter = "t.lyrical_sentiment_score IS NULL"
    cultural_filter = "t.cultural_relevance_tags IS NULL"

    if mode == "lyrics":
        where_clause = lyrics_filter
    elif mode == "cultural":
        where_clause = cultural_filter
    else:
        where_clause = f"({lyrics_filter} OR {cultural_filter})"

    return text(f"""
        WITH plays AS (
            SELECT track_id, COUNT(*) AS play_count
            FROM listening_history
            GROUP BY track_id
        )
        SELECT
            t.id,
            t.name                                          AS track_name,
            COALESCE(a.name, '(unknown)')                   AS artist_name,
            al.name                                         AS album_name,
            t.duration_ms,
            t.lyrical_sentiment_score,
            t.cultural_relevance_tags,
            t.last_external_sync,
            COALESCE(p.play_count, 0)                       AS play_count
        FROM tracks t
        LEFT JOIN artists a ON a.id = t.artist_id
        LEFT JOIN albums al ON al.id = t.album_id
        LEFT JOIN plays p ON p.track_id = t.id
        WHERE ({where_clause}
           OR t.last_external_sync IS NULL
           OR t.last_external_sync < CURRENT_TIMESTAMP - INTERVAL '7' DAY)
          AND COALESCE(p.play_count, 0) >= :min_plays
        ORDER BY COALESCE(p.play_count, 0) DESC, t.last_external_sync ASC NULLS FIRST
        LIMIT :limit
    """).bindparams(limit=limit, min_plays=min_plays)


# ---------------------------------------------------------------------------
# Search (E-9) — one field across tracks, artists, albums and playlists
# ---------------------------------------------------------------------------

#: The catalogue the one search field covers (roadmap **E-9**), in the order the
#: statement presents entities that match equally well.  ``match_rank`` comes
#: first, so the kind order only breaks a tie: an artist is named before the
#: track, album and playlist of the same match quality, because the field's most
#: common query is an artist's name (that is also the phrase E-9's acceptance
#: criterion measures).
SEARCH_KINDS: tuple[str, ...] = ("artist", "track", "album", "playlist")

#: One branch per kind.  Every branch selects the *same* eleven columns — the
#: eight the API returns plus the three the outer statement ranks on — so the
#: branches UNION ALL into one statement:
#:
#: ``kind, kind_rank, id, name, subtitle, duration_ms, display, spotify_uri,``
#: ``popularity, match_rank, sort_name``.
#:
#: ``subtitle`` is the artist line for a track and empty for every other kind: an
#: artist, album or playlist row is already self-describing under its own badge,
#: and filling an album's artist line would cost a ``tracks`` scan per matching
#: album (``tracks.album_id`` is not indexed — see the note in
#: :func:`search_catalog`).
#:
#: ``popularity`` ranks equal matches within a kind: Spotify's artist popularity
#: where it exists, a playlist's own track count, zero for tracks and albums
#: (which fall back to name order).  ``sort_name`` is the case-folded name the
#: name tie-break orders on, and it exists because PostgreSQL only allows result
#: column names in a UNION's ``ORDER BY``.
_SEARCH_BRANCHES: dict[str, str] = {
    "artist": """
        SELECT
            'artist'                            AS kind,
            1                                   AS kind_rank,
            ar.id                               AS id,
            ar.name                             AS name,
            ''                                  AS subtitle,
            NULL::integer                       AS duration_ms,
            ar.name                             AS display,
            ar.spotify_uri                      AS spotify_uri,
            COALESCE(ar.popularity, 0)          AS popularity,
            CASE
                WHEN lower(ar.name) = lower(:exact)              THEN 0
                WHEN lower(ar.name) LIKE lower(:prefix) ESCAPE '\\' THEN 1
                ELSE 2
            END                                 AS match_rank,
            lower(ar.name)                      AS sort_name
        FROM artists ar
        WHERE ar.name ILIKE :pattern ESCAPE '\\'
    """,
    "track": """
        SELECT
            'track'                             AS kind,
            2                                   AS kind_rank,
            t.id                                AS id,
            t.name                              AS name,
            COALESCE(ar.name, '')               AS subtitle,
            t.duration_ms                       AS duration_ms,
            COALESCE(ar.name || ' -- ', '') || t.name AS display,
            t.spotify_uri                       AS spotify_uri,
            0                                   AS popularity,
            CASE
                WHEN lower(t.name) = lower(:exact)               THEN 0
                WHEN lower(t.name) LIKE lower(:prefix) ESCAPE '\\' THEN 1
                ELSE 2
            END                                 AS match_rank,
            lower(t.name)                       AS sort_name
        FROM tracks t
        LEFT JOIN artists ar ON ar.id = t.artist_id
        WHERE t.name ILIKE :pattern ESCAPE '\\'
    """,
    "album": """
        SELECT
            'album'                             AS kind,
            3                                   AS kind_rank,
            al.id                               AS id,
            al.name                             AS name,
            ''                                  AS subtitle,
            NULL::integer                       AS duration_ms,
            al.name                             AS display,
            al.spotify_uri                      AS spotify_uri,
            0                                   AS popularity,
            CASE
                WHEN lower(al.name) = lower(:exact)              THEN 0
                WHEN lower(al.name) LIKE lower(:prefix) ESCAPE '\\' THEN 1
                ELSE 2
            END                                 AS match_rank,
            lower(al.name)                      AS sort_name
        FROM albums al
        WHERE al.name ILIKE :pattern ESCAPE '\\'
    """,
    "playlist": """
        SELECT
            'playlist'                          AS kind,
            4                                   AS kind_rank,
            p.id                                AS id,
            p.name                              AS name,
            ''                                  AS subtitle,
            NULL::integer                       AS duration_ms,
            p.name                              AS display,
            p.spotify_id                        AS spotify_uri,
            COALESCE(p.track_count, 0)          AS popularity,
            CASE
                WHEN lower(p.name) = lower(:exact)               THEN 0
                WHEN lower(p.name) LIKE lower(:prefix) ESCAPE '\\' THEN 1
                ELSE 2
            END                                 AS match_rank,
            lower(p.name)                       AS sort_name
        FROM user_playlists p
        WHERE p.name ILIKE :pattern ESCAPE '\\'
    """,
}


def _like_term(term: str) -> str:
    """*term* with the LIKE wildcards escaped, so they mean themselves.

    A user typing ``_`` into the one search field means the character, not
    "any one character", and ``%`` must not turn a two-letter query into "match
    the whole catalogue".  The backslash is escaped first so it cannot eat the
    escapes added after it.
    """
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_catalog(
    query: str, limit: int = 20, kinds: tuple[str, ...] = SEARCH_KINDS
) -> TextClause:
    """One ranked statement over the kinds in *kinds* (roadmap **E-9**).

    Ranking is the item's acceptance criterion, in this order:

    1. **match quality** — an exact title match (``match_rank`` 0) outranks a
       title prefix (1), which outranks an anywhere-in-the-title substring (2).
       This is what ``tests/test_search.py`` asserts, offline and live.
    2. **kind** — artist, track, album, playlist (see :data:`SEARCH_KINDS`).
    3. **popularity** — Spotify artist popularity / playlist track count, where
       the row carries one.
    4. **name**, then kind, then id — so the order is total and repeatable.

    Parameters:
        query: what the user typed.  Empty/whitespace is the caller's problem
            (:meth:`AnalyticsService.search_catalog` returns ``[]`` without a
            query, as the old track search did).
        limit: max rows.
        kinds: which branches to include; the canonical order of
            :data:`SEARCH_KINDS` is restored first, so the statement does not
            depend on the caller's argument order.

    **Latency (measured, unresolved — hard rule 5).** E-9 asks for < 200 ms on
    the deployed app for a common artist name.  Measured 2026-09-28 against the
    campaign's read-only proxy (``EXPLAIN (ANALYZE, BUFFERS)``, server-side
    time): this statement takes **490–990 ms**, and the *pre-existing* single
    table ``search_tracks`` it replaces already took **252 ms** for ``weeknd``.
    The cost is not the query shape: every buffer is a shared hit yet a 237-page
    ``artists`` scan takes 37–207 ms and a 3081-page ``tracks`` scan 273–708 ms,
    which is the instance's CPU/storage, and none of ``tracks.name``,
    ``artists.name``, ``albums.name``, ``user_playlists.name`` is indexed
    (``pg_trgm`` is not installed either).  There is therefore no SQL-only path
    to < 200 ms on this database; the fix is a ``pg_trgm`` GIN index migration
    on ``lower(name)`` (owner-applied DDL — this item is not allowed to run DDL
    on the cloud database) or more instance CPU.  Recorded here and in the
    item's report rather than simulated.
    """
    selected = [kind for kind in SEARCH_KINDS if kind in kinds]
    if not selected:
        raise ValueError("search_catalog needs at least one kind")
    term = query.strip()
    branches = "\n        UNION ALL\n".join(_SEARCH_BRANCHES[kind] for kind in selected)
    return text(
        f"""
        SELECT kind, id, name, subtitle, duration_ms, display, spotify_uri, match_rank
        FROM (
{branches}
        ) AS hits
        ORDER BY match_rank, kind_rank, popularity DESC, sort_name, kind, id
        LIMIT :limit
        """
    ).bindparams(
        pattern=f"%{_like_term(term)}%",
        prefix=f"{_like_term(term)}%",
        exact=term,
        limit=limit,
    )


# ---------------------------------------------------------------------------
# Similar songs (E-2) — the seed, the ranked candidates, the mood pre-filter
# ---------------------------------------------------------------------------

#: How many seeds the chooser offers when nothing has been typed, and the
#: ceiling on a search's rows.
SEED_PICK_LIMIT = 10

#: How many ranked candidates one *Similar songs* list shows, and its ceiling.
SIMILAR_DEFAULT_LIMIT = 25
SIMILAR_MAX_LIMIT = 50

#: E-2's documented default for the vibe term's weight in the ranking score
#: (``feature_similarity + VIBE_WEIGHT * vibe_similarity``).  The roadmap does
#: not name one, so the item states its own: the 128-d vibe cosine is a much
#: narrower signal than the crowded 12-d feature cosine (measured over the
#: campaign's data on 2026-09-28: vibe similarity −0.14…0.63, mean 0.16, against
#: feature similarity 0.39…0.998, mean 0.83), so it enters as a bounded bonus
#: that reorders the near-identical feature plateau rather than running the list.
#: ``similar_songs.combined_score`` recomputes the same expression in Python and
#: ``tests/test_similar_songs.py`` pins the two together on live rows.
SIMILAR_VIBE_WEIGHT = 0.25

#: The columns IMG-12's mood list filters on.  A mood is a column and a
#: threshold; nothing else about it reaches SQL, and the column is chosen from
#: *this* tuple — never interpolated from a request — so the predicate below has
#: no injection surface.  ``services.similar_songs`` names the five moods and
#: its test asserts every one of their columns is in here.
SIMILAR_MOOD_COLUMNS: tuple[str, ...] = (
    "instrumentalness",
    "energy",
    "valence",
    "danceability",
)

#: A cosine similarity lives in [-1, 1].  Anything outside that band is not a
#: similarity: pgvector answers *NaN* for a vector with no direction, and
#: PostgreSQL orders ``NaN`` **above** every number — so without the band one
#: all-zero ``feature_vector_norm`` (measured 2026-09-28: exactly one row of the
#: 79,560, ``tracks.id`` 37937) would sort to the top of every list.  The band
#: filters it by construction, and does the same job for the vibe term.
SIMILAR_COSINE_BAND = (-1.001, 1.001)


def similar_seed(track_id: int) -> TextClause:
    """The seed track's own row: its names, and which vectors the ranking has.

    ``has_features`` is what the ranking needs (the normalised 12-d
    ``feature_vector_norm``, migration 011), not the mere presence of a
    ``track_features`` row — a degenerate all-zero vector measures nothing and
    makes every cosine NaN, so the self-cosine being 1 is the test, not the
    column being non-NULL.  ``has_vibe`` is the 128-d ``semantic_vibe_vectors``
    row B-10's backfill writes.  A seed without usable features cannot seed
    anything, and the surface says so instead of showing an empty list.

    The self-cosine costs one extra distance on a single row, which is why it
    is affordable here and not on the candidate scan (that one uses the band in
    :func:`similar_tracks` instead).
    """
    low, high = SIMILAR_COSINE_BAND
    return text(
        f"""
        SELECT
            t.id                                        AS track_id,
            t.name                                      AS name,
            COALESCE(ar.name, '')                       AS artist_name,
            t.spotify_uri                               AS spotify_uri,
            t.duration_ms                               AS duration_ms,
            (tf.feature_vector_norm IS NOT NULL
             AND 1 - (tf.feature_vector_norm <=> tf.feature_vector_norm)
                 BETWEEN {low} AND {high})              AS has_features,
            (sv.track_id IS NOT NULL)                   AS has_vibe
        FROM tracks t
        LEFT JOIN artists ar                ON ar.id = t.artist_id
        LEFT JOIN track_features tf         ON tf.track_id = t.id
        LEFT JOIN semantic_vibe_vectors sv  ON sv.track_id = t.id
        WHERE t.id = :track_id
        """
    ).bindparams(track_id=int(track_id))


def similar_tracks(
    seed_track_id: int,
    *,
    mood_column: str | None = None,
    mood_threshold: float | None = None,
    limit: int = SIMILAR_DEFAULT_LIMIT,
) -> TextClause:
    """The ranked *Similar songs* list for one seed (roadmap **E-2**).

    Two terms, both cosines, added into one score:

    ``feature_similarity``
        ``1 - (candidate.feature_vector_norm <=> seed.feature_vector_norm)`` —
        the 12-d normalised space migration 011 added, where a distance is
        meaningful (the raw vector's loudness/tempo magnitudes make every pair
        look parallel).
    ``vibe_similarity``
        ``1 - (candidate.semantic_vibe_vector <=> seed.semantic_vibe_vector)`` —
        the pgvector query over B-10's 128-d semantic vectors.  It is ``NULL``
        for the candidate when either side has no vector (measured 2026-09-28:
        **497 of 84,205** tracks carry one), and then the term contributes 0 —
        cosine similarity's own neutral — rather than failing the row.

    The statement is deterministic for a fixed seed: no ``random()``, no
    sampled pool, and ``ORDER BY score DESC, track_id ASC`` is a total order, so
    the same seed and mood give the same list in the same order on every run.
    ``t.id <> :seed_track_id`` keeps the seed out of its own list, and the
    cosine band (:data:`SIMILAR_COSINE_BAND`) excludes the one direction-less
    vector that would otherwise sort first.

    *mood_column* and *mood_threshold* are IMG-12's pre-filter: a ``WHERE``
    clause **before** the ranking, so a mood changes the candidate set rather
    than re-ordering the same rows.  ``None`` is the ``ANY`` mood.

    **Cost (measured 2026-09-28, server-side ``EXPLAIN (ANALYZE)`` through the
    campaign's read-only proxy, ~79.5k candidates, warm): 889 ms with no mood,
    116 ms at ``energy >= 0.7``, 63 ms at ``instrumentalness >= 0.5``.**  The
    work is one distance per candidate plus a top-N sort; the mood's predicate
    is what makes it cheap, and an HNSW shortlist on
    ``feature_vector_norm`` (the taste engine's own pattern) is the documented
    way to make the un-filtered case cheaper if a page budget ever needs it —
    it is not used here because an approximate shortlist can move tied rows
    across its own boundary, and E-2's first criterion is stability.
    """
    if mood_column is not None and mood_column not in SIMILAR_MOOD_COLUMNS:
        msg = (
            f"unknown mood column {mood_column!r}; "
            f"expected one of {SIMILAR_MOOD_COLUMNS}"
        )
        raise ValueError(msg)
    mood_predicate = ""
    mood_params: dict[str, float] = {}
    if mood_column is not None:
        if mood_threshold is None:
            msg = f"mood column {mood_column!r} needs a threshold"
            raise ValueError(msg)
        mood_predicate = f"AND tf.{mood_column} >= :mood_threshold"
        mood_params = {"mood_threshold": float(mood_threshold)}
    low, high = SIMILAR_COSINE_BAND
    return text(
        f"""
        WITH seed AS (
            SELECT
                tf.feature_vector_norm     AS feature_vector,
                sv.semantic_vibe_vector    AS vibe_vector
            FROM track_features tf
            LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = tf.track_id
            WHERE tf.track_id = :seed_track_id
              AND tf.feature_vector_norm IS NOT NULL
        ),
        candidate AS (
            SELECT
                t.id                            AS track_id,
                t.name                          AS name,
                COALESCE(ar.name, '')           AS artist_name,
                t.spotify_uri                   AS spotify_uri,
                t.duration_ms                   AS duration_ms,
                tf.energy                       AS energy,
                tf.valence                      AS valence,
                tf.danceability                 AS danceability,
                tf.instrumentalness             AS instrumentalness,
                1 - (tf.feature_vector_norm <=> seed.feature_vector)
                                                AS feature_similarity,
                CASE
                    WHEN sv.semantic_vibe_vector IS NOT NULL
                     AND seed.vibe_vector IS NOT NULL
                     AND (1 - (sv.semantic_vibe_vector <=> seed.vibe_vector))
                         BETWEEN {low} AND {high}
                    THEN 1 - (sv.semantic_vibe_vector <=> seed.vibe_vector)
                END                             AS vibe_similarity
            FROM track_features tf
            JOIN tracks t                       ON t.id = tf.track_id
            LEFT JOIN artists ar                ON ar.id = t.artist_id
            LEFT JOIN semantic_vibe_vectors sv  ON sv.track_id = tf.track_id
            CROSS JOIN seed
            WHERE tf.feature_vector_norm IS NOT NULL
              AND t.id <> :seed_track_id
              {mood_predicate}
        )
        SELECT
            track_id,
            name,
            artist_name,
            spotify_uri,
            duration_ms,
            energy,
            valence,
            danceability,
            instrumentalness,
            feature_similarity,
            vibe_similarity,
            feature_similarity
                + {SIMILAR_VIBE_WEIGHT} * COALESCE(vibe_similarity, 0) AS score
        FROM candidate
        WHERE feature_similarity BETWEEN {low} AND {high}
        ORDER BY score DESC, track_id ASC
        LIMIT :limit
        """
    ).bindparams(
        seed_track_id=int(seed_track_id),
        limit=int(limit),
        **mood_params,
    )


def most_played_seed_tracks(limit: int = SEED_PICK_LIMIT) -> TextClause:
    """The seeds the chooser offers when nothing has been typed (roadmap E-2).

    The owner's most-played tracks, most played first: the IMG-11 screen is
    entered from the discovery hub with nothing chosen, and "a song you love"
    is what the owner's own play counts already answer.

    Only tracks the ranking can actually rank are offered — the seed needs a
    normalised 12-d ``feature_vector_norm`` (migration 011) or the list behind
    it would be empty.  The aggregate is taken over ``listening_history`` first
    and joined afterwards, so the vector columns are read for ten rows rather
    than for 271,650 plays.
    """
    return text(
        """
        WITH played AS (
            SELECT track_id, count(*) AS plays
            FROM listening_history
            GROUP BY track_id
            ORDER BY plays DESC, track_id ASC
            LIMIT :limit
        )
        SELECT
            p.plays                                     AS plays,
            t.id                                        AS track_id,
            t.name                                      AS name,
            COALESCE(ar.name, '')                       AS artist_name,
            t.spotify_uri                               AS spotify_uri,
            t.duration_ms                               AS duration_ms
        FROM played p
        JOIN tracks t                       ON t.id = p.track_id
        LEFT JOIN artists ar                ON ar.id = t.artist_id
        JOIN track_features tf              ON tf.track_id = t.id
        WHERE tf.feature_vector_norm IS NOT NULL
        ORDER BY p.plays DESC, t.id ASC
        LIMIT :limit
        """
    ).bindparams(limit=int(limit))


# ---------------------------------------------------------------------------
# Mood DJ (E-7) — the session's candidate pool and the skipped artists
# ---------------------------------------------------------------------------


def mood_dj_pool(
    seed_track_id: int,
    *,
    mood_column: str | None = None,
    mood_threshold: float | None = None,
    limit: int = SIMILAR_DEFAULT_LIMIT,
) -> TextClause:
    """The session's candidate pool for one seed and mood (roadmap **E-7**).

    The ranking is **E-2's own expression, unchanged** —
    ``feature_similarity + SIMILAR_VIBE_WEIGHT * COALESCE(vibe_similarity, 0)``,
    with the same cosine band and the same ``ORDER BY score DESC, track_id ASC``
    total order — so a session with no skips shows exactly E-2's list, and the
    two stay one rule rather than two that can drift.

    It is not :func:`similar_tracks` for one reason: a session's skip loop is
    keyed on the *artist* (a skipped artist's other tracks are demoted), so the
    pool has to carry ``artist_id``, which E-2's projection deliberately does
    not.  Changing E-2's shipped statement to add a column would move an item
    that has already landed, so this one states the session's own projection
    instead — the same call ``create_similar_candidates`` made for D-3.

    ``limit`` is the session's :attr:`spotify_ai.services.mood_dj.DjSession.pool_limit`:
    one row per place, plus one per skip already taken, plus a margin, because
    the skips remove rows *after* the pool is fetched.
    """
    if mood_column is not None and mood_column not in SIMILAR_MOOD_COLUMNS:
        msg = (
            f"unknown mood column {mood_column!r}; "
            f"expected one of {SIMILAR_MOOD_COLUMNS}"
        )
        raise ValueError(msg)
    mood_predicate = ""
    mood_params: dict[str, float] = {}
    if mood_column is not None:
        if mood_threshold is None:
            msg = f"mood column {mood_column!r} needs a threshold"
            raise ValueError(msg)
        mood_predicate = f"AND tf.{mood_column} >= :mood_threshold"
        mood_params = {"mood_threshold": float(mood_threshold)}
    low, high = SIMILAR_COSINE_BAND
    return text(
        f"""
        WITH seed AS (
            SELECT
                tf.feature_vector_norm     AS feature_vector,
                sv.semantic_vibe_vector    AS vibe_vector
            FROM track_features tf
            LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = tf.track_id
            WHERE tf.track_id = :seed_track_id
              AND tf.feature_vector_norm IS NOT NULL
        ),
        candidate AS (
            SELECT
                t.id                            AS track_id,
                t.name                          AS name,
                t.artist_id                     AS artist_id,
                COALESCE(ar.name, '')           AS artist_name,
                t.spotify_uri                   AS spotify_uri,
                t.duration_ms                   AS duration_ms,
                tf.energy                       AS energy,
                tf.valence                      AS valence,
                tf.danceability                 AS danceability,
                tf.instrumentalness             AS instrumentalness,
                1 - (tf.feature_vector_norm <=> seed.feature_vector)
                                                AS feature_similarity,
                CASE
                    WHEN sv.semantic_vibe_vector IS NOT NULL
                     AND seed.vibe_vector IS NOT NULL
                     AND (1 - (sv.semantic_vibe_vector <=> seed.vibe_vector))
                         BETWEEN {low} AND {high}
                    THEN 1 - (sv.semantic_vibe_vector <=> seed.vibe_vector)
                END                             AS vibe_similarity
            FROM track_features tf
            JOIN tracks t                       ON t.id = tf.track_id
            LEFT JOIN artists ar                ON ar.id = t.artist_id
            LEFT JOIN semantic_vibe_vectors sv  ON sv.track_id = tf.track_id
            CROSS JOIN seed
            WHERE tf.feature_vector_norm IS NOT NULL
              AND t.id <> :seed_track_id
              {mood_predicate}
        )
        SELECT
            track_id,
            name,
            artist_id,
            artist_name,
            spotify_uri,
            duration_ms,
            energy,
            valence,
            danceability,
            instrumentalness,
            feature_similarity,
            vibe_similarity,
            feature_similarity
                + {SIMILAR_VIBE_WEIGHT} * COALESCE(vibe_similarity, 0) AS score
        FROM candidate
        WHERE feature_similarity BETWEEN {low} AND {high}
        ORDER BY score DESC, track_id ASC
        LIMIT :limit
        """
    ).bindparams(
        seed_track_id=int(seed_track_id),
        limit=int(limit),
        **mood_params,
    )


def mood_dj_skipped_artists(track_ids: list[int]) -> TextClause:
    """The distinct artists behind the tracks a session has already skipped.

    The session's address carries the *tracks* the owner pressed skip on; the
    demotion is applied to their artist, and a track that has already left the
    pool cannot report its own artist.  One small indexed read answers it for
    every skipped track at once, so the loop stays one extra query rather than
    one per skip.
    """
    return text(
        """
        SELECT DISTINCT artist_id
        FROM tracks
        WHERE id = ANY(:track_ids)
          AND artist_id IS NOT NULL
        """
    ).bindparams(track_ids=[int(track_id) for track_id in track_ids])


# ---------------------------------------------------------------------------
# Track filters (D-4) — one predicate set, applied to a playlist or the library
# ---------------------------------------------------------------------------

#: Whether this schema carries the release date **D-4's roadmap row assumes**.
#: It does not, and this constant is the one place that records it.
#:
#: D-4's "why" line says every one of its six filters "is a column we already
#: hold (``tempo``, genre rows, energy/valence for mood, popularity,
#: ``release_date``)".  Measured against the live instance 2026-09-28 through the
#: app's own engine (``information_schema.columns``, the campaign's read-only
#: proxy), the first four are there and the fifth is not: ``tracks`` carries
#: ``spotify_uri, name, artist_id, album_id, duration_ms,
#: lyrical_sentiment_score, cultural_relevance_tags, album_completion_rate,
#: historical_skip_ratio, last_external_sync``; ``albums`` carries only ``id,
#: spotify_uri, name``.  Neither has a release date, and no other table has one
#: (a scan for ``release|year|date`` over every public table returns
#: ``artists.popularity`` and two token/chat ``updated_at`` stamps).  27,938 of
#: the 84,205 tracks have no ``track_features`` row either, so the catalogue does
#: not even carry the album identity an external release-date backfill would key
#: on in every case.
#:
#: **So the two release filters are written, and switched off.**  The predicates
#: below are the real ones, gated here; they are exercised by
#: ``tests/test_track_filters.py`` with the flag patched True, so the SQL is
#: proven the day the column lands.  Until then
#: :func:`spotify_ai.analytics.filters.resolve_track_filters` keeps ``decade`` and
#: ``year`` out of the applied set and the page *states* them as requested and
#: unavailable — hard rule 5's "implement what can be implemented locally behind
#: an explicit flag … never simulate the missing half".  Turning this on is the
#: owner's decision and needs a migration adding ``tracks.release_date`` (or a
#: populated equivalent) — DDL on the cloud instance, which this item may not run.
RELEASE_DATE_COLUMN_AVAILABLE: bool = False

#: The genre predicate: a track matches when *any* tag its artist carries equals
#: the term, case-insensitively.  ``EXISTS`` rather than a lateral join so the
#: predicate cannot multiply a playlist's rows, and ``COALESCE`` because
#: ``jsonb_array_elements_text(NULL)`` raises rather than returning no rows — an
#: artist with no genre synced has no tag, which is what the COALESCE says.
_GENRE_PREDICATE = (
    "EXISTS (SELECT 1 FROM jsonb_array_elements_text("
    "COALESCE(a.genres, '[]'::jsonb)) AS genre_tag(tag) "
    "WHERE lower(genre_tag.tag) = lower(:genre))"
)


@dataclass(frozen=True)
class TrackFilterSQL:
    """One filter set's predicate, bind parameters and join — built once (D-4).

    Every filtered statement shares this fragment, so the playlist detail and the
    library grid cannot disagree about what ``mood=Happy`` means, and a filter is
    added in one place.  The aliases are the contract: ``where`` reads ``t``
    (``tracks``), ``tf`` (``track_features``) and ``a`` (``artists``), so a
    statement using it must join all three — :attr:`tf_join` is the one join a
    caller that has not already written it needs.
    """

    where: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    tf_join: str = ""

    @property
    def active(self) -> bool:
        """Whether a predicate will be applied at all."""
        return bool(self.where)


def track_filter_sql(filters: Any) -> TrackFilterSQL:
    """Build the predicate for one resolved filter set (roadmap **D-4**).

    ``filters`` is duck-typed on purpose: the vocabulary lives in
    :mod:`spotify_ai.analytics.filters`, which imports *this* module, so this
    module must not import it back.  It reads the seven attributes and nothing
    else.

    A *resolved* filter is assumed — every value has already been parsed and
    bounded by ``resolve_track_filters`` — with one deliberate exception that is
    checked here: a ``year``/``decade`` filter **raises** while
    :data:`RELEASE_DATE_COLUMN_AVAILABLE` is false.  The alternative is a
    statement that quietly answers an unfiltered list to a filtered question, and
    a silent wrong answer is the one failure mode this project will not ship.  The
    page never reaches it (the resolver keeps those two out of the applied set and
    prints why), so the raise is a guard against a future caller, not a path a
    reader can hit.
    """
    if filters is None:
        return TrackFilterSQL()

    clauses: list[str] = []
    params: dict[str, Any] = {}
    needs_features = False

    bpm_min = getattr(filters, "bpm_min", None)
    bpm_max = getattr(filters, "bpm_max", None)
    if bpm_min is not None:
        clauses.append("tf.tempo >= :bpm_min")
        params["bpm_min"] = float(bpm_min)
        needs_features = True
    if bpm_max is not None:
        clauses.append("tf.tempo <= :bpm_max")
        params["bpm_max"] = float(bpm_max)
        needs_features = True

    genre = getattr(filters, "genre", None)
    if genre:
        clauses.append(_GENRE_PREDICATE)
        params["genre"] = str(genre)

    mood = getattr(filters, "mood", None)
    if mood:
        if mood not in MOOD_QUADRANTS:
            raise ValueError(f"unknown mood: {mood!r}")
        # The two IS NOT NULLs are not decoration: ``_QUADRANT_CASE``'s ELSE arm
        # would otherwise label a track whose valence was never measured as
        # "Chill" — the exact silent default C-3 forbids.  A track with no
        # measured energy/valence has no mood, so a mood filter excludes it.
        clauses.append(
            "(tf.valence IS NOT NULL AND tf.energy IS NOT NULL"
            f" AND {_QUADRANT_CASE} = :mood)"
        )
        params["mood"] = str(mood)
        needs_features = True

    popularity = getattr(filters, "popularity_min", None)
    if popularity is not None:
        # No COALESCE: an artist with no popularity score has *no* popularity, so
        # a floor excludes it rather than reading it as zero.  5,026 of the 19,646
        # artist rows carry a score (measured 2026-09-28) and the page says the
        # filter is narrow rather than pretending the column is complete.
        clauses.append("a.popularity >= :popularity_min")
        params["popularity_min"] = int(popularity)

    for label, value, span in (
        ("year", getattr(filters, "year", None), 1),
        ("decade", getattr(filters, "decade", None), 10),
    ):
        if value is None:
            continue
        if not RELEASE_DATE_COLUMN_AVAILABLE:
            raise ValueError(
                f"a {label} filter cannot be applied: this schema has no release "
                "date on tracks or albums (see RELEASE_DATE_COLUMN_AVAILABLE)"
            )
        start = int(value)
        params[f"release_{label}_from"] = date(start, 1, 1)
        params[f"release_{label}_to"] = date(start + span, 1, 1)
        clauses.append(
            f"t.release_date >= CAST(:release_{label}_from AS date)"
            f" AND t.release_date < CAST(:release_{label}_to AS date)"
        )

    return TrackFilterSQL(
        where=" AND ".join(clauses),
        params=params,
        tf_join=(
            "LEFT JOIN track_features tf ON tf.track_id = t.id"
            if needs_features
            else ""
        ),
    )


def genre_tags(limit: int = 12) -> TextClause:
    """The genre tags this library's artists carry, most-carrying first (D-4).

    The sheet's genre chips are drawn from here rather than from a hard-coded
    list, so a chip always names a tag the library actually holds (605 distinct
    tags, measured 2026-09-28) instead of a genre the data has never heard of.
    The count is *artists carrying the tag*, not plays, because the filter itself
    is a per-artist fact.

    Latency, measured 2026-09-28 on the campaign's read-only proxy: **484 ms**,
    once per page render, which is why ``AnalyticsService.genre_tags`` caches it
    for the process's query-cache TTL — these tags change only when the genre
    sync writes, not per request.
    """
    return text(
        """
        SELECT genre_tag.tag AS tag, count(*) AS artists
        FROM artists a
        CROSS JOIN LATERAL jsonb_array_elements_text(
            COALESCE(a.genres, '[]'::jsonb)
        ) AS genre_tag(tag)
        WHERE genre_tag.tag IS NOT NULL AND btrim(genre_tag.tag) <> ''
        GROUP BY genre_tag.tag
        ORDER BY artists DESC, tag
        LIMIT :limit
        """
    ).bindparams(limit=int(limit))


def vibe_vector_coverage() -> TextClause:
    """How many tracks carry a 128-d vibe vector, and how many tracks exist.

    The surface states its own coverage instead of implying that every row was
    ranked on both terms: B-10's backfill is the roadmap item that raises it
    (KI-009), and its progress is a number this query reports rather than one a
    template hard-codes.
    """
    return text(
        """
        SELECT
            (SELECT count(*) FROM semantic_vibe_vectors)    AS with_vectors,
            (SELECT count(*) FROM tracks)                   AS tracks
        """
    )


# ---------------------------------------------------------------------------
# Create similar (D-3) — the two reads a proposed playlist is computed from
# ---------------------------------------------------------------------------
# Both are reads, and neither writes anything anywhere: D-3 computes a playlist
# and shows it as a preview, and writing one to Spotify is D-9's job behind
# A-11's scope check.  The arithmetic over these rows lives in
# ``spotify_ai.services.create_similar`` as plain functions, so every number the
# preview prints comes from a statement a test can execute and a rule a test can
# call.


def create_similar_source_tracks(track_ids: list[int]) -> TextClause:
    """The source tracks themselves, with the vectors the centroid is made of.

    One track when the source is a seed, the first :data:`SOURCE_TRACK_LIMIT`
    membership rows when it is a playlist — the caller decides which, and this
    statement answers for whatever ids it is handed.  It returns the **raw**
    vectors as pgvector text literals (``feature_vector_norm::text``,
    ``semantic_vibe_vector::text``) rather than a cosine: the centroid has to be
    averaged in Python, because ``avg`` over a ``vector`` column would leave the
    summation order to the planner and the item's first criterion is that the
    same inputs give the same list.

    ``has_features`` is what the ranking needs (a non-NULL
    ``feature_vector_norm``, migration 011) rather than the mere presence of a
    ``track_features`` row: a degenerate all-zero vector measures nothing, and
    ``services.create_similar.has_direction`` is the rule that refuses it.

    The joins are **LEFT**, the same rule D-5's source read states: a source
    track whose features or vibe vector are missing is still a track of the
    source, and the caller has to be able to see it and say so rather than have
    the join quietly shorten the source.
    """
    ids = [int(track_id) for track_id in track_ids]
    return text(
        """
        SELECT
            t.id                             AS track_id,
            COALESCE(t.name, '(unknown)')    AS name,
            COALESCE(a.name, '(unknown)')    AS artist_name,
            t.artist_id                      AS artist_id,
            t.spotify_uri                    AS spotify_uri,
            t.duration_ms                    AS duration_ms,
            tf.feature_vector_norm::text     AS feature_vector,
            sv.semantic_vibe_vector::text    AS vibe_vector
        FROM tracks t
        LEFT JOIN artists a                ON a.id = t.artist_id
        LEFT JOIN track_features tf        ON tf.track_id = t.id
        LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = t.id
        WHERE t.id = ANY(:track_ids)
        """
    ).bindparams(track_ids=ids)


def create_similar_candidates(
    feature_vector: str,
    *,
    vibe_vector: str | None = None,
    mood_column: str | None = None,
    mood_threshold: float | None = None,
    exclude_ids: list[int] | None = None,
    limit: int = SIMILAR_DEFAULT_LIMIT,
) -> TextClause:
    """Candidates ranked by their similarity to the source's **centroid**.

    ``feature_vector`` (and ``vibe_vector`` when the source has one) are the
    pgvector literals :func:`spotify_ai.services.create_similar.vector_text`
    renders; a ``None`` vibe vector is a source that carries no 128-d vector at
    all, and the vibe term is then absent for every row rather than zero for
    every row — which is why the ``CASE`` yields ``NULL`` and not ``0``, so the
    row's own reason can say the term did not apply.

    The score is E-2's expression, unchanged
    (:data:`SIMILAR_VIBE_WEIGHT`, :data:`SIMILAR_COSINE_BAND`), measured against
    the centroid instead of one seed:

        feature_similarity + SIMILAR_VIBE_WEIGHT * COALESCE(vibe_similarity, 0)

    It is returned as ``seed_score`` because it is *not* the row's final rank —
    the taste model's bounded bonus is applied over this shortlist in Python
    (``create_similar.rank_rows``), which is also why the caller asks for
    ``POOL_FACTOR`` rows per row it wants: this ``ORDER BY`` decides which
    candidates enter the pool, and a pool as narrow as the list could cut a row
    before the term that favours it was applied.

    ``ORDER BY seed_score DESC, track_id ASC`` is a total order, so the pool is
    deterministic for a given centroid.  The centroid is itself deterministic
    (sorted summation, four decimals), so the whole list is a function of its
    inputs.

    ``mood_column`` is accepted only from
    :data:`SIMILAR_MOOD_COLUMNS` — a mood is a column and a threshold, never a
    fragment of SQL — and ``exclude_ids`` keeps the source's own tracks out of
    its own similar list.
    """
    if mood_column is not None and mood_column not in SIMILAR_MOOD_COLUMNS:
        raise ValueError(
            f"unknown mood column {mood_column!r}: expected one of "
            f"{SIMILAR_MOOD_COLUMNS}"
        )
    if mood_column is not None and mood_threshold is None:
        raise ValueError("a mood column needs a threshold")
    low, high = SIMILAR_COSINE_BAND
    mood_clause = ""
    params: dict[str, Any] = {
        "feature_vector": feature_vector,
        "vibe_vector": vibe_vector,
        "exclude_ids": [int(track_id) for track_id in (exclude_ids or [])],
        "band_low": low,
        "band_high": high,
        "vibe_weight": SIMILAR_VIBE_WEIGHT,
        "limit": int(limit),
    }
    if mood_column is not None:
        mood_clause = f"AND tf.{mood_column} >= :mood_threshold"
        params["mood_threshold"] = mood_threshold
    return text(
        f"""
        WITH source AS (
            SELECT CAST(:feature_vector AS vector) AS feature_vector,
                   CAST(:vibe_vector AS vector)    AS vibe_vector
        ),
        scored AS (
            SELECT
                t.id                             AS track_id,
                COALESCE(t.name, '(unknown)')    AS name,
                COALESCE(a.name, '(unknown)')    AS artist_name,
                t.artist_id                      AS artist_id,
                t.spotify_uri                    AS spotify_uri,
                t.duration_ms                    AS duration_ms,
                1 - (tf.feature_vector_norm <=> src.feature_vector)
                                                 AS feature_similarity,
                CASE
                    WHEN src.vibe_vector IS NOT NULL
                     AND sv.semantic_vibe_vector IS NOT NULL
                    THEN 1 - (sv.semantic_vibe_vector <=> src.vibe_vector)
                END                              AS vibe_similarity,
                tf.energy                        AS energy,
                tf.valence                       AS valence,
                tf.danceability                  AS danceability,
                tf.instrumentalness              AS instrumentalness
            FROM track_features tf
            JOIN tracks t                      ON t.id = tf.track_id
            CROSS JOIN source src
            LEFT JOIN artists a                ON a.id = t.artist_id
            LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = tf.track_id
            WHERE tf.feature_vector_norm IS NOT NULL
              AND (1 - (tf.feature_vector_norm <=> src.feature_vector))
                  BETWEEN :band_low AND :band_high
              AND (
                    src.vibe_vector IS NULL
                 OR sv.semantic_vibe_vector IS NULL
                 OR (1 - (sv.semantic_vibe_vector <=> src.vibe_vector))
                    BETWEEN :band_low AND :band_high
              )
              {mood_clause}
              AND NOT (t.id = ANY(:exclude_ids))
        )
        SELECT
            scored.*,
            feature_similarity
                + :vibe_weight * COALESCE(vibe_similarity, 0)   AS seed_score
        FROM scored
        ORDER BY seed_score DESC, track_id ASC
        LIMIT :limit
        """
    ).bindparams(**params)


# ---------------------------------------------------------------------------
# Library grid (D-1) — the playlist shelf, its sorts, its filters and its counts
# ---------------------------------------------------------------------------

#: The sort orders D-1's sheet offers, in the order the sheet renders them.
#:
#: ``custom`` is *the library's own arrangement*: the order the playlists were
#: imported and curated in, which ``user_playlists.id`` carries.  It is the only
#: arrangement this database holds — a user-chosen drag order would need a
#: position column the schema does not have, and adding one is DDL on the cloud
#: instance (out of scope for this item; recorded in the D-1 report).
#: ``name`` is alphabetical on the case-folded name.  ``recency`` is the most
#: recently *modified* first, which for a playlist is what "recently added"
#: means: ``last_modified DESC``.  948 of the 1,739 rows carry no
#: ``last_modified`` — every row the Spotify-API import wrote, whose ids are
#: ``spotify:playlist:…``; the 791 rows the account-archive and Skiley imports
#: wrote all carry one — so the undated ones fall in after the dated ones ordered
#: by ``created_at``, newest import first, rather than being dropped or sorted
#: arbitrarily.  Measured 2026-09-28 by scheme, not assumed.
LIBRARY_SORTS: tuple[str, ...] = ("custom", "name", "recency")

#: The filter D-1's sheet offers.  ``all`` is canonical rather than a missing
#: parameter: the page echoes the filter it applied, and "no filter" is one of
#: its values.
LIBRARY_FILTERS: tuple[str, ...] = ("all", "owned", "followed")

#: Which ``ORDER BY`` each sort names.  Every one ends in ``p.id``: a sort has to
#: be total, or the same URL can render two different grids (and a test that
#: compares an order against itself becomes flaky).
_LIBRARY_ORDERS: dict[str, str] = {
    "custom": "c.id",
    "name": "lower(c.name), c.id",
    "recency": "c.last_modified DESC NULLS LAST, c.created_at DESC, c.id DESC",
}

#: The ownership classification, as one CTE pair every library statement shares.
#:
#: The schema holds no ``owner`` column: the account-data import stored a
#: playlist's name, track count and last-modified date and nothing about who
#: owns it, and the Spotify API call that would answer it is not reachable from
#: a page render.  What the import *did* store is ``playlist_tracks.added_by`` —
#: the Spotify user who added each track.  That is the same fact from the other
#: side: a playlist whose tracks were all added by one user, the account holder,
#: is the account's own; a playlist carrying a track that somebody else added is
#: a playlist the account follows.
#:
#: The account holder is the ``added_by`` that accounts for the most *tracks*
#: (measured 2026-09-28: ``willexmen`` added 360,067 of the 364,793 additions,
#: the other 21 ids a few thousand between them).  Deriving it from the data
#: rather than naming it in config keeps the statement true on a second account,
#: and it is the difference D-1's own sheet renders.
#:
#: **What this cannot see, stated rather than hidden.**  ``added_by`` is only as
#: complete as the import that wrote it: the Spotify-API ingest fills it
#: (``services/ingest_service``), the account-archive and Skiley file imports
#: never did, so 744 of the 1,739 playlists have no addition naming a user at all
#: and 90 have no tracks.  Both classify as *owned* — which is what they are
#: (Skiley generated them for the account) — but this statement does not *prove*
#: it for those 834.  21 playlists carry another user's id: 17 whose every
#: addition is somebody else's and 2 where the account is mixed in, which is the
#: *followed* half.  A playlist the account follows whose tracks the account
#: itself added is indistinguishable here, and would need the stored owner that
#: D-2's metadata row ("owner, track count, total duration") asks for.
_OWNERSHIP_CTES = """
        pairs AS (
            SELECT pt.playlist_id AS playlist_id,
                   pt.added_by    AS added_by,
                   count(*)       AS additions
            FROM playlist_tracks pt
            WHERE pt.added_by IS NOT NULL AND pt.added_by <> ''
            GROUP BY 1, 2
        ),
        account AS (
            SELECT pair.added_by AS spotify_user
            FROM pairs pair
            GROUP BY pair.added_by
            ORDER BY sum(pair.additions) DESC, pair.added_by
            LIMIT 1
        ),
        followed_playlists AS (
            SELECT DISTINCT pair.playlist_id AS playlist_id
            FROM pairs pair, account
            WHERE pair.added_by <> account.spotify_user
        )
"""

#: The ownership column every library statement selects.  ``followed_playlists``
#: is a LEFT JOIN, so this is false for a playlist with no foreign addition —
#: including the 834 with no addition rows at all (see :data:`_OWNERSHIP_CTES`).
_LIBRARY_OWNERSHIP = (
    "CASE WHEN followed.playlist_id IS NULL THEN 'owned' ELSE 'followed' END"
)


def library_grid(
    sort: str = "custom",
    ownership: str = "all",
    query: str | None = None,
    filters: Any = None,
) -> TextClause:
    """One page of the library grid (roadmap **D-1**, filters by **D-4**).

    The statement is *one* scan of ``playlist_tracks`` whatever the caller asks
    for.  The two CTEs in :data:`_OWNERSHIP_CTES` classify every playlist; the
    grid filters and orders the 1,739 rows of ``user_playlists`` on top of them.

    Parameters:
        sort: one of :data:`LIBRARY_SORTS`.  An unknown value is the caller's
            problem — the page resolves the request against the canonical tuple
            first, so a bad query string renders the default sort rather than
            raising here.
        ownership: ``owned``, ``followed`` or ``all`` (see
            :data:`LIBRARY_FILTERS`).
        query: the search box.  ``None``/empty means no name filter; a term is
            matched against the playlist name, case-insensitively, anywhere in
            it, with LIKE's own wildcards escaped (:func:`_like_term`).
        filters: a resolved D-4 filter set (:func:`track_filter_sql`), or
            ``None``.  **The library holds playlists, not tracks**, so a filter
            over a track's columns narrows the grid to the playlists that
            *contain* a matching track — a ``matching`` CTE, ``DISTINCT
            playlist_id``, joined to the shelf.  With no filters the statement is
            exactly the D-1 text (no extra CTE, no extra scan).

    Returns:
        A statement whose row carries the card's own columns — ``id``,
        ``name``, ``description``, ``last_modified``, ``track_count``,
        ``total_duration_ms``, ``ownership`` — plus the three counts the sheet
        renders: ``matched_total``, ``matched_owned`` and ``matched_followed``
        for the *current search and filters*, so a filter chip can say "Owned
        1,720" without a second round trip.  The counts ride on every row as
        scalar subqueries over the materialised ``cards`` CTE, which is why an
        empty grid carries no counts and the service asks :func:`library_counts`
        instead.

    Latency, measured 2026-09-28 against the campaign's read-only proxy
    (``EXPLAIN (ANALYZE, BUFFERS)``, server-side): **779 ms for the statement
    itself**, and **983 ms–1,967 ms** end to end through
    :meth:`AnalyticsService.library_grid` on the same day.  The 636,229-row
    ``playlist_tracks`` scan is nearly all of it — ``added_by`` is not indexed and
    this item may not run DDL on the cloud instance, so the classification is a
    sequential aggregate per request.  Same class as E-9's measured 490–990 ms
    search over unindexed name columns, and it is the honest cost of a filter the
    framework cannot answer from a stored column.

    A D-4 filter set costs a **second** pass over ``playlist_tracks`` — but only
    when one is applied, and it is *cheaper* than the classification pass it joins:
    measured 2026-09-28, ``bpm_min=100&bpm_max=140&genre=hip hop&mood=Angry&
    popularity_min=40`` executes in **665 ms server-side** and returns 564 of the
    1,739 playlists, because the predicates cut the 636,229 rows down before the
    ``DISTINCT``.  That is inside the D-1 number above, so a filtered library page
    is not slower than the unfiltered one.
    """
    if sort not in LIBRARY_SORTS:
        raise ValueError(f"unknown library sort: {sort!r}")
    if ownership not in LIBRARY_FILTERS:
        raise ValueError(f"unknown library filter: {ownership!r}")
    term = (query or "").strip()
    # The predicates are *built*, not bound as nullable parameters.  A bound
    # ``None`` reaches asyncpg without a type — ``AmbiguousParameterError: could
    # not determine data type of parameter $3`` — because ``:p IS NULL`` gives
    # Postgres nothing to infer from (measured 2026-09-28, the first version of
    # this statement).  A clause that is only present when it applies has no such
    # hole, and it reads better too: with no search and no filter the grid is a
    # plain ``SELECT`` over the 1,739 rows.
    search = "WHERE p.name ILIKE :pattern ESCAPE '\\'" if term else ""
    filter_ = "WHERE c.ownership = :ownership" if ownership != "all" else ""
    track_filters = track_filter_sql(filters)
    matching_cte = ""
    matching_join = ""
    if track_filters.active:
        matching_cte = f""",
        matching AS (
            SELECT DISTINCT pt.playlist_id AS playlist_id
            FROM playlist_tracks pt
            JOIN tracks t ON t.id = pt.track_id
            {track_filters.tf_join}
            LEFT JOIN artists a ON a.id = t.artist_id
            WHERE {track_filters.where}
        )"""
        matching_join = "JOIN matching m ON m.playlist_id = p.id"
    return text(
        f"""
        WITH {_OWNERSHIP_CTES}{matching_cte},
        cards AS (
            SELECT p.id                 AS id,
                   p.name               AS name,
                   p.description        AS description,
                   p.spotify_id         AS spotify_id,
                   p.last_modified      AS last_modified,
                   p.created_at         AS created_at,
                   p.track_count        AS track_count,
                   p.total_duration_ms  AS total_duration_ms,
                   {_LIBRARY_OWNERSHIP} AS ownership
            FROM user_playlists p
            LEFT JOIN followed_playlists followed
                   ON followed.playlist_id = p.id
            {matching_join}
            {search}
        )
        SELECT c.id,
               c.name,
               c.description,
               c.spotify_id,
               c.last_modified,
               COALESCE(c.track_count, 0)       AS track_count,
               COALESCE(c.total_duration_ms, 0) AS total_duration_ms,
               c.ownership,
               (SELECT count(*) FROM cards)                                   AS matched_total,
               (SELECT count(*) FROM cards WHERE cards.ownership = 'owned')   AS matched_owned,
               (SELECT count(*) FROM cards WHERE cards.ownership = 'followed') AS matched_followed
        FROM cards c
        {filter_}
        ORDER BY {_LIBRARY_ORDERS[sort]}
        """
    ).bindparams(
        **{
            **(track_filters.params),
            **({"pattern": f"%{_like_term(term)}%"} if term else {}),
            **({"ownership": ownership} if ownership != "all" else {}),
        }
    )


def library_counts(query: str | None = None, filters: Any = None) -> TextClause:
    """The library's per-filter counts on their own (roadmap **D-1**, **D-4**).

    The grid statement carries the counts on its rows, which it cannot do when
    the grid is empty — a search that matches nothing, or a filter with no rows.
    This is the same classification and the same one-scan cost, returning the
    counts as a single row, and the service calls it only in that case so a
    normal page load reads ``playlist_tracks`` once instead of twice.

    *filters* is a resolved D-4 filter set and narrows the counts exactly as it
    narrows the grid: with one applied, "Owned 1,720" means 1,720 **matching**
    playlists the account owns, which is the number D-4's acceptance line calls
    "the result count updates as filters change".

    Returns:
        ``total``, ``owned`` and ``followed`` counts for *query* and *filters*.
    """
    term = (query or "").strip()
    # Same rule as the grid's: a clause only when it applies, so no parameter
    # reaches asyncpg without a type (see :func:`library_grid`).
    search = "WHERE p.name ILIKE :pattern ESCAPE '\\'" if term else ""
    track_filters = track_filter_sql(filters)
    matching_cte = ""
    matching_join = ""
    if track_filters.active:
        matching_cte = f""",
        matching AS (
            SELECT DISTINCT pt.playlist_id AS playlist_id
            FROM playlist_tracks pt
            JOIN tracks t ON t.id = pt.track_id
            {track_filters.tf_join}
            LEFT JOIN artists a ON a.id = t.artist_id
            WHERE {track_filters.where}
        )"""
        matching_join = "JOIN matching m ON m.playlist_id = p.id"
    return text(
        f"""
        WITH {_OWNERSHIP_CTES}{matching_cte},
        cards AS (
            SELECT {_LIBRARY_OWNERSHIP} AS ownership
            FROM user_playlists p
            LEFT JOIN followed_playlists followed
                   ON followed.playlist_id = p.id
            {matching_join}
            {search}
        )
        SELECT count(*)                                   AS total,
               count(*) FILTER (WHERE cards.ownership = 'owned')    AS owned,
               count(*) FILTER (WHERE cards.ownership = 'followed') AS followed
        FROM cards
        """
    ).bindparams(
        **{
            **(track_filters.params),
            **({"pattern": f"%{_like_term(term)}%"} if term else {}),
        }
    )


# ---------------------------------------------------------------------------
# Playlist detail (D-2): the header, the feature averages, one page of tracks
# ---------------------------------------------------------------------------

#: How many tracks one page of the playlist detail shows, and the ceiling a
#: caller may ask for.  Deliberately larger than the history's page: a playlist
#: is read as a list, not as a stream of events, and 50 rows is still one
#: request a phone can absorb.
PLAYLIST_TRACKS_LIMIT_DEFAULT = 50
PLAYLIST_TRACKS_LIMIT_MAX = 200


def playlist_header(playlist_id: int) -> TextClause:
    """One playlist's metadata — the D-2 header, or no rows when it is gone.

    Every field the roadmap's D-2 row names as *playlist metadata* is derived
    from the playlist's own membership rows, not from the columns
    ``user_playlists`` was imported with:

    * ``ownership`` — the **same** classification D-1's grid renders, from
      :data:`_OWNERSHIP_CTES`.  Reusing the CTEs rather than re-deriving it
      locally is what keeps the header and the grid from disagreeing about the
      same playlist; a per-playlist shortcut ("its own additions name more than
      one user") would call the 17 playlists whose every addition is somebody
      else's *owned*, which the grid calls *followed*.
    * ``owner`` — the ``added_by`` that accounts for the most additions **inside
      this playlist** (``mode() WITHIN GROUP``), i.e. who curates it.
    * ``account`` — the account holder's own id, the same global mode the CTEs
      derive, so the page can say *whose* playlist an owned one is.
    * ``track_count`` — counted over ``playlist_tracks`` ⋈ ``tracks``: a
      membership row whose track no longer exists cannot be listed, so it is not
      counted either.  Measured 2026-09-28: all 636,229 membership rows resolve,
      so this equals the raw membership count today.
    * ``total_duration_ms`` — ``sum(tracks.duration_ms)``.  This is the field
      D-2 exists to fix: ``user_playlists.total_duration_ms`` is **0 for all
      1,739 rows** (the import stored the column and never filled it), so a
      "real durations" header has to sum the track rows
      (``COALESCE``/``SUM`` ignore the NULLs).
    * ``first_added_at`` / ``last_added_at`` — ``min``/``max`` of
      ``playlist_tracks.added_at``, over the rows that carry one (364,793 of
      636,229; the rest are NULL and the page says "unknown" rather than
      inventing a date).

    Cost, measured 2026-09-28 on the campaign's database: the ownership CTEs
    scan ``playlist_tracks`` exactly once, as they do on the grid — see
    :func:`library_grid` for the 779 ms that scan costs and why it is not
    indexed (no DDL on the cloud instance from this item).
    """
    return text(
        f"""
        WITH {_OWNERSHIP_CTES}
        SELECT
            p.id                AS id,
            p.name              AS name,
            p.description       AS description,
            p.spotify_id        AS spotify_id,
            p.last_modified     AS last_modified,
            {_LIBRARY_OWNERSHIP} AS ownership,
            (SELECT account.spotify_user FROM account) AS account,
            (
                SELECT mode() WITHIN GROUP (ORDER BY pt.added_by)
                FROM playlist_tracks pt
                WHERE pt.playlist_id = p.id
                  AND pt.added_by IS NOT NULL AND pt.added_by <> ''
            )                   AS owner,
            (
                SELECT count(*)
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                WHERE pt.playlist_id = p.id
            )                   AS track_count,
            (
                SELECT COALESCE(sum(t.duration_ms), 0)
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                WHERE pt.playlist_id = p.id
            )                   AS total_duration_ms,
            (
                SELECT min(pt.added_at) FROM playlist_tracks pt
                WHERE pt.playlist_id = p.id AND pt.added_at IS NOT NULL
            )                   AS first_added_at,
            (
                SELECT max(pt.added_at) FROM playlist_tracks pt
                WHERE pt.playlist_id = p.id AND pt.added_at IS NOT NULL
            )                   AS last_added_at
        FROM user_playlists p
        LEFT JOIN followed_playlists followed ON followed.playlist_id = p.id
        WHERE p.id = :playlist_id
        """
    ).bindparams(playlist_id=int(playlist_id))


def playlist_feature_averages(playlist_id: int) -> TextClause:
    """The mean audio features of a playlist, and how many tracks carry them.

    Averages over the playlist's **membership rows** joined to
    ``track_features``, so a track listed twice counts twice — that is the
    playlist's own shape, and D-5's dedupe is the item that changes it.  A track
    with no feature row is simply not in the average; ``tracks_with_features``
    is returned beside the means so the page can say what the average covers
    instead of implying it covers the playlist.
    """
    return text(
        """
        SELECT
            count(*)                    AS tracks_with_features,
            avg(tf.danceability)        AS danceability,
            avg(tf.energy)              AS energy,
            avg(tf.loudness)            AS loudness,
            avg(tf.speechiness)         AS speechiness,
            avg(tf.acousticness)        AS acousticness,
            avg(tf.instrumentalness)    AS instrumentalness,
            avg(tf.liveness)            AS liveness,
            avg(tf.valence)             AS valence,
            avg(tf.tempo)               AS tempo
        FROM playlist_tracks pt
        JOIN track_features tf ON tf.track_id = pt.track_id
        WHERE pt.playlist_id = :playlist_id
        """
    ).bindparams(playlist_id=int(playlist_id))


def playlist_tracks_page(
    playlist_id: int,
    limit: int = PLAYLIST_TRACKS_LIMIT_DEFAULT,
    after_position: Any = None,
    after_id: Any = None,
    filters: Any = None,
) -> TextClause:
    """One page of a playlist's tracks, in the playlist's own order (D-2, **D-4**).

    The ordering is ``(pt.position, pt.id)`` and the cursor is the same pair
    compared with ``>`` — keyset, not ``OFFSET``, which is what "paging is
    stable" asks for: a re-import that inserts a row between two requests cannot
    push a row past a page boundary, so a reader cannot see one twice or miss
    one.  ``position`` carries the playlist's order and is unique per playlist
    today (0 of 1,739 playlists have a duplicate, measured 2026-09-28); the row
    id is the tie-breaker, so an ever-duplicated position still pages.

    The projection is the shape the shared dual-action row (B-6) reads — name,
    artist, ``spotify_uri`` and ``track_id`` — plus the row's own position,
    duration and addition moment.

    A membership row whose ``track_id`` is NULL or dangling (the FK is
    ``ON DELETE SET NULL``) is not a row: there is no name, no artist and no
    Spotify identity to render.  The INNER JOIN drops it, and
    :func:`playlist_header` counts over the same join so the header's track
    count and the pages agree by construction.

    *filters* is a resolved D-4 filter set and narrows the page to the tracks in
    this playlist that match it — the playlist half of D-4's "applied to a
    playlist or to the library".  Paging stays keyset over the *filtered* order,
    so a cursor is still a position in the playlist's own sequence and the pages
    cannot overlap or skip: the filter only decides which rows are eligible.
    ``track_features`` is joined only when a predicate reads it.

    Parameters:
        limit: page size.
        after_position, after_id: the last row already delivered.  Both are
            given together or neither; neither means the first page.  The
            ``CAST(...) IS NULL`` guard short-circuits rather than relying on
            NULL comparison semantics, and both halves carry an explicit cast
            because a castless ``:p IS NULL`` reaches asyncpg without a type
            (D-1's measured ``AmbiguousParameterError``).
        filters: a resolved filter set, or ``None`` for the whole playlist.
    """
    track_filters = track_filter_sql(filters)
    filter_ = f"AND {track_filters.where}" if track_filters.active else ""
    return text(
        f"""
        SELECT
            pt.id               AS playlist_track_id,
            pt.position         AS position,
            pt.added_at         AS added_at,
            pt.added_by         AS added_by,
            t.id                AS track_id,
            t.name              AS name,
            COALESCE(a.name, '(unknown)') AS artist_name,
            t.spotify_uri       AS spotify_uri,
            t.duration_ms       AS duration_ms,
            {_ARTIST_GENRE_TAG} AS genre
        FROM playlist_tracks pt
        JOIN tracks t ON t.id = pt.track_id
        {track_filters.tf_join}
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE pt.playlist_id = :playlist_id
          {filter_}
          AND (
              CAST(:after_position AS integer) IS NULL
              OR (pt.position, pt.id) > (
                  CAST(:after_position AS integer), CAST(:after_id AS bigint)
              )
          )
        ORDER BY pt.position, pt.id
        LIMIT :limit
        """
    ).bindparams(
        playlist_id=int(playlist_id),
        limit=int(limit),
        after_position=after_position,
        after_id=after_id,
        **track_filters.params,
    )


def playlist_filtered_track_count(playlist_id: int, filters: Any) -> TextClause:
    """How many of a playlist's tracks match a D-4 filter set.

    The page's rows cannot carry this count: a cursor past the end of the
    filtered list returns no rows at all, and a count that only exists when there
    is something to count is the trap D-1's empty grid already documented.  So
    the header's "N of M tracks match" is this statement, run only when a filter
    is applied — with no filter the count *is* the header's ``track_count`` and
    no second read happens.

    Counted over the same join as :func:`playlist_tracks_page` and the same
    predicate fragment (:func:`track_filter_sql`), so the number the header
    states and the rows the page renders cannot disagree.

    Refuses an empty filter set: with nothing to apply, this would be a second
    read of a number the header already carries.
    """
    track_filters = track_filter_sql(filters)
    if not track_filters.active:
        raise ValueError("playlist_filtered_track_count needs at least one filter")
    return text(
        f"""
        SELECT count(*) AS matched_tracks
        FROM playlist_tracks pt
        JOIN tracks t ON t.id = pt.track_id
        {track_filters.tf_join}
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE pt.playlist_id = :playlist_id
          AND {track_filters.where}
        """
    ).bindparams(playlist_id=int(playlist_id), **track_filters.params)


# ---------------------------------------------------------------------------
# Playlist insights (D-6): ``playlist_tracks`` ⋈ ``listening_history`` on track_id
# ---------------------------------------------------------------------------

#: How many tracks the insight lists show at once (most played, neglected,
#: artists) — and the ceiling a caller may ask for.  Same order of magnitude as
#: the D-2 page size: these are lists a phone scrolls, not exports.
PLAYLIST_INSIGHTS_LIMIT_DEFAULT = 20
PLAYLIST_INSIGHTS_LIMIT_MAX = 100

#: The playlist's own membership rows, resolved against ``tracks`` — the left
#: side of every D-6 statement.  A membership row whose track no longer exists
#: (the FK is ``ON DELETE SET NULL``) has no name and no Spotify identity, so it
#: is not a track this page can say anything about; the INNER JOIN drops it, the
#: same way :func:`playlist_header` and :func:`playlist_tracks_page` do.
#:
#: Written once because **both** sides of the D-6 join have to be the same set:
#: the played count is "these tracks have a play" and the neglected list is
#: "these tracks do not", which is only the complement of the other if the two
#: statements count over the identical rows.
_PLAYLIST_MEMBER_CTE = """
        member_rows AS (
            SELECT pt.track_id AS track_id,
                   pt.position AS position
            FROM playlist_tracks pt
            JOIN tracks t ON t.id = pt.track_id
            WHERE pt.playlist_id = :playlist_id
        )
"""

#: The playlist's plays, keyed by ``track_id``.
#:
#: This is the join the roadmap's D-6 row names, and its shape is forced by the
#: schema: ``listening_history`` carries **no playlist column** (verified
#: 2026-09-28 against ``information_schema.columns``: the table's columns are
#: id, ts, platform, ms_played, conn_country, track_id, reason_start, reason_end,
#: shuffle, skipped, offline, incognito_mode, data_source), so a play reaches a
#: playlist only through its track.  The join is driven *from* ``member_rows``
#: rather than the other way round: ``ix_listening_history_track_id`` turns it
#: into one indexed pass per track in the playlist instead of an aggregate over
#: all 271,650 plays.
#:
#: A row here means "there is at least one play of this track", which is exactly
#: what the neglected list negates.  A play that was skipped still wrote its row,
#: so a skipped track is *played*, not neglected — the honest reading of the only
#: fact stored: the event exists.
_PLAYLIST_PLAYS_CTE = """
        playlist_plays AS (
            SELECT lh.track_id          AS track_id,
                   count(*)             AS plays,
                   sum(lh.ms_played)    AS ms_played,
                   min(lh.ts)           AS first_play_at,
                   max(lh.ts)           AS last_play_at
            FROM listening_history lh
            JOIN member_rows m ON m.track_id = lh.track_id
            GROUP BY lh.track_id
        )
"""


def playlist_play_coverage(playlist_id: int) -> TextClause:
    """How much of a playlist the play history actually covers (roadmap **D-6**).

    One row, every number a scalar subquery over the same two sets, so the page
    can state the coverage without a second round trip:

    * ``tracks`` — the playlist's membership rows that resolve to a track, the
      same count D-2's header shows.
    * ``distinct_tracks`` — how many *different* tracks those rows name.  The
      join is by ``track_id``, so every play figure is per distinct track: a
      track listed twice is one track to the history.
    * ``played_tracks`` / ``never_played_tracks`` — the split the D-6 row exists
      for ("which tracks you never actually played"), and its denominator.
    * ``total_plays`` / ``total_ms_played`` — summed over distinct tracks, so a
      duplicated membership row cannot count one track's plays twice.
    * ``first_play_at`` / ``last_play_at`` — the window of the playlist's tracks
      in the history, ``NULL`` when nothing in it was ever played.
    * ``plays_per_played_track`` — the mean, ``0`` when nothing was played.
    * ``played_share`` — played over distinct, the fraction the page shows.
    """
    return text(
        f"""
        WITH {_PLAYLIST_MEMBER_CTE},
        {_PLAYLIST_PLAYS_CTE},
        distinct_tracks AS (
            SELECT DISTINCT track_id FROM member_rows
        ),
        played AS (
            SELECT d.track_id       AS track_id,
                   p.plays          AS plays,
                   p.ms_played      AS ms_played,
                   p.first_play_at  AS first_play_at,
                   p.last_play_at   AS last_play_at
            FROM distinct_tracks d
            JOIN playlist_plays p ON p.track_id = d.track_id
        )
        SELECT
            (SELECT count(*) FROM member_rows)     AS tracks,
            (SELECT count(*) FROM distinct_tracks) AS distinct_tracks,
            (SELECT count(*) FROM played)          AS played_tracks,
            (SELECT count(*) FROM distinct_tracks)
                - (SELECT count(*) FROM played)    AS never_played_tracks,
            COALESCE((SELECT sum(plays) FROM played), 0)     AS total_plays,
            COALESCE((SELECT sum(ms_played) FROM played), 0) AS total_ms_played,
            (SELECT min(first_play_at) FROM played)          AS first_play_at,
            (SELECT max(last_play_at) FROM played)           AS last_play_at,
            COALESCE(round(
                (SELECT sum(plays) FROM played)::numeric
                / NULLIF((SELECT count(*) FROM played), 0), 2
            ), 0)                                            AS plays_per_played_track,
            COALESCE(round(
                (SELECT count(*) FROM played)::numeric
                / NULLIF((SELECT count(*) FROM distinct_tracks), 0), 4
            ), 0)                                            AS played_share
        """
    ).bindparams(playlist_id=int(playlist_id))


def playlist_track_plays(
    playlist_id: int, limit: int = PLAYLIST_INSIGHTS_LIMIT_DEFAULT
) -> TextClause:
    """Per-track plays for a playlist, most played first — first and last play.

    One row per **distinct track** in the playlist (the join is by ``track_id``,
    so a track listed twice is one row here and its membership rows' positions
    are collapsed to the first one).  ``play_count`` is ``0`` with NULL first/last
    play for a track the history never saw — the same rows
    :func:`playlist_never_played` returns, kept here so one statement answers
    "what is played most and when was it last played" for the whole playlist.

    Ordering is total: plays descending, then the most recent play, then name and
    id — the same inputs always render the same list.
    """
    return text(
        f"""
        WITH {_PLAYLIST_MEMBER_CTE},
        {_PLAYLIST_PLAYS_CTE},
        distinct_tracks AS (
            SELECT m.track_id AS track_id, min(m.position) AS position
            FROM member_rows m
            GROUP BY m.track_id
        )
        SELECT
            d.track_id                     AS track_id,
            d.position                     AS position,
            t.name                         AS name,
            COALESCE(a.name, '(unknown)')  AS artist_name,
            t.spotify_uri                  AS spotify_uri,
            t.duration_ms                  AS duration_ms,
            COALESCE(p.plays, 0)           AS play_count,
            COALESCE(p.ms_played, 0)       AS ms_played,
            p.first_play_at                AS first_play_at,
            p.last_play_at                 AS last_play_at
        FROM distinct_tracks d
        JOIN tracks t ON t.id = d.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        LEFT JOIN playlist_plays p ON p.track_id = d.track_id
        ORDER BY COALESCE(p.plays, 0) DESC, p.last_play_at DESC NULLS LAST,
                 t.name, d.track_id
        LIMIT :limit
        """
    ).bindparams(playlist_id=int(playlist_id), limit=int(limit))


def playlist_never_played(
    playlist_id: int, limit: int = PLAYLIST_INSIGHTS_LIMIT_DEFAULT
) -> TextClause:
    """The playlist's tracks with no play in 17 years of history (**D-6**).

    The neglected list — the answer the roadmap says this page can give and the
    Spotify-side insights cannot, because ours crosses the playlist with the
    whole ``listening_history``.

    The set is the **complement of the played set by construction**, not by a
    second, independently written predicate: it is the same
    :data:`_PLAYLIST_MEMBER_CTE` left-joined to the same
    :data:`_PLAYLIST_PLAYS_CTE` and filtered on ``p.track_id IS NULL``.  A played
    track therefore cannot appear here — it has a row in ``playlist_plays``, so
    the left join matches and the filter drops it — which is the property a test
    asserts against the real database.

    Ordered by the playlist's own position so the page reads like the playlist,
    with the row id breaking a duplicated position.
    """
    return text(
        f"""
        WITH {_PLAYLIST_MEMBER_CTE},
        {_PLAYLIST_PLAYS_CTE}
        SELECT
            m.track_id                    AS track_id,
            min(m.position)               AS position,
            t.name                        AS name,
            COALESCE(a.name, '(unknown)') AS artist_name,
            t.spotify_uri                 AS spotify_uri,
            t.duration_ms                 AS duration_ms
        FROM member_rows m
        LEFT JOIN playlist_plays p ON p.track_id = m.track_id
        JOIN tracks t ON t.id = m.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE p.track_id IS NULL
        GROUP BY m.track_id, t.name, a.name, t.spotify_uri, t.duration_ms
        ORDER BY min(m.position), m.track_id
        LIMIT :limit
        """
    ).bindparams(playlist_id=int(playlist_id), limit=int(limit))


def playlist_tempo_distribution(playlist_id: int) -> TextClause:
    """How a playlist's tracks fall across the tempo buckets (roadmap **D-6**).

    The buckets are :data:`TEMPO_EDGES`' — the same four the C-8 breakdown uses,
    from the *same* :data:`_TEMPO_CASE` expression, so the playlist page and the
    library-wide tempo chart cannot bucket a tempo differently.  Each count is a
    ``FILTER`` over one ``mapped`` row set, which is what makes them exhaustive:
    the columns are built from ``TEMPO_EDGES`` itself, so they cover every branch
    of the CASE, and their sum is ``tracks_with_tempo`` by construction.

    A membership row with no feature row, or a tempo that is NULL or not
    positive, is excluded and counted in neither — ``tracks_with_tempo`` is the
    stated denominator instead of an implied one.  Each bucket's share is
    selected beside its count (not divided in Python), so every figure the page
    shows is a column of this statement.
    """
    buckets = ", ".join(
        f"count(*) FILTER (WHERE bucket = '{name}') AS {name.lower()}, "
        f"COALESCE(round(count(*) FILTER (WHERE bucket = '{name}')::numeric "
        f"/ NULLIF(count(*), 0), 4), 0) AS {name.lower()}_share"
        for name, _label, _low, _high in TEMPO_EDGES
    )
    return text(
        f"""
        WITH {_PLAYLIST_MEMBER_CTE},
        mapped AS (
            SELECT {_TEMPO_CASE} AS bucket
            FROM member_rows m
            JOIN track_features tf ON tf.track_id = m.track_id
            WHERE tf.tempo IS NOT NULL AND tf.tempo > 0
        )
        SELECT
            count(*) AS tracks_with_tempo,
            {buckets}
        FROM mapped
        """
    ).bindparams(playlist_id=int(playlist_id))


def playlist_mood_distribution(playlist_id: int) -> TextClause:
    """How a playlist's tracks fall across the valence/energy quadrants (**D-6**).

    :data:`MOOD_QUADRANTS`' four names, from the same :data:`_QUADRANT_CASE` the
    C-3 mood map counts with — one definition of what *Happy* means, so the
    playlist's distribution and the map's quadrants agree.  The columns are built
    from the tuple, so they are exhaustive over the CASE's branches and sum to
    ``tracks_with_mood``.  Each quadrant's share, like the tempo buckets', is
    selected beside its count.

    Both ``valence`` and ``energy`` are filtered NOT NULL: a track missing either
    has no quadrant and is excluded rather than defaulted into one (the C-3 rule,
    which is why ``ELSE 'Chill'`` is only reachable with a real valence/energy
    pair).
    """
    quadrants = ", ".join(
        f"count(*) FILTER (WHERE quadrant = '{name}') AS {name.lower()}, "
        f"COALESCE(round(count(*) FILTER (WHERE quadrant = '{name}')::numeric "
        f"/ NULLIF(count(*), 0), 4), 0) AS {name.lower()}_share"
        for name in MOOD_QUADRANTS
    )
    return text(
        f"""
        WITH {_PLAYLIST_MEMBER_CTE},
        mapped AS (
            SELECT {_QUADRANT_CASE} AS quadrant
            FROM member_rows m
            JOIN track_features tf ON tf.track_id = m.track_id
            WHERE tf.valence IS NOT NULL AND tf.energy IS NOT NULL
        )
        SELECT
            count(*) AS tracks_with_mood,
            {quadrants}
        FROM mapped
        """
    ).bindparams(playlist_id=int(playlist_id))


def playlist_artist_concentration(
    playlist_id: int, limit: int = PLAYLIST_INSIGHTS_LIMIT_DEFAULT
) -> TextClause:
    """Who a playlist is made of, and how concentrated that is (**D-6**).

    One row per artist, most-represented first, each carrying the three figures
    the page states beside the list:

    * ``share`` — the artist's tracks over the playlist's membership rows that
      resolve (the same denominator as ``tracks`` in
      :func:`playlist_play_coverage`, so the shares sum to 1 over the artists).
    * ``top_tracks`` / ``distinct_artists`` / ``top_artist`` / ``top_share`` —
      the concentration's two ends, named: the most-represented artist and how
      much of the playlist it holds.
    * ``herfindahl`` — ``sum(share²)`` over every artist, the standard
      concentration index: ``1.0`` when one artist has the whole playlist,
      ``1/distinct_artists`` when they are all equal.  It rides on every row
      (a window over the grouped rows) so the list and the index cannot be
      computed from different sets.

    An artist with no name is ``(unknown)`` rather than dropped, so the shares
    stay truthful about a track whose ``artist_id`` is NULL.
    """
    return text(
        f"""
        WITH {_PLAYLIST_MEMBER_CTE},
        by_artist AS (
            SELECT COALESCE(a.name, '(unknown)') AS artist_name,
                   count(*)                      AS tracks
            FROM member_rows m
            JOIN tracks t ON t.id = m.track_id
            LEFT JOIN artists a ON a.id = t.artist_id
            GROUP BY 1
        ),
        totals AS (
            SELECT count(*)                          AS distinct_artists,
                   COALESCE(sum(by_artist.tracks), 0) AS tracks,
                   COALESCE(max(by_artist.tracks), 0) AS top_tracks,
                   (SELECT artist_name FROM by_artist
                     ORDER BY tracks DESC, artist_name LIMIT 1) AS top_artist
            FROM by_artist
        )
        SELECT
            b.artist_name        AS artist_name,
            b.tracks             AS tracks,
            COALESCE(round(b.tracks::numeric / NULLIF(t.tracks, 0), 4), 0) AS share,
            t.tracks             AS total_tracks,
            t.distinct_artists   AS distinct_artists,
            t.top_tracks         AS top_tracks,
            t.top_artist         AS top_artist,
            COALESCE(round(t.top_tracks::numeric / NULLIF(t.tracks, 0), 4), 0) AS top_share,
            COALESCE(round(sum(
                power(b.tracks::numeric / NULLIF(t.tracks, 0), 2)
            ) OVER (), 4), 0)    AS herfindahl
        FROM by_artist b
        CROSS JOIN totals t
        ORDER BY b.tracks DESC, b.artist_name
        LIMIT :limit
        """
    ).bindparams(playlist_id=int(playlist_id), limit=int(limit))


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def get_history_export(period_days: int = 365, limit: int = 100) -> TextClause:
    """Return recent plays for the CSV export, newest first.

    Parameters:
        period_days: Trailing window in days.
        limit: Max rows to return.

    Returns a query selecting ``t.name AS track_name``,
    ``COALESCE(a.name, '(unknown)') AS artist_name``, ``lh.platform`` and
    ``lh.ts AS played_at``.  The timestamp is aliased because the export's
    contract — and the CSV header the route writes — calls it ``played_at``.
    """
    return text(
        """
        SELECT
            t.name AS track_name,
            COALESCE(a.name, '(unknown)') AS artist_name,
            COALESCE(lh.platform, '(unknown)') AS platform,
            lh.ts AS played_at
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE lh.ts >= now() - make_interval(days => :period_days)
        ORDER BY lh.ts DESC
        LIMIT :limit
        """
    ).bindparams(period_days=period_days, limit=limit)


# ---------------------------------------------------------------------------
# Playback history (C-5): newest-first, cursor-paged, one row per play
# ---------------------------------------------------------------------------

#: How many plays one page of the history shows, and the ceiling a caller may
#: ask for.  The page size is small on purpose: this is a phone surface that
#: pages with a "load more" control, not a report.
PLAYBACK_HISTORY_LIMIT_DEFAULT = 25
PLAYBACK_HISTORY_LIMIT_MAX = 100

#: How many of a track's own plays its context page lists, and how many memories
#: it shows beside them.
TRACK_CONTEXT_HISTORY_LIMIT = 10
TRACK_CONTEXT_MEMORY_LIMIT = 5

#: One genre tag for a row.  An artist carries a JSONB array of genres; a row
#: shows one — the alphabetically first, so the tag is stable across requests
#: rather than whatever order the array happens to be in.  ``COALESCE`` keeps the
#: set-returning function safe for an artist row whose ``genres`` is NULL (the
#: column is NOT NULL with a ``[]`` default, but the LEFT JOIN can miss).
_ARTIST_GENRE_TAG = (
    "(SELECT MIN(g.genre) FROM jsonb_array_elements_text("
    "COALESCE(a.genres, '[]'::jsonb)) AS g(genre))"
)

#: The columns one history row carries, written once so the page, the fragment
#: and a single track's context page cannot disagree about a row's shape.
#: ``lh.ts`` is projected as ``observed_at`` — the name the roadmap's acceptance
#: criterion uses for the instant a play was observed.
_PLAY_ROW_COLUMNS = f"""
    lh.id                               AS play_id,
    lh.ts                               AS observed_at,
    lh.ms_played                        AS ms_played,
    lh.skipped                          AS skipped,
    COALESCE(lh.data_source, 'unknown') AS source,
    COALESCE(lh.platform, 'unknown')    AS platform,
    t.id                                AS track_id,
    t.name                              AS name,
    COALESCE(a.name, '(unknown)')       AS artist_name,
    t.spotify_uri                       AS spotify_uri,
    t.duration_ms                       AS duration_ms,
    {_ARTIST_GENRE_TAG}                 AS genre
"""

#: Roadmap **C-10**: the gap rule that defines a listening session, written once
#: and shared by every query that groups plays into sessions — the summary, the
#: openers, and one session's own plays.
#:
#: Plays are ordered by ``(ts, id)`` (``ts`` is not unique, and two plays in the
#: same second must still have an order); a pause **strictly longer** than
#: ``:gap_minutes`` starts a new session, so a pause of *exactly* the threshold
#: stays inside the current one; ``session_id`` numbers the sessions ``1..n`` in
#: time order.  The window is the trailing ``:days`` of plays.
#:
#: ``docs/sessions.md`` is the definition of record and ``tests/test_listening_sessions.py``
#: pins the boundary — including, on the live database, that this SQL and an
#: independently written Python grouping of the same plays agree on the count.
#:
#: Each play carries its own columns through the chain (``ms_played``, ``skipped``,
#: ``data_source``, ``platform``) because a session's rows are rendered with the
#: same projection ``/history`` uses; see :func:`get_session_plays`.
SESSION_ISLAND_CTES = """
ordered AS (
    SELECT id, ts, track_id, ms_played, skipped, data_source, platform,
           LAG(ts) OVER (ORDER BY ts, id) AS prev_ts
    FROM listening_history
    WHERE ts >= NOW() - (:days * INTERVAL '1 day')
),
flagged AS (
    SELECT id, ts, track_id, ms_played, skipped, data_source, platform,
           CASE WHEN prev_ts IS NULL
                 OR ts - prev_ts > (:gap_minutes * INTERVAL '1 minute')
                THEN 1 ELSE 0 END AS starts
    FROM ordered
),
numbered AS (
    SELECT id, ts, track_id, ms_played, skipped, data_source, platform,
           SUM(starts) OVER (ORDER BY ts, id) AS session_id
    FROM flagged
)
"""


def get_session_plays() -> TextClause:
    """One listening session's plays, in order — the C-10 detail page.

    The session is named by its **start instant** (``:started_at``), which is
    what the summary hands out and what the URL carries: the island rule is
    re-derived over the same ``:days`` window here, and the session whose first
    play is that instant is the one returned.  No rows means "no session starts
    at that instant in this window" — the page answers 404 for it, and a stale
    link (a window that has since moved past the session) degrades to the same
    answer rather than to a different session's tracks.

    The rows are the *history's* rows: the same :data:`_PLAY_ROW_COLUMNS`
    projection ``/history`` renders, so a play inside a session carries the same
    name, artist, Spotify identity, length and skip flag it carries there.  The
    CTE that feeds it is therefore named ``lh`` on purpose — the shared
    projection is written against that alias, and one alias is what keeps the
    two surfaces from drifting.

    Each row also carries the session's own ``started_at``/``ended_at``/``plays``
    (repeated on every row, the way the period-aware leaderboards carry their
    window) and ``repeats_in_session`` — how many times *that track* was played
    inside this session, the "what gets repeated inside one" half of C-10.

    Named parameters: ``:started_at`` (a ``timestamptz``), ``:days``,
    ``:gap_minutes`` and ``:limit``.

    A play whose track has no row is not listed: there is no name, artist or
    Spotify identity to render, which is :func:`get_recent_plays`' rule too.
    """
    return text(
        f"""
        WITH {SESSION_ISLAND_CTES},
        chosen AS (
            SELECT session_id,
                   MIN(ts) AS started_at,
                   MAX(ts) AS ended_at,
                   COUNT(*) AS plays
            FROM numbered
            GROUP BY session_id
            HAVING MIN(ts) = CAST(:started_at AS timestamptz)
        ),
        lh AS (
            SELECT n.*
            FROM numbered n
            JOIN chosen c ON c.session_id = n.session_id
        )
        SELECT
{_PLAY_ROW_COLUMNS},
            c.started_at                        AS session_started_at,
            c.ended_at                          AS session_ended_at,
            c.plays                             AS session_plays,
            COUNT(*) OVER (PARTITION BY lh.track_id) AS repeats_in_session
        FROM lh
        JOIN chosen c ON TRUE
        JOIN tracks t ON t.id = lh.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        ORDER BY lh.ts, lh.id
        LIMIT :limit
        """
    )


def get_recent_plays(
    limit: int = PLAYBACK_HISTORY_LIMIT_DEFAULT,
    before_ts: Any = None,
    before_id: Any = None,
) -> TextClause:
    """One page of plays, newest first, or the page *after* one already read.

    The ordering is ``(lh.ts DESC, lh.id DESC)`` and the cursor is the same pair
    compared with ``<`` — the keyset ("cursor") form the acceptance criterion
    asks for, so a play that arrives between two requests cannot repeat or skip a
    row (see :mod:`spotify_ai.analytics.cursor` for why the id is part of it).
    The id is compared too because ``ts`` is not unique: two plays in the same
    second must still have an order, and page boundaries have to fall between
    them.

    Parameters:
        limit: page size.
        before_ts, before_id: the last row already delivered.  Both must be
            given together, or neither: with neither, this is the newest page.
            ``before_ts`` is NULL for the first page and the guard short-circuits
            the comparison rather than relying on NULL semantics.

    A play whose ``track_id`` is NULL (the track was removed after the play) is
    not a row: there is no name, no artist and no Spotify identity to render, and
    a row of placeholders in the history would be worse than the gap.
    """
    return text(
        f"""
        SELECT
{_PLAY_ROW_COLUMNS}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE lh.track_id IS NOT NULL
          AND (
              CAST(:before_ts AS timestamptz) IS NULL
              OR (lh.ts, lh.id) < (
                  CAST(:before_ts AS timestamptz), CAST(:before_id AS bigint)
              )
          )
        ORDER BY lh.ts DESC, lh.id DESC
        LIMIT :limit
        """
    ).bindparams(limit=limit, before_ts=before_ts, before_id=before_id)


def get_track_play_history(
    track_id: int, limit: int = TRACK_CONTEXT_HISTORY_LIMIT
) -> TextClause:
    """The *latest* plays of one track, newest first — the context page's list.

    Same projection and same order as :func:`get_recent_plays`, narrowed to one
    track: the context page's rows are the history's rows, so the two surfaces
    cannot drift apart.
    """
    return text(
        f"""
        SELECT
{_PLAY_ROW_COLUMNS}
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE lh.track_id = :track_id
        ORDER BY lh.ts DESC, lh.id DESC
        LIMIT :limit
        """
    ).bindparams(track_id=int(track_id), limit=limit)


def get_track_header(track_id: int) -> TextClause:
    """One track's identity and play summary — the context page's heading.

    ``total_plays`` is every play of the track, all time, not a window: the
    question an *Open context* row asks is "how much have I played this", and a
    30-day answer to it would be a different (and wrong) number.  Tracks with no
    features row still return one row here; ``features`` is a second query, so a
    missing feature row is an absent section rather than a missing track.
    """
    return text(
        f"""
        SELECT
            t.id                          AS track_id,
            t.name                        AS name,
            COALESCE(a.name, '(unknown)') AS artist_name,
            t.spotify_uri                 AS spotify_uri,
            t.duration_ms                 AS duration_ms,
            {_ARTIST_GENRE_TAG}           AS genre,
            (
                SELECT COUNT(*) FROM listening_history lh WHERE lh.track_id = t.id
            )                             AS total_plays,
            (
                SELECT MIN(lh.ts) FROM listening_history lh WHERE lh.track_id = t.id
            )                             AS first_played_at,
            (
                SELECT MAX(lh.ts) FROM listening_history lh WHERE lh.track_id = t.id
            )                             AS last_played_at
        FROM tracks t
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE t.id = :track_id
        """
    ).bindparams(track_id=int(track_id))


def get_track_lyrics_lookup(track_id: int) -> TextClause:
    """Everything a lyrics fetch needs about one track, or no rows (F-4).

    One statement, because the four fields travel together: the provider's exact
    signature is (artist, title, album, duration) and a lookup missing its album
    or its length is a *different* request (LRCLIB's name search) rather than the
    same one with a hole in it.  ``None`` means "there is no such track" and only
    that — which is the pane's 404, the same contract :func:`get_track_header`
    states.

    ``album_name`` is NULL for a track with no album row, and ``duration_ms``
    NULL for one whose length was never ingested; both are handed on as NULL so
    the caller can tell "unknown" from "zero".
    """
    return text(
        """
        SELECT
            t.id            AS track_id,
            t.name          AS track_name,
            COALESCE(a.name, '(unknown)') AS artist_name,
            al.name         AS album_name,
            t.duration_ms   AS duration_ms
        FROM tracks t
        LEFT JOIN artists a ON a.id = t.artist_id
        LEFT JOIN albums al ON al.id = t.album_id
        WHERE t.id = :track_id
        """
    ).bindparams(track_id=int(track_id))


def get_track_audio_features(track_id: int) -> TextClause:
    """One track's audio features, or no rows when it has none.

    The columns are the ones ``IMG-13``/``IMG-17`` name as *features*; a track
    without a row here is reported as having no features, never with the
    sample/default values the visualiser falls back to for a made-up track.
    """
    return text(
        """
        SELECT
            danceability,
            energy,
            loudness,
            speechiness,
            acousticness,
            instrumentalness,
            liveness,
            valence,
            tempo,
            key,
            mode,
            time_signature
        FROM track_features
        WHERE track_id = :track_id
        """
    ).bindparams(track_id=int(track_id))


def get_related_memories(
    track_name: str, artist_name: str, limit: int = TRACK_CONTEXT_MEMORY_LIMIT
) -> TextClause:
    """The stored memories that name this track or its artist.

    **How "related" is decided, and its limit.**  There is no structured link
    from a memory to a track in this schema — ``conversation_memory`` has no
    ``track_id``, and the provenance columns that would carry one are roadmap
    **F-9**'s, not this item's.  So "related" is a text match: the memory's own
    text mentions the track's name or the artist's name.  That is a *best
    effort*, and the page says so beside the list, rather than a claim that the
    memory is about the track.  When F-9 lands a ``track_id`` on the memory, this
    function is where the join replaces the match, and the page's wording
    changes with it.

    The match is case-insensitive and LIKE-escaped, so a track called ``50%``
    matches its own name rather than any two characters.
    """
    return text(
        r"""
        SELECT id, memory_type, memory_text, created_at
        FROM conversation_memory
        WHERE memory_text ILIKE :track_pattern ESCAPE '\'
           OR memory_text ILIKE :artist_pattern ESCAPE '\'
        ORDER BY created_at DESC, id DESC
        LIMIT :limit
        """
    ).bindparams(
        track_pattern=f"%{_like_term(track_name or '')}%",
        artist_pattern=f"%{_like_term(artist_name or '')}%",
        limit=limit,
    )


# ---------------------------------------------------------------------------
# Audio features
# ---------------------------------------------------------------------------


def get_tracks_needing_audio_features(limit: int = 100) -> TextClause:
    """Return tracks missing entries in ``track_features`` or missing ``feature_vector``.

    Parameters:
        limit: Max rows to return.

    Returns a query selecting ``t.id``, ``t.name AS track_name``,
    ``t.spotify_uri``, and ``COALESCE(a.name, '(unknown)') AS artist_name``.
    """
    return text(
        """
        SELECT
            t.id,
            t.name AS track_name,
            t.spotify_uri,
            COALESCE(a.name, '(unknown)') AS artist_name
        FROM tracks t
        LEFT JOIN artists a ON a.id = t.artist_id
        LEFT JOIN track_features tf ON tf.track_id = t.id
        WHERE tf.track_id IS NULL OR tf.feature_vector IS NULL
        ORDER BY t.id
        LIMIT :limit
        """
    ).bindparams(limit=limit)


def upsert_track_audio_features_stmt(
    track_id: int | str,
    features: dict[str, Any],
    vector_12d: list[float],
) -> TextClause:
    """Return a TextClause SQL statement to upsert track audio features and 12D vector."""
    return text(
        """
        INSERT INTO track_features (
            track_id, danceability, energy, loudness, speechiness,
            acousticness, instrumentalness, liveness, valence, tempo,
            key, mode, time_signature, feature_vector
        )
        VALUES (
            :track_id, :danceability, :energy, :loudness, :speechiness,
            :acousticness, :instrumentalness, :liveness, :valence, :tempo,
            :key, :mode, :time_signature, CAST(:feature_vector AS vector(12))
        )
        ON CONFLICT (track_id) DO UPDATE SET
            danceability = EXCLUDED.danceability,
            energy = EXCLUDED.energy,
            loudness = EXCLUDED.loudness,
            speechiness = EXCLUDED.speechiness,
            acousticness = EXCLUDED.acousticness,
            instrumentalness = EXCLUDED.instrumentalness,
            liveness = EXCLUDED.liveness,
            valence = EXCLUDED.valence,
            tempo = EXCLUDED.tempo,
            key = EXCLUDED.key,
            mode = EXCLUDED.mode,
            time_signature = EXCLUDED.time_signature,
            feature_vector = EXCLUDED.feature_vector
        """
    ).bindparams(
        track_id=int(track_id),
        danceability=safe_float(features.get("danceability"), 0.5),
        energy=safe_float(features.get("energy"), 0.5),
        loudness=safe_float(features.get("loudness"), -10.0),
        speechiness=safe_float(features.get("speechiness"), 0.05),
        acousticness=safe_float(features.get("acousticness"), 0.5),
        instrumentalness=safe_float(features.get("instrumentalness"), 0.0),
        liveness=safe_float(features.get("liveness"), 0.1),
        valence=safe_float(features.get("valence"), 0.5),
        tempo=safe_float(features.get("tempo"), 120.0),
        key=safe_str(features.get("key"), "0"),
        mode=safe_str(features.get("mode"), "1"),
        time_signature=safe_str(features.get("time_signature"), "4"),
        feature_vector=str(vector_12d),
    )


async def update_track_audio_features(
    session: AsyncSession | Any,
    track_id: int | str,
    features: dict[str, Any],
    vector_12d: list[float],
) -> Any:
    """Upsert TrackFeatures scalar metrics and 12D feature vector on TrackFeatures model."""
    from spotify_ai.db.models import TrackFeatures

    tid = int(track_id)

    if hasattr(session, "get"):
        res = session.get(TrackFeatures, tid)
        if inspect.isawaitable(res):
            tf = await res
        else:
            tf = res
    else:
        tf = None

    if tf is None:
        tf = TrackFeatures(track_id=tid)
        if hasattr(session, "add"):
            res_add = session.add(tf)
            if inspect.isawaitable(res_add):
                await res_add

    tf.danceability = safe_float(features.get("danceability"), 0.5)
    tf.energy = safe_float(features.get("energy"), 0.5)
    tf.loudness = safe_float(features.get("loudness"), -10.0)
    tf.speechiness = safe_float(features.get("speechiness"), 0.05)
    tf.acousticness = safe_float(features.get("acousticness"), 0.5)
    tf.instrumentalness = safe_float(features.get("instrumentalness"), 0.0)
    tf.liveness = safe_float(features.get("liveness"), 0.1)
    tf.valence = safe_float(features.get("valence"), 0.5)
    tf.tempo = safe_float(features.get("tempo"), 120.0)
    tf.key = safe_str(features.get("key"), "0")
    tf.mode = safe_str(features.get("mode"), "1")
    tf.time_signature = safe_str(features.get("time_signature"), "4")
    tf.feature_vector = vector_12d

    return tf


# ---------------------------------------------------------------------------
# Time machine / anniversaries and the rediscovery queue (C-11)
# ---------------------------------------------------------------------------

#: How many days either side of the anchor date count as *on/around that date*.
#: The default is 3, so the window is seven days wide — 25 Sep … 1 Oct for a
#: 28 Sep anchor.  That is what makes each year row read as *"this week in
#: 2013"* rather than *"on this exact day in 2013"*, and it is the number the
#: page's own control writes back into the URL.
TIME_MACHINE_WINDOW_DEFAULT = 3
TIME_MACHINE_WINDOW_MAX = 31

#: How many plays one anniversary year carries.  A year row is a glance at what
#: that week sounded like, not a page of history: the newest plays of the week
#: are the ones shown, and the row states the count beside them so the cap is
#: never mistaken for the whole week.
ANNIVERSARY_PLAYS_PER_YEAR = 10

#: "A rediscovery queue of tracks not played in ≥ N years": the threshold, and
#: how many rows the queue draws.  Five years is long enough that a track is
#: genuinely neglected rather than merely out of rotation, and short enough that
#: seventeen years of history fills the queue.
REDISCOVERY_YEARS_DEFAULT = 5
REDISCOVERY_LIMIT_DEFAULT = 25
REDISCOVERY_LIMIT_MAX = 100

#: The years the dataset covers and, for each one, the *anniversary window* —
#: "on/around the anchor's month and day in that year" (C-11).  Written once
#: because the year rows and the plays inside them must not be able to disagree
#: about where a window begins.
#:
#: The window is built as ``make_date(year, month, 1) + LEAST(day, days_in_month)
#: - 1`` rather than ``make_date(year, month, day)``: a 29 February anchor is a
#: real date in a leap year and an *error* in every other one, and a view that
#: 500s on one of seventeen years is worse than one that reads 29 Feb as 28 Feb
#: in the common years.  ``make_date`` only ever builds the first of a month
#: (always valid), ``LEAST`` clamps the day to that month's own length, and the
#: day offset is added afterwards, so every year yields a date.
#:
#: A play belongs to the window by ``lh.ts >= win_start AND lh.ts < win_end + 1
#: day`` — the same day edge ``daily_listening`` uses (a ``date`` and a
#: ``timestamptz`` are both resolved in the session's timezone, so this is
#: exactly ``lh.ts::date BETWEEN win_start AND win_end``), written in the
#: sargable form so the range uses the index on ``ts``.
_ANNIVERSARY_WINDOW_CTE = """
    year_span AS (
        SELECT
            EXTRACT(YEAR FROM MIN(ts))::int AS first_year,
            EXTRACT(YEAR FROM MAX(ts))::int AS last_year
        FROM listening_history
    ),
    anniversaries AS (
        SELECT
            year,
            (make_date(year, CAST(:on_month AS int), 1)
             + LEAST(
                 CAST(:on_day AS int),
                 EXTRACT(DAY FROM (
                     make_date(year, CAST(:on_month AS int), 1)
                     + INTERVAL '1 month' - INTERVAL '1 day'
                 ))::int
               ) - 1)::date AS anniversary
        FROM generate_series(
            (SELECT first_year FROM year_span),
            (SELECT last_year FROM year_span)
        ) AS year
    ),
    windows AS (
        SELECT
            year,
            anniversary - CAST(:window_days AS int) AS win_start,
            anniversary + CAST(:window_days AS int) AS win_end
        FROM anniversaries
    )
"""


def get_data_anchor() -> TextClause:
    """The newest play's date — what every C-11 claim is measured from.

    This dataset stops in the past (KI-006), so "not played in five years" and
    "thirteen years ago" are both precise against this date and meaningless
    against the wall clock.  ``Settings.effective_data_anchor_date`` answers the
    same question for the page dependencies; this is the read for a service
    built without one.
    """
    return text("SELECT MAX(ts)::date AS data_anchor FROM listening_history")


def get_anniversary_windows(
    on_month: int, on_day: int, window_days: int = TIME_MACHINE_WINDOW_DEFAULT
) -> TextClause:
    """One row per year the history covers: that year's window, and what it holds.

    The window is *on/around the anchor's month and day in that year* — the
    `week` the surface calls *"this week in 2013"*.  Every year between the
    oldest and the newest play gets a row, including a year whose window holds
    nothing: ``0`` is a real answer ("you were not listening that week"), and
    dropping such a year would make the surface silently shorter than the
    history it claims to walk through.

    Returns columns: ``year``, ``window_start``, ``window_end``, ``plays``,
    ``hours``, ``distinct_tracks``.  A play whose ``track_id`` is NULL (the
    track was removed after the play) is counted by neither figure — the same
    rule the history page applies, because a play with no track is not a row
    anywhere else in the app either.
    """
    return text(
        f"""
        WITH {_ANNIVERSARY_WINDOW_CTE}
        SELECT
            w.year                                      AS year,
            w.win_start                                 AS window_start,
            w.win_end                                   AS window_end,
            COUNT(lh.id)::int                           AS plays,
            COALESCE(SUM(lh.ms_played), 0) / 3600000.0  AS hours,
            COUNT(DISTINCT lh.track_id)::int            AS distinct_tracks
        FROM windows w
        LEFT JOIN listening_history lh
               ON lh.ts >= CAST(w.win_start AS date)
              AND lh.ts <  CAST(w.win_end AS date) + INTERVAL '1' day
              AND lh.track_id IS NOT NULL
        GROUP BY w.year, w.win_start, w.win_end
        ORDER BY w.year DESC
        """
    ).bindparams(on_month=on_month, on_day=on_day, window_days=window_days)


def get_anniversary_plays(
    on_month: int,
    on_day: int,
    window_days: int = TIME_MACHINE_WINDOW_DEFAULT,
    per_year_limit: int = ANNIVERSARY_PLAYS_PER_YEAR,
) -> TextClause:
    """The plays inside each anniversary window, newest first within its year.

    Rows carry the same columns as one page of the history (``_PLAY_ROW_COLUMNS``)
    plus ``anniversary_year`` and ``year_rank``, so the year's plays render
    through the one row partial the rest of the app uses and a *"this week in
    2013"* row and a history row cannot drift apart.

    ``per_year_limit`` is applied here, in SQL (``ROW_NUMBER() OVER (PARTITION BY
    year ...)``), not by truncating in Python: the cap is a property of the read,
    and slicing afterwards would fetch rows nobody renders.

    The plays are read *per year, newest first, capped in the read*: an
    ``ORDER BY ts DESC, id DESC LIMIT :per_year_limit`` inside a ``LATERAL`` over
    each year's window, so the planner walks ``ix_listening_history_ts``
    backwards once per year and stops after ten rows — 18 index scans, no sort
    of the year's plays, and no scan of the whole history.  The shape matters
    more than it looks: ranking a join of every window against the whole table
    made the planner abandon the index for a parallel sequential scan and read
    271,652 plays to return 150 (~2.3 s measured); the same rows come back from
    this shape in ~5 ms of execution.
    """
    return text(
        f"""
        WITH {_ANNIVERSARY_WINDOW_CTE}
        SELECT
            w.year                                      AS anniversary_year,
{_PLAY_ROW_COLUMNS},
            ROW_NUMBER() OVER (
                PARTITION BY w.year ORDER BY lh.ts DESC, lh.id DESC
            )                                           AS year_rank
        FROM windows w
        CROSS JOIN LATERAL (
            SELECT
                lh0.id, lh0.ts, lh0.ms_played, lh0.skipped,
                lh0.data_source, lh0.platform, lh0.track_id
            FROM listening_history lh0
            WHERE lh0.ts >= CAST(w.win_start AS date)
              AND lh0.ts <  CAST(w.win_end AS date) + INTERVAL '1' day
              AND lh0.track_id IS NOT NULL
            ORDER BY lh0.ts DESC, lh0.id DESC
            LIMIT CAST(:per_year_limit AS int)
        ) lh
        JOIN tracks t ON t.id = lh.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        ORDER BY w.year DESC, year_rank
        """
    ).bindparams(
        on_month=on_month,
        on_day=on_day,
        window_days=window_days,
        per_year_limit=per_year_limit,
    )


def get_rediscovery_queue(
    cutoff: Any, limit: int = REDISCOVERY_LIMIT_DEFAULT
) -> TextClause:
    """Tracks whose *last* play is at or before *cutoff* — the neglected ones.

    Each row carries when the track was last played and how many times it was
    played in total, ordered by the oldest last-play first: the queue answers
    "what have I left behind longest", so the longest-abandoned track leads.

    The threshold is the caller's ``cutoff``, a date the service derives from the
    *data* anchor rather than the wall clock (KI-006) — this dataset stops in the
    past, and a wall-clock threshold would answer "not played in 5 years" with
    the entire library.

    Returns columns: ``track_id``, ``name``, ``artist_name``, ``genre``,
    ``spotify_uri``, ``last_played_at``, ``total_plays``.  The per-track
    aggregate is a subquery rather than a join-and-group, because the queue wants
    the *last* play per track and the count behind it — one pass over the
    history, one row per track.

    The ``LIMIT`` is applied to the aggregate and the track/artist columns are
    read afterwards for those rows only: the aggregate is the expensive half, and
    joining all 8,857 tracks that clear the threshold to name 25 of them costs
    about half the read's time for nothing (measured: 585 ms → 141 ms of
    execution, same rows).
    """
    return text(
        f"""
        SELECT
            t.id                                 AS track_id,
            t.name                               AS name,
            COALESCE(a.name, '(unknown)')        AS artist_name,
            {_ARTIST_GENRE_TAG}                  AS genre,
            t.spotify_uri                        AS spotify_uri,
            played.last_played_at                AS last_played_at,
            played.total_plays                   AS total_plays
        FROM (
            SELECT
                lh.track_id                      AS track_id,
                MAX(lh.ts)                       AS last_played_at,
                COUNT(*)::int                    AS total_plays
            FROM listening_history lh
            WHERE lh.track_id IS NOT NULL
            GROUP BY lh.track_id
            HAVING MAX(lh.ts) <= CAST(:cutoff AS timestamptz)
            ORDER BY MAX(lh.ts) ASC, lh.track_id
            LIMIT :limit
        ) played
        JOIN tracks t ON t.id = played.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        ORDER BY played.last_played_at ASC, t.id
        """
    ).bindparams(cutoff=cutoff, limit=limit)


# Artist discography (E-3) — one artist's whole list, and what is already ours
# ---------------------------------------------------------------------------
# The four statements below are the *whole* source of the discography surface:
# ``tracks``, ``albums``, ``listening_history``, ``saved_tracks``,
# ``saved_albums``, ``track_features`` and ``playlist_tracks``, all ours.  No
# statement here calls Spotify, which is E-3's first acceptance criterion stated
# as a property of the SQL rather than as a promise about the caller.
#
# The three marks a row carries are three different facts from three different
# tables and are deliberately not derived from one another:
#
# * **owned** — the track is a member of a playlist the account *owns*, by the
#   same classification the library grid (D-1) and the playlist page (D-2) use
#   (:data:`_OWNERSHIP_CTES`), so the three surfaces cannot disagree about what
#   "owned" means;
# * **liked** — the track is in ``saved_tracks`` (Spotify's *Liked Songs*);
# * **played** — the track has at least one row in ``listening_history``, whose
#   count and first/last play travel with the mark.
#
# An album is marked too (``saved_albums``), because "already owned" is asked
# about albums as often as about tracks.

#: Whether this catalogue can order a discography by release date.
#:
#: **Measured 2026-09-28, and this is the item's one real coverage gap.**  E-3's
#: third criterion is *"ordering is by `release_date` with a documented
#: tie-break"*, and no relation in this database has a column named
#: ``release_date``: ``information_schema.columns`` across every schema returns
#: none (the near-misses are ``updated_at`` timestamps and
#: ``datetime_precision``).  ``albums`` is ``(id, spotify_uri, name)`` and
#: ``tracks`` carries no album date, so ``ARCHITECTURE.md``'s
#: ``tracks.album_release_date`` and ``D-4``'s "we already hold `release_date`"
#: both describe the **v2** schema, not this one.
#:
#: This is a flag and not a silent ``COALESCE`` for two reasons: an invented
#: release order would be a lie about data we do not hold, and the backfill that
#: would fill it needs Spotify's artist-albums endpoint, which is **E-6**'s
#: ingest and — at 44,580 albums — is exactly the "N API calls" E-3's first
#: criterion forbids.  Both orderings are implemented, unit-tested and
#: documented; the flag picks which one the statement emits, the surface says
#: which one is in use, and flipping it is the owner's change to make once the
#: column and its data exist.
ALBUM_RELEASE_DATE_AVAILABLE = False

#: The ``ORDER BY`` keys when a release date exists, oldest first — a
#: discography reads forwards in time.
#:
#: The tie-break is the criterion's own requirement and is total, so the same
#: URL renders the same list twice: ``release_date`` ascending with undated
#: albums **last** (``NULLS LAST`` — an album with no date is not "released at
#: the beginning of time"), then the album name, then ``tracks.id``, which is
#: the order the album's tracks were ingested in and the only per-track order
#: this schema holds (there is no track number column).
DISCOGRAPHY_ORDER_WITH_RELEASE_DATE: tuple[str, ...] = (
    "al.release_date ASC NULLS LAST",
    "al.name ASC",
    "t.id ASC",
)

#: The ``ORDER BY`` keys this catalogue can honour today: the same tie-break,
#: with the key we do not have dropped.  The page says so in those words.
DISCOGRAPHY_ORDER_CATALOGUE: tuple[str, ...] = ("al.name ASC", "t.id ASC")

#: How many of an artist's tracks the surface lists by default, and the ceiling
#: a caller may ask for.  The widest discography this catalogue holds is 357
#: tracks (measured 2026-09-28), so nothing is truncated today; the limit exists
#: so a future ingest cannot turn the page into an unbounded read, and the
#: surface **states** the truncation when it happens instead of hiding it.
DISCOGRAPHY_TRACKS_LIMIT_DEFAULT = 500
DISCOGRAPHY_TRACKS_LIMIT_MAX = 1000

#: How many artists the picker offers, and the ceiling it clamps to.
DISCOGRAPHY_ARTIST_LIMIT_DEFAULT = 20
DISCOGRAPHY_ARTIST_LIMIT_MAX = 100


def _clamped(value: int, ceiling: int) -> int:
    """*value* held inside ``1 … ceiling``.

    A limit is a bound, and a bound a caller can exceed is not one: the surface
    may ask for its own page size, but an unbounded read of a table we do not
    control the size of is exactly what the ceiling exists to stop.  ``int()``
    as well as ``min()`` so a string from a query parameter cannot reach the
    driver as one (the D-1 cast rule, applied at the same boundary).
    """
    return max(1, min(int(value), int(ceiling)))


def discography_order_keys(has_release_date: bool) -> tuple[str, ...]:
    """The ``ORDER BY`` keys for a discography, leading key first.

    One function so the statement, the sentence the page renders and the tests
    all read the same tuple: the page cannot describe an order the SQL does not
    apply.  See :data:`ALBUM_RELEASE_DATE_AVAILABLE` for why the release-date
    branch is not the one this catalogue is on.
    """
    return (
        DISCOGRAPHY_ORDER_WITH_RELEASE_DATE
        if has_release_date
        else DISCOGRAPHY_ORDER_CATALOGUE
    )


def discography_order_clause(
    has_release_date: bool = ALBUM_RELEASE_DATE_AVAILABLE,
) -> str:
    """The ``ORDER BY`` clause itself, comma-joined, key by key."""
    return ", ".join(discography_order_keys(has_release_date))


def discography_artists(
    query: str | None = None, limit: int = DISCOGRAPHY_ARTIST_LIMIT_DEFAULT
) -> TextClause:
    """The artists a discography can be asked for, most played first (E-3).

    A discography needs an artist to be *about*, and this is where the owner
    picks one: the artists of this catalogue, each row carrying what the choice
    needs — how many tracks and albums we hold, how many plays, and when the
    artist was last heard — so no second read is needed to render the list.

    ``query`` is a name filter (``ILIKE``, wildcards escaped by
    :func:`_like_term`), because an artist the owner has never played is
    otherwise unreachable; it is **not** the catalogue-wide search field
    (E-9 owns that one) and it searches one column of one table.

    Two aggregates, not a lateral per artist: the catalogue and play totals are
    grouped once and joined, because a ``LEFT JOIN LATERAL`` here would run the
    ``tracks`` aggregate once per artist row.  Only artists we hold at least one
    track for are listed — an artist with no track cannot have a discography,
    and the surface says so rather than padding the list.

    Latency, stated rather than hidden: the catalogue half is one pass over
    ``tracks`` and the heard half one pass over ``listening_history`` with an
    indexed lookup per play.  Measured 2026-09-28 against the campaign's
    read-only proxy (three warm runs on the live catalogue, which then held
    84,207 tracks and 271,652 plays — these counts move, the surface never
    reads them): **218–305 ms**.  ``tracks.artist_id`` has no index, which is
    what makes the first half a scan rather than a lookup; the fix is an index
    the owner applies, and this item may not create it.
    """
    pattern = f"%{_like_term(query.strip())}%" if query and query.strip() else None
    where = "AND a.name ILIKE :pattern ESCAPE '\\'" if pattern is not None else ""
    stmt = text(
        f"""
        WITH catalogue AS (
            SELECT t.artist_id AS artist_id,
                   count(*)      AS tracks,
                   count(DISTINCT t.album_id) AS albums
            FROM tracks t
            WHERE t.artist_id IS NOT NULL
            GROUP BY 1
        ),
        heard AS (
            SELECT t.artist_id AS artist_id,
                   count(*)    AS plays,
                   max(lh.ts)  AS last_played_at
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            WHERE t.artist_id IS NOT NULL
            GROUP BY 1
        )
        SELECT
            a.id                        AS artist_id,
            a.name                      AS name,
            a.spotify_id                AS spotify_id,
            a.spotify_uri               AS spotify_uri,
            {_ARTIST_GENRE_LIST}        AS genres,
            cat.tracks                  AS tracks,
            cat.albums                  AS albums,
            COALESCE(heard.plays, 0)    AS plays,
            heard.last_played_at        AS last_played_at,
            :limit                      AS row_limit
        FROM artists a
        JOIN catalogue cat ON cat.artist_id = a.id
        LEFT JOIN heard ON heard.artist_id = a.id
        WHERE TRUE {where}
        ORDER BY COALESCE(heard.plays, 0) DESC, a.name ASC, a.id ASC
        LIMIT :limit
        """
    ).bindparams(limit=_clamped(limit, DISCOGRAPHY_ARTIST_LIMIT_MAX))
    if pattern is not None:
        stmt = stmt.bindparams(pattern=pattern)
    return stmt


def discography_header(artist_id: int) -> TextClause:
    """One artist's identity and what the catalogue holds for them (E-3).

    **This absence is the 404.**  No row means the catalogue has no such artist;
    an artist we hold no track for still returns a row with ``tracks = 0``, and
    the surface says *that* in its own words — "we hold nothing by this artist"
    and "there is no such artist" are different answers, the rule C-6 already
    follows.

    The totals are the exhaustive ones (every track of the artist, every album
    we hold a track from, every play), because they are what the coverage
    statement is measured against; the per-row marks are the statement below.
    ``count(DISTINCT t.album_id)`` excludes the artist's album-less tracks and
    the count of those travels separately, so a track with no album is stated
    rather than silently folded into an album that is not its own.

    The two ``LEFT JOIN LATERAL``s run once, for the one artist this statement
    is about.
    """
    return text(
        f"""
        SELECT
            a.id                        AS artist_id,
            a.name                      AS name,
            a.spotify_uri               AS spotify_uri,
            a.spotify_id                AS spotify_id,
            {_ARTIST_GENRE_LIST}        AS genres,
            cat.tracks                  AS tracks,
            cat.albums                  AS albums,
            cat.tracks_without_album    AS tracks_without_album,
            cat.duration_ms             AS duration_ms,
            COALESCE(heard.plays, 0)    AS plays,
            heard.first_played_at       AS first_played_at,
            heard.last_played_at        AS last_played_at
        FROM artists a
        LEFT JOIN LATERAL (
            SELECT
                count(*)                                        AS tracks,
                count(DISTINCT t.album_id)                      AS albums,
                count(*) FILTER (WHERE t.album_id IS NULL)      AS tracks_without_album,
                COALESCE(sum(t.duration_ms), 0)                 AS duration_ms
            FROM tracks t
            WHERE t.artist_id = a.id
        ) AS cat ON TRUE
        LEFT JOIN LATERAL (
            SELECT
                count(*)    AS plays,
                min(lh.ts)  AS first_played_at,
                max(lh.ts)  AS last_played_at
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            WHERE t.artist_id = a.id
        ) AS heard ON TRUE
        WHERE a.id = :artist_id
        """
    ).bindparams(artist_id=int(artist_id))


def discography_tracks(
    artist_id: int,
    has_release_date: bool = ALBUM_RELEASE_DATE_AVAILABLE,
    limit: int = DISCOGRAPHY_TRACKS_LIMIT_DEFAULT,
) -> TextClause:
    """One artist's whole catalogue, in release order, with its marks (E-3).

    The order is :func:`discography_order_clause` and nothing else here decides
    it: the SQL, the sentence the page renders and the tests all read the same
    tuple.  Two consequences worth stating, because both are visible on the
    page: an artist's tracks that carry no album sort **last** (``NULLS LAST``
    is the documented behaviour of the album-name key, and they are grouped
    under their own heading), and tracks inside one album are ordered by
    ``tracks.id`` — the ingestion order, the only per-track order this schema
    holds (there is no track-number column).

    ``owned`` is decided by the *same* ``_OWNERSHIP_CTES`` pair the library grid
    (D-1) and the playlist page (D-2) classify with, so a playlist that grid
    calls the account's own contributes its tracks here as owned and not
    somewhere else.  That classification is the one expensive thing on this
    page: ``playlist_tracks`` has no index on ``track_id``, so the ``pairs`` CTE
    is a pass over all 636,229 rows (the cost D-1 documented at 983–1,967 ms for
    its grid).  Measured 2026-09-28 with three warm runs on the live catalogue:
    **344–488 ms** for the widest discography this catalogue holds (357 rows,
    artist 14732), against 36–153 ms for the header's own LATERAL counts.  The
    fix for the expensive half is an index on ``playlist_tracks.track_id`` — the
    owner's migration, not this item's.

    ``total_tracks`` is a window count, so it is the artist's true catalogue
    size *before* the ``LIMIT`` while the rows are the page: the surface can
    state a truncation without a second count.
    """
    return text(
        f"""
        WITH {_OWNERSHIP_CTES},
        owned_tracks AS (
            SELECT DISTINCT pt.track_id AS track_id
            FROM playlist_tracks pt
            LEFT JOIN followed_playlists f ON f.playlist_id = pt.playlist_id
            WHERE f.playlist_id IS NULL AND pt.track_id IS NOT NULL
        )
        SELECT
            al.id                       AS album_id,
            al.name                     AS album_name,
            al.spotify_uri              AS album_spotify_uri,
            (sa.album_id IS NOT NULL)   AS album_saved,
            t.id                        AS track_id,
            t.name                      AS track_name,
            t.spotify_uri               AS track_spotify_uri,
            t.duration_ms               AS duration_ms,
            (st.track_id IS NOT NULL)   AS liked,
            (ot.track_id IS NOT NULL)   AS owned,
            (tf.track_id IS NOT NULL)   AS has_features,
            COALESCE(plays.plays, 0)    AS plays,
            plays.first_played_at       AS first_played_at,
            plays.last_played_at        AS last_played_at,
            count(*) OVER ()            AS total_tracks,
            :limit                      AS row_limit
        FROM tracks t
        LEFT JOIN albums al ON al.id = t.album_id
        LEFT JOIN saved_tracks st ON st.track_id = t.id
        LEFT JOIN saved_albums sa ON sa.album_id = t.album_id
        LEFT JOIN track_features tf ON tf.track_id = t.id
        LEFT JOIN owned_tracks ot ON ot.track_id = t.id
        LEFT JOIN LATERAL (
            SELECT
                count(*)    AS plays,
                min(lh.ts)  AS first_played_at,
                max(lh.ts)  AS last_played_at
            FROM listening_history lh
            WHERE lh.track_id = t.id
        ) AS plays ON TRUE
        WHERE t.artist_id = :artist_id
        ORDER BY {discography_order_clause(has_release_date)}
        LIMIT :limit
        """
    ).bindparams(
        artist_id=int(artist_id), limit=_clamped(limit, DISCOGRAPHY_TRACKS_LIMIT_MAX)
    )


# ---------------------------------------------------------------------------
# Playlist studio (roadmap D-5): the editing block's reads
# ---------------------------------------------------------------------------
# Two statements, both of them reads of rows this catalogue already owns, and
# neither of them writing anything anywhere: D-5 computes a new track list and
# shows the diff, and writing to Spotify is D-9 behind A-11's scope check.  The
# planner they feed is `spotify_ai.playlist_studio.edits`; these functions exist
# so every number that planner reasons about comes from one place a test can
# read.

#: The release date a membership row carries — or a typed ``NULL`` while the
#: catalogue has none.
#:
#: The column is *named* here rather than referenced unconditionally, because
#: referencing it would be a syntax-shaped promise that it exists:
#: :data:`RELEASE_DATE_COLUMN_AVAILABLE` is False (and
#: :data:`ALBUM_RELEASE_DATE_AVAILABLE` records the same measurement for E-3),
#: and the editing block's decade split is gated on it for the reason D-4's
#: comment gives at length.  ``CAST(NULL AS date)`` keeps the *shape* of the row
#: stable, so the planner is handed ``release_date=None`` per row rather than a
#: key that appears and disappears with the flag.
_EDIT_RELEASE_DATE = (
    "t.release_date" if RELEASE_DATE_COLUMN_AVAILABLE else "CAST(NULL AS date)"
)


def playlist_edit_source(playlist_id: int) -> TextClause:
    """One playlist's name and how many membership rows it holds, or no rows.

    The count is over ``playlist_tracks`` — the **membership rows**, which are
    what the editing block merges, splits, orders and dedupes — and not over the
    rows that resolve to a ``tracks`` row, which is what D-2's header counts
    (:func:`playlist_header`).  The two differ for a membership whose track is
    gone (``playlist_tracks.track_id`` is ``ON DELETE SET NULL``), and an editing
    block has to be able to *see* such a row: it is still one of the playlist's
    rows, it still takes a position, and a report that silently excluded it would
    not add up to the playlist's own length.  Measured 2026-09-28 through the
    campaign's read-only proxy: 636,243 membership rows over 1,739 playlists, and
    0 of them carry a NULL ``track_id`` today — so the two counts agree right
    now, and the reason they may not is a fact about the schema rather than a
    hypothesis.

    ``None`` means "there is no such playlist" and only that, the same contract
    :func:`playlist_header` states, so a caller can tell a missing playlist from
    an empty one.
    """
    return text(
        """
        SELECT
            p.id                AS id,
            p.name              AS name,
            (
                SELECT count(*)
                FROM playlist_tracks pt
                WHERE pt.playlist_id = p.id
            )                   AS rows
        FROM user_playlists p
        WHERE p.id = :playlist_id
        """
    ).bindparams(playlist_id=int(playlist_id))


def playlist_edit_rows(playlist_id: int, limit: int) -> TextClause:
    """The membership rows of one playlist, in the playlist's own order.

    Everything the editing block needs to decide an operation, and nothing it
    does not: the row's identity (``pt.id``), its position, its track identity and
    the names the preview renders, its duration, when it was added, the three
    feature numbers the mood split and two order rules read
    (``tempo``/``energy``/``valence``), and the release date
    (:data:`_EDIT_RELEASE_DATE`).

    The joins are **LEFT** joins and the names are ``COALESCE`` d to
    :data:`spotify_ai.playlist_studio.edits.UNKNOWN_NAME`, because a membership
    row whose track or artist is unresolved is still a row of the playlist: an
    inner join here would shorten the list, which is the one thing an editing
    block may not do quietly.  ``track_features`` is LEFT too — 629,832 of the
    636,243 rows carry a feature row (measured 2026-09-28), and the 6,411 that do
    not must come through as rows with no measured mood rather than be dropped by
    the join.

    ``ORDER BY pt.position, pt.id`` is the total order with the membership id as
    the tie-break: ``position`` is not unique by constraint and nothing prevents
    two rows from sharing one, and "the playlist's own order" has to render the
    same twice.  ``LIMIT`` truncates rather than paginating, deliberately —
    D-5 edits a *track list*, and a list assembled from a page boundary would be
    an edit of something the caller never saw.  The caller states the truncation
    when the read is short of :func:`playlist_edit_source`'s count.
    """
    return text(
        f"""
        SELECT
            pt.id                 AS playlist_track_id,
            pt.playlist_id        AS playlist_id,
            pt.position           AS position,
            pt.track_id           AS track_id,
            COALESCE(t.name, '(unknown)')  AS title,
            COALESCE(a.name, '(unknown)')  AS artist,
            t.duration_ms         AS duration_ms,
            pt.added_at           AS added_at,
            tf.tempo              AS tempo,
            tf.energy             AS energy,
            tf.valence            AS valence,
            tf.loudness           AS loudness,
            {_EDIT_RELEASE_DATE}  AS release_date
        FROM playlist_tracks pt
        LEFT JOIN tracks t ON t.id = pt.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        LEFT JOIN track_features tf ON tf.track_id = pt.track_id
        WHERE pt.playlist_id = :playlist_id
        ORDER BY pt.position ASC, pt.id ASC
        LIMIT :limit
        """
    ).bindparams(playlist_id=int(playlist_id), limit=int(limit))


def playlist_sync_rows(playlist_id: int, limit: int) -> TextClause:
    """One playlist's membership rows with the state a bulk sync reads (D-7).

    The rows are the same unit :func:`playlist_edit_rows` returns — the playlist's
    membership, in the playlist's own order, LEFT-joined so an unresolved track or
    artist is still a row — plus the three facts a *syncing tool* needs:

    * ``track_uri`` / ``artist_uri`` / ``artist_spotify_id`` — the identities a
      write must carry.  They are the raw columns on purpose: whether a URI is a
      real ``spotify:`` one or a synthetic ``local:`` one (KI-027) is a decision
      :func:`spotify_ai.bulk_sync.ops.plan` makes and *reports*, so this query
      never silently drops the rows it cannot act on;
    * ``liked`` / ``followed`` — whether the track is in ``saved_tracks`` and the
      artist in ``followed_artists``, as ``EXISTS``-style flags.  They are the
      local mirror of Spotify, as of the last ingest, which is exactly what the
      preview says its counts are exact against;
    * ``playlist_spotify_id`` — the playlist's own ``spotify:`` id, carried on the
      row because a playlist edit needs it in the request path and a second header
      read would be a second statement to keep in step.  ``None`` for a synthetic
      ``local:`` playlist (KI-027), which is the case the plan reports as
      un-executable rather than guessing.

    ``ORDER BY pt.position ASC, pt.id ASC`` is the total order ``playlist_tracks``
    is read in everywhere else, so the same playlist plans the same items in the
    same order twice.  ``LIMIT`` is the caller's honesty bound: D-7's preview has
    to state an *exact* count, so a short read is reported as truncated rather
    than rendered as complete.
    """
    return text(
        """
        SELECT
            pt.id                 AS playlist_track_id,
            pt.position           AS position,
            pt.track_id           AS track_id,
            COALESCE(t.name, '(unknown)')  AS title,
            t.artist_id           AS artist_id,
            COALESCE(a.name, '(unknown)')  AS artist_name,
            t.spotify_uri         AS track_uri,
            a.spotify_uri         AS artist_uri,
            a.spotify_id          AS artist_spotify_id,
            p.spotify_id          AS playlist_spotify_id,
            (st.track_id IS NOT NULL)   AS liked,
            (fa.artist_id IS NOT NULL)  AS followed
        FROM playlist_tracks pt
        JOIN user_playlists p ON p.id = pt.playlist_id
        LEFT JOIN tracks t ON t.id = pt.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        LEFT JOIN saved_tracks st ON st.track_id = pt.track_id
        LEFT JOIN followed_artists fa ON fa.artist_id = t.artist_id
        WHERE pt.playlist_id = :playlist_id
        ORDER BY pt.position ASC, pt.id ASC
        LIMIT :limit
        """
    ).bindparams(playlist_id=int(playlist_id), limit=int(limit))


# ---------------------------------------------------------------------------
# Duplicate / transfer / export (D-8) — one playlist's rows, as a file
# ---------------------------------------------------------------------------


def playlist_export_rows(playlist_id: int, limit: int) -> TextClause:
    """One playlist's membership rows, with what a copy or an export carries.

    Deliberately *not* :func:`playlist_edit_rows` plus a join: that query serves
    D-5's preview, and its column list is what the editing block renders.  This
    one asks a different question — "what would a copy hold, and what would a file
    say?" — and the one field that differs is ``spotify_uri``, the per-track
    address a transfer to Spotify needs and an M3U is built from.  ``tracks``
    holds it (``tracks.spotify_uri``, ``NOT NULL``, unique), and nothing else in
    this schema is a per-track address: there is no file path anywhere in it.

    The joins are **LEFT** and the names are ``COALESCE`` d to ``'(unknown)'`` for
    :func:`playlist_edit_rows`'s own reason: a membership row whose track is gone
    is still one of the playlist's rows, so it is exported — with an empty
    ``spotify_uri`` — rather than dropped, and the file's row count equals the
    playlist's own length.  ``ORDER BY pt.position, pt.id`` is the same total
    order, so an export and the playlist page list the same rows in the same
    sequence, and ``LIMIT`` truncates rather than paginating for the same reason
    the editing block's read does: a file assembled from a page boundary would be
    a file of something nobody ever saw.
    """
    return text(
        """
        SELECT
            pt.id                 AS playlist_track_id,
            pt.playlist_id        AS playlist_id,
            pt.position           AS position,
            pt.track_id           AS track_id,
            COALESCE(t.name, '(unknown)')  AS title,
            COALESCE(a.name, '(unknown)')  AS artist,
            t.duration_ms         AS duration_ms,
            t.spotify_uri         AS spotify_uri
        FROM playlist_tracks pt
        LEFT JOIN tracks t ON t.id = pt.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        WHERE pt.playlist_id = :playlist_id
        ORDER BY pt.position ASC, pt.id ASC
        LIMIT :limit
        """
    ).bindparams(playlist_id=int(playlist_id), limit=int(limit))


# ---------------------------------------------------------------------------
# Explore genres (E-4) — the genre list with the owner's plays, one genre's
# top artists, the playlist's candidates, and the KI-011 exclusion count
# ---------------------------------------------------------------------------

#: How many genres the *Explore genres* list states, and its ceiling.  The
#: library carries a few thousand distinct tags (measured 2026-09-28), so the
#: list is bounded and says what it left out rather than printing all of them.
GENRE_LIST_LIMIT = 50

#: How many of the owner's top artists in one genre are named, and fed to the
#: playlist's candidate scan.  This is the "seeded by the owner's affinity" half:
#: the *artist* ranking below is by the owner's plays, not by popularity.
GENRE_ARTIST_LIMIT = 12

#: How many tracks of one artist the playlist may choose from.  A candidate
#: pool, not the playlist: ``services.genre_explore`` allocates the playlist's
#: slots across artists in proportion to the affinity read here.
GENRE_TRACKS_PER_ARTIST = 10

#: The playlist's own default size and ceiling, restated as the SQL-side bound.
GENRE_PLAYLIST_LIMIT_DEFAULT = 25
GENRE_PLAYLIST_LIMIT_MAX = 50

#: The play floor an artist must clear to count as *played* when the genreless
#: exclusion is counted.  Identical to ``settings.second_genre_min_plays``'s
#: default and to F-13's ``GenreProvenanceService.genreless_played_count``: E-4
#: shows the KI-011 number, so it has to be the same number, and a test holds
#: the two readers together.
GENRE_MIN_PLAYS_DEFAULT = 5

#: The owner's affinity for one genre, as a CTE both readers below select from.
#:
#: A play counts once per genre its artist carries, the same rule
#: :func:`get_genre_distribution` uses, so "your plays in this genre" means the
#: same thing on every surface.  The grouping is by artist (the affinity E-4
#: weights the playlist by) and the order is total — plays, then artist id — so
#: two identical requests cannot return two different lists.  The genre is a
#: bound parameter and is compared case-insensitively after trimming on both
#: sides, because the tags are written by two different sources (F-13).
_GENRE_AFFINITY_CTE = """
        SELECT
            a.id                                AS artist_id,
            a.name                              AS artist_name,
            count(*)                            AS plays
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        JOIN artists a ON a.id = t.artist_id
        CROSS JOIN LATERAL jsonb_array_elements_text(
            COALESCE(a.genres, '[]'::jsonb)
        ) AS g(genre)
        WHERE lower(btrim(g.genre)) = lower(btrim(:genre))
        GROUP BY a.id, a.name
        ORDER BY plays DESC, a.id
        LIMIT :artist_limit
"""


def genre_play_counts(limit: int = GENRE_LIST_LIMIT) -> TextClause:
    """Every genre in the library with the owner's own play count in it (E-4).

    E-4's first acceptance criterion is this query: *each genre shows the
    owner's play count in it*.  A play contributes to every tag its artist
    carries (``artists.genres`` is a JSONB array), so the counts overlap and the
    list deliberately states no "share": a percentage of overlapping counts
    would be a number that adds up to more than 100 %.

    ``artists`` is the number of distinct artists that put the tag there, so a
    row with many plays off one artist is visibly different from a row with the
    same plays spread wide.  The window is the whole history, named here rather
    than left implicit: a trailing window would answer against the wall clock
    and return nothing for a dataset that stops in the past (KI-006).
    """
    return text(
        """
        SELECT
            g.genre                                 AS genre,
            count(*)                                AS plays,
            COALESCE(sum(lh.ms_played), 0) / 3600000.0 AS hours,
            count(DISTINCT a.id)                    AS artists
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        JOIN artists a ON a.id = t.artist_id
        CROSS JOIN LATERAL jsonb_array_elements_text(
            COALESCE(a.genres, '[]'::jsonb)
        ) AS g(genre)
        WHERE g.genre IS NOT NULL AND btrim(g.genre) <> ''
        GROUP BY g.genre
        ORDER BY plays DESC, genre ASC
        LIMIT :limit
        """
    ).bindparams(limit=_clamped(limit, GENRE_LIST_LIMIT))


def genre_affinity_artists(genre: str, limit: int = GENRE_ARTIST_LIMIT) -> TextClause:
    """The owner's top artists in one genre, by the owner's own plays (E-4).

    ``plays`` is *plays in this genre*, not the artist's lifetime plays: an
    artist heard ten thousand times in another tag does not outrank one the
    owner actually plays in this one.  This is the ranking the playlist weights
    toward, and the list the genre screen names under the genre's play count.
    """
    return text(
        f"""
        WITH affinity AS ({_GENRE_AFFINITY_CTE})
        SELECT artist_id, artist_name, plays
        FROM affinity
        """
    ).bindparams(genre=str(genre), artist_limit=_clamped(limit, GENRE_ARTIST_LIMIT))


def genre_playlist_candidates(
    genre: str,
    *,
    artist_limit: int = GENRE_ARTIST_LIMIT,
    tracks_per_artist: int = GENRE_TRACKS_PER_ARTIST,
) -> TextClause:
    """Candidate tracks for one genre's playlist, with both play counts (E-4).

    The pool is every track the library holds for the genre's top *artist_limit*
    artists — played or not, because a playlist is something to listen to and
    the owner's affinity is the artist ranking, not a filter on what has already
    been heard.  ``track_plays`` is the track's own play count (``0`` when it
    has never been played), ``artist_plays`` the artist's plays in this genre.

    ``artist_rank`` keeps the pool bounded: at most ``tracks_per_artist`` tracks
    per artist, the artist's most-played first.  The order is total
    (``artist_plays DESC, artist_id, track_plays DESC, track_id``) so the
    allocation in ``services.genre_explore`` is deterministic for a fixed genre.
    """
    return text(
        f"""
        WITH affinity AS ({_GENRE_AFFINITY_CTE}),
        track_plays AS (
            SELECT lh.track_id AS track_id, count(*) AS plays
            FROM listening_history lh
            GROUP BY lh.track_id
        ),
        ranked AS (
            SELECT
                af.artist_id                                        AS artist_id,
                af.artist_name                                      AS artist_name,
                af.plays                                            AS artist_plays,
                t.id                                                AS track_id,
                t.name                                              AS name,
                t.spotify_uri                                       AS spotify_uri,
                t.duration_ms                                       AS duration_ms,
                COALESCE(tp.plays, 0)                               AS track_plays,
                row_number() OVER (
                    PARTITION BY af.artist_id
                    ORDER BY COALESCE(tp.plays, 0) DESC, t.id ASC
                )                                                   AS artist_rank
            FROM affinity af
            JOIN tracks t ON t.artist_id = af.artist_id
            LEFT JOIN track_plays tp ON tp.track_id = t.id
        )
        SELECT
            artist_id, artist_name, artist_plays,
            track_id, name, spotify_uri, duration_ms, track_plays
        FROM ranked
        WHERE artist_rank <= :tracks_per_artist
        ORDER BY artist_plays DESC, artist_id ASC, track_plays DESC, track_id ASC
        """
    ).bindparams(
        genre=str(genre),
        artist_limit=_clamped(artist_limit, GENRE_ARTIST_LIMIT),
        tracks_per_artist=max(1, int(tracks_per_artist)),
    )


def genreless_played_artists(min_plays: int = GENRE_MIN_PLAYS_DEFAULT) -> TextClause:
    """KI-011's count: played artists whose ``genres`` array is empty (E-4).

    E-4's third acceptance criterion: *artists with no genre are excluded and
    the exclusion count is shown*.  The exclusion itself is structural — a
    genre's playlist is built from artists that carry that genre, so an artist
    with no tags can never enter one — and this is the count of the played
    artists that costs, read live rather than transcribed from the issue (the
    number moves as F-13's second source drains its queue).

    ``played_artists`` beside it is the denominator (the same floor applied to
    every artist), so the sentence on the screen can state both numbers and the
    ratio without a second round trip.
    """
    floor = max(1, int(min_plays))
    return text(
        """
        WITH plays AS (
            SELECT t.artist_id AS artist_id, count(*) AS plays
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            WHERE t.artist_id IS NOT NULL
            GROUP BY t.artist_id
            HAVING count(*) >= :min_plays
        )
        SELECT
            count(*) FILTER (
                WHERE COALESCE(jsonb_array_length(a.genres), 0) = 0
            )                       AS genreless_artists,
            count(*)                AS played_artists
        FROM plays p
        JOIN artists a ON a.id = p.artist_id
        """
    ).bindparams(min_plays=floor)


# ---------------------------------------------------------------------------
# E-6 · Releases — new albums and singles from the followed artists, matched
# against the taste profile
# ---------------------------------------------------------------------------
# The item's two statements, and the constants the score is made of.
#
# They read one table no other surface reads for this purpose: ``sync_state``,
# the rail's own bookkeeping row for the ``new_releases`` category — the same
# JSONB ``details`` column the ``top_items`` source has always stored its fetched
# list in.  Everything else on the row comes from our catalogue: ``albums`` and
# ``tracks`` for the deduplication, ``artists`` for the genre tags, and
# ``taste_profiles`` for the two signals the score is built from.
#
# Why ``sync_state`` and not a ``releases`` table: this item may not create
# schema (the owner applies migrations — ``E-3`` states the same constraint), and
# the rail already stores fetched lists in that column.  The price is that the
# *record keys* are a contract between the ingest half and this half, so
# ``tests/test_releases.py`` pins every key this file reads back to
# ``spotify_ai.services.releases.RECORD_KEYS``.
#
# No statement here calls Spotify.  Fetching is the ingest half's job
# (``services/releases.sync``), and these builders only read what it stored —
# which is the difference between this surface and E-3's "not from N API calls"
# rule: the API calls happen once per ingest interval, not once per page.

#: The score's two weights.  The artist term leads because it is the stronger
#: evidence — a release by an artist already at the top of the affinity list is
#: the cut this surface exists for — and the two sum to 1, so the score is a
#: 0–100 reading rather than an arbitrary scale.
#:
#: Owned here, by the same rule as ``SIMILAR_VIBE_WEIGHT`` (E-2): the statement
#: and the sentence are two renderings of one number, and the number lives beside
#: the statement.  ``services/releases`` re-exports both for the Python half.
NEW_RELEASES_ARTIST_WEIGHT = 0.6
NEW_RELEASES_GENRE_WEIGHT = 0.4

#: What "new" means by default, and the widest window a caller may ask for.  A
#: window rather than "the newest N": Spotify's release dates are the only date
#: this schema has for a release (there is no ``release_date`` column anywhere —
#: E-3 measured that), so the window *is* the definition of the surface, and the
#: page states it in those words rather than leaving it implicit.
NEW_RELEASE_WINDOW_DAYS = 90
NEW_RELEASES_WINDOW_MAX_DAYS = 365

#: How many rows the surface lists by default, and the ceiling it clamps to.  The
#: stored set is already capped by the ingest (500 records), so this bounds the
#: *page*, not the read: a release beyond it is counted (`new_count`), and the
#: surface states the truncation instead of drawing a short list as if it were
#: the whole one.
NEW_RELEASES_LIMIT_DEFAULT = 50
NEW_RELEASES_LIMIT_MAX = 200

#: The ``ORDER BY`` keys, as ``(words, SQL)`` pairs, in the order the statement
#: applies them.  One tuple, so the sentence the surface renders (E-3's rule) and
#: the clause the statement emits cannot describe different orders.
#:
#: The leading key is a *partition*, not a ranking: releases we do not hold yet
#: come before the ones we do.  Without it a limit could squeeze a new release out
#: of the page behind an album the owner already has — the one way the
#: deduplication could hide the thing this surface exists to show.  The rest is
#: the ranking: score, then newest release date (a score tie is broken by the
#: newer record), then the Spotify album id, which makes the order total.
NEW_RELEASES_ORDER: tuple[tuple[str, str], ...] = (
    ("whether we already hold it (new first)", "(held_tracks = 0) DESC"),
    ("the match score against the taste profile", "score DESC"),
    ("release date, newest first", "released_on DESC NULLS LAST"),
    ("the Spotify album id", "album_id ASC"),
)


def new_releases_order_clause() -> str:
    """The statement's ``ORDER BY`` clause, key by key."""
    return ", ".join(sql for _, sql in NEW_RELEASES_ORDER)


def new_releases_order_words() -> str:
    """The same keys as a sentence: ``"x, then y, then z"``."""
    return ", then ".join(words for words, _ in NEW_RELEASES_ORDER)


def new_releases_state(source: str) -> TextClause:
    """The rail's own row for the releases category: its freshness and its size.

    Two facts the surface cannot read off the rows: *when* the category last
    succeeded (the stale-ingest criterion) and *how much* is stored when the
    rows in the window are none.  A category with no row at all returns no rows,
    which is the "never ingested" state and is deliberately distinguishable from
    "ingested, nothing stored".

    ``source`` is passed rather than defaulted: the ``sync_state`` key belongs to
    the ingest module that writes it (``services/releases.SOURCE``), and a second
    spelling of the string in this file is exactly how a page starts reading a
    category nothing writes.
    """
    return text(
        """
        SELECT
            s.source                        AS source,
            s.last_run_at                   AS last_run_at,
            s.last_status                   AS last_status,
            s.last_error                    AS last_error,
            s.items_total                   AS items_total,
            COALESCE(
                jsonb_array_length(s.details -> 'releases'), 0
            )                               AS stored_releases,
            (s.details ->> 'artists')::int  AS artists_asked,
            (s.details ->> 'fetched')::int  AS fetched,
            s.details ->> 'fetched_at'      AS fetched_at,
            jsonb_array_length(
                COALESCE(s.details -> 'errors', '[]'::jsonb)
            )                               AS error_count,
            EXISTS (
                SELECT 1 FROM taste_profiles tp WHERE tp.artist_affinity IS NOT NULL
            )                               AS has_profile
        FROM sync_state s
        WHERE s.source = :source
        """
    ).bindparams(source=source)


def new_releases_for_followed_artists(
    source: str,
    *,
    limit: int = NEW_RELEASES_LIMIT_DEFAULT,
    window_days: int = NEW_RELEASE_WINDOW_DAYS,
) -> TextClause:
    """The releases the rail stored, in the window, scored and deduplicated (E-6).

    One statement for the whole surface, from four places we already control:

    * ``state`` — the stored release records, unnested out of the category's
      ``sync_state.details``;
    * ``release`` — one row per album.  ``DISTINCT ON (album_id)`` because the
      same release is credited to every artist on it: a collaboration between two
      followed artists is fetched twice and is one release, and a list of
      artist-release pairs would show it twice.  The stored date is padded by the
      ingest for the years and months Spotify leaves coarse
      (``services/releases.normalize_release_date``); the *raw* string travels on
      the row, so the page renders what Spotify said and not the padding.
    * ``signal`` — the profile's own reading of the row: where the artist sits in
      ``artist_affinity`` (with its ordinal rank and play count, read with
      ``WITH ORDINALITY`` because that list is ordered strongest-first), the
      artist's best-matching entry in ``genre_affinity``, the two maxima those are
      normalised by, and the count of tracks we already hold from the album.
      Every join is a ``LEFT JOIN``, so a followed artist the profile has never
      heard of, an artist with no genre tags, and a missing taste profile row all
      produce a row with zeroed signals rather than dropping the release — the
      surface has to be able to *say* "nothing to match this against".
    * ``scored`` — the arithmetic: ``100 × (ARTIST_WEIGHT × artist_signal +
      GENRE_WEIGHT × genre_signal)``, rounded to one decimal exactly as
      ``services/releases.match_score`` rounds it in Python.

    The deduplication against ``tracks`` is the ``held_tracks`` count: the
    statement *returns* the already-held rows (marked) rather than filtering them
    out, so the surface can state how many it left out instead of silently
    shortening the list.  ``in_window`` is the "new" test, and the counts travel on
    every row — ``new_count`` is the true size of the list before the limit, which
    is what lets a truncated page say so.
    """
    return text(
        f"""
        WITH state AS (
            SELECT details FROM sync_state WHERE source = :source
        ),
        profile AS (
            SELECT artist_affinity, genre_affinity
            FROM taste_profiles
            ORDER BY id DESC
            LIMIT 1
        ),
        stored AS (
            SELECT r
            FROM state s,
                 LATERAL jsonb_array_elements(
                     COALESCE(s.details -> 'releases', '[]'::jsonb)
                 ) AS r
        ),
        release AS (
            SELECT DISTINCT ON (r ->> 'album_id')
                r ->> 'album_id'                        AS album_id,
                r ->> 'uri'                             AS album_uri,
                r ->> 'name'                            AS name,
                r ->> 'album_type'                      AS album_type,
                r ->> 'release_date'                    AS release_date,
                r ->> 'release_date_precision'          AS release_date_precision,
                (r ->> 'released_on')::date             AS released_on,
                COALESCE((r ->> 'total_tracks')::int, 0) AS total_tracks,
                (r ->> 'artist_id')::int                AS artist_id,
                r ->> 'artist_name'                     AS artist_name
            FROM stored
            WHERE r ->> 'album_id' IS NOT NULL
            ORDER BY r ->> 'album_id', (r ->> 'released_on')::date DESC NULLS LAST
        ),
        signal AS (
            SELECT
                rel.*,
                COALESCE(held.tracks, 0)                AS held_tracks,
                p.artist_affinity IS NOT NULL           AS has_profile,
                af.score                                AS artist_score,
                af.plays                                AS artist_plays,
                af.rank                                 AS artist_rank,
                af.max_score                            AS max_artist_score,
                bg.genre                                AS matched_genre,
                bg.score                                AS matched_genre_score,
                mg.max_score                            AS max_genre_score,
                COALESCE(
                    af.score / NULLIF(af.max_score, 0), 0
                )::float8                               AS artist_signal,
                COALESCE(
                    bg.score / NULLIF(mg.max_score, 0), 0
                )::float8                               AS genre_signal
            FROM release rel
            LEFT JOIN profile p ON TRUE
            LEFT JOIN albums al ON al.spotify_uri = 'spotify:album:' || rel.album_id
            LEFT JOIN artists a ON a.id = rel.artist_id
            LEFT JOIN LATERAL (
                SELECT count(t.id) AS tracks
                FROM tracks t
                WHERE t.album_id = al.id
            ) held ON TRUE
            LEFT JOIN LATERAL (
                SELECT
                    (e ->> 'score')::float8         AS score,
                    (e ->> 'plays')::int            AS plays,
                    t.ord                           AS rank,
                    (SELECT max((m ->> 'score')::float8)
                       FROM jsonb_array_elements(
                                COALESCE(p.artist_affinity, '[]'::jsonb)
                            ) m)                    AS max_score
                FROM jsonb_array_elements(
                         COALESCE(p.artist_affinity, '[]'::jsonb)
                     ) WITH ORDINALITY AS t(e, ord)
                WHERE (e ->> 'artist_id')::int = rel.artist_id
                LIMIT 1
            ) af ON TRUE
            LEFT JOIN LATERAL (
                SELECT
                    g ->> 'genre'                   AS genre,
                    (g ->> 'score')::float8         AS score
                FROM jsonb_array_elements(
                         COALESCE(a.genres, '[]'::jsonb)
                     ) ag,
                     LATERAL jsonb_array_elements(
                         COALESCE(p.genre_affinity, '[]'::jsonb)
                     ) g
                WHERE g ->> 'genre' = ag #>> '{{}}'
                ORDER BY (g ->> 'score')::float8 DESC
                LIMIT 1
            ) bg ON TRUE
            LEFT JOIN LATERAL (
                SELECT max((g ->> 'score')::float8) AS max_score
                FROM jsonb_array_elements(
                         COALESCE(p.genre_affinity, '[]'::jsonb)
                     ) g
            ) mg ON TRUE
        ),
        scored AS (
            SELECT
                s.*,
                (
                    s.released_on >= CURRENT_DATE
                        - CAST(:window_days AS int) * INTERVAL '1 day'
                )                                       AS in_window,
                ROUND(
                    (
                        100 * (
                            {NEW_RELEASES_ARTIST_WEIGHT} * s.artist_signal
                            + {NEW_RELEASES_GENRE_WEIGHT} * s.genre_signal
                        )
                    )::numeric,
                    1
                )::float8                               AS score
            FROM signal s
        )
        SELECT
            album_id,
            album_uri,
            name,
            album_type,
            release_date,
            release_date_precision,
            released_on,
            total_tracks,
            artist_id,
            artist_name,
            held_tracks,
            has_profile,
            artist_score,
            artist_plays,
            artist_rank,
            max_artist_score,
            matched_genre,
            matched_genre_score,
            max_genre_score,
            artist_signal,
            genre_signal,
            score,
            in_window,
            (SELECT count(*) FROM scored WHERE in_window)                AS in_window_count,
            (SELECT count(*) FROM scored
              WHERE in_window AND held_tracks = 0)                       AS new_count,
            (SELECT count(*) FROM scored
              WHERE in_window AND held_tracks > 0)                       AS already_held_count,
            (SELECT count(*) FROM scored)                                AS stored_count,
            CAST(:window_days AS int)                                    AS window_days,
            CAST(:limit AS int)                                          AS row_limit
        FROM scored
        WHERE in_window
        ORDER BY {new_releases_order_clause()}
        LIMIT CAST(:limit AS int)
        """
    ).bindparams(
        source=source,
        limit=_clamped(limit, NEW_RELEASES_LIMIT_MAX),
        window_days=_clamped(window_days, NEW_RELEASES_WINDOW_MAX_DAYS),
    )


# ---------------------------------------------------------------------------
# E-5 · Discover unknown — one artist's unplayed tracks, ranked by your taste
# ---------------------------------------------------------------------------
# Four statements and one arithmetic.
#
# "What the owner already likes" is *measured*, not asserted: the taste vector is
# the play-weighted centroid of the normalised 12-d feature vectors
# (``track_features.feature_vector_norm``, migration 011) of the tracks the owner
# has already played.  The weighting is by construction — the join to
# ``listening_history`` contributes one row per play, so a track the owner
# returns to shapes the vector more than a track heard once — which is the same
# evidence the taste engine weights by, reached without this item depending on a
# ``taste_profiles`` row having been written.  Cosine distance is direction-only,
# so the centroid's magnitude is irrelevant and no extra normalisation is needed:
# ``1 - (candidate <=> centroid)`` is the cosine similarity, in the same space
# and with the same meaning as E-2's ``feature_similarity``.
#
# The whole point of the item over the reference app (IMG-3/IMG-4) is that the
# order is that similarity and **not popularity**: every candidate is a track the
# owner has never played, so its own play count is 0 for all of them and ordering
# by plays would rank nothing at all.
#
# Two absences the surface must not confuse, and where each is read: an artist
# whose whole catalogue has been played (``unknown_artist_header``'s counts) and
# an account with no played track carrying a usable vector (``taste_centroid``'s
# ``has_vector``).  Both are stated reasons, not empty screens.

#: How many rows the ranked list asks for by default and at most.  The same
#: bounds as E-2's list, so the two ranked surfaces page the same way.
UNKNOWN_LIMIT_DEFAULT = 25
UNKNOWN_LIMIT_MAX = 50

#: How many artists the picker offers.
UNKNOWN_ARTIST_LIMIT_DEFAULT = 20
UNKNOWN_ARTIST_LIMIT_MAX = 100

#: The three statements' names, printed on the screen the way C-13's charts print
#: theirs (the ``explore-chart`` / ``similar-songs`` precedent).
TASTE_QUERY_NAME = "taste_centroid"
UNKNOWN_QUERY_NAME = "unknown_artist_tracks"
UNKNOWN_ARTISTS_QUERY_NAME = "unknown_artists"

#: The order the ranked list is read in, words and SQL.  The similarity leads
#: because it *is* the item; ``track_id`` breaks a tie so the order is total — two
#: rows can share a cosine, and a list that reshuffles them between requests is
#: not a ranking.
UNKNOWN_ORDER: tuple[tuple[str, str], ...] = (
    (
        "feature similarity to the shape of your listening, closest first",
        "similarity DESC",
    ),
    ("the track id", "track_id ASC"),
)

#: The picker's order: the artists the owner plays most, then name and id so the
#: list is stable.  A ``discover unknown`` list is only interesting for an artist
#: the owner already likes, so plays lead (E-3's picker order, for the same
#: reason), and each row states its unheard share rather than hiding it.
UNKNOWN_ARTIST_ORDER: tuple[tuple[str, str], ...] = (
    ("the owner's plays of the artist", "plays DESC"),
    ("the artist name", "name ASC"),
    ("the artist id", "artist_id ASC"),
)

#: The taste vector, shared by the two statements that need it: the ranked list
#: (which ranks against it) and the evidence read (which counts the plays it was
#: built from, so the surface can say "no taste yet" rather than "nothing
#: unplayed").  One spelling, so the two cannot describe different vectors.
_TASTE_CTE = """
        SELECT
            avg(tf.feature_vector_norm) AS taste_vector,
            count(*)                    AS play_weight
        FROM track_features tf
        JOIN listening_history lh ON lh.track_id = tf.track_id
        WHERE tf.feature_vector_norm IS NOT NULL
"""


def unknown_order_clause() -> str:
    """The ranked list's ``ORDER BY`` clause, key by key."""
    return ", ".join(sql for _, sql in UNKNOWN_ORDER)


def unknown_order_words() -> str:
    """The same keys as a sentence: ``"x, then y"``."""
    return ", then ".join(words for words, _ in UNKNOWN_ORDER)


def unknown_artist_order_clause() -> str:
    """The picker's ``ORDER BY`` clause, key by key."""
    return ", ".join(sql for _, sql in UNKNOWN_ARTIST_ORDER)


def unknown_artist_order_words() -> str:
    """The picker's keys as a sentence."""
    return ", then ".join(words for words, _ in UNKNOWN_ARTIST_ORDER)


def taste_centroid() -> TextClause:
    """The owner's taste vector, and how many plays it was built from.

    ``play_weight`` is the number of *plays* whose track carries a usable
    normalised vector — the sample the centroid is the mean of — not the number
    of distinct tracks, so the surface can state the evidence honestly.
    ``has_vector`` is false when that sample is empty: an account with nothing
    played yet has no taste to compare an unplayed track against, and that is a
    different answer from "this artist has nothing unplayed".

    Read once per surface render (the service caches it under one fixed key):
    the centroid depends on the whole history, not on the artist asked about, so
    it is the same vector for every artist and does not belong in the per-artist
    statement's key space.
    """
    return text(
        f"""
        WITH taste AS ({_TASTE_CTE})
        SELECT
            taste.play_weight                AS play_weight,
            (taste.taste_vector IS NOT NULL) AS has_vector
        FROM taste
        """
    )


def unknown_artist_header(artist_id: int) -> TextClause:
    """One artist's identity and the counts this surface's states are named from.

    **This absence is the 404.**  No row means the catalogue has no such artist
    (E-3's rule at the same boundary).  Everything else on the row is a count the
    surface states rather than recomputes: how many tracks and albums we hold,
    how many have been played, how many have never been played, how many of
    those carry a usable normalised vector, and the artist's total plays.

    ``unplayed_with_features`` is the number the ranked list can actually draw
    from — a never-played track with no 12-d vector cannot be ranked — so the
    surface can tell "no unplayed material" apart from "unplayed material with
    nothing to measure it by".  ``unplayed_tracks`` is the wider truth for the
    picker row.
    """
    return text(
        f"""
        SELECT
            a.id                        AS artist_id,
            a.name                      AS name,
            a.spotify_uri               AS spotify_uri,
            a.spotify_id                AS spotify_id,
            {_ARTIST_GENRE_LIST}        AS genres,
            cat.tracks                  AS tracks,
            cat.albums                  AS albums,
            cat.played_tracks           AS played_tracks,
            cat.unplayed_tracks         AS unplayed_tracks,
            cat.with_features           AS with_features,
            cat.unplayed_with_features  AS unplayed_with_features,
            COALESCE(heard.plays, 0)    AS plays,
            heard.last_played_at        AS last_played_at
        FROM artists a
        LEFT JOIN LATERAL (
            SELECT
                count(*)                                    AS tracks,
                count(DISTINCT t.album_id)                  AS albums,
                count(*) FILTER (
                    WHERE EXISTS (
                        SELECT 1 FROM listening_history lh WHERE lh.track_id = t.id
                    )
                )                                           AS played_tracks,
                count(*) FILTER (
                    WHERE NOT EXISTS (
                        SELECT 1 FROM listening_history lh WHERE lh.track_id = t.id
                    )
                )                                           AS unplayed_tracks,
                count(*) FILTER (
                    WHERE tf.feature_vector_norm IS NOT NULL
                )                                           AS with_features,
                count(*) FILTER (
                    WHERE tf.feature_vector_norm IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM listening_history lh WHERE lh.track_id = t.id
                      )
                )                                           AS unplayed_with_features
            FROM tracks t
            LEFT JOIN track_features tf ON tf.track_id = t.id
            WHERE t.artist_id = a.id
        ) AS cat ON TRUE
        LEFT JOIN LATERAL (
            SELECT
                count(*)    AS plays,
                max(lh.ts)  AS last_played_at
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            WHERE t.artist_id = a.id
        ) AS heard ON TRUE
        WHERE a.id = :artist_id
        """
    ).bindparams(artist_id=int(artist_id))


def unknown_artists(
    query: str | None = None, limit: int = UNKNOWN_ARTIST_LIMIT_DEFAULT
) -> TextClause:
    """The artists the picker offers, most played first, with their unheard share.

    The same catalogue scope as E-3's picker — the artists we hold at least one
    track for, grouped once rather than a lateral per artist — plus the one
    number a discography does not carry: how many of those tracks the owner has
    *never* played.  The picker row states the share in advance, so a tap does
    not discover an empty screen.

    ``query`` is one ``ILIKE`` on the artist name, wildcards escaped by
    :func:`_like_term`, exactly as E-3's picker does; ``None`` or blank means
    every artist.
    """
    pattern = f"%{_like_term(query.strip())}%" if query and query.strip() else None
    where = "AND a.name ILIKE :pattern ESCAPE '\\\\'" if pattern is not None else ""
    stmt = text(
        f"""
        WITH catalogue AS (
            SELECT t.artist_id AS artist_id,
                   count(*)    AS tracks,
                   count(DISTINCT t.album_id) AS albums,
                   count(*) FILTER (
                       WHERE NOT EXISTS (
                           SELECT 1 FROM listening_history lh WHERE lh.track_id = t.id
                       )
                   )           AS unplayed_tracks
            FROM tracks t
            WHERE t.artist_id IS NOT NULL
            GROUP BY 1
        ),
        heard AS (
            SELECT t.artist_id AS artist_id,
                   count(*)    AS plays,
                   max(lh.ts)  AS last_played_at
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            WHERE t.artist_id IS NOT NULL
            GROUP BY 1
        )
        SELECT
            a.id                        AS artist_id,
            a.name                      AS name,
            {_ARTIST_GENRE_LIST}        AS genres,
            cat.tracks                  AS tracks,
            cat.albums                  AS albums,
            cat.unplayed_tracks         AS unplayed_tracks,
            COALESCE(heard.plays, 0)    AS plays,
            heard.last_played_at        AS last_played_at,
            :limit                      AS row_limit
        FROM artists a
        JOIN catalogue cat ON cat.artist_id = a.id
        LEFT JOIN heard ON heard.artist_id = a.id
        WHERE TRUE {where}
        ORDER BY {unknown_artist_order_clause()}
        LIMIT :limit
        """
    ).bindparams(limit=_clamped(limit, UNKNOWN_ARTIST_LIMIT_MAX))
    if pattern is not None:
        stmt = stmt.bindparams(pattern=pattern)
    return stmt


def unknown_artist_tracks(
    artist_id: int, limit: int = UNKNOWN_LIMIT_DEFAULT
) -> TextClause:
    """One artist's never-played tracks, closest to the owner's taste first (E-5).

    Three predicates make the list what the item promises, and each is a fact
    about the SQL rather than a promise about the caller:

    * ``t.artist_id = :artist_id`` — the catalogue of the one artist asked about;
    * ``NOT EXISTS (… listening_history …)`` — **never played here**, which is
      the acceptance criterion.  It is ``NOT EXISTS`` on the play table, not a
      play count: a track played once and a track played a thousand times are
      both excluded, and a track with no rows at all is the only survivor;
    * ``tf.feature_vector_norm IS NOT NULL`` — a track with no usable 12-d vector
      cannot be ranked by a similarity, so it is not in a similarity ranking
      (E-2's rule for its own seed).  The header counts how many were dropped
      for this reason, so the omission is stated rather than silent.

    The ranking term is ``1 - (candidate.feature_vector_norm <=> taste.taste_vector)``
    — cosine similarity to the play-weighted centroid of what the owner has
    played (see :func:`taste_centroid`) — bounded by :data:`SIMILAR_COSINE_BAND`
    so the one direction-less comparison (a degenerate all-zero vector) cannot
    enter, and ordered by :func:`unknown_order_clause`.  ``total_unplayed`` is the
    window count before the page limit, so a truncated list can say so.

    Latency, stated rather than hidden: the centroid is one pass over
    ``track_features`` joined to ``listening_history`` (measured 2026-09-29 at
    ~300 ms on the campaign's read-only proxy), the candidate half one indexed
    scan of the artist's tracks.  The service caches the centroid under one fixed
    key because it is the same for every artist.
    """
    low, high = SIMILAR_COSINE_BAND
    return text(
        f"""
        WITH taste AS ({_TASTE_CTE}),
        candidate AS (
            SELECT
                t.id                    AS track_id,
                t.name                  AS name,
                t.album_id              AS album_id,
                al.name                 AS album_name,
                t.spotify_uri           AS spotify_uri,
                t.duration_ms           AS duration_ms,
                tf.energy               AS energy,
                tf.valence              AS valence,
                tf.danceability         AS danceability,
                tf.instrumentalness     AS instrumentalness,
                tf.tempo                AS tempo,
                1 - (tf.feature_vector_norm <=> taste.taste_vector) AS similarity
            FROM tracks t
            JOIN track_features tf ON tf.track_id = t.id
            LEFT JOIN albums al ON al.id = t.album_id
            CROSS JOIN taste
            WHERE t.artist_id = :artist_id
              AND tf.feature_vector_norm IS NOT NULL
              AND taste.taste_vector IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM listening_history lh WHERE lh.track_id = t.id
              )
        )
        SELECT
            track_id,
            name,
            album_id,
            album_name,
            spotify_uri,
            duration_ms,
            energy,
            valence,
            danceability,
            instrumentalness,
            tempo,
            similarity,
            count(*) OVER ()        AS total_unplayed,
            CAST(:limit AS int)     AS row_limit
        FROM candidate
        WHERE similarity BETWEEN {low} AND {high}
        ORDER BY {unknown_order_clause()}
        LIMIT CAST(:limit AS int)
        """
    ).bindparams(
        artist_id=int(artist_id),
        limit=_clamped(limit, UNKNOWN_LIMIT_MAX),
    )


# ---------------------------------------------------------------------------
# Setlist creator (G-3) — the catalogue rows a pasted setlist could match
# ---------------------------------------------------------------------------


def setlist_catalogue_candidates(
    artist_keys: list[str],
    title_keys: list[str],
    title_prefixes: list[str],
) -> TextClause:
    """The catalogue rows a pasted setlist could match — one statement per paste.

    ``services.setlist_creator`` normalises every pasted line and hands this
    statement three bound lists: the artists the paste named, the *exact*
    normalised titles, and those titles with their trailing decorations
    stripped, as prefixes.  The statement returns the **superset** of rows those
    could match and makes no decision about which line matched what — that
    decision is Python's, on both sides of the comparison, so the matching rule
    lives in one place (G-3's module docstring states why).

    Two properties are load-bearing:

    * **equality and prefix only — never `%term%` similarity.**  ``LIKE
      'prefix%'`` matches a catalogue name that *starts with* the pasted,
      stripped title, which is the loose tier's shape: ``strip_decorations``
      only ever removes a title's **suffix**, so a catalogue name begins with
      its own stripped form.  A near-match that guessed the wrong song is
      exactly the silent failure G-3's *"listed rather than dropped"* exists to
      prevent, so nothing fuzzier is here.
    * **the artist branch is an equality on the normalised name**, so the
      statement does not scan the catalogue per line: the whole paste is one
      query, and a title-only line (which named no artist) is still reachable
      through the exact-title branch.

    The prefixes are escaped by :func:`_like_term` before ``%`` is appended, so a
    pasted title containing ``_`` or ``%`` means those characters and not a
    wildcard.  An empty list is a legitimate argument — ``ANY('{}')`` is false,
    which is the right answer for a paste that named no artists.
    """
    return text(
        """
        SELECT
            t.id            AS track_id,
            t.name          AS title,
            a.id            AS artist_id,
            a.name          AS artist,
            t.duration_ms   AS duration_ms,
            t.spotify_uri   AS spotify_uri
        FROM tracks AS t
        JOIN artists AS a ON a.id = t.artist_id
        WHERE lower(btrim(a.name)) = ANY(:artist_keys)
           OR lower(btrim(t.name)) = ANY(:title_keys)
           OR lower(btrim(t.name)) LIKE ANY(:title_prefixes)
        ORDER BY t.id ASC
        """
    ).bindparams(
        artist_keys=[str(key) for key in artist_keys],
        title_keys=[str(key) for key in title_keys],
        title_prefixes=[
            f"{_like_term(str(prefix))}%" for prefix in title_prefixes if prefix
        ],
    )


# ---------------------------------------------------------------------------
# Discover · Liked songs rail
# ---------------------------------------------------------------------------
#: How many liked tracks the Discover hub shows before "Open library".
LIKED_TRACKS_LIMIT_DEFAULT = 12
LIKED_TRACKS_LIMIT_MAX = 50


def liked_tracks(limit: int = LIKED_TRACKS_LIMIT_DEFAULT):
    """Newest Liked Songs, joined to their artist and album.

    ``saved_tracks`` is the local mirror of Spotify's Liked Songs (one row per
    track, ``added_at`` from Spotify's own save timestamp).  The hub shows the
    newest slice so a save made today is visible without opening the library.
    """
    return text(
        """
        SELECT
            t.id            AS track_id,
            t.name          AS track_name,
            ar.name         AS artist_name,
            al.name         AS album_name,
            t.duration_ms   AS duration_ms,
            st.added_at     AS added_at
        FROM saved_tracks st
        JOIN tracks t   ON t.id = st.track_id
        LEFT JOIN artists ar ON ar.id = t.artist_id
        LEFT JOIN albums al  ON al.id = t.album_id
        ORDER BY st.added_at DESC NULLS LAST, st.id DESC
        LIMIT :limit
        """
    ).bindparams(limit=_clamped(limit, LIKED_TRACKS_LIMIT_MAX))
