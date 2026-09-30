"""G-1 · Discover Daily — today's list, from recent listening, explainably.

Roadmap row **G-1** (*IMG-6*'s headline feature, the companion to E-7) asks for
four things, and this module is all four:

1. **A job run produces today's list.**  :meth:`DiscoverDailyJob.run` dates the
   list to the run's own UTC day (``list_date``) and records it in
   ``learning_runs`` under ``kind='discover.daily'`` — the same ledger the weekly
   digest (G-4) and the cost alerts (H-8) write, and the same rows the in-app
   ``/jobs`` page already renders.  Storing the list as a ledger row rather than
   in a new table is the same call G-4 made and it is deliberate: the run's
   inputs, its picks and its failure all belong in one audit row, and the item
   stays a self-contained diff.
2. **The list is reproducible from its inputs.**  The builder
   (:func:`rank_picks`) is pure — candidates and controls in, picks out, with no
   clock, no randomness, and a total order (``score`` descending, ``track_id``
   ascending).  Everything the run read is recorded beside the picks, and
   :func:`list_fingerprint` is the SHA-256 of exactly that, so "same inputs, same
   list" is one string equality a test asserts instead of a promise.
3. **Every track states why.**  Each pick carries its own ``why`` sentence and
   its own ``reasons`` list, every entry tagged with a code from
   :data:`REASON_SOURCES` — the measured numbers that admitted *this* track, not
   one sentence for the whole list.  E-2's rule, and E-2's own vocabulary where
   it applies (the feature cosine, the vibe cosine, the absence of a vibe
   vector).
4. **A failed run notifies (`A-9`) rather than silently producing yesterday's
   copy.**  :meth:`DiscoverDailyJob.run` catches a build failure, records a
   ``status='error'`` row carrying the greppable :data:`FAILURE_MARKER` line,
   and returns ``status='error'`` — which the headless entrypoint
   (``spotify-ai job discover``) turns into a non-zero exit, so the Cloud Run
   execution fails as well.  Both are what A-9's policy reads.  The read path
   (:func:`today_list`) is keyed on ``list_date`` and returns ``None`` when today
   has no successful run: a failed day has no list and never inherits the
   previous day's.

Reused rather than reinvented
-----------------------------
* The ranking arithmetic is E-2's: ``feature + SIMILAR_VIBE_WEIGHT * vibe``
  through :func:`spotify_ai.services.similar_songs.combined_score`, with E-2's
  cosine band on the vibe term, and the pool SQL orders by the same expression.
  A candidate with no vibe vector contributes cosine's neutral 0 and says so.
* The freshness/diversity controls are E-8's:
  :meth:`spotify_ai.services.recommend_service.RecommendService.control_plan`
  resolves ``novelty``/``diversity`` — the profile's stored
  ``novelty_preference`` supplies the novelty default, which is the field that
  was dead until E-8 — into the reserved familiar/fresh places and the
  per-artist cap this module's merge applies.  The lane rule is E-8's own: the
  reserved places are filled first, the remainder comes from the fresh lane, and
  the final list is score-ordered.
* The store, the recorder and the failure contract are G-4's
  (``jobs/weekly_digest.py``): one ledger row per run, best-effort recording, and
  the alert keyed on ``learning_runs.status``.

The window, and why it is anchored rather than wall-clock
---------------------------------------------------------
``list_date`` is the run's UTC day, but the listening *window* is the
``window_days`` (14 by default) ending at the newest play in
``listening_history`` — the same way G-4's digest counts back from the newest
play.  The dataset can lag the clock (KI-006), and a wall-clock window would
answer an empty list on a lagging day while a previous day's answer sat in the
ledger; anchoring also turns the window into an input, which is what
reproducibility needs.

Why this job's SQL lives here and not in ``db/queries.py``
----------------------------------------------------------
One job's own read, unusable outside it (the window is this job's), and keeping
it here leaves the ``tests/test_queries_property.py`` builder ratchet untouched
and the item's diff inside its own files.  The same call G-4 made.
"""

import hashlib
import json
import logging
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.db.queries import SIMILAR_COSINE_BAND, SIMILAR_VIBE_WEIGHT
from spotify_ai.services.recommend_service import RecommendService, mood_of
from spotify_ai.services.similar_songs import combined_score

logger = logging.getLogger(__name__)

#: The ``learning_runs.kind`` today's list is recorded under.  One row per run,
#: and the read path finds a day's list by ``details->>'list_date'``.
DISCOVER_KIND = "discover.daily"

#: The token the failure line starts with.  Kept stable and greppable for the
#: same reason ``COST_ALERT`` is: A-9's log-based policy filters on a marker, and
#: a person greps it out of a busy log.
FAILURE_MARKER = "DISCOVER_DAILY_FAILED"

#: Days of recent listening the list is built from (settings override:
#: ``DISCOVER_WINDOW_DAYS``), counted back from the newest play.
DEFAULT_WINDOW_DAYS = 14

#: How many tracks today's list holds (settings override:
#: ``DISCOVER_LIST_LENGTH``).
DEFAULT_LIST_LENGTH = 20

#: The list length is clamped rather than refused: a hand-typed value is a
#: preference, not an error, and a list shorter than five or longer than the
#: pool that was fetched would be a silent lie either way.
MIN_LIST_LENGTH = 5
MAX_LIST_LENGTH = 50

#: How many candidates to fetch per requested place.  The merge drops rows
#: (artist cap, lane membership, duplicates), so the pool has to be wider than
#: the list; the ceiling keeps the cosine scan's result set bounded.
POOL_PER_PLACE = 6
MIN_POOL = 120
MAX_POOL = 500

#: The vocabulary of per-track reasons.  ``rank_picks`` tags every entry with one
#: of these keys and the tests refuse a reason whose code is not here — a claim
#: without a named source is a vibe.  Mirrors E-2's ``EXPLANATION_SOURCES``.
REASON_SOURCES: dict[str, str] = {
    "recent_features": "the 12-d feature cosine to the window's centroid",
    "vibe_cosine": "the 128-d vibe-vector cosine to the same centroid (B-10)",
    "vibe_absent": "the candidate has no vibe vector, so the vibe term is 0",
    "known_track": "the candidate appears in your own play history",
    "fresh_track": "the candidate has never been played",
    "artist_share": "the diversity control's per-artist cap",
    "lane": "the novelty control's reserved familiar/fresh places",
}

#: What the read path says when today has no successful run.  A failed day is
#: *not* yesterday's answer — this string is the whole point of the item's fourth
#: criterion, and it is what a caller shows instead of a stale list.
NO_LIST_FOR_TODAY = (
    "no successful Discover Daily run for this date; a failed run notifies and "
    "does not serve the previous day's list"
)

#: How much of a failure message to keep in the payload and the ledger row.
ERROR_MESSAGE_LIMIT = 500


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def ensure_utc(moment: datetime | None) -> datetime:
    """*moment* as an aware UTC datetime; ``None`` means now."""
    if moment is None:
        return datetime.now(UTC)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def list_date_of(moment: datetime | None = None) -> str:
    """The ISO date the run's list belongs to — the run's own UTC day."""
    return ensure_utc(moment).date().isoformat()


def resolve_length(value: int | None) -> int:
    """Clamp the requested list length into :data:`MIN_LIST_LENGTH`..:data:`MAX_LIST_LENGTH`."""
    raw = DEFAULT_LIST_LENGTH if value is None else int(value)
    return min(MAX_LIST_LENGTH, max(MIN_LIST_LENGTH, raw))


def resolve_window_days(value: int | None) -> int:
    """Clamp the listening window to at least one day."""
    raw = DEFAULT_WINDOW_DAYS if value is None else int(value)
    return max(1, raw)


def pool_limit(length: int) -> int:
    """How many candidates to fetch for *length* requested places."""
    return min(MAX_POOL, max(MIN_POOL, length * POOL_PER_PLACE))


def resolve_controls(
    *,
    length: int,
    novelty: float | None = None,
    diversity: float | None = None,
    profile: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """E-8's control plan for this job's list length.

    Delegates to :meth:`RecommendService.control_plan` rather than repeating the
    arithmetic, so a control means the same thing in the daily list as it does on
    the recommendation screen: the profile's stored ``novelty_preference``
    supplies the novelty default when the caller passes none, and the result
    names the reserved familiar/fresh places and the per-artist cap.
    """
    return RecommendService.control_plan(
        limit=length, novelty=novelty, diversity=diversity, profile=dict(profile or {})
    )


def _float(value: Any) -> float | None:
    """*value* as a float, or ``None`` when it is absent or unparseable."""
    if value is None:
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _finite(value: float | None) -> float | None:
    """*value* when it is a finite number, else ``None`` (NaN is not a ranking)."""
    if value is None or not math.isfinite(value):
        return None
    return value


# ---------------------------------------------------------------------------
# The builder: candidates + controls in, the day's picks out (pure)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DailyPick:
    """One track of today's list, with the evidence that admitted it."""

    position: int
    track_id: int
    name: str
    artist: str
    artist_id: int | None
    spotify_uri: str | None
    score: float
    feature_similarity: float
    vibe_similarity: float | None
    played_before: bool
    artist_share: int
    mood: str | None
    why: str
    reasons: tuple[dict[str, str], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """The pick as the ledger stores it (floats rounded, reasons listed)."""
        return {
            "position": self.position,
            "track_id": self.track_id,
            "name": self.name,
            "artist": self.artist,
            "artist_id": self.artist_id,
            "spotify_uri": self.spotify_uri,
            "score": round(self.score, 4),
            "feature_similarity": round(self.feature_similarity, 4),
            "vibe_similarity": (
                None if self.vibe_similarity is None else round(self.vibe_similarity, 4)
            ),
            "played_before": self.played_before,
            "artist_share": self.artist_share,
            "mood": self.mood,
            "why": self.why,
            "reasons": [dict(reason) for reason in self.reasons],
        }


def reasons_for(
    *,
    feature_similarity: float,
    vibe_similarity: float | None,
    played_before: bool,
    artist_share: int,
    per_artist_cap: int,
    controls: Mapping[str, Any],
    window_days: int,
    played_tracks: int,
) -> tuple[dict[str, str], ...]:
    """The per-track evidence, one entry per measured fact.

    Every entry names a code from :data:`REASON_SOURCES`.  The sentences are
    E-2's wherever E-2 already has one — the feature cosine, the vibe cosine and
    the honest statement of a missing vibe vector — and this item's own where the
    fact is this item's (the window, the lane, the artist's share).
    """
    reasons: list[dict[str, str]] = [
        {
            "code": "recent_features",
            "detail": (
                f"12-d feature cosine {feature_similarity:.2f} to the centroid of "
                f"your last {window_days} days ({played_tracks} tracks)"
            ),
        }
    ]
    if vibe_similarity is None:
        reasons.append(
            {
                "code": "vibe_absent",
                "detail": "no vibe vector yet, so the vibe term does not apply",
            }
        )
    else:
        reasons.append(
            {
                "code": "vibe_cosine",
                "detail": f"vibe-vector cosine {vibe_similarity:.2f} to that centroid",
            }
        )
    if played_before:
        reasons.append(
            {
                "code": "known_track",
                "detail": "a track you have played before, just not in this window",
            }
        )
    else:
        reasons.append(
            {
                "code": "fresh_track",
                "detail": "a track you have never played — it comes from the fresh lane",
            }
        )
    if artist_share > 1:
        reasons.append(
            {
                "code": "artist_share",
                "detail": (
                    f"pick {artist_share} from this artist — the diversity control "
                    f"caps an artist at {per_artist_cap}"
                ),
            }
        )
    lane = "familiar" if played_before else "fresh"
    reasons.append(
        {
            "code": "lane",
            "detail": (
                f"kept in the {lane} lane: the novelty control reserved "
                f"{controls.get('familiar_target', 0)} of "
                f"{controls.get('limit', 0)} places for tracks you already know "
                f"(novelty {controls.get('novelty', 0.0):.2f}, "
                f"source {controls.get('novelty_source', 'default')})"
            ),
        }
    )
    return tuple(reasons)


def _lane_merge(
    familiar: Sequence[dict[str, Any]],
    fresh: Sequence[dict[str, Any]],
    *,
    length: int,
    familiar_target: int,
    per_artist_cap: int,
) -> list[dict[str, Any]]:
    """E-8's lane merge: reserved places first, then the fresh lane, then a top-up.

    Membership is decided here and order is decided afterwards, which is what
    E-8's own ``_merge_lanes`` does — the control chooses *which* tracks make the
    list, not how they are ranked.
    """
    chosen: list[dict[str, Any]] = []
    seen: set[int] = set()
    per_artist: dict[Any, int] = {}

    def take(item: dict[str, Any]) -> None:
        if len(chosen) >= length or item["track_id"] in seen:
            return
        artist_key = item.get("artist_id")
        if per_artist.get(artist_key, 0) >= per_artist_cap:
            return
        seen.add(item["track_id"])
        per_artist[artist_key] = per_artist.get(artist_key, 0) + 1
        chosen.append(item)

    for item in familiar[:familiar_target]:
        take(item)
    for item in fresh:
        take(item)
    for item in familiar[familiar_target:]:
        take(item)
    chosen.sort(key=lambda item: (-item["score"], item["track_id"]))
    return chosen


def rank_picks(
    candidates: Sequence[Mapping[str, Any]],
    *,
    length: int,
    controls: Mapping[str, Any],
    window_days: int,
    played_tracks: int,
) -> tuple[list[DailyPick], int]:
    """The builder: *candidates* plus *controls* produce today's picks.

    Pure.  The same candidates and the same controls always produce the same
    list, in the same order, with the same sentences — which is what
    :func:`list_fingerprint` then hashes.

    Rows whose feature cosine is not finite are dropped rather than ranked (a NaN
    sorts as the largest float in PostgreSQL, so a single silent track would
    otherwise lead the list); the count comes back as the second element so the
    run can report what it could not rank.

    Returns:
        ``(picks, unrankable)`` — positions are ``1..len(picks)``.
    """
    ranked: list[dict[str, Any]] = []
    unrankable = 0
    for row in candidates:
        feature = _finite(_float(row.get("feature_similarity")))
        if feature is None:
            unrankable += 1
            continue
        vibe = _finite(_float(row.get("vibe_similarity")))
        score = combined_score(feature, vibe)
        if not math.isfinite(score):
            unrankable += 1
            continue
        ranked.append(
            {
                "track_id": int(row["track_id"]),
                "name": str(row.get("name") or ""),
                "artist": str(row.get("artist_name") or ""),
                "artist_id": row.get("artist_id"),
                "spotify_uri": row.get("spotify_uri"),
                "score": score,
                "feature_similarity": feature,
                "vibe_similarity": vibe,
                "played_before": bool(row.get("played_before")),
                "energy": _float(row.get("energy")),
                "valence": _float(row.get("valence")),
            }
        )
    ranked.sort(
        key=lambda item: (
            -item["score"],
            item["track_id"],
            str(item["artist_id"]),
            item["name"],
            item["artist"],
            str(item["spotify_uri"]),
            item["played_before"],
            str(item["energy"]),
            str(item["valence"]),
        )
    )

    familiar = [item for item in ranked if item["played_before"]]
    fresh = [item for item in ranked if not item["played_before"]]
    chosen = _lane_merge(
        familiar,
        fresh,
        length=length,
        familiar_target=int(controls.get("familiar_target", 0)),
        per_artist_cap=int(controls.get("per_artist_cap", 1) or 1),
    )

    per_artist_cap = int(controls.get("per_artist_cap", 1) or 1)
    picks: list[DailyPick] = []
    shares: dict[Any, int] = {}
    for position, item in enumerate(chosen, start=1):
        artist_key = item.get("artist_id")
        share = shares.get(artist_key, 0) + 1
        shares[artist_key] = share
        reasons = reasons_for(
            feature_similarity=item["feature_similarity"],
            vibe_similarity=item["vibe_similarity"],
            played_before=item["played_before"],
            artist_share=share,
            per_artist_cap=per_artist_cap,
            controls=controls,
            window_days=window_days,
            played_tracks=played_tracks,
        )
        picks.append(
            DailyPick(
                position=position,
                track_id=item["track_id"],
                name=item["name"],
                artist=item["artist"],
                artist_id=item["artist_id"],
                spotify_uri=item["spotify_uri"],
                score=item["score"],
                feature_similarity=item["feature_similarity"],
                vibe_similarity=item["vibe_similarity"],
                played_before=item["played_before"],
                artist_share=share,
                mood=mood_of(item["energy"], item["valence"]),
                why="; ".join(reason["detail"] for reason in reasons) + ".",
                reasons=reasons,
            )
        )
    return picks, unrankable


def list_fingerprint(
    *,
    list_date: str,
    window_days: int,
    window_start: str | None,
    window_end: str | None,
    length: int,
    controls: Mapping[str, Any],
    picks: Sequence[DailyPick],
) -> str:
    """SHA-256 over the inputs a run used and the picks it produced.

    Canonical on purpose: keys sorted, floats rounded to four places, and the
    pick's own evidence sentence left out (it is a function of the numbers that
    *are* in here).  Same inputs, same fingerprint — the reproducibility the
    item's second criterion asks for.
    """
    payload = {
        "list_date": list_date,
        "window_days": window_days,
        "window_start": window_start,
        "window_end": window_end,
        "length": length,
        "controls": {
            key: (round(value, 4) if isinstance(value, float) else value)
            for key, value in sorted(controls.items())
        },
        "picks": [
            {
                "position": pick.position,
                "track_id": pick.track_id,
                "score": round(pick.score, 4),
                "feature_similarity": round(pick.feature_similarity, 4),
                "vibe_similarity": (
                    None
                    if pick.vibe_similarity is None
                    else round(pick.vibe_similarity, 4)
                ),
                "played_before": pick.played_before,
                "artist_share": pick.artist_share,
            }
            for pick in picks
        ],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# The read: recent listening -> a candidate pool
# ---------------------------------------------------------------------------


class UnrankableWindow(RuntimeError):
    """The window has plays but no feature vector to rank against.

    Not an empty list: this is the run *failing to produce today's list*, which
    is the case the fourth criterion wants to notify about rather than paper
    over.
    """


@dataclass(frozen=True)
class PoolRead:
    """One read of the candidate pool, with what made it possible."""

    rows: tuple[Mapping[str, Any], ...]
    played_tracks: int
    has_centroid: bool


class CandidateSource(Protocol):
    """Where the job's candidates come from.

    Injectable so the builder and the job can be tested without a database, the
    same way E-7's session takes its picker.
    """

    async def anchor(self, session: AsyncSession) -> datetime | None: ...

    async def read(
        self,
        session: AsyncSession,
        *,
        window_start: datetime,
        window_end: datetime,
        limit: int,
    ) -> PoolRead: ...


#: The newest play in the history — the window's right edge (KI-006: the dataset
#: can lag the clock, so this is what "recent" means here).
_ANCHOR_SQL = text("SELECT MAX(ts) AS anchor FROM listening_history")

#: The window's centroid: the average normalised feature vector of the tracks
#: played inside it, and the same average of their vibe vectors where one exists.
#: ``AVG`` over pgvector's ``vector`` type is the mean of the components, which
#: is the vector every candidate is measured against.
_CENTROID_SQL = text(
    """
    WITH recent AS (
        SELECT DISTINCT lh.track_id
        FROM listening_history lh
        WHERE lh.ts >= :window_start
          AND lh.ts <= :window_end
          AND lh.track_id IS NOT NULL
    )
    SELECT
        COUNT(*)                                    AS played_tracks,
        AVG(tf.feature_vector_norm)                 AS feature_vector,
        AVG(sv.semantic_vibe_vector)                AS vibe_vector
    FROM recent r
    LEFT JOIN track_features tf          ON tf.track_id = r.track_id
    LEFT JOIN semantic_vibe_vectors sv   ON sv.track_id = r.track_id
    """
)

#: The candidate pool: every track with a feature vector, *not* played in the
#: window (a discovery list that re-serves what you just heard is not one),
#: scored by E-2's own expression and ordered by it.  ``ever`` is what marks a
#: candidate familiar (played at some point) versus fresh (never played), which
#: is the signal E-8's novelty control divides its reserved places along.
#: The ``<> 'NaN'::float8`` guard drops a vector whose cosine is not a number
#: before it can sort to the top (PostgreSQL orders NaN above every finite
#: float).
_POOL_SQL = text(
    """
    WITH recent AS (
        SELECT lh.track_id, COUNT(*) AS plays, MAX(lh.ts) AS last_played
        FROM listening_history lh
        WHERE lh.ts >= :window_start
          AND lh.ts <= :window_end
          AND lh.track_id IS NOT NULL
        GROUP BY lh.track_id
    ),
    ever AS (
        SELECT DISTINCT lh.track_id
        FROM listening_history lh
        WHERE lh.track_id IS NOT NULL
    ),
    centroid AS (
        SELECT AVG(tf.feature_vector_norm)  AS feature_vector,
               AVG(sv.semantic_vibe_vector) AS vibe_vector
        FROM recent r
        JOIN track_features tf          ON tf.track_id = r.track_id
        LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = r.track_id
        WHERE tf.feature_vector_norm IS NOT NULL
    ),
    scored AS (
        SELECT
            t.id                        AS track_id,
            t.name                      AS name,
            t.artist_id                 AS artist_id,
            COALESCE(ar.name, '')       AS artist_name,
            t.spotify_uri               AS spotify_uri,
            tf.energy                   AS energy,
            tf.valence                  AS valence,
            tf.danceability             AS danceability,
            tf.instrumentalness         AS instrumentalness,
            1 - (tf.feature_vector_norm <=> c.feature_vector)
                                        AS feature_similarity,
            CASE
                WHEN sv.semantic_vibe_vector IS NOT NULL
                 AND c.vibe_vector IS NOT NULL
                 AND (1 - (sv.semantic_vibe_vector <=> c.vibe_vector))
                     BETWEEN :band_low AND :band_high
                THEN 1 - (sv.semantic_vibe_vector <=> c.vibe_vector)
            END                         AS vibe_similarity,
            (e.track_id IS NOT NULL)    AS played_before
        FROM track_features tf
        JOIN tracks t                       ON t.id = tf.track_id
        LEFT JOIN artists ar                ON ar.id = t.artist_id
        LEFT JOIN semantic_vibe_vectors sv  ON sv.track_id = tf.track_id
        LEFT JOIN ever e                    ON e.track_id = t.id
        CROSS JOIN centroid c
        WHERE tf.feature_vector_norm IS NOT NULL
          AND c.feature_vector IS NOT NULL
          AND t.id NOT IN (SELECT track_id FROM recent)
          AND (1 - (tf.feature_vector_norm <=> c.feature_vector)) <> 'NaN'::float8
    )
    SELECT
        scored.*,
        feature_similarity + :vibe_weight * COALESCE(vibe_similarity, 0) AS score
    FROM scored
    ORDER BY score DESC, track_id ASC
    LIMIT :limit
    """
)


class SqlCandidateSource:
    """The real source: recent listening read out of Cloud SQL, read-only."""

    async def anchor(self, session: AsyncSession) -> datetime | None:
        """The newest play, or ``None`` when nothing has ever been played."""
        row = (await session.execute(_ANCHOR_SQL)).mappings().first()
        anchor = row["anchor"] if row is not None else None
        return None if anchor is None else ensure_utc(anchor)

    async def read(
        self,
        session: AsyncSession,
        *,
        window_start: datetime,
        window_end: datetime,
        limit: int,
    ) -> PoolRead:
        """Read the window's centroid and its candidate pool."""
        band_low, band_high = SIMILAR_COSINE_BAND
        centroid = (
            (
                await session.execute(
                    _CENTROID_SQL,
                    {"window_start": window_start, "window_end": window_end},
                )
            )
            .mappings()
            .one()
        )
        played_tracks = int(centroid["played_tracks"] or 0)
        if centroid["feature_vector"] is None:
            raise UnrankableWindow(
                f"{played_tracks} track(s) played in the window carry no feature "
                "vector, so there is nothing to rank candidates against"
            )
        rows = (
            (
                await session.execute(
                    _POOL_SQL,
                    {
                        "window_start": window_start,
                        "window_end": window_end,
                        "band_low": band_low,
                        "band_high": band_high,
                        "vibe_weight": SIMILAR_VIBE_WEIGHT,
                        "limit": limit,
                    },
                )
            )
            .mappings()
            .all()
        )
        return PoolRead(
            rows=tuple(rows), played_tracks=played_tracks, has_centroid=True
        )


# ---------------------------------------------------------------------------
# The day's list
# ---------------------------------------------------------------------------


@dataclass
class DailyList:
    """Today's list: what it is, what produced it, and the evidence per track."""

    list_date: str
    generated_at: str
    window_days: int
    window_start: str | None = None
    window_end: str | None = None
    length: int = 0
    controls: dict[str, Any] = field(default_factory=dict)
    picks: list[DailyPick] = field(default_factory=list)
    pool_size: int = 0
    unrankable: int = 0
    played_tracks: int = 0
    status: str = "success"
    empty: bool = False
    produced: bool = True
    error: str | None = None
    error_line: str | None = None
    duration_seconds: float = 0.0

    @property
    def fingerprint(self) -> str:
        """The reproducibility key: this run's inputs and picks, hashed."""
        return list_fingerprint(
            list_date=self.list_date,
            window_days=self.window_days,
            window_start=self.window_start,
            window_end=self.window_end,
            length=self.length,
            controls=self.controls,
            picks=self.picks,
        )

    def as_dict(self) -> dict[str, Any]:
        """The ledger payload: the inputs, the picks, and the run's verdict."""
        return {
            "kind": DISCOVER_KIND,
            "status": self.status,
            "produced": self.produced,
            "empty": self.empty,
            "list_date": self.list_date,
            "generated_at": self.generated_at,
            "window_days": self.window_days,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "length": self.length,
            "controls": self.controls,
            "pool_size": self.pool_size,
            "unrankable": self.unrankable,
            "played_tracks": self.played_tracks,
            "fingerprint": self.fingerprint,
            "duration_seconds": round(self.duration_seconds, 4),
            "picks": [pick.as_dict() for pick in self.picks],
            "error": self.error,
            "error_line": self.error_line,
        }


_PROFILE_SQL = text(
    """
    SELECT novelty_preference
    FROM taste_profiles
    ORDER BY computed_at DESC
    LIMIT 1
    """
)


class DiscoverDailyJob:
    """Produce today's Discover Daily list, record it, and answer for it.

    Usage::

        async with async_session_factory() as session:
            result = await DiscoverDailyJob().run(session)

    ``source`` is injectable (a :class:`CandidateSource`) so the job can be
    driven from a fixture; ``recorder`` is injectable so a test can read the
    ledger row without writing one.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        source: CandidateSource | None = None,
        recorder: Any = None,
        window_days: int | None = None,
        length: int | None = None,
        novelty: float | None = None,
        diversity: float | None = None,
    ) -> None:
        self._settings = settings or Settings()
        configured_days = getattr(self._settings, "discover_window_days", None)
        configured_length = getattr(self._settings, "discover_list_length", None)
        self._window_days = resolve_window_days(
            window_days
            if window_days is not None
            else (configured_days if configured_days is not None else None)
        )
        self._length = resolve_length(
            length
            if length is not None
            else (configured_length if configured_length is not None else None)
        )
        self._novelty = (
            novelty
            if novelty is not None
            else getattr(self._settings, "discover_novelty", None)
        )
        self._diversity = (
            diversity
            if diversity is not None
            else getattr(self._settings, "discover_diversity", None)
        )
        self._source = source or SqlCandidateSource()
        self._recorder = recorder or _write_learning_run

    async def build(
        self, session: AsyncSession, *, now: datetime | None = None
    ) -> DailyList:
        """Build today's list.  Reads only; records nothing."""
        moment = ensure_utc(now)
        today = moment.date().isoformat()
        anchor = await self._source.anchor(session)
        if anchor is None:
            # Nothing has ever been played: an empty list, honestly empty.
            return DailyList(
                list_date=today,
                generated_at=moment.isoformat(),
                window_days=self._window_days,
                length=self._length,
                empty=True,
            )
        window_start = anchor - timedelta(days=self._window_days)
        read = await self._source.read(
            session,
            window_start=window_start,
            window_end=anchor,
            limit=pool_limit(self._length),
        )
        controls = resolve_controls(
            length=self._length,
            novelty=self._novelty,
            diversity=self._diversity,
            profile=await self._profile(session),
        )
        picks, unrankable = rank_picks(
            read.rows,
            length=self._length,
            controls=controls,
            window_days=self._window_days,
            played_tracks=read.played_tracks,
        )
        return DailyList(
            list_date=today,
            generated_at=moment.isoformat(),
            window_days=self._window_days,
            window_start=window_start.isoformat(),
            window_end=anchor.isoformat(),
            length=self._length,
            controls=controls,
            picks=picks,
            pool_size=len(read.rows),
            unrankable=unrankable,
            played_tracks=read.played_tracks,
            empty=not picks,
        )

    async def _profile(self, session: AsyncSession) -> dict[str, Any]:
        """The profile fields E-8's control plan reads, or ``{}``.

        Best-effort: a profile read that fails must not cost the owner today's
        list, and E-8's default is a real answer.
        """
        try:
            row = (await session.execute(_PROFILE_SQL)).mappings().first()
        except Exception:  # noqa: BLE001 — a missing profile is not a failed list
            logger.warning("Could not read the taste profile for Discover Daily")
            return {}
        return dict(row) if row is not None else {}

    async def run(
        self, session: AsyncSession, *, now: datetime | None = None
    ) -> dict[str, Any]:
        """Build today's list, record it, and return the payload.

        The failure path is the item's fourth criterion.  A build that raises is
        *not* swallowed into a stale answer: the run records a ``status='error'``
        row — the row A-9's log-based policy keys on, carrying
        :data:`FAILURE_MARKER` and the exception — and returns
        ``status='error'``.  The headless entrypoint turns that status into a
        non-zero exit code, which fails the Cloud Run execution, which is A-9's
        other half.  ``produced`` is ``False`` and there are no picks: a failed
        day has no list, and it never serves the previous one.
        """
        started = time.monotonic()
        moment = ensure_utc(now)
        try:
            listing = await self.build(session, now=moment)
        except Exception as exc:  # noqa: BLE001 — the failure is the payload
            payload = _error_payload(exc, moment, self._window_days, self._length)
            payload["duration_seconds"] = round(time.monotonic() - started, 4)
            self._recorder(payload)
            logger.warning("%s", payload["error_line"])
            return payload
        listing.duration_seconds = time.monotonic() - started
        payload = listing.as_dict()
        self._recorder(payload)
        return payload


def _error_payload(
    exc: BaseException,
    moment: datetime,
    window_days: int,
    length: int,
) -> dict[str, Any]:
    """The ledger row for a run that could not produce today's list."""
    message = str(exc)[:ERROR_MESSAGE_LIMIT]
    line = (
        f"{FAILURE_MARKER} no list for {moment.date().isoformat()}: "
        f"{type(exc).__name__}: {message}"
    )
    return {
        "kind": DISCOVER_KIND,
        "status": "error",
        "produced": False,
        "empty": False,
        "list_date": moment.date().isoformat(),
        "generated_at": moment.isoformat(),
        "window_days": window_days,
        "length": length,
        "controls": {},
        "pool_size": 0,
        "unrankable": 0,
        "played_tracks": 0,
        "fingerprint": None,
        "picks": [],
        "error": message,
        "error_line": line,
        "stale_list_served": False,
    }


def _write_learning_run(payload: dict[str, Any]) -> None:
    """Record one run in ``learning_runs`` — the row the app reads back.

    Best-effort on purpose, like the digest's recorder: a database hiccup while
    recording must not turn a good list into a crash, and the payload is also
    returned to the caller.  The *error* path of A-9's policy keys on this row's
    ``status``, so a failed run is visible to the alerting that exists rather
    than being swallowed here.
    """
    try:
        from spotify_ai.db.models import LearningRun
        from spotify_ai.db.session import sync_session_factory

        now = datetime.now(UTC)
        with sync_session_factory() as db:
            db.add(
                LearningRun(
                    kind=DISCOVER_KIND,
                    status=str(payload.get("status", "error")),
                    started_at=now,
                    finished_at=now,
                    items_processed=int(payload.get("pool_size", 0) or 0),
                    items_created=len(payload.get("picks") or []),
                    error=payload.get("error"),
                    details=payload,
                )
            )
            db.commit()
    except Exception:  # noqa: BLE001 — auditing must never break the run
        logger.warning("Could not record a Discover Daily run in learning_runs")


# ---------------------------------------------------------------------------
# The read path: today's list, and never yesterday's
# ---------------------------------------------------------------------------

#: A day's list is found by its own ``list_date`` inside the ledger row, and
#: only a ``success`` row counts.  The date is part of the WHERE clause rather
#: than a LIMIT 1 over recent rows precisely so a failed day cannot fall back to
#: the previous day's list.
_LIST_SQL = text(
    """
    SELECT details, status, started_at, finished_at
    FROM learning_runs
    WHERE kind = :kind
      AND details ->> 'list_date' = :list_date
      AND status = 'success'
    ORDER BY id DESC
    LIMIT 1
    """
)


async def latest_list(
    session: AsyncSession, *, list_date: str
) -> dict[str, Any] | None:
    """The newest *successful* list built for *list_date*, or ``None``.

    ``None`` is the honest answer for a date with no successful run — including
    today, after a failed one.  There is deliberately no fallback to an earlier
    date; :data:`NO_LIST_FOR_TODAY` is what a caller shows instead.
    """
    row = (
        (
            await session.execute(
                _LIST_SQL, {"kind": DISCOVER_KIND, "list_date": list_date}
            )
        )
        .mappings()
        .first()
    )
    return dict(row["details"]) if row is not None else None


async def today_list(
    session: AsyncSession, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """Today's Discover Daily list, or ``None`` when today has none."""
    return await latest_list(session, list_date=list_date_of(now))
